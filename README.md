# 🏐 Dallas Volleyball Bot — Multi-Chat Edition

One bot, one process, handles unlimited group chats with separate rules per chat.
New chats added live from the admin control chat — no code changes, no restart needed.

---

## When does the bot speak?

The assistant is a chat participant, not a search box. It answers only when:

1. it is **@mentioned**,
2. someone **replies to one of its own messages**, or
3. someone asks the room an actual **volleyball question** (question form *and*
   volleyball keywords — "когда следующая игра?", "is there space Wednesday?").

It stays silent for statements, small talk, a bare "?", off-topic questions, and —
importantly — **any reply directed at another person**. Two players talking to each
other never get interrupted.

Every request is given today's real date (`TIMEZONE`, default `America/Chicago`),
and the bot is instructed never to invent a game date that isn't in its context.

---

## What's new in this version

- **Admin control chat** — manage everything from a private Telegram group
- **Multi-chat support** — add any number of group chats, each with its own settings
- **Live configuration** — change rules, tone, quorum, features without touching code
- **Vote-based signup** — beginners group uses Telegram polls instead of Google Sheets
- **Day-before reminders** — auto-posts 24h before confirmed training sessions
- **Broadcast** — send announcements to all chats at once

---

## Setup guide

### Step 1 — Copy your existing files

Copy these files from your old bot folder into the new folder:
- `google_credentials.json`
- `volleyball_bot.db`  ← keeps ALL your 45k+ RAG history

### Step 2 — Update your .env

Copy `.env.template` to `.env` and fill in:

```
BOT_TOKEN=         ← same token as before
ANTHROPIC_API_KEY= ← same key as before
ADMIN_IDS=         ← your Telegram user ID
MAIN_CHAT_ID=      ← your volleyball group chat ID (negative number)
TOPIC_ANNOUNCEMENTS=  ← same topic IDs as before
TOPIC_HELPFUL=
TOPIC_PHOTOS=
TOPIC_CHAT=
SIGNUP_SHEET_ID=   ← same sheet ID as before
MAIN_DB_PATH=volleyball_bot.db  ← keeps your existing RAG
```

### Step 3 — Create the admin control chat (recommended)

1. Create a new Telegram group (private, just you and trusted admins)
2. Add your bot to it
3. Send /get_topic_ids in that group to get its chat ID
4. Add to .env: `ADMIN_CHAT_ID=-100xxxxxxxxxx`

### Step 4 — Add the beginners group (optional)

1. Add the bot to your beginners group
2. Send /get_topic_ids there to get the chat ID
3. Add to .env: `BEGINNERS_CHAT_ID=-100xxxxxxxxxx`

### Step 5 — Install dependencies and run

```bat
pip install -r requirements.txt
rmdir /s /q __pycache__
rmdir /s /q agents\__pycache__
python bot.py
```

---

## Admin control chat commands

### Chat management
| Command | What it does |
|---|---|
| `/add_chat <id> <name> <role>` | Register a new group chat |
| `/list_chats` | Show all registered chats |
| `/set_option <chat> <option> <value>` | Change any setting live |
| `/remove_chat <name>` | Deactivate a chat |

### Adding a new chat — example
```
/add_chat -1009876543210 advanced main --signup sheets --sheet_id 1abc123 --quorum 10 8
/add_chat -1001112223330 kids custom --signup poll --quorum 4 --tone fun_beginner
/add_chat -1005556667770 admin_chat admin --no-moderation --no-assistant
```

### Admin management
```
/add_admin 987654321 Maxim     ← grant admin rights
/remove_admin 987654321        ← revoke admin rights
```

### Knowledge base
```
/learn main New venue: Heritage Rec Center on Tuesdays starting May 6
/learn beginners No training July 4th week — happy holidays!
/learn all !important Bot maintenance Sunday 2am — brief downtime
```
`all` sends to every chat at once. `!important` marks as critical priority.

### Monitoring
```
/mood_all           ← mood score for all chats (1-10)
/incidents 20       ← last 20 moderation actions across all chats
/status             ← signup status for main chat
/roster             ← training roster for beginners chat
/rag_stats          ← knowledge base stats per chat
/profile Valery     ← AI personality profile from full history
```

### Customization
```
/update_mod beginners Be extra gentle — never mute on first offense
/update_assistant beginners Always mention upcoming training dates when available
/broadcast --chat beginners Great practice yesterday everyone! 🏐
```

### Announcements
```
/announce                    ← reply to a message to post it to current chat
/announce --main             ← post to main chat specifically  
/announce --beginners        ← post to beginners chat specifically
/broadcast                   ← reply to message to send to ALL chats
```

---

## Commands in each group chat

| Command | What it does |
|---|---|
| `/signup_post` + text | Post verbatim signup to 📣Анонсы |
| `/announce` | Reply to message to post it as announcement |
| `/post_poll` | Post weekly training poll (beginners) |
| `/get_topic_ids` | Get chat/topic IDs |
| `/start` | Bot intro |

---

## How the bot learns new chats

The bot detects `chat_id` on every incoming message. If the chat is in the registry, it
applies that chat's rules. If not, it ignores the message.

To add a new chat at any time:
1. Add the bot to the new Telegram group
2. In the **admin control chat**, send `/add_chat <id> <name> <role>`
3. Bot starts working in that chat immediately — no restart needed

---

## File structure

```
volleybot/
├── bot.py                    ← main entry point
├── chat_registry.py          ← chat config storage (registry.db)
├── storage.py                ← per-chat SQLite storage
├── rag.py                    ← per-chat RAG knowledge base
├── sheets.py                 ← Google Sheets reader
├── agents/
│   ├── admin_chat.py         ← admin control chat commands
│   ├── assistant.py          ← AI Q&A (tone per chat)
│   ├── moderator.py          ← community wellness coach
│   ├── game.py               ← quorum detection + announcements
│   ├── signup.py             ← signup message posting
│   ├── signup_parser.py      ← URL extractor
│   └── vote_agent.py         ← poll-based training signup
├── .env                      ← your configuration (never commit this)
├── .env.template             ← template for new installs
├── registry.db               ← chat registry (auto-created)
├── volleyball_bot.db         ← main chat RAG (your existing file)
├── beginners_bot.db          ← beginners RAG (auto-created)
└── requirements.txt
```
