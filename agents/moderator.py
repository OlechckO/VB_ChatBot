"""
Community Wellness Agent — AI-powered positivity coach for the volleyball chat.

Goes far beyond simple moderation:
- Builds a psychological profile of each player over time
- Detects negativity, conflict, passive aggression, and toxic patterns
- Responds with personalized, empathetic coaching in the player's own language
- Reinforces positive behavior
- Mediates conflicts between specific players
- Monitors overall chat mood and intervenes proactively
"""

import logging
import json
from datetime import datetime, timedelta, timezone
from telegram import Bot, Message, ChatPermissions

import os
from envutil import env_int
from llm import call_claude, text_of, STATS
from prefilter import should_analyze
from storage import (
    get_offender, record_warn, record_mute, record_ban,
    get_recent_messages, get_state_for_db, set_state_for_db
)

# Defaults — overridden at runtime via global_cfg
ANTHROPIC_API_KEY     = os.getenv("ANTHROPIC_API_KEY", "")
AI_MODEL              = os.getenv("AI_MODEL", "claude-haiku-4-5")
AI_MODEL_SMART        = os.getenv("AI_MODEL_SMART", "claude-sonnet-5")
WARN_BEFORE_MUTE      = env_int("WARN_BEFORE_MUTE", 2)
MUTE_BEFORE_BAN       = env_int("MUTE_BEFORE_BAN", 1)
MUTE_DURATION_SECONDS = env_int("MUTE_DURATION_SECONDS", 86400)

def _get(global_cfg, key, default=None):
    if global_cfg: return global_cfg.get(key, default)
    return globals().get(key, default)

logger = logging.getLogger(__name__)
ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"


# ── Player Profile ────────────────────────────────────────────────────────────

def get_player_profile(user_id: int, db_path: str = "volleyball_bot.db") -> dict:
    """Load or create a psychological profile for a player."""
    profiles = get_state_for_db(db_path, "player_profiles", {})
    return profiles.get(str(user_id), {
        "user_id": user_id,
        "name": "",
        "message_count": 0,
        "positive_interactions": 0,
        "negative_interactions": 0,
        "topics_of_interest": [],
        "communication_style": "unknown",
        "known_triggers": [],
        "last_coaching": None,
        "coaching_count": 0,
        "languages": [],
        "notes": "",
    })


def save_player_profile(user_id: int, profile: dict, db_path: str = "volleyball_bot.db"):
    profiles = get_state_for_db(db_path, "player_profiles", {})
    profiles[str(user_id)] = profile
    set_state_for_db(db_path, "player_profiles", profiles)


def update_profile_from_message(user_id: int, full_name: str, text: str, sentiment: str, language: str, cfg=None):
    """Update a player's profile after each message."""
    profile = get_player_profile(user_id, cfg.db_path if cfg else "volleyball_bot.db")
    profile["name"] = full_name
    profile["message_count"] = profile.get("message_count", 0) + 1

    if language and language not in profile.get("languages", []):
        langs = profile.get("languages", [])
        langs.append(language)
        profile["languages"] = langs

    if sentiment == "positive":
        profile["positive_interactions"] = profile.get("positive_interactions", 0) + 1
    elif sentiment in ("negative", "toxic", "conflict"):
        profile["negative_interactions"] = profile.get("negative_interactions", 0) + 1

    save_player_profile(user_id, profile, cfg.db_path if cfg else "volleyball_bot.db")


def update_profile_with_ai_notes(user_id: int, ai_notes: str, cfg=None):
    """Store AI's psychological observations about a player."""
    profile = get_player_profile(user_id, cfg.db_path if cfg else "volleyball_bot.db")
    existing = profile.get("notes", "")
    # Keep last 3 observations to avoid unbounded growth
    observations = [o for o in existing.split("||") if o.strip()]
    observations.append(f"[{datetime.now().strftime('%m/%d')}] {ai_notes}")
    profile["notes"] = "||".join(observations[-3:])
    save_player_profile(user_id, profile, cfg.db_path if cfg else "volleyball_bot.db")


