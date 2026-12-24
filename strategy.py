"""Я сравниваю факт с прогнозом в опубликованных отчётах. Для отмен и
просрочек снижение хорошо, для данных конкурента знак меняется ещё раз.
На 48 днях train по стаканам maker я оценила среднее изменение от ask
на секунде +1 до bid на +20 с вычетом 10 базисных пунктов комиссий.
Для положительных сюрпризов от 12 п.п. по первому тегу результат около
72 б.п., для меньших около 44 б.п. Это оценка сигнала без влияния моих
ордеров. В train-01 у #IKSC на шаге 4 отмены упали с 44% по плану
до 32% по факту у соседней сети. Такую покупку я пропускаю.
На train я сравнила окна входа и сроки выхода. На шагах 0–9 после
публикации выбираю доступную покупку IOC с наибольшим
ожидаемым выигрышем в деньгах. Учитываю уже произошедшее движение,
спред и запас на задержку до 10 б.п. С шага +19 начинаю продажу.
Без подходящего сигнала сохраняю деньги. Награды чужих ботов не использую.
"""
import re

TAGS = "#GBLN #STDPSS #CHVKI #MTGLB #VZPTR #RMNT #FLPPN #IKSC #TNCPK #PSVYT #MEGA #SHLN #PRKSH #GNMVLR #HDBTK".split()
SECTORS = {"#STROY": "Строительство", "#VNPRM": "Военная промышленность",
           "#RITL": "Ритейл", "#OBRZ": "Образование", "#RZVL": "Развлечения"}


def init(meta):
    specs = meta["instruments"]
    targets = {tag: ["S%02d" % (i+1)] for i, tag in enumerate(TAGS)}
    for tag, name in SECTORS.items():
        targets[tag] = [s for s in specs if specs[s]["sector"] == name]
    targets["#IKNM"] = list(specs)
    return {"targets": targets, "tick": {s: v["tick_size_kopecks"] for s, v in specs.items()},
            "end": meta["duration_s"], "cap": meta["capital_kopecks"],
            "max": meta["max_position"], "fee": meta["fee_bps"], "events": {}}


def signal(text):
    # В отчётах встречаются оба порядка чисел.
    t = text.lower().replace("ё", "е")
    values = re.findall(r"(\d+)%", t)
    if len(values) != 2:
        return 0
    prefix = t[:t.find("%")].split(".")[-1]
    plan_first = any(k in prefix for k in ("ждали", "по прогнозу", "в план заложили"))
    a, b = map(int, values)
    delta = b-a if plan_first else a-b
    metric = t.rsplit("доля ", 1)[-1]
    if metric.startswith(("отмененных", "просроченных", "расторгнутых", "заявок с доработкой")):
        delta = -delta
    elif not metric.startswith(("продленных", "повторных", "оплат в срок", "заявок без доработки")):
        return 0
    if any(k in t for k in ("данные конкурентов", "соседней сети", "на конкурирующую сеть")):
        delta = -delta
    elif not any(k in t for k in ("свою сеть", "своих площадок", "наших точек")):
        return 0
    return delta


def signals(text, state):
    d = signal(text)
    if d:
        for index, tag in enumerate(text.splitlines()[-1].split()):
            group = "market" if tag == "#IKNM" else "sector" if tag in SECTORS else "second" if index else "first"
            for s in state["targets"].get(tag, []):
                yield s, group, d


# Оценка в базисных пунктах после обычных издержек на train.
EDGE = {"first": [44, 72], "sector": [17, 56]}


def decide(obs, state):
    t = obs["step"]
    left = state["end"] - t
    events = state["events"]
    books = obs["books"]
    p = obs["portfolio"]
    noop = {"type": "NOOP"}
    for s in list(events):
        if t - events[s][0] > 9 and not p["positions"][s]:
            del events[s]
    for item in obs["news"]:
        for s, group, d in signals(item["text"], state):
            if group not in EDGE:
                continue
            if d <= 0:
                events.pop(s, None)
                continue
            asks = books[s]["asks"]
            if asks:
                events[s] = [t, asks[0][0], EDGE[group][int(d >= 12)]]
    if left <= 1 or any(x["command"]["type"] == "PLACE" for x in obs["pending"]):
        return noop

    best = noop
    score = 0
    for s, book in books.items():
        bids, asks = book["bids"], book["asks"]
        held = p["free_positions"][s]
        start, ref, edge = events.get(s, [-100, 0, 0])
        age = t - start
        low, high = obs["price_bands"][s]
        tick = state["tick"][s]
        if held and bids and (age >= 19 or left <= 35):
            price, vol = bids[0]
            if price < low:
                continue
            limit = min(high, max(low, price - max(1, price * 4 // 10000)))
            qty = min(10, held)
            gain = 10**12 + price*tick*qty
            side = "SELL"
        elif ref and age <= 9 and left > 40 and bids and asks:
            price, vol = asks[0]
            spread = (price - bids[0][0])*10000 / price
            move = (price - ref)*10000 / ref
            # В EDGE уже заложены средний спред и обе комиссии.
            margin = edge - max(0, move) - max(0, spread-3) - 5
            if margin <= 5 or move < -25 or price > high:
                continue
            limit = max(low, min(high, price + max(1, price*10//10000)))
            if (limit-price)*10000 > price*10:
                continue
            cost = limit*tick
            cost += (cost*state["fee"] + 9999)//10000
            room = state["max"] - p["positions"][s] - p["pending_buys"][s]
            qty = min(10, room, p["free_cash_kopecks"]//cost)
            # Небольшой запас на появление новых лотов за секунду доставки.
            depth = sum(q for a, q in asks if a <= limit)
            gain = margin * price * tick * min(qty, depth + 2)
            side = "BUY"
        else:
            continue
        if qty > 0 and gain > score:
            score = gain
            best = {"type": "PLACE", "symbol": s, "side": side,
                    "qty_lots": qty, "price_ticks": limit, "tif": "IOC"}
    return best


def act(obs, state):
    return decide(obs, state), state
