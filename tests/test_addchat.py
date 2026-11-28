import os, sys, asyncio, tempfile
tmp = tempfile.mkdtemp()
os.environ["REGISTRY_DB"] = os.path.join(tmp, "reg.db")
sys.path.insert(0, ".")
import chat_registry as R
R.init_registry()
import bot
bot.CHAT_CONFIGS = {}; bot.ADMIN_IDS = [777]

class Obj:
    def __init__(self, **kw): self.__dict__.update(kw)
sent = []
class Msg:
    async def reply_text(self, t, **kw): sent.append(t)

async def call(args, chat_id):
    upd = Obj(effective_user=Obj(id=777), effective_chat=Obj(id=chat_id),
              effective_message=Msg(), message=Msg())
    await bot.cmd_add_chat_group(upd, Obj(args=args, bot=Obj(username="b")))

ok = True
def check(n, got, want):
    global ok; good = got == want; ok = ok and good
    print(("PASS " if good else "FAIL ")+n, "->", got, "" if good else f"(ждали {want})")

os.chdir(tmp)   # чтобы созданные .db легли во временную папку
asyncio.run(call(["here", "main", "main"], -1001234))
check("here регистрирует текущий чат", sorted(bot.CHAT_CONFIGS), [-1001234])
check("имя разобрано верно", bot.CHAT_CONFIGS[-1001234].name, "main")
check("роль разобрана верно", bot.CHAT_CONFIGS[-1001234].role, "main")

asyncio.run(call(["admins", "admin"], -5551))
check("без 'here' тоже текущий чат", -5551 in bot.CHAT_CONFIGS, True)
check("роль admin", bot.CHAT_CONFIGS[-5551].role, "admin")

asyncio.run(call(["-1009999", "other", "custom"], -5551))
check("явный id всё ещё работает", -1009999 in bot.CHAT_CONFIGS, True)

asyncio.run(call(["here", "kids", "beginners", "--quorum", "4"], -7777))
check("флаги после here", bot.CHAT_CONFIGS[-7777].quorum_poll, 4)

print("\nИТОГ:", "всё зелёное" if ok else "ЕСТЬ ПАДЕНИЯ")
sys.exit(0 if ok else 1)
