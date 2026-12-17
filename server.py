"""Сервер агрегатора СТО. Запуск: python server.py  →  http://localhost:5000"""
import json
import os
import re
import secrets
from datetime import date, datetime, timedelta, timezone
from functools import wraps

from flask import Flask, g, jsonify, request, send_from_directory, session
from itsdangerous import BadSignature, URLSafeTimedSerializer
from werkzeug.security import check_password_hash, generate_password_hash

import database
import telegram as tg

# Казахстан с 2024 года живёт в одном поясе UTC+5
KZ_TZ = timezone(timedelta(hours=5))

ACTIVE = ("new", "confirmed")  # статусы, которые занимают бокс
STATUSES = ("new", "confirmed", "done", "cancelled")


def load_secret_key():
    """Ключ для подписи cookie. Берётся из переменной окружения или из файла."""
    if os.environ.get("SECRET_KEY"):
        return os.environ["SECRET_KEY"]
    path = os.path.join(database.DATA_DIR, "secret.key")
    if not os.path.exists(path):
        with open(path, "w") as f:
            f.write(secrets.token_hex(32))
    with open(path) as f:
        return f.read().strip()


app = Flask(__name__, static_folder="static", static_url_path="")
app.config["SECRET_KEY"] = load_secret_key()
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0  # браузер всегда проверяет свежесть файлов
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=30)
app.json.ensure_ascii = False

# Токен входа: в Telegram Mini App (особенно в Telegram Web) cookie могут не работать,
# поэтому после входа выдаём подписанный токен, а браузер шлёт его в заголовке Authorization
TOKENS = URLSafeTimedSerializer(app.config["SECRET_KEY"], salt="auth")
TOKEN_AGE = 30 * 24 * 3600

# Адрес сайта: задаётся вручную (PUBLIC_URL) или берётся из Railway автоматически
PUBLIC_URL = (os.environ.get("PUBLIC_URL") or (
    "https://" + os.environ["RAILWAY_PUBLIC_DOMAIN"] if os.environ.get("RAILWAY_PUBLIC_DOMAIN") else "")).rstrip("/")


def now_kz():
    return datetime.now(KZ_TZ)


# ---------- База и пользователь ----------

def db():
    if "db" not in g:
        g.db = database.connect()
    return g.db


@app.teardown_appcontext
def close_db(_):
    conn = g.pop("db", None)
    if conn:
        conn.close()


USER_COLS = "id, phone, name, role, tg_id, tg_username, org_type, org_name"


def current_user():
    uid = None
    auth = request.headers.get("Authorization", "")
    if auth.startswith("Bearer "):
        try:
            uid = TOKENS.loads(auth[7:], max_age=TOKEN_AGE)
        except BadSignature:
            uid = None
    if not uid:
        uid = session.get("user_id")
    if not uid:
        return None
    return db().execute(f"SELECT {USER_COLS} FROM users WHERE id = ?", (uid,)).fetchone()


def make_token(uid):
    return TOKENS.dumps(uid)


def error(text, code=400):
    return jsonify({"error": text}), code


def login_required(*roles):
    """Декоратор: пускает только вошедших (и, если указано, только с нужной ролью)."""
    def wrap(fn):
        @wraps(fn)
        def inner(*args, **kwargs):
            user = current_user()
            if not user:
                return error("Нужно войти", 401)
            if roles and user["role"] not in roles:
                return error("Нет доступа", 403)
            g.user = user
            return fn(*args, **kwargs)
        return inner
    return wrap


def normalize_phone(raw):
    """'+7 (701) 123-45-67' или '8701...' → '77011234567'. Неверный номер → None."""
    digits = re.sub(r"\D", "", raw or "")
    if len(digits) == 11 and digits[0] == "8":
        digits = "7" + digits[1:]
    if len(digits) == 10:
        digits = "7" + digits
    return digits if len(digits) == 11 and digits[0] == "7" else None


def real_phone(p):
    """У пользователей из Telegram до того, как они поделились номером, вместо номера заглушка."""
    return bool(re.fullmatch(r"7\d{10}", p or ""))


def user_json(u):
    return {"id": u["id"], "phone": u["phone"] if real_phone(u["phone"]) else None,
            "name": u["name"], "role": u["role"], "tg": bool(u["tg_id"]),
            "tg_username": u["tg_username"], "org_name": u["org_name"]}


def app_url(path=""):
    return PUBLIC_URL + "/" + path.lstrip("/")


def app_buttons(text, path=""):
    """Инлайн-кнопка «открыть приложение» (только если сайт доступен по https)."""
    if PUBLIC_URL.startswith("https://"):
        return [[tg.app_button(text, app_url(path))]]
    return None


