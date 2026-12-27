"""HTTP routes. Every query is scoped by the signed-in user's business_id."""
import os
import secrets
import time
from datetime import date, timedelta
from functools import wraps

import bcrypt
from flask import (Blueprint, abort, flash, g, jsonify, redirect, render_template, request,
                   send_file, session, url_for)

from .billing import BillingError, create_invoice, parse_money
from .db import db, now, one, rows, run
from .documents import FONTS, TEMPLATES, excel_tracker, gstin, invoice_pdf, upi_qr_svg

bp = Blueprint("main", __name__)
FAILED = {}  # per-process login throttle

DEFAULTS = {"store_name": "My Store", "store_address": "", "store_phone": "", "store_gstin": "",
            "receipt_template": "1", "receipt_font": "Helvetica", "receipt_color": "#7C6EF8",
            "session_timeout": "10", "loyalty_enabled": "1", "loyalty_rupees_per_point": "10",
            "loyalty_point_value": "1", "prices_include_gst": "0", "upi_id": ""}


def login_required(view):
    @wraps(view)
    def wrapped(**kw):
        if not g.user:
            return redirect(url_for("main.login"))
        return view(**kw)
    return wrapped


def admin_required(view):
    @wraps(view)
    @login_required
    def wrapped(**kw):
        if g.user["role"] != "admin":
            abort(403)
        return view(**kw)
    return wrapped


def bid():
    return g.user["business_id"]


def field(name, required=False, limit=200):
    value = request.form.get(name, "").strip()[:limit]
    if required and not value:
        raise BillingError(f"{name.replace('_', ' ').capitalize()} is required")
    return value


def whole(name, default=0):
    try:
        value = int(request.form.get(name, "") or default)
    except ValueError:
        raise BillingError(f"{name.replace('_', ' ').capitalize()} must be a whole number")
    if not 0 <= value <= 10_000_000:
        raise BillingError(f"{name.replace('_', ' ').capitalize()} is out of range")
    return value


def hash_password(password):
    if len(password) < 8 or len(password.encode()) > 72 or password == "admin123":
        raise BillingError("Password must be 8 to 72 characters and not the old default")
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()


def check_password(password, hashed):
    raw = password.encode()
    return len(raw) <= 72 and bcrypt.checkpw(raw, hashed.encode())


def sign_in(user):
    session.clear()
    session.permanent = True
    session.update(uid=user["id"], pw=user["password_hash"][-12:], seen=time.time(),
                   csrf=secrets.token_hex(32))


def audit(action, detail=""):
    run("INSERT INTO audit_log (business_id,user_id,action,detail,created_at) VALUES (%s,%s,%s,%s,%s)",
        bid(), g.user["id"], action, detail, now())


def save_setting(business_id, key, value):
    run("""INSERT INTO settings (business_id,key,value) VALUES (%s,%s,%s)
           ON CONFLICT (business_id,key) DO UPDATE SET value=EXCLUDED.value""", business_id, key, value)


@bp.get("/healthz")
def health():
    one("SELECT 1 AS ok")
    return "ok"


# ---------- setup and authentication ----------
@bp.route("/setup", methods=["GET", "POST"])
def setup():
    first = one("SELECT id FROM businesses LIMIT 1") is None
    if not first and os.environ.get("ALLOW_SIGNUP") != "1":
        return redirect(url_for("main.login"))
    token = os.environ.get("SETUP_TOKEN", "")
    need_token = bool(token) or os.environ.get("APP_ENV") == "production"
    if request.method == "POST":
        try:
            if need_token and not (token and secrets.compare_digest(
                    request.form.get("setup_token", "").encode(), token.encode())):
                raise BillingError("Wrong setup token (the SETUP_TOKEN environment variable)")
            store, username = field("store_name", True), field("username", True, 50)
            hashed = hash_password(request.form.get("password", ""))
            with db().transaction():
                business = one("INSERT INTO businesses (name) VALUES (%s) RETURNING id", store)["id"]
                user = one("""INSERT INTO users (business_id,username,password_hash,role,full_name,created_at)
                              VALUES (%s,%s,%s,'admin',%s,%s) RETURNING *""",
                           business, username, hashed, field("full_name"), now())
                for key, value in DEFAULTS.items():
                    save_setting(business, key, value)
                for key in ("store_name", "store_address", "store_phone", "store_gstin"):
                    save_setting(business, key, field(key))
                for name, rate in (("Exempt (0%)", 0), ("GST 5%", 5), ("GST 18%", 18), ("GST 40%", 40)):
                    run("INSERT INTO gst_slabs (business_id,name,rate) VALUES (%s,%s,%s)", business, name, rate)
            sign_in(user)
            return redirect(url_for("main.dashboard"))
        except BillingError as e:
            flash(str(e))
    return render_template("setup.html", need_token=need_token)


