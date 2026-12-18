# -*- coding: utf-8 -*-
"""
QUÁN ĂN & ĐỒ UỐNG (F&B) - Hệ thống gọi món, tính hóa đơn, QR thanh toán, Chatbot AI
=====================================================================================
Chạy:
    pip install flask
    python app.py
Mở:
    Khách / Nhân viên (không cần đăng nhập):  http://127.0.0.1:5000/
    Màn hình đơn hàng cho nhân viên:          http://127.0.0.1:5000/orders
    Quản lý (đăng nhập):                      http://127.0.0.1:5000/admin
        Tài khoản mặc định: admin / admin123  (ĐỔI NGAY trong Admin > Cài đặt,
        hoặc đặt biến môi trường ADMIN_USER, ADMIN_PASSWORD trước khi chạy lần đầu)

Biến môi trường tùy chọn:
    SECRET_KEY         Khóa bí mật cho session (nên đặt khi triển khai thật)
    ANTHROPIC_API_KEY  Bật chatbot AI dùng Claude (không có thì chatbot dùng chế độ trả lời theo menu)
    CLAUDE_MODEL       Mặc định: claude-haiku-5-5
    DB_PATH            Đường dẫn file SQLite (mặc định: quan_an.db)
"""
import json
import os
import re
import secrets
import sqlite3
import unicodedata
import urllib.request
import urllib.error
from datetime import datetime
from functools import wraps
from urllib.parse import quote

from flask import (Flask, abort, flash, g, jsonify, redirect, render_template,
                   request, session, url_for)
from jinja2 import DictLoader
from werkzeug.security import check_password_hash, generate_password_hash

# --------------------------------------------------------------------------
# CẤU HÌNH
# --------------------------------------------------------------------------
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("DB_PATH", os.path.join(BASE_DIR, "quan_an.db"))
CLAUDE_MODEL = os.environ.get("CLAUDE_MODEL", "claude-haiku-5-5")

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY") or secrets.token_hex(32)
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax")

DEFAULT_SETTINGS = {
    "shop_name": "Quán Nhà Mình",
    "shop_address": "123 Nguyễn Huệ, Quận 1, TP.HCM",
    "shop_phone": "0900 000 000",
    "open_hours": "07:00 - 22:00 mỗi ngày",
    "vat_percent": "8",            # % VAT
    "takeaway_fee": "2000",        # phí bao bì cho đơn mang về (VNĐ)
    "bank_code": "VCB",            # mã ngân hàng theo VietQR (VCB, MB, ACB, TCB, BIDV, ...)
    "bank_account": "0123456789",
    "bank_account_name": "QUAN NHA MINH",
    "tables_count": "15",
}

SEED_MENU = [
    ("Phở bò tái", "Món chính", 55000, "🍜"),
    ("Cơm tấm sườn bì chả", "Món chính", 50000, "🍚"),
    ("Bún chả Hà Nội", "Món chính", 55000, "🍲"),
    ("Bánh mì thịt nướng", "Món chính", 25000, "🥖"),
    ("Gỏi cuốn tôm thịt (2 cuốn)", "Món ăn nhẹ", 30000, "🥗"),
    ("Chả giò (4 cuốn)", "Món ăn nhẹ", 35000, "🥟"),
    ("Khoai tây chiên", "Món ăn nhẹ", 30000, "🍟"),
    ("Cà phê sữa đá", "Đồ uống", 25000, "☕"),
    ("Cà phê đen đá", "Đồ uống", 20000, "☕"),
    ("Trà đào cam sả", "Đồ uống", 35000, "🍑"),
    ("Trà sữa trân châu", "Đồ uống", 38000, "🧋"),
    ("Nước cam ép", "Đồ uống", 35000, "🍊"),
    ("Sinh tố bơ", "Đồ uống", 40000, "🥑"),
    ("Chè khúc bạch", "Tráng miệng", 30000, "🍮"),
    ("Bánh flan", "Tráng miệng", 20000, "🍮"),
]

# --------------------------------------------------------------------------
# CƠ SỞ DỮ LIỆU
# --------------------------------------------------------------------------
def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    db = sqlite3.connect(DB_PATH)
    db.row_factory = sqlite3.Row
    db.executescript(
        """
        CREATE TABLE IF NOT EXISTS menu(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            category TEXT NOT NULL,
            price INTEGER NOT NULL CHECK(price >= 0),
            emoji TEXT DEFAULT '🍽️',
            available INTEGER NOT NULL DEFAULT 1
        );
        CREATE TABLE IF NOT EXISTS orders(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code TEXT UNIQUE NOT NULL,
            order_type TEXT NOT NULL,            -- dine_in | takeaway
            table_no TEXT DEFAULT '',
            customer_note TEXT DEFAULT '',
            items TEXT NOT NULL,                 -- JSON
            subtotal INTEGER NOT NULL,
            fee INTEGER NOT NULL DEFAULT 0,
            vat INTEGER NOT NULL DEFAULT 0,
            total INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'new',  -- new | preparing | done | cancelled
            paid INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            paid_at TEXT
        );
        CREATE TABLE IF NOT EXISTS settings(
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS admins(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL
        );
        """
    )
    for k, v in DEFAULT_SETTINGS.items():
        db.execute("INSERT OR IGNORE INTO settings(key,value) VALUES(?,?)", (k, v))
    if db.execute("SELECT COUNT(*) FROM menu").fetchone()[0] == 0:
        db.executemany("INSERT INTO menu(name,category,price,emoji) VALUES(?,?,?,?)", SEED_MENU)
    if db.execute("SELECT COUNT(*) FROM admins").fetchone()[0] == 0:
        user = os.environ.get("ADMIN_USER", "admin")
        pwd = os.environ.get("ADMIN_PASSWORD", "admin123")
        db.execute("INSERT INTO admins(username,password_hash) VALUES(?,?)",
                   (user, generate_password_hash(pwd)))
    db.commit()
    db.close()


def get_settings():
    rows = get_db().execute("SELECT key,value FROM settings").fetchall()
    s = dict(DEFAULT_SETTINGS)
    s.update({r["key"]: r["value"] for r in rows})
    return s


def to_int(v, default=0, lo=None, hi=None):
    try:
        n = int(float(str(v).replace(",", "").replace(".", "").strip() or default))
    except (ValueError, TypeError):
        n = default
    if lo is not None:
        n = max(lo, n)
    if hi is not None:
        n = min(hi, n)
    return n


def now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# --------------------------------------------------------------------------
# TIỆN ÍCH: tiền tệ, QR, tính hóa đơn
# --------------------------------------------------------------------------
@app.template_filter("vnd")
def vnd(n):
    try:
        return f"{int(n):,}".replace(",", ".") + " đ"
    except (ValueError, TypeError):
        return "0 đ"


@app.template_filter("fromjson")
def fromjson(s):
    try:
        return json.loads(s)
    except (ValueError, TypeError):
        return []


@app.template_filter("dt")
def dt_filter(s):
    try:
        return datetime.strptime(s, "%Y-%m-%d %H:%M:%S").strftime("%H:%M %d/%m/%Y")
    except (ValueError, TypeError):
        return s or ""


def vietqr_url(cfg, amount, content):
    """Tạo ảnh QR chuẩn VietQR (quét bằng mọi app ngân hàng) – ảnh được tải trực tiếp từ img.vietqr.io."""
    content = re.sub(r"[^A-Za-z0-9 ]", "", content)[:50]
    return (
        f"https://img.vietqr.io/image/{quote(cfg['bank_code'])}-{quote(cfg['bank_account'])}-compact2.png"
        f"?amount={int(amount)}&addInfo={quote(content)}&accountName={quote(cfg['bank_account_name'])}"
    )


def compute_totals(subtotal, order_type, cfg):
    fee = to_int(cfg["takeaway_fee"], 0, 0) if order_type == "takeaway" and subtotal > 0 else 0
    vat_pct = to_int(cfg["vat_percent"], 0, 0, 100)
    vat = round((subtotal + fee) * vat_pct / 100)
    return fee, vat, subtotal + fee + vat


