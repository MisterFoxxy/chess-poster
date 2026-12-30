#!/usr/bin/env python3
"""
Публикатор постов для Telegram и ВКонтакте (шахматные турниры и школа).

Как работает:
  * Каждый пост — отдельный файл .md в папке posts/.
  * Скрипт запускается по расписанию (например, раз в 5 минут).
  * Публикуются только посты со status: approved, у которых наступило время when.
  * После отправки в файле обновляются поля sent_to и status.

Запуск:
  python publisher.py            # сделать то, что пора
  python publisher.py --dry-run  # показать, что было бы сделано, ничего не отправляя
  python publisher.py --list     # показать очередь

Telegram: пост с картинкой уходит в канал, когда наступило время when. Если в шапке есть
поля poll и poll_options, сразу под постом бот публикует опрос (с poll_correct — викторину),
см. poll_of() ниже. В ВК опрос не отправляется.

ВКонтакте (VK_MODE=schedule, по умолчанию):
  * за VK_AHEAD_DAYS дней (по умолчанию 3) до времени when пост с картинкой ставится в
    ОТЛОЖЕННЫЕ записи группы, дальше ВК публикует его сам;
  * загрузка фото прямо на стену ключу сообщества запрещена, поэтому картинка загружается
    как фото для сообщений группы и прикрепляется к записи. Ключу нужны права
    «Стена», «Фотографии» и «Сообщения сообщества»;
  * если прикрепить картинку не вышло, запись выходит без неё, а картинка приходит владельцу
    в личку Telegram (TELEGRAM_OWNER_ID) с причиной и ссылкой на запись;
  * если ВК не дал проверить, что картинка на месте, она тоже приходит в личку с просьбой глянуть;
  * если на это время в ВК уже стоит такая же запись (например, после повторного запуска),
    бот её не дублирует и присылает только картинку;
  * если ВК запись не принял по другой причине, бот присылает владельцу в личку полный пост
    (картинку и текст) с причиной, и владелец публикует его сам;
  * если время поста уже наступило, запись выходит в ВК сразу.
Режим VK_MODE=manual: бот ничего не пишет в ВК, а за VK_AHEAD_DAYS (по умолчанию 3)
дней присылает владельцу полный пост в личку.

Картинка к посту: либо готовый файл (поле image:), либо автоматическая
карточка из полей поста (поле card:, см. cards.py и README). Если указан
и image:, и card:, берётся image:. При --dry-run автокарточка тоже
создаётся (posts/img/auto/), чтобы её можно было посмотреть до отправки.
"""
import argparse
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

BASE = Path(__file__).resolve().parent
POSTS_DIR = BASE / "posts"
VK_API = "https://api.vk.com/method/"
VK_VERSION = "5.199"
TG_CAPTION_LIMIT = 1024


# ---------- настройки ----------

def load_env():
    """Читает файл .env рядом со скриптом (KEY=value), не затирая уже заданные переменные."""
    env_file = BASE / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def tz():
    return ZoneInfo(os.getenv("POST_TZ", "Europe/Moscow"))


# ---------- разбор файлов постов ----------

def parse_post(path):
    raw = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    head, _, body = raw.partition("\n\n")
    meta = {}
    for line in head.splitlines():
        if line.startswith("#") or ":" not in line:
            continue
        key, _, value = line.partition(":")
        meta[key.strip().lower()] = value.strip()
    return meta, body.strip()


def save_meta(path, updates):
    """Обновляет поля в шапке файла, остальное не трогает."""
    raw = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    head, sep, body = raw.partition("\n\n")
    lines = head.splitlines()
    for key, value in updates.items():
        for i, line in enumerate(lines):
            if line.lower().startswith(key + ":"):
                lines[i] = f"{key}: {value}"
                break
        else:
            lines.append(f"{key}: {value}")
    path.write_text("\n".join(lines) + sep + body, encoding="utf-8")


def parse_when(value):
    return datetime.strptime(value, "%Y-%m-%d %H:%M").replace(tzinfo=tz())


