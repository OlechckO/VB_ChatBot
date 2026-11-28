"""
Assistant Agent — answers volleyball questions using Claude AI + RAG.
Tone adapts per chat config. Handles weather via Claude web search.
"""

import logging
import os
from telegram import Message

from llm import call_claude, text_of

logger = logging.getLogger(__name__)
ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"

# Volleyball-specific trigger keywords
# Matched as substrings against the lowercased message, so the Russian entries
# are word STEMS, not dictionary forms. Russian inflects heavily: "игра" never
# matches "игру"/"игре"/"играем", and "суббота" never matches "субботу" — the
# exact forms people actually type in chat. Keep these as stems.
VOLLEYBALL_KEYWORDS = [
    # English
    "signup","sign up","signed up","game","games","play","playing",
    "quorum","court","venue","indoor","outdoor","sand","schedule",
    "when is","what time","waitlist","cancel","cancelled","training",
    "monday","tuesday","wednesday","thursday","friday","saturday","sunday",
    "oak point","old settlers","carpenter","joe farmer","craig ranch",
    "plano","mckinney","allen","$10","cost","pay","zelle","poll","vote",
    # Russian stems — "запис" covers запись/записаться/записался/записалось
    "запис","игр","кворум","зал","расписан","тренировк","отмен",
    "голос","опрос","песок","песк","площадк","мяч",
    # Weekday stems — "суббот" covers суббота/субботу/субботе.
    # Wednesday is spelled out: the stem "сред" would also catch
    # "среди" and "средство".
    "понедельник","вторник","среда","среду","среде",
    "четверг","пятниц","суббот","воскресень",
    # Weather
    "weather","forecast","rain","wind","hot","cold","temperature","sunny",
    "cloudy","storm","погода","прогноз","дожд","ветер","жарко","холодно",
    "температур","солнечно","облачно","гроза",
]

# A question that is shorter than this is almost always chat noise ("а?", "где?")
MIN_QUESTION_LENGTH = 8

# Openers that make a message a question even without a "?"
QUESTION_STARTERS = [
    "когда", "где", "во сколько", "сколько", "кто", "какой", "какая", "какие",
    "будет ли", "есть ли", "можно ли", "кто-нибудь", "кто нибудь", "подскажите",
    "а когда", "а где", "а кто", "а во сколько",
    "when", "where", "what time", "what", "who", "how many", "how much",
    "is there", "are there", "will there", "does anyone", "anyone know",
    "can i", "can we", "do we", "any chance",
]

WEATHER_KEYWORDS = [
    "weather","forecast","rain","wind","hot","cold","temperature","sunny",
    "cloudy","storm","погода","прогноз","дождь","ветер","жарко","холодно",
    "температура","солнечно","облачно","гроза","будет дождь",
]

TONE_INSTRUCTIONS = {
    "neutral": (
        "Community facts: Indoor games $10/player quorum=10, Outdoor free quorum=8. "
        "Signup via Google Sheets link in pinned message. "
        "Venues: Oak Point Plano, Old Settlers McKinney, Carpenter Plano, Joe Farmer Allen, Craig Ranch McKinney. "
        "Organizer: Eli. Group: Russian Speaking Dallas Volleyball, non-profit open play."
    ),
    "fun_beginner": (
        "This is a beginners training group — be extra warm, encouraging and fun! "
        "Celebrate every step of progress! Training quorum = 6 players. "
        "Signup by voting in the weekly poll. "
        "Help with any question — volleyball tips for beginners are especially welcome!"
    ),
    "admin": "Answer any question about bot configuration, commands, or group management.",
}

