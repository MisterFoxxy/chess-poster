#!/usr/bin/env python3
"""
Автопланировщик постов: сам заранее создаёт новые посты в папке posts/.

Каждый запуск (раз в 5 минут вместе с публикатором) смотрит расписание content/schedule.json
и заполняет свободные слоты на ближайшие horizon_days дней (по умолчанию 14):

  * Пн 19:00 — задача из банка content/puzzles.json, каждую неделю другого вида. В Telegram решение
    спрятано под спойлером в самом посте, в ВК ответ выходит на следующий день в 12:00;
  * Чт 19:00 — победа ученика из content/stories.json, если там есть новая. Если нет, по очереди:
    партия-ловушка, советы тренера, советы родителям;
  * Сб 12:00 — вопрос-голосование, термин или факт (по очереди);
  * Вс 18:00, раз в две недели — объявление о наборе в школу. Если на это время есть ваш живой
    пост, бот слот пропускает.

Ссылка на запись ставится только в посты о школе и в рубрики из списка cta_kinds
в content/schedule.json (по умолчанию список пустой — без рекламы в каждом посте).

Под задачей и вопросом дня в Telegram бот добавляет опрос (поля poll*, см. publisher.py):
к задаче — викторину «какая фигура делает первый ход», к вопросу дня — голосование А/Б.

Заготовка советов, фактов, терминов и вопросов не берётся, если такая тема уже была
в постах за последние 60 дней (в том числе в написанных вручную).

Каждый пост — обычный файл в posts/ с полями  source: auto  и  slot: ...  Дальше его подхватывает
publisher.py: в Telegram он уходит в назначенное время, в ВК текст ставится в отложку заранее.

Если на слот уже есть пост (ваш, написанный вручную, в пределах часа от времени слота),
слот пропускается. Чтобы отменить автопост: удалите его файл (повторно он не появится, это
записано в posts/autoplan_state.json) или поменяйте status на draft.

Настройки (переменные окружения):
  AUTOPLAN=off        полностью выключить автопланирование
  AUTO_STATUS=draft   создавать посты черновиками (по умолчанию approved — публикуются сами)
  AUTOPLAN_DAYS=14    на сколько дней вперёд создавать посты

Запуск:
  python autoplan.py              создать недостающие посты
  python autoplan.py --dry-run    показать, что было бы создано
  python autoplan.py --now "2026-10-20 16:40"   подставить «текущее» время (для проверки)
"""
import argparse
import json
import os
import sys
from datetime import datetime, time, timedelta
from pathlib import Path

import publisher
from publisher import parse_post, save_meta

BASE = Path(__file__).resolve().parent
CONTENT = BASE / "content"
WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
WEEKDAYS_RU = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]
LEAD = timedelta(minutes=10)         # пост создаётся, только если до него больше 10 минут
COLLISION = timedelta(minutes=60)    # чужой пост ближе этого — слот считается занятым


# ---------- вспомогательное ----------

def load_json(name):
    return json.loads((CONTENT / name).read_text(encoding="utf-8"))


def one_line(value):
    return " ".join(str(value).replace("\r", " ").replace("\n", " ").split())


def sentence(text):
    text = one_line(text)
    return text if not text or text[-1] in ".!?…»)" else text + "."


def placement(fen):
    return (fen or "").split()[0]


def parse_dt(value):
    return datetime.strptime(value, "%Y-%m-%d %H:%M").replace(tzinfo=publisher.tz())


def fmt_dt(dt):
    return dt.strftime("%Y-%m-%d %H:%M")


def write_post(path, header, body):
    lines = [f"{k}: {one_line(v)}" for k, v in header.items() if str(v).strip() != ""]
    path.write_text("\n".join(lines) + "\n\n" + body.strip() + "\n", encoding="utf-8")


def slot_free(dt, posts, ignore=None):
    for p in posts:
        if p["when"] is None or p["path"].name == ignore:
            continue
        if p["meta"].get("status") in ("cancelled", "skipped"):
            continue
        if abs(p["when"] - dt) < COLLISION:
            return False
    return True


# ---------- тексты постов ----------

