"""
Admin Chat Agent — all management commands for the admin control chat.
"""

import logging
import sqlite3
import json
from telegram import Bot, Message
from telegram.constants import ParseMode
from chat_registry import (
    ChatConfig, save_chat, load_chat, load_all_chats,
    deactivate_chat, add_admin, remove_admin
)

logger = logging.getLogger(__name__)


async def cmd_add_chat(bot, message, args, global_cfg, chat_configs):
    """Register a new group chat.
    /add_chat <chat_id> <name> <role> [--signup sheets|poll|none] [--quorum N] [--tone neutral|fun_beginner] [--sheet_id ID] [--db FILE]
    """
    import re
    if len(args) < 3:
        await message.reply_text(
            "<b>/add_chat usage:</b>\n"
            "<code>/add_chat here mygroup custom</code>  ← this chat\n"
            "<code>/add_chat -1009876543 mygroup custom</code>\n"
            "<code>/add_chat -1009876543 mygroup main --signup sheets --sheet_id 1abc</code>\n"
            "<code>/add_chat -1009876543 kids custom --signup poll --quorum 4 --tone fun_beginner</code>",
            parse_mode=ParseMode.HTML
        )
        return
    try:
        chat_id = int(args[0])
        name    = args[1].lower()
        role    = args[2].lower()
    except (ValueError, IndexError):
        await message.reply_text("chat_id must be a number")
        return

    rest = " ".join(args[3:])
    def flag(pat, default): m = re.search(pat, rest); return m.group(1) if m else default

    signup = flag(r"--signup\s+(\w+)", "poll" if role == "beginners" else "none")
    sheet  = flag(r"--sheet_id\s+(\S+)", "")
    tone   = flag(r"--tone\s+(\w+)", "fun_beginner" if role == "beginners" else "neutral")
    db     = flag(r"--db\s+(\S+)", f"chat_{abs(chat_id)}.db")
    qraw   = flag(r"--quorum\s+([\d ]+)", "6")
    qnums  = [int(x) for x in qraw.strip().split() if x.isdigit()]
    qpoll  = qnums[0] if qnums else 6
    qout   = qnums[0] if qnums else 8
    qin    = qnums[1] if len(qnums) > 1 else 10

    cfg = ChatConfig(
        chat_id=chat_id, name=name, role=role,
        signup_method=signup, signup_sheet_id=sheet,
        signup_sheet_url=f"https://docs.google.com/spreadsheets/d/{sheet}/edit" if sheet else "",
        quorum_poll=qpoll, quorum_outdoor=qout, quorum_indoor=qin,
        enable_vote_agent=(signup=="poll"), enable_sheets=(signup=="sheets"),
        enable_day_before=(role=="beginners"),
        enable_moderation=("--no-moderation" not in rest),
        enable_assistant=("--no-assistant" not in rest),
        assistant_tone=tone, db_path=db,
    )
    save_chat(cfg)
    chat_configs[chat_id] = cfg

    from storage import init_db
    from rag import init_rag
    init_db(cfg.db_path)
    init_rag(cfg.db_path)

    await message.reply_text(
        f"\u2705 <b>[{name}]</b> registered\n"
        f"ID: <code>{chat_id}</code>\n"
        f"Role: {role} | Signup: {signup} | Quorum: {qpoll}/{qout}/{qin}\n"
        f"Tone: {tone} | DB: {db}\n"
        f"Mod: {'\u2705' if cfg.enable_moderation else '\u274c'} | "
        f"AI: {'\u2705' if cfg.enable_assistant else '\u274c'}\n\n"
        f"<i>Add the bot to the group and disable BotFather privacy mode.</i>",
        parse_mode=ParseMode.HTML
    )