# ---------- Логика занятости ----------

def taken_count(station_id, day, hour):
    return db().execute(
        f"SELECT COUNT(*) FROM bookings WHERE station_id=? AND date=? AND hour=? AND status IN {ACTIVE}",
        (station_id, day, hour),
    ).fetchone()[0]


def station_status(st):
    """Статус СТО прямо сейчас: свободно / занято / закрыто."""
    now = now_kz()
    day, hour = now.date().isoformat(), now.hour
    if not (st["open_hour"] <= hour < st["close_hour"]):
        return {"code": "closed", "text": "Закрыто сейчас"}
    free = st["boxes"] - taken_count(st["id"], day, hour)
    if free > 0:
        return {"code": "free", "text": f"Свободно боксов: {free} из {st['boxes']}"}
    for h in range(hour + 1, st["close_hour"]):
        if taken_count(st["id"], day, h) < st["boxes"]:
            return {"code": "busy", "text": f"Занято, ближайшее окно в {h:02d}:00"}
    return {"code": "busy", "text": "Занято до конца дня"}


def station_json(st, with_status=True):
    data = {k: st[k] for k in st.keys() if k != "services"}
    data["services"] = json.loads(st["services"])
    if with_status:
        data["status"] = station_status(st)
    return data


def work_hours(st):
    """Часы, на которые можно записаться. Для круглосуточных — 8:00–22:00."""
    if st["open_hour"] == 0 and st["close_hour"] == 24:
        return range(8, 22)
    return range(st["open_hour"], st["close_hour"])


def valid_date(text):
    try:
        return date.fromisoformat(text)
    except (TypeError, ValueError):
        return None


# ---------- Вход и регистрация ----------

def valid_bin(code):
    """Проверка БИН/ИИН Казахстана: 12 цифр и правильная контрольная (последняя) цифра."""
    if not re.fullmatch(r"\d{12}", code):
        return False
    d = [int(c) for c in code]
    s = sum(d[i] * (i + 1) for i in range(11)) % 11
    if s == 10:
        s = sum(d[i] * w for i, w in enumerate([3, 4, 5, 6, 7, 8, 9, 10, 11, 1, 2])) % 11
        if s == 10:
            return False
    return s == d[11]


@app.post("/api/register")
def register():
    data = request.get_json(force=True)
    phone = normalize_phone(data.get("phone"))
    name = (data.get("name") or "").strip()
    password = data.get("password") or ""
    org = data.get("org")  # есть только при регистрации ИП/ТОО
    if not phone:
        return error("Неверный номер телефона")
    if not name:
        return error("Укажите имя")
    if len(password) < 6:
        return error("Пароль должен быть не короче 6 символов")
    if db().execute("SELECT 1 FROM users WHERE phone = ?", (phone,)).fetchone():
        return error("Этот номер уже зарегистрирован")

    if org:
        parsed, err = parse_org(org)
        if err:
            return error(err)
        uid = database.add_user(db(), phone, name, password, "owner", *parsed)
        notify_new_owner(uid)
    else:
        uid = database.add_user(db(), phone, name, password, "client")
    db().commit()
    session.permanent = True
    session["user_id"] = uid
    user = db().execute(f"SELECT {USER_COLS} FROM users WHERE id = ?", (uid,)).fetchone()
    return jsonify({**user_json(user), "token": make_token(uid)})


def parse_org(org):
    """Проверка данных ИП/ТОО. Возвращает ((тип, БИН, название), ошибка)."""
    org_type = org.get("type")
    bin_code = re.sub(r"\D", "", org.get("bin") or "")
    org_name = (org.get("name") or "").strip()
    if org_type not in ("ИП", "ТОО"):
        return None, "Выберите форму: ИП или ТОО"
    if not valid_bin(bin_code):
        return None, "Неверный " + ("ИИН" if org_type == "ИП" else "БИН") + ": проверьте 12 цифр"
    if org_type == "ТОО" and bin_code[4] not in "456":
        return None, "Это не БИН юридического лица. Для ИП выберите «ИП» и укажите ИИН"
    if not org_name:
        return None, "Укажите название " + org_type
    if db().execute("SELECT 1 FROM users WHERE bin = ?", (bin_code,)).fetchone():
        return None, "Организация с таким БИН/ИИН уже зарегистрирована"
    return (org_type, bin_code, org_name), None