def next_order_code():
    db = get_db()
    prefix = datetime.now().strftime("DH%y%m%d")
    n = db.execute("SELECT COUNT(*) FROM orders WHERE code LIKE ?", (prefix + "%",)).fetchone()[0] + 1
    code = f"{prefix}{n:03d}"
    while db.execute("SELECT 1 FROM orders WHERE code=?", (code,)).fetchone():
        n += 1
        code = f"{prefix}{n:03d}"
    return code


def order_to_dict(row, cfg):
    d = dict(row)
    d["items"] = json.loads(d["items"])
    d["qr_url"] = vietqr_url(cfg, d["total"], d["code"]) if not d["paid"] else ""
    return d


# --------------------------------------------------------------------------
# ĐĂNG NHẬP ADMIN + CSRF
# --------------------------------------------------------------------------
LOGIN_ATTEMPTS = {}  # ip -> (số lần, thời điểm đầu)


def admin_required(f):
    @wraps(f)
    def wrapper(*a, **kw):
        if not session.get("admin"):
            return redirect(url_for("admin_login", next=request.path))
        return f(*a, **kw)
    return wrapper


def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_hex(16)
    return session["csrf"]


app.jinja_env.globals["csrf_token"] = csrf_token


@app.before_request
def csrf_protect():
    if request.method == "POST" and request.path.startswith("/admin"):
        if request.form.get("csrf") != session.get("csrf"):
            abort(400, "CSRF token không hợp lệ. Hãy tải lại trang.")


def too_many_attempts(ip):
    rec = LOGIN_ATTEMPTS.get(ip)
    if not rec:
        return False
    count, first = rec
    if (datetime.now() - first).total_seconds() > 600:
        LOGIN_ATTEMPTS.pop(ip, None)
        return False
    return count >= 5


# --------------------------------------------------------------------------
# TRANG KHÁCH / NHÂN VIÊN (không cần đăng nhập)
# --------------------------------------------------------------------------
@app.route("/")
def index():
    db = get_db()
    menu = [dict(r) for r in db.execute(
        "SELECT id,name,category,price,emoji,available FROM menu ORDER BY category,name")]
    cfg = get_settings()
    public_cfg = {k: cfg[k] for k in ("shop_name", "vat_percent", "takeaway_fee", "tables_count")}
    return render_template("order.html", menu=menu, cfg=cfg, public_cfg=public_cfg)


@app.route("/api/menu")
def api_menu():
    """Giá luôn lấy mới nhất từ DB -> admin cập nhật giá là có hiệu lực ngay."""
    rows = get_db().execute(
        "SELECT id,name,category,price,emoji,available FROM menu ORDER BY category,name").fetchall()
    return jsonify([dict(r) for r in rows])


@app.route("/api/orders", methods=["POST"])
def api_create_order():
    data = request.get_json(silent=True) or {}
    cfg = get_settings()
    db = get_db()

    order_type = data.get("order_type")
    if order_type not in ("dine_in", "takeaway"):
        return jsonify(ok=False, error="Vui lòng chọn ăn tại quầy hoặc mang về."), 400

    table_no = str(data.get("table_no", "")).strip()[:10]
    if order_type == "dine_in" and not table_no:
        return jsonify(ok=False, error="Vui lòng nhập số bàn / số thứ tự tại quầy."), 400

    raw_items = data.get("items") or []
    if not isinstance(raw_items, list) or not raw_items:
        return jsonify(ok=False, error="Giỏ hàng đang trống."), 400

    items, subtotal = [], 0
    for it in raw_items[:60]:
        try:
            mid, qty = int(it.get("id")), int(it.get("qty"))
        except (ValueError, TypeError, AttributeError):
            continue
        if qty < 1 or qty > 99:
            continue
        row = db.execute("SELECT * FROM menu WHERE id=?", (mid,)).fetchone()
        if not row or not row["available"]:
            return jsonify(ok=False, error="Có món đã hết hoặc không còn trong menu. Vui lòng tải lại trang."), 400
        items.append({"id": row["id"], "name": row["name"], "price": row["price"], "qty": qty})
        subtotal += row["price"] * qty  # tính theo giá server, không tin giá từ trình duyệt
    if not items:
        return jsonify(ok=False, error="Giỏ hàng không hợp lệ."), 400

    fee, vat, total = compute_totals(subtotal, order_type, cfg)
    code = next_order_code()
    cur = db.execute(
        """INSERT INTO orders(code,order_type,table_no,customer_note,items,subtotal,fee,vat,total,created_at)
           VALUES(?,?,?,?,?,?,?,?,?,?)""",
        (code, order_type, table_no if order_type == "dine_in" else "",
         str(data.get("note", "")).strip()[:200], json.dumps(items, ensure_ascii=False),
         subtotal, fee, vat, total, now_str()))
    db.commit()
    row = db.execute("SELECT * FROM orders WHERE id=?", (cur.lastrowid,)).fetchone()
    return jsonify(ok=True, order=order_to_dict(row, cfg))


@app.route("/api/orders/<int:oid>")
def api_get_order(oid):
    row = get_db().execute("SELECT * FROM orders WHERE id=?", (oid,)).fetchone()
    if not row:
        return jsonify(ok=False), 404
    return jsonify(ok=True, order=order_to_dict(row, get_settings()))


@app.route("/invoice/<int:oid>")
def invoice(oid):
    row = get_db().execute("SELECT * FROM orders WHERE id=?", (oid,)).fetchone()
    if not row:
        abort(404)
    cfg = get_settings()
    return render_template("invoice.html", o=order_to_dict(row, cfg), cfg=cfg)


# ---- Màn hình đơn hàng cho nhân viên (không đăng nhập) ----
@app.route("/orders")
def staff_orders():
    return render_template("orders.html", cfg=get_settings())


@app.route("/api/active-orders")
def api_active_orders():
    cfg = get_settings()
    rows = get_db().execute(
        """SELECT * FROM orders
           WHERE status IN ('new','preparing','done') AND NOT (paid=1 AND status='done')
           ORDER BY id DESC LIMIT 100""").fetchall()
    return jsonify([order_to_dict(r, cfg) for r in rows])


@app.route("/api/orders/<int:oid>/update", methods=["POST"])
def api_update_order(oid):
    """Nhân viên đổi trạng thái chế biến / xác nhận đã thanh toán."""
    data = request.get_json(silent=True) or {}
    db = get_db()
    row = db.execute("SELECT * FROM orders WHERE id=?", (oid,)).fetchone()
    if not row or row["status"] == "cancelled":
        return jsonify(ok=False, error="Không tìm thấy đơn."), 404
    if data.get("status") in ("new", "preparing", "done"):
        db.execute("UPDATE orders SET status=? WHERE id=?", (data["status"], oid))
    if data.get("paid") is True and not row["paid"]:
        db.execute("UPDATE orders SET paid=1, paid_at=? WHERE id=?", (now_str(), oid))
    db.commit()
    return jsonify(ok=True)


# --------------------------------------------------------------------------
# CHATBOT AI
# --------------------------------------------------------------------------
def strip_accents(s):
    s = unicodedata.normalize("NFD", s.lower())
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    return s.replace("đ", "d")


def menu_text(db):
    rows = db.execute("SELECT name,category,price,available FROM menu ORDER BY category,name").fetchall()
    lines, cat = [], None
    for r in rows:
        if r["category"] != cat:
            cat = r["category"]
            lines.append(f"\n[{cat}]")
        lines.append(f"- {r['name']}: {vnd(r['price'])}" + ("" if r["available"] else " (TẠM HẾT)"))
    return "\n".join(lines)


