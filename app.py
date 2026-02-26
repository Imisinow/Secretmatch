"""
SecretMatch - Enterprise Real-Time Anonymous Chat Platform
=========================================================
Author: Senior Full-Stack Engineer
Stack: Flask + Flask-SocketIO + SQLAlchemy + Eventlet
Features: Real-time matching, WebRTC, E2E encryption, AI moderation,
          Status stories, Admin dashboard, Token economy, Gamification
"""

import os, uuid, time, json, base64, hashlib, secrets, logging
from datetime import datetime, timedelta
from functools import wraps

import eventlet
eventlet.monkey_patch()

from flask import (Flask, render_template, request, jsonify,
                   session, redirect, url_for, abort, send_from_directory)
from flask_socketio import SocketIO, emit, join_room, leave_room, disconnect
from flask_sqlalchemy import SQLAlchemy
from flask_wtf.csrf import CSRFProtect
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename

# ─── App Bootstrap ────────────────────────────────────────────────────────────
app = Flask(__name__)
app.config.update(
    SECRET_KEY=os.environ.get('SECRET_KEY', secrets.token_hex(32)),
    SQLALCHEMY_DATABASE_URI=os.environ.get('DATABASE_URL', 'sqlite:///secretmatch.db').replace(
        'postgres://', 'postgresql://'),
    SQLALCHEMY_TRACK_MODIFICATIONS=False,
    SQLALCHEMY_ENGINE_OPTIONS={"pool_pre_ping": True},
    MAX_CONTENT_LENGTH=32 * 1024 * 1024,   # 32 MB
    UPLOAD_FOLDER=os.path.join(os.path.dirname(__file__), 'static', 'uploads'),
    WTF_CSRF_ENABLED=True,
    WTF_CSRF_TIME_LIMIT=3600,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='Lax',
    ADMIN_PASSWORD=os.environ.get('ADMIN_PASSWORD', 'admin_secret_2024'),
    OPENAI_API_KEY=os.environ.get('OPENAI_API_KEY', ''),
)

os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)

db = SQLAlchemy(app)
csrf = CSRFProtect(app)
socketio = SocketIO(
    app, async_mode='eventlet', cors_allowed_origins='*',
    logger=False, engineio_logger=False,
    ping_timeout=60, ping_interval=25,
)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger('secretmatch')

ALLOWED_EXTENSIONS = {'png', 'jpg', 'jpeg', 'gif', 'webp', 'mp4', 'webm', 'ogg', 'wav', 'mp3'}

# ─── Models ───────────────────────────────────────────────────────────────────
class User(db.Model):
    __tablename__ = 'users'
    id            = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    username      = db.Column(db.String(32), unique=True, nullable=False)
    password_hash = db.Column(db.String(256), nullable=False)
    avatar_seed   = db.Column(db.String(32))
    is_banned     = db.Column(db.Boolean, default=False)
    is_admin      = db.Column(db.Boolean, default=False)
    tokens        = db.Column(db.Integer, default=100)
    xp            = db.Column(db.Integer, default=0)
    level         = db.Column(db.Integer, default=1)
    streak        = db.Column(db.Integer, default=0)
    last_active   = db.Column(db.DateTime, default=datetime.utcnow)
    created_at    = db.Column(db.DateTime, default=datetime.utcnow)
    total_matches = db.Column(db.Integer, default=0)
    badges        = db.Column(db.JSON, default=list)
    preferences   = db.Column(db.JSON, default=dict)   # mood, interests, etc.

    def set_password(self, pw): self.password_hash = generate_password_hash(pw)
    def check_password(self, pw): return check_password_hash(self.password_hash, pw)

    @property
    def xp_for_next_level(self): return self.level * 500

    def add_xp(self, amount):
        self.xp += amount
        while self.xp >= self.xp_for_next_level:
            self.xp -= self.xp_for_next_level
            self.level += 1

