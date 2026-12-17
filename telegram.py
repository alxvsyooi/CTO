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


def admin_ids():
    """ID в Telegram, которые сразу получают роль администратора (переменная ADMIN_TG_IDS через запятую)."""
    raw = os.environ.get("ADMIN_TG_IDS", "")
    return {int(x) for x in raw.replace(" ", "").split(",") if x.isdigit()}


def call(method, **params):
    """Вызов метода Bot API. Возвращает result или None при ошибке."""
    if not ENABLED:
        return None
    url = f"{API_BASE}/bot{TOKEN}/{method}"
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

def check_init_data(init_data, max_age=7 * 24 * 3600):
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
         allowed_updates=["message", "callback_query"], drop_pending_updates=False)
    call("setChatMenuButton", menu_button={
        "type": "web_app", "text": "АвтоСервис", "web_app": {"url": public_url + "/"}})
    call("setMyCommands", commands=[
        {"command": "start", "description": "Открыть АвтоСервис"},
        {"command": "my", "description": "Мои записи"},
        {"command": "phone", "description": "Указать номер телефона"},
        {"command": "id", "description": "Мой Telegram ID"},
        {"command": "help", "description": "Помощь"},
    ])
    call("setMyDescription", description=(
        "Найдите СТО рядом на карте Казахстана, посмотрите свободное время и запишитесь онлайн. "
        "Владельцы СТО ведут расписание и получают записи прямо в Telegram."))
    call("setMyShortDescription", short_description="Поиск СТО и онлайн-запись в Казахстане")
    log.info("Бот @%s подключён, webhook: %s/tg/webhook", BOT["username"], public_url)


def setup_in_background(public_url):
    threading.Thread(target=setup, args=(public_url,), daemon=True).start()
