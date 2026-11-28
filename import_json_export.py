"""
Import Telegram JSON export (result.json) into a RAG database.

Usage:
  python import_json_export.py result.json beginners_bot.db
  python import_json_export.py result.json volleyball_bot.db
"""

import json, sqlite3, sys, os, re
from datetime import datetime

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def extract_text(field) -> str:
    """Handle all Telegram text formats — plain string or list of entity objects."""
    if isinstance(field, str):
        return field.strip()
    if isinstance(field, list):
        parts = []
        for item in field:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                parts.append(item.get('text', ''))
        return ''.join(parts).strip()
    return ''


def auto_tags(text, author=''):
    tags = ['chat', 'imported']
    t = text.lower()
    if any(w in t for w in ['signup','запись','тренировк','training']): tags.append('training')
    if any(w in t for w in ['quorum','кворум']): tags.append('quorum')
    if any(w in t for w in ['indoor','зал','flyers','frisco','plano','mckinney','allen','carpenter','settlers','farmer']): tags.append('indoor')
    if any(w in t for w in ['outdoor','sand','песок']): tags.append('outdoor')
    if any(w in t for w in ['cancel','отмен']): tags.append('cancellation')
    if any(w in t for w in ['monday','tuesday','wednesday','thursday','friday','saturday','sunday',
                             'понедельник','вторник','среда','четверг','пятница','суббота','воскресенье']):
        tags.append('schedule')
    if author and author not in ('', 'Unknown'):
        tags.append('player_' + re.sub(r'\W+', '_', author.lower()))
    return ','.join(tags)


def init_db(db_path):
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
        CREATE TABLE IF NOT EXISTS bot_state (key TEXT PRIMARY KEY, value TEXT);
        """)


def import_json(json_path, db_path):
    print(f"Loading {json_path}...")
    with open(json_path, encoding='utf-8') as f:
        data = json.load(f)

    group_name = data.get('name', 'Unknown')
    messages   = data.get('messages', [])
    print(f"Group: {group_name}")
    print(f"Total messages in export: {len(messages)}")

    init_db(db_path)

    batch   = []
    skipped = 0
    skip_texts = {'sticker','photo','video','voice message',
                  'animation','gif','audio','document','poll'}

    for msg in messages:
        # Only process regular messages
        if msg.get('type') != 'message':
            skipped += 1
            continue

        author = msg.get('from', '') or ''
        if not author:
            skipped += 1
            continue

        # Extract text — handles plain string and list-of-entities format
        text = extract_text(msg.get('text', ''))

        # If message is a poll with no text, use the poll question
        if not text and 'poll' in msg:
            poll    = msg['poll']
            answers = [a.get('text', '') for a in poll.get('answers', [])]
            text    = poll.get('question', '')
            if answers:
                text += ' | ' + ' / '.join(answers)

        if not text or len(text) < 5:
            skipped += 1
            continue
        if text.lower().strip() in skip_texts:
            skipped += 1
            continue

        ts   = msg.get('date', datetime.now().isoformat())
        tags = auto_tags(text, author)
        batch.append((text[:1500], 'chat', 'imported', author, ts, tags, 1))

    print(f"Inserting {len(batch)} chunks (skipped {skipped})...")

    with sqlite3.connect(db_path) as conn:
        conn.executemany(
            "INSERT INTO rag_chunks (text,source,topic,author,timestamp,tags,importance) VALUES (?,?,?,?,?,?,?)",
            batch
        )

    # Rebuild FTS index so all data is searchable
    with sqlite3.connect(db_path) as conn:
        conn.execute("INSERT INTO rag_fts(rag_fts) VALUES('rebuild')")

    # Stats
    with sqlite3.connect(db_path) as conn:
        total   = conn.execute("SELECT COUNT(*) FROM rag_chunks").fetchone()[0]
        by_src  = conn.execute("SELECT source,COUNT(*) FROM rag_chunks GROUP BY source").fetchall()
        oldest  = conn.execute("SELECT timestamp FROM rag_chunks ORDER BY timestamp ASC  LIMIT 1").fetchone()
        newest  = conn.execute("SELECT timestamp FROM rag_chunks ORDER BY timestamp DESC LIMIT 1").fetchone()
        authors = conn.execute("SELECT author,COUNT(*) FROM rag_chunks GROUP BY author ORDER BY 2 DESC LIMIT 8").fetchall()

    print(f"\nDone! Inserted: {len(batch)}, skipped: {skipped}")
    print(f"Total chunks in {db_path}: {total}")
    for s, n in by_src:
        print(f"  {s}: {n}")
    if oldest and newest:
        print(f"Date range: {oldest[0][:10]} -> {newest[0][:10]}")
    print("\nTop authors:")
    for a, n in authors:
        print(f"  {a}: {n}")


if __name__ == "__main__":
    if len(sys.argv) < 3:
        print("Usage: python import_json_export.py result.json <database.db>")
        print("\nExamples:")
        print("  python import_json_export.py result.json beginners_bot.db")
        print("  python import_json_export.py result.json volleyball_bot.db")
        sys.exit(1)

    json_path = sys.argv[1]
    db_path   = sys.argv[2]

    if not os.path.exists(json_path):
        print(f"File not found: {json_path}")
        sys.exit(1)

    import_json(json_path, db_path)