def rule_based_reply(msg, db, cfg):
    q = strip_accents(msg)
    rows = db.execute("SELECT name,category,price,available FROM menu ORDER BY category,name").fetchall()

    # Hỏi giá một món cụ thể
    stop = {"gia", "bao", "nhieu", "tien", "con", "khong", "het", "chua", "mon", "the", "nao", "co", "la",
            "cho", "toi", "minh", "ban", "va", "hay", "da", "de", "xin", "oi", "a", "nhe", "vay"}
    qtokens = [t for t in re.findall(r"\w+", q) if t not in stop]
    scored = []
    for r in rows:
        ntokens = re.findall(r"\w+", strip_accents(r["name"]))
        score = sum(1 for t in qtokens if t in ntokens)
        if score >= 2 or (score == 1 and any(t in ntokens and len(t) >= 4 for t in qtokens)):
            scored.append((score, r))
    best = max((s for s, _ in scored), default=0)
    pick = [r for s, r in scored if s == best][:4]
    if pick and any(k in q for k in ("gia", "bao nhieu", "nhieu tien", "con khong", "het chua", "mon", "tien")):
        return "\n".join(
            f"• {r['name']}: {vnd(r['price'])}" + ("" if r["available"] else " (tạm hết)") for r in pick)

    if any(k in q for k in ("menu", "thuc don", "co mon gi", "mon gi", "an gi")):
        out, cat = [], None
        for r in rows:
            if not r["available"]:
                continue
            if r["category"] != cat:
                cat = r["category"]
                out.append(f"\n{cat}:")
            out.append(f"• {r['name']} – {vnd(r['price'])}")
        return "Thực đơn hôm nay của quán:" + "\n".join(out)

    if any(k in q for k in ("goi y", "de xuat", "ngon", "nen an", "nen uong", "best")):
        mains = [r for r in rows if r["category"] == "Món chính" and r["available"]]
        drinks = [r for r in rows if r["category"] == "Đồ uống" and r["available"]]
        s = "Mình gợi ý bạn thử"
        if mains:
            s += f" {mains[0]['name']} ({vnd(mains[0]['price'])})"
        if drinks:
            s += f" kèm {drinks[0]['name']} ({vnd(drinks[0]['price'])})"
        return s + ". Bạn thích món nước hay món khô để mình gợi ý thêm?"

    if any(k in q for k in ("mang ve", "take away", "takeaway", "an tai", "tai quay")):
        return (f"Quán phục vụ cả ăn tại quầy và mang về. Đơn mang về tính thêm phí bao bì "
                f"{vnd(cfg['takeaway_fee'])}. Bạn chọn hình thức ở khung 'Hình thức' bên phải màn hình gọi món nhé.")
    if any(k in q for k in ("thanh toan", "qr", "chuyen khoan", "tra tien", "momo", "vnpay")):
        return ("Sau khi bấm 'Tạo hóa đơn', màn hình sẽ hiện mã QR VietQR đã điền sẵn số tiền và nội dung. "
                "Bạn mở app ngân hàng bất kỳ, quét mã và xác nhận là xong. Nhân viên sẽ xác nhận đã nhận tiền.")
    if any(k in q for k in ("vat", "thue", "hoa don")):
        return f"Hóa đơn đã bao gồm VAT {cfg['vat_percent']}% (hiển thị rõ ở phần tổng tiền)."
    if any(k in q for k in ("gio", "mo cua", "dong cua")):
        return f"Quán mở cửa: {cfg['open_hours']}."
    if any(k in q for k in ("dia chi", "o dau", "duong")):
        return f"Quán ở: {cfg['shop_address']}. Hotline: {cfg['shop_phone']}."
    if any(k in q for k in ("sdt", "so dien thoai", "hotline", "lien he")):
        return f"Hotline của quán: {cfg['shop_phone']}."
    if any(k in q for k in ("xin chao", "chao", "hello", "hi ", "alo")) or q.strip() in ("hi", "hello"):
        return f"Xin chào! Mình là trợ lý của {cfg['shop_name']}. Bạn cần xem menu, hỏi giá hay được gợi ý món ăn?"
    return ("Mình chưa hiểu rõ câu hỏi. Bạn thử hỏi: 'menu có gì', 'giá cà phê sữa', 'gợi ý món', "
            "'thanh toán thế nào', 'giờ mở cửa'… nhé!")


def claude_reply(msg, history, db, cfg):
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        return None
    system = (
        f"Bạn là trợ lý ảo thân thiện của quán '{cfg['shop_name']}' (F&B). Luôn trả lời bằng tiếng Việt, "
        f"ngắn gọn (tối đa ~5 câu), lịch sự. Chỉ dùng thông tin dưới đây, không bịa món hay giá. "
        f"Nếu không biết, mời khách hỏi nhân viên.\n"
        f"Địa chỉ: {cfg['shop_address']}. Hotline: {cfg['shop_phone']}. Giờ mở cửa: {cfg['open_hours']}.\n"
        f"VAT: {cfg['vat_percent']}%. Phí bao bì mang về: {vnd(cfg['takeaway_fee'])}.\n"
        f"Hình thức: ăn tại quầy hoặc mang về. Thanh toán bằng mã QR VietQR hiển thị sau khi tạo hóa đơn.\n"
        f"MENU HIỆN TẠI:{menu_text(db)}"
    )
    messages = []
    for h in (history or [])[-6:]:
        if h.get("role") in ("user", "assistant") and str(h.get("content", "")).strip():
            messages.append({"role": h["role"], "content": str(h["content"])[:1000]})
    messages.append({"role": "user", "content": msg})
    # API yêu cầu bắt đầu bằng user
    while messages and messages[0]["role"] != "user":
        messages.pop(0)
    payload = json.dumps({"model": CLAUDE_MODEL, "max_tokens": 400,
                          "system": system, "messages": messages}).encode("utf-8")
    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages", data=payload, method="POST",
        headers={"content-type": "application/json", "x-api-key": key,
                 "anthropic-version": "2023-06-01"})
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text").strip() or None
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, ValueError):
        return None


@app.route("/api/chat", methods=["POST"])
def api_chat():
    data = request.get_json(silent=True) or {}
    msg = str(data.get("message", "")).strip()[:500]
    if not msg:
        return jsonify(reply="Bạn muốn hỏi gì ạ?")
    db, cfg = get_db(), get_settings()
    reply = claude_reply(msg, data.get("history"), db, cfg) or rule_based_reply(msg, db, cfg)
    return jsonify(reply=reply)


# --------------------------------------------------------------------------
# ADMIN
# --------------------------------------------------------------------------
@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    if session.get("admin"):
        return redirect(url_for("admin_dashboard"))
    if request.method == "POST":
        ip = request.remote_addr or "?"
        if too_many_attempts(ip):
            flash("Bạn đã nhập sai quá nhiều lần. Vui lòng thử lại sau 10 phút.", "err")
            return render_template("login.html", cfg=get_settings())
        row = get_db().execute("SELECT * FROM admins WHERE username=?",
                               (request.form.get("username", "").strip(),)).fetchone()
        if row and check_password_hash(row["password_hash"], request.form.get("password", "")):
            LOGIN_ATTEMPTS.pop(ip, None)
            session.clear()
            session["admin"] = row["username"]
            csrf_token()
            nxt = request.args.get("next", "")
            return redirect(nxt if nxt.startswith("/admin") else url_for("admin_dashboard"))
        cnt, first = LOGIN_ATTEMPTS.get(ip, (0, datetime.now()))
        LOGIN_ATTEMPTS[ip] = (cnt + 1, first)
        flash("Sai tên đăng nhập hoặc mật khẩu.", "err")
    return render_template("login.html", cfg=get_settings())


@app.route("/admin/logout", methods=["POST"])
def admin_logout():
    session.clear()
    return redirect(url_for("admin_login"))