@app.post("/api/become-owner")
@login_required("client")
def become_owner():
    """Клиент (например, вошедший через Telegram) регистрирует себя как ИП/ТОО."""
    parsed, err = parse_org(request.get_json(force=True).get("org") or {})
    if err:
        return error(err)
    db().execute("UPDATE users SET role='owner', org_type=?, bin=?, org_name=? WHERE id=?",
                 (*parsed, g.user["id"]))
    db().commit()
    notify_new_owner(g.user["id"])
    return jsonify({"ok": True})


@app.post("/api/login")
def login():
    data = request.get_json(force=True)
    phone = normalize_phone(data.get("phone"))
    user = db().execute("SELECT * FROM users WHERE phone = ?", (phone,)).fetchone() if phone else None
    if not user or not check_password_hash(user["password_hash"], data.get("password") or ""):
        return error("Неверный телефон или пароль", 401)
    session.permanent = True
    session["user_id"] = user["id"]
    return jsonify({**user_json(user), "token": make_token(user["id"])})


@app.post("/api/logout")
def logout():
    session.clear()
    return jsonify({"ok": True})


@app.get("/api/me")
def me():
    user = current_user()
    return jsonify(user_json(user) if user else None)


@app.get("/api/bot")
def bot_info():
    """Для сайта: есть ли бот и как его найти."""
    return jsonify({"enabled": tg.ENABLED, "username": tg.BOT["username"]})


@app.post("/api/tg-auth")
def tg_auth():
    """Вход из Telegram Mini App: проверяем подпись initData и выдаём токен."""
    tg_user = tg.check_init_data((request.get_json(force=True) or {}).get("initData"))
    if not tg_user:
        return error("Не удалось войти через Telegram. Откройте приложение заново из бота.", 401)
    user = get_or_create_tg_user(tg_user)
    db().commit()
    return jsonify({**user_json(user), "token": make_token(user["id"])})


# ---------- Пользователи из Telegram ----------

ROLE_RANK = {"client": 0, "owner": 1, "admin": 2}


def get_or_create_tg_user(tg_user):
    """Находит пользователя по ID в Telegram или создаёт нового (без номера телефона)."""
    tg_id = int(tg_user["id"])
    name = " ".join(x for x in (tg_user.get("first_name"), tg_user.get("last_name")) if x).strip() or "Без имени"
    username = tg_user.get("username")
    user = db().execute(f"SELECT {USER_COLS} FROM users WHERE tg_id = ?", (tg_id,)).fetchone()
    if not user:
        db().execute(
            "INSERT INTO users (phone, name, password_hash, role, tg_id, tg_username) VALUES (?,?,?,?,?,?)",
            (f"tg{tg_id}", name, generate_password_hash(secrets.token_hex(16)), "client", tg_id, username),
        )
    elif user["tg_username"] != username:
        db().execute("UPDATE users SET tg_username = ? WHERE tg_id = ?", (username, tg_id))
    if tg_id in tg.admin_ids():
        db().execute("UPDATE users SET role = 'admin' WHERE tg_id = ?", (tg_id,))
    return db().execute(f"SELECT {USER_COLS} FROM users WHERE tg_id = ?", (tg_id,)).fetchone()


def save_phone(user_id, phone, verified):
    """Сохраняет номер пользователю. Если номер уже есть у аккаунта с сайта и он подтверждён
    через Telegram (контакт отправлен самим владельцем номера) — объединяем аккаунты.
    Возвращает id итогового пользователя или None, если номер занят."""
    other = db().execute("SELECT * FROM users WHERE phone = ?", (phone,)).fetchone()
    if not other or other["id"] == user_id:
        db().execute("UPDATE users SET phone = ? WHERE id = ?", (phone, user_id))
        return user_id
    me_row = db().execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    if not verified or other["tg_id"] or not me_row["tg_id"]:
        return None
    # Объединяем: записи и СТО переносим на аккаунт с сайта, к нему привязываем Telegram
    db().execute("UPDATE bookings SET user_id = ? WHERE user_id = ?", (other["id"], user_id))
    db().execute("UPDATE stations SET owner_id = ? WHERE owner_id = ?", (other["id"], user_id))
    role = max(other["role"], me_row["role"], key=lambda r: ROLE_RANK.get(r, 0))
    db().execute("UPDATE users SET tg_id = NULL WHERE id = ?", (user_id,))
    db().execute("UPDATE users SET tg_id = ?, tg_username = ?, role = ? WHERE id = ?",
                 (me_row["tg_id"], me_row["tg_username"], role, other["id"]))
    if not other["bin"] and me_row["bin"]:
        db().execute("UPDATE users SET bin = NULL WHERE id = ?", (user_id,))
        db().execute("UPDATE users SET org_type = ?, bin = ?, org_name = ? WHERE id = ?",
                     (me_row["org_type"], me_row["bin"], me_row["org_name"], other["id"]))
    db().execute("DELETE FROM users WHERE id = ?", (user_id,))
    return other["id"]


