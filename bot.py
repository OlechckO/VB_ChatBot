"""
Dallas Volleyball Bot — Universal multi-chat bot.
One token, one process, handles all group chats with separate rules per chat.
New chats added live from the admin control chat — no restart needed.
"""

import asyncio, logging, sys, os
from envutil import env_int
from telegram import Update
from telegram.ext import Application, CommandHandler, MessageHandler, PollAnswerHandler, filters, ContextTypes

logging.basicConfig(
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    level=logging.INFO,
    handlers=[logging.StreamHandler(sys.stdout), logging.FileHandler("bot.log")],
)
# These log full request URLs at INFO — which includes the bot token in every
# Telegram API call. Keep them at WARNING so the token never reaches bot.log.
for _noisy in ("httpx", "httpcore", "telegram", "apscheduler"):
    logging.getLogger(_noisy).setLevel(logging.WARNING)
logger = logging.getLogger(__name__)

try:
    from dotenv import load_dotenv; load_dotenv()
except ImportError:
    pass

BOT_TOKEN         = os.getenv("BOT_TOKEN", "")
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
AI_MODEL          = os.getenv("AI_MODEL",       "claude-haiku-4-5")
AI_MODEL_SMART    = os.getenv("AI_MODEL_SMART", "claude-sonnet-5")
GOOGLE_CREDENTIALS_FILE = os.getenv("GOOGLE_CREDENTIALS_FILE", "google_credentials.json")

# TRACE=1 logs every incoming message plus the respond/stay-silent decision.
# Invaluable while tuning triggers — a silent bot is otherwise indistinguishable
# from one that never received the message at all.
TRACE = env_int("TRACE", 0) == 1

GLOBAL_CFG = {
    "ANTHROPIC_API_KEY": ANTHROPIC_API_KEY,
    "AI_MODEL":          AI_MODEL,
    "AI_MODEL_SMART":    AI_MODEL_SMART,
    "GOOGLE_CREDENTIALS_FILE": GOOGLE_CREDENTIALS_FILE,
    "WARN_BEFORE_MUTE":  env_int("WARN_BEFORE_MUTE", 2),
    "MUTE_BEFORE_BAN":   env_int("MUTE_BEFORE_BAN", 1),
    "MUTE_DURATION_SECONDS": env_int("MUTE_DURATION_SECONDS", 86400),
    "ADMIN_IDS":         [],  # populated in main() after registry loads
}

from chat_registry import load_all_chats, seed_from_env, get_admin_ids, init_registry, migrate_chat

# Live-reloadable state
CHAT_CONFIGS = {}
ADMIN_IDS    = []

def is_admin(uid): return uid in ADMIN_IDS
def get_cfg(cid):  return CHAT_CONFIGS.get(cid)


def init_all_dbs():
    from storage import init_db
    from rag import init_rag
    for cfg in CHAT_CONFIGS.values():
        init_db(cfg.db_path)
        init_rag(cfg.db_path)
        logger.info(f"DB ready [{cfg.name}]: {cfg.db_path}")


# ── Admin control chat commands ───────────────────────────────────────────────

async def _cmd_rules(message, args):
    from agents.admin_nl import cmd_rules
    await cmd_rules(message, args, CHAT_CONFIGS)


async def _cmd_forget(message, args):
    from agents.admin_nl import cmd_forget
    await cmd_forget(message, args, CHAT_CONFIGS)