def targets_of(meta):
    return [t.strip().lower() for t in meta.get("to", "telegram,vk").split(",") if t.strip()]


def done_of(meta):
    return [t.strip().lower() for t in meta.get("sent_to", "").split(",") if t.strip()]


# ---------- Telegram ----------

def poll_of(meta):
    """Опрос под постом в Telegram из полей шапки:
         poll: вопрос
         poll_options: вариант 1 | вариант 2 | ...   (от 2 до 10)
         poll_correct: номер правильного варианта с нуля (тогда это викторина)
         poll_note: пояснение, которое видно после ответа в викторине
         poll_hint: строка, которая добавляется к тексту поста в Telegram (в ВК её нет)
    Возвращает словарь или None."""
    question = meta.get("poll", "").strip()
    options = [o.strip() for o in meta.get("poll_options", "").split("|") if o.strip()]
    if not question or not 2 <= len(options) <= 10:
        return None
    poll = {"question": question[:300], "options": [o[:100] for o in options]}
    correct = meta.get("poll_correct", "").strip()
    if correct.isdigit() and int(correct) < len(options):
        poll["correct"] = int(correct)
        poll["note"] = meta.get("poll_note", "").strip()[:200]
    return poll


def telegram_text(body, meta):
    hint = meta.get("poll_hint", "").strip()
    return f"{body}\n\n{hint}" if hint and poll_of(meta) else body


def vk_text_of(body, meta):
    """Текст для ВК: к посту добавляется строка vk_hint, если она есть."""
    hint = meta.get("vk_hint", "").strip()
    return f"{body}\n\n{hint}" if hint else body


def send_telegram(text, image, poll=None, spoiler=""):
    """spoiler: решение, которое в Telegram скрыто, пока на него не нажмут (поле tg_spoiler)."""
    import html
    import json
    import requests

    token = os.environ["TELEGRAM_BOT_TOKEN"]
    chat_id = os.environ["TELEGRAM_CHAT_ID"]
    api = f"https://api.telegram.org/bot{token}/"

    def check(resp):
        data = resp.json()
        if not data.get("ok"):
            raise RuntimeError(f"Telegram: {data.get('description')}")

    plain, mode = text, {}
    if spoiler:
        plain = f"{text}\n\n{spoiler}"
        text = f"{html.escape(text, quote=False)}\n\n<tg-spoiler>{html.escape(spoiler, quote=False)}</tg-spoiler>"
        mode = {"parse_mode": "HTML"}

    def send_post():
        if image:
            caption = text if len(plain) <= TG_CAPTION_LIMIT else ""
            with open(image, "rb") as f:
                resp = requests.post(
                    api + "sendPhoto",
                    data={"chat_id": chat_id, "caption": caption, **mode},
                    files={"photo": f},
                    timeout=60,
                )
            check(resp)
            if caption:
                return
        resp = requests.post(api + "sendMessage", data={"chat_id": chat_id, "text": text, **mode}, timeout=30)
        check(resp)

    send_post()
    if not poll:
        return
    data = {"chat_id": chat_id, "question": poll["question"], "is_anonymous": "true",
            "options": json.dumps([{"text": o} for o in poll["options"]], ensure_ascii=False)}
    if "correct" in poll:
        data.update({"type": "quiz", "correct_option_id": poll["correct"]})
        if poll.get("note"):
            data["explanation"] = poll["note"]
    try:
        check(requests.post(api + "sendPoll", data=data, timeout=30))
    except Exception as exc:  # пост уже ушёл: опрос не обязателен, повторно пост не отправляем
        print(f"Telegram: пост отправлен, но опрос не прошёл: {exc}", file=sys.stderr)


def _owner_api():
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    return os.environ["TELEGRAM_OWNER_ID"], f"https://api.telegram.org/bot{token}/"


def _check(resp):
    data = resp.json()
    if not data.get("ok"):
        raise RuntimeError(f"Telegram (личка): {data.get('description')}")


