"""Текстовая версия бота: всё то же, что в мини-приложении, но кнопками и сообщениями, без карты.

Клиент: поиск СТО по городу и улице, избранное, запись, мои записи.
Владелец СТО: регистрация ИП/ТОО, добавление и изменение СТО, записи на день с подтверждением.

Функции сервера (база, проверки, уведомления) берутся из server.py через переменную S —
её заполняет server.py при запуске.
"""
import json
import re
from datetime import date, timedelta

import threading

import backup
import database
import registry
import telegram as tg

S = None  # модуль server, задаётся в server.py

# Города для добавления СТО: центр города нужен, если владелец не отправил геоточку
CITIES = {
    "Алматы": (43.2383, 76.9453), "Астана": (51.1282, 71.4304), "Шымкент": (42.3155, 69.5869),
    "Караганда": (49.8047, 73.1094), "Актобе": (50.2839, 57.1670), "Атырау": (47.1067, 51.9140),
    "Павлодар": (52.2873, 76.9674), "Усть-Каменогорск": (49.9483, 82.6279), "Костанай": (53.2144, 63.6246),
    "Тараз": (42.9000, 71.3667), "Актау": (43.6481, 51.1722), "Уральск": (51.2333, 51.3667),
    "Семей": (50.4111, 80.2275), "Кызылорда": (44.8528, 65.5092), "Петропавловск": (54.8667, 69.1500),
    "Туркестан": (43.2973, 68.2518),
}

# Нижнее меню (обычная клавиатура) для каждой роли
B_FIND, B_FREE, B_FAV, B_MY = "🔍 Найти СТО", "🟢 Свободны сейчас", "⭐ Избранное", "📋 Мои записи"
B_TODAY, B_TOMORROW, B_STATIONS, B_ADD = "📅 Записи сегодня", "📅 Завтра", "🏢 Мои СТО", "➕ Добавить СТО"
B_HELP, B_PROFILE = "❓ Помощь", "👤 Профиль"
B_ROLE = "🔁 Сменить роль"  # старая кнопка — у кого осталась клавиатура, откроется профиль
CLIENT_KB = {"keyboard": [[B_FIND, B_FREE], [B_FAV, B_MY], [B_HELP, B_PROFILE]], "resize_keyboard": True,
             "is_persistent": True, "input_field_placeholder": "Улица или название СТО"}
OWNER_KB = {"keyboard": [[B_TODAY, B_TOMORROW], [B_STATIONS, B_ADD], [B_HELP, B_PROFILE]], "resize_keyboard": True,
            "is_persistent": True}

CLIENT_COMMANDS = [
    {"command": "start", "description": "Главное меню"},
    {"command": "find", "description": "Найти СТО"},
    {"command": "fav", "description": "Избранные СТО"},
    {"command": "my", "description": "Мои записи"},
    {"command": "app", "description": "Открыть приложение с картой"},
    {"command": "profile", "description": "Профиль: имя, телефон, город, роль"},
    {"command": "password", "description": "Код для смены пароля на сайте"},
    {"command": "support", "description": "Связаться с поддержкой"},
    {"command": "help", "description": "Помощь"},
]
OWNER_COMMANDS = [
    {"command": "start", "description": "Главное меню"},
    {"command": "today", "description": "Записи на сегодня"},
    {"command": "stations", "description": "Мои СТО"},
    {"command": "add", "description": "Добавить СТО"},
    {"command": "app", "description": "Открыть кабинет в приложении"},
    {"command": "profile", "description": "Профиль: имя, телефон, город, роль"},
    {"command": "password", "description": "Код для смены пароля на сайте"},
    {"command": "support", "description": "Связаться с поддержкой"},
    {"command": "help", "description": "Помощь"},
]

DAYS = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]
PAGE = 8  # СТО на одной странице списка


# ---------- Мелкие помощники ----------

def db():
    return S.db()


def send(chat_id, text, buttons=None, keyboard=None):
    """Отправить сразу (не в фоне), чтобы сообщения шли по порядку."""
    params = {"chat_id": chat_id, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True}
    if buttons is not None:
        params["reply_markup"] = {"inline_keyboard": buttons}
    elif keyboard is not None:
        params["reply_markup"] = keyboard
    return tg.call("sendMessage", **params)


def edit(chat_id, message_id, text, buttons=None):
    """Заменить текст сообщения с кнопками (листание списков без новых сообщений)."""
    if not message_id:
        return send(chat_id, text, buttons)
    tg.call("editMessageText", chat_id=chat_id, message_id=message_id, text=text, parse_mode="HTML",
            disable_web_page_preview=True, reply_markup={"inline_keyboard": buttons or []})


def btn(text, data):
    return {"text": text, "callback_data": data}


def rows(buttons, per_row):
    return [buttons[i:i + per_row] for i in range(0, len(buttons), per_row)]


def esc(text):
    return tg.esc(text)


def price(n):
    return f"{int(n):,}".replace(",", " ") + " ₸"


def phone_text(p):
    return f"+{p[0]} {p[1:4]} {p[4:7]} {p[7:9]} {p[9:]}" if S.real_phone(p) else "—"


def day_label(d, today):
    if d == today:
        return "Сегодня " + d.strftime("%d.%m")
    if d == today + timedelta(days=1):
        return "Завтра " + d.strftime("%d.%m")
    return DAYS[d.weekday()] + " " + d.strftime("%d.%m")


def hours_text(st):
    if st["open_hour"] == 0 and st["close_hour"] == 24:
        return "круглосуточно"
    return f"{st['open_hour']:02d}:00–{st['close_hour']:02d}:00"


def status_icon(code):
    return {"free": "🟢", "busy": "🟠", "closed": "⚪"}.get(code, "")


def get_user(tg_from):
    return S.get_or_create_tg_user(tg_from)


def reload(user):
    return db().execute(f"SELECT {S.USER_COLS} FROM users WHERE id = ?", (user["id"],)).fetchone()


def is_owner(user):
    return user["role"] in ("owner", "admin")


# ---------- Состояние диалога ----------

def get_state(tg_id):
    row = db().execute("SELECT state, data FROM bot_state WHERE tg_id = ?", (tg_id,)).fetchone()
    return (row["state"], json.loads(row["data"])) if row else ("", {})


def set_state(tg_id, state, data=None):
    db().execute("INSERT OR REPLACE INTO bot_state (tg_id, state, data) VALUES (?,?,?)",
                 (tg_id, state, json.dumps(data or {}, ensure_ascii=False)))
    db().commit()


def clear_state(tg_id):
    set_state(tg_id, "", {})


CANCEL = [[btn("✖ Отмена", "x")]]


# ---------- Вход: что пришло от Telegram ----------

def handle_update(upd):
    if "my_chat_member" in upd:
        return on_chat_member(upd["my_chat_member"])
    if "message" in upd:
        msg = upd["message"]
        if msg.get("chat", {}).get("type") != "private":
            # Бот работает только в личке: из групп сразу выходим
            return tg.call("leaveChat", chat_id=msg["chat"]["id"])
        if "from" in msg:
            return on_message(msg)
    if "callback_query" in upd:
        return on_callback(upd["callback_query"])


def on_chat_member(m):
    """Бота добавили в группу или канал. Из групп выходим всегда. Канал оставляем, только если
    бота сделал администратором админ сервиса — туда будут приходить резервные копии."""
    chat = m.get("chat", {})
    new = m.get("new_chat_member", {})
    status = new.get("status")
    if chat.get("type") == "private":
        return
    if status in ("left", "kicked"):
        if str(chat.get("id")) == database.get_setting(db(), "backup_chat"):
            database.set_setting(db(), "backup_chat", None)
            S.notify_admins("⚠️ Бота убрали из канала резервных копий. Пока канал не подключён заново, "
                            "копии будут приходить администраторам в личку.")
        return
    adder = (m.get("from") or {}).get("id")
    if (chat.get("type") == "channel" and status == "administrator" and is_service_admin(adder)):
        if not new.get("can_post_messages", True):
            send(chat["id"], "Дайте боту право публиковать сообщения, чтобы он мог присылать копии.")
            return send(adder, "⚠️ У бота в канале нет права публиковать сообщения. Включите его в правах администратора.")
        old_chat = database.get_setting(db(), "backup_chat")
        database.set_setting(db(), "backup_chat", chat["id"])
        send(chat["id"], "✅ Канал подключён для резервных копий.\nКопия базы будет приходить сюда каждый день "
                         f"в 0{backup.HOUR}:00 (время Казахстана). Первая — прямо сейчас.")
        if old_chat and old_chat != str(chat["id"]):
            tg.call_async("leaveChat", chat_id=old_chat)
        send(adder, f"✅ Канал «{esc(chat.get('title') or '')}» подключён для резервных копий.")
        return backup.send_backup_async("Первая копия")
    if status in ("member", "administrator", "restricted"):
        tg.call("leaveChat", chat_id=chat["id"])


def is_service_admin(tg_id):
    if not tg_id:
        return False
    if tg_id in tg.admin_ids():
        return True
    return bool(db().execute("SELECT 1 FROM users WHERE tg_id = ? AND role = 'admin'", (tg_id,)).fetchone())


# ---------- Резервные копии (админ) ----------

def cmd_backup(chat_id, user):
    if user["role"] != "admin":
        return send(chat_id, "Команда только для администраторов.")
    has_channel = database.get_setting(db(), "backup_chat")
    send(chat_id, "💾 Делаю копию базы…" + ("" if has_channel else
         "\n\nКанал для копий не подключён, пришлю сюда. Чтобы подключить: создайте закрытый канал "
         "и добавьте туда бота администратором."))

    def run():
        where = backup.send_backup("Копия по запросу")
        tg.send(chat_id, {"channel": "✅ Копия отправлена в канал.", "admins": "✅ Копия отправлена."}
                .get(where, "❌ Не удалось отправить копию, подробности в логах."))
    threading.Thread(target=run, daemon=True).start()


