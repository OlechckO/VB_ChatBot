"""
Chat Registry — stores all chat configurations in SQLite.
Chats can be added/updated at runtime from the admin control chat
without restarting the bot.

Chat roles:
  admin    — admin control chat (you + trusted admins)
  main     — main volleyball group (sheets signup, 4 topics)
  beginners — beginners training group (poll signup, quorum 6)
  custom   — any future group with configurable settings
"""

import sqlite3
import json
import logging
import os
from dataclasses import dataclass, field, asdict
from typing import Optional

logger = logging.getLogger(__name__)
from envutil import env_int, env_str, env_int_list

REGISTRY_DB = env_str("REGISTRY_DB", "registry.db")


@dataclass
class ChatConfig:
    chat_id:              int
    name:                 str
    role:                 str    = "custom"   # admin | main | beginners | custom
    active:               bool   = True

    # Topics (0 = flat chat / no topics)
    topic_announcements:  int    = 0
    topic_helpful:        int    = 0
    topic_photos:         int    = 0
    topic_chat:           int    = 0

    # Signup
    signup_method:        str    = "none"     # sheets | poll | none
    signup_sheet_id:      str    = ""
    signup_sheet_url:     str    = ""

    # Quorum
    quorum_outdoor:       int    = 8
    quorum_indoor:        int    = 10
    quorum_poll:          int    = 6

    # Features
    enable_vote_agent:    bool   = False
    enable_sheets:        bool   = False
    enable_day_before:    bool   = False
    enable_weekly_post:   bool   = False
    quorum_public_post:   bool   = False   # True = bot posts 'Game On' to the group itself
    enable_moderation:    bool   = True
    enable_assistant:     bool   = True

    # AI tone
    assistant_tone:       str    = "neutral"  # neutral | fun_beginner | admin

    # Storage
    db_path:              str    = ""         # auto-set if empty

    # Custom prompt overrides (stored as JSON strings)
    moderation_notes:     str    = ""         # extra instructions for moderator
    assistant_notes:      str    = ""         # extra instructions for assistant

    def __post_init__(self):
        if not self.db_path:
            self.db_path = f"chat_{abs(self.chat_id)}.db"