async def handle_admin_chat(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Route all commands from the admin control chat."""
    message = update.effective_message
    if not message or not message.text: return
    if not is_admin(update.effective_user.id): return

    text = message.text.strip()
    if not text.startswith("/"):
        # Plain language: only when the bot is tagged or replied to, so normal
        # talk between admins is left alone.
        uname = (ctx.bot.username or "").lower()
        tagged = bool(uname) and f"@{uname}" in text.lower()
        r = message.reply_to_message
        replied = bool(r and r.from_user and r.from_user.id == ctx.bot.id)
        if tagged or replied:
            from agents.admin_nl import handle_admin_freeform
            await handle_admin_freeform(update, ctx, CHAT_CONFIGS, GLOBAL_CFG)
        return

    parts   = text.split()
    command = parts[0].split("@")[0].lower().lstrip("/")
    args    = parts[1:]

    from agents.admin_chat import (
        cmd_add_chat, cmd_list_chats, cmd_set_option, cmd_remove_chat,
        cmd_add_admin_user, cmd_remove_admin_user, cmd_broadcast,
        cmd_incidents, cmd_mood_all, cmd_update_mod, cmd_update_assistant,
    )

    dispatch = {
        "add_chat":          lambda: cmd_add_chat(ctx.bot, message, args, GLOBAL_CFG, CHAT_CONFIGS),
        "list_chats":        lambda: cmd_list_chats(message, CHAT_CONFIGS),
        "set_option":        lambda: cmd_set_option(message, args, CHAT_CONFIGS),
        "remove_chat":       lambda: cmd_remove_chat(message, args, CHAT_CONFIGS),
        "add_admin":         lambda: cmd_add_admin_user(ctx.bot, message, args, ADMIN_IDS),
        "remove_admin":      lambda: cmd_remove_admin_user(message, args, ADMIN_IDS),
        "broadcast":         lambda: cmd_broadcast(ctx.bot, message, args, CHAT_CONFIGS),
        "incidents":         lambda: cmd_incidents(message, args, CHAT_CONFIGS),
        "mood_all":          lambda: cmd_mood_all(message, CHAT_CONFIGS),
        "update_mod":        lambda: cmd_update_mod(message, args, CHAT_CONFIGS),
        "update_assistant":  lambda: cmd_update_assistant(message, args, CHAT_CONFIGS),
        "rag_stats":         lambda: cmd_rag_stats_all(message),
        "learn":             lambda: cmd_learn_admin(message, args),
        "profile":           lambda: cmd_profile(message, args),
        "status":            lambda: cmd_status(message),
        "roster":            lambda: cmd_roster(message),
        "weather":           lambda: cmd_weather_admin(message, args),
        "rules":             lambda: _cmd_rules(message, args),
        "forget":            lambda: _cmd_forget(message, args),
        "help":              lambda: cmd_admin_help(message),
    }

    fn = dispatch.get(command)
    if fn:
        try: await fn()
        except Exception as e:
            logger.error(f"Admin command error [{command}]: {e}")
            await message.reply_text(f"Error: {e}")
    else:
        # Unknown command in admin chat — show help hint
        await message.reply_text(f"Unknown command: /{command}\nSend /help to see all commands.")


async def cmd_weather_admin(message, args):
    query = " ".join(args) if args else "today evening"
    try:
        import sys, os
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from weather import get_weather_for_query, get_week_outlook
        if any(w in query.lower() for w in ["week","7 day"]):
            text = await get_week_outlook()
        else:
            text = await get_weather_for_query(query)
        await message.reply_text(text)
    except Exception as e:
        await message.reply_text(f"Weather error: {e}")


async def cmd_admin_help(message):
    await message.reply_text(
        "\U0001f527 <b>Admin Control Chat Commands</b>\n\n"
        "<b>Chat management:</b>\n"
        "  /add_chat here NAME ROLE \u2014 register this chat\n"
        "  /list_chats \u2014 show all registered chats\n"
        "  /set_option \u2014 change a chat setting live\n"
        "  /remove_chat \u2014 deactivate a chat\n\n"
        "<b>Admin management:</b>\n"
        "  /add_admin \u2014 grant admin rights\n"
        "  /remove_admin \u2014 revoke admin rights\n\n"
        "<b>Knowledge base:</b>\n"
        "  /learn CHATNAME TEXT \u2014 add to a chat\n"
        "  /learn all TEXT \u2014 add to all chats\n\n"
        "<b>Monitoring:</b>\n"
        "  /mood_all \u2014 mood scores\n"
        "  /incidents N \u2014 recent mod actions\n"
        "  /status \u2014 signup status (main)\n"
        "  /roster \u2014 training roster (beginners)\n"
        "  /rag_stats \u2014 knowledge base stats\n"
        "  /profile NAME \u2014 player profile\n\n"
        "<b>Announcements:</b>\n"
        "  /broadcast \u2014 reply to msg, sends to all chats\n"
        "  /announce \u2014 reply to msg, posts as announcement\n"
        "  /post_poll \u2014 post training poll (default options)\n"
        "  /post_poll_custom \u2014 post poll with your own options\n\n"
        "<b>Customization:</b>\n"
        "  /update_mod CHAT NOTES \u2014 tweak moderation\n"
        "  /update_assistant CHAT NOTES \u2014 tweak AI tone",
        parse_mode="HTML"
    )


# ── Shared admin commands (work from private chat too) ────────────────────────

async def cmd_learn_admin(message, args):
    if not args:
        await message.reply_text("Usage: /learn <chat_name|all> <text>\nExample: /learn beginners No training July 4th"); return
    target = args[0].lower()
    text   = " ".join(args[1:])
    if not text:
        await message.reply_text("Include text after the chat name."); return
    importance = 3 if text.startswith("!important") else 2
    text = text.replace("!important","").strip()
    from rag import ingest_admin_knowledge
    if target == "all":
        for cfg in CHAT_CONFIGS.values():
            if cfg.role != "admin":
                ingest_admin_knowledge(cfg.db_path, text, importance=importance)
        await message.reply_text(f"\u2705 Added to ALL chats\n<i>{text[:200]}</i>", parse_mode="HTML")
    else:
        cfg = next((c for c in CHAT_CONFIGS.values() if c.name == target), None)
        if not cfg:
            await message.reply_text(f"Chat \'{target}\' not found. Use /list_chats."); return
        ingest_admin_knowledge(cfg.db_path, text, importance=importance)
        await message.reply_text(
            f"\u2705 Added to <b>[{target}]</b>\n<i>{text[:200]}</i>", parse_mode="HTML"
        )


async def cmd_rag_stats_all(message):
    from rag import get_rag_stats
    lines = ["\U0001f4da <b>RAG stats</b>\n"]
    for cfg in CHAT_CONFIGS.values():
        stats = get_rag_stats(cfg.db_path)
        lines.append(f"<b>[{cfg.name}]</b> — {stats['total']} chunks")
        for src, n in stats.get("by_source",{}).items():
            lines.append(f"  {src}: {n}")
        lines.append("")
    await message.reply_text("\n".join(lines), parse_mode="HTML")


async def cmd_status(message):
    main_cfg = next((c for c in CHAT_CONFIGS.values() if c.signup_method == "sheets"), None)
    if not main_cfg:
        await message.reply_text("No sheets-based chat configured."); return
    try:
        from sheets import get_signup_data
        data  = await asyncio.to_thread(
            get_signup_data,
            main_cfg.signup_sheet_id or None,
            main_cfg.quorum_outdoor,
            main_cfg.quorum_indoor,
        )
        games = data.get("games", [])
        lines = [f"\U0001f4ca <b>Signup — {data.get('week','this week')}</b>\n"]
        for g in games:
            if g["signed_up"] > 0:
                icon = "\U0001f3e0" if g["type"]=="indoor" else "\U0001f3d6\ufe0f"
                st   = "\u2705 QUORUM" if g["quorum_reached"] else f"\u23f3 {g['signed_up']}/{g['quorum']}"
                lines.append(f"{icon} <b>{g['day_label']} ({g['type']})</b> — {st}")
                for name, cnt, label in g.get("players",[]):
                    lines.append(f"  \u2022 {label}")
                lines.append("")
        await message.reply_text("\n".join(lines) or "No signups yet", parse_mode="HTML")
    except Exception as e:
        await message.reply_text(f"Sheet error: {e}")


async def cmd_roster(message):
    beg = next((c for c in CHAT_CONFIGS.values() if c.signup_method == "poll"), None)
    if not beg:
        await message.reply_text("No poll-based chat configured."); return
    from agents.vote_agent import get_roster_text
    text = await get_roster_text(beg)
    await message.reply_text(text, parse_mode="HTML")


async def cmd_profile(message, args):
    import sqlite3, traceback as tb, html as _html
    name_query = " ".join(args).strip() if args else ""
    if not name_query:
        await message.reply_text("Usage: /profile <name>"); return
    await message.reply_text(f"Building profile for \'{name_query}\'...")
    try:
        all_rows = []
        for cfg in CHAT_CONFIGS.values():
            conn = sqlite3.connect(cfg.db_path)
            rows = conn.execute(
                "SELECT author,text,timestamp,topic FROM rag_chunks WHERE author LIKE ? ORDER BY timestamp ASC",
                (f"%{name_query}%",)
            ).fetchall()
            conn.close()
            all_rows.extend([(str(r[0]),str(r[1]),str(r[2]),str(r[3])) for r in rows])
        if not all_rows:
            await message.reply_text(f"No messages found for \'{name_query}\'"); return
        total       = len(all_rows)
        author_name = all_rows[-1][0]
        first_date  = all_rows[0][2][:10]
        last_date   = all_rows[-1][2][:10]
        tc = {}
        for r in all_rows:
            t = r[3] or "general"; tc[t] = tc.get(t,0)+1
        topic_s = ", ".join(f"{t}:{n}" for t,n in sorted(tc.items(),key=lambda x:x[1],reverse=True)[:4])
        step   = max(1, total//40)
        sample = "\n".join(f"[{r[2][:10]}] {r[1][:120]}" for r in all_rows[::step][:40])
        from llm import call_claude, text_of
        data = await call_claude(
            ANTHROPIC_API_KEY, GLOBAL_CFG["AI_MODEL_SMART"],
            messages=[{"role": "user", "content":
                f"Analyze {total} messages from volleyball player {author_name} "
                f"({first_date}\u2192{last_date}). Write 150-200 word practical personality profile: "
                f"communication style, languages, positive traits, how bot should talk to them.\n\nSample:\n{sample}"
            }],
            max_tokens=400,
            purpose="player_profile",
        )
        ai_profile = text_of(data)
        await message.reply_text(
            f"\U0001f464 <b>{_html.escape(author_name)}</b>\n"
            f"Messages: <b>{total}</b> | {first_date} \u2192 {last_date}\n"
            f"Topics: {_html.escape(topic_s)}\n\n"
            f"\U0001f9e0 <b>AI profile:</b>\n{_html.escape(ai_profile)}",
            parse_mode="HTML"
        )
    except Exception as e:
        logger.error(f"Profile error: {e}\n{tb.format_exc()}")
        await message.reply_text(f"Error: {e}")


# ── General message router ────────────────────────────────────────────────────

async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "\U0001f3d0 Dallas Volleyball Bot\n"
        "Managing multiple group chats from one bot!\n\n"
        "Type /help in the admin chat for management commands."
    )

async def cmd_get_topic_ids(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    tid = update.message.message_thread_id
    cid = update.effective_chat.id
    uid = update.effective_user.id
    await update.message.reply_text(
        f"Chat ID: `{cid}`\nTopic ID: `{tid}`\nYour user ID: `{uid}`",
        parse_mode="Markdown"
    )

async def cmd_announce(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("\u26d4 Admin only"); return
    import re
    message = update.effective_message
    args    = ctx.args or []

    target_name = None
    for flag in ("--main","--beginners"):
        if flag.lstrip("-") in [a.lstrip("-") for a in args]:
            target_name = flag.lstrip("-")

    if message.reply_to_message:
        source = message.reply_to_message
        ann_text = source.text or source.caption or ""
        entities = list(source.entities or source.caption_entities or [])
        use_copy, src_cid, src_mid = True, source.chat_id, source.message_id
    else:
        full = (message.text or "").replace("/announce","",1)
        for f in ("--main","--beginners"): full = full.replace(f,"")
        ann_text = full.strip()
        entities, use_copy = [], False
        src_cid, src_mid = message.chat_id, message.message_id

    if not ann_text:
        await message.reply_text("Reply to your message with /announce, or /announce [--main|--beginners] <text>"); return

    in_chat = get_cfg(update.effective_chat.id)
    if target_name:
        target = next((c for c in CHAT_CONFIGS.values() if c.name == target_name), None)
    else:
        target = in_chat or next(iter(CHAT_CONFIGS.values()), None)
    if not target:
        await message.reply_text("No target chat configured."); return

    button_url = None
    for ent in entities:
        if ent.type == "text_link" and ent.url and any(k in ent.url for k in ["maps","google","urldefense"]):
            button_url = ent.url; break
    if not button_url:
        urls = re.findall(r"https?://[^\s\)\]]+", ann_text)
        for u in urls:
            if any(k in u for k in ["maps","google","urldefense"]): button_url = u; break
        if not button_url and urls: button_url = urls[0]

    from telegram import InlineKeyboardMarkup, InlineKeyboardButton
    kb = InlineKeyboardMarkup([[InlineKeyboardButton("\U0001f4cd Location / \u0410\u0434\u0440\u0435\u0441", url=button_url)]]) if button_url else None
    th = target.topic_announcements or None

    try:
        if use_copy:
            msg = await ctx.bot.copy_message(chat_id=target.chat_id, from_chat_id=src_cid,
                                             message_id=src_mid, message_thread_id=th, reply_markup=kb)
        else:
            msg = await ctx.bot.send_message(chat_id=target.chat_id, message_thread_id=th,
                                             text=ann_text, parse_mode=None, reply_markup=kb,
                                             disable_web_page_preview=True)
        try: await ctx.bot.pin_chat_message(chat_id=target.chat_id, message_id=msg.message_id)
        except: pass
        try:
            from rag import ingest_announcement
            ingest_announcement(target.db_path, ann_text)
        except Exception as e:
            logger.warning(f"Could not save announcement to RAG: {e}")
        await message.reply_text(f"\u2705 Posted to [{target.name}], pinned, and added to my memory!")

        if target.enable_day_before:
            import re as _re
            tm = _re.search(r"(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2})", ann_text)
            if tm:
                from agents.vote_agent import schedule_day_before_reminder
                asyncio.create_task(schedule_day_before_reminder(ctx.bot, target, tm.group(1), ann_text))
                await message.reply_text("\u23f0 Day-before reminder scheduled!")
            else:
                await message.reply_text("\U0001f4a1 Add game datetime as YYYY-MM-DD HH:MM in text to enable auto-reminder.")
    except Exception as e:
        logger.error(f"Announce error: {e}")
        await message.reply_text(f"\u274c Error: {e}")


async def cmd_remember(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Reply to any announcement with /remember [--beginners] to add it to the bot's memory."""
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("\u26d4 Admin only"); return
    message = update.effective_message
    src = message.reply_to_message
    text = (src.text or src.caption or "") if src else ""
    if not text:
        await message.reply_text("Reply to an announcement with /remember (add --beginners for that chat)."); return
    args = " ".join(ctx.args or [])
    cfg = get_cfg(update.effective_chat.id)
    if not cfg or cfg.role == "admin":
        want = "beginners" if "--beginners" in args else "main"
        cfg = next((c for c in CHAT_CONFIGS.values() if c.name == want), None)
    if not cfg:
        await message.reply_text("No target chat found."); return
    from rag import ingest_announcement
    ingest_announcement(cfg.db_path, text)
    await message.reply_text(f"\u2705 Added to [{cfg.name}] memory as an announcement.")


async def cmd_post_poll(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("\u26d4 Admin only"); return
    beg = next((c for c in CHAT_CONFIGS.values() if c.signup_method == "poll"), None)
    if not beg:
        await update.message.reply_text("No poll-based chat configured."); return
    from agents.vote_agent import post_training_poll
    await post_training_poll(ctx.bot, beg)
    await update.message.reply_text("\u2705 Training poll posted!")


async def cmd_post_poll_custom(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """
    Post a training poll with your own custom options.

    Usage:
      /post_poll_custom
      Question text here (optional — leave blank for default)
      --
      Tuesday, June 9, 7/8 PM, sand or indoor (Frisco Flyers)
      Thursday, June 11, 7/8 PM, sand or indoor (Frisco Flyers)
      Saturday, June 13, 10AM+, picnic at Little Elm Park
      Sunday, June 14, 7/8 PM, sand or indoor (Frisco Flyers)
      Any day, indoor only

    Each line after -- becomes one poll option.
    If no -- separator, each line is an option and default question is used.
    Max 10 options (Telegram limit).
    """
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("\u26d4 Admin only"); return

    beg = next((c for c in CHAT_CONFIGS.values() if c.signup_method == "poll"), None)
    if not beg:
        await update.message.reply_text("No poll-based chat configured."); return

    text = (update.effective_message.text or "").replace("/post_poll_custom", "", 1).strip()

    if not text:
        await update.message.reply_text(
            "Usage: /post_poll_custom\n"
            "Poll title / question\n"
            "--\n"
            "Option 1\n"
            "Option 2\n"
            "Option 3\n\n"
            "Example:\n\n"
            "/post_poll_custom\n"
            "Хочу на тренировку на этой неделе (8-14 июня)!\n"
            "--\n"
            "Вторник 9 июня, 7/8 вечера, песок/зал (Frisco Флаерз)\n"
            "Четверг 11 июня, 7/8 вечера, песок/зал (Frisco Флаерз)\n"
            "Суббота 13 июня, 10AM, пикник в парке Литл Элм\n"
            "Воскресенье 14 июня, 7/8 вечера, песок/зал\n\n"
            "Or for a single event:\n\n"
            "/post_poll_custom\n"
            "Тренировка в субботу 21 июня!\n"
            "--\n"
            "Да, приду! / Yes, I am in!\n"
            "Возможно / Maybe\n"
            "Не смогу / Can not make it"
        )
        return

    # Parse: everything before the separator is the question, after is options
    # Supported separators: ---, ===, >>>, or a blank line
    import re as _re
    sep_match = _re.search(r"\n(---|===|>>>|\u2014\u2014|---)\n", text)
    if sep_match:
        parts    = text.split(sep_match.group(0), 1)
        question = parts[0].strip()
        opts_raw = parts[1]
    elif "\n\n" in text:
        # Blank line as separator
        parts    = text.split("\n\n", 1)
        question = parts[0].strip()
        opts_raw = parts[1]
    else:
        # No separator — first line is question, rest are options
        lines    = text.splitlines()
        question = lines[0].strip() if lines else ""
        opts_raw = "\n".join(lines[1:])

    options = [line.strip() for line in opts_raw.splitlines() if line.strip()]

    if not question:
        await update.message.reply_text(
            "Please provide a poll title/question before the --\n\n"
            "Example:\n"
            "/post_poll_custom\n"
            "Тренировка 21 июня!\n"
            "--\n"
            "Да, приду!\n"
            "Не смогу"
        )
        return

    if len(options) < 2:
        await update.message.reply_text("Need at least 2 options. Each line after -- is one option."); return
    if len(options) > 10:
        await update.message.reply_text(f"Too many options ({len(options)}). Telegram allows max 10."); return

    # Telegram poll question limit is 300 chars
    question = question[:300]

    target_thread = beg.topic_announcements or None

    try:
        msg = await ctx.bot.send_poll(
            chat_id=beg.chat_id,
            message_thread_id=target_thread,
            question=question,
            options=options,
            is_anonymous=False,
            allows_multiple_answers=True,  # allow voting for multiple days
        )

        # Save poll state
        from agents.vote_agent import save_poll_state
        from datetime import date, timedelta
        today = date.today()
        mn    = today + timedelta(days=(7 - today.weekday()) % 7 or 7)
        su    = mn + timedelta(days=6)
        save_poll_state(beg.chat_id, beg.db_path, {
            "poll_id":         str(msg.poll.id),
            "message_id":      msg.message_id,
            "voters":          [],
            "voter_ids":       [],
            "option_votes":    {opt: [] for opt in options},
            "quorum_reached":  False,
            "quorum_notified": False,
            "game_announced":  False,
            "game_time":       None,
            "week":            f"{mn.strftime('%b %d')}\u2013{su.strftime('%b %d')}",
            "options":         options,
        })

        await update.message.reply_text(
            f"\u2705 Poll posted to [{beg.name}]!\n"
            f"Question: {question[:80]}...\n"
            f"Options: {len(options)}\n\n"
            f"\U0001f4a1 Bot will notify you when {beg.quorum_poll}+ players vote for any option."
        )

    except Exception as e:
        await update.message.reply_text(f"\u274c Error posting poll: {e}")


async def cmd_signup_post(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("\u26d4 Admin only"); return
    message = update.effective_message
    full    = message.text or ""
    body    = full.replace("/signup_post","",1).strip()
    if not body:
        await message.reply_text("Paste your signup text after /signup_post"); return
    from agents.signup_parser import extract_sheet_url
    sheet_url = extract_sheet_url(body)
    main_cfg  = next((c for c in CHAT_CONFIGS.values() if c.name == "main"), None)
    if not main_cfg:
        await message.reply_text("Main chat not configured."); return
    from agents.signup import post_verbatim
    await post_verbatim(ctx.bot, body, sheet_url=sheet_url, pin=True,
                        source_chat_id=message.chat_id,
                        source_message_id=message.message_id, cfg=main_cfg)
    try:
        from rag import ingest_announcement
        ingest_announcement(main_cfg.db_path, body)
    except Exception as e:
        logger.warning(f"Could not save signup post to RAG: {e}")
    await message.reply_text(f"\u2705 Posted to Announcements and added to my memory\n{'\u2705 Sheet link found' if sheet_url else '\u26a0\ufe0f No sheet link'}")


async def cmd_test_mod(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id): return
    text = " ".join(ctx.args) if ctx.args else ""
    if not text:
        await update.message.reply_text("Usage: /test_mod <text>"); return
    cfg = next(iter(CHAT_CONFIGS.values()))
    from agents.moderator import test_moderate
    await update.message.reply_text("\u23f3 Analyzing...")
    report = await test_moderate(ctx.bot, update.effective_message, text, GLOBAL_CFG, cfg)
    await update.message.reply_text(report, parse_mode="HTML")


async def cmd_unmute(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id): return
    args = ctx.args or []
    if not args:
        await update.message.reply_text("Usage: /unmute <user_id> [--main|--beginners]"); return
    uid = int(args[0])
    tname = "main"
    if "--beginners" in args: tname = "beginners"
    cfg = next((c for c in CHAT_CONFIGS.values() if c.name == tname), None)
    if not cfg:
        await update.message.reply_text(f"Chat \'{tname}\' not configured."); return
    from telegram import ChatPermissions
    await ctx.bot.restrict_chat_member(chat_id=cfg.chat_id, user_id=uid,
        permissions=ChatPermissions(can_send_messages=True, can_send_polls=True,
                                    can_send_other_messages=True, can_add_web_page_previews=True))
    await update.message.reply_text(f"\u2705 User {uid} unmuted in [{tname}]")


async def cmd_weather(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """
    Get volleyball-relevant weather for Plano TX via Claude web search.
    Usage:
      /weather              → today evening forecast
      /weather saturday     → Saturday forecast
      /weather this week    → weekly outlook
    """
    query = " ".join(ctx.args) if ctx.args else "today evening"
    try:
        await update.message.reply_text("⏳ Checking weather for Plano TX...")
        from agents.assistant import ask_weather_claude
        text = await ask_weather_claude(
            ANTHROPIC_API_KEY, AI_MODEL_SMART, query
        )
        if not text:
            await update.message.reply_text("⚠️ Could not get weather. Try weather.com for Plano TX 75025.")
        else:
            await update.message.reply_text(f"🌤️ {text}")
    except Exception as e:
        logger.error(f"Weather command error: {e}")
        await update.message.reply_text(f"❌ Weather error: {e}")


async def cmd_add_chat_group(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """
    /add_chat <chat_id> <name> <role> [flags] — register a group.

    Without this, registering a chat required a configured ADMIN_CHAT_ID, so an
    install that never set one had no way to add a group at all.
    """
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("⛔ Admin only"); return
    args = list(ctx.args or [])
    # "here" (or any non-numeric first argument) means this chat — looking the
    # ID up by hand is the step people get wrong, and it changes on its own
    # when Telegram converts a group to a supergroup.
    if args and not args[0].lstrip("-").isdigit():
        args.insert(0, str(update.effective_chat.id))
        if len(args) > 1 and args[1].lower() == "here":
            args.pop(1)
    from agents.admin_chat import cmd_add_chat
    await cmd_add_chat(ctx.bot, update.effective_message, args,
                       GLOBAL_CFG, CHAT_CONFIGS)


async def cmd_remove_chat_group(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """/remove_chat <name> — deactivate a registered chat."""
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("⛔ Admin only"); return
    from agents.admin_chat import cmd_remove_chat
    await cmd_remove_chat(update.effective_message, ctx.args or [], CHAT_CONFIGS)


async def cmd_set_option_group(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """
    /set_option <chat> <option> <value> — change a chat setting live.

    Previously reachable only from the admin control chat, which meant an
    install without ADMIN_CHAT_ID had no way to change a stored setting at
    all: editing .env does nothing once the registry row exists.
    """
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("⛔ Admin only"); return
    from agents.admin_chat import cmd_set_option
    await cmd_set_option(update.effective_message, ctx.args or [], CHAT_CONFIGS)


async def cmd_list_chats_group(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """/list_chats — show every registered chat and its settings."""
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("⛔ Admin only"); return
    from agents.admin_chat import cmd_list_chats
    await cmd_list_chats(update.effective_message, CHAT_CONFIGS)


async def cmd_costs(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """/costs — Claude calls, tokens and estimated spend since the last restart."""
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("⛔ Admin only"); return
    from llm import STATS
    await update.message.reply_text(STATS.report(), parse_mode="HTML")


async def cmd_status_group(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """/status — works in any chat, not just the admin control chat."""
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("⛔ Admin only"); return
    await cmd_status(update.effective_message)


async def cmd_roster_group(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """/roster — works in any chat, not just the admin control chat."""
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("⛔ Admin only"); return
    await cmd_roster(update.effective_message)


async def route_migration(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """
    Follow a group when Telegram converts it to a supergroup.

    The conversion hands the group a brand new chat_id (it is triggered by
    things as ordinary as making the bot an admin). Telegram announces it with
    a service message carrying migrate_to_chat_id in the old chat and
    migrate_from_chat_id in the new one. Without acting on it the registry
    keeps the dead ID and the bot goes silent in that group for good.
    """
    message = update.effective_message
    if not message:
        return

    if message.migrate_to_chat_id:
        old_id, new_id = update.effective_chat.id, message.migrate_to_chat_id
    elif message.migrate_from_chat_id:
        old_id, new_id = message.migrate_from_chat_id, update.effective_chat.id
    else:
        return

    cfg = CHAT_CONFIGS.get(old_id)
    if not cfg:
        logger.info(f"Chat migrated {old_id} -> {new_id}, but {old_id} was not registered")
        return

    migrate_chat(old_id, new_id, cfg)   # mutates cfg in place
    CHAT_CONFIGS.pop(old_id, None)
    CHAT_CONFIGS[new_id] = cfg
    logger.info(f"Registry follows [{cfg.name}] to supergroup {new_id}")


# Chats we have already told an admin about, so the hint is sent once per run.
_UNREGISTERED_NOTIFIED = set()


async def _hint_unregistered(update: Update, ctx: ContextTypes.DEFAULT_TYPE, chat_id: int):
    """
    Tell an admin why the bot said nothing, instead of dropping their @mention.

    Staying silent in an unknown chat is correct for strangers, but an admin
    calling the bot by name and getting nothing back looks exactly like a
    crashed bot.
    """
    message = update.effective_message
    if chat_id in _UNREGISTERED_NOTIFIED:
        return
    if not is_admin(update.effective_user.id):
        return
    username = (ctx.bot.username or "").lower()
    text = (message.text or message.caption or "").lower()
    if not username or f"@{username}" not in text:
        return
    _UNREGISTERED_NOTIFIED.add(chat_id)
    await message.reply_text(
        f"⚠️ This chat is not registered, so I stay silent here.\n"
        f"Chat ID: {chat_id}\n"
        f"Register it with: /add_chat here <name> <role>"
    )


async def route_message(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    message = update.effective_message
    if not message: return
    user = message.from_user
    if not user or user.is_bot: return

    chat_id   = update.effective_chat.id
    cfg       = get_cfg(chat_id)

    if TRACE:
        preview = (message.text or message.caption or "")[:60]
        logger.info(f"TRACE in  chat={chat_id} from={user.full_name!r} text={preview!r}")

    # Admin chat — route to admin command handler
    admin_cfg = next((c for c in CHAT_CONFIGS.values() if c.role == "admin"), None)
    if admin_cfg and chat_id == admin_cfg.chat_id:
        if is_admin(user.id):
            await handle_admin_chat(update, ctx)
        return

    if not cfg:
        if TRACE:
            logger.info(f"TRACE drop chat={chat_id} is not registered "
                        f"(known: {list(CHAT_CONFIGS)})")
        await _hint_unregistered(update, ctx, chat_id)
        return

    text      = message.text or message.caption or ""
    thread_id = message.message_thread_id or 0

    # Save + RAG ingest
    try:
        from storage import save_message
        from rag import ingest_message
        save_message(cfg.db_path, message.message_id, chat_id, thread_id,
                     user.id, user.username or "", user.full_name, text[:2000])
        ingest_message(cfg.db_path, text[:2000], user.full_name, thread_id)
        if (user.id in ADMIN_IDS and cfg.topic_announcements
                and thread_id == cfg.topic_announcements and len(text) > 60):
            from rag import ingest_announcement
            ingest_announcement(cfg.db_path, text, author=user.full_name)
    except Exception as e:
        logger.warning(f"Storage [{cfg.name}]: {e}")

    # Moderate
    if cfg.enable_moderation and user.id not in ADMIN_IDS:
        try:
            from agents.moderator import moderate
            if await moderate(ctx.bot, message, GLOBAL_CFG, cfg): return
        except Exception as e:
            logger.error(f"Mod [{cfg.name}]: {e}")

    # Assistant
    if cfg.enable_assistant:
        try:
            from agents.assistant import should_respond, handle_assistant_message
            decision = should_respond(message, ctx.bot.username, cfg)
            if TRACE:
                logger.info(f"TRACE assistant respond={decision} "
                            f"(bot_username={ctx.bot.username!r})")
            if decision:
                await handle_assistant_message(message, ctx.bot.username, cfg, GLOBAL_CFG)
        except Exception as e:
            logger.error(f"Assistant [{cfg.name}]: {e}", exc_info=TRACE)
    elif TRACE:
        logger.info(f"TRACE assistant disabled for [{cfg.name}]")


async def route_poll_answer(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    pa = update.poll_answer
    if not pa: return

    from agents.vote_agent import handle_poll_answer, get_poll_state

    if TRACE:
        logger.info(f"TRACE vote from={pa.user.full_name!r} "
                    f"options={pa.option_ids} poll_id={pa.poll_id}")

    handled = False
    for cfg in CHAT_CONFIGS.values():
        if not cfg.enable_vote_agent:
            if TRACE:
                logger.info(f"TRACE vote skip [{cfg.name}] — enable_vote_agent is off")
            continue
        try:
            state = get_poll_state(cfg.chat_id, cfg.db_path)
            saved = str(state.get("poll_id") or "")
            if saved != str(pa.poll_id):
                if TRACE:
                    logger.info(f"TRACE vote skip [{cfg.name}] — stored poll_id={saved!r}")
                continue   # this poll belongs to a different chat
            await handle_poll_answer(ctx.bot, pa, cfg, ADMIN_IDS)
            if TRACE:
                after  = get_poll_state(cfg.chat_id, cfg.db_path)
                counts = {o: len(v) for o, v in after.get("option_votes", {}).items() if v}
                logger.info(f"TRACE vote counted [{cfg.name}] → {counts}")
            handled = True
            break
        except Exception as e:
            logger.error(f"Poll [{cfg.name}]: {e}", exc_info=TRACE)

    if not handled:
        logger.warning(f"Poll answer for poll_id={pa.poll_id} matched no active poll")


# ── Application setup ─────────────────────────────────────────────────────────

def main():
    global CHAT_CONFIGS, ADMIN_IDS

    init_registry()
    seed_from_env()

    CHAT_CONFIGS = load_all_chats()
    ADMIN_IDS    = get_admin_ids()
    GLOBAL_CFG["ADMIN_IDS"] = ADMIN_IDS  # make available to moderator

    if not CHAT_CONFIGS:
        logger.warning("No chats configured yet. Add MAIN_CHAT_ID (and optionally ADMIN_CHAT_ID, BEGINNERS_CHAT_ID) to your .env")

    logger.info(f"Loaded {len(CHAT_CONFIGS)} chats: {[c.name for c in CHAT_CONFIGS.values()]}")
    logger.info(f"Admins: {ADMIN_IDS}")
    init_all_dbs()

    app = Application.builder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start",         cmd_start))
    app.add_handler(CommandHandler("remember",      cmd_remember))
    app.add_handler(CommandHandler("announce",      cmd_announce))
    app.add_handler(CommandHandler("signup_post",   cmd_signup_post))
    app.add_handler(CommandHandler("post_poll",     cmd_post_poll))
    app.add_handler(CommandHandler("post_poll_custom", cmd_post_poll_custom))
    app.add_handler(CommandHandler("test_mod",      cmd_test_mod))
    app.add_handler(CommandHandler("unmute",        cmd_unmute))
    app.add_handler(CommandHandler("get_topic_ids", cmd_get_topic_ids))
    app.add_handler(CommandHandler("weather",       cmd_weather))
    app.add_handler(CommandHandler("status",        cmd_status_group))
    app.add_handler(CommandHandler("roster",        cmd_roster_group))
    app.add_handler(CommandHandler("costs",         cmd_costs))
    app.add_handler(CommandHandler("set_option",    cmd_set_option_group))
    app.add_handler(CommandHandler("list_chats",    cmd_list_chats_group))
    app.add_handler(CommandHandler("add_chat",      cmd_add_chat_group))
    app.add_handler(CommandHandler("remove_chat",   cmd_remove_chat_group))
    app.add_handler(MessageHandler(filters.StatusUpdate.MIGRATE, route_migration))
    app.add_handler(PollAnswerHandler(route_poll_answer))
    app.add_handler(MessageHandler(filters.TEXT | filters.CAPTION, route_message))

    background_tasks = []

    async def on_startup(app):
        me = await app.bot.get_me()
        logger.info(f"Bot started: @{me.username}")
        for cfg in CHAT_CONFIGS.values():
            if cfg.enable_sheets:
                from agents.game import quorum_polling_loop
                background_tasks.append(
                    asyncio.create_task(quorum_polling_loop(app.bot, cfg, ADMIN_IDS),
                                        name=f"quorum:{cfg.name}")
                )

    async def on_shutdown(app):
        """Cancel background loops so Ctrl+C doesn't leave pending tasks."""
        for task in background_tasks:
            task.cancel()
        for task in background_tasks:
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        background_tasks.clear()

    async def on_error(update, context):
        """
        Keep transient network failures to one log line. Telegram polling drops
        connections routinely; without this every hiccup dumps a full traceback.
        """
        from telegram.error import NetworkError, TimedOut, RetryAfter
        err = context.error
        if isinstance(err, (NetworkError, TimedOut, RetryAfter)):
            logger.warning(f"Telegram network issue: {type(err).__name__}: {err}")
        else:
            logger.error(f"Unhandled error: {type(err).__name__}: {err}", exc_info=err)

    app.add_error_handler(on_error)
    app.post_init     = on_startup
    app.post_shutdown = on_shutdown
    logger.info("Starting polling...")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