# ---------- Для клиентов ----------

@app.get("/api/stations")
def list_stations():
    rows = db().execute("SELECT * FROM stations WHERE approved = 1 ORDER BY city, name").fetchall()
    now = now_kz()
    return jsonify({
        "now": {"date": now.date().isoformat(), "hour": now.hour},
        "stations": [station_json(r) for r in rows],
    })


@app.get("/api/stations/<int:sid>/slots")
def station_slots(sid):
    st = db().execute("SELECT * FROM stations WHERE id = ? AND approved = 1", (sid,)).fetchone()
    day = valid_date(request.args.get("date"))
    if not st or not day:
        return error("Не найдено", 404)
    now = now_kz()
    slots = []
    for h in work_hours(st):
        past = day < now.date() or (day == now.date() and h <= now.hour)
        taken = taken_count(sid, day.isoformat(), h)
        slots.append({"hour": h, "free": not past and taken < st["boxes"], "taken": taken})
    return jsonify({"boxes": st["boxes"], "slots": slots})


@app.post("/api/bookings")
@login_required()
def create_booking():
    data = request.get_json(force=True)
    st = db().execute("SELECT * FROM stations WHERE id = ? AND approved = 1",
                      (data.get("station_id"),)).fetchone()
    if not st:
        return error("СТО не найдено", 404)
    day = valid_date(data.get("date"))
    hour = data.get("hour")
    now = now_kz()
    if not day or day < now.date() or day > now.date() + timedelta(days=30):
        return error("Неверная дата")
    if hour not in work_hours(st) or (day == now.date() and hour <= now.hour):
        return error("Неверное время")
    services = [s["name"] for s in json.loads(st["services"])]
    if data.get("service") not in services:
        return error("Выберите услугу")
    car = (data.get("car") or "").strip()
    if not car:
        return error("Укажите автомобиль")
    if not real_phone(g.user["phone"]):
        # Номер нужен, чтобы СТО могло связаться с клиентом
        phone = normalize_phone(data.get("phone"))
        if not phone:
            return error("Укажите номер телефона, чтобы СТО могло с вами связаться")
        if save_phone(g.user["id"], phone, verified=False) is None:
            return error("Этот номер уже привязан к другому аккаунту. Поделитесь номером через кнопку Telegram")
    if taken_count(st["id"], day.isoformat(), hour) >= st["boxes"]:
        return error("Это время уже занято, выберите другое")
    cur = db().execute(
        "INSERT INTO bookings (station_id, user_id, date, hour, service, car, note) VALUES (?,?,?,?,?,?,?)",
        (st["id"], g.user["id"], day.isoformat(), hour, data["service"], car, (data.get("note") or "").strip()),
    )
    db().commit()
    notify_new_booking(cur.lastrowid)
    return jsonify({"ok": True})


@app.get("/api/bookings/my")
@login_required()
def my_bookings():
    rows = db().execute(
        """SELECT b.*, s.name AS station_name, s.address, s.city, s.phone AS station_phone
           FROM bookings b JOIN stations s ON s.id = b.station_id
           WHERE b.user_id = ? ORDER BY b.date DESC, b.hour DESC""",
        (g.user["id"],),
    ).fetchall()
    return jsonify([dict(r) for r in rows])


@app.post("/api/bookings/<int:bid>/cancel")
@login_required()
def cancel_my_booking(bid):
    cur = db().execute(
        f"UPDATE bookings SET status='cancelled' WHERE id=? AND user_id=? AND status IN {ACTIVE}",
        (bid, g.user["id"]),
    )
    db().commit()
    if cur.rowcount == 1:
        notify_cancel_by_client(bid)
    return jsonify({"ok": cur.rowcount == 1})


# ---------- Кабинет владельца СТО ----------

def owned_station(sid):
    """СТО, которой владеет текущий пользователь (админ видит любые)."""
    st = db().execute("SELECT * FROM stations WHERE id = ?", (sid,)).fetchone()
    if st and (st["owner_id"] == g.user["id"] or g.user["role"] == "admin"):
        return st
    return None