# ── Chat Mood Tracker ─────────────────────────────────────────────────────────

def get_chat_mood(db_path: str = "volleyball_bot.db") -> dict:
    return get_state_for_db(db_path, "chat_mood", {
        "score": 7,          # 1-10, starts neutral-positive
        "trend": "stable",   # improving / stable / declining
        "last_updated": None,
        "recent_negatives": 0,
    })


def update_chat_mood(delta: float, db_path: str = "volleyball_bot.db"):
    mood = get_chat_mood(db_path)
    mood["score"] = max(1.0, min(10.0, mood["score"] + delta))
    mood["last_updated"] = datetime.now().isoformat()
    if delta < 0:
        mood["recent_negatives"] = mood.get("recent_negatives", 0) + 1
    else:
        mood["recent_negatives"] = max(0, mood.get("recent_negatives", 0) - 1)
    set_state_for_db(db_path, "chat_mood", mood)
    return mood


# ── AI Analysis ───────────────────────────────────────────────────────────────

ANALYSIS_SYSTEM = """You are an expert community psychologist and communication coach embedded in a 
friendly volleyball group chat for Russian-speaking players in Dallas, Texas.

Your job is to analyze messages for tone, sentiment, and interpersonal dynamics.

Respond ONLY with a JSON object:
{
  "sentiment": "positive" | "neutral" | "negative" | "toxic" | "conflict",
  "severity": "none" | "minor" | "moderate" | "serious" | "severe",
  "category": "none" | "frustration" | "passive_aggression" | "direct_insult" | "hate_speech" | 
               "sarcasm" | "dismissive" | "complaining" | "conflict" | "spam",
  "detected_language": "language name in English",
  "needs_intervention": true | false,
  "intervention_type": "none" | "gentle_redirect" | "empathy" | "de_escalation" | "firm_boundary" | "ban",
  "player_observation": "1 sentence psychological observation about this player's communication style",
  "mood_delta": -2 to +1  // how this message affects overall chat health
}

Be sensitive to cultural differences — Russian, Hebrew, Georgian, Ukrainian, Armenian communication 
styles can be more direct than American English norms. Don't over-flag directness as toxicity.
Only flag genuine negativity, personal attacks, or content that damages community cohesion."""


COACHING_SYSTEM = """You are a warm, empathetic community coach for a volleyball group of Russian-speaking 
players in Dallas. You know these players personally and care about their wellbeing and the community.

Your coaching style:
- Warm but direct — you respect people enough to be honest
- Non-judgmental — you understand everyone has bad days
- Uses sports psychology principles — teamwork, resilience, growth mindset  
- References the volleyball community context naturally
- SHORT — 2-4 sentences maximum. People don't read long messages in chat.
- NEVER preachy or lecturing — one gentle point, then move on
- Sometimes uses humor to defuse tension
- Acknowledges the person's feelings before redirecting

You MUST respond in the EXACT same language as the message you're responding to.
If the message is in Russian, respond in Russian. Hebrew → Hebrew. English → English. Etc.

You have access to this player's history and profile to personalize your response."""


async def analyze_message(text: str, context: str = "", global_cfg: dict = None) -> dict:
    """Analyze a message for sentiment and intervention needs."""
    content = f"Player message: {text}"
    if context:
        content += f"\n\nRecent chat context:\n{context}"

    data = await call_claude(
        _get(global_cfg, "ANTHROPIC_API_KEY", ANTHROPIC_API_KEY),
        _get(global_cfg, "AI_MODEL", AI_MODEL),   # Haiku — cheapest per message
        system=ANALYSIS_SYSTEM,
        messages=[{"role": "user", "content": content}],
        max_tokens=250,
        purpose="moderation_analysis",
        timeout=15,
    )
    raw = text_of(data)

    # Strip markdown fences if present
    if "```" in raw:
        raw = raw.split("```")[1]
        if raw.startswith("json"):
            raw = raw[4:]
    return json.loads(raw.strip())


