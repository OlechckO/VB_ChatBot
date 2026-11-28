"""
Game Agent — monitors the signup sheet for quorum and posts game announcements
to 📣Анонсы. Also handles manual /announce command from admins.
Uses HTML parse mode throughout.
"""

import logging
import asyncio
from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ParseMode

import os
from envutil import env_int
QUORUM_OUTDOOR = env_int("QUORUM_OUTDOOR", 8)
QUORUM_INDOOR  = env_int("QUORUM_INDOOR", 10)
from sheets import get_signup_data, check_new_quorums
from storage import get_state_for_db, set_state_for_db

logger = logging.getLogger(__name__)

POLL_INTERVAL_SECONDS = 300   # check sheet every 5 minutes


def _type_label(game_type: str) -> tuple[str, str]:
    if game_type == "indoor":
        return "🏠 Indoor", "🏠 В зале"
    return "🏖️ Outdoor (Sand)", "🏖️ На песке"


def build_game_announcement(game: dict, cfg=None) -> tuple[str, InlineKeyboardMarkup]:
    """Build a bilingual game announcement using HTML formatting."""
    type_en, type_ru = _type_label(game["type"])
    day = game.get("day_label", "this week")
    count = game["signed_up"]
    quorum = game["quorum"]

    players = game.get("players", [])
    player_preview = ""
    if players:
        def _label(p):
            if isinstance(p, tuple): return p[2] if len(p) > 2 else str(p[0])
            return str(p)
        shown = players[:5]
        extra = len(players) - 5
        names = ", ".join(_label(p) for p in shown)
        if extra > 0:
            names += f" +{extra} more"
        player_preview = f"\n👟 <b>Players / Игроки:</b> {names}\n"

    text = (
        f"🎉 <b>Game On! / Игра состоится!</b>\n\n"
        f"📅 <b>{day}</b>\n"
        f"🏐 {type_en} / {type_ru}\n"
        f"👥 {count}/{quorum} players signed up / игроков записано\n"
        f"{player_preview}\n"
        f"Quorum reached — the game is confirmed! 🙌\n"
        f"Кворум набран — игра подтверждена! 🙌\n\n"
        f"Not signed up yet? There's still time!\n"
        f"Ещё не записались? Ещё не поздно!\n"
    )

    sheet_url = cfg.signup_sheet_url if cfg and cfg.signup_sheet_url else None
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("📋 Sign Up / Записаться", url=sheet_url)]
    ]) if sheet_url else None
    return text, keyboard


async def post_game_announcement(bot: Bot, game: dict, cfg=None):
    """Post a quorum-reached announcement to the Announcements topic."""
    try:
        text, keyboard = build_game_announcement(game, cfg=cfg)
        await bot.send_message(
            chat_id=cfg.chat_id if cfg else 0,
            message_thread_id=(cfg.topic_announcements if cfg else 0) or None,
            text=text,
            parse_mode=ParseMode.HTML,
            reply_markup=keyboard,
        )
        logger.info(f"Game announcement posted: {game['day_label']} {game['type']}")
    except Exception as e:
        logger.error(f"Failed to post game announcement: {e}")


async def manual_announce(bot: Bot, day_label: str, game_type: str, venue: str, time_str: str, cfg=None):
    """Admin-triggered manual announcement via /announce command."""
    type_en, type_ru = _type_label(game_type)
    text = (
        f"📢 <b>Game Announcement / Объявление об игре</b>\n\n"
        f"📅 <b>{day_label}</b>\n"
        f"⏰ {time_str}\n"
        f"📍 {venue}\n"
        f"🏐 {type_en} / {type_ru}\n\n"
        f"Sign up now! / Записывайтесь!\n"
    )
    sheet_url = cfg.signup_sheet_url if cfg and cfg.signup_sheet_url else None
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("📋 Sign Up / Записаться", url=sheet_url)]
    ]) if sheet_url else None
    await bot.send_message(
        chat_id=cfg.chat_id if cfg else 0,
        message_thread_id=(cfg.topic_announcements if cfg else 0) or None,
        text=text,
        parse_mode=ParseMode.HTML,
        reply_markup=keyboard,
    )


def _game_date_key(g: dict):
    return g.get("date_iso") or g.get("day")