@bp.route("/login", methods=["GET", "POST"])
def login():
    if g.user:
        return redirect(url_for("main.dashboard"))
    if one("SELECT id FROM businesses LIMIT 1") is None:
        return redirect(url_for("main.setup"))
    if request.method == "POST":
        username = field("username", limit=50)
        key = (request.remote_addr, username.lower())
        recent = [t for t in FAILED.get(key, []) if time.time() - t < 300]
        user = one("SELECT * FROM users WHERE username=%s AND active", username)
        if len(recent) >= 5:
            flash("Too many attempts. Wait 5 minutes.")
        elif user and check_password(request.form.get("password", ""), user["password_hash"]):
            FAILED.pop(key, None)
            sign_in(user)
            return redirect(url_for("main.dashboard"))
        else:
            if len(FAILED) > 5000:
                FAILED.clear()
            FAILED[key] = recent + [time.time()]
            flash("Invalid username or password")
    return render_template("login.html")


@bp.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("main.login"))


@bp.route("/account", methods=["GET", "POST"])
@login_required
def account():
    if request.method == "POST":
        try:
            if not check_password(request.form.get("current", ""), g.user["password_hash"]):
                raise BillingError("Current password is wrong")
            hashed = hash_password(request.form.get("password", ""))
            run("UPDATE users SET password_hash=%s WHERE id=%s", hashed, g.user["id"])
            session["pw"] = hashed[-12:]
            flash("Password changed")
        except BillingError as e:
            flash(str(e))
        return redirect(url_for("main.account"))
    return render_template("account.html")


# ---------- dashboard and reports ----------
@bp.get("/")
@login_required
def dashboard():
    if g.user["role"] != "admin":
        return redirect(url_for("main.billing"))
    today = now().date()
    start = today - timedelta(days=6)
    stats = one("""SELECT COUNT(*) AS bills, COALESCE(SUM(total),0) AS revenue,
                   COALESCE(SUM(cgst+sgst),0) AS gst FROM bills
                   WHERE business_id=%s AND date >= %s AND status='paid'""", bid(), today)
    by_day = {r["d"]: r["v"] for r in rows(
        """SELECT date::date AS d, SUM(total) AS v FROM bills
           WHERE business_id=%s AND date >= %s AND status='paid' GROUP BY 1""", bid(), start)}
    days = [(start + timedelta(n), by_day.get(start + timedelta(n), 0)) for n in range(7)]
    return render_template(
        "dashboard.html", stats=stats, days=days, peak=max([v for _, v in days] + [1]),
        recent=rows("SELECT * FROM bills WHERE business_id=%s ORDER BY date DESC, id DESC LIMIT 8", bid()),
        low=rows("""SELECT * FROM products WHERE business_id=%s AND active AND quantity <= low_stock
                    ORDER BY quantity LIMIT 10""", bid()),
        top=rows("""SELECT name, SUM(qty) AS qty, SUM(line_total) AS value FROM bill_items
                    WHERE business_id=%s GROUP BY name ORDER BY value DESC LIMIT 5""", bid()))


def date_range():
    def parse(name, default):
        try:
            return date.fromisoformat(request.args.get(name, ""))
        except ValueError:
            return default
    today = now().date()
    return parse("from", today - timedelta(days=29)), parse("to", today)


def report_data(start, end):
    where = "b.business_id=%s AND b.date >= %s AND b.date < %s AND b.status='paid'"
    args = (bid(), start, end + timedelta(days=1))
    sales = rows(f"""SELECT b.bill_no,b.date,u.username,b.subtotal,b.discount,b.cgst,b.sgst,b.total,b.method
                     FROM bills b LEFT JOIN users u ON u.id=b.cashier_id WHERE {where} ORDER BY b.date""", *args)
    daily = rows(f"""SELECT b.date::date AS day, COUNT(*) AS bills, SUM(b.total) AS revenue,
                     SUM(b.cgst+b.sgst) AS gst FROM bills b WHERE {where} GROUP BY 1 ORDER BY 1""", *args)
    top = rows(f"""SELECT i.name, SUM(i.qty) AS qty, SUM(i.line_total) AS value FROM bill_items i
                   JOIN bills b ON b.id=i.bill_id WHERE {where} GROUP BY i.name ORDER BY value DESC""", *args)
    methods = rows(f"""SELECT b.method, COUNT(*) AS bills, SUM(b.total) AS revenue FROM bills b
                       WHERE {where} GROUP BY b.method ORDER BY revenue DESC""", *args)
    return sales, daily, top, methods


