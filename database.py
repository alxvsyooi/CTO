"""База данных (SQLite): создание таблиц и тестовые данные."""
import json
import os
import random
import sqlite3
from datetime import timedelta

from werkzeug.security import generate_password_hash

# На хостинге папку задаём через DATA_DIR (там постоянный диск), локально — текущая папка
DATA_DIR = os.environ.get("DATA_DIR", ".")
os.makedirs(DATA_DIR, exist_ok=True)
DB_PATH = os.path.join(DATA_DIR, "data.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    phone TEXT UNIQUE NOT NULL,          -- только цифры, например 77011234567
    name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'client', -- client / owner / admin
    org_type TEXT,                       -- для владельцев СТО: ИП или ТОО
    bin TEXT,                            -- БИН (ТОО) или ИИН (ИП), 12 цифр
    org_name TEXT,                       -- название ИП/ТОО
    tg_id INTEGER,                       -- ID в Telegram (если пользователь пришёл через бота)
    tg_username TEXT,                    -- @username в Telegram
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS stations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id INTEGER NOT NULL REFERENCES users(id),
    name TEXT NOT NULL,
    city TEXT NOT NULL,
    address TEXT NOT NULL,
    phone TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    lat REAL NOT NULL,
    lng REAL NOT NULL,
    open_hour INTEGER NOT NULL DEFAULT 9,
    close_hour INTEGER NOT NULL DEFAULT 20,
    boxes INTEGER NOT NULL DEFAULT 1,     -- сколько машин обслуживают одновременно
    services TEXT NOT NULL DEFAULT '[]',  -- JSON: [{"name": "...", "price": 5000}]
    approved INTEGER NOT NULL DEFAULT 0,  -- 1 = проверено админом и видно клиентам
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS bookings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    station_id INTEGER NOT NULL REFERENCES stations(id),
    user_id INTEGER REFERENCES users(id), -- NULL = клиент «с улицы», добавлен владельцем
    date TEXT NOT NULL,                   -- 2026-12-10
    hour INTEGER NOT NULL,                -- 14 = 14:00
    service TEXT NOT NULL,
    car TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'new',   -- new / confirmed / done / cancelled
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_bookings_slot ON bookings(station_id, date, hour);

-- Избранные СТО пользователя
CREATE TABLE IF NOT EXISTS favorites (
    user_id INTEGER NOT NULL REFERENCES users(id),
    station_id INTEGER NOT NULL REFERENCES stations(id),
    PRIMARY KEY (user_id, station_id)
);

-- Счётчики попыток (защита от подбора пароля и спама)
CREATE TABLE IF NOT EXISTS rate_limits (
    key TEXT PRIMARY KEY,
    count INTEGER NOT NULL,
    start REAL NOT NULL
);

-- Одноразовые коды для смены пароля (приходят в Telegram)
CREATE TABLE IF NOT EXISTS password_codes (
    user_id INTEGER PRIMARY KEY REFERENCES users(id),
    code_hash TEXT NOT NULL,
    expires_at REAL NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0
);

-- Бот поддержки: какое сообщение у администратора от какого пользователя (для ответов реплаем)
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,                -- backup_chat, last_backup и т.п.
    value TEXT
);

CREATE TABLE IF NOT EXISTS support_map (
    admin_chat INTEGER NOT NULL,
    admin_msg INTEGER NOT NULL,
    user_chat INTEGER NOT NULL,
    PRIMARY KEY (admin_chat, admin_msg)
);

-- Где пользователь находится в диалоге с текстовым ботом (например, «ждём БИН»)
CREATE TABLE IF NOT EXISTS bot_state (
    tg_id INTEGER PRIMARY KEY,
    state TEXT NOT NULL DEFAULT '',
    data TEXT NOT NULL DEFAULT '{}'
);
"""


# Пароли демо-аккаунтов (на боевом сайте отключаются, см. server.lock_demo_accounts)
DEMO_PASSWORDS = {"77000000000": "admin123", "77010000001": "owner123", "77020000002": "client123"}


def get_setting(conn, key):
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row[0] if row else None


def set_setting(conn, key, value):
    if value is None:
        conn.execute("DELETE FROM settings WHERE key = ?", (key,))
    else:
        conn.execute("INSERT INTO settings (key, value) VALUES (?, ?) "
                     "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, str(value)))
    conn.commit()


def connect():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(today):
    """Создаёт таблицы. Если база пустая — добавляет демо-данные."""
    conn = connect()
    conn.executescript(SCHEMA)
    migrate(conn)
    if conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
        seed(conn, today)
    conn.commit()
    conn.close()


def migrate(conn):
    """Добавляет новые колонки в уже существующую базу (на сервере)."""
    conn.executescript(SCHEMA)  # новые таблицы (например, после восстановления старой копии)
    cols = [r[1] for r in conn.execute("PRAGMA table_info(users)")]
    for col, typ in (("org_type", "TEXT"), ("bin", "TEXT"), ("org_name", "TEXT"),
                     ("tg_id", "INTEGER"), ("tg_username", "TEXT"),
                     ("bot_mode", "TEXT"), ("city", "TEXT"),
                     ("org_check", "TEXT")):  # org_check — результат проверки по госреестру (JSON)  # city — город из профиля  # bot_mode: client / owner — какое меню показывать в боте
        if col not in cols:
            conn.execute(f"ALTER TABLE users ADD COLUMN {col} {typ}")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_bin ON users(bin)")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_tg ON users(tg_id)")


def add_user(conn, phone, name, password, role, org_type=None, bin=None, org_name=None):
    cur = conn.execute(
        """INSERT INTO users (phone, name, password_hash, role, org_type, bin, org_name)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (phone, name, generate_password_hash(password), role, org_type, bin, org_name),
    )
    return cur.lastrowid


