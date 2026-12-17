"""Бот поддержки: пользователь пишет боту, сообщение уходит администраторам.
Администратор отвечает реплаем (свайп влево / «Ответить») — ответ приходит пользователю от имени бота.

Нужна переменная SUPPORT_BOT_TOKEN. Администраторы — ADMIN_TG_IDS и пользователи с ролью «admin»,
у которых привязан Telegram. Каждый администратор должен один раз нажать /start в боте поддержки.
"""
import telegram as tg

S = None  # модуль server, задаётся в server.py


def call(method, **params):
    return tg.call(method, _token=tg.SUPPORT_TOKEN, **params)


def db():
    return S.db()


def admin_ids():
    ids = set(tg.admin_ids())
    ids |= {r[0] for r in db().execute("SELECT tg_id FROM users WHERE role = 'admin' AND tg_id IS NOT NULL")}
    return ids


def remember(admin_chat, admin_msg, user_chat):
    db().execute("INSERT OR REPLACE INTO support_map (admin_chat, admin_msg, user_chat) VALUES (?,?,?)",
                 (admin_chat, admin_msg, user_chat))


def handle_update(upd):
    if "my_chat_member" in upd:
        chat = upd["my_chat_member"].get("chat", {})
        if chat.get("type") != "private":
            call("leaveChat", chat_id=chat["id"])  # только личные сообщения
        return
    msg = upd.get("message")
    if not msg or "from" not in msg:
        return
    chat = msg["chat"]
    if chat.get("type") != "private":
        return call("leaveChat", chat_id=chat["id"])
    if msg["from"]["id"] in admin_ids():
        return from_admin(msg)
    return from_user(msg)


def from_user(msg):
    chat_id = msg["chat"]["id"]
    if (msg.get("text") or "").startswith("/start"):
        return call("sendMessage", chat_id=chat_id, parse_mode="HTML", text=(
            "👋 Это поддержка <b>АвтоСервис KZ</b>.\n\n"
            "Напишите ваш вопрос одним сообщением: что случилось, ваш номер телефона, название СТО "
            "(если вопрос о записи). Можно приложить скриншот. Оператор ответит здесь."))
    admins = admin_ids()
    if not admins:
        return call("sendMessage", chat_id=chat_id, text="Поддержка временно недоступна. Попробуйте позже.")

    # Кто пишет: данные из основной базы, если человек пользовался ботом
    f = msg["from"]
    u = db().execute("SELECT id, phone, role, org_name FROM users WHERE tg_id = ?", (f["id"],)).fetchone()
    name = " ".join(x for x in (f.get("first_name"), f.get("last_name")) if x)
    info = [f"📩 <b>Обращение</b> от {tg.esc(name)}"]
    if f.get("username"):
        info.append(f"@{tg.esc(f['username'])}")
    if u:
        roles = {"client": "клиент", "owner": "владелец СТО", "admin": "админ"}
        line = roles.get(u["role"], u["role"])
        if S.real_phone(u["phone"]):
            line += f", +{u['phone']}"
        if u["org_name"]:
            line += f", {tg.esc(u['org_name'])}"
        info.append(line)
    info.append(f"ID <code>{f['id']}</code> · ответьте на это сообщение реплаем")
    info.append(f"<i>Сбросить роль: /resetrole {f['id']} в основном боте</i>")

    delivered = False
    for admin in admins:
        head = call("sendMessage", chat_id=admin, parse_mode="HTML", text="\n".join(info))
        copy = call("copyMessage", chat_id=admin, from_chat_id=chat_id, message_id=msg["message_id"])
        if head:
            remember(admin, head["message_id"], chat_id)
            delivered = True
        if copy:
            remember(admin, copy["message_id"], chat_id)
    db().commit()
    if not delivered:
        return call("sendMessage", chat_id=chat_id, text="Не удалось доставить сообщение. Попробуйте позже.")
    # Подтверждение «отправлено» — не чаще раза в сутки, чтобы не отвечать на каждое сообщение
    key = f"supack:{chat_id}"
    if not S.limited(key, 1, 24 * 3600):
        S.hit(key, 24 * 3600)
        call("sendMessage", chat_id=chat_id, text="✅ Сообщение отправлено в поддержку. Ответим здесь, обычно в течение часа. "
                                                  "Можете дописать подробности — всё дойдёт.")


def from_admin(msg):
    chat_id = msg["chat"]["id"]
    reply = msg.get("reply_to_message")
    if not reply:
        return call("sendMessage", chat_id=chat_id, text=(
            "Вы оператор поддержки. Обращения пользователей приходят сюда. "
            "Чтобы ответить — сделайте «Ответить» (реплай) на сообщение пользователя."))
    row = db().execute("SELECT user_chat FROM support_map WHERE admin_chat = ? AND admin_msg = ?",
                       (chat_id, reply["message_id"])).fetchone()
    if not row:
        return call("sendMessage", chat_id=chat_id, text="Не нашёл, чьё это сообщение. Ответьте реплаем на обращение.")
    sent = call("copyMessage", chat_id=row["user_chat"], from_chat_id=chat_id, message_id=msg["message_id"])
    if sent:
        remember(chat_id, msg["message_id"], row["user_chat"])  # чтобы можно было ответить и на свой ответ
        db().commit()
    call("sendMessage", chat_id=chat_id, reply_to_message_id=msg["message_id"],
         text="✅ Отправлено" if sent else "❗ Не доставлено: пользователь заблокировал бота.")