@bp.get("/reports")
@admin_required
def reports():
    start, end = date_range()
    sales, daily, top, methods = report_data(start, end)
    return render_template("reports.html", start=start, end=end, daily=daily, top=top, methods=methods,
                           revenue=sum(r["total"] for r in sales), count=len(sales),
                           gst=sum(r["cgst"] + r["sgst"] for r in sales))


@bp.get("/reports/excel")
@admin_required
def reports_excel():
    start, end = date_range()
    sales, daily, top, _ = report_data(start, end)
    plain = lambda data: [list(r.values()) for r in data]
    return send_file(excel_tracker(plain(sales), plain(daily), plain(top)), as_attachment=True,
                     download_name="sales_tracker.xlsx")


# ---------- billing and invoices ----------
@bp.get("/billing")
@login_required
def billing():
    return render_template("billing.html", token=secrets.token_hex(16))


@bp.get("/api/products")
@login_required
def api_products():
    q = request.args.get("q", "").strip()[:100]
    like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    found = rows("""SELECT p.id,p.barcode,p.name,p.price,p.quantity,s.rate FROM products p
                    JOIN gst_slabs s ON s.id=p.gst_slab_id WHERE p.business_id=%s AND p.active
                    AND (p.id=%s OR p.barcode=%s OR p.name ILIKE %s)
                    ORDER BY (p.id=%s OR p.barcode=%s) DESC, p.name LIMIT 20""", bid(), q, q, like, q, q)
    return jsonify([dict(r, price=str(r["price"]), rate=str(r["rate"]),
                         exact=q in (r["id"], r["barcode"])) for r in found])


@bp.get("/api/customer")
@login_required
def api_customer():
    c = one("SELECT id,name,phone,points FROM customers WHERE business_id=%s AND phone=%s",
            bid(), request.args.get("phone", "").strip())
    return jsonify(c)


@bp.post("/api/invoices")
@login_required
def api_invoice():
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        return jsonify(error="Invalid request"), 400
    try:
        bill_id = create_invoice(db(), bid(), g.user["id"], data["items"], data.get("method"),
                                 data.get("discount", "0"), data.get("customer_id"),
                                 data.get("redeem", 0), str(data.get("token", ""))[:64])
    except BillingError as e:
        return jsonify(error=str(e)), 400
    return jsonify(url=url_for("main.invoice", bill_id=bill_id))


def load_bill(bill_id):
    bill = one("""SELECT b.*, c.name AS customer_name, c.phone AS customer_phone, u.username AS cashier
                  FROM bills b LEFT JOIN customers c ON c.id=b.customer_id
                  LEFT JOIN users u ON u.id=b.cashier_id WHERE b.business_id=%s AND b.id=%s""",
               bid(), bill_id)
    if not bill or (g.user["role"] != "admin" and bill["cashier_id"] != g.user["id"]):
        abort(404)
    items = rows("SELECT * FROM bill_items WHERE business_id=%s AND bill_id=%s ORDER BY id", bid(), bill_id)
    return bill, items


@bp.get("/invoices")
@login_required
def invoices():
    q = request.args.get("q", "").strip()[:50]
    mine = None if g.user["role"] == "admin" else g.user["id"]
    found = rows("""SELECT * FROM bills WHERE business_id=%s AND bill_no ILIKE %s
                    AND (%s::bigint IS NULL OR cashier_id=%s::bigint)
                    ORDER BY date DESC, id DESC LIMIT 200""", bid(), f"%{q}%", mine, mine)
    return render_template("invoices.html", bills=found, q=q)


@bp.get("/invoices/<int:bill_id>")
@login_required
def invoice(bill_id):
    bill, items = load_bill(bill_id)
    qr = None
    if bill["method"] == "UPI" and g.cfg.get("upi_id"):
        qr = upi_qr_svg(g.cfg["upi_id"], g.cfg.get("store_name", ""), bill["total"], bill["bill_no"])
    return render_template("invoice.html", bill=bill, items=items, qr=qr, gstin=gstin(g.cfg))


