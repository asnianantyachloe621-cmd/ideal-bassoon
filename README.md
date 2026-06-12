# 🔐 EscrowVault

A full-stack middleman escrow web application built with Flask, WebSockets, and PostgreSQL.

## Tech Stack
- **Backend**: Flask (Python)
- **Real-time**: Flask-SocketIO (WebSockets)
- **Database**: PostgreSQL
- **Frontend**: HTML, CSS, JavaScript
- **Deployment**: Render (gunicorn + eventlet)

---

## 🚀 Deploy on Render (Recommended)

### Option A: One-click with render.yaml
1. Push this repo to GitHub
2. Go to [render.com](https://render.com) → New → Blueprint
3. Connect your repo — Render auto-reads `render.yaml`
4. It will create a PostgreSQL database + web service automatically
5. Click **Apply** — done!

### Option B: Manual setup
1. **Create PostgreSQL Database**
   - Render Dashboard → New → PostgreSQL
   - Name: `escrowvault-db`, Plan: Free
   - Copy the **Internal Database URL**

2. **Create Web Service**
   - Render Dashboard → New → Web Service
   - Connect your GitHub repo
   - Settings:
     - **Build Command**: `pip install -r requirements.txt`
     - **Start Command**: `gunicorn app:app --worker-class eventlet -w 1 --bind 0.0.0.0:$PORT`
     - **Environment**: Python 3

3. **Set Environment Variables**
   | Key | Value |
   |-----|-------|
   | `DATABASE_URL` | (paste your PostgreSQL Internal URL) |
   | `SECRET_KEY` | (any random 32-char string) |

4. Click **Deploy** — the app initializes the DB on first run.

---

## 🏃 Run Locally

```bash
# 1. Create virtual environment
python -m venv venv
source venv/bin/activate  # Windows: venv\Scripts\activate

# 2. Install dependencies
pip install -r requirements.txt

# 3. Set environment variables
export DATABASE_URL="postgresql://localhost/escrow_db"
export SECRET_KEY="your-secret-key-here"

# 4. Create local PostgreSQL database
createdb escrow_db

# 5. Run
python app.py
```

Visit `http://localhost:5000`

---

## 👥 Default Credentials
| Role | Username | Password |
|------|----------|----------|
| Admin | `admin` | `admin123` |

Register new users as Buyer or Seller via `/register`.

---

## 📋 Workflow

1. **Admin** logs in → Creates a room (sets item title + amount)
2. **Admin** shares the `join_key` with buyer and seller
3. **Buyer** joins with join key → sees payment instructions
4. **Seller** joins with join key
5. **Buyer** makes bank transfer → clicks "Mark Payment Sent" → uploads screenshot
6. **Admin** reviews proof → Confirms or Rejects
7. If confirmed: **Seller** clicks "Item Delivered"
8. **Buyer** clicks "Item Received" → Transaction completed, funds released

---

## 🗄️ Database Schema

| Table | Description |
|-------|-------------|
| `users` | Registered users with roles (admin/buyer/seller) |
| `rooms` | Escrow rooms with join keys |
| `transactions` | Transaction amounts, fees, status, payment proof |
| `messages` | Real-time chat messages per room |
| `logs` | Audit trail of all actions |

---

## 🔒 Security Features
- Password hashing (werkzeug)
- Session-based auth with server-side secret
- Room access controlled by join key
- Role-based route protection
- File upload validation (jpg/png, max 5MB)
- Parameterized SQL queries (psycopg2)
- Secure filenames (werkzeug `secure_filename`)

---

## 📂 Project Structure
```
escrow/
├── app.py                  # Main Flask application
├── requirements.txt
├── Procfile
├── render.yaml
├── templates/
│   ├── base.html
│   ├── login.html
│   ├── register.html
│   ├── dashboard.html
│   ├── create_room.html
│   ├── join_room.html
│   ├── room.html           # Chat + transaction panel
│   └── admin.html          # Admin dashboard
└── static/
    ├── css/main.css
    └── uploads/            # Payment proof images
```