# Подписи меняются от поста к посту, чтобы не повторять одно и то же слово в слово
PUZZLE_HEADS = ["Задача на вечер", "Кто найдёт первым?", "Задача недели", "Разомнёмся"]
PUZZLE_ENDS = ["Пишите первый ход в комментариях.", "Покажите ребёнку: кто найдёт быстрее, вы или он?",
               "Засеките время. Сколько минут вам понадобилось?", "Решили? Напишите ход, но не подсказывайте остальным, почему именно он.",
               "Попробуйте решить без доски, только глазами."]
ANSWER_ENDS = ["Кто нашёл сам?", "Сошлось с вашим ответом?", "Кто решил быстрее: вы или ребёнок?", "Какой ход вы пробовали первым?"]
TIPS_ENDS = ["Что из этого для вас самое трудное?", "Сохраните и проверьте себя в следующей партии.",
             "Какой пункт добавили бы вы?", "Пусть ребёнок выберет один пункт и попробует его сегодня."]
PARENT_ENDS = ["А как у вас?", "Узнали свой диалог?", "Что говорите в таких случаях вы?", "Перешлите тому, кто сегодня ждёт ребёнка с турнира."]
FACT_ENDS = ["Знали?", "Проверьте друзей: кто знает?", "Расскажите сегодня за ужином.", "А какой шахматный факт удивил вас?"]


def one_of(options, item):
    return options[int(item["id"]) % len(options)]


class Texts:
    def __init__(self, cfg, cta):
        self.url = cfg["url"]
        self.cta = cta
        # в каких рубриках в конце поста ставится ссылка на запись (посты о школе — всегда со своей ссылкой)
        self.cta_kinds = set(cfg.get("cta_kinds", []))

    def finish(self, out, kind, state):
        """Добавляет в конец ссылку на запись (только для рубрик из cta_kinds) и собирает текст."""
        if kind in self.cta_kinds and self.cta:
            n = state["cta"] % len(self.cta)
            state["cta"] += 1
            out += ["", self.cta[n]]
        while out and not out[-1].strip():
            out.pop()
        return "\n".join(out)

    def puzzle(self, pz, state):
        side = "Белые" if pz["side"] == "w" else "Чёрные"
        goal = pz["goal"][0].lower() + pz["goal"][1:]
        head = one_of(PUZZLE_HEADS, pz)
        out = [f"♟ {head} {pz['goal']}" if head.endswith("?") else f"♟ {head}: {goal}", "", f"{side} начинают и {pz['task']}."]
        if pz.get("intro"):
            out += [pz["intro"]]
        elif pz.get("caption"):
            out += [f"Позиция получилась после ходов: {pz['caption']}."]
        out += ["", one_of(PUZZLE_ENDS, pz)]
        return self.finish(out, "puzzle", state)

    def answer(self, pz, state):
        out = ["✅ Ответ на вчерашнюю задачу", ""]
        expl = pz["explain"]
        if expl.startswith("Решение"):
            out.append(expl)
        else:
            out += [f"Правильный ход: {pz['san']}", "", expl]
        if pz.get("name") and pz["name"].lower() not in expl.lower():
            out += ["", f"📚 Знаменитая позиция: «{pz['name']}»."]
        out += ["", one_of(ANSWER_ENDS, pz)]
        return self.finish(out, "answer", state)

    def _numbered(self, lines):
        out = []
        for i, line in enumerate(lines, 1):
            main, _, detail = line.partition("::")
            out.append(f"{i}. {sentence(main)}" + (f" {sentence(detail)}" if detail else ""))
        return out

    def tips(self, tip, state):
        out = [f"♟ {tip['title']}", ""] + self._numbered(tip["lines"])
        if tip.get("note"):
            out += ["", sentence(tip["note"])]
        out += ["", one_of(TIPS_ENDS, tip)]
        return self.finish(out, "tips", state)

    def parents(self, tip, state):
        out = [f"👨‍👩‍👧 Родителям: {tip['title']}", ""] + self._numbered(tip["lines"])
        if tip.get("note"):
            out += ["", sentence(tip["note"])]
        out += ["", one_of(PARENT_ENDS, tip)]
        return self.finish(out, "parents", state)

    def fact(self, fact, state):
        out = ["📰 Шахматный вестник", "", sentence(fact["title"])]
        if fact.get("note"):
            out.append(sentence(fact["note"]))
        out += ["", one_of(FACT_ENDS, fact)]
        return self.finish(out, "fact", state)

    def term(self, term, state):
        out = [f"📖 Шахматный термин: {term['title']}", "", sentence(term["definition"]), "",
               f"Пример: {sentence(term['example'])}"]
        return self.finish(out, "term", state)

    def quiz(self, q, state):
        out = [f"❓ Вопрос дня: {q['title']}", "", f"А — {q['a']}", f"Б — {q['b']}", "",
               "Ваш выбор — А или Б? Объясните в комментариях, почему!"]
        return self.finish(out, "quiz", state)

    def game(self, game, state):
        moves = " ".join(f"{i}. {m}" for i, m in enumerate(game["moves"].split("|"), 1))
        return self.finish([f"📝 {game['title']}", "", game["text"], "", f"Вся партия: {moves}"], "game", state)

    def story(self, story, state):
        return story["text"]

    def promo(self, promo, state):
        return promo["text"].replace("{url}", self.url)


