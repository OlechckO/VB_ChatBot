import sys, datetime
sys.path.insert(0, ".")
from sheets import check_new_quorums, _game_key, _parse_date_cell

TODAY = datetime.date(2026, 9, 11)   # пятница

def g(day, iso, reached, typ="outdoor", n=9):
    return {"day": day, "date_iso": iso, "type": typ, "quorum_reached": reached,
            "signed_up": n, "quorum": 8, "day_label": f"{day} {iso}", "players": []}

ok = True
def check(name, got, want):
    global ok
    good = got == want
    ok = ok and good
    print(("PASS " if good else "FAIL ") + name, "->", got, "" if good else f"(ждали {want})")

# 1. холодный старт: снапшота нет — молчим
check("холодный старт молчит",
      [x["day"] for x in check_new_quorums({}, {"games": [g("Monday","2026-09-14",True)]}, TODAY)], [])

# 2. прошедшая игра с кворумом не анонсируется
prev = {"games": [g("Monday","2026-09-07",False)]}
cur  = {"games": [g("Monday","2026-09-07",True)]}
check("прошедшая игра молчит", [x["day"] for x in check_new_quorums(prev, cur, TODAY)], [])

# 3. новая неделя: прошлый понедельник был с кворумом, новый только что набрал
prev = {"games": [g("Monday","2026-09-07",True)]}
cur  = {"games": [g("Monday","2026-09-14",True)]}
check("новая неделя анонсируется", [x["date_iso"] for x in check_new_quorums(prev, cur, TODAY)], ["2026-09-14"])

# 4. уже анонсированную игру не повторяем
prev = {"games": [g("Monday","2026-09-14",True)]}
cur  = {"games": [g("Monday","2026-09-14",True)]}
check("повтора нет", [x["day"] for x in check_new_quorums(prev, cur, TODAY)], [])

# 5. сегодняшняя игра анонсируется
prev = {"games": [g("Friday","2026-09-11",False)]}
cur  = {"games": [g("Friday","2026-09-11",True)]}
check("сегодня анонсируется", [x["day"] for x in check_new_quorums(prev, cur, TODAY)], ["Friday"])

# 6. outdoor и indoor в один день различаются
prev = {"games": [g("Monday","2026-09-14",True,"outdoor"), g("Monday","2026-09-14",False,"indoor")]}
cur  = {"games": [g("Monday","2026-09-14",True,"outdoor"), g("Monday","2026-09-14",True,"indoor")]}
check("indoor отдельно от outdoor", [x["type"] for x in check_new_quorums(prev, cur, TODAY)], ["indoor"])

# 7. без даты — откат на день недели, анонс проходит
prev = {"games": [g("Sunday",None,False)]}
cur  = {"games": [g("Sunday",None,True)]}
check("без даты работает как раньше", [x["day"] for x in check_new_quorums(prev, cur, TODAY)], ["Sunday"])

# 8. парсер дат: 8/24 рядом с 11 сентября 2026
check("парсер 'Mon 8/24'", _parse_date_cell("Mon 8/24", TODAY).isoformat(), "2026-08-24")
check("парсер через новый год", _parse_date_cell("Wed 1/6", datetime.date(2026,12,30)).isoformat(), "2027-01-06")

print("\nИТОГ:", "всё зелёное" if ok else "ЕСТЬ ПАДЕНИЯ")
sys.exit(0 if ok else 1)
