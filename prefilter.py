"""
Cheap local checks that run before any paid moderation call.

The bot used to send every single chat message to Claude — "ок", "👍", a bare
link, all of it. On a busy group that is thousands of calls a day on someone
else's API key, and none of those messages could ever be a violation.

Deliberately NOT a length rule: a short message can absolutely be an insult
("иди нахуй" is nine characters). Instead we skip only categories that are
structurally incapable of being abuse — no letters at all, a bare URL, or an
exact match against a list of everyday acknowledgements.
"""

import re

# Everyday one-word replies. Matched exactly after stripping punctuation and
# emoji, so "спасибо!!! 🙏" is skipped but "спасибо, но ты неправ" is not.
BENIGN = {
    # Russian
    "ок", "окей", "оке", "ага", "угу", "да", "дааа", "нет", "неа",
    "спасибо", "спс", "благодарю", "пожалуйста", "пж",
    "привет", "хай", "здравствуйте", "здарова", "доброе утро", "добрый день",
    "добрый вечер", "пока", "до встречи", "увидимся",
    "хорошо", "отлично", "супер", "класс", "круто", "здорово", "топ",
    "понял", "поняла", "понятно", "ясно", "верно", "точно",
    "согласен", "согласна", "конечно", "разумеется",
    "умница", "молодец", "красава", "ура", "поздравляю",
    "жаль", "печально", "ладно", "хм", "ого", "вау",
    "я буду", "буду", "приду", "не приду", "не смогу", "плюс", "минус",
    # English
    "ok", "okay", "yes", "yep", "yeah", "no", "nope", "sure",
    "thanks", "thank you", "thx", "ty", "please",
    "hi", "hello", "hey", "bye", "see you", "good morning", "good evening",
    "good", "great", "nice", "cool", "awesome", "perfect", "agreed",
    "got it", "understood", "sounds good", "congrats", "wow",
    "in", "im in", "i'm in", "count me in", "cant", "can't", "cannot",
    "норм", "нормально", "ясненько",
}

# Fillers and intensifiers that don't change a phrase's benignity, so
# "все хорошо" and "очень круто" are still skipped.
MODIFIERS = {
    "все", "всё", "очень", "совсем", "вполне", "вроде", "ну", "и", "а", "но",
    "так", "тоже", "уже", "почти", "просто", "конечно", "наверное", "может",
    "very", "so", "all", "pretty", "quite", "just", "really", "too", "also",
}

_URL      = re.compile(r"https?://\S+|www\.\S+|t\.me/\S+")
_LETTER   = re.compile(r"[^\W\d_]", re.UNICODE)
_STRIPPER = re.compile(r"[^\w\s]|_", re.UNICODE)


def _normalize(text: str) -> str:
    """Lowercase, drop punctuation and emoji, collapse whitespace."""
    return " ".join(_STRIPPER.sub(" ", text.lower()).split())


def should_analyze(text: str) -> tuple[bool, str]:
    """
    Decide whether a message is worth a paid moderation call.

    Returns (analyze, reason). The reason is recorded in the usage stats so we
    can show exactly which categories are saving money.
    """
    if not text or not text.strip():
        return False, "empty"

    stripped = text.strip()

    if stripped.startswith("/"):
        return False, "command"

    # Emoji, punctuation or digits only — no words to be abusive with.
    if not _LETTER.search(stripped):
        return False, "no_letters"

    # A bare link, with nothing said around it.
    without_urls = _URL.sub(" ", stripped)
    if not _LETTER.search(without_urls):
        return False, "link_only"

    normalized = _normalize(stripped)
    if not normalized:
        return False, "no_letters"

    if normalized in BENIGN:
        return False, "benign_phrase"

    # Short pleasantries built from benign words plus fillers: "да ок",
    # "все хорошо", "очень круто". At least one word must carry the benign
    # meaning — a phrase of pure fillers is not automatically safe.
    words = normalized.split()
    if (len(words) <= 3
            and any(w in BENIGN for w in words)
            and all(w in BENIGN or w in MODIFIERS for w in words)):
        return False, "benign_phrase"

    return True, "analyzed"
