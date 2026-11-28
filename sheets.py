"""
Google Sheets — signup sheet reader.

EXACT layout (verified from screenshot):
  Row 1 (idx 0): Weather per column
  Row 2 (idx 1): Dates — e.g. "Mon 4/20", "Tue 4/21" (each date spans 2 cols: outdoor + indoor)
  Row 3 (idx 2): Type labels + court/venue notes — "Outdoors · 7pm", "Indoors · 8pm", "Flyers 1 court", "TBD" etc.
  Row 4 (idx 3): Additional time/note info — skip
  Row 5 (idx 4): "Player / Total" header + totals per column
  Row 6+ (idx 5+): Players — col A = name, cols B–O = vote (0/empty = no, 1 = 1 player, 2 = player+guest)

Column pairs (outdoor / indoor):
  B/C  = Monday
  D/E  = Tuesday
  F/G  = Wednesday
  H/I  = Thursday
  J/K  = Friday
  L/M  = Saturday
  N/O  = Sunday
"""

import logging
import os
import traceback

logger = logging.getLogger(__name__)

try:
    import gspread
    from google.oauth2.service_account import Credentials
    GSPREAD_AVAILABLE = True
except ImportError:
    GSPREAD_AVAILABLE = False
    logger.warning("gspread not installed — run: pip install gspread google-auth")

from envutil import env_int, env_str

GOOGLE_CREDENTIALS_FILE = env_str("GOOGLE_CREDENTIALS_FILE", "google_credentials.json")
SIGNUP_SHEET_ID         = env_str("SIGNUP_SHEET_ID")
QUORUM_OUTDOOR          = env_int("QUORUM_OUTDOOR", 8)
QUORUM_INDOOR           = env_int("QUORUM_INDOOR", 10)

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets.readonly",
    "https://www.googleapis.com/auth/drive.readonly",
]

# (col_index_0based) -> (day, type)
COL_MAP = {
    1:  ("Monday",    "outdoor"),
    2:  ("Monday",    "indoor"),
    3:  ("Tuesday",   "outdoor"),
    4:  ("Tuesday",   "indoor"),
    5:  ("Wednesday", "outdoor"),
    6:  ("Wednesday", "indoor"),
    7:  ("Thursday",  "outdoor"),
    8:  ("Thursday",  "indoor"),
    9:  ("Friday",    "outdoor"),
    10: ("Friday",    "indoor"),
    11: ("Saturday",  "outdoor"),
    12: ("Saturday",  "indoor"),
    13: ("Sunday",    "outdoor"),
    14: ("Sunday",    "indoor"),
}

_client = None


def _get_client():
    global _client
    if _client is not None:
        return _client
    if not GSPREAD_AVAILABLE:
        raise RuntimeError("gspread not installed")
    if not os.path.exists(GOOGLE_CREDENTIALS_FILE):
        raise FileNotFoundError(f"Credentials file not found: {GOOGLE_CREDENTIALS_FILE}")
    creds = Credentials.from_service_account_file(GOOGLE_CREDENTIALS_FILE, scopes=SCOPES)
    _client = gspread.authorize(creds)
    return _client


def _today_local():
    """Today's date in the community's timezone (Dallas = US Central)."""
    from datetime import datetime, date as _date
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo(env_str("TIMEZONE", "America/Chicago"))).date()
    except Exception:
        return _date.today()


def _parse_date_cell(cell: str, today=None):
    """
    Turn a header cell like "Mon 4/20", "Tue 4/21/2026" or "8/24" into a real date.
    Returns None when the cell holds no parseable date.

    The sheet usually omits the year, so we assume the date belongs to the window
    around today and roll the year forward/back when that lands more than ~6
    months away — this is what makes "already passed" reliable across New Year.
    """
    from datetime import date as _date
    import re as _re

    if today is None:
        today = _today_local()
    m = _re.search(r"(\d{1,2})\s*/\s*(\d{1,2})(?:\s*/\s*(\d{2,4}))?", str(cell))
    if not m:
        return None
    month, day = int(m.group(1)), int(m.group(2))
    if not (1 <= month <= 12 and 1 <= day <= 31):
        return None

    if m.group(3):
        year = int(m.group(3))
        if year < 100:
            year += 2000
        try:
            return _date(year, month, day)
        except ValueError:
            return None

    for year in (today.year, today.year + 1, today.year - 1):
        try:
            candidate = _date(year, month, day)
        except ValueError:
            continue
        if abs((candidate - today).days) <= 182:
            return candidate
    return None