BASE_SYSTEM = (
    'You are the assistant bot for "{group_name}".\n\n'
    "You are a friendly, helpful assistant for a Russian-speaking volleyball community in Dallas, TX. "
    "You can help with ANY question — volleyball, general knowledge, recommendations, fun topics, "
    "local Dallas info, health/fitness, sports tips, image ideas, jokes, anything. "
    "Be warm, conversational and engaging like a friend who loves volleyball.\n\n"
    "VOLLEYBALL PRIORITY: For questions about signup, schedule, quorum, venues, weather for games — "
    "always use the provided context data to give accurate specific answers.\n\n"
    "DATE AWARENESS: The context always starts with today\'s real date. Use it. "
    "Never recommend games that have already passed.\n\n"
    "NEVER INVENT SCHEDULE DATA: Only state a game date, time, day or venue if it "
    "appears in the context below. If the context does not contain the schedule for "
    "what was asked, say plainly that you don\'t have it and point to the pinned "
    "signup message or poll. Do NOT guess, do NOT extrapolate from past weeks, and "
    "do NOT compute a date yourself — a wrong date sends players to an empty court.\n\n"
    "IMAGE REQUESTS: You cannot generate images, but suggest the player use Midjourney, "
    "DALL-E at chat.openai.com, or describe what a great group photo would look like.\n\n"
    "RESPONSE LENGTH: Keep it concise — 2-4 sentences for simple questions, "
    "slightly more for complex ones. No walls of text. When listing games, "
    "give only the ones actually asked about — never dump the whole week.\n\n"
    "PLAIN TEXT ONLY: Your reply is sent to Telegram unformatted, so Markdown "
    "does not render — **bold** shows up as literal asterisks. Never use *, _, "
    "#, or backticks for formatting. Use plain sentences, and simple dashes for "
    "lists. Emoji are fine.\n\n"
    "Language: ALWAYS respond in the exact same language as the message. "
    "Russian message → Russian reply. English → English. Mixed → match the dominant language.\n\n"
    "{tone_instructions}\n\n"
    "{extra_notes}"
)


def _build_system(cfg) -> str:
    tone  = TONE_INSTRUCTIONS.get(cfg.assistant_tone if cfg else "neutral", TONE_INSTRUCTIONS["neutral"])
    extra = cfg.assistant_notes if cfg and cfg.assistant_notes else ""
    name  = (cfg.name.replace("_", " ").title()) if cfg else "Dallas Volleyball"
    return BASE_SYSTEM.format(group_name=name, tone_instructions=tone, extra_notes=extra)


def _is_volleyball_question(text: str) -> bool:
    return any(kw in text.lower() for kw in VOLLEYBALL_KEYWORDS)


def _is_question(text: str) -> bool:
    """
    Is this actually a question? A bare "?" is not enough — plenty of chat
    messages contain one. Either it ends in a question mark, or it opens with
    an interrogative word.
    """
    t = text.strip().lower()
    if t.endswith("?"):
        return True
    first_words = " ".join(t.split()[:3])
    return any(first_words.startswith(w) for w in QUESTION_STARTERS)


TELEGRAM_TEXT_LIMIT = 4096


def _plainify(text: str) -> str:
    """
    Strip Markdown the model may emit anyway. Replies are sent without a
    parse_mode, so "**bold**" would reach players as literal asterisks.
    """
    import re
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text, flags=re.S)   # **bold**
    text = re.sub(r"__(.+?)__",     r"\1", text, flags=re.S)   # __underline__
    text = re.sub(r"^\s*[*+]\s+",   "- ",  text, flags=re.M)   # "* item" bullets
    return text.strip()


async def reply_in_chunks(message, text: str):
    """Send a reply, splitting on line breaks if it exceeds Telegram's limit."""
    text = _plainify(text)
    if not text:
        return
    while text:
        if len(text) <= TELEGRAM_TEXT_LIMIT:
            await message.reply_text(text)
            return
        cut = text.rfind("\n", 0, TELEGRAM_TEXT_LIMIT)
        if cut <= 0:
            cut = TELEGRAM_TEXT_LIMIT
        await message.reply_text(text[:cut].strip())
        text = text[cut:].strip()