@app.route("/admin")
@admin_required
def admin_dashboard():
    db, cfg = get_db(), get_settings()
    today = datetime.now().strftime("%Y-%m-%d")
    stats = {
        "orders_today": db.execute("SELECT COUNT(*) FROM orders WHERE created_at LIKE ? AND status!='cancelled'",
                                   (today + "%",)).fetchone()[0],
        "revenue_today": db.execute("SELECT COALESCE(SUM(total),0) FROM orders WHERE paid=1 AND paid_at LIKE ?",
                                    (today + "%",)).fetchone()[0],
        "unpaid": db.execute("SELECT COUNT(*) FROM orders WHERE paid=0 AND status!='cancelled'").fetchone()[0],
        "revenue_all": db.execute("SELECT COALESCE(SUM(total),0) FROM orders WHERE paid=1").fetchone()[0],
    }
    # Món bán chạy (đơn đã thanh toán)
    counter = {}
    for r in db.execute("SELECT items FROM orders WHERE paid=1"):
        for it in json.loads(r["items"]):
            counter[it["name"]] = counter.get(it["name"], 0) + it["qty"]
    top = sorted(counter.items(), key=lambda x: -x[1])[:5]
    orders = db.execute("SELECT * FROM orders ORDER BY id DESC LIMIT 50").fetchall()
    return render_template("admin_dashboard.html", stats=stats, top=top, orders=orders, cfg=cfg)


@app.route("/admin/orders/<int:oid>/cancel", methods=["POST"])
@admin_required
def admin_cancel_order(oid):
    db = get_db()
    db.execute("UPDATE orders SET status='cancelled' WHERE id=? AND paid=0", (oid,))
    db.commit()
    flash("Đã hủy đơn (chỉ áp dụng cho đơn chưa thanh toán).", "ok")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/menu", methods=["GET", "POST"])
@admin_required
def admin_menu():
    db = get_db()
    if request.method == "POST":
        action = request.form.get("action")
        if action == "add":
            name = request.form.get("name", "").strip()[:80]
            cat = request.form.get("category", "").strip()[:40] or "Khác"
            if not name:
                flash("Tên món không được trống.", "err")
            else:
                db.execute("INSERT INTO menu(name,category,price,emoji) VALUES(?,?,?,?)",
                           (name, cat, to_int(request.form.get("price"), 0, 0, 100_000_000),
                            request.form.get("emoji", "").strip()[:4] or "🍽️"))
                db.commit()
                flash(f"Đã thêm món '{name}'.", "ok")
        elif action == "save":
            mid = to_int(request.form.get("id"))
            db.execute("UPDATE menu SET name=?, category=?, price=?, emoji=?, available=? WHERE id=?",
                       (request.form.get("name", "").strip()[:80] or "Món chưa đặt tên",
                        request.form.get("category", "").strip()[:40] or "Khác",
                        to_int(request.form.get("price"), 0, 0, 100_000_000),
                        request.form.get("emoji", "").strip()[:4] or "🍽️",
                        1 if request.form.get("available") else 0, mid))
            db.commit()
            flash("Đã cập nhật món / giá. Giá mới áp dụng ngay cho đơn tiếp theo.", "ok")
        elif action == "delete":
            db.execute("DELETE FROM menu WHERE id=?", (to_int(request.form.get("id")),))
            db.commit()
            flash("Đã xóa món.", "ok")
        return redirect(url_for("admin_menu"))
    items = db.execute("SELECT * FROM menu ORDER BY category,name").fetchall()
    cats = sorted({r["category"] for r in items})
    return render_template("admin_menu.html", items=items, cats=cats, cfg=get_settings())


@app.route("/admin/settings", methods=["GET", "POST"])
@admin_required
def admin_settings():
    db = get_db()
    if request.method == "POST":
        if request.form.get("action") == "password":
            new = request.form.get("new_password", "")
            cur = db.execute("SELECT * FROM admins WHERE username=?", (session["admin"],)).fetchone()
            if not check_password_hash(cur["password_hash"], request.form.get("old_password", "")):
                flash("Mật khẩu hiện tại không đúng.", "err")
            elif len(new) < 8:
                flash("Mật khẩu mới phải có ít nhất 8 ký tự.", "err")
            else:
                db.execute("UPDATE admins SET password_hash=? WHERE id=?",
                           (generate_password_hash(new), cur["id"]))
                db.commit()
                flash("Đã đổi mật khẩu.", "ok")
        else:
            for k in DEFAULT_SETTINGS:
                if k in request.form:
                    val = request.form[k].strip()[:200]
                    if k in ("vat_percent", "takeaway_fee", "tables_count"):
                        val = str(to_int(val, int(DEFAULT_SETTINGS[k]), 0, 100 if k == "vat_percent" else 10_000_000))
                    if k == "bank_code":
                        val = re.sub(r"[^A-Za-z0-9]", "", val).upper() or "VCB"
                    if k == "bank_account":
                        val = re.sub(r"[^0-9A-Za-z]", "", val)
                    db.execute("INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)", (k, val))
            db.commit()
            flash("Đã lưu cài đặt.", "ok")
        return redirect(url_for("admin_settings"))
    return render_template("admin_settings.html", cfg=get_settings(), user=session["admin"])


