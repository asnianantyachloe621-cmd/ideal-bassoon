import os
import uuid
import secrets
from datetime import datetime
from functools import wraps

from flask import Flask, render_template, request, redirect, url_for, session, jsonify, flash
from flask_socketio import SocketIO, join_room, leave_room, emit
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
import psycopg2
import psycopg2.extras
from psycopg2 import pool

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", secrets.token_hex(32))
app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024  # 5MB
app.config["UPLOAD_FOLDER"] = os.path.join(os.path.dirname(__file__), "static", "uploads")

ALLOWED_EXTENSIONS = {"jpg", "jpeg", "png"}
FEE = 1000

socketio = SocketIO(app, cors_allowed_origins="*", async_mode="eventlet")

# ── Database pool ──────────────────────────────────────────────────────────────
DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://localhost/escrow_db")
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql://", 1)

db_pool = psycopg2.pool.ThreadedConnectionPool(1, 10, DATABASE_URL)


def get_db():
    conn = db_pool.getconn()
    conn.autocommit = False
    return conn


def release_db(conn):
    db_pool.putconn(conn)


def query(sql, params=(), fetchone=False, fetchall=False, commit=False):
    conn = get_db()
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(sql, params)
            result = None
            if fetchone:
                result = cur.fetchone()
            elif fetchall:
                result = cur.fetchall()
            if commit:
                conn.commit()
            return result
    except Exception as e:
        conn.rollback()
        raise e
    finally:
        release_db(conn)