def parse_station_form(data):
    """Проверяет поля формы СТО. Возвращает (данные, текст ошибки)."""
    f = {k: (str(data.get(k) or "")).strip() for k in ("name", "city", "address", "phone", "description")}
    if not all(f[k] for k in ("name", "city", "address", "phone")):
        return None, "Заполните название, город, адрес и телефон"
    try:
        f["lat"], f["lng"] = float(data["lat"]), float(data["lng"])
        f["open_hour"], f["close_hour"] = int(data["open_hour"]), int(data["close_hour"])
        f["boxes"] = int(data["boxes"])
    except (KeyError, TypeError, ValueError):
        return None, "Проверьте координаты, часы работы и число боксов"
    if not (40 <= f["lat"] <= 56 and 46 <= f["lng"] <= 88):
        return None, "Точка на карте должна быть в Казахстане"
    if not (0 <= f["open_hour"] < f["close_hour"] <= 24):
        return None, "Неверные часы работы"
    if not (1 <= f["boxes"] <= 50):
        return None, "Число боксов от 1 до 50"
    services = []
    for s in data.get("services") or []:
        name = str(s.get("name") or "").strip()
        if name:
            try:
                price = max(0, int(s.get("price") or 0))
            except (TypeError, ValueError):
                price = 0
            services.append({"name": name, "price": price})
    if not services:
        return None, "Добавьте хотя бы одну услугу"
    f["services"] = json.dumps(services, ensure_ascii=False)
    return f, None


@app.get("/api/owner/stations")
@login_required("owner", "admin")
def owner_stations():
    rows = db().execute("SELECT * FROM stations WHERE owner_id = ? ORDER BY id", (g.user["id"],)).fetchall()
    return jsonify([station_json(r) for r in rows])


@app.post("/api/owner/stations")
@login_required("owner", "admin")
def owner_create_station():
    f, err = parse_station_form(request.get_json(force=True))
    if err:
        return error(err)
    approved = 1 if g.user["role"] == "admin" else 0  # СТО владельца ждёт проверки
    cur = db().execute(
        """INSERT INTO stations (owner_id, name, city, address, phone, description, lat, lng,
           open_hour, close_hour, boxes, services, approved)
           VALUES (:owner_id, :name, :city, :address, :phone, :description, :lat, :lng,
           :open_hour, :close_hour, :boxes, :services, :approved)""",
        {**f, "owner_id": g.user["id"], "approved": approved},
    )
    db().commit()
    if not approved:
        notify_admins(f"🆕 Новое СТО ждёт проверки: <b>{tg.esc(f['name'])}</b>, {tg.esc(f['city'])}",
                      "admin.html")
    return jsonify({"id": cur.lastrowid})


@app.put("/api/owner/stations/<int:sid>")
@login_required("owner", "admin")
def owner_update_station(sid):
    if not owned_station(sid):
        return error("Нет доступа", 403)
    f, err = parse_station_form(request.get_json(force=True))
    if err:
        return error(err)
    db().execute(
        """UPDATE stations SET name=:name, city=:city, address=:address, phone=:phone,
           description=:description, lat=:lat, lng=:lng, open_hour=:open_hour,
           close_hour=:close_hour, boxes=:boxes, services=:services WHERE id=:id""",
        {**f, "id": sid},
    )
    db().commit()
    return jsonify({"ok": True})


@app.get("/api/owner/stations/<int:sid>/bookings")
@login_required("owner", "admin")
def owner_bookings(sid):
    st = owned_station(sid)
    day = valid_date(request.args.get("date"))
    if not st or not day:
        return error("Не найдено", 404)
    rows = db().execute(
        """SELECT b.*, u.name AS client_name, u.phone AS client_phone, u.tg_username AS client_tg
           FROM bookings b LEFT JOIN users u ON u.id = b.user_id
           WHERE b.station_id = ? AND b.date = ? ORDER BY b.hour, b.id""",
        (sid, day.isoformat()),
    ).fetchall()
    return jsonify({
        "hours": list(work_hours(st)),
        "boxes": st["boxes"],
        "bookings": [dict(r) for r in rows],
    })


@app.post("/api/owner/bookings/<int:bid>/status")
@login_required("owner", "admin")
def owner_set_status(bid):
    status = request.get_json(force=True).get("status")
    b = db().execute("SELECT station_id FROM bookings WHERE id = ?", (bid,)).fetchone()
    if status not in STATUSES or not b or not owned_station(b["station_id"]):
        return error("Нет доступа", 403)
    db().execute("UPDATE bookings SET status = ? WHERE id = ?", (status, bid))
    db().commit()
    notify_status(bid)
    return jsonify({"ok": True})