# --------------------------------------------------------------------------
# GIAO DIỆN (HTML/CSS/JS nhúng trong file)
# --------------------------------------------------------------------------
BASE_HTML = r"""<!doctype html>
<html lang="vi"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{% block title %}{{ cfg.shop_name }}{% endblock %}</title>
<style>
:root{--pri:#d9480f;--pri2:#f76707;--bg:#fff8f0;--card:#fff;--ink:#2b2118;--mut:#7a6a5c;--ok:#2f9e44;--err:#e03131;--line:#f1dfcf}
*{box-sizing:border-box}body{margin:0;font-family:system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;background:var(--bg);color:var(--ink)}
a{color:var(--pri);text-decoration:none}
header.top{background:linear-gradient(90deg,var(--pri),var(--pri2));color:#fff;padding:12px 20px;display:flex;align-items:center;gap:16px;flex-wrap:wrap}
header.top h1{margin:0;font-size:20px;flex:1}header.top nav a{color:#fff;margin-left:14px;font-weight:600;opacity:.95}
.wrap{max-width:1200px;margin:0 auto;padding:16px}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:16px;box-shadow:0 1px 3px rgba(0,0,0,.04)}
button,.btn{cursor:pointer;border:0;border-radius:10px;padding:9px 16px;font-size:15px;font-weight:600;background:var(--pri);color:#fff;display:inline-block}
button:hover,.btn:hover{background:var(--pri2)}button.ghost,.btn.ghost{background:#fff;color:var(--pri);border:1px solid var(--pri)}
button.ok{background:var(--ok)}button.danger{background:var(--err)}button.sm{padding:5px 10px;font-size:13px}
button:disabled{opacity:.5;cursor:not-allowed}
input,select,textarea{font:inherit;padding:8px 10px;border:1px solid #ddc9b6;border-radius:8px;background:#fff;max-width:100%}
label{font-size:13px;color:var(--mut);display:block;margin-bottom:3px}
.flash{padding:10px 14px;border-radius:8px;margin-bottom:12px}.flash.ok{background:#d3f9d8;color:#1b6a2c}.flash.err{background:#ffe3e3;color:#a61e1e}
table{width:100%;border-collapse:collapse}th,td{padding:8px;border-bottom:1px solid var(--line);text-align:left;vertical-align:middle}th{font-size:13px;color:var(--mut)}
.badge{padding:2px 9px;border-radius:99px;font-size:12px;font-weight:700;display:inline-block}
.b-new{background:#fff3bf;color:#8a6d00}.b-preparing{background:#d0ebff;color:#0b5394}.b-done{background:#d3f9d8;color:#1b6a2c}.b-cancelled{background:#eee;color:#666}.b-paid{background:#d3f9d8;color:#1b6a2c}.b-unpaid{background:#ffe3e3;color:#a61e1e}
/* Chatbot */
#chat-btn{position:fixed;right:18px;bottom:18px;width:58px;height:58px;border-radius:50%;font-size:26px;padding:0;box-shadow:0 4px 14px rgba(0,0,0,.25);z-index:50}
#chat-box{position:fixed;right:18px;bottom:88px;width:340px;max-width:calc(100vw - 36px);height:440px;max-height:calc(100vh - 110px);background:#fff;border-radius:16px;box-shadow:0 8px 30px rgba(0,0,0,.25);display:none;flex-direction:column;overflow:hidden;z-index:50}
#chat-box.open{display:flex}#chat-head{background:var(--pri);color:#fff;padding:10px 14px;font-weight:700;display:flex;justify-content:space-between}
#chat-head span{cursor:pointer}#chat-log{flex:1;overflow-y:auto;padding:10px;background:#fffaf5;display:flex;flex-direction:column;gap:8px}
.msg{max-width:85%;padding:8px 12px;border-radius:14px;white-space:pre-wrap;font-size:14px;line-height:1.4}
.msg.bot{background:#fff;border:1px solid var(--line);align-self:flex-start}.msg.me{background:var(--pri);color:#fff;align-self:flex-end}
#chat-form{display:flex;gap:6px;padding:8px;border-top:1px solid var(--line)}#chat-form input{flex:1}
.quick{display:flex;flex-wrap:wrap;gap:5px;padding:0 10px 8px;background:#fffaf5}.quick button{font-size:12px;padding:4px 9px}
@media print{header.top,#chat-btn,#chat-box,.noprint{display:none!important}body{background:#fff}.wrap{padding:0}.card{border:0;box-shadow:none}}
</style>
{% block head %}{% endblock %}
</head><body>
{% block body %}{% endblock %}

{% if not hide_chat %}
<button id="chat-btn" title="Chat với trợ lý AI" aria-label="Mở chatbot">💬</button>
<div id="chat-box" role="dialog" aria-label="Chatbot hỗ trợ">
  <div id="chat-head">🤖 Trợ lý {{ cfg.shop_name }}<span id="chat-close">✕</span></div>
  <div id="chat-log"></div>
  <div class="quick">
    <button class="ghost" data-q="Menu có món gì?">Menu</button>
    <button class="ghost" data-q="Gợi ý món ngon">Gợi ý món</button>
    <button class="ghost" data-q="Thanh toán thế nào?">Thanh toán</button>
    <button class="ghost" data-q="Giờ mở cửa?">Giờ mở cửa</button>
  </div>
  <form id="chat-form"><input id="chat-input" autocomplete="off" placeholder="Nhập câu hỏi..." maxlength="500"><button>Gửi</button></form>
</div>
<script>
(function(){
  const box=document.getElementById('chat-box'),log=document.getElementById('chat-log'),inp=document.getElementById('chat-input');
  let history=[];
  function add(text,who){const d=document.createElement('div');d.className='msg '+who;d.textContent=text;log.appendChild(d);log.scrollTop=log.scrollHeight;return d;}
  add('Xin chào! Mình là trợ lý AI của quán. Bạn muốn xem menu, hỏi giá hay cần gợi ý món?','bot');
  document.getElementById('chat-btn').onclick=()=>{box.classList.toggle('open');if(box.classList.contains('open'))inp.focus();};
  document.getElementById('chat-close').onclick=()=>box.classList.remove('open');
  async function send(text){
    add(text,'me');const wait=add('Đang trả lời...','bot');
    try{
      const r=await fetch('/api/chat',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({message:text,history})});
      const j=await r.json();wait.textContent=j.reply||'Xin lỗi, mình chưa trả lời được.';
      history.push({role:'user',content:text},{role:'assistant',content:wait.textContent});history=history.slice(-8);
    }catch(e){wait.textContent='Lỗi kết nối, vui lòng thử lại.';}
    log.scrollTop=log.scrollHeight;
  }
  document.getElementById('chat-form').onsubmit=e=>{e.preventDefault();const t=inp.value.trim();if(!t)return;inp.value='';send(t);};
  document.querySelectorAll('.quick button').forEach(b=>b.onclick=()=>send(b.dataset.q));
})();
</script>
{% endif %}
</body></html>"""

