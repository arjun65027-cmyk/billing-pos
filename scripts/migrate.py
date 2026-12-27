"""Copy the desktop SQLite database into an EMPTY PostgreSQL database.

    DATABASE_URL=postgresql://... python scripts/migrate.py /path/to/pos_data.db

The SQLite file is opened read-only. Everything runs in one transaction and is
rolled back unless row counts and money totals match.
"""
import getpass
import os
import sqlite3
import sys
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

import bcrypt

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.db import connect, init_schema, now  # noqa: E402

BUSINESS = 1
# Desktop-only settings (printer, Pine Labs, Twilio secrets) are deliberately not copied.
KEEP = ("store_name", "store_address", "store_phone", "store_gstin", "receipt_template",
        "receipt_font", "receipt_color", "session_timeout", "loyalty_enabled")


def money(v):
    return Decimal(str(v or 0)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def migrate(source, conn):
    src = sqlite3.connect(Path(source).resolve().as_uri() + "?mode=ro", uri=True)
    src.row_factory = sqlite3.Row
    read = lambda table: [dict(r) for r in src.execute(f"SELECT * FROM {table}")]
    data = {t: read(t) for t in ("users", "gst_slabs", "inventory", "customers", "bills",
                                 "bill_items", "loyalty_log", "audit_log", "store_settings")}
    settings = {r["key"]: r["value"] for r in data["store_settings"]}

    for u in data["users"]:
        if bcrypt.checkpw(b"admin123", u["password_hash"].encode()):
            new = os.environ.get("MIGRATE_NEW_PASSWORD") or getpass.getpass(
                f"'{u['username']}' still uses the default password. New password (8+ characters): ")
            if not 8 <= len(new.encode()) <= 72 or new == "admin123":
                raise SystemExit("Choose a different password of 8 to 72 characters. Nothing was changed.")
            u["password_hash"] = bcrypt.hashpw(new.encode(), bcrypt.gensalt()).decode()

    def insert(table, row):
        cols = ",".join(row)
        marks = ",".join(["%s"] * len(row))
        conn.execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", tuple(row.values()))

    init_schema(conn)
    with conn.transaction():
        conn.execute("LOCK TABLE businesses IN EXCLUSIVE MODE")
        if conn.execute("SELECT 1 AS x FROM businesses").fetchone():
            raise SystemExit("Stopped: the target already has data. Nothing was changed.")
        last_bill = max([int(b["bill_no"].split("-")[-1]) for b in data["bills"]
                         if b["bill_no"].split("-")[-1].isdigit()] + [1000])
        insert("businesses", dict(id=BUSINESS, name=settings.get("store_name") or "My Store",
                                  bill_counter=max(int(settings.get("bill_counter") or 1000), last_bill)))
        for key in KEEP:
            if key in settings:
                insert("settings", dict(business_id=BUSINESS, key=key, value=settings[key]))
        for u in data["users"]:
            insert("users", dict(u, business_id=BUSINESS, active=bool(u["active"]),
                                 created_at=u["created_at"] or now()))
        for s in data["gst_slabs"]:
            insert("gst_slabs", dict(s, business_id=BUSINESS, rate=money(s["rate"])))
        for p in data["inventory"]:
            insert("products", dict(p, business_id=BUSINESS, price=money(p["price"]),
                                    barcode=p["barcode"] or "", category=p["category"] or "General"))
        for c in data["customers"]:
            insert("customers", dict(c, business_id=BUSINESS, total_spent=money(c["total_spent"]),
                                     created_at=c["created_at"] or now()))
        # The old schema links a bill to its customer only through the loyalty log.
        owner = {l["bill_id"]: l["customer_id"] for l in data["loyalty_log"] if l["bill_id"]}
        for b in data["bills"]:
            for col in ("subtotal", "discount", "taxable", "cgst", "sgst", "total"):
                b[col] = money(b[col])
            insert("bills", dict(b, business_id=BUSINESS, customer_id=owner.get(b["id"])))
        for i in data["bill_items"]:
            for col in ("price", "gst_rate", "cgst_amt", "sgst_amt", "line_total"):
                i[col] = money(i[col])
            insert("bill_items", dict(i, business_id=BUSINESS))
        for table in ("loyalty_log", "audit_log"):
            for row in data[table]:
                insert(table, dict(row, business_id=BUSINESS))

        names = {"inventory": "products"}
        for old in ("users", "gst_slabs", "inventory", "customers", "bills", "bill_items",
                    "loyalty_log", "audit_log"):
            new = names.get(old, old)
            found = conn.execute(f"SELECT COUNT(*) AS n FROM {new}").fetchone()["n"]
            if found != len(data[old]):
                raise RuntimeError(f"Count mismatch in {new}: {found} != {len(data[old])}")
            print(f"  {new}: {found}")
        total = conn.execute("SELECT COALESCE(SUM(total),0) AS s FROM bills").fetchone()["s"]
        expected = sum((money(b["total"]) for b in data["bills"]), Decimal("0"))
        if total != expected:
            raise RuntimeError("Bill totals do not match")
        print(f"  bill total verified: {total}")
        for table in ("businesses", "users", "gst_slabs", "customers", "bills", "bill_items",
                      "loyalty_log", "audit_log"):
            conn.execute(f"""SELECT setval(pg_get_serial_sequence('{table}','id'),
                             COALESCE((SELECT MAX(id) FROM {table}),0)+1, false)""")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    with connect() as target:
        migrate(sys.argv[1], target)
    print("Migration committed.")