def send_vk_manual(text, image, when, due, reason=None):
    """Присылает владельцу в личку Telegram полный пост для ВК: картинку (с короткой пометкой)
    и отдельным сообщением чистый текст, который удобно скопировать целиком.
    Бот пишет в личку сам, для этого владелец один раз должен нажать «Start» у бота."""
    import requests

    owner, api = _owner_api()
    when_s = when.strftime("%d.%m в %H:%M")
    if due:
        head = f"📣 Пост для ВК. Время публикации уже наступило ({when_s} МСК), опубликуйте сейчас."
    else:
        head = (f"📣 Пост для ВК на {when_s} (МСК). Ниже картинка, а следующим сообщением текст. "
                "Опубликуйте или поставьте в отложенные записи ВК на это время.")
    if reason:
        head += f"\n⚠️ Бот сам поставить запись в ВК не смог: {reason}"
    head = head[:TG_CAPTION_LIMIT]
    if image:
        with open(image, "rb") as f:
            _check(requests.post(api + "sendPhoto", data={"chat_id": owner, "caption": head},
                                 files={"photo": f}, timeout=60))
    else:
        _check(requests.post(api + "sendMessage", data={"chat_id": owner, "text": head}, timeout=30))
    for i in range(0, len(text), 4000):  # лимит сообщения Telegram 4096
        _check(requests.post(api + "sendMessage",
                             data={"chat_id": owner, "text": text[i:i + 4000]}, timeout=30))


def send_image_to_owner(image, caption):
    """Присылает владельцу в личку только картинку (текст уже стоит в отложке ВК)."""
    import requests

    owner, api = _owner_api()
    with open(image, "rb") as f:
        _check(requests.post(api + "sendPhoto",
                             data={"chat_id": owner, "caption": caption[:TG_CAPTION_LIMIT]},
                             files={"photo": f}, timeout=60))


# ---------- ВКонтакте ----------

def vk_call(method, **params):
    import requests

    params["access_token"] = os.environ["VK_TOKEN"]
    params["v"] = VK_VERSION
    data = requests.post(VK_API + method, data=params, timeout=30).json()
    if "error" in data:
        raise VKError(f"VK {method}: {data['error'].get('error_msg')}")
    return data["response"]


class VKError(RuntimeError):
    """ВК ответил отказом (запрос дошёл и точно не выполнен)."""


def vk_upload_photo(image):
    """Загружает картинку как фото для сообщений группы и возвращает строку-вложение.
    Нужны права ключа «Фотографии» и «Сообщения сообщества»."""
    import requests

    server = vk_call("photos.getMessagesUploadServer")
    with open(image, "rb") as f:
        up = requests.post(server["upload_url"], files={"photo": f}, timeout=60).json()
    if up.get("photo") in (None, "", "[]"):
        raise RuntimeError("ВК не принял файл картинки")
    saved = vk_call("photos.saveMessagesPhoto", photo=up["photo"], server=up["server"], hash=up["hash"])[0]
    key = f"_{saved['access_key']}" if saved.get("access_key") else ""
    return f"photo{saved['owner_id']}_{saved['id']}{key}"


def vk_has_photo(post_id):
    """True/False: есть ли фото у записи; None: ВК не дал проверить."""
    try:
        resp = vk_call("wall.getById", posts=f"-{int(os.environ['VK_GROUP_ID'])}_{post_id}")
        items = resp.get("items", []) if isinstance(resp, dict) else resp
        if not items:
            return None
        return any(a.get("type") == "photo" for a in items[0].get("attachments", []))
    except Exception:
        return None


def send_vk(text, image=None, publish_ts=None):
    """Запись на стене группы, по возможности с картинкой.
    С publish_ts (unixtime) запись становится отложенной: ВК сам опубликует её в это время.
    Возвращает (id записи, состояние картинки, причина). Состояние:
    ok (на месте), unchecked (прикреплена, но проверить нельзя), no (записи без картинки)."""
    group_id = int(os.environ["VK_GROUP_ID"])
    params = {"owner_id": -group_id, "from_group": 1, "message": text}
    if publish_ts:
        params["publish_date"] = int(publish_ts)
    if not image:
        return vk_call("wall.post", **params).get("post_id"), "no", None
    try:
        attachment = vk_upload_photo(image)
    except Exception as exc:
        reason = str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__
        return vk_call("wall.post", **params).get("post_id"), "no", reason
    try:
        post_id = vk_call("wall.post", attachments=attachment, **params).get("post_id")
    except VKError as exc:
        if "already scheduled" in str(exc).lower():
            raise
        return vk_call("wall.post", **params).get("post_id"), "no", str(exc)
    has = vk_has_photo(post_id)
    if has is False:
        return post_id, "no", "ВК принял запись, но картинку не показал"
    return post_id, ("ok" if has else "unchecked"), None