RESTORE_HELP = ("♻️ <b>Восстановление базы</b>\n\nПерешлите сюда файл копии (avtoservis-….db.gz) "
                "из канала. Бот спросит подтверждение.\n\n⚠️ Все текущие данные заменятся данными из копии. "
                "Перед заменой бот сам сохранит копию текущей базы.")


def cmd_wipe(chat_id, user):
    if user["role"] != "admin":
        return send(chat_id, "Команда только для администраторов.")
    c = {t: db().execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("users", "stations", "bookings")}
    set_state(user["tg_id"], "wipe", {})
    send(chat_id, "🧹 <b>Полная очистка базы</b>\n\nБудет удалено:\n"
                  f"• пользователи: {c['users'] - 1} (останется только ваш аккаунт)\n"
                  f"• СТО: {c['stations']}\n• записи: {c['bookings']}\n"
                  "• избранное, коды, переписка поддержки\n\n"
                  "Сначала бот отправит копию текущей базы. Если копия не уйдёт — очистки не будет.",
         [[btn("🧹 Да, удалить всё", "wp:yes")], [btn("✖ Отмена", "x")]])


def do_wipe(chat_id, mid, user):
    if user["role"] != "admin":
        return "Нет доступа"
    state, _ = get_state(user["tg_id"])
    if state != "wipe":
        return "Кнопка устарела"
    clear_state(user["tg_id"])
    edit(chat_id, mid, "⏳ Сохраняю копию и очищаю…")
    uid = user["id"]

    def run():
        if not backup.send_backup("Копия перед очисткой"):
            return tg.send(chat_id, "❌ Копию отправить не удалось — очистка отменена, ничего не удалено.")
        with backup.LOCK:
            conn = database.connect()
            conn.execute("PRAGMA foreign_keys = OFF")
            for t in ("bookings", "favorites", "stations", "password_codes", "support_map",
                      "bot_state", "rate_limits"):
                conn.execute(f"DELETE FROM {t}")
            conn.execute("DELETE FROM users WHERE id != ?", (uid,))
            conn.execute("UPDATE users SET role = 'admin' WHERE id = ?", (uid,))
            conn.execute("DELETE FROM sqlite_sequence WHERE name IN ('stations', 'bookings')")
            conn.commit()
            conn.execute("VACUUM")
            conn.close()
        tg.send(chat_id, "✅ База очищена. Остался только ваш аккаунт (администратор).\n"
                         "Вернуть всё: переслать боту файл «Копия перед очисткой».")
    threading.Thread(target=run, daemon=True).start()
    return "Начато"


def on_document(chat_id, user, doc):
    if user["role"] != "admin":
        return send(chat_id, "Файлы боту присылать не нужно. Вопрос можно задать в поддержку: /support")
    name = doc.get("file_name") or ""
    if not (name.endswith(".db.gz") or name.endswith(".db")):
        return send(chat_id, "Это не файл копии. " + RESTORE_HELP)
    set_state(user["tg_id"], "restore", {"file_id": doc["file_id"], "name": name})
    send(chat_id, f"♻️ Восстановить базу из файла <b>{esc(name)}</b>?\n\n"
                  "⚠️ Все текущие пользователи, СТО и записи заменятся данными из этой копии. "
                  "Перед заменой текущая база будет сохранена.",
         [[btn("✅ Да, восстановить", "rs:yes")], [btn("✖ Отмена", "x")]])


def do_restore(chat_id, mid, user):
    if user["role"] != "admin":
        return "Нет доступа"
    state, data = get_state(user["tg_id"])
    if state != "restore" or not data.get("file_id"):
        return "Кнопка устарела"
    clear_state(user["tg_id"])
    edit(chat_id, mid, f"⏳ Восстанавливаю из {esc(data['name'])}…")

    def run():
        raw = tg.download_file(data["file_id"])
        if raw is None:
            return tg.send(chat_id, "❌ Не удалось скачать файл (Telegram отдаёт ботам файлы до 20 МБ).")
        ok, res = backup.restore(raw)
        if not ok:
            return tg.send(chat_id, f"❌ Не восстановлено: {res}. Текущая база не изменена.")
        tg.send(chat_id, f"✅ База восстановлена.\nПользователей: {res['users']}, СТО: {res['stations']}, "
                         f"записей: {res['bookings']}.\n\nЕсли что-то не так — пришлите файл "
                         "«Копия перед восстановлением» так же, он вернёт всё как было.")
    threading.Thread(target=run, daemon=True).start()
    return "Начато"


# ---------- Меню и роли ----------

def ask_role(chat_id, first=False):
    text = ("👋 Здравствуйте! Это <b>АвтоСервис KZ</b> — поиск СТО и онлайн-запись.\n\n" if first else "") + \
        "Кто вы?\n\n👤 <b>Клиент</b> — ищу СТО и записываюсь\n🔧 <b>Владелец СТО</b> — принимаю клиентов (нужен ИП или ТОО)\n\n" \
        "⚠️ Выбор делается один раз. Если ошиблись — напишите в поддержку, администратор поменяет."
    send(chat_id, text, [[btn("👤 Я клиент", "role:client")], [btn("🔧 Я владелец СТО", "role:owner")]])


def set_mode(user, mode):
    db().execute("UPDATE users SET bot_mode = ? WHERE id = ?", (mode, user["id"]))
    db().commit()
    tg.call_async("setMyCommands", commands=OWNER_COMMANDS if mode == "owner" else CLIENT_COMMANDS,
                  scope={"type": "chat", "chat_id": user["tg_id"]})


def show_menu(chat_id, user, intro=None):
    if user["bot_mode"] == "owner" and is_owner(user):
        text = intro or "🔧 <b>Меню владельца СТО</b>"
        text += ("\n\n📅 Записи — смотрите и подтверждайте записи на день\n🏢 Мои СТО — данные, часы, услуги\n"
                 "➕ Добавить СТО — новый сервис (проверяет администратор)\n\n"
                 "Новые записи будут приходить сюда сразу. Кабинет с расписанием — кнопка «АвтоСервис» внизу слева.")
        send(chat_id, text, keyboard=OWNER_KB)
    else:
        text = intro or "👤 <b>Меню клиента</b>"
        text += ("\n\n🔍 Найти СТО — в вашем городе, можно написать улицу\n🟢 Свободны сейчас — где можно заехать прямо сейчас\n"
                 "⭐ Избранное — ваши СТО\n📋 Мои записи — посмотреть и отменить\n\n"
                 "Можно просто написать улицу или название СТО. Карта — кнопка «АвтоСервис» внизу слева.")
        send(chat_id, text, keyboard=CLIENT_KB)


HELP_CLIENT = ("❓ <b>Как пользоваться</b>\n\n"
               "Есть два варианта, выбирайте удобный:\n"
               "• <b>Текстом</b> — кнопки внизу: найдите СТО по городу или напишите улицу, откройте карточку и запишитесь\n"
               "• <b>Приложение с картой</b> — кнопка «АвтоСервис» слева от поля ввода или /app\n\n"
               "⭐ Добавляйте СТО в избранное — кнопка в карточке СТО\n"
               "📋 Мои записи — там же можно отменить запись\n"
               "👤 Профиль — имя, телефон, город и смена роли (клиент / владелец СТО)\n"
               "🔐 /password — код для смены пароля на сайте\n"
               "🆘 /support — связаться с поддержкой\n"
               "/cancel — прервать текущее действие")
HELP_OWNER = ("❓ <b>Помощь для владельца</b>\n\n"
              "• 📅 <b>Записи</b> — список на день, кнопки ✅ подтвердить, ❌ отменить, 🏁 выполнено\n"
              "• 🏢 <b>Мои СТО</b> — данные сервиса, можно изменить часы, боксы, услуги, адрес, геоточку\n"
              "• ➕ <b>Добавить СТО</b> — пошагово, после проверки администратором сервис увидят клиенты\n"
              "• Новые записи приходят сообщением с кнопками «Подтвердить / Отклонить»\n"
              "• Полный кабинет с расписанием — кнопка «АвтоСервис» или /app\n\n"
              "👤 Профиль — имя, телефон, город, переключение в меню клиента\n🆘 /support — связаться с поддержкой\n"
              "/cancel — прервать текущее действие")


def send_support(chat_id):
    url = tg.support_url()
    if url:
        send(chat_id, "🆘 Остались вопросы или что-то не работает? Напишите в поддержку:",
             [[{"text": "🆘 Написать в поддержку", "url": url}]])
    else:
        send(chat_id, "🆘 Бот поддержки пока не подключён. Скоро здесь появится кнопка связи с поддержкой.")


def send_app(chat_id, user):
    owner = user["bot_mode"] == "owner" and is_owner(user)
    buttons = S.app_buttons("🗺 Открыть кабинет" if owner else "🗺 Открыть карту СТО", "owner.html" if owner else "")
    send(chat_id, "Приложение откроется прямо в Telegram:", buttons or [])


# ---------- Сообщения ----------