async def generate_coaching_response(
    player_name: str,
    player_profile: dict,
    message_text: str,
    analysis: dict,
    recent_context: str,
    global_cfg: dict = None,
) -> str:
    """Generate a personalized, psychologically-informed coaching message."""

    profile_summary = f"""
Player: {player_name}
Messages in group: {player_profile.get('message_count', 0)}
Communication style: {player_profile.get('communication_style', 'unknown')}
Languages: {', '.join(player_profile.get('languages', ['unknown']))}
Coaching sessions: {player_profile.get('coaching_count', 0)}
Previous observations: {player_profile.get('notes', 'none yet')}
Positive/negative ratio: {player_profile.get('positive_interactions', 0)}/{player_profile.get('negative_interactions', 0)}
"""

    user_content = f"""
{profile_summary}

Their message: "{message_text}"

Issue detected: {analysis.get('category', 'negativity')} (severity: {analysis.get('severity')})
Intervention needed: {analysis.get('intervention_type')}

Recent chat context:
{recent_context}

Write a coaching response that is warm, brief (2-4 sentences), and in the same language as their message.
Address them by first name if you know it. Make it feel personal, not generic.
"""

    data = await call_claude(
        _get(global_cfg, "ANTHROPIC_API_KEY", ANTHROPIC_API_KEY),
        _get(global_cfg, "AI_MODEL_SMART", AI_MODEL_SMART),   # Sonnet for nuance
        system=COACHING_SYSTEM,
        messages=[{"role": "user", "content": user_content}],
        max_tokens=300,
        purpose="moderation_coaching",
        timeout=20,
    )
    return text_of(data)


async def generate_conflict_mediation(
    player1_name: str, player1_msg: str,
    player2_name: str, player2_msg: str,
    language: str,
    global_cfg: dict = None,
) -> str:
    """Generate a mediation message when two players are in conflict."""
    data = await call_claude(
        _get(global_cfg, "ANTHROPIC_API_KEY", ANTHROPIC_API_KEY),
        _get(global_cfg, "AI_MODEL_SMART", AI_MODEL_SMART),
        system=COACHING_SYSTEM,
        messages=[{
            "role": "user",
            "content": (
                f"{player1_name} said: \"{player1_msg}\"\n"
                f"{player2_name} responded: \"{player2_msg}\"\n\n"
                f"These two players are in conflict. Write a brief, warm mediation message "
                f"that acknowledges both perspectives and redirects to community values. "
                f"Respond in {language}. Max 3 sentences."
            )
        }],
        max_tokens=350,
        purpose="moderation_mediation",
        timeout=20,
    )
    return text_of(data)


async def generate_proactive_positivity(context: str, language: str = "English", global_cfg: dict = None) -> str:
    """Generate an uplifting message when chat mood is declining."""
    data = await call_claude(
        _get(global_cfg, "ANTHROPIC_API_KEY", ANTHROPIC_API_KEY),
        _get(global_cfg, "AI_MODEL_SMART", AI_MODEL_SMART),
        system=COACHING_SYSTEM,
        messages=[{
            "role": "user",
            "content": (
                f"The chat mood has been declining. Recent messages:\n{context}\n\n"
                f"Write a brief, warm, uplifting message to shift the energy — "
                f"maybe reference upcoming games, shared love of volleyball, or community spirit. "
                f"Don't mention that you're intervening. Just be naturally positive. "
                f"Respond in {language}. Max 2 sentences."
            )
        }],
        max_tokens=200,
        purpose="moderation_mood_boost",
        timeout=20,
    )
    return text_of(data)


# ── Conflict Detection ────────────────────────────────────────────────────────