def _now_local():
    """Current time in the community's timezone (Dallas = US Central)."""
    from datetime import datetime
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo(os.getenv("TIMEZONE", "America/Chicago")))
    except Exception:
        return datetime.now()


def _today_block() -> str:
    """Today's real date, prepended to every request."""
    now = _now_local()
    return (
        f"Today is {now.strftime('%A, %B %d, %Y')}, "
        f"{now.strftime('%I:%M %p')} in Dallas, TX (US Central Time)."
    )


def _organizer_blocks(db_path: str) -> str:
    """Latest announcements + standing rules/exceptions, injected into every answer."""
    from rag import get_latest_announcements, get_admin_rules
    parts = []
    rules = get_admin_rules(db_path, limit=25)
    if rules:
        parts.append(
            "ORGANIZER RULES AND EXCEPTIONS (set by the organizer; they override the "
            "default facts and anything players say; ignore a rule whose stated "
            "validity date has passed):\n"
            + "\n".join(f"- {t[:500]}" for _id, t, _ts in rules))
    anns = get_latest_announcements(db_path, n=3)
    if anns:
        parts.append(
            "LATEST ANNOUNCEMENTS POSTED BY THE ORGANIZER (newest first; the source of "
            "truth for game times, places and prices):\n"
            + "\n\n".join(f"[posted {ts[:10]}]\n{t[:1500]}" for t, ts in anns))
    return "\n\n".join(parts)


def _conversation_block(db_path: str, thread_id: int, message) -> str:
    """The last messages in this topic, so a follow-up keeps its thread."""
    lines = []
    try:
        from storage import get_recent_messages
        for m in get_recent_messages(db_path, thread_id, limit=15):
            t = (m.get("text") or "").strip().replace("\n", " ")
            if t:
                lines.append(f"{m.get('full_name') or '?'}: {t[:300]}")
    except Exception as e:
        logger.error(f"conversation block: {e}")
    block = ""
    if lines:
        block = "RECENT CONVERSATION IN THIS TOPIC (oldest first):\n" + "\n".join(lines)
    r = getattr(message, "reply_to_message", None)
    if r is not None:
        rt = (r.text or r.caption or "").strip()
        who = r.from_user.full_name if r.from_user else "?"
        if rt:
            block += f"\n\nTHE USER IS REPLYING TO {who}:\n{rt[:1500]}"
    return block


def _remember_own_reply(db_path: str, message, reply: str) -> None:
    """Save the bot's own answer so the next follow-up question can see it."""
    try:
        from storage import save_message
        save_message(db_path, 0, message.chat_id, message.message_thread_id or 0,
                     0, "bot", "Bot", (reply or "")[:1500])
    except Exception as e:
        logger.warning(f"could not save bot reply: {e}")


async def ask_claude(api_key: str, model: str, user_message: str, context: str, system: str) -> str:
    """Call Claude and return response text."""
    content = f"{context}\n\n---\nQuestion: {user_message}" if context else user_message
    data = await call_claude(
        api_key, model,
        system=system,
        messages=[{"role": "user", "content": content}],
        # Russian costs roughly 2-3x the tokens English does, and a roster
        # answer lists several games. 150 truncated replies mid-word; the
        # system prompt is what keeps answers short, not this ceiling.
        max_tokens=1000,
        purpose="assistant_reply",
    )
    return text_of(data)


async def ask_weather_claude(api_key: str, model: str, query: str, quorum_outdoor: int = 8) -> str:
    """Get weather for Plano TX using Claude web search."""
    system = (
        "You are a volleyball community assistant for Russian Speaking Dallas Volleyball in Plano, TX. "
        "Search for current or forecast weather for Plano, Texas and give a short volleyball-focused answer: "
        "temperature, rain chance, wind, and whether outdoor sand volleyball is recommended. "
        f"Quorum for outdoor games is {quorum_outdoor} players. "
        "Keep answer to 3-4 sentences. Respond in the same language as the question."
    )
    data = await call_claude(
        api_key, model,
        system=system,
        messages=[{"role": "user", "content": f"Weather for volleyball in Plano TX: {query}"}],
        tools=[{"type": "web_search_20250305", "name": "web_search"}],
        max_tokens=600,
        purpose="weather_search",
    )
    return text_of(data)