async def cmd_list_chats(message, chat_configs):
    if not chat_configs:
        await message.reply_text("No chats registered.")
        return
    icons = {"admin":"\U0001f527","main":"\U0001f3d0","beginners":"\U0001f331","custom":"\u2699\ufe0f"}
    lines = ["\U0001f4cb <b>Registered chats:</b>\n"]
    for cfg in chat_configs.values():
        i = icons.get(cfg.role, "\U0001f4cc")
        lines.append(
            f"{i} <b>[{cfg.name}]</b> <code>{cfg.chat_id}</code>\n"
            f"   {cfg.signup_method} | mod:{'\u2705' if cfg.enable_moderation else '\u274c'} "
            f"ai:{'\u2705' if cfg.enable_assistant else '\u274c'} | {cfg.db_path}\n"
        )
    await message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)


async def cmd_set_option(message, args, chat_configs):
    if len(args) < 3:
        await message.reply_text(
            "Usage: /set_option <chat_name> <option> <value>\n"
            "Options: quorum_poll quorum_outdoor quorum_indoor enable_moderation "
            "enable_assistant enable_day_before assistant_tone signup_method"
        )
        return
    name, option, value = args[0].lower(), args[1].lower(), " ".join(args[2:])
    cfg = next((c for c in chat_configs.values() if c.name == name), None)
    if not cfg:
        await message.reply_text(f"Chat '{name}' not found.")
        return
    bool_opts = {"enable_moderation","enable_assistant","enable_day_before","enable_vote_agent","enable_sheets","enable_weekly_post","quorum_public_post"}
    int_opts  = {"quorum_poll","quorum_outdoor","quorum_indoor"}
    if option in bool_opts:
        value = value.lower() in ("true","yes","1","on")
    elif option in int_opts:
        try: value = int(value)
        except: await message.reply_text(f"{option} needs an integer"); return
    if not hasattr(cfg, option):
        await message.reply_text(f"Unknown option: {option}"); return
    old = getattr(cfg, option)
    setattr(cfg, option, value)
    save_chat(cfg)
    chat_configs[cfg.chat_id] = cfg
    await message.reply_text(
        f"\u2705 <b>[{name}]</b> {option}: {old} \u2192 <b>{value}</b>",
        parse_mode=ParseMode.HTML
    )


async def cmd_remove_chat(message, args, chat_configs):
    if not args:
        await message.reply_text("Usage: /remove_chat <name>"); return
    name = args[0].lower()
    cfg = next((c for c in chat_configs.values() if c.name == name), None)
    if not cfg:
        await message.reply_text(f"Chat '{name}' not found."); return
    deactivate_chat(cfg.chat_id)
    del chat_configs[cfg.chat_id]
    await message.reply_text(f"\u2705 [{name}] deactivated.")


async def cmd_add_admin_user(bot, message, args, admin_ids):
    if not args:
        await message.reply_text("Usage: /add_admin <user_id> [name]"); return
    try: uid = int(args[0])
    except: await message.reply_text("user_id must be a number"); return
    name = " ".join(args[1:])
    add_admin(uid, name)
    if uid not in admin_ids: admin_ids.append(uid)
    await message.reply_text(f"\u2705 Admin added: <code>{uid}</code>{(' — '+name) if name else ''}", parse_mode=ParseMode.HTML)


async def cmd_remove_admin_user(message, args, admin_ids):
    if not args:
        await message.reply_text("Usage: /remove_admin <user_id>"); return
    try: uid = int(args[0])
    except: await message.reply_text("user_id must be a number"); return
    remove_admin(uid)
    if uid in admin_ids: admin_ids.remove(uid)
    await message.reply_text(f"\u2705 Admin removed: <code>{uid}</code>", parse_mode=ParseMode.HTML)