# ---------- опросы в Telegram ----------

PIECE_NAMES = {"k": "Король", "q": "Ферзь", "r": "Ладья", "b": "Слон", "n": "Конь", "p": "Пешка"}
SAN_PIECE = {"Кр": "k", "Ф": "q", "Л": "r", "С": "b", "К": "n"}


def first_piece(san):
    """Какая фигура делает ход (по русской записи хода: Кр, Ф, Л, С, К, пешка — с буквы поля)."""
    s = (san or "").strip()
    if s.upper().startswith(("O-O", "0-0")):
        return "k"
    for prefix, code in SAN_PIECE.items():  # «Кр» проверяется раньше «К»
        if s.startswith(prefix):
            return code
    return "p" if s[:1] in "abcdefgh" else None


def poll_fields(kind, item):
    """Поля шапки поста для опроса под постом в Telegram (в ВК опроса нет)."""
    if kind == "quiz":
        return {"poll": item["title"], "poll_options": f"А — {item['a']} | Б — {item['b']}",
                "poll_hint": "👇 Голосуйте в опросе под постом!"}
    if kind != "puzzle":
        return {}
    right = first_piece(item.get("san"))
    board = (item.get("fen") or "").split()[0]
    mine = {c.lower() for c in board if c.isalpha() and (c.isupper() if item["side"] == "w" else c.islower())}
    if right is None or right not in mine:
        return {}
    order = [p for p in "kqrbnp" if p in mine]
    others = [p for p in order if p != right]
    options = [p for p in order if p == right or p in others[:3]]
    if len(options) < 2:
        return {}
    return {"poll": "Какая фигура делает первый ход решения?",
            "poll_options": " | ".join(PIECE_NAMES[p] for p in options),
            "poll_correct": str(options.index(right)),
            "poll_note": "Полное решение спрятано в посте под спойлером",
            "poll_hint": "👇 Под постом подсказка: угадайте, какая фигура ходит первой."}


def card_fields(kind, item, side_flip=None):
    """Поля шапки поста, из которых cards.py рисует картинку."""
    if kind == "puzzle":
        side_ru = "Белые" if item["side"] == "w" else "Чёрные"
        h = {"card": "puzzle", "title": "ЗАДАЧА ДНЯ", "subtitle": f"{side_ru} начинают и {item['task']}",
             "goal": item["goal"], "fen": item["fen"], "side": item["side"], "caption": item.get("caption", "")}
        if item["side"] == "b":
            h["flip"] = "yes"
        return h
    if kind == "tips":
        h = {"card": "tips", "title": item["title"], "lines": " | ".join(item["lines"]),
             "note": item.get("note", ""), "theme": item.get("theme", "")}
        return h
    if kind == "game":
        return {"card": "game", "title": item["title"], "moves": item["moves"], "mark": item["mark"], "note": item["note"]}
    if kind == "story":
        h = {"card": "win"}
        h.update({k: item[k] for k in ("title", "subtitle", "name", "place", "table", "photo") if item.get(k)})
        return h
    if kind == "parents" and item.get("chat"):
        return {"card": "chat", "title": item["chat_title"], "chat": item["chat"], "note": item.get("note", "")}
    if kind == "parents":
        return {"card": "tips", "tag": "РОДИТЕЛЯМ", "title": item["title"], "lines": " | ".join(item["lines"]),
                "note": item.get("note", ""), "theme": item.get("theme", "")}
    if kind == "fact":
        return {"card": "fact", "title": item["title"], "note": item.get("note", ""), "piece": item.get("piece", "")}
    if kind == "term":
        return {"card": "term", "title": item["title"], "subtitle": item.get("subtitle", ""),
                "definition": item["definition"], "example": item["example"]}
    if kind == "quiz":
        return {"card": "quiz", "title": item["title"], "a": item["a"], "b": item["b"],
                "note": "Ваш выбор — А или Б?"}
    if kind == "promo":
        h = {"card": item["card"], "title": item["title"], "theme": item.get("theme", "")}
        for key in ("subtitle", "button", "url", "note", "kicker", "headline", "stub", "steps"):
            if item.get(key):
                h[key] = item[key]
        lines = item.get("lines", "")
        h["lines"] = " | ".join(lines) if isinstance(lines, list) else lines
        return h
    raise KeyError(kind)


