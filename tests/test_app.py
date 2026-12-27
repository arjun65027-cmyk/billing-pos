"""Integration tests. Need TEST_DATABASE_URL (a disposable database: it is wiped).
LEGACY_DB may point to a copy of pos_data.db to test the migration."""
import io
import os
import re
import threading
from decimal import Decimal as D

import pytest

URL = os.environ["TEST_DATABASE_URL"]
os.environ["DATABASE_URL"] = URL

from app import create_app                                   # noqa: E402
from app.billing import BillingError, calculate, create_invoice  # noqa: E402
from app.db import connect                                   # noqa: E402
from scripts.migrate import migrate                          # noqa: E402


def wipe():
    with connect() as c:
        c.execute("DROP SCHEMA public CASCADE")
        c.execute("CREATE SCHEMA public")


def token(client, path):
    return re.search(r'name="csrf" content="(\w+)"', client.get(path, follow_redirects=True).text)[1]


def post(client, path, data, page="/account"):
    return client.post(path, data=dict(data, csrf=token(client, page)), follow_redirects=True)


def register(app, store, user):
    c = app.test_client()
    r = post(c, "/setup", dict(store_name=store, username=user, password="password123"), "/setup")
    assert "Dashboard" in r.text
    return c


def bill(c, items, **extra):
    return c.post("/api/invoices", json=dict(items=items, method="Cash", **extra),
                  headers={"X-CSRF-Token": token(c, "/billing")})


@pytest.fixture
def app(monkeypatch):
    wipe()
    monkeypatch.setenv("ALLOW_SIGNUP", "1")
    return create_app()


def one(sql):
    with connect() as c:
        return c.execute(sql).fetchone()


def add_product(c, pid="P1", price="100.00", qty=10, rate_name="GST 18%"):
    slab = re.search(rf'<option value="(\d+)" >{re.escape(rate_name)}', c.get("/products").text)[1]
    r = post(c, "/products", dict(id=pid, name="Widget " + pid, barcode="890" + pid, price=price,
                                  quantity=qty, gst_slab_id=slab, low_stock=2))
    assert "Product saved" in r.text


def test_gst_math():
    line = dict(price=D("99.99"), qty=3, gst_rate=D("18"))
    _, t = calculate([line])
    assert (t["subtotal"], t["cgst"], t["sgst"], t["total"]) == (D("299.97"), D("27.00"), D("27.00"), D("353.97"))
    _, t = calculate([dict(price=D("118"), qty=1, gst_rate=D("18"))], inclusive=True)
    assert (t["taxable"], t["cgst"] + t["sgst"], t["total"]) == (D("100.00"), D("18.00"), D("118.00"))
    _, t = calculate([line, dict(price=D("50"), qty=1, gst_rate=D("5"))], D("10"))
    assert t["total"] == t["taxable"] + t["cgst"] + t["sgst"] and t["subtotal"] - t["discount"] == t["taxable"]
    with pytest.raises(BillingError):
        calculate([line], D("1000"))


def test_billing_flow(app):
    c = register(app, "Store A", "owner_a")
    add_product(c)
    assert "Widget P1" in c.get("/products/P1").text
    assert c.get("/api/products?q=890P1").json[0]["exact"]
    post(c, "/customers", dict(name="Ravi", phone="9000000001"))
    post(c, "/customers/1", dict(name="Ravi K", phone="9000000001"))
    r = bill(c, [{"id": "P1", "qty": 2}], customer_id=1, token="abc")
    assert r.status_code == 200, r.json
    url = r.json["url"]
    assert bill(c, [{"id": "P1", "qty": 2}], customer_id=1, token="abc").json["url"] == url  # no duplicate
    assert one("SELECT total,bill_no FROM bills") == dict(total=D("236.00"), bill_no="INV-001001")
    assert one("SELECT quantity FROM products")["quantity"] == 8
    assert one("SELECT points,total_spent,visit_count FROM customers") == dict(points=23, total_spent=D("236.00"), visit_count=1)
    assert bill(c, [{"id": "P1", "qty": 1}], customer_id=1, redeem=20).status_code == 200
    assert one("SELECT points FROM customers")["points"] == 3 + 9
    for bad in ([{"id": "P1", "qty": 99}], [{"id": "P1", "qty": -1}], [{"id": "nope", "qty": 1}], []):
        assert bill(c, bad).status_code == 400
    assert one("SELECT bill_counter FROM businesses")["bill_counter"] == 1002  # failures burn no numbers
    for template in "123":
        post(c, "/settings", dict(store_name="Store A", receipt_template=template, receipt_font="Helvetica",
             receipt_color="#112233", session_timeout="10", loyalty_rupees_per_point="10",
             loyalty_point_value="1", loyalty_enabled="on", upi_id="shop@upi"))
        pdf = c.get(url + "/pdf")
        assert pdf.status_code == 200 and pdf.data.startswith(b"%PDF")
    for page in ("/", "/invoices", "/invoices?q=1001", url, "/inventory", "/reports", "/users", "/settings",
                 "/customers/1", "/account", "/billing"):
        assert c.get(page).status_code == 200, page
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(c.get("/reports/excel").data))
    assert wb.sheetnames == ["Sales Log", "Daily Summary", "Top Products"] and wb["Sales Log"].max_row == 3
    post(c, "/delete-product/P1", {})
    assert c.get("/api/products?q=P1").json == [] and "Widget P1" in c.get(url).text