def detect_conflict(message: Message, recent_msgs: list) -> dict | None:
    """
    Check if this message is a reply-based conflict between two players.
    Returns conflict info or None.
    """
    if not message.reply_to_message:
        return None
    replied_to = message.reply_to_message
    if not replied_to.from_user or replied_to.from_user.is_bot:
        return None
    if replied_to.from_user.id == message.from_user.id:
        return None

    return {
        "player1_name": replied_to.from_user.full_name,
        "player1_msg": replied_to.text or "",
        "player2_name": message.from_user.full_name,
        "player2_msg": message.text or "",
    }


# ── Main Entry Point ──────────────────────────────────────────────────────────

async def moderate(bot: Bot, message: Message, global_cfg: dict = None, cfg=None) -> bool:
    """
    Main moderation + coaching pipeline.
    Returns True if intervention was made.
    """
    user = message.from_user
    if not user or user.is_bot:
        return False
    _admin_ids = _get(global_cfg, 'ADMIN_IDS', [])
    if user.id in _admin_ids:
        return False

    text = message.text or message.caption
    if not text:
        return False

    # Cheap local check first — most chat traffic cannot possibly be a
    # violation, and every skip here is one paid API call avoided.
    analyze, reason = should_analyze(text)
    if not analyze:
        STATS.record_skip(reason)
        logger.debug(f"Moderation skipped ({reason}): {text[:40]!r}")
        return False

    thread_id = message.message_thread_id or 0

    # Get recent context for better analysis
    recent = get_recent_messages(cfg.db_path if cfg else "volleyball_bot.db", thread_id, limit=15)
    context = "\n".join([f"[{m['full_name']}]: {m['text']}" for m in recent if m['text']])

    # 1. Analyze the message
    try:
        analysis = await analyze_message(text, context, global_cfg=global_cfg)
    except Exception as e:
        logger.error(f"Analysis failed: {e}")
        return False

    # 2. Update player profile
    update_profile_from_message(
        user.id, user.full_name, text,
        analysis.get("sentiment", "neutral"),
        analysis.get("detected_language", ""),
        cfg=cfg,
    )

    # Store AI's psychological observation
    if analysis.get("player_observation"):
        update_profile_with_ai_notes(user.id, analysis["player_observation"], cfg=cfg)

    # 3. Update chat mood
    delta = analysis.get("mood_delta", 0)
    mood = update_chat_mood(delta, cfg.db_path if cfg else "volleyball_bot.db")

    # 4. Check if we need to intervene
    needs_intervention = analysis.get("needs_intervention", False)
    severity = analysis.get("severity", "none")
    intervention_type = analysis.get("intervention_type", "none")

    if not needs_intervention or intervention_type == "none":
        # Still check if chat mood needs proactive boost
        if mood["recent_negatives"] >= 4 and mood["score"] < 5:
            await _proactive_mood_boost(bot, message, context,
                                        analysis.get("detected_language", "English"),
                                        global_cfg=global_cfg, cfg=cfg)
        return False

    # 5. Handle severe cases with escalation (warn/mute/ban)
    if severity == "severe" or intervention_type in ("firm_boundary", "ban"):
        return await _escalation_action(bot, message, analysis, context, global_cfg=global_cfg, cfg=cfg)

    # 6. For everything else — personalized coaching response
    return await _coaching_response(bot, message, analysis, context, global_cfg=global_cfg, cfg=cfg)


