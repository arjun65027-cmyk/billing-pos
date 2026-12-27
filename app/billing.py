"""GST, loyalty and invoice creation. All money is Decimal.

Rules marked ASSUMPTION were inferred: the desktop source was not available.
"""
from decimal import Decimal, ROUND_HALF_UP, InvalidOperation

from .db import now

CENT = Decimal("0.01")
METHODS = ("Cash", "UPI", "Card")


class BillingError(ValueError):
    pass


def money(value):
    return Decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)


def parse_money(value, label="Amount"):
    try:
        d = Decimal(str(value).strip() or "0")
        if not d.is_finite() or d < 0 or d > Decimal("9999999999"):
            raise BillingError(f"{label} is out of range")
        return money(d)
    except InvalidOperation:
        raise BillingError(f"{label} must be a number")


def calculate(lines, discount=Decimal("0"), inclusive=False):
    """lines: dicts with price, qty, gst_rate. Returns (items, totals).

    ASSUMPTION: a bill discount is spread over lines in proportion to value,
    before GST; CGST and SGST are each rounded half-up per line.
    """
    items = [dict(l, line_total=money(l["price"] * l["qty"])) for l in lines]
    subtotal = sum((i["line_total"] for i in items), Decimal("0.00"))
    discount = money(discount)
    if discount < 0 or discount > subtotal:
        raise BillingError("Discount must be between 0 and the subtotal")
    left = discount
    taxable = cgst = sgst = Decimal("0.00")
    for n, item in enumerate(items):
        if n == len(items) - 1:
            share = left
        else:
            share = min(left, money(discount * item["line_total"] / subtotal)) if subtotal else left
        left -= share
        net = item["line_total"] - share
        rate = item["gst_rate"]
        base = money(net * 100 / (100 + rate)) if inclusive else net
        if inclusive:
            half = money((net - base) / 2)
            item["cgst_amt"], item["sgst_amt"] = half, net - base - half
        else:
            item["cgst_amt"] = item["sgst_amt"] = money(base * rate / 200)
        taxable += base
        cgst += item["cgst_amt"]
        sgst += item["sgst_amt"]
    return items, dict(subtotal=subtotal, discount=discount, taxable=taxable,
                       cgst=cgst, sgst=sgst, total=taxable + cgst + sgst)


def create_invoice(conn, business_id, user_id, cart, method, discount="0",
                   customer_id=None, redeem=0, token=None):
    """Create a bill, deduct stock and update loyalty in ONE transaction."""
    if method not in METHODS:
        raise BillingError("Choose a payment method")
    wanted = {}
    try:
        for row in cart:
            qty = int(row["qty"])
            if qty <= 0 or qty > 100000:
                raise BillingError("Quantity must be a positive whole number")
            wanted[str(row["id"])] = wanted.get(str(row["id"]), 0) + qty
        redeem = int(redeem or 0)
        customer_id = int(customer_id) if customer_id else None
    except (KeyError, TypeError, ValueError) as e:
        raise BillingError(str(e) if isinstance(e, BillingError) else "Invalid bill data")
    if not wanted:
        raise BillingError("The cart is empty")
    manual = parse_money(discount, "Discount")

    with conn.transaction():
        # This row lock serialises billing per business, so numbers never collide.
        counter = conn.execute(
            "UPDATE businesses SET bill_counter = bill_counter + 1 WHERE id=%s RETURNING bill_counter",
            (business_id,)).fetchone()["bill_counter"]
        if token:
            dup = conn.execute("SELECT id FROM bills WHERE business_id=%s AND request_token=%s",
                               (business_id, token)).fetchone()
            if dup:
                conn.execute("UPDATE businesses SET bill_counter = bill_counter - 1 WHERE id=%s",
                             (business_id,))
                return dup["id"]
        cfg = {r["key"]: r["value"] for r in conn.execute(
            "SELECT key, value FROM settings WHERE business_id=%s", (business_id,)).fetchall()}

        lines = []
        for pid in sorted(wanted):
            p = conn.execute(
                """SELECT p.*, s.rate FROM products p JOIN gst_slabs s ON s.id = p.gst_slab_id
                   WHERE p.business_id=%s AND p.id=%s AND p.active FOR UPDATE OF p""",
                (business_id, pid)).fetchone()
            if not p:
                raise BillingError(f"Unknown product: {pid}")
            if p["quantity"] < wanted[pid]:
                raise BillingError(f"Only {p['quantity']} of {p['name']} in stock")
            lines.append(dict(product_id=pid, name=p["name"], price=p["price"],
                              qty=wanted[pid], gst_rate=p["rate"]))

        cust = None
        if customer_id:
            cust = conn.execute("SELECT * FROM customers WHERE business_id=%s AND id=%s FOR UPDATE",
                                (business_id, customer_id)).fetchone()
            if not cust:
                raise BillingError("Customer not found")
        loyalty = cfg.get("loyalty_enabled", "1") == "1"
        # ASSUMPTION: 1 point earned per Rs.10 (matches all historical records);
        # 1 point redeems for Rs.1 (no redemption exists in the data).
        point_value = Decimal(cfg.get("loyalty_point_value", "1"))
        if redeem:
            if not (cust and loyalty) or redeem < 0 or redeem > cust["points"]:
                raise BillingError("Not enough loyalty points")

        items, t = calculate(lines, manual + money(point_value * redeem),
                             cfg.get("prices_include_gst", "0") == "1")
        stamp = now()
        bill_no = f"INV-{counter:06d}"
        bill_id = conn.execute(
            """INSERT INTO bills (business_id,bill_no,date,cashier_id,customer_id,subtotal,discount,
               taxable,cgst,sgst,total,method,request_token)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
            (business_id, bill_no, stamp, user_id, customer_id, t["subtotal"], t["discount"],
             t["taxable"], t["cgst"], t["sgst"], t["total"], method, token or None)).fetchone()["id"]
        for i in items:
            conn.execute(
                """INSERT INTO bill_items (business_id,bill_id,product_id,name,price,qty,gst_rate,
                   cgst_amt,sgst_amt,line_total) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (business_id, bill_id, i["product_id"], i["name"], i["price"], i["qty"],
                 i["gst_rate"], i["cgst_amt"], i["sgst_amt"], i["line_total"]))
            conn.execute("UPDATE products SET quantity = quantity - %s WHERE business_id=%s AND id=%s",
                         (i["qty"], business_id, i["product_id"]))
            conn.execute(
                """INSERT INTO inventory_movements (business_id,product_id,change,reason,user_id,created_at)
                   VALUES (%s,%s,%s,%s,%s,%s)""",
                (business_id, i["product_id"], -i["qty"], f"Sale {bill_no}", user_id, stamp))
        if cust:
            per = max(Decimal(cfg.get("loyalty_rupees_per_point", "10")), CENT)
            earned = int(t["total"] // per) if loyalty else 0
            conn.execute(
                """UPDATE customers SET points = points + %s, total_spent = total_spent + %s,
                   visit_count = visit_count + 1 WHERE business_id=%s AND id=%s""",
                (earned - redeem, t["total"], business_id, customer_id))
            if earned or redeem:
                conn.execute(
                    """INSERT INTO loyalty_log (business_id,customer_id,bill_id,points_earn,points_burn,
                       note,created_at) VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                    (business_id, customer_id, bill_id, earned, redeem,
                     f"Earned {earned} pts, burned {redeem} pts on bill #{bill_id}", stamp))
    return bill_id