def _norm(text):
    return " ".join((text or "").split())[:60]


def find_vk_postponed(text, publish_ts):
    """Ищет среди отложенных записей группы запись с таким же началом текста на это же время.
    Возвращает id записи или None; при ошибке ВК бросает исключение."""
    group_id = int(os.environ["VK_GROUP_ID"])
    resp = vk_call("wall.get", owner_id=-group_id, filter="postponed", count=100)
    for item in resp.get("items", []):
        if abs(int(item.get("date", 0)) - int(publish_ts)) <= 120 and _norm(item.get("text")) == _norm(text):
            return item.get("id")
    return None


SENDERS = {"telegram": send_telegram, "vk": send_vk}
REQUIRED_ENV = {
    "telegram": ["TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"],
    "vk": ["VK_TOKEN", "VK_GROUP_ID"],
}


# ---------- основная логика ----------

def iter_posts():
    for path in sorted(POSTS_DIR.glob("*.md")):
        meta, body = parse_post(path)
        yield path, meta, body


def show_queue():
    now = datetime.now(tz())
    for path, meta, _ in iter_posts():
        when = meta.get("when", "?")
        mark = ""
        if meta.get("status") == "approved" and "when" in meta and parse_when(meta["when"]) <= now:
            mark = "  <- пора публиковать"
        print(f"{path.name:40} {meta.get('status', '?'):9} {when:17} -> {meta.get('to', 'telegram,vk')}{mark}")


def resolve_image(path, meta):
    """Возвращает (подпись, путь к файлу) для картинки поста или (None, None); ошибка -> исключение."""
    image = meta.get("image")
    if image:
        image_path = (path.parent / image).resolve()
        if not image_path.exists():
            raise FileNotFoundError(f"картинка не найдена: {image}")
        return image, str(image_path)
    if meta.get("card"):
        from cards import make_card
        out = make_card(meta, path.parent / "img" / "auto" / (path.stem + ".png"))
        return "авто: " + Path(out).name, str(out)
    return None, None


def vk_mode():
    """schedule (по умолчанию): текст в отложку ВК, картинка в личку; manual: весь пост в личку."""
    return "manual" if os.getenv("VK_MODE", "schedule").strip().lower() == "manual" else "schedule"


def ahead_window():
    """За сколько дней до публикации бот занимается постом для ВК."""
    default = "3"
    try:
        return timedelta(days=float(os.getenv("VK_AHEAD_DAYS") or default))
    except ValueError:
        return timedelta(days=float(default))


def required_env(target):
    if target == "vk":
        return ["TELEGRAM_BOT_TOKEN", "TELEGRAM_OWNER_ID"] if vk_mode() == "manual" else REQUIRED_ENV["vk"]
    return REQUIRED_ENV[target]