async def _coaching_response(bot: Bot, message: Message, analysis: dict, context: str, global_cfg: dict = None, cfg=None) -> bool:
    """Send a personalized AI-generated coaching message."""
    user = message.from_user
    profile = get_player_profile(user.id, cfg.db_path if cfg else "volleyball_bot.db")

    # Don't over-coach the same person — space it out
    last_coaching = profile.get("last_coaching")
    if last_coaching:
        last_dt = datetime.fromisoformat(last_coaching)
        if datetime.now() - last_dt < timedelta(hours=2):
            logger.info(f"Skipping coaching for {user.full_name} — coached recently")
            return False

    try:
        coaching_msg = await generate_coaching_response(
            player_name=user.full_name.split()[0],  # first name only
            player_profile=profile,
            message_text=message.text or "",
            analysis=analysis,
            recent_context=context,
            global_cfg=global_cfg,
        )

        # Check if this is a conflict (reply to another player)
        conflict = detect_conflict(message, [])
        if conflict and analysis.get("category") == "conflict":
            coaching_msg = await generate_conflict_mediation(
                conflict["player1_name"], conflict["player1_msg"],
                conflict["player2_name"], conflict["player2_msg"],
                analysis.get("detected_language", "English"),
                global_cfg=global_cfg,
            )

        await message.reply_text(f"🏐 {coaching_msg}")

        # Update profile
        profile["last_coaching"] = datetime.now().isoformat()
        profile["coaching_count"] = profile.get("coaching_count", 0) + 1
        save_player_profile(user.id, profile, cfg.db_path if cfg else "volleyball_bot.db")

        update_chat_mood(+0.5, cfg.db_path if cfg else "volleyball_bot.db")  # intervention tends to help
        return True

    except Exception as e:
        logger.error(f"Coaching response error: {e}")
        return False


async def _escalation_action(bot: Bot, message: Message, analysis: dict, context: str, global_cfg: dict = None, cfg=None) -> bool:
    """Handle serious/severe violations with warn → mute → ban."""
    user = message.from_user
    username = user.username or ""
    full_name = user.full_name
    name_display = f"@{username}" if username else full_name
    severity = analysis.get("severity")

    warn_before_mute = _get(global_cfg, "WARN_BEFORE_MUTE", WARN_BEFORE_MUTE)
    mute_before_ban  = _get(global_cfg, "MUTE_BEFORE_BAN",  MUTE_BEFORE_BAN)
    mute_seconds     = _get(global_cfg, "MUTE_DURATION_SECONDS", MUTE_DURATION_SECONDS)

    offender = get_offender(cfg.db_path if cfg else "volleyball_bot.db", user.id) or {"warn_count": 0, "mute_count": 0, "banned": 0}

    # Generate a personalized coaching note even for escalations
    try:
        coaching_note = await generate_coaching_response(
            player_name=full_name.split()[0],
            player_profile=get_player_profile(user.id, cfg.db_path if cfg else "volleyball_bot.db"),
            message_text=message.text or "",
            analysis=analysis,
            recent_context=context,
            global_cfg=global_cfg,
        )
    except Exception:
        coaching_note = "Let's keep our community a positive space for everyone."

    if severity == "severe" and offender.get("mute_count", 0) >= mute_before_ban:
        # Ban
        record_ban(cfg.db_path if cfg else "volleyball_bot.db", user.id, username, full_name, analysis.get("category", ""))
        try:
            await bot.ban_chat_member(chat_id=cfg.chat_id if cfg else 0, user_id=user.id)
            await message.reply_text(
                f"🚫 {name_display} has been removed from the group.\n"
                f"<i>Our volleyball community is a safe, welcoming space for everyone.</i>",
                parse_mode="HTML"
            )
        except Exception as e:
            logger.error(f"Ban error: {e}")

    elif severity in ("serious", "severe") and offender.get("warn_count", 0) >= warn_before_mute:
        # Mute
        record_mute(cfg.db_path if cfg else "volleyball_bot.db", user.id, username, full_name, analysis.get("category", ""))
        until = datetime.now(timezone.utc) + timedelta(seconds=mute_seconds)
        try:
            await bot.restrict_chat_member(
                chat_id=cfg.chat_id if cfg else 0, user_id=user.id,
                permissions=ChatPermissions(can_send_messages=False),
                until_date=until,
            )
            hours = mute_seconds // 3600
            await message.reply_text(
                f"🔇 {name_display}, {coaching_note}\n\n"
                f"<i>You've been muted for {hours} hours to give everyone a breather. "
                f"We'd love to have you back as the positive teammate we know you can be.</i>",
                parse_mode="HTML"
            )
        except Exception as e:
            logger.error(f"Mute error: {e}")

    else:
        # Warn with personalized coaching
        record_warn(cfg.db_path if cfg else "volleyball_bot.db", user.id, username, full_name, analysis.get("category", ""))
        updated = get_offender(cfg.db_path if cfg else "volleyball_bot.db", user.id)
        warns_used = updated.get("warn_count", 1)
        await message.reply_text(
            f"⚠️ {name_display}, {coaching_note}\n\n"
            f"<i>Heads up: repeated behavior may result in a temporary mute "
            f"({warns_used}/{warn_before_mute} warnings).</i>",
            parse_mode="HTML"
        )

    update_chat_mood(-1, cfg.db_path if cfg else "volleyball_bot.db")
    return True


