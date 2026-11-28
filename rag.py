"""
RAG store — all functions take db_path as first parameter.
"""
import sqlite3, re, math, logging
from datetime import datetime
logger = logging.getLogger(__name__)

def init_rag(db_path):
    with sqlite3.connect(db_path) as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS rag_chunks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            text TEXT NOT NULL, source TEXT NOT NULL,
            topic TEXT, author TEXT, timestamp TEXT NOT NULL,
            tags TEXT, importance INTEGER DEFAULT 1
        );
        CREATE VIRTUAL TABLE IF NOT EXISTS rag_fts
            USING fts5(text, tags, content='rag_chunks', content_rowid='id');
        CREATE TRIGGER IF NOT EXISTS rag_ai AFTER INSERT ON rag_chunks BEGIN
            INSERT INTO rag_fts(rowid,text,tags) VALUES (new.id,new.text,new.tags);
        END;
        CREATE TRIGGER IF NOT EXISTS rag_ad AFTER DELETE ON rag_chunks BEGIN
            INSERT INTO rag_fts(rag_fts,rowid,text,tags) VALUES ('delete',old.id,old.text,old.tags);
        END;
        """)

def _auto_tags(text, source, topic, author=""):
    tags = [source, topic or "general"]
    t = text.lower()
    if any(w in t for w in ["signup","запись"]): tags.append("signup")
    if any(w in t for w in ["quorum","кворум"]): tags.append("quorum")
    if any(w in t for w in ["indoor","зал","plano","mckinney","allen","carpenter","oak point","settlers","farmer"]): tags.append("indoor")
    if any(w in t for w in ["outdoor","sand","песок"]): tags.append("outdoor")
    if any(w in t for w in ["cancel","отмен"]): tags.append("cancellation")
    if any(w in t for w in ["training","тренировк","beginner"]): tags.append("training")
    if any(w in t for w in ["monday","tuesday","wednesday","thursday","friday","saturday","sunday",
                             "понедельник","вторник","среда","четверг","пятница","суббота","воскресенье"]): tags.append("schedule")
    if author and author != "Unknown":
        tags.append("player_" + re.sub(r"\W+","_",author.lower()))
    return ",".join(tags)

def ingest_message(db_path, text, author, thread_id=0, source="chat", importance=1):
    if not text or len(text.strip()) < 10: return
    tags = _auto_tags(text, source, str(thread_id), author)
    with sqlite3.connect(db_path) as conn:
        conn.execute("INSERT INTO rag_chunks (text,source,topic,author,timestamp,tags,importance) VALUES (?,?,?,?,?,?,?)",
                     (text.strip(), source, str(thread_id), author, datetime.utcnow().isoformat(), tags, importance))

def ingest_admin_knowledge(db_path, text, tags_extra="", importance=2):
    tags = _auto_tags(text, "admin", "admin_knowledge")
    if tags_extra: tags += "," + tags_extra
    with sqlite3.connect(db_path) as conn:
        conn.execute("INSERT INTO rag_chunks (text,source,topic,author,timestamp,tags,importance) VALUES (?,?,?,?,?,?,?)",
                     (text.strip(), "admin", "admin_knowledge", "admin", datetime.utcnow().isoformat(), tags, importance))

def _fts_query(query: str) -> str:
    """
    Build a forgiving FTS5 query: OR between words, prefix match on a crude stem.
    The old version ANDed every word of the question and matched whole tokens
    only, so a natural question ("во сколько игра в субботу?") almost never
    matched anything and the bot answered without any stored knowledge.
    """
    words = [w for w in re.findall(r"\w+", query.lower()) if len(w) >= 3]
    stems = []
    for w in words[:12]:
        stems.append(w[:-2] if len(w) > 5 else w)   # суббота/субботу -> суббот
    stems = list(dict.fromkeys(stems))
    return " OR ".join(f'"{t}"*' for t in stems)


def retrieve(db_path, query, top_k=6, source_filter=None):
    fts_query = _fts_query(query or "")
    if not fts_query: return []
    sc = "AND c.source=?" if source_filter else ""
    params = [fts_query] + ([source_filter] if source_filter else []) + [top_k*3]
    try:
        with sqlite3.connect(db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(f"SELECT c.*,rank as fts_rank FROM rag_fts JOIN rag_chunks c ON rag_fts.rowid=c.id WHERE rag_fts MATCH ? {sc} ORDER BY rank LIMIT ?", params).fetchall()
    except Exception as e:
        logger.error(f"RAG FTS ({db_path}): {e}"); return []
    now = datetime.utcnow()
    scored = []
    for row in rows:
        try: age = (now-datetime.fromisoformat(row["timestamp"])).days
        except: age = 30
        rec = 1.0 if row["source"] in ("admin","manual") else 1.0/(1.0+math.log1p(age))
        scored.append({"text":row["text"],"source":row["source"],"topic":row["topic"],
                       "author":row["author"],"timestamp":row["timestamp"],"score":rec+row["importance"]*0.3})
    scored.sort(key=lambda x:x["score"],reverse=True)
    return scored[:top_k]


# ── Organizer content: announcements and standing rules ──────────────────────

def ingest_announcement(db_path, text, author="organizer"):
    """Store an announcement the organizer posted. Posts made through /announce
    or /signup_post never arrive as incoming messages (a bot does not receive
    its own posts), so they must be saved explicitly."""
    text = (text or "").strip()
    if len(text) < 20:
        return
    with sqlite3.connect(db_path) as conn:
        dup = conn.execute(
            "SELECT 1 FROM rag_chunks WHERE source='announcement' AND text=? "
            "AND timestamp > datetime('now','-1 day')", (text[:3000],)).fetchone()
        if dup:
            return
        conn.execute(
            "INSERT INTO rag_chunks (text,source,topic,author,timestamp,tags,importance) VALUES (?,?,?,?,?,?,?)",
            (text[:3000], "announcement", "announcements", author,
             datetime.utcnow().isoformat(), _auto_tags(text, "announcement", "announcements", author), 3))


def get_latest_announcements(db_path, n=3):
    try:
        with sqlite3.connect(db_path) as conn:
            rows = conn.execute(
                "SELECT text, timestamp FROM rag_chunks WHERE source='announcement' "
                "ORDER BY timestamp DESC LIMIT ?", (n,)).fetchall()
        return [(r[0], r[1]) for r in rows]
    except Exception as e:
        logger.error(f"get_latest_announcements: {e}")
        return []


def get_admin_rules(db_path, limit=25):
    """Standing rules and one-off exceptions the organizer taught the bot."""
    try:
        with sqlite3.connect(db_path) as conn:
            rows = conn.execute(
                "SELECT id, text, timestamp FROM rag_chunks WHERE source='admin' "
                "ORDER BY importance DESC, timestamp DESC LIMIT ?", (limit,)).fetchall()
        return [(r[0], r[1], r[2]) for r in rows]
    except Exception as e:
        logger.error(f"get_admin_rules: {e}")
        return []


def forget_rule(db_path, rule_id):
    """Delete one admin-taught rule by id. Returns True if something was removed."""
    with sqlite3.connect(db_path) as conn:
        cur = conn.execute("DELETE FROM rag_chunks WHERE id=? AND source='admin'", (rule_id,))
        return cur.rowcount > 0


def format_context_for_ai(chunks, max_chars=3000):
    if not chunks: return ""
    lines = ["Relevant knowledge:"]
    total = 0
    for c in chunks:
        label = {"admin":"📌 Admin","chat":f"💬 Chat ({c.get('author','')})","email":"📧 Email"}.get(c.get("source",""),"📄")
        try: ds = datetime.fromisoformat(c["timestamp"]).strftime("%b %d")
        except: ds = ""
        entry = f"\n[{label}{(', '+ds) if ds else ''}]\n{c['text']}"
        if total+len(entry) > max_chars: break
        lines.append(entry); total += len(entry)
    return "\n".join(lines)

def get_rag_stats(db_path):
    import os
    if not os.path.exists(db_path):
        return {"total":0,"by_source":{},"newest":None,"oldest":None,"exists":False,"db_path":db_path}
    try:
        with sqlite3.connect(db_path) as conn:
            total  = conn.execute("SELECT COUNT(*) FROM rag_chunks").fetchone()[0]
            by_src = conn.execute("SELECT source,COUNT(*) FROM rag_chunks GROUP BY source").fetchall()
            newest = conn.execute("SELECT timestamp FROM rag_chunks ORDER BY timestamp DESC LIMIT 1").fetchone()
            oldest = conn.execute("SELECT timestamp FROM rag_chunks ORDER BY timestamp ASC LIMIT 1").fetchone()
        return {"total":total,"by_source":{r[0]:r[1] for r in by_src},
                "newest":newest[0] if newest else None,"oldest":oldest[0] if oldest else None,
                "exists":True,"db_path":db_path}
    except Exception as e:
        return {"total":0,"by_source":{},"newest":None,"oldest":None,"exists":True,"error":str(e),"db_path":db_path}