def seed(conn, today):
    add_user(conn, "77000000000", "Администратор", "admin123", "admin")
    owner = add_user(conn, "77010000001", "Владелец (демо)", "owner123", "owner",
                     "ТОО", "150540001233", "ТОО «Демо Авто»")
    add_user(conn, "77020000002", "Клиент (демо)", "client123", "client")

    S = lambda *pairs: json.dumps([{"name": n, "price": p} for n, p in pairs], ensure_ascii=False)
    stations = [
        ("Мотор-Сервис", "Алматы", "пр. Абая, 120", "+7 701 111 22 33", 43.2389, 76.8897, 9, 21, 3,
         S(("ТО и замена масла", 8000), ("Диагностика", 5000), ("Ремонт ходовой", 15000), ("Шиномонтаж", 6000))),
        ("АКПП-Мастер", "Алматы", "ул. Толе би, 286", "+7 701 222 33 44", 43.2470, 76.8520, 9, 20, 1,
         S(("Ремонт АКПП", 60000), ("Замена масла в АКПП", 25000), ("Диагностика", 5000))),
        ("Гараж №1", "Астана", "пр. Мангилик Ел, 30", "+7 702 333 44 55", 51.1280, 71.4300, 8, 20, 2,
         S(("Шиномонтаж", 6000), ("Развал-схождение", 9000), ("Ремонт ходовой", 15000))),
        ("ЭлектроАвто", "Шымкент", "ул. Тауке хана, 15", "+7 705 444 55 66", 42.3170, 69.5900, 10, 19, 1,
         S(("Автоэлектрика", 7000), ("Диагностика", 5000), ("Установка сигнализации", 30000))),
        ("Кузов-Про", "Караганда", "пр. Бухар Жырау, 50", "+7 707 555 66 77", 49.8050, 73.0900, 9, 18, 2,
         S(("Кузовной ремонт", 40000), ("Покраска элемента", 35000), ("Полировка", 20000))),
        ("Быстрый Пит-стоп", "Актобе", "пр. Абилкайыр хана, 60", "+7 708 666 77 88", 50.2840, 57.1660, 0, 24, 4,
         S(("ТО и замена масла", 8000), ("Шиномонтаж", 6000), ("Мойка", 3000), ("Диагностика", 5000))),
        ("Нефтяник Авто", "Атырау", "ул. Сатпаева, 20", "+7 701 777 88 99", 47.1050, 51.9200, 9, 20, 2,
         S(("ТО и замена масла", 9000), ("Ремонт двигателя", 80000), ("Диагностика", 6000))),
        ("Иртыш Сервис", "Павлодар", "ул. Торайгырова, 64", "+7 702 888 99 00", 52.2870, 76.9670, 9, 19, 2,
         S(("Шиномонтаж", 5000), ("Ремонт ходовой", 14000), ("Автоэлектрика", 7000))),
    ]
    ids = []
    for st in stations:
        cur = conn.execute(
            """INSERT INTO stations (owner_id, name, city, address, phone, lat, lng,
               open_hour, close_hour, boxes, services, approved)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)""",
            (owner, *st),
        )
        ids.append((cur.lastrowid, st[6], st[7], st[8]))  # id, открытие, закрытие, боксы

    # Случайные записи «других клиентов» на неделю вперёд, чтобы было видно занятость
    rnd = random.Random(42)
    for station_id, open_h, close_h, boxes in ids:
        for d in range(7):
            day = (today + timedelta(days=d)).isoformat()
            for hour in range(max(open_h, 8), min(close_h, 22)):
                for _ in range(boxes):
                    if rnd.random() < 0.35:
                        conn.execute(
                            """INSERT INTO bookings (station_id, user_id, date, hour, service, note, status)
                               VALUES (?, NULL, ?, ?, 'Демо-запись', 'клиент с улицы', 'confirmed')""",
                            (station_id, day, hour),
                        )