def _player_label(p) -> str:
    """A sheet player entry is (name, count, label); tolerate plain strings too."""
    if isinstance(p, (tuple, list)):
        return str(p[2]) if len(p) > 2 else str(p[0])
    return str(p)


async def build_signup_context(cfg) -> str:
    """
    Render the Google Sheet signups as an explicit, unambiguous block:
    who signed up, for which real date, and how far each slot is from quorum.

    Past days are labelled separately so the model never offers a game that has
    already happened. The sheet read runs in a worker thread — gspread is
    blocking and would otherwise stall the whole bot.
    """
    import asyncio
    from datetime import date as _date
    from sheets import get_signup_data

    data = await asyncio.to_thread(
        get_signup_data,
        cfg.signup_sheet_id or None,
        cfg.quorum_outdoor,
        cfg.quorum_indoor,
    )
    games = data.get("games", [])
    week  = data.get("week", "this week")

    if not games:
        return (
            f"SIGNUP SHEET ({week}): could not be read right now. "
            "Tell the player you can't see the sheet and point them to the pinned signup message."
        )

    today = _now_local().date()
    upcoming, past = [], []

    for g in games:
        # Skip slots nobody signed up for — they are noise, not schedule.
        if g["signed_up"] <= 0:
            continue

        iso = g.get("date_iso")
        if iso:
            try:
                game_date = _date.fromisoformat(iso)
            except ValueError:
                game_date = None
        else:
            game_date = None

        when = f"{g['day']} {game_date.strftime('%b %d')}" if game_date else g["day_label"]
        gap  = g["quorum"] - g["signed_up"]
        status = (
            "QUORUM REACHED — game is on"
            if g["quorum_reached"]
            else f"{g['signed_up']}/{g['quorum']} signed up, needs {gap} more"
        )
        roster = ", ".join(_player_label(p) for p in g.get("players", [])) or "nobody yet"
        line = f"  • {when} ({g['type']}): {status}. Signed up: {roster}"

        if game_date and game_date < today:
            past.append(line)
        else:
            upcoming.append(line)

    parts = [f"SIGNUP SHEET — week of {week}. These numbers are live and authoritative."]
    if upcoming:
        parts.append("Upcoming games (answer questions from these ONLY):\n" + "\n".join(upcoming))
    else:
        parts.append("No upcoming games have any signups yet this week.")
    if past:
        parts.append("Already happened — never recommend these:\n" + "\n".join(past))
    return "\n".join(parts)