def _player_names(g: dict, limit: int = 14) -> str:
    names = []
    for p in g.get("players", [])[:limit]:
        names.append(str(p[2] if isinstance(p, tuple) and len(p) > 2 else (p[0] if isinstance(p, tuple) else p)))
    more = len(g.get("players", [])) - limit
    s = ", ".join(names) if names else "-"
    return s + (f" +{more} more" if more > 0 else "")


def build_quorum_headsup(current: dict, newly: list) -> list:
    """
    One private message per game date. It shows sand AND indoor headcounts for
    that day so the organizer can pick the venue. Nothing goes to the group.
    """
    import html
    keys = []
    for g in newly:
        k = _game_date_key(g)
        if k not in keys:
            keys.append(k)
    messages = []
    for k in keys:
        day = [g for g in current.get("games", [])
               if _game_date_key(g) == k and (g.get("signed_up", 0) > 0 or g.get("quorum_reached"))]
        if not day:
            continue
        label = html.escape(str(day[0].get("day_label") or k))
        lines = [f"\U0001f3d0 <b>Quorum reached: {label}</b>", ""]
        for g in sorted(day, key=lambda x: -x.get("signed_up", 0)):
            icon = "\U0001f3e0 Indoor" if g.get("type") == "indoor" else "\U0001f3d6\ufe0f Sand"
            mark = "\u2705" if g.get("quorum_reached") else "\u23f3"
            lines.append(f"{mark} <b>{icon}: {g.get('signed_up', 0)}/{g.get('quorum', '?')}</b>")
            lines.append(f"    {html.escape(_player_names(g))}")
        lines += ["", "Nothing was posted to the group. You choose the venue and post the announcement "
                      "with /announce."]
        messages.append("\n".join(lines))
    return messages


async def notify_admins_quorum(bot: Bot, messages: list, admin_ids) -> bool:
    """Send the heads-up to the admin control chat if there is one, else to each admin privately."""
    targets = []
    try:
        from chat_registry import load_all_chats
        targets = [c.chat_id for c in load_all_chats().values() if c.role == "admin"]
    except Exception as e:
        logger.warning(f"could not read admin chat from registry: {e}")
    for aid in (admin_ids or []):
        if aid and aid not in targets:
            targets.append(aid)
    delivered = False
    for text in messages:
        for t in targets:
            try:
                await bot.send_message(chat_id=t, text=text, parse_mode=ParseMode.HTML)
                delivered = True
                break          # one successful delivery per message is enough
            except Exception as e:
                logger.error(f"quorum heads-up to {t} failed: {e}")
    if not delivered:
        logger.error("Quorum was reached but the heads-up reached nobody. Open a private chat "
                     "with the bot and press Start, or register an admin chat.")
    return delivered


async def quorum_polling_loop(bot: Bot, cfg=None, admin_ids=None):
    """
    Background loop — polls signup sheet every POLL_INTERVAL_SECONDS.
    Posts announcement whenever a game newly reaches quorum.
    """
    logger.info("Quorum polling loop started")
    while True:
        try:
            db = cfg.db_path if cfg else "volleyball_bot.db"
            previous = get_state_for_db(db, "signup_snapshot", {"games": []})
            current = await asyncio.to_thread(
                get_signup_data,
                (cfg.signup_sheet_id or None) if cfg else None,
                cfg.quorum_outdoor if cfg else None,
                cfg.quorum_indoor if cfg else None,
                True,   # always refresh — this loop is the source of truth
            )
            newly_reached = check_new_quorums(previous, current)
            if newly_reached:
                if getattr(cfg, "quorum_public_post", False):
                    for game in newly_reached:
                        await post_game_announcement(bot, game, cfg=cfg)
                else:
                    await notify_admins_quorum(bot, build_quorum_headsup(current, newly_reached), admin_ids)
                    logger.info(f"Quorum reached for {len(newly_reached)} slot(s); admins notified, "
                                f"nothing posted to the group")
            set_state_for_db(db, "signup_snapshot", current)
        except asyncio.CancelledError:
            logger.info("Quorum polling loop stopped")
            raise
        except Exception as e:
            logger.error(f"Quorum poll error: {e}")
        try:
            await asyncio.sleep(POLL_INTERVAL_SECONDS)
        except asyncio.CancelledError:
            logger.info("Quorum polling loop stopped")
            raise