def _to_int(val) -> int:
    """Safely convert a cell value to integer vote count."""
    if val is None:
        return 0
    s = str(val).strip()
    if not s or s in ('0', '', '-'):
        return 0
    try:
        return max(0, int(float(s)))
    except (ValueError, TypeError):
        return 0


def _parse_sheet(data: list, quorum_outdoor: int = None, quorum_indoor: int = None) -> dict:
    """Parse sheet using the exact fixed layout."""
    if quorum_outdoor is None:
        quorum_outdoor = QUORUM_OUTDOOR
    if quorum_indoor is None:
        quorum_indoor = QUORUM_INDOOR

    if not data or len(data) < 6:
        logger.warning(f"Sheet only has {len(data)} rows — expected at least 6")
        return _mock_signup_data()

    row_date  = data[1] if len(data) > 1 else []   # Row 2: dates
    row_total = data[4] if len(data) > 4 else []   # Row 5: totals
    player_rows = data[5:]                          # Row 6+: players

    # Build game slots
    games = {}
    for col_idx, (day, game_type) in COL_MAP.items():
        # Get date string from row 2 for this column
        # Dates are in the OUTDOOR column of each pair; indoor col may be empty/same
        date_str = ""
        if col_idx < len(row_date):
            date_str = str(row_date[col_idx]).strip()
        # If indoor col has no date, use the outdoor col date (one to the left)
        if not date_str and col_idx > 1:
            prev = str(row_date[col_idx - 1]).strip() if col_idx - 1 < len(row_date) else ""
            if prev and "Total" not in prev and "Player" not in prev:
                date_str = prev

        quorum = quorum_indoor if game_type == "indoor" else quorum_outdoor
        game_date = _parse_date_cell(date_str)

        games[(day, game_type)] = {
            "day":          day,
            "day_label":    f"{day} {date_str}".strip(),
            "date":         date_str,
            "date_iso":     game_date.isoformat() if game_date else None,
            "type":         game_type,
            "signed_up":    0,
            "quorum":       quorum,
            "quorum_reached": False,
            "players":      [],   # list of (name, count, label) tuples
        }

    # Parse every player row
    for row in player_rows:
        if not row:
            continue

        player_name = str(row[0]).strip()
        if not player_name or player_name.lower() in ("player", "total", "name", ""):
            continue

        for col_idx, (day, game_type) in COL_MAP.items():
            if col_idx >= len(row):
                continue
            count = _to_int(row[col_idx])
            if count > 0:
                key = (day, game_type)
                games[key]["signed_up"] += count
                label = player_name if count == 1 else f"{player_name}(+{count - 1})"
                games[key]["players"].append((player_name, count, label))

    # Finalize
    day_order = ["Monday","Tuesday","Wednesday","Thursday","Friday","Saturday","Sunday"]
    result_games = []
    for day in day_order:
        for game_type in ("outdoor", "indoor"):
            key = (day, game_type)
            if key not in games:
                continue
            g = games[key]
            g["quorum_reached"] = g["signed_up"] >= g["quorum"]
            result_games.append(g)

    # Week label = first non-empty date cell in row 2
    week_label = "this week"
    for cell in row_date[1:]:
        s = str(cell).strip()
        if s and "Total" not in s and "Player" not in s:
            week_label = s
            break

    return {"week": week_label, "games": result_games}


# Cache parsed sheets briefly. Players ask about signups in bursts, and without
# this every single question hits the Google API (slow, and it has quotas).
CACHE_TTL_SECONDS = 60
_cache: dict = {}


