"""
Storage — SQLite layer supporting multiple databases (one per chat).
"""
import sqlite3, json, logging
from datetime import datetime
logger = logging.getLogger(__name__)

def get_conn(db_path):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    return conn

def init_db(db_path):
    with get_conn(db_path) as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            msg_id INTEGER, chat_id INTEGER, thread_id INTEGER,
            user_id INTEGER, username TEXT, full_name TEXT,
            text TEXT, timestamp TEXT
        );
        CREATE TABLE IF NOT EXISTS moderation (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER, username TEXT, full_name TEXT,
            action TEXT, reason TEXT, timestamp TEXT
        );
        CREATE TABLE IF NOT EXISTS offenders (
            user_id INTEGER PRIMARY KEY, username TEXT, full_name TEXT,
            warn_count INTEGER DEFAULT 0, mute_count INTEGER DEFAULT 0, banned INTEGER DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS bot_state (
            key TEXT PRIMARY KEY, value TEXT
        );
        """)

def save_message(db_path, msg_id, chat_id, thread_id, user_id, username, full_name, text):
    with get_conn(db_path) as conn:
        conn.execute(
            "INSERT INTO messages (msg_id,chat_id,thread_id,user_id,username,full_name,text,timestamp) VALUES (?,?,?,?,?,?,?,?)",
            (msg_id, chat_id, thread_id, user_id, username, full_name, text, datetime.utcnow().isoformat())
        )

def get_recent_messages(db_path, thread_id, limit=50):
    with get_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT full_name,text,timestamp FROM messages WHERE thread_id=? ORDER BY id DESC LIMIT ?",
            (thread_id, limit)
        ).fetchall()
    return list(reversed([dict(r) for r in rows]))

def get_offender(db_path, user_id):
    with get_conn(db_path) as conn:
        row = conn.execute("SELECT * FROM offenders WHERE user_id=?", (user_id,)).fetchone()
    return dict(row) if row else None

def upsert_offender(db_path, user_id, username, full_name):
    with get_conn(db_path) as conn:
        conn.execute(
            "INSERT INTO offenders (user_id,username,full_name) VALUES (?,?,?) ON CONFLICT(user_id) DO UPDATE SET username=excluded.username, full_name=excluded.full_name",
            (user_id, username, full_name)
        )

def record_warn(db_path, user_id, username, full_name, reason):
    upsert_offender(db_path, user_id, username, full_name)
    with get_conn(db_path) as conn:
        conn.execute("UPDATE offenders SET warn_count=warn_count+1 WHERE user_id=?", (user_id,))
        conn.execute("INSERT INTO moderation (user_id,username,full_name,action,reason,timestamp) VALUES (?,?,?,'warn',?,?)",
                     (user_id, username, full_name, reason, datetime.utcnow().isoformat()))
    return get_offender(db_path, user_id)

def record_mute(db_path, user_id, username, full_name, reason):
    upsert_offender(db_path, user_id, username, full_name)
    with get_conn(db_path) as conn:
        conn.execute("UPDATE offenders SET mute_count=mute_count+1 WHERE user_id=?", (user_id,))
        conn.execute("INSERT INTO moderation (user_id,username,full_name,action,reason,timestamp) VALUES (?,?,?,'mute',?,?)",
                     (user_id, username, full_name, reason, datetime.utcnow().isoformat()))

def record_ban(db_path, user_id, username, full_name, reason):
    upsert_offender(db_path, user_id, username, full_name)
    with get_conn(db_path) as conn:
        conn.execute("UPDATE offenders SET banned=1 WHERE user_id=?", (user_id,))
        conn.execute("INSERT INTO moderation (user_id,username,full_name,action,reason,timestamp) VALUES (?,?,?,'ban',?,?)",
                     (user_id, username, full_name, reason, datetime.utcnow().isoformat()))

def get_state_for_db(db_path, key, default=None):
    try:
        with get_conn(db_path) as conn:
            row = conn.execute("SELECT value FROM bot_state WHERE key=?", (key,)).fetchone()
        return json.loads(row["value"]) if row else default
    except Exception:
        return default

def set_state_for_db(db_path, key, value):
    with get_conn(db_path) as conn:
        conn.execute("INSERT INTO bot_state (key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                     (key, json.dumps(value)))
