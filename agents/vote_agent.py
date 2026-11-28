"""Vote Agent — Telegram poll-based training signup for beginners chat."""
import logging, asyncio
from datetime import datetime, timedelta
from telegram import Bot
from telegram.constants import ParseMode
from storage import get_state_for_db, set_state_for_db
logger = logging.getLogger(__name__)

def get_poll_state(chat_id, db_path):
    return get_state_for_db(db_path, f"poll_{chat_id}", {
        "poll_id":None,"message_id":None,"voters":[],"voter_ids":[],
        "options":[],"option_votes":{},
        "quorum_reached":False,"quorum_notified":False,
        "game_announced":False,"game_time":None,"week":None,
    })

def save_poll_state(chat_id, db_path, state):
    set_state_for_db(db_path, f"poll_{chat_id}", state)

async def post_training_poll(bot, cfg):
    from datetime import date
    today = date.today()
    mn = today + timedelta(days=(7-today.weekday())%7 or 7)
    su = mn + timedelta(days=6)
    week = f"{mn.strftime('%b %d')}–{su.strftime('%b %d')}"
    options = ["✅ I'm in! / Я участвую!", "❓ Maybe / Возможно", "❌ Can't / Не смогу"]
    msg = await bot.send_poll(
        chat_id=cfg.chat_id,
        message_thread_id=cfg.topic_announcements or None,
        question=f"🏐 Training this week ({week})?\nКворум: {cfg.quorum_poll} players",
        options=options,
        is_anonymous=False, allows_multiple_answers=False,
    )
    save_poll_state(cfg.chat_id, cfg.db_path, {
        "poll_id":str(msg.poll.id),"message_id":msg.message_id,
        "voters":[],"voter_ids":[],
        "options":options,"option_votes":{opt: [] for opt in options},
        # Only the "I'm in" option counts toward quorum — "Maybe"/"Can't"
        # reaching 6 votes is not a reason to announce a training session.
        "quorum_options":[options[0]],
        "quorum_reached":False,
        "quorum_notified":False,"game_announced":False,
        "game_time":None,"week":week,
    })
    logger.info(f"[{cfg.name}] Poll posted for {week}")

async def handle_poll_answer(bot, poll_answer, cfg, admin_ids):
    state = get_poll_state(cfg.chat_id, cfg.db_path)

    # Compare as strings — Telegram poll IDs can be string or int
    saved_id    = str(state.get("poll_id") or "")
    incoming_id = str(poll_answer.poll_id)
    if saved_id != incoming_id:
        return

    uid        = poll_answer.user.id
    name       = poll_answer.user.full_name
    option_ids = poll_answer.option_ids or []
    options    = state.get("options", [])

    # Track per-option votes — remove user from all first (handles vote changes)
    option_votes = state.get("option_votes", {})
    for opt_key in list(option_votes.keys()):
        option_votes[opt_key] = [v for v in option_votes[opt_key] if v.get("id") != uid]

    # Add user to their chosen options
    for opt_idx in option_ids:
        if opt_idx < len(options):
            opt_key = options[opt_idx]
            if opt_key not in option_votes:
                option_votes[opt_key] = []
            option_votes[opt_key].append({"id": uid, "name": name})

    state["option_votes"] = option_votes

    # Check if any single option reached quorum.
    # quorum_options limits which options count (empty/absent = all of them,
    # which is what custom polls want since every option is a training day).
    eligible = state.get("quorum_options") or list(option_votes.keys())
    quorum_options = [(opt, voters) for opt, voters in option_votes.items()
                      if opt in eligible and len(voters) >= cfg.quorum_poll]

    if quorum_options and not state.get("quorum_notified"):
        state["quorum_reached"]  = True
        state["quorum_notified"] = True
        save_poll_state(cfg.chat_id, cfg.db_path, state)
        lines = [f"\U0001f389 <b>Quorum reached in [{cfg.name}]!</b>\n"]
        for opt, voters in quorum_options:
            roster = ", ".join(v["name"] for v in voters)
            lines.append(f"\u2705 <b>{opt}</b>\n   {len(voters)} players: {roster}\n")
        lines.append("\nFind a court and use /announce to post the game details.")
        text = "\n".join(lines)
        delivered = 0
        for aid in admin_ids:
            try:
                await bot.send_message(aid, text, parse_mode=ParseMode.HTML)
                delivered += 1
            except Exception as e:
                # Telegram forbids a bot from opening a DM first — the admin has
                # to /start it once. Silently swallowing this meant nobody ever
                # heard that quorum was reached.
                logger.warning(
                    f"Could not DM admin {aid} about quorum ({e}). "
                    f"They may need to send /start to the bot in a private chat."
                )
        if not delivered:
            # Fall back to the group so the news is not lost entirely.
            try:
                await bot.send_message(
                    chat_id=cfg.chat_id,
                    message_thread_id=cfg.topic_announcements or None,
                    text=text, parse_mode=ParseMode.HTML,
                )
                logger.info(f"[{cfg.name}] Quorum notice posted to the group instead")
            except Exception as e:
                logger.error(f"[{cfg.name}] Quorum notice could not be delivered: {e}")
    else:
        save_poll_state(cfg.chat_id, cfg.db_path, state)

async def schedule_day_before_reminder(bot, cfg, game_time_iso, ann_text):
    try:
        dt    = datetime.fromisoformat(game_time_iso)
        delay = max(5, (dt - timedelta(hours=24) - datetime.now()).total_seconds())
        await asyncio.sleep(delay)
        state  = get_poll_state(cfg.chat_id, cfg.db_path)
        # Collect unique voters across every option that counts toward quorum
        option_votes = state.get("option_votes", {})
        eligible     = state.get("quorum_options") or list(option_votes.keys())
        names, seen  = [], set()
        for opt in eligible:
            for v in option_votes.get(opt, []):
                if v.get("id") not in seen:
                    seen.add(v.get("id"))
                    names.append(v.get("name", ""))
        roster = ", ".join(names[:10]) + (f" +{len(names)-10} more" if len(names) > 10 else "")
        if not roster:
            roster = "—"
        await bot.send_message(
            chat_id=cfg.chat_id,
            message_thread_id=cfg.topic_announcements or None,
            text=f"⏰ <b>Game tomorrow!</b>\n{ann_text}\n\n👥 Confirmed: {roster} 🏐",
            parse_mode=ParseMode.HTML,
        )
    except Exception as e:
        logger.error(f"Day-before reminder: {e}")

async def get_roster_text(cfg) -> str:
    state        = get_poll_state(cfg.chat_id, cfg.db_path)
    week         = state.get("week", "this week")
    option_votes = state.get("option_votes", {})
    if not option_votes or all(len(v)==0 for v in option_votes.values()):
        return f"No votes yet for {week}.\nUse /post_poll_custom to post the weekly poll."
    lines = [f"\U0001f3d0 <b>Training votes \u2014 {week}</b>\n"]
    for opt, voters in option_votes.items():
        count  = len(voters)
        status = "\u2705 QUORUM" if count >= cfg.quorum_poll else f"\u23f3 {count}/{cfg.quorum_poll}"
        names  = ", ".join(v["name"] for v in voters) if voters else "no votes yet"
        lines.append(f"{status} <b>{opt}</b>\n   {names}\n")
    return "\n".join(lines)