async def cmd_broadcast(bot, message, args, chat_configs):
    target_name = None
    rest_args = list(args or [])
    if "--chat" in rest_args:
        idx = rest_args.index("--chat")
        if idx + 1 < len(rest_args):
            target_name = rest_args[idx+1]
            rest_args = rest_args[:idx] + rest_args[idx+2:]

    if message.reply_to_message:
        src  = message.reply_to_message
        text = src.text or src.caption or ""
        use_copy = True
    else:
        text = " ".join(rest_args)
        use_copy = False

    if not text:
        await message.reply_text("Reply to a message with /broadcast or /broadcast <text>"); return

    targets = [c for c in chat_configs.values()
               if c.role != "admin" and c.active and
               (target_name is None or c.name == target_name)]

    sent = []
    for cfg in targets:
        try:
            th = cfg.topic_announcements or None
            if use_copy:
                await bot.copy_message(chat_id=cfg.chat_id, from_chat_id=message.reply_to_message.chat_id,
                                       message_id=message.reply_to_message.message_id, message_thread_id=th)
            else:
                await bot.send_message(chat_id=cfg.chat_id, message_thread_id=th, text=text)
            sent.append(cfg.name)
        except Exception as e:
            logger.error(f"Broadcast [{cfg.name}]: {e}")

    await message.reply_text(f"\u2705 Sent to: {', '.join(sent) or 'none'}")


async def cmd_incidents(message, args, chat_configs):
    limit = int(args[0]) if args and args[0].isdigit() else 10
    lines = [f"\U0001f6a8 <b>Recent incidents (last {limit})</b>\n"]
    for cfg in chat_configs.values():
        if cfg.role == "admin": continue
        try:
            conn = sqlite3.connect(cfg.db_path)
            rows = conn.execute("SELECT full_name,action,reason,timestamp FROM moderation ORDER BY timestamp DESC LIMIT ?", (limit,)).fetchall()
            conn.close()
            if rows:
                lines.append(f"<b>[{cfg.name}]</b>")
                for r in rows:
                    lines.append(f"  {r[1].upper()} {r[0]} — {str(r[2])[:40]} ({str(r[3])[:16]})")
                lines.append("")
        except Exception as e:
            lines.append(f"[{cfg.name}] error: {e}")
    if len(lines) == 1:
        await message.reply_text("No incidents yet.")
    else:
        await message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)


async def cmd_mood_all(message, chat_configs):
    from storage import get_state_for_db
    lines = ["\U0001f321\ufe0f <b>Chat moods</b>\n"]
    for cfg in chat_configs.values():
        if cfg.role == "admin": continue
        mood  = get_state_for_db(cfg.db_path, "chat_mood", {"score":7.0,"recent_negatives":0})
        score = mood.get("score", 7.0)
        bar   = "\U0001f7e2" if score >= 7 else "\U0001f7e1" if score >= 4 else "\U0001f534"
        lines.append(f"{bar} <b>[{cfg.name}]</b> {score:.1f}/10")
    await message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)


async def cmd_update_mod(message, args, chat_configs):
    if len(args) < 2:
        await message.reply_text("Usage: /update_mod <chat_name> <extra instructions>"); return
    name, notes = args[0].lower(), " ".join(args[1:])
    cfg = next((c for c in chat_configs.values() if c.name == name), None)
    if not cfg:
        await message.reply_text(f"Chat '{name}' not found."); return
    cfg.moderation_notes = notes
    save_chat(cfg)
    chat_configs[cfg.chat_id] = cfg
    await message.reply_text(f"\u2705 Mod notes for <b>[{name}]</b>:\n<i>{notes}</i>", parse_mode=ParseMode.HTML)


async def cmd_update_assistant(message, args, chat_configs):
    if len(args) < 2:
        await message.reply_text("Usage: /update_assistant <chat_name> <extra instructions>"); return
    name, notes = args[0].lower(), " ".join(args[1:])
    cfg = next((c for c in chat_configs.values() if c.name == name), None)
    if not cfg:
        await message.reply_text(f"Chat '{name}' not found."); return
    cfg.assistant_notes = notes
    save_chat(cfg)
    chat_configs[cfg.chat_id] = cfg
    await message.reply_text(f"\u2705 Assistant notes for <b>[{name}]</b>:\n<i>{notes}</i>", parse_mode=ParseMode.HTML)