@app.post("/api/owner/stations/<int:sid>/walkin")
@login_required("owner", "admin")
def owner_walkin(sid):
    """Владелец сам занимает бокс: клиент пришёл без записи или позвонил по телефону."""
    st = owned_station(sid)
    data = request.get_json(force=True)
    day = valid_date(data.get("date"))
    hour = data.get("hour")
    if not st or not day or hour not in work_hours(st):
        return error("Неверные данные")
    if taken_count(sid, day.isoformat(), hour) >= st["boxes"]:
        return error("Все боксы в это время заняты")
    db().execute(
        """INSERT INTO bookings (station_id, user_id, date, hour, service, car, note, status)
           VALUES (?, NULL, ?, ?, ?, ?, ?, 'confirmed')""",
        (sid, day.isoformat(), hour, (data.get("service") or "Без записи").strip(),
         (data.get("car") or "").strip(), (data.get("note") or "").strip()),
    )
    db().commit()
    return jsonify({"ok": True})


# ---------- Администратор площадки ----------

@app.get("/api/admin/stats")
@login_required("admin")
def admin_stats():
    q = lambda sql: db().execute(sql).fetchone()[0]
    today = now_kz().date().isoformat()
    return jsonify({
        "users": q("SELECT COUNT(*) FROM users"),
        "stations": q("SELECT COUNT(*) FROM stations"),
        "pending": q("SELECT COUNT(*) FROM stations WHERE approved = 0"),
        "bookings_today": db().execute(
            f"SELECT COUNT(*) FROM bookings WHERE date = ? AND status IN {ACTIVE}", (today,)
        ).fetchone()[0],
    })


@app.get("/api/admin/stations")
@login_required("admin")
def admin_stations():
    rows = db().execute(
        """SELECT s.*, u.name AS owner_name, u.phone AS owner_phone,
                  u.org_type, u.bin, u.org_name
           FROM stations s JOIN users u ON u.id = s.owner_id ORDER BY s.approved, s.id DESC"""
    ).fetchall()
    result = []
    for r in rows:
        item = station_json(r, with_status=False)
        for k in ("owner_name", "owner_phone", "org_type", "bin", "org_name"):
            item[k] = r[k]
        result.append(item)
    return jsonify(result)


@app.post("/api/admin/stations/<int:sid>/approve")
@login_required("admin")
def admin_approve(sid):
    approved = 1 if request.get_json(force=True).get("approved") else 0
    db().execute("UPDATE stations SET approved = ? WHERE id = ?", (approved, sid))
    db().commit()
    row = db().execute("""SELECT s.name, u.tg_id FROM stations s JOIN users u ON u.id = s.owner_id
                          WHERE s.id = ?""", (sid,)).fetchone()
    if row:
        text = (f"✅ Ваше СТО <b>{tg.esc(row['name'])}</b> проверено и опубликовано. Клиенты уже видят его."
                if approved else f"⏸ СТО <b>{tg.esc(row['name'])}</b> скрыто администратором.")
        tg.send(row["tg_id"], text, app_buttons("Открыть кабинет", "owner.html"))
    return jsonify({"ok": True})


@app.get("/api/admin/users")
@login_required("admin")
def admin_users():
    rows = db().execute("""SELECT id, phone, name, role, org_type, bin, org_name, tg_id, tg_username, created_at
                           FROM users ORDER BY id DESC""").fetchall()
    return jsonify([{**dict(r), "phone": r["phone"] if real_phone(r["phone"]) else None} for r in rows])


@app.post("/api/admin/users/<int:uid>/role")
@login_required("admin")
def admin_set_role(uid):
    role = request.get_json(force=True).get("role")
    if role not in ("client", "owner", "admin"):
        return error("Неверная роль")
    if uid == g.user["id"]:
        return error("Нельзя менять роль самому себе")
    db().execute("UPDATE users SET role = ? WHERE id = ?", (role, uid))
    db().commit()
    return jsonify({"ok": True})


# ---------- Уведомления в Telegram ----------

STATUS_TEXT = {"new": "ожидает подтверждения", "confirmed": "подтверждена",
               "done": "выполнена", "cancelled": "отменена"}


def booking_full(bid):
    return db().execute(
        """SELECT b.*, s.name AS station_name, s.address, s.city, s.phone AS station_phone,
                  o.tg_id AS owner_tg, c.tg_id AS client_tg, c.name AS client_name,
                  c.phone AS client_phone, c.tg_username AS client_username
           FROM bookings b JOIN stations s ON s.id = b.station_id
           JOIN users o ON o.id = s.owner_id LEFT JOIN users c ON c.id = b.user_id
           WHERE b.id = ?""", (bid,)).fetchone()


