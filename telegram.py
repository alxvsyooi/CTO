"""Работа с Telegram: Bot API, проверка входа из Mini App, настройка бота.

Нужна переменная окружения BOT_TOKEN (токен от @BotFather).
Без неё сайт работает как обычно, просто без бота.
"""
import hashlib
import hmac
import json
import logging
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

log = logging.getLogger("telegram")
logging.basicConfig(level=logging.INFO)

TOKEN = os.environ.get("BOT_TOKEN", "").strip()
API_BASE = os.environ.get("TG_API_BASE", "https://api.telegram.org")  # можно подменить для тестов
ENABLED = bool(TOKEN)

# Секрет, который Telegram присылает в заголовке webhook — так мы знаем, что запрос от Telegram
WEBHOOK_SECRET = hashlib.sha256(("webhook:" + TOKEN).encode()).hexdigest()

BOT = {"username": None}  # заполняется при запуске (getMe)

# Второй бот — поддержка (переменная SUPPORT_BOT_TOKEN). Если его нет, но есть SUPPORT_BOT_USERNAME —
# кнопка «Поддержка» просто ведёт на указанного бота.
SUPPORT_TOKEN = os.environ.get("SUPPORT_BOT_TOKEN", "").strip()
SUPPORT = {"username": os.environ.get("SUPPORT_BOT_USERNAME", "").lstrip("@") or None}
SUPPORT_SECRET = hashlib.sha256(("support:" + SUPPORT_TOKEN).encode()).hexdigest()


def support_url():
    return f"https://t.me/{SUPPORT['username']}" if SUPPORT["username"] else None


def admin_ids():
    """ID в Telegram, которые сразу получают роль администратора (переменная ADMIN_TG_IDS через запятую)."""
    raw = os.environ.get("ADMIN_TG_IDS", "")
    return {int(x) for x in raw.replace(" ", "").split(",") if x.isdigit()}


def call(method, _token=None, **params):
    """Вызов метода Bot API. Возвращает result или None при ошибке. _token — другой бот (поддержка)."""
    token = _token or TOKEN
    if not token:
        return None
    url = f"{API_BASE}/bot{token}/{method}"
    data = json.dumps(params, ensure_ascii=False).encode()
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            body = json.loads(resp.read())
    except urllib.error.HTTPError as e:
        try:
            body = json.loads(e.read())
        except Exception:
            body = {"description": str(e)}
        log.warning("Telegram %s: %s", method, body.get("description"))
        return None
    except Exception as e:  # сеть, таймаут
        log.warning("Telegram %s: %s", method, e)
        return None
    return body.get("result")