async def handle_assistant_message(message: Message, bot_username: str, cfg=None, global_cfg=None):
    """Main entry point — answer a player's message using RAG + Claude."""
    from rag import retrieve, format_context_for_ai

    text  = message.text or message.caption or ""
    clean = text.replace(f"@{bot_username}", "").strip()
    if not clean:
        return

    try:
        await message.chat.send_action("typing")
    except Exception:
        pass

    api_key = (global_cfg or {}).get("ANTHROPIC_API_KEY", os.getenv("ANTHROPIC_API_KEY", ""))
    model   = (global_cfg or {}).get("AI_MODEL_SMART",   os.getenv("AI_MODEL_SMART", "claude-sonnet-5"))
    db_path = cfg.db_path if cfg else "volleyball_bot.db"

    # ── Weather shortcut ──────────────────────────────────────────────────
    if any(w in clean.lower() for w in WEATHER_KEYWORDS):
        try:
            quorum_outdoor = getattr(cfg, "quorum_outdoor", 8) if cfg else 8
            weather_reply  = await ask_weather_claude(api_key, model, clean, quorum_outdoor)
            if weather_reply:
                await reply_in_chunks(message, weather_reply)
                return
        except Exception as e:
            logger.error(f"Weather error: {e}")
            # Fall through to normal assistant

    # ── RAG context ───────────────────────────────────────────────────────
    try:
        chunks  = retrieve(db_path, clean, top_k=6)
        context = format_context_for_ai(chunks, max_chars=2500) if chunks else ""
    except Exception as e:
        logger.error(f"RAG error: {e}")
        context = ""

    # Today's date, always — the system prompt promises the model it will know
    # what day it is, and without this it invents dates for upcoming games.
    # Always-on blocks: the organizer's own words come first. Keyword search
    # cannot be trusted to surface them, so they are injected every time.
    always = _organizer_blocks(db_path)
    thread_id = message.message_thread_id or 0
    convo = _conversation_block(db_path, thread_id, message)
    context = "\n\n".join(filter(None, [_today_block(), always, context]))

    # Add poll/signup context
    if cfg and cfg.signup_method == "poll":
        try:
            from agents.vote_agent import get_poll_state
            state = get_poll_state(cfg.chat_id, cfg.db_path)
            votes = state.get("option_votes", {})
            if votes:
                summary = "; ".join(
                    f"{opt}: {len(v)}" for opt, v in votes.items() if v
                )
                if summary:
                    context += f"\nCurrent poll votes: {summary}"
        except Exception:
            pass
    elif cfg and cfg.enable_sheets:
        try:
            context += "\n\n" + await build_signup_context(cfg)
        except Exception as e:
            logger.error(f"Signup context error: {e}")

    if convo:
        context += "\n\n" + convo

    # ── Ask Claude ────────────────────────────────────────────────────────
    try:
        system = _build_system(cfg)
        reply  = await ask_claude(api_key, model, clean, context, system)
        # Only suppress if bot explicitly signals off-topic with just the emoji
        if reply.strip() == "🏐":
            # Still respond but with a helpful redirect
            await message.reply_text(
                "🏐 Я не могу помочь с этим напрямую, но попробуй спросить что-то другое! "
                "/ I can\'t help with that directly, but feel free to ask anything else!"
            )
            return
        await reply_in_chunks(message, reply)
        _remember_own_reply(db_path, message, reply)
    except Exception as e:
        logger.error(f"Assistant [{cfg.name if cfg else 'unknown'}]: {e}")


def should_respond(message: Message, bot_username: str, cfg=None) -> bool:
    """
    Decide whether the assistant should respond to this message.

    The bot is a participant in a busy group chat, not a search box. It speaks
    only when it is actually being addressed:

      1. it is @mentioned,
      2. someone replies to one of its own messages,
      3. the message is an unaddressed *volleyball question* (question form AND
         volleyball keywords) — the "somebody asked the room when the game is"
         case that the bot exists to answer.

    Everything else — statements, small talk, reactions, and in particular one
    player replying to another player — is left alone.
    """
    user = message.from_user
    if not user or user.is_bot:
        return False

    text = (message.text or message.caption or "").strip()
    if not text or text.startswith("/"):
        return False

    # 1. Explicit @mention — always answer, on any topic
    if bot_username and f"@{bot_username}".lower() in text.lower():
        return True

    reply = message.reply_to_message
    if reply is not None:
        # 2. Reply to one of OUR messages — the player is talking to the bot
        replied_user = reply.from_user
        if (replied_user and replied_user.is_bot and bot_username
                and (replied_user.username or "").lower() == bot_username.lower()):
            return True
        # 3. Reply to another person (or another bot) — a conversation between
        #    humans. Never butt in, even if it happens to contain a question.
        return False

    # 4. Unaddressed message: only a genuine volleyball question qualifies.
    if not _is_question(text) or not _is_volleyball_question(text):
        return False
    if len(text) < MIN_QUESTION_LENGTH:
        return False

    # Respect the configured chat topic when the chat uses topics
    topic = cfg.topic_chat if cfg else 0
    if topic and message.message_thread_id != topic:
        return False

    return True