# ---------- банки контента ----------

BANK_FILES = {"puzzle": "puzzles.json", "tips": "tips.json", "fact": "facts.json", "term": "terms.json",
              "quiz": "quiz.json", "promo": "promos.json", "parents": "parents.json", "game": "games.json",
              "story": "stories.json"}

# рубрики, в которых заготовка не берётся, если её тема уже встречалась в недавних постах (в том числе ручных)
DEDUP_KINDS = {"tips", "parents", "fact", "term", "quiz"}
DEDUP_DAYS = 60


def norm_text(text):
    return " ".join("".join(ch.lower() if ch.isalnum() else " " for ch in str(text)).split())


def pick_item(kind, banks, state, taken_fens, notes, recent_texts=()):
    """Следующий ещё не использованный элемент банка (когда банк кончился, идём по кругу).
    Заготовку, чья тема уже была в недавних постах (recent_texts), пропускаем."""
    bank = banks[kind]
    used = state["used"].setdefault(kind, [])

    def repeated(it):
        if kind not in DEDUP_KINDS:
            return False
        title = norm_text(it.get("title", ""))
        return bool(title) and any(title in t for t in recent_texts)

    def free(it):
        if it["id"] in used:
            return False
        return not (kind == "puzzle" and placement(it["fen"]) in taken_fens)

    avail = [it for it in bank if free(it) and not repeated(it)] or [it for it in bank if free(it)]
    if not avail:
        notes.append(f"банк «{kind}» закончился, начинаю по кругу")
        state["used"][kind] = []
        used = state["used"][kind]
        avail = [it for it in bank if not (kind == "puzzle" and placement(it["fen"]) in taken_fens)] or bank
        avail = [it for it in avail if not repeated(it)] or avail
    item = avail[0]
    if kind == "puzzle":  # вид задачи, которого дольше всего не было
        by_id = {it["id"]: it["kind"] for it in bank}
        recent = [by_id.get(i) for i in reversed(used)]
        item = max(avail, key=lambda it: recent.index(it["kind"]) if it["kind"] in recent else len(recent) + 1)
    used.append(item["id"])
    return item


# ---------- основная логика ----------

def scan(posts_dir):
    posts = []
    for path in sorted(posts_dir.glob("*.md")):
        meta, body = parse_post(path)
        when = None
        if meta.get("when"):
            try:
                when = parse_dt(meta["when"])
            except ValueError:
                pass
        posts.append({"path": path, "meta": meta, "body": body, "when": when})
    return posts


def load_state(path):
    state = {}
    if path.exists():
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            state = {}
    state.setdefault("slots", {})
    state.setdefault("rot", {})
    state.setdefault("used", {})
    state.setdefault("answers", {})
    state.setdefault("cta", 0)
    return state


def refresh(now, posts, state, cfg):
    """Один раз после смены оформления (число design в schedule.json) убирает будущие автопосты,
    которые ещё никуда не ушли, чтобы планировщик создал их заново в новом виде."""
    if state.get("design") == cfg.get("design"):
        return posts
    kept = []
    for p in posts:
        m = p["meta"]
        if (m.get("source") != "auto" or m.get("status") != "approved" or m.get("sent_to") or m.get("vk_post")
                or p["when"] is None or p["when"] <= now + LEAD):
            kept.append(p)
            continue
        name = p["path"].name
        p["path"].unlink()
        state["slots"] = {k: v for k, v in state["slots"].items() if v != name}
        state["answers"] = {k: v for k, v in state["answers"].items() if name not in (k, v)}
        kind, _, num = m.get("content", "").partition("-")
        if num.isdigit() and int(num) in state["used"].get(kind, []):
            state["used"][kind].remove(int(num))
    # очередь рубрик продолжаем с той, что идёт после последнего оставшегося поста
    for slot in cfg["slots"]:
        if isinstance(slot["kind"], list):
            last = [p["meta"].get("content", "").partition("-")[0] for p in sorted(
                (p for p in kept if p["when"] and p["meta"].get("slot", "").endswith("|" + slot["day"])), key=lambda p: p["when"])
                if p["when"] > now]
            state["rot"][slot["day"]] = slot["kind"].index(last[-1]) + 1 if last and last[-1] in slot["kind"] else 0
    state["design"] = cfg.get("design")
    return kept


