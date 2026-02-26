# 🔮 SecretMatch — Enterprise Anonymous Chat Platform

A **production-ready**, real-time anonymous matchmaking chat app built on Flask + Socket.IO with a premium glassmorphism UI.

---

## 🚀 Feature Matrix

| Feature | Status |
|---------|--------|
| Real-time anonymous 1:1 matching | ✅ |
| WebSocket ephemeral rooms | ✅ |
| Image / Video / Voice sharing | ✅ |
| WhatsApp-style 24h Status Stories | ✅ |
| WebRTC Video Calls (P2P) | ✅ |
| End-to-end room encryption (per-session) | ✅ |
| Emoji reactions + typing indicators | ✅ |
| Token economy (earn by chatting) | ✅ |
| XP + Leveling system | ✅ |
| Badge / Achievement system | ✅ |
| Match history | ✅ |
| Admin dashboard (live stats, ban, wipe) | ✅ |
| AI text moderation | ✅ (extend with OpenAI) |
| Terms of Service gate | ✅ |
| Password hashing (Werkzeug PBKDF2) | ✅ |
| CSRF protection | ✅ |
| Mobile-first PWA (installable) | ✅ |
| Dark glassmorphism UI | ✅ |
| Sticky input bar (keyboard-safe) | ✅ |
| PostgreSQL + SQLite support | ✅ |
| Render / Railway / Fly.io deploy | ✅ |

---

## 📂 Project Structure

```
secretmatch/
├── app.py                  # Main Flask + SocketIO app
├── requirements.txt
├── render.yaml             # One-click Render deploy
├── Procfile                # Heroku / Railway / Fly
├── templates/
│   ├── index.html          # Main PWA frontend
│   └── admin.html          # Admin dashboard
└── static/
    ├── manifest.json       # PWA manifest
    ├── sw.js               # Service Worker
    ├── uploads/            # Ephemeral media (auto-created)
    └── icons/              # App icons (add your own)
```

---

## ⚡ Local Setup

```bash
# 1. Clone / extract the project
cd secretmatch

# 2. Create virtual environment
python -m venv venv
source venv/bin/activate      # Windows: venv\Scripts\activate

# 3. Install dependencies
pip install -r requirements.txt

# 4. Set environment variables
cp .env.example .env
# Edit .env with your values

# 5. Run development server
python app.py
# → http://localhost:5000
```

**.env.example:**
```
SECRET_KEY=your-random-secret-key-here
ADMIN_PASSWORD=super_secure_admin_pass
DATABASE_URL=sqlite:///secretmatch.db
OPENAI_API_KEY=sk-...   # Optional: for AI moderation
PORT=5000
```

---

## ☁️ Deploy on Render (Recommended — Free Tier Available)

