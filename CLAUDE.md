# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A Telegram bot for the "Russian Speaking Dallas Volleyball" community. One process,
one bot token, serving several group chats at once, each with its own rules, tone,
signup method and database. Runs on the owner's local VM (`py .\bot.py`).

Players talk to it in Russian and English, often mixed, in the middle of ordinary
group conversation. Two consequences shape most of the code:

- **The bot is a chat participant, not a command-line tool.** Deciding *when to stay
  silent* is as important as answering well.
- **Every Claude call spends the owner's money.** A change that makes the bot call the
  API on more messages is a cost regression, even if it behaves better.

## Commands

```bash
pip install -r requirements.txt
python bot.py                 # run from this directory; needs .env
```

There is no test suite, no linter config, and no build step. `python -m pyflakes *.py agents/*.py`
is the quickest way to catch a broken reference after a refactor.

To debug behaviour, set `TRACE=1` in `.env`. Every incoming message then logs what
arrived and whether the bot chose to answer:

```
TRACE in  chat=-100... from='Max' text='когда следующая игра?'
TRACE assistant respond=True
```

Without it a silent bot is indistinguishable from one that never received the message —
which has cost real debugging time. Read the trace before theorising.

Never start a second copy while one is running: Telegram allows one `getUpdates`
connection per token, and the new process kills the old one.

## Architecture

`bot.py` is the router. Every message reaching a registered chat goes through
`route_message`: store → moderate → assist, each stage able to stop the chain.

**Chat configuration lives in SQLite, not in `.env`.** `chat_registry.py` stores a
`ChatConfig` per chat in `registry.db`. `seed_from_env()` runs at startup but only
*creates* rows — it never updates them. **Editing `.env` has no effect on a chat that
is already registered.** Change stored settings with `/set_option`, which is the only
working path. This surprises everyone, including the original author.

**All Claude calls go through `llm.py`.** It is the single place that holds the API
shape, retries on 429/5xx, and accumulates token usage per `purpose`, surfaced by
`/costs`. Do not add a direct `httpx` call to the Anthropic API anywhere else —
previously the same block was copy-pasted into eight files and nobody could tell what
the bot actually spent. (`weather.py` calls Open-Meteo, not Anthropic; that one is fine.)

**`prefilter.py` runs before any paid moderation call** and skips messages that cannot
structurally be a violation: no letters at all, a bare URL, or an exact match against
everyday acknowledgements. It removes roughly 80% of moderation calls on real traffic.
It is deliberately **not** a length rule — a nine-character message can still be an
insult, and short abuse must reach the analyser.

**Per-chat databases.** Each `ChatConfig` names its own `db_path`; `storage.py` and
`rag.py` take that path as their first argument. Any new helper that touches storage
must do the same. Defaulting to `"volleyball_bot.db"` silently merges every chat's data
— that was a real bug.

**"RAG" is SQLite FTS5 keyword search**, not embeddings. `rag.py` scores hits by
recency and an importance weight. Useful to know before trying to "fix" retrieval
quality.

**Two signup mechanisms, selected per chat** by `signup_method`:
- `sheets` — `sheets.py` parses a fixed Google Sheets layout (row 2 dates, row 5 totals,
  row 6+ players, columns B–O as 7 days × outdoor/indoor). Results are cached 60s and
  read in a worker thread; gspread is blocking. `agents/game.py` polls it every 5 minutes
  and announces newly reached quorum.
- `poll` — `agents/vote_agent.py` posts a Telegram poll and tallies `option_votes` in
  `bot_state`. Poll state must always carry `options` and `option_votes`; saving it
  without them silently discards every vote.

## Behaviour that must not regress

`assistant.should_respond` is the heart of the bot's manners. It answers only when
@mentioned, when someone replies to one of *its own* messages, or when someone asks the
room a genuine volleyball question (interrogative form **and** volleyball keywords).
It stays silent for statements, small talk, a bare "?", and — most importantly — **any
reply aimed at another person**. Two players talking to each other are never
interrupted. Loosening this both annoys the group and raises the bill.

`VOLLEYBALL_KEYWORDS` matches substrings, so the Russian entries are **word stems**, not
dictionary forms. Russian inflects heavily: `"игра"` never matches `"игру"`, `"суббота"`
never matches `"субботу"`. Add stems (`"игр"`, `"суббот"`, `"запис"`), and prefer explicit
forms where a stem would overmatch — `"сред"` would also catch `"среди"` and `"средство"`.

The assistant is given today's real date on every request (`TIMEZONE`, default
`America/Chicago` — Dallas is US Central; there is no `America/Dallas`) and is instructed
never to state a game date that isn't in its context. A wrong date sends players to an
empty court, so this instruction is load-bearing.

Replies are sent without a `parse_mode`, so Markdown from the model would reach players
as literal asterisks. `reply_in_chunks` strips it and splits messages over Telegram's
4096-character limit.

## Gotchas that cost time

**Chat IDs change.** When Telegram converts a basic group to a supergroup — which
happens automatically, for instance when a bot is promoted to admin — the chat gets a
new ID (`-100…`). The bot then ignores that chat completely and logs nothing unless
`TRACE=1`. Re-run `/get_topic_ids` and re-register.

**Empty values in `.env` are not missing values.** `os.getenv("X", "0")` returns `""`
when the variable exists but is blank, and `int("")` raises. Use the helpers in
`envutil.py`; the shipped `.env.template` has blank optional fields precisely because
this used to crash on a fresh install.

**Telegram forbids a bot from opening a DM first.** Admin notifications (quorum, alerts)
fail until that admin has sent `/start` privately. Never swallow that error silently.

**Russian costs 2–3× the tokens English does.** `max_tokens` values tuned against English
truncate Russian replies mid-word.

## Moderation — deliberate design decision

`agents/moderator.py` mutes and bans automatically based on the model's classification,
with no human in the loop (`WARN_BEFORE_MUTE`, `MUTE_BEFORE_BAN`). This is a known risk —
one false "severe" verdict on a previously muted member removes a real person from the
group — and the owner has chosen to keep it. **Do not change this behaviour unasked.**
Raising it as a concern is welcome; silently switching it to notify-only is not.