@bp.get("/invoices/<int:bill_id>/pdf")
@login_required
def invoice_download(bill_id):
    bill, items = load_bill(bill_id)
    return send_file(invoice_pdf(bill, items, g.cfg), mimetype="application/pdf",
                     as_attachment="download" in request.args, download_name=bill["bill_no"] + ".pdf")


# ---------- products and inventory ----------
@bp.route("/products", methods=["GET", "POST"])
@bp.route("/products/<path:pid>", methods=["GET", "POST"])
@admin_required
def products(pid=None):
    edit = None
    if pid is not None:
        edit = one("SELECT * FROM products WHERE business_id=%s AND id=%s AND active", bid(), pid)
        if not edit:
            abort(404)
    if request.method == "POST":
        try:
            name, price = field("name", True), parse_money(field("price", True), "Price")
            barcode, category = field("barcode", limit=64), field("category") or "General"
            qty, low, slab = whole("quantity"), whole("low_stock", 5), whole("gst_slab_id")
            if not one("SELECT id FROM gst_slabs WHERE business_id=%s AND id=%s", bid(), slab):
                raise BillingError("Choose a GST slab")
            with db().transaction():
                if edit:
                    old = one("SELECT quantity FROM products WHERE business_id=%s AND id=%s FOR UPDATE",
                              bid(), pid)["quantity"]
                    # Apply the admin's change as a delta so sales made meanwhile are kept.
                    delta = qty - whole("original_quantity", old)
                    if old + delta < 0:
                        raise BillingError("Stock changed meanwhile; reload and try again")
                    run("""UPDATE products SET name=%s,price=%s,barcode=%s,category=%s,quantity=%s,
                           low_stock=%s,gst_slab_id=%s WHERE business_id=%s AND id=%s""",
                        name, price, barcode, category, old + delta, low, slab, bid(), pid)
                    key = pid
                else:
                    key, delta = field("id", True, 64), qty
                    existing = one("SELECT active FROM products WHERE business_id=%s AND id=%s", bid(), key)
                    if existing and existing["active"]:
                        raise BillingError("Product ID already exists")
                    run("""INSERT INTO products (business_id,id,name,price,barcode,category,quantity,low_stock,
                           gst_slab_id) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
                           ON CONFLICT (business_id,id) DO UPDATE SET name=EXCLUDED.name,price=EXCLUDED.price,
                           barcode=EXCLUDED.barcode,category=EXCLUDED.category,quantity=EXCLUDED.quantity,
                           low_stock=EXCLUDED.low_stock,gst_slab_id=EXCLUDED.gst_slab_id,active=TRUE""",
                        bid(), key, name, price, barcode, category, qty, low, slab)
                if delta:
                    run("""INSERT INTO inventory_movements (business_id,product_id,change,reason,user_id,created_at)
                           VALUES (%s,%s,%s,%s,%s,%s)""",
                        bid(), key, delta, "Adjustment" if edit else "Opening stock", g.user["id"], now())
                audit("product_saved", key)
            flash("Product saved")
            return redirect(url_for("main.products"))
        except BillingError as e:
            flash(str(e))
    q = request.args.get("q", "").strip()[:100]
    found = rows("""SELECT p.*, s.name AS slab FROM products p JOIN gst_slabs s ON s.id=p.gst_slab_id
                    WHERE p.business_id=%s AND p.active AND (p.name ILIKE %s OR p.id=%s OR p.barcode=%s)
                    ORDER BY p.name LIMIT 500""", bid(), f"%{q}%", q, q)
    return render_template("products.html", products=found, edit=edit, q=q,
                           slabs=rows("SELECT * FROM gst_slabs WHERE business_id=%s ORDER BY rate", bid()))


@bp.post("/delete-product/<path:pid>")
@admin_required
def delete_product(pid):
    run("UPDATE products SET active=FALSE WHERE business_id=%s AND id=%s", bid(), pid)
    audit("product_deleted", pid)
    flash("Product deleted (old invoices are unchanged)")
    return redirect(url_for("main.products"))


@bp.get("/inventory")
@admin_required
def inventory():
    return render_template(
        "inventory.html",
        stock=rows("SELECT * FROM products WHERE business_id=%s AND active ORDER BY quantity", bid()),
        moves=rows("""SELECT m.*, p.name, u.username FROM inventory_movements m
                      LEFT JOIN products p ON p.business_id=m.business_id AND p.id=m.product_id
                      LEFT JOIN users u ON u.id=m.user_id WHERE m.business_id=%s
                      ORDER BY m.id DESC LIMIT 100""", bid()))


