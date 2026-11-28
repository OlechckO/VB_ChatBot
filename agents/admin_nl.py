"""
Plain-language control from the admin chat.

Tag the bot (or reply to one of its messages) in the admin chat and say what
changed in normal words, e.g.:

    @Bot Oct 31 Saturday is a Halloween tournament, costumes, sand and indoor
    votes both count toward quorum.

The bot turns that into a stored rule (RAG, source='admin', top importance) that
the assistant reads on every answer. It can ONLY save knowledge here - it never
changes settings, bans, or posts from free text. Commands stay for those.
"""

import json
import logging
import os
import re
from datetime import datetime

logger = logging.getLogger(__name__)

SYSTEM = """You turn the organizer's chat messages into stored rules for a volleyball group's assistant bot.
Reply with ONE JSON object and nothing else:
{"action": "save_rule" | "answer",
 "chats": ["main"] | ["beginners"] | ["all"],
 "rule_text": "<the rule, self-contained, in the organizer's language, with explicit dates>",
 "valid_until": "YYYY-MM-DD" or null,
 "reply": "<short confirmation or answer, in the organizer's language>"}
- save_rule: the organizer states a rule, exception, schedule change, event, price, venue or fact the assistant should know. Make rule_text standalone (resolve "this Saturday" to a real date using today's date).
- valid_until: the last day the rule applies (e.g. the event date); null if permanent.
- answer: it is a question or not something to store; put your reply in "reply".
- chats: only the chats that the message clearly concerns; if unclear use ["main"].
You never change settings, ban, or post announcements; for those tell the organizer which /command to use."""


def _extract_json(text: str) -> dict:
    m = re.search(r"\{.*\}", text, re.DOTALL)
    return json.loads(m.group(0)) if m else {}


def _targets(chat_configs: dict, names):
    real = [c for c in chat_configs.values() if c.role != "admin" and c.active]
    if not names or "all" in names:
        return real
    return [c for c in real if c.name in names] or [c for c in real if c.name == "main"] or real[:1]


async def handle_admin_freeform(update, ctx, chat_configs: dict, global_cfg: dict):
    from llm import call_claude, text_of
    from rag import ingest_admin_knowledge
    message = update.effective_message
    text = (message.text or "").replace(f"@{ctx.bot.username}", "").strip()
    if not text:
        return

    chat_names = ", ".join(c.name for c in chat_configs.values() if c.role != "admin") or "main"
    now = datetime.now().strftime("%A, %Y-%m-%d")
    try:
        data = await call_claude(
            global_cfg.get("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_API_KEY", ""),
            global_cfg.get("AI_MODEL_SMART") or os.getenv("AI_MODEL_SMART", "claude-sonnet-5"),
            system=SYSTEM,
            messages=[{"role": "user",
                       "content": f"Today is {now}. Registered chats: {chat_names}.\n\nOrganizer says:\n{text}"}],
            max_tokens=700,
            purpose="admin_freeform",
        )
        out = _extract_json(text_of(data))
    except Exception as e:
        logger.error(f"admin freeform: {e}")
        await message.reply_text(f"I could not process that ({type(e).__name__}). Nothing was saved. "
                                 f"You can still use /learn <chat> <text>.")
        return

    if out.get("action") == "save_rule" and (out.get("rule_text") or "").strip():
        rule = out["rule_text"].strip()
        until = out.get("valid_until")
        stored = f"[Organizer rule{f', valid until {until}' if until else ''}] {rule}"
        targets = _targets(chat_configs, out.get("chats"))
        for cfg in targets:
            ingest_admin_knowledge(cfg.db_path, stored, importance=3)
        await message.reply_text(
            f"Saved to {', '.join(c.name for c in targets)}:\n{stored}\n\n"
            f"/rules shows everything stored, /forget <id> removes one.")
    else:
        await message.reply_text(out.get("reply") or "Understood, nothing to save.")


async def cmd_rules(message, args, chat_configs: dict):
    from rag import get_admin_rules
    want = args[0].lower() if args else None
    cfgs = [c for c in chat_configs.values() if c.role != "admin" and (want is None or c.name == want)]
    if not cfgs:
        await message.reply_text("Usage: /rules [chat_name]")
        return
    out = []
    for cfg in cfgs:
        rules = get_admin_rules(cfg.db_path, limit=40)
        out.append(f"[{cfg.name}] {len(rules)} rule(s)")
        out += [f"  #{rid}: {t[:300]}" for rid, t, _ in rules]
    await message.reply_text("\n".join(out)[:4000] or "No rules stored.")


async def cmd_forget(message, args, chat_configs: dict):
    from rag import forget_rule
    if len(args) < 2 or not args[1].isdigit():
        await message.reply_text("Usage: /forget <chat_name> <rule_id>   (ids from /rules)")
        return
    cfg = next((c for c in chat_configs.values() if c.name == args[0].lower()), None)
    if not cfg:
        await message.reply_text(f"Chat '{args[0]}' not found.")
        return
    ok = forget_rule(cfg.db_path, int(args[1]))
    await message.reply_text("Removed." if ok else "No rule with that id in that chat.")