def run(dry_run):
    now = datetime.now(tz())
    sent_any = False
    owner_ok = bool(os.getenv("TELEGRAM_OWNER_ID"))
    for path, meta, body in iter_posts():
        if meta.get("status") != "approved" or "when" not in meta:
            continue
        when = parse_when(meta["when"])
        due = when <= now
        targets = targets_of(meta)
        done = done_of(meta)
        vk_post = meta.get("vk_post")

        # что нужно сделать с этим постом в этот запуск
        todo = []
        for target in targets:
            if target in done:
                continue
            if due:
                todo.append(target)
            elif target == "vk":
                # заранее; для отложки ВК время должно быть хоть немного в будущем
                lead = timedelta(minutes=2) if vk_mode() == "schedule" else timedelta(0)
                if now + lead < when <= now + ahead_window():
                    todo.append(target)
        has_pic = bool(meta.get("image") or meta.get("card"))
        vk_text = bool(vk_post)  # текст поста стоит в ВК
        vk_pic, vk_pic_reason = meta.get("vk_image", "no"), None
        dm_pending = ("vk" in done and vk_text and has_pic and owner_ok
                      and meta.get("vk_image_dm") != "yes")
        if not todo and not dm_pending:
            if due and set(targets) <= set(done) and not dry_run:
                save_meta(path, {"status": "sent", "sent_at": now.strftime("%Y-%m-%d %H:%M")})
            continue

        try:
            image, image_path = resolve_image(path, meta)
        except Exception as exc:
            print(f"[{path.name}] картинка: {exc}", file=sys.stderr)
            continue

        for target in todo:
            if target not in SENDERS:
                print(f"[{path.name}] неизвестный канал: {target}", file=sys.stderr)
                continue
            scheduled = target == "vk" and not due
            if dry_run:
                if target == "vk" and vk_mode() == "manual":
                    how = "весь пост вам в личку (публикуете сами)"
                elif target == "vk":
                    how = ("в отложенные записи на " + meta["when"]) if scheduled else "сразу"
                    how += ", с картинкой" if has_pic else ""
                else:
                    how = "публикация" + (", опрос: " + poll_of(meta)["question"] if poll_of(meta) else "")
                print(f"[dry-run] {path.name} -> {target} ({how}): {len(body)} симв., картинка: {image or 'нет'}")
                print("    " + body[:120].replace("\n", " ") + ("..." if len(body) > 120 else ""))
                continue
            missing = [k for k in required_env(target) if not os.getenv(k)]
            if missing:
                print(f"[{path.name}] нет настроек для {target}: {', '.join(missing)}", file=sys.stderr)
                continue
            updates = {}
            try:
                if target == "telegram":
                    poll = poll_of(meta)
                    send_telegram(telegram_text(body, meta), image_path, poll, meta.get("tg_spoiler", ""))
                    note = "отправлено в telegram" + (" (с опросом)" if poll else "")
                elif vk_mode() == "manual":
                    send_vk_manual(vk_text_of(body, meta), image_path, when, due)
                    note = "ВК: весь пост отправлен вам в личку Telegram"
                else:
                    try:
                        vk_post, vk_pic, vk_pic_reason = send_vk(
                            vk_text_of(body, meta), image_path, publish_ts=when.timestamp() if scheduled else None)
                        updates["vk_post"] = str(vk_post)
                        if image_path:
                            updates["vk_image"] = vk_pic
                            if vk_pic == "ok":  # картинка на месте, в личку её слать не нужно
                                updates["vk_image_dm"] = "yes"
                                meta["vk_image_dm"] = "yes"
                        if vk_pic_reason:
                            print(f"[{path.name}] ВК, картинка: {vk_pic_reason}", file=sys.stderr)
                        vk_text = True
                        note = (f"ВК: поставлено в отложку на {meta['when']}" if scheduled
                                else "ВК: опубликовано сразу") + f" (запись {vk_post}"
                        note += {"ok": ", с картинкой)", "unchecked": ", картинка прикреплена, не проверена)",
                                 "no": ", без картинки)"}[vk_pic]
                    except Exception as vk_exc:
                        if scheduled and "already scheduled" in str(vk_exc).lower():
                            # на это время в ВК уже стоит запись: проверяем, что это наш текст
                            try:
                                found = find_vk_postponed(body, when.timestamp())
                            except Exception as look_exc:
                                print(f"[{path.name}] не удалось проверить отложку ВК: {look_exc}", file=sys.stderr)
                                found = None
                                vk_exc = RuntimeError("на это время в ВК уже стоит запись, а проверить её текст не удалось: "
                                                      + str(vk_exc))
                            if found:
                                vk_post = found
                                updates["vk_post"] = str(found)
                                vk_text = True
                                note = f"ВК: такая запись уже стоит в отложке (запись {found}), текст не дублирую"
                            elif "проверить её текст" not in str(vk_exc):
                                vk_exc = RuntimeError("на это время в ВК уже стоит другая запись: " + str(vk_exc))
                        if not vk_text:
                            if not owner_ok:
                                raise vk_exc
                            # ВК запись не принял: отдаём владельцу полный пост, чтобы он ничего не потерял
                            print(f"[{path.name}] ВК не принял запись: {vk_exc}", file=sys.stderr)
                            send_vk_manual(vk_text_of(body, meta), image_path, when, due, reason=str(vk_exc))
                            updates["vk_manual"] = "yes"
                            vk_post = None
                            note = "ВК: запись не принята, полный пост отправлен вам в личку Telegram"
            except Exception as exc:  # одна ошибка не должна ронять остальные посты
                print(f"[{path.name}] ошибка отправки в {target}: {exc}", file=sys.stderr)
                continue
            done.append(target)
            sent_any = True
            updates["sent_to"] = ",".join(done)
            save_meta(path, updates)
            print(f"[{path.name}] {note}")

        # картинка для записи, которую бот поставил в ВК, уходит владельцу в личку Telegram
        dm_failed = False
        if "vk" in done and vk_text and image_path and meta.get("vk_image_dm") != "yes":
            if dry_run:
                print(f"[dry-run] {path.name}: если картинка не прикрепится, она придёт вам в личку Telegram")
            elif not owner_ok:
                print(f"[{path.name}] картинка для ВК не отправлена: не задан TELEGRAM_OWNER_ID", file=sys.stderr)
            else:
                try:
                    send_image_to_owner(image_path, owner_caption(body, when, when > now, vk_post,
                                                                  vk_pic == "unchecked", vk_pic_reason))
                    save_meta(path, {"vk_image_dm": "yes"})
                    sent_any = True
                    print(f"[{path.name}] картинка для ВК отправлена в личку")
                except Exception as exc:
                    dm_failed = True
                    print(f"[{path.name}] не удалось отправить картинку в личку: {exc}", file=sys.stderr)

        if not dry_run and due and set(targets) <= set(done) and not dm_failed:
            save_meta(path, {"status": "sent", "sent_at": now.strftime("%Y-%m-%d %H:%M")})

    if not sent_any and not dry_run:
        print("Нечего публиковать.")


