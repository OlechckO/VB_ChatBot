"""
Signup Agent — posts the admin's signup message verbatim to the Announcements topic.
Uses Telegram's native copy_message so all formatting is preserved, with a plain-text
fallback. Adds a "Sign Up" button linking to the Google Sheet.
"""

import logging
import os
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Bot

logger = logging.getLogger(__name__)


async def post_verbatim(bot: Bot, original_text: str, sheet_url: str | None = None,
                        pin: bool = True, entities: list | None = None,
                        source_chat_id: int | None = None, source_message_id: int | None = None,
                        cfg=None):
    """
    Post the admin's original message to Announcements preserving all formatting.

    Strategy:
      1. If source_chat_id + source_message_id provided: use copy_message — Telegram
         copies the original message exactly, preserving all formatting natively.
      2. Fallback: send plain text with no parse_mode (safe, loses formatting).
    """
    DEFAULT_URL = cfg.signup_sheet_url if cfg and cfg.signup_sheet_url else os.getenv("SIGNUP_SHEET_URL", "")
    url = sheet_url or DEFAULT_URL

    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("📋 Sign Up / Записаться", url=url)]
    ]) if url else None

    msg = None

    # Strategy 1: copy_message — perfect formatting, no conversion needed
    if source_chat_id and source_message_id:
        try:
            msg = await bot.copy_message(
                chat_id=cfg.chat_id if cfg else 0,
                from_chat_id=source_chat_id,
                message_id=source_message_id,
                message_thread_id=(cfg.topic_announcements if cfg else 0) or None,
                reply_markup=keyboard,
                disable_notification=False,
            )
            logger.info(f"Signup posted via copy_message (msg_id={msg.message_id})")
        except Exception as e:
            logger.warning(f"copy_message failed ({e}), falling back to plain text")
            msg = None

    # Strategy 2: plain text fallback (safe — no parse errors ever)
    if msg is None:
        msg = await bot.send_message(
            chat_id=cfg.chat_id if cfg else 0,
            message_thread_id=(cfg.topic_announcements if cfg else 0) or None,
            text=original_text,
            parse_mode=None,
            reply_markup=keyboard,
            disable_web_page_preview=True,
        )
        logger.info(f"Signup posted via plain text fallback (msg_id={msg.message_id})")

    if pin:
        try:
            await bot.pin_chat_message(
                chat_id=cfg.chat_id if cfg else 0,
                message_id=msg.message_id,
                disable_notification=False,
            )
        except Exception as e:
            logger.warning(f"Could not pin: {e}")

    return msg