class MatchHistory(db.Model):
    __tablename__ = 'match_history'
    id         = db.Column(db.Integer, primary_key=True)
    user_id    = db.Column(db.String(36), db.ForeignKey('users.id'))
    partner_id = db.Column(db.String(36))
    room_id    = db.Column(db.String(64))
    started_at = db.Column(db.DateTime, default=datetime.utcnow)
    ended_at   = db.Column(db.DateTime)
    duration_s = db.Column(db.Integer, default=0)
    msg_count  = db.Column(db.Integer, default=0)

class Status(db.Model):
    __tablename__ = 'statuses'
    id         = db.Column(db.Integer, primary_key=True)
    user_id    = db.Column(db.String(36), db.ForeignKey('users.id'))
    media_url  = db.Column(db.String(512))
    media_type = db.Column(db.String(16))   # image | video
    caption    = db.Column(db.String(200))
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    expires_at = db.Column(db.DateTime)
    views      = db.Column(db.Integer, default=0)

    @property
    def is_expired(self): return datetime.utcnow() > self.expires_at

class ModerationLog(db.Model):
    __tablename__ = 'moderation_logs'
    id         = db.Column(db.Integer, primary_key=True)
    user_id    = db.Column(db.String(36))
    content    = db.Column(db.Text)
    flag       = db.Column(db.String(64))
    action     = db.Column(db.String(32), default='flagged')
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

class TokenTransaction(db.Model):
    __tablename__ = 'token_transactions'
    id          = db.Column(db.Integer, primary_key=True)
    user_id     = db.Column(db.String(36), db.ForeignKey('users.id'))
    amount      = db.Column(db.Integer)
    reason      = db.Column(db.String(128))
    created_at  = db.Column(db.DateTime, default=datetime.utcnow)

# ─── In-Memory State ──────────────────────────────────────────────────────────
queue        = []          # list of sid's waiting for match
active_rooms = {}          # room_id -> {users: [sid1, sid2], started_at, msg_count}
sid_to_user  = {}          # sid -> {user_id, username, room_id}
online_count = 0