def on_message(msg):
    chat_id = msg["chat"]["id"]
    user = get_user(msg["from"])
    state, data = get_state(user["tg_id"])

    if "contact" in msg:
        return on_contact(msg, user, state, data)
    if "location" in msg:
        return on_location(msg, user, state, data)
    if "document" in msg:
        return on_document(chat_id, user, msg["document"])

    text = (msg.get("text") or "").strip()
    if not text:
        return
    cmd = text.split()[0].split("@")[0].lower() if text.startswith("/") else ""

    # Команды и кнопки меню работают всегда и прерывают начатое действие
    if cmd == "/start":
        clear_state(user["tg_id"])
        if not user["bot_mode"]:
            return ask_role(chat_id, first=True)
        name = esc(msg["from"].get("first_name") or "")
        return show_menu(chat_id, user, f"👋 С возвращением, {name}!\n\n" +
                         ("🔧 <b>Меню владельца СТО</b>" if user["bot_mode"] == "owner" and is_owner(user)
                          else "👤 <b>Меню клиента</b>"))
    if cmd in ("/profile",) or text in (B_PROFILE, B_ROLE):
        clear_state(user["tg_id"])
        return profile(chat_id, user)
    if cmd == "/role":
        clear_state(user["tg_id"])
        return ask_role(chat_id) if user["role"] == "admin" else role_locked(chat_id)
    if cmd == "/checkbin":
        if user["role"] != "admin":
            return send(chat_id, "Команда только для администраторов.")
        code = re.sub(r"\D", "", text[9:])
        if len(code) != 12:
            return send(chat_id, "Использование: <code>/checkbin 123456789012</code>")
        send(chat_id, "🔎 Проверяю…")
        return send(chat_id, esc(registry.lookup(code)["text"]))
    if cmd == "/backup":
        return cmd_backup(chat_id, user)
    if cmd == "/wipe":
        return cmd_wipe(chat_id, user)
    if cmd == "/restore":
        return send(chat_id, RESTORE_HELP if user["role"] == "admin" else "Команда только для администраторов.")
    if cmd == "/resetrole":
        return admin_reset_role(chat_id, user, text.split()[1:])
    if cmd == "/cancel" or text.lower() in ("отмена", "✖ отмена"):
        clear_state(user["tg_id"])
        return show_menu(chat_id, user, "Действие отменено.")
    if cmd == "/help" or text == B_HELP:
        is_o = user["bot_mode"] == "owner" and is_owner(user)
        send(chat_id, HELP_OWNER if is_o else HELP_CLIENT, keyboard=OWNER_KB if is_o else CLIENT_KB)
        return send_support(chat_id)
    if cmd == "/support":
        return send_support(chat_id)
    if cmd == "/id":
        return send(chat_id, f"Ваш Telegram ID: <code>{user['tg_id']}</code>")
    if cmd == "/app":
        return send_app(chat_id, user)
    if cmd == "/password":
        if not S.real_phone(user["phone"]):
            return ask_phone(chat_id, "Сначала поделитесь номером — по нему вы входите на сайт:")
        if S.limited(f"forgot:{user['phone']}", 3, 3600):
            return send(chat_id, "Код уже запрашивали 3 раза за час. Попробуйте позже.")
        S.hit(f"forgot:{user['phone']}", 3600)
        S.send_reset_code(user["id"])
        return send(chat_id, f"Вход на сайт: номер {phone_text(user['phone'])}. Введите код на странице входа → "
                             "«Забыли пароль?» и задайте новый пароль.", S.app_buttons("Открыть сайт", "login.html"))
    if cmd == "/phone":
        return ask_phone(chat_id, "Нажмите кнопку ниже, чтобы отправить свой номер:")

    menu = {
        "/find": find_my_city, B_FIND: find_my_city, B_FREE: free_now,
        "/fav": favorites, B_FAV: favorites, "/my": my_bookings, B_MY: my_bookings,
        "/today": lambda c, u: owner_day_all(c, u, 0), B_TODAY: lambda c, u: owner_day_all(c, u, 0),
        B_TOMORROW: lambda c, u: owner_day_all(c, u, 1),
        "/stations": owner_stations, B_STATIONS: owner_stations, "/add": add_start, B_ADD: add_start,
    }
    action = menu.get(cmd or text)
    if action:
        clear_state(user["tg_id"])
        return action(chat_id, user)
    if cmd:
        return send(chat_id, "Не знаю такую команду. /help — помощь.")

    # Ответ на вопрос бота (шаг диалога)
    if state in TEXT_STEPS:
        return TEXT_STEPS[state](chat_id, user, data, text)

    # Просто текст — ищем СТО по улице или названию
    if not user["bot_mode"]:
        return ask_role(chat_id, first=True)
    return search(chat_id, user, text)


def ask_phone(chat_id, text):
    send(chat_id, text, keyboard={
        "keyboard": [[{"text": "📱 Поделиться номером", "request_contact": True}], ["✖ Отмена"]],
        "resize_keyboard": True, "one_time_keyboard": True})


def on_contact(msg, user, state, data):
    chat_id = msg["chat"]["id"]
    c = msg["contact"]
    if c.get("user_id") != msg["from"]["id"]:
        return send(chat_id, "Пожалуйста, отправьте свой номер кнопкой «Поделиться номером».")
    phone = S.normalize_phone(c.get("phone_number"))
    if not phone:
        return send(chat_id, "Сейчас поддерживаются только номера Казахстана (+7).")
    S.save_phone(user["id"], phone, verified=True)
    db().commit()
    user = reload_tg(user)
    # Номер подтверждён Telegram: если с сайта недавно просили код, а Telegram тогда не был привязан — шлём сейчас
    if S.limited(f"forgot:{phone}", 1, 3600) and not db().execute(
            "SELECT 1 FROM password_codes WHERE user_id = ?", (user["id"],)).fetchone():
        S.send_reset_code(user["id"])
    if state == "reg_phone":
        return reg_finish(chat_id, user, data)
    if state == "bk_phone":
        return booking_confirm(chat_id, user, data)
    clear_state(user["tg_id"])
    send(chat_id, "✅ Номер сохранён.", keyboard=menu_kb(user))
    profile(chat_id, user)


def reload_tg(user):
    """После объединения аккаунтов id пользователя мог поменяться — ищем по Telegram ID."""
    return db().execute(f"SELECT {S.USER_COLS} FROM users WHERE tg_id = ?", (user["tg_id"],)).fetchone()


def on_location(msg, user, state, data):
    loc = msg["location"]
    lat, lng = loc["latitude"], loc["longitude"]
    if state == "add_loc":
        data.update(lat=lat, lng=lng)
        return add_next(msg["chat"]["id"], user, data, "add_desc")
    if state == "edit" and data.get("field") == "loc":
        return apply_edit(msg["chat"]["id"], user, data, {"lat": lat, "lng": lng})
    # Клиент прислал геоточку — покажем ближайшие СТО
    return nearest(msg["chat"]["id"], user, lat, lng)


# ---------- Нажатия на кнопки ----------

def on_callback(cq):
    data = cq.get("data") or ""
    msg = cq.get("message") or {}
    chat_id = msg.get("chat", {}).get("id") or cq["from"]["id"]
    mid = msg.get("message_id")
    user = get_user(cq["from"])
    note = None
    parts = data.split(":")
    head = parts[0]
    try:
        if head == "wp":
            note = do_wipe(chat_id, mid, user)
        elif head == "rs":
            note = do_restore(chat_id, mid, user)
        elif head == "role":
            note = choose_role(chat_id, user, parts[1])
        elif head == "pf":
            note = profile_action(chat_id, mid, user, parts[1] if len(parts) > 1 else "")
        elif head == "pfc":
            note = set_city(chat_id, mid, user, parts[1], parts[2] if len(parts) > 2 else "pf")
        elif head == "x":
            clear_state(user["tg_id"])
            edit(chat_id, mid, "Отменено.")
            show_menu(chat_id, user, "Вы в главном меню.")
        elif head == "reg":
            reg_type(chat_id, mid, user, parts[1])
        elif head == "cities":
            find_cities(chat_id, user, mid)
        elif head == "c":
            city_list(chat_id, mid, user, parts[1], int(parts[2]))
        elif head == "free":
            free_now(chat_id, user, mid, int(parts[1]))
        elif head == "s":
            station_card(chat_id, mid, user, int(parts[1]))
        elif head == "f":
            note = toggle_fav(chat_id, mid, user, int(parts[1]))
        elif head == "loc":
            send_location(chat_id, int(parts[1]))
        elif head == "b":
            note = booking_step(chat_id, mid, user, parts[1:])
        elif head == "bcar":
            st, d = get_state(user["tg_id"])
            if st == "bk_car" and d.get("last_car"):
                booking_car(chat_id, user, d, d["last_car"])
        elif head == "bok":
            note = booking_submit(chat_id, mid, user)
        elif head == "cx":
            cancel_ask(chat_id, mid, user, int(parts[1]))
        elif head == "cxy":
            note = cancel_do(chat_id, mid, user, int(parts[1]))
        elif head == "my":
            my_bookings(chat_id, user, mid)
        elif head == "st":   # кнопки в уведомлении о новой записи
            note = notif_status(chat_id, mid, user, int(parts[1]), parts[2])
        elif head == "ob":   # кнопки в списке записей на день
            note = owner_set(chat_id, mid, user, int(parts[1]), parts[2])
        elif head == "od":
            owner_day(chat_id, mid, user, int(parts[1]), date.fromisoformat(parts[2]))
        elif head == "os":
            owner_station(chat_id, mid, user, int(parts[1]))
        elif head == "ostl":
            owner_stations(chat_id, user, mid)
        elif head == "oe":
            owner_edit(chat_id, mid, user, int(parts[1]), parts[2] if len(parts) > 2 else None)
        elif head == "add":
            add_button(chat_id, mid, user, parts[1:])
        elif head == "ap":
            note = admin_approve(chat_id, mid, user, int(parts[1]))
    except (ValueError, IndexError):
        note = "Кнопка устарела"
    tg.call_async("answerCallbackQuery", callback_query_id=cq["id"], text=note or "")