def plan(now, posts_dir, state_path, dry_run=False, status="approved", horizon_days=None):
    """Создаёт недостающие посты. Возвращает список (файл, время, описание) созданных."""
    cfg = load_json("schedule.json")
    banks = {k: load_json(v) for k, v in BANK_FILES.items()}
    texts = Texts(cfg, load_json("cta.json"))
    state = load_state(state_path)
    horizon = timedelta(days=float(horizon_days or cfg.get("horizon_days", 14)))
    posts = scan(posts_dir)
    if not dry_run:
        posts = refresh(now, posts, state, cfg)
    by_fen = {placement(pz["fen"]): pz for pz in banks["puzzle"]}
    taken = {placement(p["meta"].get("fen", "")) for p in posts if p["meta"].get("card") == "puzzle"}
    notes, created = [], []

    def create(when, kind, item, header_extra, body):
        stem = f"{when.strftime('%Y-%m-%d')}-{kind}"
        name = f"{stem}.md"
        n = 2
        while (posts_dir / name).exists():
            name = f"{stem}-{n}.md"
            n += 1
        header = {"when": fmt_dt(when), "to": "telegram, vk", "status": status, "source": "auto"}
        header.update(header_extra)
        if kind != "answer":
            header.update(card_fields(kind, item))
            header.update(poll_fields(kind, item))
        path = posts_dir / name
        if not dry_run:
            write_post(path, header, body)
        posts.append({"path": path, "meta": {k: one_line(v) for k, v in header.items()}, "body": body, "when": when})
        created.append((name, when, header.get("title", kind), kind))
        return name

    # 1) слоты расписания
    day = now.date()
    last = (now + horizon).date()
    while day <= last:
        for slot in cfg["slots"]:
            if WEEKDAYS[day.weekday()] != slot["day"]:
                continue
            every = int(slot.get("every_weeks", 1))
            if every > 1 and ((day - datetime.strptime(slot["from"], "%Y-%m-%d").date()).days // 7) % every:
                continue
            hh, mm = map(int, slot["time"].split(":"))
            when = datetime.combine(day, time(hh, mm), tzinfo=publisher.tz())
            key = f"{day.isoformat()}|{slot['day']}"
            if when <= now + LEAD or when > now + horizon or key in state["slots"]:
                continue
            if not slot_free(when, posts):
                continue
            kinds = slot["kind"] if isinstance(slot["kind"], list) else [slot["kind"]]
            start = state["rot"].get(slot["day"], 0)
            kind = kinds[start % len(kinds)]
            first = slot.get("first")  # рубрика, которая идёт вне очереди, пока в ней есть новое
            if first and any(it["id"] not in state["used"].get(first, []) for it in banks[first]):
                kind = first
            since = now - timedelta(days=DEDUP_DAYS)
            recent = [norm_text(p["meta"].get("title", "") + " " + p["body"]) for p in posts
                      if p["when"] is not None and p["when"] >= since
                      and p["meta"].get("status") not in ("cancelled", "skipped")]
            item = pick_item(kind, banks, state, taken, notes, recent)
            if kind != first:
                state["rot"][slot["day"]] = start + 1
            if kind == "puzzle":
                taken.add(placement(item["fen"]))
            body = getattr(texts, kind)(item, state)
            extra = {"slot": key, "content": f"{kind}-{item['id']}"}
            if kind == "puzzle":
                extra["tg_spoiler"] = item["explain"]
                extra["vk_hint"] = "Ответ покажем завтра в 12:00."
            name = create(when, kind, item, extra, body)
            state["slots"][key] = name
        day += timedelta(days=1)

    # 2) ответы к задачам
    ans = cfg.get("answer", {"days_after": 1, "time": "12:00"})
    hh, mm = map(int, ans["time"].split(":"))
    for p in list(posts):
        meta = p["meta"]
        if meta.get("card") != "puzzle" or p["when"] is None or meta.get("status") not in ("approved", "sent"):
            continue
        pz = by_fen.get(placement(meta.get("fen", "")))
        if pz is None or p["path"].name in state["answers"]:
            continue
        when = datetime.combine((p["when"] + timedelta(days=ans["days_after"])).date(), time(hh, mm),
                                tzinfo=publisher.tz())
        if when <= now + LEAD or when > now + horizon + timedelta(days=ans["days_after"]):
            continue
        for _ in range(8):  # если время занято, сдвигаем на полчаса
            if slot_free(when, posts):
                break
            when += timedelta(minutes=30)
        else:
            continue
        flip = meta.get("flip", "")
        header = {"slot": f"answer|{p['path'].name}", "answer_for": p["path"].name, "content": f"answer-{pz['id']}",
                  "card": "answer", "title": "ОТВЕТ НА ЗАДАЧУ", "subtitle": "Вчерашняя задача",
                  "fen": pz["fen"], "move": pz["move"], "san": pz["san"], "result": pz["result"],
                  "mate": pz["mate"], "flip": flip, "targets": " ".join(pz.get("targets", []))}
        if meta.get("tg_spoiler"):  # в Telegram решение уже есть под спойлером
            header["to"] = "vk"
        name = create(when, "answer", pz, header, texts.answer(pz, state))
        state["answers"][p["path"].name] = name

    # 3) ответ нужен только пока жива его задача
    live = {p["path"].name: p["meta"].get("status") for p in posts}
    for p in posts:
        src = p["meta"].get("answer_for")
        if src and p["meta"].get("status") == "approved" and live.get(src) not in ("approved", "sent"):
            if not dry_run:
                save_meta(p["path"], {"status": "cancelled"})
            notes.append(f"{p['path'].name}: задача «{src}» отменена, ответ на неё тоже")

    if not dry_run and (created or notes):
        state_path.write_text(json.dumps(state, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
    return created, notes


def summary_text(created, notes):
    out = [f"🗓 Бот запланировал новых постов: {len(created)}", ""]
    for name, when, title, kind in sorted(created, key=lambda c: c[1]):
        out.append(f"• {WEEKDAYS_RU[when.weekday()]} {when.strftime('%d.%m %H:%M')} — {title}")
    out += ["", "Чтобы отменить пост, удалите его файл в папке posts на GitHub."]
    out += [f"⚠️ {n}" for n in notes]
    return "\n".join(out)


def notify_owner(text):
    token, owner = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_OWNER_ID")
    if not token or not owner:
        return
    try:
        import requests
        requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                      data={"chat_id": owner, "text": text[:4000]}, timeout=30)
    except Exception as exc:  # уведомление не обязательно
        print(f"не удалось отправить сводку в личку: {exc}", file=sys.stderr)


def main():
    publisher.load_env()
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dry-run", action="store_true", help="ничего не создавать, только показать")
    parser.add_argument("--now", help='подставить текущее время, "ГГГГ-ММ-ДД ЧЧ:ММ" (для проверки)')
    args = parser.parse_args()
    if os.getenv("AUTOPLAN", "on").strip().lower() in ("off", "0", "no", "нет"):
        print("Автопланирование выключено (AUTOPLAN=off).")
        return
    status = "draft" if os.getenv("AUTO_STATUS", "").strip().lower() == "draft" else "approved"
    now = parse_dt(args.now) if args.now else datetime.now(publisher.tz())
    posts_dir = publisher.POSTS_DIR
    created, notes = plan(now, posts_dir, posts_dir / "autoplan_state.json", dry_run=args.dry_run,
                          status=status, horizon_days=os.getenv("AUTOPLAN_DAYS") or None)
    for name, when, title, kind in sorted(created, key=lambda c: c[1]):
        print(f"{'[dry-run] ' if args.dry_run else ''}создан {name}  ({fmt_dt(when)}, {kind}: {title})")
    for n in notes:
        print("внимание:", n)
    if not created and not notes:
        print("Автопланирование: новых постов не нужно.")
    elif created and not args.dry_run:
        notify_owner(summary_text(created, notes))


if __name__ == "__main__":
    main()