# ── DB Init ────────────────────────────────────────────────────────────────────
def init_db():
    conn = get_db()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    id SERIAL PRIMARY KEY,
                    username VARCHAR(80) UNIQUE NOT NULL,
                    email VARCHAR(120) UNIQUE NOT NULL,
                    password_hash TEXT NOT NULL,
                    role VARCHAR(20) DEFAULT 'buyer',
                    created_at TIMESTAMP DEFAULT NOW()
                );

                CREATE TABLE IF NOT EXISTS rooms (
                    id SERIAL PRIMARY KEY,
                    join_key VARCHAR(64) UNIQUE NOT NULL,
                    title VARCHAR(200),
                    buyer_id INTEGER REFERENCES users(id),
                    seller_id INTEGER REFERENCES users(id),
                    admin_id INTEGER REFERENCES users(id),
                    status VARCHAR(30) DEFAULT 'OPEN',
                    created_at TIMESTAMP DEFAULT NOW()
                );

                CREATE TABLE IF NOT EXISTS transactions (
                    id SERIAL PRIMARY KEY,
                    room_id INTEGER UNIQUE REFERENCES rooms(id),
                    amount NUMERIC(12,2),
                    fee NUMERIC(12,2) DEFAULT 1000,
                    total NUMERIC(12,2),
                    status VARCHAR(30) DEFAULT 'CREATED',
                    proof_image TEXT,
                    proof_amount NUMERIC(12,2),
                    proof_sender TEXT,
                    item_delivered BOOLEAN DEFAULT FALSE,
                    item_received BOOLEAN DEFAULT FALSE,
                    created_at TIMESTAMP DEFAULT NOW(),
                    updated_at TIMESTAMP DEFAULT NOW()
                );

                CREATE TABLE IF NOT EXISTS messages (
                    id SERIAL PRIMARY KEY,
                    room_id INTEGER REFERENCES rooms(id),
                    user_id INTEGER REFERENCES users(id),
                    username VARCHAR(80),
                    message TEXT NOT NULL,
                    is_bot BOOLEAN DEFAULT FALSE,
                    timestamp TIMESTAMP DEFAULT NOW()
                );

                CREATE TABLE IF NOT EXISTS logs (
                    id SERIAL PRIMARY KEY,
                    user_id INTEGER REFERENCES users(id),
                    action TEXT NOT NULL,
                    room_id INTEGER,
                    timestamp TIMESTAMP DEFAULT NOW()
                );
            """)
            # Create default admin
            cur.execute("SELECT id FROM users WHERE role='admin' LIMIT 1")
            if not cur.fetchone():
                admin_hash = generate_password_hash("admin123")
                cur.execute(
                    "INSERT INTO users (username, email, password_hash, role) VALUES (%s,%s,%s,'admin') ON CONFLICT DO NOTHING",
                    ("admin", "admin@escrow.com", admin_hash)
                )
            conn.commit()
    finally:
        release_db(conn)


# ── Helpers ────────────────────────────────────────────────────────────────────
def allowed_file(filename):
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS


def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if "user_id" not in session:
            return redirect(url_for("login"))
        return f(*args, **kwargs)
    return decorated


def admin_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if session.get("role") != "admin":
            flash("Admin access required.", "error")
            return redirect(url_for("dashboard"))
        return f(*args, **kwargs)
    return decorated


def log_action(user_id, action, room_id=None):
    query("INSERT INTO logs (user_id, action, room_id) VALUES (%s,%s,%s)",
          (user_id, action, room_id), commit=True)


def bot_message(room_id, message):
    query(
        "INSERT INTO messages (room_id, user_id, username, message, is_bot) VALUES (%s,NULL,'🤖 EscrowBot',%s,TRUE)",
        (room_id, message), commit=True
    )
    msg = {
        "username": "🤖 EscrowBot",
        "message": message,
        "is_bot": True,
        "timestamp": datetime.now().strftime("%H:%M")
    }
    socketio.emit("new_message", msg, room=str(room_id))


# ── Auth Routes ────────────────────────────────────────────────────────────────
@app.route("/")
def index():
    if "user_id" in session:
        return redirect(url_for("dashboard"))
    return redirect(url_for("login"))


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        email = request.form.get("email", "").strip()
        password = request.form.get("password", "")
        role = request.form.get("role", "buyer")
        if role not in ("buyer", "seller"):
            role = "buyer"
        if not username or not email or not password:
            flash("All fields required.", "error")
            return render_template("register.html")
        pw_hash = generate_password_hash(password)
        try:
            user = query(
                "INSERT INTO users (username, email, password_hash, role) VALUES (%s,%s,%s,%s) RETURNING id,username,role",
                (username, email, pw_hash, role), fetchone=True, commit=True
            )
            session["user_id"] = user["id"]
            session["username"] = user["username"]
            session["role"] = user["role"]
            return redirect(url_for("dashboard"))
        except Exception:
            flash("Username or email already taken.", "error")
    return render_template("register.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        user = query("SELECT * FROM users WHERE username=%s", (username,), fetchone=True)
        if user and check_password_hash(user["password_hash"], password):
            session["user_id"] = user["id"]
            session["username"] = user["username"]
            session["role"] = user["role"]
            return redirect(url_for("dashboard"))
        flash("Invalid credentials.", "error")
    return render_template("login.html")


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


# ── Dashboard ──────────────────────────────────────────────────────────────────
@app.route("/dashboard")
@login_required
def dashboard():
    uid = session["user_id"]
    role = session["role"]
    if role == "admin":
        rooms = query(
            """SELECT r.*, t.status as tx_status, t.amount,
                      b.username as buyer_name, s.username as seller_name
               FROM rooms r
               LEFT JOIN transactions t ON t.room_id=r.id
               LEFT JOIN users b ON b.id=r.buyer_id
               LEFT JOIN users s ON s.id=r.seller_id
               ORDER BY r.created_at DESC""",
            fetchall=True
        )
    else:
        rooms = query(
            """SELECT r.*, t.status as tx_status, t.amount,
                      b.username as buyer_name, s.username as seller_name
               FROM rooms r
               LEFT JOIN transactions t ON t.room_id=r.id
               LEFT JOIN users b ON b.id=r.buyer_id
               LEFT JOIN users s ON s.id=r.seller_id
               WHERE r.buyer_id=%s OR r.seller_id=%s
               ORDER BY r.created_at DESC""",
            (uid, uid), fetchall=True
        )
    return render_template("dashboard.html", rooms=rooms, role=role)


# ── Room Routes ────────────────────────────────────────────────────────────────
@app.route("/room/create", methods=["GET", "POST"])
@login_required
@admin_required
def create_room():
    if request.method == "POST":
        title = request.form.get("title", "").strip() or "Escrow Transaction"
        amount = float(request.form.get("amount", 0))
        join_key = secrets.token_urlsafe(16)
        uid = session["user_id"]
        room = query(
            "INSERT INTO rooms (join_key, title, admin_id) VALUES (%s,%s,%s) RETURNING id",
            (join_key, title, uid), fetchone=True, commit=True
        )
        rid = room["id"]
        total = amount + FEE
        query(
            "INSERT INTO transactions (room_id, amount, fee, total, status) VALUES (%s,%s,%s,%s,'CREATED')",
            (rid, amount, FEE, total), commit=True
        )
        bot_message(rid, f"🏠 Room '{title}' created. Share the join key to invite participants.")
        log_action(uid, f"Created room {rid}", rid)
        flash(f"Room created! Join Key: {join_key}", "success")
        return redirect(url_for("dashboard"))
    return render_template("create_room.html")


@app.route("/room/join", methods=["GET", "POST"])
@login_required
def join_room_view():
    if request.method == "POST":
        join_key = request.form.get("join_key", "").strip()
        uid = session["user_id"]
        role = session["role"]
        room = query("SELECT * FROM rooms WHERE join_key=%s", (join_key,), fetchone=True)
        if not room:
            flash("Invalid join key.", "error")
            return render_template("join_room.html")
        rid = room["id"]
        if room["buyer_id"] == uid or room["seller_id"] == uid:
            return redirect(url_for("room_view", join_key=join_key))
        if role == "buyer":
            if room["buyer_id"]:
                flash("Buyer slot already taken.", "error")
                return render_template("join_room.html")
            query("UPDATE rooms SET buyer_id=%s WHERE id=%s", (uid, rid), commit=True)
            bot_message(rid, f"👤 {session['username']} joined as Buyer.")
        elif role == "seller":
            if room["seller_id"]:
                flash("Seller slot already taken.", "error")
                return render_template("join_room.html")
            query("UPDATE rooms SET seller_id=%s WHERE id=%s", (uid, rid), commit=True)
            bot_message(rid, f"👤 {session['username']} joined as Seller.")
            # Check if both joined
            room2 = query("SELECT * FROM rooms WHERE id=%s", (rid,), fetchone=True)
            if room2["buyer_id"] and room2["seller_id"]:
                query("UPDATE transactions SET status='WAITING_PAYMENT' WHERE room_id=%s", (rid,), commit=True)
                bot_message(rid, "💳 Both parties joined. Waiting for buyer's payment.")
        log_action(uid, f"Joined room {rid}", rid)
        return redirect(url_for("room_view", join_key=join_key))
    return render_template("join_room.html")


@app.route("/room/<join_key>")
@login_required
def room_view(join_key):
    uid = session["user_id"]
    role = session["role"]
    room = query("SELECT * FROM rooms WHERE join_key=%s", (join_key,), fetchone=True)
    if not room:
        flash("Room not found.", "error")
        return redirect(url_for("dashboard"))
    rid = room["id"]
    if role != "admin" and room["buyer_id"] != uid and room["seller_id"] != uid:
        flash("Access denied.", "error")
        return redirect(url_for("dashboard"))
    tx = query("SELECT * FROM transactions WHERE room_id=%s", (rid,), fetchone=True)
    messages = query(
        "SELECT m.*, u.role FROM messages m LEFT JOIN users u ON u.id=m.user_id WHERE m.room_id=%s ORDER BY m.timestamp ASC",
        (rid,), fetchall=True
    )
    buyer = query("SELECT username FROM users WHERE id=%s", (room["buyer_id"],), fetchone=True) if room["buyer_id"] else None
    seller = query("SELECT username FROM users WHERE id=%s", (room["seller_id"],), fetchone=True) if room["seller_id"] else None
    return render_template("room.html", room=room, tx=tx, messages=messages,
                           buyer=buyer, seller=seller, join_key=join_key, fee=FEE)


# ── Payment Routes ─────────────────────────────────────────────────────────────
@app.route("/room/<join_key>/mark_payment", methods=["POST"])
@login_required
def mark_payment(join_key):
    uid = session["user_id"]
    room = query("SELECT * FROM rooms WHERE join_key=%s", (join_key,), fetchone=True)
    if not room or room["buyer_id"] != uid:
        return jsonify({"error": "Unauthorized"}), 403
    rid = room["id"]
    tx = query("SELECT * FROM transactions WHERE room_id=%s", (rid,), fetchone=True)
    if tx["status"] not in ("WAITING_PAYMENT", "REJECTED"):
        return jsonify({"error": "Invalid state"}), 400
    if "proof_image" not in request.files:
        return jsonify({"error": "No file"}), 400
    f = request.files["proof_image"]
    if not f or not allowed_file(f.filename):
        return jsonify({"error": "Invalid file type. JPG/PNG only."}), 400
    amount = float(request.form.get("amount", 0))
    sender = request.form.get("sender_name", "").strip()
    filename = secure_filename(f"{uuid.uuid4().hex}_{f.filename}")
    os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)
    f.save(os.path.join(app.config["UPLOAD_FOLDER"], filename))
    query(
        "UPDATE transactions SET proof_image=%s, proof_amount=%s, proof_sender=%s, status='VERIFYING', updated_at=NOW() WHERE room_id=%s",
        (filename, amount, sender, rid), commit=True
    )
    bot_message(rid, "📋 Payment proof submitted. Admin is reviewing your payment.")
    log_action(uid, "Payment proof submitted", rid)
    return jsonify({"ok": True})


@app.route("/room/<join_key>/deliver", methods=["POST"])
@login_required
def deliver_item(join_key):
    uid = session["user_id"]
    room = query("SELECT * FROM rooms WHERE join_key=%s", (join_key,), fetchone=True)
    if not room or room["seller_id"] != uid:
        return jsonify({"error": "Unauthorized"}), 403
    rid = room["id"]
    tx = query("SELECT * FROM transactions WHERE room_id=%s", (rid,), fetchone=True)
    if tx["status"] != "ESCROW_HELD":
        return jsonify({"error": "Payment not confirmed yet"}), 400
    query("UPDATE transactions SET item_delivered=TRUE, updated_at=NOW() WHERE room_id=%s", (rid,), commit=True)
    bot_message(rid, "📦 Seller has marked item as delivered. Buyer, please confirm receipt.")
    log_action(uid, "Item delivered", rid)
    return jsonify({"ok": True})


@app.route("/room/<join_key>/receive", methods=["POST"])
@login_required
def receive_item(join_key):
    uid = session["user_id"]
    room = query("SELECT * FROM rooms WHERE join_key=%s", (join_key,), fetchone=True)
    if not room or room["buyer_id"] != uid:
        return jsonify({"error": "Unauthorized"}), 403
    rid = room["id"]
    tx = query("SELECT * FROM transactions WHERE room_id=%s", (rid,), fetchone=True)
    if not tx["item_delivered"]:
        return jsonify({"error": "Seller hasn't delivered yet"}), 400
    query("UPDATE transactions SET item_received=TRUE, status='COMPLETED', updated_at=NOW() WHERE room_id=%s", (rid,), commit=True)
    bot_message(rid, "✅ Transaction completed successfully! Funds released to seller.")
    log_action(uid, "Item received - transaction complete", rid)
    return jsonify({"ok": True})


# ── Admin Routes ───────────────────────────────────────────────────────────────
@app.route("/admin")
@login_required
@admin_required
def admin_panel():
    verifying = query(
        """SELECT r.*, t.*, b.username as buyer_name, s.username as seller_name
           FROM rooms r
           JOIN transactions t ON t.room_id=r.id
           LEFT JOIN users b ON b.id=r.buyer_id
           LEFT JOIN users s ON s.id=r.seller_id
           WHERE t.status='VERIFYING'
           ORDER BY t.updated_at DESC""",
        fetchall=True
    )
    all_tx = query(
        """SELECT r.*, t.*, b.username as buyer_name, s.username as seller_name
           FROM rooms r
           JOIN transactions t ON t.room_id=r.id
           LEFT JOIN users b ON b.id=r.buyer_id
           LEFT JOIN users s ON s.id=r.seller_id
           ORDER BY t.updated_at DESC""",
        fetchall=True
    )
    logs = query(
        "SELECT l.*, u.username FROM logs l LEFT JOIN users u ON u.id=l.user_id ORDER BY l.timestamp DESC LIMIT 50",
        fetchall=True
    )
    return render_template("admin.html", verifying=verifying, all_tx=all_tx, logs=logs)


@app.route("/admin/confirm/<int:room_id>", methods=["POST"])
@login_required
@admin_required
def confirm_payment(room_id):
    query("UPDATE transactions SET status='ESCROW_HELD', updated_at=NOW() WHERE room_id=%s", (room_id,), commit=True)
    bot_message(room_id, "✅ Payment confirmed & secured in escrow. Seller, please deliver the item.")
    log_action(session["user_id"], "Admin confirmed payment", room_id)
    flash("Payment confirmed.", "success")
    return redirect(url_for("admin_panel"))


@app.route("/admin/reject/<int:room_id>", methods=["POST"])
@login_required
@admin_required
def reject_payment(room_id):
    query("UPDATE transactions SET status='REJECTED', proof_image=NULL, updated_at=NOW() WHERE room_id=%s", (room_id,), commit=True)
    bot_message(room_id, "❌ Payment rejected. Buyer, please retry with a valid payment proof.")
    log_action(session["user_id"], "Admin rejected payment", room_id)
    flash("Payment rejected.", "success")
    return redirect(url_for("admin_panel"))


# ── SocketIO ───────────────────────────────────────────────────────────────────
@socketio.on("join")
def on_join(data):
    room_id = data.get("room_id")
    join_room(str(room_id))


@socketio.on("send_message")
def on_message(data):
    if "user_id" not in session:
        return
    room_id = data.get("room_id")
    message = data.get("message", "").strip()
    if not message or len(message) > 1000:
        return
    uid = session["user_id"]
    username = session["username"]
    role = session["role"]
    room = query("SELECT * FROM rooms WHERE id=%s", (room_id,), fetchone=True)
    if not room:
        return
    if role != "admin" and room["buyer_id"] != uid and room["seller_id"] != uid:
        return
    query(
        "INSERT INTO messages (room_id, user_id, username, message) VALUES (%s,%s,%s,%s)",
        (room_id, uid, username, message), commit=True
    )
    emit("new_message", {
        "username": username,
        "message": message,
        "is_bot": False,
        "role": role,
        "timestamp": datetime.now().strftime("%H:%M")
    }, room=str(room_id))


if __name__ == "__main__":
    init_db()
    socketio.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
else:
    init_db()