def get_signup_data(sheet_id: str = None, quorum_outdoor: int = None,
                    quorum_indoor: int = None, force: bool = False) -> dict:
    """
    Read and parse the signup sheet.

    sheet_id defaults to SIGNUP_SHEET_ID from the environment; pass the chat's
    own cfg.signup_sheet_id so each chat reads its own sheet.
    """
    import time

    sheet_id = sheet_id or SIGNUP_SHEET_ID
    if not sheet_id:
        return _mock_signup_data()
    if not GSPREAD_AVAILABLE:
        logger.warning("gspread not available")
        return _mock_signup_data()
    if not os.path.exists(GOOGLE_CREDENTIALS_FILE):
        logger.warning(f"Credentials file missing: {GOOGLE_CREDENTIALS_FILE}")
        return _mock_signup_data()

    key = (sheet_id, quorum_outdoor, quorum_indoor)
    cached = _cache.get(key)
    if cached and not force and (time.time() - cached[0]) < CACHE_TTL_SECONDS:
        return cached[1]

    try:
        client = _get_client()
        sheet = client.open_by_key(sheet_id)
        worksheet = sheet.get_worksheet(0)
        data = worksheet.get_all_values()
        result = _parse_sheet(data, quorum_outdoor, quorum_indoor)

        total_signups = sum(g["signed_up"] for g in result["games"])
        logger.info(
            f"Sheet OK — week: {result['week']}, "
            f"{len(result['games'])} slots, "
            f"{total_signups} total signups"
        )
        _cache[key] = (time.time(), result)
        return result

    except Exception as e:
        logger.error(f"Sheet error: {type(e).__name__}: {e}\n{traceback.format_exc()}")
        # Serve stale data rather than pretending nobody signed up
        if cached:
            logger.warning("Serving cached sheet data after error")
            return cached[1]
        return _mock_signup_data()


def get_players_for_day(day: str, game_type: str) -> list:
    """
    Return list of (player_name, count) for a specific day and type.
    Example: get_players_for_day("Tuesday", "indoor")
    """
    data = get_signup_data()
    for g in data["games"]:
        if g["day"].lower() == day.lower() and g["type"].lower() == game_type.lower():
            return g["players"]
    return []


def format_day_roster(day: str, game_type: str) -> str:
    """
    Return a formatted bilingual roster string for a day/type.
    E.g. for /status or assistant responses.
    """
    data = get_signup_data()
    for g in data["games"]:
        if g["day"].lower() == day.lower() and g["type"].lower() == game_type.lower():
            icon = "🏠" if game_type == "indoor" else "🏖️"
            status = "✅ QUORUM" if g["quorum_reached"] else f"⏳ {g['signed_up']}/{g['quorum']}"
            lines = [f"{icon} <b>{g['day_label']} {game_type}</b> — {status}"]
            if g["players"]:
                for name, count, label in g["players"]:
                    lines.append(f"  • {label}")
            else:
                lines.append("  (no signups yet)")
            return "\n".join(lines)
    return f"No data for {day} {game_type}"


def _game_key(game: dict) -> tuple:
    """
    Identity of a game slot across sheet reads.

    Keyed on the real date, not the weekday name: the sheet reuses "Monday"
    every week, so a weekday key makes this week's Monday look like last
    week's Monday and the new quorum is never announced. Falls back to the
    weekday only when the header cell holds no parseable date.
    """
    return (game.get("date_iso") or game.get("day"), game.get("type"))


def check_new_quorums(previous_state: dict, current_state: dict, today=None) -> list:
    """
    Return games that newly reached quorum since last check.

    Games whose date has already passed are never announced. On a cold start
    (no previous snapshot at all) nothing is announced — we cannot tell what
    was already posted, and announcing every filled slot at once is worse
    than staying silent for one polling interval.
    """
    if today is None:
        today = _today_local()
    today_iso = today.isoformat()

    prev_games = previous_state.get("games") or []
    if not prev_games:
        return []

    prev_map = {_game_key(g): g for g in prev_games}
    newly_reached = []
    for game in current_state.get("games", []):
        if not game.get("quorum_reached"):
            continue
        iso = game.get("date_iso")
        if iso and iso < today_iso:
            continue
        prev = prev_map.get(_game_key(game))
        if prev is None or not prev.get("quorum_reached"):
            newly_reached.append(game)
    return newly_reached


def _mock_signup_data() -> dict:
    return {"week": "this week", "games": []}