def send_document(chat_id, path, caption="", filename=None):
    """Отправка файла (multipart/form-data). Возвращает сообщение или None."""
    if not TOKEN:
        return None
    boundary = "----avto" + hashlib.md5(os.urandom(8)).hexdigest()
    fields = {"chat_id": str(chat_id), "caption": caption, "parse_mode": "HTML"}
    body = b""
    for k, v in fields.items():
        body += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n").encode()
    name = filename or os.path.basename(path)
    with open(path, "rb") as f:
        body += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"document\"; filename=\"{name}\"\r\n"
                 "Content-Type: application/octet-stream\r\n\r\n").encode() + f.read() + b"\r\n"
    body += f"--{boundary}--\r\n".encode()
    req = urllib.request.Request(f"{API_BASE}/bot{TOKEN}/sendDocument", data=body,
                                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return json.loads(resp.read()).get("result")
    except urllib.error.HTTPError as e:
        try:
            log.warning("Telegram sendDocument: %s", json.loads(e.read()).get("description"))
        except Exception:
            log.warning("Telegram sendDocument: %s", e)
    except Exception as e:
        log.warning("Telegram sendDocument: %s", e)
    return None


def download_file(file_id, max_size=20 * 1024 * 1024):
    """Скачивает присланный боту файл. Возвращает байты или None."""
    info = call("getFile", file_id=file_id)
    if not info or not info.get("file_path") or (info.get("file_size") or 0) > max_size:
        return None
    try:
        with urllib.request.urlopen(f"{API_BASE}/file/bot{TOKEN}/{info['file_path']}", timeout=120) as resp:
            return resp.read(max_size + 1)[:max_size]
    except Exception as e:
        log.warning("Telegram download: %s", e)
        return None


def call_async(method, **params):
    """То же, но в фоне — чтобы не задерживать ответ пользователю."""
    if ENABLED:
        threading.Thread(target=call, args=(method,), kwargs=params, daemon=True).start()


def esc(text):
    """Экранирование для parse_mode=HTML."""
    return str(text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def send(chat_id, text, buttons=None, keyboard=None):
    """Отправить сообщение. buttons — инлайн-кнопки [[{text, ...}]], keyboard — обычная клавиатура."""
    if not chat_id:
        return
    params = {"chat_id": chat_id, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True}
    if buttons:
        params["reply_markup"] = {"inline_keyboard": buttons}
    elif keyboard:
        params["reply_markup"] = keyboard
    call_async("sendMessage", **params)


def app_button(text, url):
    """Кнопка, которая открывает Mini App."""
    return {"text": text, "web_app": {"url": url}}


# ---------- Вход из Mini App ----------

def check_init_data(init_data, max_age=24 * 3600):
    """Проверяет подпись initData из Telegram.WebApp. Возвращает данные пользователя или None.
    Алгоритм из документации Telegram: HMAC-SHA256 с ключом, полученным из токена бота."""
    if not ENABLED or not init_data:
        return None
    pairs = urllib.parse.parse_qsl(init_data, keep_blank_values=True)
    data = dict(pairs)
    received_hash = data.pop("hash", None)
    if not received_hash:
        return None
    check_string = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
    secret = hmac.new(b"WebAppData", TOKEN.encode(), hashlib.sha256).digest()
    calc_hash = hmac.new(secret, check_string.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(calc_hash, received_hash):
        return None
    try:
        if time.time() - int(data.get("auth_date", 0)) > max_age:
            return None
        user = json.loads(data.get("user", "{}"))
    except (ValueError, TypeError):
        return None
    return user if user.get("id") else None


# ---------- Настройка бота при запуске ----------

def setup(public_url):
    """Регистрирует webhook, кнопку меню и команды. Вызывается в фоне при старте сервера."""
    if not ENABLED or not public_url:
        log.info("Бот выключен: нет BOT_TOKEN или адреса сайта")
        return
    me = call("getMe")
    if not me:
        log.warning("Не удалось подключиться к боту — проверьте BOT_TOKEN")
        return
    BOT["username"] = me.get("username")
    call("setWebhook", url=public_url + "/tg/webhook", secret_token=WEBHOOK_SECRET,
         allowed_updates=["message", "callback_query", "my_chat_member"], drop_pending_updates=False)
    call("setChatMenuButton", menu_button={
        "type": "web_app", "text": "АвтоСервис", "web_app": {"url": public_url + "/"}})
    call("setMyCommands", commands=[
        {"command": "start", "description": "Главное меню"},
        {"command": "find", "description": "Найти СТО"},
        {"command": "fav", "description": "Избранные СТО"},
        {"command": "my", "description": "Мои записи"},
        {"command": "app", "description": "Открыть приложение с картой"},
        {"command": "profile", "description": "Профиль: имя, телефон, город, роль"},
        {"command": "password", "description": "Код для смены пароля на сайте"},
        {"command": "support", "description": "Связаться с поддержкой"},
        {"command": "help", "description": "Помощь"},
    ])
    call("setMyDescription", description=(
        "Найдите СТО рядом на карте Казахстана, посмотрите свободное время и запишитесь онлайн. "
        "Владельцы СТО ведут расписание и получают записи прямо в Telegram."))
    call("setMyShortDescription", short_description="Поиск СТО и онлайн-запись в Казахстане")
    log.info("Бот @%s подключён, webhook: %s/tg/webhook", BOT["username"], public_url)


def setup_support(public_url):
    """Настройка бота поддержки."""
    if not SUPPORT_TOKEN or not public_url:
        log.info("Бот поддержки выключен: нет SUPPORT_BOT_TOKEN")
        return
    me = call("getMe", _token=SUPPORT_TOKEN)
    if not me:
        log.warning("Не удалось подключиться к боту поддержки — проверьте SUPPORT_BOT_TOKEN")
        return
    SUPPORT["username"] = me.get("username")
    call("setWebhook", _token=SUPPORT_TOKEN, url=public_url + "/tg/support", secret_token=SUPPORT_SECRET,
         allowed_updates=["message", "my_chat_member"])
    call("setMyCommands", _token=SUPPORT_TOKEN, commands=[{"command": "start", "description": "Написать в поддержку"}])
    call("setMyDescription", _token=SUPPORT_TOKEN, description=(
        "Поддержка АвтоСервис KZ. Напишите вопрос — оператор ответит здесь же."))
    call("setMyShortDescription", _token=SUPPORT_TOKEN, short_description="Поддержка АвтоСервис KZ")
    log.info("Бот поддержки @%s подключён", SUPPORT["username"])


def setup_in_background(public_url):
    threading.Thread(target=setup, args=(public_url,), daemon=True).start()
    threading.Thread(target=setup_support, args=(public_url,), daemon=True).start()