ORDER_HTML = r"""{% extends "base.html" %}
{% block title %}Gọi món - {{ cfg.shop_name }}{% endblock %}
{% block head %}<style>
.layout{display:grid;grid-template-columns:1fr 380px;gap:16px;align-items:start}
@media(max-width:900px){.layout{grid-template-columns:1fr}}
.tabs{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:12px}.tab{background:#fff;color:var(--pri);border:1px solid var(--pri)}.tab.active{background:var(--pri);color:#fff}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(160px,1fr));gap:12px}
.item{background:#fff;border:1px solid var(--line);border-radius:14px;padding:12px;text-align:center;cursor:pointer;transition:.15s;position:relative}
.item:hover{transform:translateY(-2px);box-shadow:0 4px 12px rgba(0,0,0,.1)}.item .e{font-size:38px}.item .n{font-weight:600;margin:6px 0 2px;min-height:38px}.item .p{color:var(--pri);font-weight:700}
.item.off{opacity:.45;cursor:not-allowed}.item .q{position:absolute;top:6px;right:8px;background:var(--pri);color:#fff;border-radius:99px;padding:1px 8px;font-size:12px;font-weight:700}
.cart{position:sticky;top:12px}.seg{display:flex;gap:8px;margin:8px 0}.seg label{flex:1;margin:0;cursor:pointer}
.seg input{display:none}.seg span{display:block;text-align:center;padding:9px;border:2px solid var(--line);border-radius:10px;font-weight:700;color:var(--ink)}
.seg input:checked+span{border-color:var(--pri);background:#fff1e6;color:var(--pri)}
.line{display:flex;align-items:center;gap:8px;padding:7px 0;border-bottom:1px dashed var(--line)}.line .nm{flex:1;font-size:14px}.line .qty{display:flex;align-items:center;gap:6px}
.qty button{padding:2px 9px;font-size:16px}.sum{margin-top:10px}.sum div{display:flex;justify-content:space-between;padding:3px 0}.sum .tot{font-size:20px;font-weight:800;color:var(--pri);border-top:2px solid var(--line);margin-top:4px;padding-top:8px}
.modal{position:fixed;inset:0;background:rgba(0,0,0,.55);display:none;align-items:center;justify-content:center;z-index:100;padding:12px}.modal.open{display:flex}
.modal .box{background:#fff;border-radius:16px;max-width:430px;width:100%;max-height:94vh;overflow:auto;padding:18px;text-align:center}
.modal img.qr{width:240px;height:auto;max-width:100%;border:1px solid var(--line);border-radius:10px}
.inv{text-align:left;font-size:14px;margin:8px 0}.inv .r{display:flex;justify-content:space-between;padding:2px 0}
</style>{% endblock %}
{% block body %}
<header class="top"><h1>🍜 {{ cfg.shop_name }}</h1>
<nav><a href="/">Gọi món</a><a href="/orders">Đơn hàng (nhân viên)</a><a href="/admin">Quản lý</a></nav></header>
<div class="wrap"><div class="layout">
  <section>
    <div class="card" style="margin-bottom:12px"><input id="search" placeholder="🔍 Tìm món..." style="width:100%"></div>
    <div class="tabs" id="tabs"></div>
    <div class="grid" id="grid"></div>
  </section>
  <aside class="cart card">
    <h3 style="margin:0 0 4px">🧾 Hóa đơn tạm tính</h3>
    <label>Hình thức</label>
    <div class="seg">
      <label><input type="radio" name="otype" value="dine_in" checked><span>🍽️ Ăn tại quầy</span></label>
      <label><input type="radio" name="otype" value="takeaway"><span>🥡 Mang về</span></label>
    </div>
    <div id="tablebox"><label for="table_no">Số bàn / số thứ tự tại quầy</label>
      <input id="table_no" style="width:100%" maxlength="10" placeholder="VD: 5"></div>
    <div id="lines" style="margin-top:8px"></div>
    <div class="sum">
      <div><span>Tạm tính</span><b id="s-sub">0 đ</b></div>
      <div id="row-fee" style="display:none"><span>Phí bao bì (mang về)</span><b id="s-fee">0 đ</b></div>
      <div><span>VAT ({{ cfg.vat_percent }}%)</span><b id="s-vat">0 đ</b></div>
      <div class="tot"><span>TỔNG CỘNG</span><span id="s-tot">0 đ</span></div>
    </div>
    <label style="margin-top:10px" for="note">Ghi chú</label>
    <input id="note" style="width:100%" maxlength="200" placeholder="Ít đường, không hành...">
    <div style="display:flex;gap:8px;margin-top:12px">
      <button class="ghost" id="clear" style="flex:1">Xóa hết</button>
      <button id="submit" style="flex:2" disabled>Tạo hóa đơn & QR</button>
    </div>
    <div id="err" style="color:var(--err);margin-top:8px;font-size:14px"></div>
  </aside>
</div></div>

<div class="modal" id="modal"><div class="box">
  <h2 style="margin:0">✅ Đã tạo hóa đơn</h2>
  <div id="m-code" style="color:var(--mut)"></div>
  <div class="inv" id="m-inv"></div>
  <div><b>Quét mã QR để thanh toán</b></div>
  <img class="qr" id="m-qr" alt="Mã QR thanh toán VietQR">
  <div style="font-size:13px;color:var(--mut);margin:6px 0">{{ cfg.bank_account_name }} • {{ cfg.bank_code }} • {{ cfg.bank_account }}<br>Nội dung CK đã được điền sẵn.</div>
  <div style="display:flex;gap:8px;justify-content:center;flex-wrap:wrap">
    <a class="btn ghost" id="m-print" target="_blank">🖨️ In hóa đơn</a>
    <button id="m-paid" class="ok">💵 Đã nhận tiền</button>
    <button id="m-new">Đơn mới</button>
  </div>
</div></div>

<script>
const CFG={{ public_cfg|tojson }};let MENU={{ menu|tojson }};
const cart={};let cat='Tất cả',cur=null;
const $=id=>document.getElementById(id);
const money=n=>Math.round(n).toString().replace(/\B(?=(\d{3})+(?!\d))/g,'.')+' đ';
const esc=s=>String(s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const otype=()=>document.querySelector('input[name=otype]:checked').value;

function renderTabs(){
  const cats=['Tất cả',...new Set(MENU.map(m=>m.category))];
  $('tabs').innerHTML=cats.map(c=>`<button class="tab ${c===cat?'active':''}" data-c="${esc(c)}">${esc(c)}</button>`).join('');
  $('tabs').querySelectorAll('button').forEach(b=>b.onclick=()=>{cat=b.dataset.c;renderTabs();renderGrid();});
}
function renderGrid(){
  const q=$('search').value.trim().toLowerCase();
  const list=MENU.filter(m=>(cat==='Tất cả'||m.category===cat)&&m.name.toLowerCase().includes(q));
  $('grid').innerHTML=list.map(m=>`<div class="item ${m.available?'':'off'}" data-id="${m.id}">
    ${cart[m.id]?`<span class="q">${cart[m.id]}</span>`:''}<div class="e">${esc(m.emoji||'🍽️')}</div>
    <div class="n">${esc(m.name)}</div><div class="p">${m.available?money(m.price):'Tạm hết'}</div></div>`).join('')||'<p>Không tìm thấy món.</p>';
  $('grid').querySelectorAll('.item').forEach(el=>el.onclick=()=>{const m=MENU.find(x=>x.id==el.dataset.id);if(m&&m.available){cart[m.id]=(cart[m.id]||0)+1;update();}});
}
function totals(){
  let sub=0;for(const id in cart){const m=MENU.find(x=>x.id==id);if(m)sub+=m.price*cart[id];}
  const fee=(otype()==='takeaway'&&sub>0)?+CFG.takeaway_fee:0;
  const vat=Math.round((sub+fee)*(+CFG.vat_percent)/100);
  return {sub,fee,vat,tot:sub+fee+vat};
}
function update(){
  const ids=Object.keys(cart).filter(id=>cart[id]>0&&MENU.find(m=>m.id==id));
  $('lines').innerHTML=ids.map(id=>{const m=MENU.find(x=>x.id==id);return `<div class="line"><div class="nm">${esc(m.name)}<br><small style="color:var(--mut)">${money(m.price)}</small></div>
    <div class="qty"><button class="sm" data-a="-" data-id="${id}">−</button><b>${cart[id]}</b><button class="sm" data-a="+" data-id="${id}">+</button></div>
    <b style="min-width:84px;text-align:right">${money(m.price*cart[id])}</b></div>`}).join('')||'<p style="color:var(--mut)">Chưa chọn món nào.</p>';
  $('lines').querySelectorAll('button').forEach(b=>b.onclick=()=>{const id=b.dataset.id;cart[id]+=b.dataset.a==='+'?1:-1;if(cart[id]<=0)delete cart[id];update();});
  const t=totals();
  $('s-sub').textContent=money(t.sub);$('s-fee').textContent=money(t.fee);$('s-vat').textContent=money(t.vat);$('s-tot').textContent=money(t.tot);
  $('row-fee').style.display=t.fee?'flex':'none';
  $('tablebox').style.display=otype()==='dine_in'?'block':'none';
  $('submit').disabled=!ids.length;
  renderGrid();
}
document.querySelectorAll('input[name=otype]').forEach(r=>r.onchange=update);
$('search').oninput=renderGrid;
$('clear').onclick=()=>{for(const k in cart)delete cart[k];update();};

$('submit').onclick=async()=>{
  $('err').textContent='';$('submit').disabled=true;
  const items=Object.keys(cart).map(id=>({id:+id,qty:cart[id]}));
  try{
    const r=await fetch('/api/orders',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({order_type:otype(),table_no:$('table_no').value,note:$('note').value,items})});
    const j=await r.json();
    if(!j.ok){$('err').textContent=j.error||'Có lỗi xảy ra.';await refreshMenu();$('submit').disabled=false;return;}
    showInvoice(j.order);
  }catch(e){$('err').textContent='Lỗi kết nối máy chủ.';$('submit').disabled=false;}
};
function showInvoice(o){
  cur=o;$('m-code').textContent='Mã đơn: '+o.code+' • '+(o.order_type==='dine_in'?'Ăn tại quầy - bàn '+o.table_no:'Mang về');
  $('m-inv').innerHTML=o.items.map(i=>`<div class="r"><span>${esc(i.name)} × ${i.qty}</span><span>${money(i.price*i.qty)}</span></div>`).join('')
   +`<hr><div class="r"><span>Tạm tính</span><span>${money(o.subtotal)}</span></div>`
   +(o.fee?`<div class="r"><span>Phí bao bì</span><span>${money(o.fee)}</span></div>`:'')
   +`<div class="r"><span>VAT</span><span>${money(o.vat)}</span></div>`
   +`<div class="r" style="font-size:18px;font-weight:800;color:var(--pri)"><span>TỔNG</span><span>${money(o.total)}</span></div>`;
  $('m-qr').src=o.qr_url;$('m-print').href='/invoice/'+o.id;$('m-paid').style.display='';$('modal').classList.add('open');
}
$('m-paid').onclick=async()=>{
  if(!cur||!confirm('Xác nhận đã nhận đủ '+money(cur.total)+' ?'))return;
  await fetch('/api/orders/'+cur.id+'/update',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({paid:true})});
  $('m-paid').style.display='none';$('m-qr').style.opacity=.25;alert('Đã ghi nhận thanh toán. Cảm ơn quý khách!');
};
$('m-new').onclick=()=>{$('modal').classList.remove('open');$('m-qr').style.opacity=1;for(const k in cart)delete cart[k];$('note').value='';$('table_no').value='';update();};
async function refreshMenu(){try{MENU=await (await fetch('/api/menu')).json();for(const id in cart){const m=MENU.find(x=>x.id==id);if(!m||!m.available)delete cart[id];}renderTabs();update();}catch(e){}}
setInterval(()=>{if(!$('modal').classList.contains('open'))refreshMenu();},30000); // tự cập nhật giá mới từ admin
renderTabs();update();
</script>
{% endblock %}"""