def booking_text(b, for_owner):
    day = date.fromisoformat(b["date"]).strftime("%d.%m.%Y")
    lines = [f"<b>{tg.esc(b['station_name'])}</b>", f"📅 {day} в {b['hour']:02d}:00", f"🔧 {tg.esc(b['service'])}"]
    if for_owner:
        who = tg.esc(b["client_name"] or "Клиент")
        if real_phone(b["client_phone"]):
            who += f", +{b['client_phone']}"
        if b["client_username"]:
            who += f", @{tg.esc(b['client_username'])}"
        lines.append(f"👤 {who}")
    else:
        lines.append(f"📍 {tg.esc(b['city'])}, {tg.esc(b['address'])}")
        lines.append(f"📞 {tg.esc(b['station_phone'])}")
    if b["car"]:
        lines.append(f"🚗 {tg.esc(b['car'])}")
    if b["note"]:
        lines.append(f"💬 {tg.esc(b['note'])}")
    return "\n".join(lines)


def owner_buttons(bid):
    rows = [[{"text": "✅ Подтвердить", "callback_data": f"st:{bid}:confirmed"},
             {"text": "❌ Отклонить", "callback_data": f"st:{bid}:cancelled"}]]
    return rows + (app_buttons("Открыть расписание", "owner.html") or [])


def notify_new_booking(bid):
    b = booking_full(bid)
    if not b:
        return
    tg.send(b["owner_tg"], "🆕 <b>Новая запись</b>\n\n" + booking_text(b, True), owner_buttons(bid))
    tg.send(b["client_tg"], "📝 Вы записаны! Ждём подтверждения от СТО.\n\n" + booking_text(b, False),
            app_buttons("Мои записи", "my.html"))


def notify_status(bid):
    """Владелец изменил статус — сообщаем клиенту."""
    b = booking_full(bid)
    if not b or not b["client_tg"]:
        return
    head = {"confirmed": "✅ СТО подтвердило вашу запись",
            "cancelled": "❌ СТО отменило вашу запись",
            "done": "🏁 Работа выполнена. Спасибо, что выбрали нас!",
            "new": "🔄 Статус записи изменён"}[b["status"]]
    tg.send(b["client_tg"], f"{head}\n\n" + booking_text(b, False), app_buttons("Мои записи", "my.html"))


def notify_cancel_by_client(bid):
    b = booking_full(bid)
    if b:
        tg.send(b["owner_tg"], "🚫 <b>Клиент отменил запись</b>\n\n" + booking_text(b, True),
                app_buttons("Открыть расписание", "owner.html"))


def notify_admins(text, path=""):
    for row in db().execute("SELECT tg_id FROM users WHERE role = 'admin' AND tg_id IS NOT NULL"):
        tg.send(row["tg_id"], text, app_buttons("Открыть админку", path))


def notify_new_owner(uid):
    u = db().execute("SELECT org_type, org_name, bin FROM users WHERE id = ?", (uid,)).fetchone()
    if u and u["bin"]:
        notify_admins(f"🏢 Новая организация: <b>{tg.esc(u['org_name'])}</b> ({u['org_type']}, "
                      f"{'ИИН' if u['org_type'] == 'ИП' else 'БИН'} {u['bin']})", "admin.html")


# ---------- Бот: входящие сообщения (webhook) ----------

@app.post("/tg/webhook")
def tg_webhook():
    if request.headers.get("X-Telegram-Bot-Api-Secret-Token") != tg.WEBHOOK_SECRET or not tg.ENABLED:
        return "forbidden", 403
    upd = request.get_json(force=True, silent=True) or {}
    try:
        if "message" in upd:
            handle_message(upd["message"])
        elif "callback_query" in upd:
            handle_callback(upd["callback_query"])
        db().commit()
    except Exception:
        app.logger.exception("Ошибка обработки сообщения бота")
    return "ok"  # Telegram ждёт 200, иначе будет присылать то же сообщение снова


def phone_keyboard():
    return {"keyboard": [[{"text": "📱 Поделиться номером", "request_contact": True}]],
            "resize_keyboard": True, "one_time_keyboard": True}


HELP = ("Я помогу найти СТО и записаться онлайн.\n\n"
        "• Нажмите кнопку <b>«АвтоСервис»</b> внизу или «Открыть» ниже — откроется приложение с картой СТО\n"
        "• /my — ваши записи\n"
        "• /phone — указать номер телефона для записи\n\n"
        "Владелец СТО? Откройте приложение → «Для СТО» и зарегистрируйтесь как ИП/ТОО. "
        "Новые записи будут приходить сюда.")