def init_registry():
    """Create the registry database and tables."""
    with sqlite3.connect(REGISTRY_DB) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS chats (
                chat_id   INTEGER PRIMARY KEY,
                config    TEXT NOT NULL,
                created   TEXT DEFAULT (datetime('now')),
                updated   TEXT DEFAULT (datetime('now'))
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS admin_ids (
                user_id   INTEGER PRIMARY KEY,
                name      TEXT,
                added     TEXT DEFAULT (datetime('now'))
            )
        """)
    logger.info(f"Registry initialized: {REGISTRY_DB}")


def save_chat(cfg: ChatConfig):
    with sqlite3.connect(REGISTRY_DB) as conn:
        conn.execute("""
            INSERT INTO chats (chat_id, config, updated)
            VALUES (?, ?, datetime('now'))
            ON CONFLICT(chat_id) DO UPDATE SET
                config  = excluded.config,
                updated = excluded.updated
        """, (cfg.chat_id, json.dumps(asdict(cfg))))
    logger.info(f"Chat saved: [{cfg.name}] {cfg.chat_id}")


def load_chat(chat_id: int) -> Optional[ChatConfig]:
    with sqlite3.connect(REGISTRY_DB) as conn:
        row = conn.execute(
            "SELECT config FROM chats WHERE chat_id=?", (chat_id,)
        ).fetchone()
    if not row:
        return None
    data = json.loads(row[0])
    return ChatConfig(**data)


def load_all_chats() -> dict[int, ChatConfig]:
    """Load all active chat configs from registry."""
    with sqlite3.connect(REGISTRY_DB) as conn:
        rows = conn.execute("SELECT config FROM chats").fetchall()
    configs = {}
    for row in rows:
        try:
            data = json.loads(row[0])
            # Handle missing fields gracefully for older records
            valid_fields = {f.name for f in __import__('dataclasses').fields(ChatConfig)}
            filtered = {k: v for k, v in data.items() if k in valid_fields}
            cfg = ChatConfig(**filtered)
            if cfg.active:
                configs[cfg.chat_id] = cfg
        except Exception as e:
            logger.error(f"Error loading chat config: {e}")
    return configs


def deactivate_chat(chat_id: int):
    cfg = load_chat(chat_id)
    if cfg:
        cfg.active = False
        save_chat(cfg)
        logger.info(f"Chat deactivated: {cfg.name} ({chat_id})")


def migrate_chat(old_chat_id: int, new_chat_id: int, cfg: Optional[ChatConfig] = None) -> Optional[ChatConfig]:
    """
    Move a registered chat to the ID Telegram gave it after a group was
    converted to a supergroup.

    Telegram issues a brand new chat_id on that conversion (it happens as soon
    as the bot is made admin, among other things). Without this the old row
    keeps the dead ID, the new chat is unknown, and the bot silently ignores
    the group it used to serve.

    The passed-in cfg object is mutated in place so background loops that are
    already holding it start using the new ID without a restart.
    """
    if old_chat_id == new_chat_id:
        return cfg
    if cfg is None:
        cfg = load_chat(old_chat_id)
    if cfg is None:
        logger.warning(f"Migration {old_chat_id} -> {new_chat_id}: old chat not in registry")
        return None

    cfg.chat_id = new_chat_id
    cfg.active = True
    save_chat(cfg)

    with sqlite3.connect(REGISTRY_DB) as conn:
        conn.execute("DELETE FROM chats WHERE chat_id=?", (old_chat_id,))

    logger.info(f"Chat migrated: [{cfg.name}] {old_chat_id} -> {new_chat_id}")
    return cfg


def get_admin_ids() -> list[int]:
    """Get all admin user IDs from registry + env var."""
    env_admins = env_int_list("ADMIN_IDS")
    try:
        with sqlite3.connect(REGISTRY_DB) as conn:
            rows = conn.execute("SELECT user_id FROM admin_ids").fetchall()
        db_admins = [r[0] for r in rows]
    except Exception:
        db_admins = []
    return list(set(env_admins + db_admins))


def add_admin(user_id: int, name: str = ""):
    with sqlite3.connect(REGISTRY_DB) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO admin_ids (user_id, name) VALUES (?,?)",
            (user_id, name)
        )


def remove_admin(user_id: int):
    with sqlite3.connect(REGISTRY_DB) as conn:
        conn.execute("DELETE FROM admin_ids WHERE user_id=?", (user_id,))


def seed_from_env():
    """
    On first run, seed the registry from environment variables.
    This migrates your existing .env config into the DB automatically.
    """
    import os
    seeded = []

    # Admin control chat
    admin_chat_id = env_int("ADMIN_CHAT_ID")
    if admin_chat_id and not load_chat(admin_chat_id):
        cfg = ChatConfig(
            chat_id          = admin_chat_id,
            name             = "admin_control",
            role             = "admin",
            signup_method    = "none",
            enable_moderation= False,
            enable_assistant = False,
            assistant_tone   = "admin",
            db_path          = "admin_chat.db",
        )
        save_chat(cfg)
        seeded.append("admin_control")

    # Main volleyball group
    main_chat_id = env_int("MAIN_CHAT_ID") or env_int("CHAT_ID")
    sheet_id     = env_str("SIGNUP_SHEET_ID")
    if main_chat_id and not load_chat(main_chat_id):
        cfg = ChatConfig(
            chat_id             = main_chat_id,
            name                = "main",
            role                = "main",
            topic_announcements = env_int("TOPIC_ANNOUNCEMENTS", 0),
            topic_helpful       = env_int("TOPIC_HELPFUL", 0),
            topic_photos        = env_int("TOPIC_PHOTOS", 0),
            topic_chat          = env_int("TOPIC_CHAT", 0),
            signup_method       = "sheets",
            signup_sheet_id     = sheet_id,
            signup_sheet_url    = f"https://docs.google.com/spreadsheets/d/{sheet_id}/edit?usp=sharing",
            quorum_outdoor      = env_int("QUORUM_OUTDOOR", 8),
            quorum_indoor       = env_int("QUORUM_INDOOR", 10),
            enable_sheets       = True,
            enable_moderation   = True,
            enable_assistant    = True,
            assistant_tone      = "neutral",
            db_path             = env_str("MAIN_DB_PATH", "volleyball_bot.db"),
        )
        save_chat(cfg)
        seeded.append("main")

    # Beginners group
    beginners_id = env_int("BEGINNERS_CHAT_ID")
    if beginners_id and not load_chat(beginners_id):
        cfg = ChatConfig(
            chat_id             = beginners_id,
            name                = "beginners",
            role                = "beginners",
            topic_announcements = env_int("BEGINNERS_TOPIC_ANNOUNCEMENTS", 0),
            topic_chat          = env_int("BEGINNERS_TOPIC_CHAT", 0),
            signup_method       = "poll",
            quorum_poll         = env_int("BEGINNERS_QUORUM", 6),
            enable_vote_agent   = True,
            enable_day_before   = True,
            enable_moderation   = True,
            enable_assistant    = True,
            assistant_tone      = "fun_beginner",
            db_path             = env_str("BEGINNERS_DB_PATH", "beginners_bot.db"),
        )
        save_chat(cfg)
        seeded.append("beginners")

    if seeded:
        logger.info(f"Seeded registry from .env: {seeded}")
    return seeded