INVOICE_HTML = r"""{% extends "base.html" %}
{% set hide_chat = true %}
{% block title %}Hóa đơn {{ o.code }}{% endblock %}
{% block body %}
<header class="top noprint"><h1>🧾 Hóa đơn {{ o.code }}</h1><nav><a href="/">← Về trang gọi món</a></nav></header>
<div class="wrap" style="max-width:420px"><div class="card" style="text-align:center">
  <h2 style="margin:0">{{ cfg.shop_name }}</h2>
  <div style="font-size:13px;color:var(--mut)">{{ cfg.shop_address }}<br>ĐT: {{ cfg.shop_phone }}</div>
  <hr><h3 style="margin:6px 0">HÓA ĐƠN BÁN HÀNG</h3>
  <div style="font-size:13px;text-align:left">Mã đơn: <b>{{ o.code }}</b><br>Thời gian: {{ o.created_at|dt }}<br>
  Hình thức: <b>{% if o.order_type=='dine_in' %}Ăn tại quầy – bàn {{ o.table_no }}{% else %}Mang về{% endif %}</b>
  {% if o.customer_note %}<br>Ghi chú: {{ o.customer_note }}{% endif %}</div>
  <table style="margin-top:8px;font-size:14px"><tr><th>Món</th><th>SL</th><th style="text-align:right">T.tiền</th></tr>
  {% for i in o['items'] %}<tr><td>{{ i.name }}<br><small>{{ i.price|vnd }}</small></td><td>{{ i.qty }}</td><td style="text-align:right">{{ (i.price*i.qty)|vnd }}</td></tr>{% endfor %}</table>
  <div style="text-align:right;margin-top:8px">Tạm tính: {{ o.subtotal|vnd }}<br>
  {% if o.fee %}Phí bao bì: {{ o.fee|vnd }}<br>{% endif %}VAT ({{ cfg.vat_percent }}%): {{ o.vat|vnd }}<br>
  <b style="font-size:20px;color:var(--pri)">TỔNG: {{ o.total|vnd }}</b></div>
  <hr>
  {% if o.paid %}<h3 style="color:var(--ok)">✅ ĐÃ THANH TOÁN</h3><small>{{ o.paid_at|dt }}</small>
  {% else %}<b>Quét QR để thanh toán</b><br><img src="{{ o.qr_url }}" alt="QR thanh toán" style="width:230px;max-width:100%">
  <div style="font-size:12px;color:var(--mut)">{{ cfg.bank_account_name }} • {{ cfg.bank_code }} • {{ cfg.bank_account }}</div>{% endif %}
  <p style="font-size:13px">Cảm ơn quý khách – Hẹn gặp lại! ❤️</p>
  <button class="noprint" onclick="window.print()">🖨️ In hóa đơn</button>
</div></div>
{% endblock %}"""

ORDERS_HTML = r"""{% extends "base.html" %}
{% set hide_chat = true %}
{% block title %}Đơn hàng - {{ cfg.shop_name }}{% endblock %}
{% block head %}<style>.cols{display:grid;grid-template-columns:repeat(auto-fill,minmax(290px,1fr));gap:14px}
.oc{border-left:6px solid var(--pri)}.oc.paid{border-left-color:var(--ok)}.oc h3{margin:0 0 4px}.oc ul{padding-left:18px;margin:6px 0}.acts{display:flex;gap:6px;flex-wrap:wrap;margin-top:8px}</style>{% endblock %}
{% block body %}
<header class="top"><h1>👨‍🍳 Đơn hàng đang xử lý</h1><nav><a href="/">Gọi món</a><a href="/admin">Quản lý</a></nav></header>
<div class="wrap"><div id="list" class="cols"></div><p id="empty" style="display:none;text-align:center;color:var(--mut)">Chưa có đơn nào.</p></div>
<script>
const money=n=>Math.round(n).toString().replace(/\B(?=(\d{3})+(?!\d))/g,'.')+' đ';
const esc=s=>String(s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const ST={new:'Mới',preparing:'Đang làm',done:'Đã xong'};
async function upd(id,body){await fetch('/api/orders/'+id+'/update',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});load();}
async function load(){
  const list=await (await fetch('/api/active-orders')).json();
  document.getElementById('empty').style.display=list.length?'none':'block';
  document.getElementById('list').innerHTML=list.map(o=>`<div class="card oc ${o.paid?'paid':''}">
    <h3>${esc(o.code)} <span class="badge b-${o.status}">${ST[o.status]}</span> <span class="badge b-${o.paid?'paid':'unpaid'}">${o.paid?'Đã thanh toán':'Chưa thanh toán'}</span></h3>
    <div>${o.order_type==='dine_in'?'🍽️ Tại quầy – bàn <b>'+esc(o.table_no)+'</b>':'🥡 <b>Mang về</b>'} • <small>${esc(o.created_at.slice(11,16))}</small></div>
    <ul>${o.items.map(i=>`<li>${esc(i.name)} × <b>${i.qty}</b></li>`).join('')}</ul>
    ${o.customer_note?'<div>📝 '+esc(o.customer_note)+'</div>':''}
    <div><b>Tổng: ${money(o.total)}</b></div>
    <div class="acts">
      ${o.status==='new'?`<button class="sm" onclick="upd(${o.id},{status:'preparing'})">Bắt đầu làm</button>`:''}
      ${o.status==='preparing'?`<button class="sm ok" onclick="upd(${o.id},{status:'done'})">Đã xong</button>`:''}
      ${!o.paid?`<button class="sm ok" onclick="if(confirm('Đã nhận ${money(o.total)}?'))upd(${o.id},{paid:true})">💵 Đã thu tiền</button>`:''}
      <a class="btn ghost sm" href="/invoice/${o.id}" target="_blank">Hóa đơn / QR</a>
    </div></div>`).join('');
}
load();setInterval(load,8000);
</script>{% endblock %}"""

LOGIN_HTML = r"""{% extends "base.html" %}
{% set hide_chat = true %}
{% block title %}Đăng nhập quản lý{% endblock %}
{% block body %}
<div class="wrap" style="max-width:380px;margin-top:60px"><div class="card">
  <h2 style="margin-top:0">🔐 Đăng nhập quản lý</h2>
  {% with m = get_flashed_messages(with_categories=true) %}{% for c,t in m %}<div class="flash {{ c }}">{{ t }}</div>{% endfor %}{% endwith %}
  <form method="post"><label>Tên đăng nhập</label><input name="username" required autofocus style="width:100%">
  <label style="margin-top:10px">Mật khẩu</label><input name="password" type="password" required style="width:100%">
  <button style="width:100%;margin-top:14px">Đăng nhập</button></form>
  <p style="text-align:center"><a href="/">← Về trang gọi món</a></p>
</div></div>{% endblock %}"""

ADMIN_NAV = r"""<header class="top"><h1>⚙️ Quản lý – {{ cfg.shop_name }}</h1>
<nav><a href="/admin">Tổng quan</a><a href="/admin/menu">Menu & Giá</a><a href="/admin/settings">Cài đặt</a><a href="/">Trang gọi món</a>
<form method="post" action="/admin/logout" style="display:inline"><input type="hidden" name="csrf" value="{{ csrf_token() }}"><button class="ghost sm" style="margin-left:14px">Đăng xuất</button></form></nav></header>
<div class="wrap">{% with m = get_flashed_messages(with_categories=true) %}{% for c,t in m %}<div class="flash {{ c }}">{{ t }}</div>{% endfor %}{% endwith %}"""