def test_security_and_isolation(app):
    a, b = register(app, "Store A", "owner_a"), register(app, "Store B", "owner_b")
    add_product(a)
    post(a, "/customers", dict(name="Ravi", phone="9000000001"))
    url = bill(a, [{"id": "P1", "qty": 1}]).json["url"]
    for path in (url, url + "/pdf", "/products/P1", "/customers/1"):
        assert b.get(path).status_code == 404, path
    assert b.get("/api/products?q=P1").json == []
    assert b.get("/api/customer?phone=9000000001").json is None
    assert bill(b, [{"id": "P1", "qty": 1}]).status_code == 400
    add_product(b)  # same product ID is fine in another business
    assert bill(b, [{"id": "P1", "qty": 1}], customer_id=1).status_code == 400
    assert a.post("/customers", data={"name": "x", "phone": "1"}).status_code == 400  # CSRF
    post(a, "/users", dict(action="create", username="cash_a", password="password123", role="cashier"))
    cashier = app.test_client()
    post(cashier, "/login", dict(username="cash_a", password="password123"), "/login")
    for path in ("/products", "/users", "/settings", "/reports"):
        assert cashier.get(path).status_code == 403, path
    assert cashier.get(url).status_code == 404  # another cashier's invoice
    uid = one("SELECT id FROM users WHERE username='cash_a'")["id"]
    post(a, "/users", dict(action="toggle", user_id=uid))
    assert cashier.get("/billing").status_code == 302
    with a.session_transaction() as s:
        s["seen"] -= 601
    assert a.get("/billing").status_code == 302  # idle timeout
    post(a, "/logout", {}, "/login")
    assert a.get("/").status_code == 302


def test_concurrent_billing(app):
    c = register(app, "Store A", "owner_a")
    add_product(c, qty=5)
    results = []

    def sell():
        with connect() as conn:
            try:
                create_invoice(conn, 1, 1, [{"id": "P1", "qty": 1}], "Cash")
                results.append(True)
            except BillingError:
                results.append(False)

    threads = [threading.Thread(target=sell) for _ in range(12)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert results.count(True) == 5 and len(results) == 12
    assert one("SELECT quantity FROM products")["quantity"] == 0
    assert one("SELECT COUNT(DISTINCT bill_no) AS n FROM bills")["n"] == 5


@pytest.mark.skipif("LEGACY_DB" not in os.environ, reason="no legacy database")
def test_migration(monkeypatch):
    monkeypatch.setenv("MIGRATE_NEW_PASSWORD", "changed-password-1")
    wipe()
    with connect() as c:
        migrate(os.environ["LEGACY_DB"], c)
        with pytest.raises(SystemExit):
            migrate(os.environ["LEGACY_DB"], c)
    app = create_app()
    assert one("SELECT COUNT(*) AS n FROM bills WHERE customer_id=1")["n"] == 4
    pid = one("SELECT id FROM products")["id"]
    with connect() as c:
        new = create_invoice(c, 1, 1, [{"id": pid, "qty": 1}], "Cash", customer_id=1)
    assert one(f"SELECT bill_no FROM bills WHERE id={int(new)}")["bill_no"] == "INV-001011"
    client = app.test_client()
    assert client.get("/healthz").text == "ok"
    r = post(client, "/login", dict(username="admin", password="changed-password-1"), "/login")
    assert "Dashboard" in r.text