def role_locked(chat_id):
    send(chat_id, "Роль выбирается один раз при первом запуске. Если выбрали не ту — напишите в поддержку, "
                  "администратор сбросит выбор, и вы сможете выбрать заново.")
    send_support(chat_id)


def choose_role(chat_id, user, role):
    # Выбрать роль сам можно только один раз (пока bot_mode пустой). Переключаться может только админ.
    if user["bot_mode"] and user["role"] != "admin":
        role_locked(chat_id)
        return "Роль уже выбрана"
    clear_state(user["tg_id"])
    if role == "client":
        set_mode(user, "client")
        user = reload(user)
        show_menu(chat_id, user, "Готово, вы — клиент 👤")
        if not user["city"]:
            ask_city(chat_id, None, "find", "🏙 Из какого вы города? Буду сразу показывать СТО в нём.")
        return None
    if is_owner(user):
        set_mode(user, "owner")
        show_menu(chat_id, reload(user), "Готово, вы — владелец СТО 🔧")
        return None
    # Ещё не зарегистрирован как организация — начинаем регистрацию
    set_state(user["tg_id"], "reg_type")
    send(chat_id, "🔧 <b>Регистрация владельца СТО</b>\n\n"
                  "Чтобы отсеять фейковые сервисы, регистрироваться могут только ИП и ТОО. "
                  "Данные проверяет администратор.\n\n<b>Шаг 1 из 4.</b> Форма организации:",
         [[btn("ТОО", "reg:too"), btn("ИП", "reg:ip")]] + CANCEL)
    return None


# ---------- Профиль ----------

def menu_kb(user):
    return OWNER_KB if user["bot_mode"] == "owner" and is_owner(user) else CLIENT_KB


def profile(chat_id, user, mid=None):
    owner_mode = user["bot_mode"] == "owner" and is_owner(user)
    role = {"client": "клиент", "owner": "владелец СТО", "admin": "администратор"}.get(user["role"], user["role"])
    # Номер под спойлером: на скриншоте он размыт, увидеть можно только нажав
    phone = f"<tg-spoiler>{phone_text(user['phone'])}</tg-spoiler>" if S.real_phone(user["phone"]) else "не указан"
    lines = ["👤 <b>Профиль</b>", "",
             f"Имя: <b>{esc(user['name'])}</b>",
             f"Телефон: {phone}",
             f"Город: <b>{esc(user['city'])}</b>" if user["city"] else "Город: не выбран",
             f"Роль: {role}"]
    if user["org_name"]:
        lines.append(f"Организация: {esc(user['org_name'])} ({user['org_type']})")
    lines += ["", f"Сейчас меню: <b>{'владельца СТО' if owner_mode else 'клиента'}</b>"]
    if S.real_phone(user["phone"]):
        lines.append("<i>Номер скрыт — нажмите на него, чтобы увидеть.</i>")
    buttons = [[btn("✏️ Имя", "pf:name"), btn("🏙 Город", "pf:city")],
               [btn("📱 Телефон", "pf:phone")]]
    if user["role"] == "admin":  # переключаться между меню может только администратор
        buttons.append([btn("👤 Меню клиента", "role:client") if owner_mode else btn("🔧 Меню владельца", "role:owner")])
        lines.append("\n<i>Админ: /resetrole телефон или ID — сбросить роль, /checkbin БИН — проверить по реестру, "
                     "/backup — копия базы сейчас, /restore — восстановление</i>")
    else:
        lines.append("<i>Сменить роль — через поддержку (/support).</i>")
    (edit(chat_id, mid, "\n".join(lines), buttons) if mid else send(chat_id, "\n".join(lines), buttons))


def profile_action(chat_id, mid, user, what):
    if what == "name":
        set_state(user["tg_id"], "pf_name")
        send(chat_id, "Как вас зовут? Это имя увидит СТО при записи.", CANCEL)
    elif what == "city":
        ask_city(chat_id, mid, "pf")
    elif what == "phone":
        set_state(user["tg_id"], "pf_phone")
        ask_phone(chat_id, "Нажмите «📱 Поделиться номером» — так номер подтверждается Telegram. Или напишите номер.")
    else:
        profile(chat_id, user, mid)
    return None


def pf_name(chat_id, user, data, text):
    name = " ".join(text.split())[:50]
    if len(name) < 2:
        return send(chat_id, "❗ Слишком короткое имя", CANCEL)
    db().execute("UPDATE users SET name = ? WHERE id = ?", (name, user["id"]))
    db().commit()
    clear_state(user["tg_id"])
    profile(chat_id, reload(user))


def pf_phone_text(chat_id, user, data, text):
    phone = S.normalize_phone(text)
    if not phone:
        return send(chat_id, "❗ Номер в формате +7 7XX XXX XX XX или кнопка «Поделиться номером».")
    if S.save_phone(user["id"], phone, verified=False) is None:
        return send(chat_id, "❗ Этот номер уже привязан к другому аккаунту. Отправьте его кнопкой «Поделиться номером».")
    db().commit()
    clear_state(user["tg_id"])
    user = reload_tg(user)
    send(chat_id, "✅ Номер сохранён.", keyboard=menu_kb(user))
    profile(chat_id, user)


def admin_reset_role(chat_id, user, args):
    """/resetrole 77011234567 или /resetrole 123456789 — пользователь снова выберет роль на /start."""
    if user["role"] != "admin":
        return send(chat_id, "Команда только для администраторов.")
    if not args:
        return send(chat_id, "Использование: <code>/resetrole 77011234567</code> или <code>/resetrole ID</code> "
                             "(ID есть в обращении в поддержку).")
    key = args[0]
    phone = S.normalize_phone(key)
    target = None
    if phone:
        target = db().execute("SELECT id FROM users WHERE phone = ?", (phone,)).fetchone()
    if not target and key.isdigit():
        target = db().execute("SELECT id FROM users WHERE tg_id = ?", (int(key),)).fetchone()
    if not target:
        return send(chat_id, "Пользователь не найден.")
    ok, text = S.reset_role(target["id"])
    send(chat_id, ("✅ " if ok else "❗ ") + text)


# ---------- Регистрация владельца ----------

def reg_type(chat_id, mid, user, kind):
    org_type = "ИП" if kind == "ip" else "ТОО"
    set_state(user["tg_id"], "reg_bin", {"type": org_type})
    word = "ИИН" if org_type == "ИП" else "БИН"
    edit(chat_id, mid, f"🔧 Регистрация: <b>{org_type}</b>\n\n<b>Шаг 2 из 4.</b> Введите {word} — 12 цифр.", CANCEL)


def reg_bin(chat_id, user, data, text):
    code = re.sub(r"\D", "", text)
    word = "ИИН" if data["type"] == "ИП" else "БИН"
    if not S.valid_bin(code):
        return send(chat_id, f"❗ Неверный {word}: нужно 12 цифр с правильной контрольной цифрой. Попробуйте ещё раз.",
                    CANCEL)
    if data["type"] == "ТОО" and code[4] not in "456":
        return send(chat_id, "❗ Это не БИН юридического лица. Если вы ИП — нажмите /cancel, затем /start и выберите «ИП».", CANCEL)
    if db().execute("SELECT 1 FROM users WHERE bin = ?", (code,)).fetchone():
        return send(chat_id, f"❗ Организация с таким {word} уже зарегистрирована.", CANCEL)
    data["bin"] = code
    send(chat_id, "🔎 Проверяю в госреестре…")
    check = registry.lookup(code)
    data["check"] = check
    if check["status"] in ("ok", "other") and check.get("name"):
        # Название берём из реестра — так меньше ошибок и подделок
        data["name"] = check["name"][:120]
        send(chat_id, f"Нашёл в госреестре: <b>{esc(check['name'])}</b>")
        if S.real_phone(user["phone"]):
            return reg_finish(chat_id, user, data)
        set_state(user["tg_id"], "reg_phone", data)
        return ask_phone(chat_id, "<b>Шаг 4 из 4.</b> Номер телефона для связи. Нажмите кнопку ниже или напишите номер.")
    set_state(user["tg_id"], "reg_name", data)
    example = "ИП Иванов" if data["type"] == "ИП" else "ТОО «Мотор-Сервис»"
    send(chat_id, f"<b>Шаг 3 из 4.</b> Название организации, например: {example}", CANCEL)


def reg_name(chat_id, user, data, text):
    parsed, err = S.parse_org({"type": data["type"], "bin": data["bin"], "name": text})
    if err:
        return send(chat_id, "❗ " + err, CANCEL)
    data["name"] = parsed[2]
    if S.real_phone(user["phone"]):
        return reg_finish(chat_id, user, data)
    set_state(user["tg_id"], "reg_phone", data)
    ask_phone(chat_id, "<b>Шаг 4 из 4.</b> Номер телефона для связи. Нажмите кнопку ниже или напишите номер.")


def reg_phone_text(chat_id, user, data, text):
    phone = S.normalize_phone(text)
    if not phone:
        return send(chat_id, "❗ Номер в формате +7 7XX XXX XX XX или кнопка «Поделиться номером».")
    if S.save_phone(user["id"], phone, verified=False) is None:
        return send(chat_id, "❗ Этот номер уже привязан к другому аккаунту. Отправьте его кнопкой «Поделиться номером».")
    db().commit()
    reg_finish(chat_id, reload_tg(user), data)