ADMIN_DASH_HTML = r"""{% extends "base.html" %}{% set hide_chat = true %}{% block title %}Tổng quan{% endblock %}
{% block body %}""" + ADMIN_NAV + r"""
<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:12px;margin-bottom:16px">
  <div class="card"><small>Đơn hôm nay</small><h2 style="margin:4px 0">{{ stats.orders_today }}</h2></div>
  <div class="card"><small>Doanh thu hôm nay</small><h2 style="margin:4px 0;color:var(--ok)">{{ stats.revenue_today|vnd }}</h2></div>
  <div class="card"><small>Đơn chưa thanh toán</small><h2 style="margin:4px 0;color:var(--err)">{{ stats.unpaid }}</h2></div>
  <div class="card"><small>Tổng doanh thu</small><h2 style="margin:4px 0">{{ stats.revenue_all|vnd }}</h2></div>
</div>
<div class="card" style="margin-bottom:16px"><h3 style="margin-top:0">🏆 Món bán chạy</h3>
{% if top %}<ol>{% for n,q in top %}<li>{{ n }} – <b>{{ q }}</b> phần</li>{% endfor %}</ol>{% else %}<p>Chưa có dữ liệu.</p>{% endif %}</div>
<div class="card" style="overflow:auto"><h3 style="margin-top:0">Đơn gần đây</h3>
<table><tr><th>Mã</th><th>Thời gian</th><th>Hình thức</th><th>Tổng</th><th>Trạng thái</th><th>Thanh toán</th><th></th></tr>
{% for o in orders %}<tr><td><a href="/invoice/{{ o.id }}" target="_blank">{{ o.code }}</a></td><td>{{ o.created_at|dt }}</td>
<td>{% if o.order_type=='dine_in' %}Tại quầy (bàn {{ o.table_no }}){% else %}Mang về{% endif %}</td><td>{{ o.total|vnd }}</td>
<td><span class="badge b-{{ o.status }}">{{ o.status }}</span></td>
<td><span class="badge b-{{ 'paid' if o.paid else 'unpaid' }}">{{ 'Đã thanh toán' if o.paid else 'Chưa' }}</span></td>
<td>{% if not o.paid and o.status!='cancelled' %}<form method="post" action="/admin/orders/{{ o.id }}/cancel" onsubmit="return confirm('Hủy đơn này?')"><input type="hidden" name="csrf" value="{{ csrf_token() }}"><button class="danger sm">Hủy</button></form>{% endif %}</td></tr>
{% else %}<tr><td colspan="7">Chưa có đơn hàng.</td></tr>{% endfor %}</table></div></div>{% endblock %}"""

ADMIN_MENU_HTML = r"""{% extends "base.html" %}{% set hide_chat = true %}{% block title %}Menu & Giá{% endblock %}
{% block body %}""" + ADMIN_NAV + r"""
<div class="card" style="margin-bottom:16px"><h3 style="margin-top:0">➕ Thêm món mới</h3>
<form method="post" style="display:flex;gap:10px;flex-wrap:wrap;align-items:end"><input type="hidden" name="csrf" value="{{ csrf_token() }}"><input type="hidden" name="action" value="add">
<div><label>Tên món</label><input name="name" required></div>
<div><label>Danh mục</label><input name="category" list="cats" required placeholder="Đồ uống"></div>
<div><label>Giá (VNĐ)</label><input name="price" type="number" min="0" step="500" required style="width:120px"></div>
<div><label>Emoji</label><input name="emoji" style="width:60px" placeholder="🍜"></div>
<button>Thêm</button></form>
<datalist id="cats">{% for c in cats %}<option value="{{ c }}">{% endfor %}</datalist></div>
<div class="card" style="overflow:auto"><h3 style="margin-top:0">📋 Danh sách món & cập nhật giá</h3>
<table><tr><th>Emoji</th><th>Tên món</th><th>Danh mục</th><th>Giá (VNĐ)</th><th>Đang bán</th><th></th></tr>
{% for m in items %}<tr><form method="post"><input type="hidden" name="csrf" value="{{ csrf_token() }}"><input type="hidden" name="action" value="save"><input type="hidden" name="id" value="{{ m.id }}">
<td><input name="emoji" value="{{ m.emoji }}" style="width:55px"></td><td><input name="name" value="{{ m.name }}" style="width:100%;min-width:170px"></td>
<td><input name="category" value="{{ m.category }}" list="cats" style="width:130px"></td>
<td><input name="price" type="number" min="0" step="500" value="{{ m.price }}" style="width:110px"></td>
<td><input type="checkbox" name="available" value="1" {% if m.available %}checked{% endif %}></td>
<td style="white-space:nowrap"><button class="ok sm">Lưu</button>
<button class="danger sm" name="action" value="delete" onclick="return confirm('Xóa món {{ m.name|e }}?')" formnovalidate>Xóa</button></td></form></tr>{% endfor %}</table></div></div>{% endblock %}"""

ADMIN_SETTINGS_HTML = r"""{% extends "base.html" %}{% set hide_chat = true %}{% block title %}Cài đặt{% endblock %}
{% block body %}""" + ADMIN_NAV + r"""
<div class="card" style="margin-bottom:16px"><h3 style="margin-top:0">🏪 Thông tin quán, thuế & thanh toán QR</h3>
<form method="post" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:12px"><input type="hidden" name="csrf" value="{{ csrf_token() }}">
<div><label>Tên quán</label><input name="shop_name" value="{{ cfg.shop_name }}" style="width:100%"></div>
<div><label>Địa chỉ</label><input name="shop_address" value="{{ cfg.shop_address }}" style="width:100%"></div>
<div><label>Số điện thoại</label><input name="shop_phone" value="{{ cfg.shop_phone }}" style="width:100%"></div>
<div><label>Giờ mở cửa</label><input name="open_hours" value="{{ cfg.open_hours }}" style="width:100%"></div>
<div><label>VAT (%)</label><input name="vat_percent" type="number" min="0" max="100" value="{{ cfg.vat_percent }}" style="width:100%"></div>
<div><label>Phí bao bì mang về (VNĐ)</label><input name="takeaway_fee" type="number" min="0" value="{{ cfg.takeaway_fee }}" style="width:100%"></div>
<div><label>Mã ngân hàng VietQR (VCB, MB, ACB, TCB, BIDV...)</label><input name="bank_code" value="{{ cfg.bank_code }}" style="width:100%"></div>
<div><label>Số tài khoản</label><input name="bank_account" value="{{ cfg.bank_account }}" style="width:100%"></div>
<div><label>Tên chủ tài khoản (không dấu)</label><input name="bank_account_name" value="{{ cfg.bank_account_name }}" style="width:100%"></div>
<div style="grid-column:1/-1"><button>💾 Lưu cài đặt</button></div></form></div>
<div class="card"><h3 style="margin-top:0">🔑 Đổi mật khẩu ({{ user }})</h3>
<form method="post" style="display:flex;gap:10px;flex-wrap:wrap;align-items:end"><input type="hidden" name="csrf" value="{{ csrf_token() }}"><input type="hidden" name="action" value="password">
<div><label>Mật khẩu hiện tại</label><input type="password" name="old_password" required></div>
<div><label>Mật khẩu mới (≥ 8 ký tự)</label><input type="password" name="new_password" minlength="8" required></div><button>Đổi mật khẩu</button></form></div></div>{% endblock %}"""

app.jinja_loader = DictLoader({
    "base.html": BASE_HTML,
    "order.html": ORDER_HTML,
    "invoice.html": INVOICE_HTML,
    "orders.html": ORDERS_HTML,
    "login.html": LOGIN_HTML,
    "admin_dashboard.html": ADMIN_DASH_HTML,
    "admin_menu.html": ADMIN_MENU_HTML,
    "admin_settings.html": ADMIN_SETTINGS_HTML,
})

# --------------------------------------------------------------------------
init_db()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=False)