def handle_message(msg):
    if msg.get("chat", {}).get("type") != "private" or "from" not in msg:
        return
    chat_id = msg["chat"]["id"]
    user = get_or_create_tg_user(msg["from"])

    if "contact" in msg:
        c = msg["contact"]
        if c.get("user_id") != msg["from"]["id"]:
            tg.send(chat_id, "Пожалуйста, отправьте свой номер кнопкой «Поделиться номером».")
            return
        phone = normalize_phone(c.get("phone_number"))
        if not phone:
            tg.send(chat_id, "Сейчас поддерживаются только номера Казахстана (+7).",
                    keyboard={"remove_keyboard": True})
            return
        save_phone(user["id"], phone, verified=True)
        tg.send(chat_id, f"✅ Номер +{phone} сохранён. Теперь можно записываться.",
                keyboard={"remove_keyboard": True})
        tg.send(chat_id, "Откройте приложение:", app_buttons("🔧 Открыть АвтоСервис"))
        return

    text = (msg.get("text") or "").strip()
    cmd = text.split()[0].split("@")[0].lower() if text.startswith("/") else ""

    if cmd == "/start":
        name = tg.esc(msg["from"].get("first_name") or "")
        tg.send(chat_id, f"Здравствуйте, {name}! 👋\n\n" + HELP, app_buttons("🔧 Открыть АвтоСервис"))
        if not real_phone(user["phone"]):
            tg.send(chat_id, "Чтобы СТО могли с вами связаться, поделитесь номером телефона:",
                    keyboard=phone_keyboard())
    elif cmd == "/phone":
        tg.send(chat_id, "Нажмите кнопку ниже, чтобы отправить свой номер:", keyboard=phone_keyboard())
    elif cmd == "/id":
        tg.send(chat_id, f"Ваш Telegram ID: <code>{msg['from']['id']}</code>")
    elif cmd == "/my":
        rows = db().execute(
            f"""SELECT b.id FROM bookings b WHERE b.user_id = ? AND b.status IN {ACTIVE} AND b.date >= ?
                ORDER BY b.date, b.hour LIMIT 10""", (user["id"], now_kz().date().isoformat())).fetchall()
        if not rows:
            tg.send(chat_id, "У вас нет предстоящих записей.", app_buttons("🔧 Найти СТО"))
            return
        parts = []
        for r in rows:
            b = booking_full(r["id"])
            parts.append(booking_text(b, False) + f"\nСтатус: {STATUS_TEXT[b['status']]}")
        tg.send(chat_id, "📋 <b>Ваши записи</b>\n\n" + "\n\n".join(parts), app_buttons("Открыть мои записи", "my.html"))
    else:
        tg.send(chat_id, HELP, app_buttons("🔧 Открыть АвтоСервис"))


def handle_callback(cq):
    """Нажатие кнопок «Подтвердить / Отклонить» у владельца СТО."""
    answer = lambda text: tg.call_async("answerCallbackQuery", callback_query_id=cq["id"], text=text)
    parts = (cq.get("data") or "").split(":")
    if len(parts) != 3 or parts[0] != "st" or parts[2] not in ("confirmed", "cancelled"):
        return answer("Неизвестная команда")
    bid, status = int(parts[1]), parts[2]
    user = get_or_create_tg_user(cq["from"])
    b = booking_full(bid)
    owner_id = db().execute("SELECT owner_id FROM stations WHERE id = ?", (b["station_id"],)).fetchone()[0] if b else None
    if not b or (owner_id != user["id"] and user["role"] != "admin"):
        return answer("Нет доступа")
    if b["status"] not in ACTIVE:
        return answer(f"Запись уже {STATUS_TEXT[b['status']]}")
    db().execute("UPDATE bookings SET status = ? WHERE id = ?", (status, bid))
    db().commit()
    notify_status(bid)
    answer("Готово")
    msg = cq.get("message")
    if msg:
        mark = "✅ Подтверждено" if status == "confirmed" else "❌ Отклонено"
        tg.call_async("editMessageText", chat_id=msg["chat"]["id"], message_id=msg["message_id"],
                      parse_mode="HTML", text=booking_text(booking_full(bid), True) + f"\n\n<b>{mark}</b>",
                      reply_markup={"inline_keyboard": app_buttons("Открыть расписание", "owner.html") or []})


# ---------- Страницы ----------

@app.get("/")
def index():
    return send_from_directory("static", "index.html")


database.init_db(now_kz().date())
tg.setup_in_background(PUBLIC_URL)

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=os.environ.get("DEBUG") == "1")