# ---------- customers ----------
@bp.route("/customers", methods=["GET", "POST"])
@bp.route("/customers/<int:cid>", methods=["GET", "POST"])
@login_required
def customers(cid=None):
    edit = None
    if cid is not None:
        if g.user["role"] != "admin":
            abort(403)
        edit = one("SELECT * FROM customers WHERE business_id=%s AND id=%s", bid(), cid)
        if not edit:
            abort(404)
    if request.method == "POST":
        try:
            values = (field("name", True), field("phone", True, 20), field("email"))
            if edit:
                run("UPDATE customers SET name=%s,phone=%s,email=%s WHERE business_id=%s AND id=%s",
                    *values, bid(), cid)
            else:
                run("INSERT INTO customers (name,phone,email,business_id,created_at) VALUES (%s,%s,%s,%s,%s)",
                    *values, bid(), now())
            flash("Customer saved")
        except BillingError as e:
            flash(str(e))
        return redirect(url_for("main.customers"))
    q = request.args.get("q", "").strip()[:100]
    found = rows("""SELECT * FROM customers WHERE business_id=%s AND (name ILIKE %s OR phone ILIKE %s)
                    ORDER BY name LIMIT 500""", bid(), f"%{q}%", f"%{q}%")
    history = rows("""SELECT l.*, b.bill_no FROM loyalty_log l LEFT JOIN bills b ON b.id=l.bill_id
                      WHERE l.business_id=%s AND l.customer_id=%s ORDER BY l.id DESC""", bid(), cid) if edit else []
    return render_template("customers.html", customers=found, edit=edit, history=history, q=q)


# ---------- users and settings ----------
@bp.route("/users", methods=["GET", "POST"])
@admin_required
def users():
    if request.method == "POST":
        try:
            action = field("action")
            if action == "create":
                role = field("role")
                if role not in ("admin", "cashier"):
                    raise BillingError("Choose a role")
                run("""INSERT INTO users (business_id,username,password_hash,role,full_name,created_at)
                       VALUES (%s,%s,%s,%s,%s,%s)""", bid(), field("username", True, 50),
                    hash_password(request.form.get("password", "")), role, field("full_name"), now())
            else:
                target = one("SELECT * FROM users WHERE business_id=%s AND id=%s", bid(), whole("user_id"))
                if not target:
                    abort(404)
                if action == "toggle":
                    if target["id"] == g.user["id"]:
                        raise BillingError("You cannot disable yourself")
                    run("UPDATE users SET active = NOT active WHERE id=%s", target["id"])
                elif action == "password":
                    hashed = hash_password(request.form.get("password", ""))
                    run("UPDATE users SET password_hash=%s WHERE id=%s", hashed, target["id"])
                    if target["id"] == g.user["id"]:
                        session["pw"] = hashed[-12:]
            audit("user_" + action)
            flash("Saved")
        except BillingError as e:
            flash(str(e))
        return redirect(url_for("main.users"))
    return render_template("users.html",
                           users=rows("SELECT * FROM users WHERE business_id=%s ORDER BY id", bid()))


@bp.route("/settings", methods=["GET", "POST"])
@admin_required
def settings():
    if request.method == "POST":
        try:
            if request.form.get("action") == "slab":
                rate = parse_money(field("rate", True), "Rate")
                if rate > 100:
                    raise BillingError("Rate cannot exceed 100")
                run("INSERT INTO gst_slabs (business_id,name,rate) VALUES (%s,%s,%s)",
                    bid(), field("name", True), rate)
            else:
                values = {k: field(k) for k in DEFAULTS}
                values["session_timeout"] = str(whole("session_timeout"))
                per = parse_money(values["loyalty_rupees_per_point"], "Rupees per point")
                if per <= 0:
                    raise BillingError("Rupees per point must be above zero")
                values["loyalty_rupees_per_point"] = str(per)
                values["loyalty_point_value"] = str(parse_money(values["loyalty_point_value"], "Point value"))
                for key in ("loyalty_enabled", "prices_include_gst"):
                    values[key] = "1" if request.form.get(key) else "0"
                for key, value in values.items():
                    save_setting(bid(), key, value)
            audit("settings_saved")
            flash("Settings saved")
        except BillingError as e:
            flash(str(e))
        return redirect(url_for("main.settings"))
    return render_template("settings.html", s={**DEFAULTS, **g.cfg}, fonts=FONTS, templates=TEMPLATES,
                           slabs=rows("SELECT * FROM gst_slabs WHERE business_id=%s ORDER BY rate", bid()))