def reg_finish(chat_id, user, data):
    parsed, err = S.parse_org({"type": data["type"], "bin": data["bin"], "name": data["name"]})
    if err:
        clear_state(user["tg_id"])
        return send(chat_id, "❗ " + err + "\nНачните заново: 👤 Профиль")
    db().execute("UPDATE users SET role = CASE WHEN role = 'admin' THEN 'admin' ELSE 'owner' END, "
                 "org_type = ?, bin = ?, org_name = ? WHERE id = ?", (*parsed, user["id"]))
    S.save_org_check(user["id"], data.get("check") or registry.lookup(parsed[1]))
    S.notify_new_owner(user["id"])
    clear_state(user["tg_id"])
    set_mode(user, "owner")
    user = reload(user)
    show_menu(chat_id, user, f"✅ <b>{esc(parsed[2])}</b> зарегистрировано!")
    send(chat_id, "Теперь добавьте своё СТО — это займёт пару минут.", [[btn("➕ Добавить СТО", "add:start")]])


# ---------- Клиент: поиск ----------

def approved_stations():
    return db().execute("SELECT * FROM stations WHERE approved = 1 ORDER BY city, address").fetchall()


def city_names():
    """Города для выбора: сначала те, где есть СТО (по количеству), потом остальные крупные."""
    with_st = [r["city"] for r in db().execute("SELECT city, COUNT(*) AS n FROM stations WHERE approved = 1 "
                                                 "GROUP BY city ORDER BY n DESC, city")]
    return with_st + [c for c in CITIES if c not in with_st]


def ask_city(chat_id, mid, then, text="🏙 Выберите ваш город — сохраню его в профиле:"):
    """then — что показать после выбора: find (список СТО), free (свободные сейчас), pf (профиль)."""
    buttons = rows([btn(c, f"pfc:{c}:{then}") for c in city_names()], 2)
    (edit(chat_id, mid, text, buttons) if mid else send(chat_id, text, buttons))


def set_city(chat_id, mid, user, city, then):
    db().execute("UPDATE users SET city = ? WHERE id = ?", (city, user["id"]))
    db().commit()
    user = reload(user)
    if then == "free":
        free_now(chat_id, user, mid)
    elif then == "find":
        city_list(chat_id, mid, user, city, 0)
    else:
        profile(chat_id, user, mid)
    return f"Город: {city}"


def find_my_city(chat_id, user, mid=None):
    """«Найти СТО»: сразу город из профиля, иначе сначала спросим город."""
    if not user["city"]:
        return ask_city(chat_id, mid, "find")
    city_list(chat_id, mid, user, user["city"], 0)


def find_cities(chat_id, user, mid=None):
    cities = db().execute("SELECT city, COUNT(*) AS n FROM stations WHERE approved = 1 "
                          "GROUP BY city ORDER BY n DESC, city").fetchall()
    if not cities:
        return edit(chat_id, mid, "Пока нет ни одного СТО.") if mid else send(chat_id, "Пока нет ни одного СТО.")
    buttons = rows([btn(f"{r['city']} · {r['n']}", f"c:{r['city']}:0") for r in cities], 2)
    text = "🏙 <b>Выберите город</b>\n\nИли просто напишите улицу или название СТО, например: <i>Абая</i>"
    (edit(chat_id, mid, text, buttons) if mid else send(chat_id, text, buttons))


def station_line(st, n):
    status = S.station_status(st)
    return (f"<b>{n}. {esc(st['name'])}</b>\n📍 {esc(st['city'])}, {esc(st['address'])}\n"
            f"{status_icon(status['code'])} {esc(status['text'])} · 🕘 {hours_text(st)}")


def list_message(title, stations, page, page_cb, back=None):
    """Список СТО с кнопками-номерами и листанием."""
    total = len(stations)
    chunk = stations[page * PAGE:(page + 1) * PAGE]
    lines = [station_line(st, page * PAGE + i + 1) for i, st in enumerate(chunk)]
    text = f"{title}\n\n" + "\n\n".join(lines)
    nums = [btn(f"{page * PAGE + i + 1}. {st['name'][:24]}", f"s:{st['id']}") for i, st in enumerate(chunk)]
    buttons = rows(nums, 2)
    nav = []
    if page > 0:
        nav.append(btn("◀ Назад", page_cb(page - 1)))
    if (page + 1) * PAGE < total:
        nav.append(btn("Ещё ▶", page_cb(page + 1)))
    if nav:
        buttons.append(nav)
    if back:
        buttons.append([back])
    return text, buttons


def city_list(chat_id, mid, user, city, page):
    stations = [s for s in approved_stations() if s["city"] == city]
    other = btn("🏙 Другой город", "cities")
    if not stations:
        text = f"🏙 <b>{esc(city)}</b>\n\nВ этом городе пока нет СТО. Посмотрите соседние города:"
        return edit(chat_id, mid, text, [[other]]) if mid else send(chat_id, text, [[other]])
    text, buttons = list_message(
        f"🏙 <b>{esc(city)}</b> — СТО: {len(stations)}\n<i>Можно написать улицу, чтобы найти ближайшие</i>",
        stations, page, lambda p: f"c:{city}:{p}", other)
    edit(chat_id, mid, text, buttons) if mid else send(chat_id, text, buttons)


def free_now(chat_id, user, mid=None, page=0):
    city = user["city"]
    if not city:
        return ask_city(chat_id, mid, "free", "🏙 В каком городе искать? Сохраню его в профиле:")
    stations = [s for s in approved_stations() if s["city"] == city and S.station_status(s)["code"] == "free"]
    change = btn("🏙 Сменить город", "pf:city")
    if not stations:
        text = (f"🟢 <b>{esc(city)}</b>: сейчас свободных СТО нет.\n\n"
                "Можно записаться на удобное время — откройте список СТО.")
        buttons = [[btn("🔍 Все СТО города", f"c:{city}:0")], [change]]
    else:
        text, buttons = list_message(f"🟢 <b>Свободны прямо сейчас — {esc(city)}</b>: {len(stations)}", stations, page,
                                     lambda p: f"free:{p}", change)
    (edit(chat_id, mid, text, buttons) if mid else send(chat_id, text, buttons))


def search(chat_id, user, query):
    q = query.lower().replace("ё", "е")
    words = [w for w in re.split(r"[\s,.]+", q) if len(w) > 1]
    found = [s for s in approved_stations()
             if all(w in f"{s['name']} {s['address']} {s['city']} {s['services']}".lower().replace("ё", "е")
                    for w in words)]
    # Сначала СТО из своего города
    found.sort(key=lambda s: s["city"] != user["city"])
    if not words or not found:
        return send(chat_id, f"По запросу «{esc(query)}» ничего не нашлось. Попробуйте другую улицу или выберите город:",
                    [[btn("🏙 Выбрать город", "cities")]])
    text, buttons = list_message(f"🔍 Найдено по «{esc(query)}»: {len(found)}", found[:PAGE * 3], 0, lambda p: "cities")
    send(chat_id, text, buttons)


def nearest(chat_id, user, lat, lng):
    def dist(s):
        return (s["lat"] - lat) ** 2 + ((s["lng"] - lng) * 0.7) ** 2  # грубо, для сортировки хватает
    stations = sorted(approved_stations(), key=dist)[:PAGE]
    if not stations:
        return send(chat_id, "Пока нет ни одного СТО.")
    text, buttons = list_message("📍 <b>Ближайшие к вам СТО</b>", stations, 0, lambda p: "cities")
    send(chat_id, text, buttons)


def is_fav(user, sid):
    return bool(db().execute("SELECT 1 FROM favorites WHERE user_id = ? AND station_id = ?",
                             (user["id"], sid)).fetchone())


def station_card(chat_id, mid, user, sid):
    st = db().execute("SELECT * FROM stations WHERE id = ? AND approved = 1", (sid,)).fetchone()
    if not st:
        return edit(chat_id, mid, "СТО не найдено или скрыто.")
    status = S.station_status(st)
    services = "\n".join(f"• {esc(x['name'])} — от {price(x['price'])}" for x in json.loads(st["services"]))
    text = (f"🔧 <b>{esc(st['name'])}</b>\n\n"
            f"📍 {esc(st['city'])}, {esc(st['address'])}\n"
            f"🕘 {hours_text(st)} · боксов: {st['boxes']}\n"
            f"📞 {esc(st['phone'])}\n"
            f"{status_icon(status['code'])} {esc(status['text'])}\n"
            + (f"\n{esc(st['description'])}\n" if st["description"] else "")
            + f"\n<b>Услуги:</b>\n{services}")
    fav = is_fav(user, sid)
    buttons = [[btn("📅 Записаться", f"b:{sid}")],
               [btn("★ Убрать из избранного" if fav else "⭐ В избранное", f"f:{sid}"),
                btn("📍 Как добраться", f"loc:{sid}")],
               [btn("« К списку", f"c:{st['city']}:0")]]
    edit(chat_id, mid, text, buttons)


def toggle_fav(chat_id, mid, user, sid):
    if is_fav(user, sid):
        db().execute("DELETE FROM favorites WHERE user_id = ? AND station_id = ?", (user["id"], sid))
        note = "Убрано из избранного"
    else:
        db().execute("INSERT OR IGNORE INTO favorites (user_id, station_id) VALUES (?, ?)", (user["id"], sid))
        note = "⭐ Добавлено в избранное"
    db().commit()
    station_card(chat_id, mid, user, sid)
    return note


