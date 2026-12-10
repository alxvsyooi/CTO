"""Сервер агрегатора СТО. Запуск: python server.py  →  http://localhost:5000"""
import json
import os
import re
import secrets
from datetime import date, datetime, timedelta, timezone
from functools import wraps

from flask import Flask, g, jsonify, request, send_from_directory, session
from werkzeug.security import check_password_hash

import database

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


def current_user():
    uid = session.get("user_id")
    if not uid:
        return None
    return db().execute("SELECT id, phone, name, role FROM users WHERE id = ?", (uid,)).fetchone()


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


def user_json(u):
    return {"id": u["id"], "phone": u["phone"], "name": u["name"], "role": u["role"]}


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
        org_type = org.get("type")
        bin_code = re.sub(r"\D", "", org.get("bin") or "")
        org_name = (org.get("name") or "").strip()
        if org_type not in ("ИП", "ТОО"):
            return error("Выберите форму: ИП или ТОО")
        if not valid_bin(bin_code):
            return error("Неверный " + ("ИИН" if org_type == "ИП" else "БИН") + ": проверьте 12 цифр")
        if org_type == "ТОО" and bin_code[4] not in "456":
            return error("Это не БИН юридического лица. Для ИП выберите «ИП» и укажите ИИН")
        if not org_name:
            return error("Укажите название " + org_type)
        if db().execute("SELECT 1 FROM users WHERE bin = ?", (bin_code,)).fetchone():
            return error("Организация с таким БИН/ИИН уже зарегистрирована")
        uid = database.add_user(db(), phone, name, password, "owner", org_type, bin_code, org_name)
    else:
        uid = database.add_user(db(), phone, name, password, "client")
    db().commit()
    session.permanent = True
    session["user_id"] = uid
    return jsonify(user_json(current_user()))


@app.post("/api/login")
def login():
    data = request.get_json(force=True)
    phone = normalize_phone(data.get("phone"))
    user = db().execute("SELECT * FROM users WHERE phone = ?", (phone,)).fetchone() if phone else None
    if not user or not check_password_hash(user["password_hash"], data.get("password") or ""):
        return error("Неверный телефон или пароль", 401)
    session.permanent = True
    session["user_id"] = user["id"]
    return jsonify(user_json(user))


@app.post("/api/logout")
def logout():
    session.clear()
    return jsonify({"ok": True})


@app.get("/api/me")
def me():
    user = current_user()
    return jsonify(user_json(user) if user else None)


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
    if taken_count(st["id"], day.isoformat(), hour) >= st["boxes"]:
        return error("Это время уже занято, выберите другое")
    db().execute(
        "INSERT INTO bookings (station_id, user_id, date, hour, service, car, note) VALUES (?,?,?,?,?,?,?)",
        (st["id"], g.user["id"], day.isoformat(), hour, data["service"], car, (data.get("note") or "").strip()),
    )
    db().commit()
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
        """SELECT b.*, u.name AS client_name, u.phone AS client_phone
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
    return jsonify({"ok": True})


@app.get("/api/admin/users")
@login_required("admin")
def admin_users():
    rows = db().execute("SELECT id, phone, name, role, org_type, bin, org_name, created_at FROM users ORDER BY id DESC").fetchall()
    return jsonify([dict(r) for r in rows])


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


# ---------- Страницы ----------

@app.get("/")
def index():
    return send_from_directory("static", "index.html")


database.init_db(now_kz().date())

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=os.environ.get("DEBUG") == "1")
