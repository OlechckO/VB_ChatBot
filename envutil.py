"""
Environment helpers.

os.getenv("X", "0") only falls back when X is *absent*. A variable that exists
but is empty — "BEGINNERS_CHAT_ID=" in a .env, which is exactly how the template
ships — returns "" and int("") raises. These helpers treat empty and malformed
values as "not set" so a half-filled .env can never crash the bot at startup.
"""

import logging
import os

logger = logging.getLogger(__name__)


def env_int(name: str, default: int = 0) -> int:
    """Read an int from the environment, tolerating empty and invalid values."""
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        logger.warning(f"{name}={raw!r} is not a number — using {default}")
        return default


def env_str(name: str, default: str = "") -> str:
    """Read a string from the environment, treating empty as unset."""
    return (os.getenv(name) or "").strip() or default


def env_int_list(name: str, default=None) -> list[int]:
    """Read a comma-separated list of ints, skipping blanks and junk."""
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return list(default or [])
    out = []
    for part in raw.split(","):
        part = part.strip()
        if not part or part == "0":
            continue
        try:
            out.append(int(part))
        except ValueError:
            logger.warning(f"{name}: ignoring non-numeric entry {part!r}")
    return out