def favorites(chat_id, user, mid=None):
    stations = db().execute("""SELECT s.* FROM favorites f JOIN stations s ON s.id = f.station_id
                               WHERE f.user_id = ? AND s.approved = 1 ORDER BY s.city, s.name""",
                            (user["id"],)).fetchall()
    if not stations:
        return send(chat_id, "⭐ В избранном пока пусто.\n\nОткройте карточку СТО и нажмите «⭐ В избранное».",
                    [[btn("🔍 Найти СТО", "cities")]])
    text, buttons = list_message(f"⭐ <b>Избранные СТО</b>: {len(stations)}", list(stations), 0, lambda p: "cities")
    send(chat_id, text, buttons)


def send_location(chat_id, sid):
    st = db().execute("SELECT * FROM stations WHERE id = ?", (sid,)).fetchone()
    if st:
        tg.call("sendVenue", chat_id=chat_id, latitude=st["lat"], longitude=st["lng"],
                title=st["name"], address=f"{st['city']}, {st['address']}")


# ---------- Клиент: запись ----------

def booking_step(chat_id, mid, user, p):
    """b:sid → услуга; b:sid:i → дата; b:sid:i:дата → время; b:sid:i:дата:час → автомобиль."""
    sid = int(p[0])
    st = db().execute("SELECT * FROM stations WHERE id = ? AND approved = 1", (sid,)).fetchone()
    if not st:
        return "СТО не найдено"
    services = json.loads(st["services"])
    head = f"📅 <b>Запись в {esc(st['name'])}</b>\n📍 {esc(st['address'])}\n\n"
    if len(p) == 1:
        buttons = [[btn(f"{x['name']} — от {price(x['price'])}", f"b:{sid}:{i}")] for i, x in enumerate(services)]
        return edit(chat_id, mid, head + "<b>1.</b> Выберите услугу:", buttons + [[btn("« Назад", f"s:{sid}")]])
    si = int(p[1])
    service = services[si]["name"]
    head += f"🔧 {esc(service)}\n"
    today = S.now_kz().date()
    if len(p) == 2:
        days = []
        for i in range(14):
            d = today + timedelta(days=i)
            if free_hours(st, d):
                days.append(btn(day_label(d, today), f"b:{sid}:{si}:{d.isoformat()}"))
        if not days:
            return edit(chat_id, mid, head + "\nНа ближайшие 2 недели мест нет 😔", [[btn("« Назад", f"s:{sid}")]])
        return edit(chat_id, mid, head + "\n<b>2.</b> Выберите день:", rows(days, 3) + [[btn("« Назад", f"b:{sid}")]])
    day = date.fromisoformat(p[2])
    head += f"📅 {day_label(day, today)}\n"
    if len(p) == 3:
        hours = free_hours(st, day)
        if not hours:
            return edit(chat_id, mid, head + "\nНа этот день мест нет.", [[btn("« Другой день", f"b:{sid}:{si}")]])
        buttons = rows([btn(f"{h:02d}:00", f"b:{sid}:{si}:{day.isoformat()}:{h}") for h in hours], 4)
        return edit(chat_id, mid, head + "\n<b>3.</b> Выберите время:", buttons + [[btn("« Другой день", f"b:{sid}:{si}")]])
    hour = int(p[3])
    last = db().execute("SELECT car FROM bookings WHERE user_id = ? AND car != '' ORDER BY id DESC LIMIT 1",
                        (user["id"],)).fetchone()
    data = {"station_id": sid, "service": service, "date": day.isoformat(), "hour": hour,
            "last_car": last["car"] if last else None, "mid": mid}
    set_state(user["tg_id"], "bk_car", data)
    buttons = ([[btn(f"🚗 {last['car']}", "bcar")]] if last else []) + CANCEL
    edit(chat_id, mid, head + f"🕘 {hour:02d}:00\n\n<b>4.</b> Напишите марку, модель и год автомобиля "
                              "(например, Toyota Camry 2018):", buttons)


def free_hours(st, day):
    now = S.now_kz()
    return [h for h in S.work_hours(st)
            if not (day < now.date() or (day == now.date() and h <= now.hour))
            and S.taken_count(st["id"], day.isoformat(), h) < st["boxes"]]


def booking_car(chat_id, user, data, text):
    data["car"] = text[:100]
    if not S.real_phone(user["phone"]):
        set_state(user["tg_id"], "bk_phone", data)
        return ask_phone(chat_id, "<b>5.</b> Номер телефона, чтобы СТО могло с вами связаться. "
                                  "Нажмите кнопку или напишите номер:")
    booking_confirm(chat_id, user, data)


def booking_phone_text(chat_id, user, data, text):
    phone = S.normalize_phone(text)
    if not phone:
        return send(chat_id, "❗ Номер в формате +7 7XX XXX XX XX или кнопка «Поделиться номером».")
    if S.save_phone(user["id"], phone, verified=False) is None:
        return send(chat_id, "❗ Этот номер уже привязан к другому аккаунту. Отправьте его кнопкой «Поделиться номером».")
    db().commit()
    booking_confirm(chat_id, reload_tg(user), data)


def booking_confirm(chat_id, user, data):
    set_state(user["tg_id"], "bk_confirm", data)
    st = db().execute("SELECT name, address FROM stations WHERE id = ?", (data["station_id"],)).fetchone()
    day = date.fromisoformat(data["date"])
    text = (f"Проверьте запись:\n\n🔧 <b>{esc(st['name'])}</b>\n📍 {esc(st['address'])}\n"
            f"🛠 {esc(data['service'])}\n📅 {day_label(day, S.now_kz().date())} в {data['hour']:02d}:00\n"
            f"🚗 {esc(data['car'])}\n📞 {phone_text(user['phone'])}")
    if data.get("mid"):  # убираем кнопки у старого сообщения с выбором времени
        tg.call_async("editMessageReplyMarkup", chat_id=chat_id, message_id=data["mid"],
                      reply_markup={"inline_keyboard": []})
    # вернём нижнее меню (после кнопки «Поделиться номером») и покажем итог
    send(chat_id, "Почти готово 👇", keyboard=CLIENT_KB)
    send(chat_id, text, [[btn("✅ Записаться", "bok")], [btn("✖ Отмена", "x")]])


def booking_submit(chat_id, mid, user):
    state, data = get_state(user["tg_id"])
    if state != "bk_confirm":
        return "Запись уже отправлена или отменена"
    bid, err = S.make_booking(user, data)
    if err:
        sid = data["station_id"]
        edit(chat_id, mid, f"❗ {esc(err)}", [[btn("🕘 Выбрать другое время", f"b:{sid}")]])
        clear_state(user["tg_id"])
        return err
    clear_state(user["tg_id"])
    edit(chat_id, mid, "✅ Запись отправлена в СТО. Как только её подтвердят — напишу.",
         [[btn("📋 Мои записи", "my")]])
    return "Готово!"


# ---------- Клиент: мои записи ----------

def my_bookings(chat_id, user, mid=None):
    items = db().execute(
        f"""SELECT b.*, s.name AS station_name, s.address, s.city, s.phone AS station_phone
            FROM bookings b JOIN stations s ON s.id = b.station_id
            WHERE b.user_id = ? AND b.status IN {S.ACTIVE} AND b.date >= ?
            ORDER BY b.date, b.hour LIMIT 15""",
        (user["id"], S.now_kz().date().isoformat())).fetchall()
    if not items:
        text, buttons = "📋 Предстоящих записей нет.", [[btn("🔍 Найти СТО", "cities")]]
    else:
        today = S.now_kz().date()
        parts, buttons = [], []
        for b in items:
            d = date.fromisoformat(b["date"])
            mark = "✅ подтверждена" if b["status"] == "confirmed" else "⏳ ждёт подтверждения"
            parts.append(f"<b>{day_label(d, today)}, {b['hour']:02d}:00</b> — {esc(b['station_name'])}\n"
                         f"📍 {esc(b['city'])}, {esc(b['address'])} · 📞 {esc(b['station_phone'])}\n"
                         f"🛠 {esc(b['service'])} · 🚗 {esc(b['car'])}\n{mark}")
            buttons.append([btn(f"✖ Отменить {d.strftime('%d.%m')} {b['hour']:02d}:00", f"cx:{b['id']}")])
        text = "📋 <b>Ваши записи</b>\n\n" + "\n\n".join(parts)
    (edit(chat_id, mid, text, buttons) if mid else send(chat_id, text, buttons))


def cancel_ask(chat_id, mid, user, bid):
    edit(chat_id, mid, "Точно отменить запись?", [[btn("Да, отменить", f"cxy:{bid}"), btn("Нет", "my")]])


def cancel_do(chat_id, mid, user, bid):
    cur = db().execute(f"UPDATE bookings SET status='cancelled' WHERE id=? AND user_id=? AND status IN {S.ACTIVE}",
                       (bid, user["id"]))
    db().commit()
    if cur.rowcount:
        S.notify_cancel_by_client(bid)
    my_bookings(chat_id, user, mid)
    return "Запись отменена" if cur.rowcount else "Запись уже неактивна"


# ---------- Владелец: записи ----------

def need_owner(chat_id, user):
    if is_owner(user):
        return False
    send(chat_id, "Это раздел для владельцев СТО. Зарегистрируйте ИП или ТОО:",
         [[btn("🔧 Я владелец СТО", "role:owner")]])
    return True


def my_station_rows(user):
    return db().execute("SELECT * FROM stations WHERE owner_id = ? ORDER BY id", (user["id"],)).fetchall()


