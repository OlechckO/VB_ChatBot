import os, sys, asyncio, tempfile
tmp = tempfile.mkdtemp()
os.environ["REGISTRY_DB"] = os.path.join(tmp, "reg.db")
os.environ["TRACE"] = "1"
sys.path.insert(0, ".")

import chat_registry as R
R.init_registry()
cfg = R.ChatConfig(chat_id=-4001, name="main", role="main", db_path=os.path.join(tmp,"m.db"))
R.save_chat(cfg)

import bot
bot.CHAT_CONFIGS = {-4001: cfg}
bot.ADMIN_IDS = [777]

class Obj:
    def __init__(self, **kw): self.__dict__.update(kw)

ok = True
def check(name, got, want):
    global ok
    good = got == want; ok = ok and good
    print(("PASS " if good else "FAIL ") + name, "->", got, "" if good else f"(ждали {want})")

# служебное сообщение приходит в СТАРОМ чате: migrate_to_chat_id
msg = Obj(migrate_to_chat_id=-1009999, migrate_from_chat_id=None)
upd = Obj(effective_message=msg, effective_chat=Obj(id=-4001))
asyncio.run(bot.route_migration(upd, None))

check("новый id в памяти", sorted(bot.CHAT_CONFIGS), [-1009999])
check("старый id выброшен", -4001 in bot.CHAT_CONFIGS, False)
check("объект cfg обновлён на месте", cfg.chat_id, -1009999)
check("в реестре новый id", [c.chat_id for c in R.load_all_chats().values()], [-1009999])
check("старой строки в реестре нет", R.load_chat(-4001), None)
check("имя и настройки сохранились", (R.load_chat(-1009999).name, R.load_chat(-1009999).db_path), ("main", cfg.db_path))

# то же событие, но увиденное из НОВОГО чата: migrate_from_chat_id
R.save_chat(R.ChatConfig(chat_id=-4002, name="beginners", role="beginners", db_path=os.path.join(tmp,"b.db")))
cfg2 = R.load_chat(-4002)
bot.CHAT_CONFIGS[-4002] = cfg2
msg = Obj(migrate_to_chat_id=None, migrate_from_chat_id=-4002)
upd = Obj(effective_message=msg, effective_chat=Obj(id=-1008888))
asyncio.run(bot.route_migration(upd, None))
check("обратное направление", -1008888 in bot.CHAT_CONFIGS and -4002 not in bot.CHAT_CONFIGS, True)

# незарегистрированный чат мигрирует — молча, без падения
msg = Obj(migrate_to_chat_id=-1007777, migrate_from_chat_id=None)
upd = Obj(effective_message=msg, effective_chat=Obj(id=-5555))
asyncio.run(bot.route_migration(upd, None))
check("чужой чат не добавляется", -1007777 in bot.CHAT_CONFIGS, False)

# подсказка админу в незарегистрированном чате
sent = []
class Msg:
    text = "@vollytestbot ты тут?"
    caption = None
    async def reply_text(self, t, **kw): sent.append(t)
upd = Obj(effective_message=Msg(), effective_chat=Obj(id=-3333), effective_user=Obj(id=777))
ctxb = Obj(bot=Obj(username="VollyTestBot"))
asyncio.run(bot._hint_unregistered(upd, ctxb, -3333))
check("админ получает подсказку", len(sent), 1)
check("в подсказке есть chat id", "-3333" in sent[0], True)
asyncio.run(bot._hint_unregistered(upd, ctxb, -3333))
check("подсказка только один раз", len(sent), 1)

# не-админ не получает ничего
sent.clear()
upd2 = Obj(effective_message=Msg(), effective_chat=Obj(id=-4444), effective_user=Obj(id=111))
asyncio.run(bot._hint_unregistered(upd2, ctxb, -4444))
check("не-админ молчит", len(sent), 0)

# админ без @упоминания — тоже молчим
class MsgNoMention(Msg):
    text = "просто болтовня"
upd3 = Obj(effective_message=MsgNoMention(), effective_chat=Obj(id=-4445), effective_user=Obj(id=777))
asyncio.run(bot._hint_unregistered(upd3, ctxb, -4445))
check("без упоминания молчим", len(sent), 0)

print("\nИТОГ:", "всё зелёное" if ok else "ЕСТЬ ПАДЕНИЯ")
sys.exit(0 if ok else 1)