def owner_caption(body, when, scheduled, vk_post, attached=False, reason=None):
    """Подпись к картинке, которую владелец получает в личку."""
    first = next((ln.strip() for ln in body.splitlines() if ln.strip()), "")
    if len(first) > 80:
        first = first[:77] + "…"
    lines = ["🖼 Картинка для поста в ВК", f"«{first}»", f"Время публикации: {when.strftime('%d.%m %H:%M')} (МСК)"]
    if attached:
        lines.append("Бот уже прикрепил эту картинку к записи, но проверить это ВК не дал. "
                     "Откройте запись и гляньте. Если картинки нет, добавьте её через «Редактировать».")
    elif scheduled:
        lines.append("Текст уже стоит в отложенных записях группы. Откройте запись, "
                     "нажмите «Редактировать», прикрепите эту картинку и сохраните.")
    else:
        lines.append("Запись уже опубликована без картинки. Откройте её, нажмите "
                     "«Редактировать» и прикрепите эту картинку.")
    if reason:
        lines.append(f"⚠️ Почему бот не прикрепил сам: {reason[:300]}")
    if vk_post:
        lines.append(f"https://vk.com/wall-{os.environ['VK_GROUP_ID']}_{vk_post}")
    else:
        lines.append("Запись ищите в отложенных записях группы на это время.")
    return "\n".join(lines)


def main():
    load_env()
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dry-run", action="store_true", help="ничего не отправлять, только показать")
    parser.add_argument("--list", action="store_true", help="показать очередь постов")
    args = parser.parse_args()
    if args.list:
        show_queue()
    else:
        run(args.dry_run)


if __name__ == "__main__":
    main()