def owner_day_all(chat_id, user, shift):
    if need_owner(chat_id, user):
        return
    stations = my_station_rows(user)
    if not stations:
        return send(chat_id, "У вас пока нет СТО.", [[btn("➕ Добавить СТО", "add:start")]])
    day = S.now_kz().date() + timedelta(days=shift)
    for st in stations:
        text, buttons = owner_day_view(st, day)
        send(chat_id, text, buttons)


def owner_day_view(st, day):
    items = db().execute(
        """SELECT b.*, u.name AS client_name, u.phone AS client_phone, u.tg_username AS client_tg
           FROM bookings b LEFT JOIN users u ON u.id = b.user_id
           WHERE b.station_id = ? AND b.date = ? AND b.status != 'cancelled' ORDER BY b.hour, b.id""",
        (st["id"], day.isoformat())).fetchall()
    today = S.now_kz().date()
    title = f"📅 <b>{esc(st['name'])}</b> — {day_label(day, today)}"
    if not st["approved"]:
        title += "\n⏳ СТО ещё на проверке у администратора"
    icons = {"new": "⏳", "confirmed": "✅", "done": "🏁"}
    lines, buttons = [], []
    for b in items:
        who = esc(b["client_name"]) if b["user_id"] else "без записи"
        if b["user_id"] and S.real_phone(b["client_phone"]):
            who += f", {phone_text(b['client_phone'])}"
        if b["client_tg"]:
            who += f", @{esc(b['client_tg'])}"
        lines.append(f"{icons.get(b['status'], '')} <b>{b['hour']:02d}:00</b> {esc(b['service'])}"
                     + (f" · 🚗 {esc(b['car'])}" if b["car"] else "") + f"\n     👤 {who}"
                     + (f"\n     💬 {esc(b['note'])}" if b["note"] else ""))
        t = f"{b['hour']:02d}:00"
        if b["status"] == "new":
            buttons.append([btn(f"✅ {t} подтвердить", f"ob:{b['id']}:confirmed"), btn("❌", f"ob:{b['id']}:cancelled")])
        elif b["status"] == "confirmed":
            buttons.append([btn(f"🏁 {t} выполнено", f"ob:{b['id']}:done"), btn("❌", f"ob:{b['id']}:cancelled")])
    body = "\n".join(lines) if lines else "Записей нет."
    free = sum(1 for h in S.work_hours(st) if S.taken_count(st["id"], day.isoformat(), h) < st["boxes"])
    text = f"{title}\n\n{body}\n\nСвободных часов: {free}"
    prev_d, next_d = day - timedelta(days=1), day + timedelta(days=1)
    buttons.append([btn("◀ " + prev_d.strftime("%d.%m"), f"od:{st['id']}:{prev_d.isoformat()}"),
                    btn("🔄", f"od:{st['id']}:{day.isoformat()}"),
                    btn(next_d.strftime("%d.%m") + " ▶", f"od:{st['id']}:{next_d.isoformat()}")])
    return text, buttons


def owned(user, sid):
    st = db().execute("SELECT * FROM stations WHERE id = ?", (sid,)).fetchone()
    return st if st and (st["owner_id"] == user["id"] or user["role"] == "admin") else None


def owner_day(chat_id, mid, user, sid, day):
    st = owned(user, sid)
    if st:
        edit(chat_id, mid, *owner_day_view(st, day))


def change_status(user, bid, status):
    b = db().execute("SELECT * FROM bookings WHERE id = ?", (bid,)).fetchone()
    if not b or not owned(user, b["station_id"]):
        return None, "Нет доступа"
    if b["status"] in ("cancelled", "done"):
        return b, f"Запись уже {S.STATUS_TEXT[b['status']]}"
    db().execute("UPDATE bookings SET status = ? WHERE id = ?", (status, bid))
    db().commit()
    S.notify_status(bid)
    return b, None


def owner_set(chat_id, mid, user, bid, status):
    if status not in ("confirmed", "cancelled", "done"):
        return "Неизвестная команда"
    b, err = change_status(user, bid, status)
    if b:
        owner_day(chat_id, mid, user, b["station_id"], date.fromisoformat(b["date"]))
    return err or {"confirmed": "Подтверждено", "cancelled": "Отменено", "done": "Выполнено"}[status]


def notif_status(chat_id, mid, user, bid, status):
    """Кнопки «Подтвердить / Отклонить» в уведомлении о новой записи."""
    if status not in ("confirmed", "cancelled"):
        return "Неизвестная команда"
    b, err = change_status(user, bid, status)
    if err:
        return err
    mark = "✅ Подтверждено" if status == "confirmed" else "❌ Отклонено"
    edit(chat_id, mid, S.booking_text(S.booking_full(bid), True) + f"\n\n<b>{mark}</b>",
         S.app_buttons("Открыть расписание", "owner.html") or [])
    return "Готово"


# ---------- Владелец: мои СТО ----------

def owner_stations(chat_id, user, mid=None):
    if need_owner(chat_id, user):
        return
    stations = my_station_rows(user)
    if not stations:
        return send(chat_id, "У вас пока нет СТО.", [[btn("➕ Добавить СТО", "add:start")]])
    lines = [f"{'✅' if s['approved'] else '⏳'} <b>{esc(s['name'])}</b> — {esc(s['city'])}, {esc(s['address'])}"
             for s in stations]
    text = "🏢 <b>Ваши СТО</b>\n\n" + "\n".join(lines) + "\n\n✅ опубликовано · ⏳ на проверке"
    buttons = [[btn(s["name"][:40], f"os:{s['id']}")] for s in stations] + [[btn("➕ Добавить СТО", "add:start")]]
    (edit(chat_id, mid, text, buttons) if mid else send(chat_id, text, buttons))


def owner_station(chat_id, mid, user, sid):
    st = owned(user, sid)
    if not st:
        return
    services = "\n".join(f"• {esc(x['name'])} — {price(x['price'])}" for x in json.loads(st["services"]))
    text = (f"🏢 <b>{esc(st['name'])}</b> {'✅ опубликовано' if st['approved'] else '⏳ на проверке'}\n\n"
            f"📍 {esc(st['city'])}, {esc(st['address'])}\n📞 {esc(st['phone'])}\n"
            f"🕘 {hours_text(st)} · боксов: {st['boxes']}\n"
            + (f"📝 {esc(st['description'])}\n" if st["description"] else "")
            + f"\n<b>Услуги:</b>\n{services}")
    today = S.now_kz().date().isoformat()
    buttons = [[btn("📅 Записи на сегодня", f"od:{sid}:{today}")],
               [btn("✏️ Изменить", f"oe:{sid}")],
               [btn("« Мои СТО", "ostl")]]
    edit(chat_id, mid, text, buttons)


EDIT_FIELDS = {
    "name": ("Название", "Новое название СТО:"),
    "address": ("Адрес", "Новый адрес (улица, дом):"),
    "city": ("Город", "Город:"),
    "phone": ("Телефон", "Телефон СТО:"),
    "hours": ("Часы работы", "Часы работы, например <code>9-20</code> или <code>круглосуточно</code>:"),
    "boxes": ("Боксы", "Сколько машин можно принять одновременно (число боксов)?"),
    "services": ("Услуги", "Услуги с ценами, каждая с новой строки:\n<code>Замена масла — 5000\nДиагностика — 8000</code>\n"
                           "Список заменит текущий."),
    "description": ("Описание", "Короткое описание сервиса:"),
    "loc": ("Геоточка", "Отправьте геоточку: 📎 → Геопозиция → выберите место СТО на карте."),
}


def owner_edit(chat_id, mid, user, sid, field):
    if not owned(user, sid):
        return
    if not field:
        buttons = rows([btn(v[0], f"oe:{sid}:{k}") for k, v in EDIT_FIELDS.items()], 3)
        return edit(chat_id, mid, "✏️ Что изменить?", buttons + [[btn("« Назад", f"os:{sid}")]])
    set_state(user["tg_id"], "edit", {"sid": sid, "field": field})
    send(chat_id, EDIT_FIELDS[field][1], CANCEL)


def edit_text(chat_id, user, data, text):
    field = data["field"]
    if field == "hours":
        hours = parse_hours(text)
        if not hours:
            return send(chat_id, "❗ Не понял часы. Пример: <code>9-20</code> или <code>круглосуточно</code>", CANCEL)
        return apply_edit(chat_id, user, data, {"open_hour": hours[0], "close_hour": hours[1]})
    if field == "services":
        services = parse_services(text)
        if not services:
            return send(chat_id, "❗ Не нашёл ни одной услуги. Пример: <code>Замена масла — 5000</code>", CANCEL)
        return apply_edit(chat_id, user, data, {"services": services})
    if field == "loc":
        return send(chat_id, "Нужна именно геоточка: 📎 → Геопозиция.", CANCEL)
    if field == "boxes":
        return apply_edit(chat_id, user, data, {"boxes": re.sub(r"\D", "", text) or 0})
    apply_edit(chat_id, user, data, {field: text})


def apply_edit(chat_id, user, data, changes):
    st = owned(user, data["sid"])
    if not st:
        return clear_state(user["tg_id"])
    form = {k: st[k] for k in ("name", "city", "address", "phone", "description", "lat", "lng",
                               "open_hour", "close_hour", "boxes")}
    form["services"] = json.loads(st["services"])
    form.update(changes)
    f, err = S.parse_station_form(form)
    if err:
        return send(chat_id, "❗ " + err, CANCEL)
    S.update_station(st["id"], f)
    clear_state(user["tg_id"])
    send(chat_id, "✅ Сохранено.", keyboard=OWNER_KB)
    owner_station(chat_id, None, user, st["id"])