async def _proactive_mood_boost(bot: Bot, message: Message, context: str, language: str, global_cfg: dict = None, cfg=None):
    """Send an unprompted positive message when chat mood is sliding."""
    mood = get_chat_mood(cfg.db_path if cfg else "volleyball_bot.db")

    # Don't spam — only boost once every 30 minutes
    last_boost = get_state_for_db(cfg.db_path if cfg else "volleyball_bot.db", "last_mood_boost")
    if last_boost:
        last_dt = datetime.fromisoformat(last_boost)
        if datetime.now() - last_dt < timedelta(minutes=30):
            return

    try:
        boost_msg = await generate_proactive_positivity(context, language, global_cfg=global_cfg)
        await bot.send_message(
            chat_id=cfg.chat_id if cfg else 0,
            message_thread_id=message.message_thread_id,
            text=f"🏐 {boost_msg}",
        )
        set_state_for_db(cfg.db_path if cfg else "volleyball_bot.db", "last_mood_boost", datetime.now().isoformat())
        update_chat_mood(+1, cfg.db_path if cfg else "volleyball_bot.db")
        logger.info(f"Proactive mood boost sent (mood was {mood['score']:.1f})")
    except Exception as e:
        logger.error(f"Mood boost error: {e}")


async def test_moderate(bot, message, test_text: str, global_cfg: dict = None, cfg=None) -> str:
    """
    /test_mod: show what the moderator would decide about a piece of text,
    without warning, muting or posting anything.
    """
    import html
    analyze, reason = should_analyze(test_text)
    if not analyze:
        return (f"<b>Skipped locally</b> ({html.escape(str(reason))}). "
                f"The prefilter would not send this to Claude, so there is no API call and no action.")
    try:
        a = await analyze_message(test_text, "", global_cfg=global_cfg)
    except Exception as e:
        return f"Analysis failed: {html.escape(type(e).__name__)}: {html.escape(str(e))}"

    out = [
        "<b>Analysis</b>",
        f"Sentiment: {html.escape(str(a.get('sentiment')))}",
        f"Severity: {html.escape(str(a.get('severity')))}",
        f"Category: {html.escape(str(a.get('category')))}",
        f"Language: {html.escape(str(a.get('detected_language')))}",
        f"Needs intervention: {html.escape(str(a.get('needs_intervention')))}",
        f"Mood delta: {html.escape(str(a.get('mood_delta')))}",
    ]
    if a.get("player_observation"):
        out.append(f"Observation: {html.escape(str(a['player_observation']))}")
    if a.get("needs_intervention"):
        try:
            user = message.from_user
            db = cfg.db_path if cfg else "volleyball_bot.db"
            profile = get_player_profile(user.id, db)
            coaching = await generate_coaching_response(
                (user.full_name or "Player").split()[0], profile, test_text, a, "", global_cfg=global_cfg)
            out += ["", "<b>Would reply:</b>", html.escape(coaching)]
        except Exception as e:
            out += ["", f"(could not draft the reply: {html.escape(type(e).__name__)})"]
    else:
        out += ["", "<b>Would reply:</b> nothing"]
    out += ["", "<i>Test only: nothing was posted and no warning was recorded.</i>"]
    return "\n".join(out)