### Method 1: render.yaml (One-Click)
1. Push code to GitHub
2. Go to [render.com](https://render.com) → New → Blueprint
3. Connect your repo → Render reads `render.yaml` automatically
4. Set `ADMIN_PASSWORD` in Render dashboard → Environment
5. Deploy! Your app gets a `*.onrender.com` URL

### Method 2: Manual Web Service
1. Render dashboard → **New Web Service**
2. Connect GitHub repo
3. Settings:
   - **Runtime:** Python 3
   - **Build Command:** `pip install -r requirements.txt`
   - **Start Command:** `gunicorn -k eventlet -w 1 app:app --bind 0.0.0.0:$PORT --timeout 120`
4. Add PostgreSQL database → copy connection string → add as `DATABASE_URL` env var
5. Add other env vars: `SECRET_KEY`, `ADMIN_PASSWORD`

### Render Free Tier Notes:
- Free tier spins down after 15min inactivity (cold start ~30s)
- Upgrade to Starter ($7/mo) for always-on
- Free PostgreSQL included (90 days, then $7/mo)

---

## 🚂 Deploy on Railway

```bash
# Install Railway CLI
npm i -g @railway/cli
railway login

# In project directory
railway new
railway add --database postgresql
railway up

# Set env vars
railway vars set SECRET_KEY=$(openssl rand -hex 32)
railway vars set ADMIN_PASSWORD=your_admin_pass
```

---

## 🦋 Deploy on Fly.io

```bash
# Install flyctl
curl -L https://fly.io/install.sh | sh

fly launch --name secretmatch
fly secrets set SECRET_KEY=$(openssl rand -hex 32)
fly secrets set ADMIN_PASSWORD=your_admin_pass
fly postgres create --name secretmatch-db
fly postgres attach --app secretmatch secretmatch-db
fly deploy
```

---

## 🛡 Admin Dashboard

Access at `/admin`

**Login:** Use your `ADMIN_PASSWORD` env var

**Features:**
- 📊 Live stats: online users, active rooms, queue size
- 🚫 Ban / unban users by username
- 🗑 Clear all stories
- 📋 View moderation flags
- 👥 Browse all users

---

## 🤖 AI Moderation (OpenAI)

Set `OPENAI_API_KEY` in environment. The `moderate_text()` function in `app.py` is ready to extend:

```python
# In app.py - moderate_text() function
import openai
client = openai.OpenAI(api_key=app.config['OPENAI_API_KEY'])

def moderate_text(text):
    if not app.config['OPENAI_API_KEY']:
        # Fallback to keyword filter
        ...
    response = client.moderations.create(input=text)
    result = response.results[0]
    if result.flagged:
        flags = [k for k,v in result.categories.__dict__.items() if v]
        return False, f"Content policy violation: {', '.join(flags)}"
    return True, None
```

---

## 🪙 Token Economy

| Action | Tokens |
|--------|--------|
| Registration | +100 |
| Complete a match | +10 |
| Post a story | -5 |
| Send messages (per match) | +XP |

**Packages (add Stripe):**
- 100 tokens — $0.99
- 500 tokens — $3.99 ⭐
- 2000 tokens — $9.99

---

## 🔐 Security

- Passwords hashed with **Werkzeug PBKDF2-SHA256**
- CSRF tokens on all POST endpoints via **Flask-WTF**
- Sessions use **HttpOnly, SameSite=Lax** cookies
- Rooms are ephemeral — destroyed on disconnect
- Media stored server-side (add S3 for production scale)
- Banned users rejected at socket connection level

---

## 📱 PWA Installation

Users can install the app on mobile:
- iOS: Safari → Share → Add to Home Screen
- Android: Chrome → ⋮ → Add to Home Screen

Add real 192×192 and 512×512 PNG icons to `static/icons/` for full PWA compliance.

---

## 🏗 Architecture Notes

- **Single worker** (eventlet async): Required for Socket.IO. Use `-w 1` always.
- **Database:** SQLite for dev, PostgreSQL for production
- **In-memory state:** queue, rooms, and SID→user mapping are in-process. For **horizontal scaling** → migrate to Redis with Flask-SocketIO `message_queue='redis://...'`
- **WebRTC:** Peer-to-peer via STUN. For production add a **TURN server** (coturn or Twilio Network Traversal)

### Scaling to Redis (multi-instance):
```python
# In app.py
socketio = SocketIO(
    app, async_mode='eventlet',
    message_queue=os.environ.get('REDIS_URL', 'redis://localhost:6379'),
)
```
Add `redis` to requirements.txt.

---

## 📊 Roadmap

- [ ] Stripe payment integration
- [ ] AI psychological compatibility matching
- [ ] Push notifications (Web Push API)
- [ ] Blur effect on media until confirmed
- [ ] Verified badge system
- [ ] Group rooms (3–5 users)
- [ ] Analytics dashboard (retention, DAU/MAU)
- [ ] S3/Cloudflare R2 for media storage

---

## 📜 License

MIT — free to use and modify. Attribution appreciated.

Built with ❤️ using Flask, Socket.IO, and vanilla JS.