def parse_hours(text):
    t = text.lower()
    if "кругл" in t or t.strip() in ("24", "24/7", "0-24"):
        return 0, 24
    m = re.search(r"(\d{1,2})(?:[:.]\d{2})?\s*[-–—до ]+\s*(\d{1,2})(?:[:.]\d{2})?", t)
    if not m:
        return None
    a, b = int(m.group(1)), int(m.group(2))
    return (a, b) if 0 <= a < b <= 24 else None


def parse_services(text):
    services = []
    for line in text.splitlines():
        line = line.strip(" •-*\t")
        if not line:
            continue
        m = re.match(r"(.+?)[\s\-–—:]+(?:от\s*)?([\d\s]+)\s*(?:₸|тг|тенге)?\.?$", line, re.I)
        if m and re.sub(r"\D", "", m.group(2)):
            services.append({"name": m.group(1).strip(" -–—:"), "price": int(re.sub(r"\D", "", m.group(2)))})
        else:
            services.append({"name": line, "price": 0})
    return services


# ---------- Владелец: добавление СТО по шагам ----------

ADD_STEPS = {  # шаг: (вопрос, кнопки)
    "add_name": "<b>Шаг 1 из 8.</b> Название СТО, например: <i>Мотор-Сервис</i>",
    "add_city": "<b>Шаг 2 из 8.</b> Город — выберите или напишите:",
    "add_address": "<b>Шаг 3 из 8.</b> Адрес: улица и дом, например: <i>ул. Абая, 150</i>",
    "add_phone": "<b>Шаг 4 из 8.</b> Телефон СТО для клиентов:",
    "add_hours": "<b>Шаг 5 из 8.</b> Часы работы — выберите или напишите, например <code>9-20</code>:",
    "add_boxes": "<b>Шаг 6 из 8.</b> Сколько машин можно принять одновременно (боксов)?",
    "add_services": ("<b>Шаг 7 из 8.</b> Услуги с ценами «от», каждая с новой строки:\n"
                     "<code>Замена масла — 5000\nДиагностика — 8000\nШиномонтаж — 6000</code>"),
    "add_loc": ("<b>Шаг 8 из 8.</b> Где находится СТО? Отправьте геоточку кнопкой ниже "
                "(или 📎 → Геопозиция, чтобы выбрать место на карте). Можно пропустить — тогда поставлю центр города."),
    "add_desc": "Последнее: короткое описание (что умеете, какие марки) — или «Пропустить».",
}


def add_start(chat_id, user, mid=None):
    if need_owner(chat_id, user):
        return
    set_state(user["tg_id"], "add_name", {})
    send(chat_id, "➕ <b>Новое СТО</b>\n\n" + ADD_STEPS["add_name"], CANCEL)


def add_next(chat_id, user, data, step):
    set_state(user["tg_id"], step, data)
    text = ADD_STEPS[step]
    if step == "add_city":
        return send(chat_id, text, rows([btn(c, f"add:city:{c}") for c in CITIES], 3) + CANCEL)
    if step == "add_phone" and S.real_phone(user["phone"]):
        return send(chat_id, text, [[btn(f"📞 {phone_text(user['phone'])}", "add:phone")]] + CANCEL)
    if step == "add_hours":
        presets = [("08–20", "8-20"), ("09–18", "9-18"), ("09–21", "9-21"), ("Круглосуточно", "0-24")]
        return send(chat_id, text, [[btn(a, f"add:hours:{b}") for a, b in presets[:2]],
                                    [btn(a, f"add:hours:{b}") for a, b in presets[2:]]] + CANCEL)
    if step == "add_boxes":
        return send(chat_id, text, [[btn(str(n), f"add:boxes:{n}") for n in range(1, 7)]] + CANCEL)
    if step == "add_loc":
        return send(chat_id, text, keyboard={
            "keyboard": [[{"text": "📍 Отправить геоточку", "request_location": True}], ["Пропустить"], ["✖ Отмена"]],
            "resize_keyboard": True, "one_time_keyboard": True})
    if step == "add_desc":
        return send(chat_id, text, keyboard={"keyboard": [["Пропустить"], ["✖ Отмена"]],
                                             "resize_keyboard": True, "one_time_keyboard": True})
    send(chat_id, text, CANCEL)


ADD_ORDER = ["add_name", "add_city", "add_address", "add_phone", "add_hours", "add_boxes", "add_services",
             "add_loc", "add_desc"]


def add_text(chat_id, user, data, text):
    state, _ = get_state(user["tg_id"])
    key = state[4:]
    if state == "add_hours":
        hours = parse_hours(text)
        if not hours:
            return send(chat_id, "❗ Не понял часы. Пример: <code>9-20</code> или <code>круглосуточно</code>")
        data["open_hour"], data["close_hour"] = hours
    elif state == "add_boxes":
        n = int(re.sub(r"\D", "", text) or 0)
        if not 1 <= n <= 50:
            return send(chat_id, "❗ Число от 1 до 50")
        data["boxes"] = n
    elif state == "add_services":
        services = parse_services(text)
        if not services:
            return send(chat_id, "❗ Пример: <code>Замена масла — 5000</code>")
        data["services"] = services
    elif state == "add_loc":
        if text.lower() != "пропустить":
            return send(chat_id, "Нажмите «📍 Отправить геоточку» или «Пропустить».")
        center = CITIES.get(data.get("city"), (48.0, 67.0))
        data["lat"], data["lng"] = center
    elif state == "add_desc":
        data["description"] = "" if text.lower() == "пропустить" else text
        return add_confirm(chat_id, user, data)
    elif state == "add_city":
        data["city"] = text.strip().title()
    else:
        data[key] = text.strip()
    add_next(chat_id, user, data, ADD_ORDER[ADD_ORDER.index(state) + 1])


def add_button(chat_id, mid, user, p):
    if p[0] == "start":
        return add_start(chat_id, user)
    state, data = get_state(user["tg_id"])
    if p[0] == "save":
        return add_save(chat_id, mid, user, data) if state == "add_confirm" else None
    if not state.startswith("add_"):
        return
    if p[0] == "city" and state == "add_city":
        data["city"] = p[1]
    elif p[0] == "phone" and state == "add_phone":
        data["phone"] = phone_text(user["phone"])
    elif p[0] == "hours" and state == "add_hours":
        data["open_hour"], data["close_hour"] = parse_hours(p[1])
    elif p[0] == "boxes" and state == "add_boxes":
        data["boxes"] = int(p[1])
    else:
        return
    tg.call_async("editMessageReplyMarkup", chat_id=chat_id, message_id=mid, reply_markup={"inline_keyboard": []})
    add_next(chat_id, user, data, ADD_ORDER[ADD_ORDER.index(state) + 1])


def add_confirm(chat_id, user, data):
    f, err = S.parse_station_form(data)
    if err:
        clear_state(user["tg_id"])
        return send(chat_id, "❗ " + err + "\nНачните заново: ➕ Добавить СТО", keyboard=OWNER_KB)
    set_state(user["tg_id"], "add_confirm", data)
    services = "\n".join(f"• {esc(x['name'])} — {price(x['price'])}" for x in data["services"])
    st = {"open_hour": data["open_hour"], "close_hour": data["close_hour"]}
    send(chat_id, "Проверьте 👇", keyboard=OWNER_KB)
    send(chat_id, f"🏢 <b>{esc(data['name'])}</b>\n📍 {esc(data['city'])}, {esc(data['address'])}\n"
                  f"📞 {esc(data['phone'])}\n🕘 {hours_text(st)} · боксов: {data['boxes']}\n"
                  + (f"📝 {esc(data['description'])}\n" if data.get("description") else "")
                  + f"\n<b>Услуги:</b>\n{services}",
         [[btn("✅ Отправить на проверку", "add:save")], [btn("✖ Отмена", "x")]])


def add_save(chat_id, mid, user, data):
    f, err = S.parse_station_form(data)
    clear_state(user["tg_id"])
    if err:
        return edit(chat_id, mid, "❗ " + err)
    sid = S.insert_station(user, f)
    approved = user["role"] == "admin"
    edit(chat_id, mid, ("✅ СТО опубликовано." if approved else
                        "✅ СТО отправлено на проверку. Как только администратор его опубликует — напишу.")
         + "\n\nЗаписи будут приходить сюда.", [[btn("🏢 Открыть СТО", f"os:{sid}")]])


# ---------- Администратор ----------

def admin_approve(chat_id, mid, user, sid):
    if user["role"] != "admin":
        return "Нет доступа"
    st = db().execute("SELECT approved FROM stations WHERE id = ?", (sid,)).fetchone()
    if not st:
        return "СТО не найдено"
    if not st["approved"]:
        S.set_approved(sid, 1)
    tg.call_async("editMessageReplyMarkup", chat_id=chat_id, message_id=mid,
                  reply_markup={"inline_keyboard": S.app_buttons("Открыть админку", "admin.html") or []})
    return "Опубликовано"


# Какие функции отвечают на текст в каждом шаге диалога
TEXT_STEPS = {
    "pf_name": pf_name, "pf_phone": pf_phone_text,
    "reg_bin": reg_bin, "reg_name": reg_name, "reg_phone": reg_phone_text,
    "bk_car": lambda c, u, d, t: booking_car(c, u, d, t),
    "bk_phone": booking_phone_text,
    "bk_confirm": lambda c, u, d, t: send(c, "Нажмите «✅ Записаться» выше или /cancel."),
    "edit": edit_text,
    "add_confirm": lambda c, u, d, t: send(c, "Нажмите «✅ Отправить на проверку» выше или /cancel."),
    **{s: add_text for s in ADD_ORDER},
}