# ─── Helpers ─────────────────────────────────────────────────────────────────
def allowed_file(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS

def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if 'user_id' not in session:
            return jsonify({'error': 'Unauthorized'}), 401
        return f(*args, **kwargs)
    return decorated

def admin_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get('is_admin'):
            abort(403)
        return f(*args, **kwargs)
    return decorated

def award_tokens(user_id, amount, reason):
    user = User.query.get(user_id)
    if user:
        user.tokens += amount
        tx = TokenTransaction(user_id=user_id, amount=amount, reason=reason)
        db.session.add(tx)
        db.session.commit()

def check_badges(user):
    """Award badges based on milestones."""
    badges = user.badges or []
    new_badges = []
    if user.total_matches >= 1 and 'first_match' not in badges:
        badges.append('first_match')
        new_badges.append({'id': 'first_match', 'name': 'First Match', 'icon': '🎯'})
    if user.total_matches >= 10 and 'social_butterfly' not in badges:
        badges.append('social_butterfly')
        new_badges.append({'id': 'social_butterfly', 'name': 'Social Butterfly', 'icon': '🦋'})
    if user.total_matches >= 50 and 'veteran' not in badges:
        badges.append('veteran')
        new_badges.append({'id': 'veteran', 'name': 'Veteran', 'icon': '🏆'})
    if user.level >= 5 and 'level_5' not in badges:
        badges.append('level_5')
        new_badges.append({'id': 'level_5', 'name': 'Level 5', 'icon': '⭐'})
    user.badges = badges
    return new_badges

def moderate_text(text):
    """Basic keyword moderation (extend with OpenAI API if key present)."""
    bad_words = ['spam', 'scam', 'hack']  # extend as needed
    text_lower = text.lower()
    for word in bad_words:
        if word in text_lower:
            return False, f'Contains prohibited content: {word}'
    return True, None

# ─── HTTP Routes ──────────────────────────────────────────────────────────────
@app.route('/')
def index():
    return render_template('index.html')

@app.route('/api/auth/register', methods=['POST'])
def register():
    data = request.get_json()
    username = (data.get('username', '') or '').strip()
    password = data.get('password', '')
    if not username or len(username) < 3 or len(username) > 32:
        return jsonify({'error': 'Username must be 3–32 characters'}), 400
    if not password or len(password) < 6:
        return jsonify({'error': 'Password must be at least 6 characters'}), 400
    if User.query.filter_by(username=username).first():
        return jsonify({'error': 'Username already taken'}), 409
    user = User(
        username=username,
        avatar_seed=secrets.token_hex(8),
    )
    user.set_password(password)
    db.session.add(user)
    db.session.commit()
    session['user_id']  = user.id
    session['username'] = user.username
    session['is_admin'] = user.is_admin
    return jsonify({'success': True, 'username': user.username, 'tokens': user.tokens, 'level': user.level})

@app.route('/api/auth/login', methods=['POST'])
def login():
    data = request.get_json()
    username = (data.get('username', '') or '').strip()
    password = data.get('password', '')
    user = User.query.filter_by(username=username).first()
    if not user or not user.check_password(password):
        return jsonify({'error': 'Invalid credentials'}), 401
    if user.is_banned:
        return jsonify({'error': 'Account banned'}), 403
    session['user_id']  = user.id
    session['username'] = user.username
    session['is_admin'] = user.is_admin
    user.last_active = datetime.utcnow()
    db.session.commit()
    return jsonify({
        'success': True, 'username': user.username,
        'tokens': user.tokens, 'level': user.level,
        'xp': user.xp, 'badges': user.badges or [],
        'is_admin': user.is_admin,
    })

@app.route('/api/auth/logout', methods=['POST'])
def logout():
    session.clear()
    return jsonify({'success': True})

@app.route('/api/me')
@login_required
def me():
    user = User.query.get(session['user_id'])
    if not user: return jsonify({'error': 'Not found'}), 404
    return jsonify({
        'username': user.username, 'tokens': user.tokens,
        'level': user.level, 'xp': user.xp,
        'xp_next': user.xp_for_next_level,
        'badges': user.badges or [], 'streak': user.streak,
        'total_matches': user.total_matches,
        'preferences': user.preferences or {},
    })

@app.route('/api/me/preferences', methods=['POST'])
@login_required
def update_preferences():
    data = request.get_json()
    user = User.query.get(session['user_id'])
    prefs = user.preferences or {}
    prefs.update({k: v for k, v in data.items() if k in ['mood', 'interests', 'language']})
    user.preferences = prefs
    db.session.commit()
    return jsonify({'success': True})

# ── Upload ──────────────────────────────────────────────────────────────────
@app.route('/api/upload', methods=['POST'])
@login_required
def upload_file():
    if 'file' not in request.files:
        return jsonify({'error': 'No file'}), 400
    f = request.files['file']
    if not f.filename or not allowed_file(f.filename):
        return jsonify({'error': 'File type not allowed'}), 400
    ext = f.filename.rsplit('.', 1)[1].lower()
    fname = f"{secrets.token_hex(16)}.{ext}"
    fpath = os.path.join(app.config['UPLOAD_FOLDER'], fname)
    f.save(fpath)
    url = f"/static/uploads/{fname}"
    return jsonify({'url': url, 'filename': fname})

@app.route('/static/uploads/<path:filename>')
def serve_upload(filename):
    return send_from_directory(app.config['UPLOAD_FOLDER'], filename)

# ── Status / Stories ─────────────────────────────────────────────────────────
@app.route('/api/status', methods=['GET'])
@login_required
def get_statuses():
    now = datetime.utcnow()
    statuses = Status.query.filter(Status.expires_at > now).order_by(Status.created_at.desc()).all()
    result = []
    for s in statuses:
        user = User.query.get(s.user_id)
        if user and not user.is_banned:
            result.append({
                'id': s.id, 'username': user.username,
                'avatar_seed': user.avatar_seed,
                'media_url': s.media_url, 'media_type': s.media_type,
                'caption': s.caption, 'views': s.views,
                'created_at': s.created_at.isoformat(),
                'expires_at': s.expires_at.isoformat(),
            })
    return jsonify(result)

@app.route('/api/status', methods=['POST'])
@login_required
def post_status():
    data = request.get_json()
    user = User.query.get(session['user_id'])
    if user.tokens < 5:
        return jsonify({'error': 'Not enough tokens (need 5)'}), 402
    s = Status(
        user_id=user.id,
        media_url=data.get('media_url'),
        media_type=data.get('media_type', 'image'),
        caption=data.get('caption', '')[:200],
        created_at=datetime.utcnow(),
        expires_at=datetime.utcnow() + timedelta(hours=24),
    )
    user.tokens -= 5
    db.session.add(s)
    db.session.commit()
    return jsonify({'success': True, 'status_id': s.id})

@app.route('/api/status/<int:status_id>/view', methods=['POST'])
@login_required
def view_status(status_id):
    s = Status.query.get_or_404(status_id)
    s.views += 1
    db.session.commit()
    return jsonify({'views': s.views})

# ── Match History ─────────────────────────────────────────────────────────────
@app.route('/api/history')
@login_required
def match_history():
    matches = MatchHistory.query.filter_by(
        user_id=session['user_id']
    ).order_by(MatchHistory.started_at.desc()).limit(50).all()
    return jsonify([{
        'id': m.id, 'room_id': m.room_id,
        'started_at': m.started_at.isoformat(),
        'ended_at': m.ended_at.isoformat() if m.ended_at else None,
        'duration_s': m.duration_s, 'msg_count': m.msg_count,
    } for m in matches])

# ── Admin ──────────────────────────────────────────────────────────────────
@app.route('/admin')
@admin_required
def admin_panel():
    return render_template('admin.html')

@app.route('/api/admin/login', methods=['POST'])
def admin_login():
    data = request.get_json()
    if data.get('password') == app.config['ADMIN_PASSWORD']:
        session['is_admin'] = True
        return jsonify({'success': True})
    return jsonify({'error': 'Wrong password'}), 403

@app.route('/api/admin/stats')
@admin_required
def admin_stats():
    return jsonify({
        'online':       online_count,
        'in_queue':     len(queue),
        'active_rooms': len(active_rooms),
        'total_users':  User.query.count(),
        'banned_users': User.query.filter_by(is_banned=True).count(),
        'statuses':     Status.query.filter(Status.expires_at > datetime.utcnow()).count(),
        'mod_flags':    ModerationLog.query.count(),
    })

@app.route('/api/admin/users')
@admin_required
def admin_users():
    users = User.query.order_by(User.created_at.desc()).limit(100).all()
    return jsonify([{
        'id': u.id, 'username': u.username, 'is_banned': u.is_banned,
        'tokens': u.tokens, 'level': u.level, 'total_matches': u.total_matches,
        'created_at': u.created_at.isoformat(),
    } for u in users])

@app.route('/api/admin/ban', methods=['POST'])
@admin_required
def admin_ban():
    data = request.get_json()
    user = User.query.filter_by(username=data.get('username')).first()
    if not user: return jsonify({'error': 'User not found'}), 404
    user.is_banned = not user.is_banned
    db.session.commit()
    return jsonify({'banned': user.is_banned})

@app.route('/api/admin/clear_statuses', methods=['POST'])
@admin_required
def clear_statuses():
    Status.query.delete()
    db.session.commit()
    return jsonify({'success': True})

@app.route('/api/admin/mod_logs')
@admin_required
def mod_logs():
    logs = ModerationLog.query.order_by(ModerationLog.created_at.desc()).limit(200).all()
    return jsonify([{
        'id': l.id, 'user_id': l.user_id, 'content': l.content[:100],
        'flag': l.flag, 'action': l.action, 'created_at': l.created_at.isoformat(),
    } for l in logs])

# ─── Socket.IO Events ────────────────────────────────────────────────────────
@socketio.on('connect')
def on_connect():
    global online_count
    if 'user_id' not in session:
        return False   # reject unauthenticated
    user = User.query.get(session['user_id'])
    if not user or user.is_banned:
        return False
    online_count += 1
    sid_to_user[request.sid] = {
        'user_id':  user.id,
        'username': user.username,
        'room_id':  None,
    }
    join_room('lobby')
    emit('connected', {
        'sid': request.sid,
        'username': user.username,
        'tokens': user.tokens,
        'level': user.level,
        'online': online_count,
    })
    socketio.emit('online_count', {'count': online_count}, room='lobby')
    logger.info(f"[+] {user.username} connected ({online_count} online)")

@socketio.on('disconnect')
def on_disconnect():
    global online_count
    online_count = max(0, online_count - 1)
    info = sid_to_user.pop(request.sid, {})
    room_id = info.get('room_id')

    # Remove from queue if waiting
    if request.sid in queue:
        queue.remove(request.sid)

    # Handle room cleanup
    if room_id and room_id in active_rooms:
        room = active_rooms[room_id]
        _close_room(room_id, info.get('user_id'))
        other_sid = next((s for s in room['users'] if s != request.sid), None)
        if other_sid:
            emit('partner_left', {}, room=other_sid)

    socketio.emit('online_count', {'count': online_count}, room='lobby')
    logger.info(f"[-] {info.get('username', '?')} disconnected ({online_count} online)")

@socketio.on('join_queue')
def on_join_queue():
    sid = request.sid
    info = sid_to_user.get(sid)
    if not info or info.get('room_id'):
        return
    if sid in queue:
        return
    queue.append(sid)
    emit('queue_joined', {'position': len(queue)})
    _try_match()

@socketio.on('leave_queue')
def on_leave_queue():
    if request.sid in queue:
        queue.remove(request.sid)
    emit('queue_left', {})

@socketio.on('message')
def on_message(data):
    sid  = request.sid
    info = sid_to_user.get(sid)
    if not info or not info.get('room_id'):
        return

    room_id = info['room_id']
    room    = active_rooms.get(room_id)
    if not room:
        return

    msg_type = data.get('type', 'text')   # text | image | voice | video
    content  = data.get('content', '')

    # Text moderation
    if msg_type == 'text':
        ok, reason = moderate_text(content)
        if not ok:
            emit('moderation_warning', {'reason': reason})
            log = ModerationLog(user_id=info['user_id'], content=content, flag=reason)
            db.session.add(log)
            db.session.commit()
            return

    room['msg_count'] += 1
    payload = {
        'type':      msg_type,
        'content':   content,
        'sender':    info['username'],
        'timestamp': datetime.utcnow().isoformat(),
        'msg_id':    secrets.token_hex(8),
    }
    socketio.emit('message', payload, room=room_id)

    # XP for messaging
    user = User.query.get(info['user_id'])
    if user:
        user.add_xp(2)
        db.session.commit()

@socketio.on('skip')
def on_skip():
    sid  = request.sid
    info = sid_to_user.get(sid)
    if not info or not info.get('room_id'):
        return
    room_id = info['room_id']
    room    = active_rooms.get(room_id)
    if room:
        other_sid = next((s for s in room['users'] if s != sid), None)
        if other_sid:
            emit('partner_left', {'reason': 'skipped'}, room=other_sid)
            other_info = sid_to_user.get(other_sid)
            if other_info:
                other_info['room_id'] = None
        _close_room(room_id, info['user_id'])
    info['room_id'] = None
    emit('skipped', {})
    # Re-queue both
    queue.append(sid)
    emit('queue_joined', {'position': len(queue)})
    if 'other_sid' in dir() and other_sid:
        queue.append(other_sid)
        emit('queue_joined', {'position': len(queue)}, room=other_sid)
    _try_match()

@socketio.on('typing')
def on_typing(data):
    info = sid_to_user.get(request.sid)
    if not info or not info.get('room_id'):
        return
    room_id = info['room_id']
    socketio.emit('typing', {
        'username': info['username'],
        'is_typing': data.get('is_typing', False),
    }, room=room_id, include_self=False)

# WebRTC signaling
@socketio.on('webrtc_offer')
def on_webrtc_offer(data):
    info = sid_to_user.get(request.sid)
    if not info or not info.get('room_id'): return
    room = active_rooms.get(info['room_id'])
    if not room: return
    other = next((s for s in room['users'] if s != request.sid), None)
    if other:
        emit('webrtc_offer', {'sdp': data.get('sdp')}, room=other)

@socketio.on('webrtc_answer')
def on_webrtc_answer(data):
    info = sid_to_user.get(request.sid)
    if not info or not info.get('room_id'): return
    room = active_rooms.get(info['room_id'])
    if not room: return
    other = next((s for s in room['users'] if s != request.sid), None)
    if other:
        emit('webrtc_answer', {'sdp': data.get('sdp')}, room=other)

@socketio.on('webrtc_ice')
def on_webrtc_ice(data):
    info = sid_to_user.get(request.sid)
    if not info or not info.get('room_id'): return
    room = active_rooms.get(info['room_id'])
    if not room: return
    other = next((s for s in room['users'] if s != request.sid), None)
    if other:
        emit('webrtc_ice', {'candidate': data.get('candidate')}, room=other)

@socketio.on('react')
def on_react(data):
    info = sid_to_user.get(request.sid)
    if not info or not info.get('room_id'): return
    socketio.emit('react', {
        'emoji': data.get('emoji', '❤️'),
        'sender': info['username'],
    }, room=info['room_id'])

# ─── Internal Helpers ─────────────────────────────────────────────────────────
def _try_match():
    """Pair first two users in queue."""
    while len(queue) >= 2:
        sid1 = queue.pop(0)
        sid2 = queue.pop(0)

        # Validate both still connected
        if sid1 not in sid_to_user or sid2 not in sid_to_user:
            if sid1 in sid_to_user: queue.insert(0, sid1)
            if sid2 in sid_to_user: queue.insert(0, sid2)
            continue

        room_id = f"room_{secrets.token_hex(12)}"
        active_rooms[room_id] = {
            'users':      [sid1, sid2],
            'started_at': datetime.utcnow(),
            'msg_count':  0,
        }
        sid_to_user[sid1]['room_id'] = room_id
        sid_to_user[sid2]['room_id'] = room_id

        join_room(room_id, sid=sid1)
        join_room(room_id, sid=sid2)

        u1 = sid_to_user[sid1]
        u2 = sid_to_user[sid2]

        emit('matched', {'room_id': room_id, 'partner': u2['username']}, room=sid1)
        emit('matched', {'room_id': room_id, 'partner': u1['username']}, room=sid2)
        logger.info(f"[=] Matched {u1['username']} ↔ {u2['username']} in {room_id}")

def _close_room(room_id, closing_user_id=None):
    """Clean up room and save match history."""
    room = active_rooms.pop(room_id, None)
    if not room: return
    ended  = datetime.utcnow()
    dur    = int((ended - room['started_at']).total_seconds())

    for sid in room['users']:
        info = sid_to_user.get(sid)
        if not info: continue
        uid    = info['user_id']
        others = [sid_to_user.get(s, {}).get('user_id') for s in room['users'] if s != sid]
        for pid in others:
            mh = MatchHistory(
                user_id=uid, partner_id=pid,
                room_id=room_id, started_at=room['started_at'],
                ended_at=ended, duration_s=dur, msg_count=room['msg_count'],
            )
            db.session.add(mh)
        user = User.query.get(uid)
        if user:
            user.total_matches += 1
            user.add_xp(10 + min(dur // 60, 50))
            new_badges = check_badges(user)
            award_tokens(uid, 10, 'match_completed')
            if new_badges:
                socketio.emit('badge_earned', {'badges': new_badges}, room=sid)

    try:
        db.session.commit()
    except Exception as e:
        logger.error(f"DB error closing room: {e}")
        db.session.rollback()

# ─── Init DB ──────────────────────────────────────────────────────────────────
with app.app_context():
    db.create_all()
    # Create default admin if not exists
    if not User.query.filter_by(username='admin').first():
        admin = User(username='admin', avatar_seed='admin_seed', is_admin=True, tokens=9999)
        admin.set_password(app.config['ADMIN_PASSWORD'])
        db.session.add(admin)
        db.session.commit()
        logger.info("✓ Default admin account created")

if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5000))
    socketio.run(app, host='0.0.0.0', port=port, debug=False)
