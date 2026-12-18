"""Резервные копии базы в Telegram.

Каждый день в 04:00 (время Казахстана) бот отправляет сжатую копию базы в закрытый канал.
Канал подключается так: администратор добавляет бота в канал администратором (bot.on_chat_member).
Если канала нет — копия приходит администраторам в личку.

Восстановление: администратор пересылает файл копии боту и подтверждает кнопкой (bot.py, /restore).
"""
import gzip
import logging
import os
import shutil
import sqlite3
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone

import database
import telegram as tg

log = logging.getLogger("backup")
KZ_TZ = timezone(timedelta(hours=5))
HOUR = 4  # во сколько делать ежедневную копию
LOCK = threading.Lock()


def now_kz():
    return datetime.now(KZ_TZ)


def admin_chats(conn):
    ids = {r[0] for r in conn.execute("SELECT tg_id FROM users WHERE role = 'admin' AND tg_id IS NOT NULL")}
    return ids | tg.admin_ids()


def make_copy(folder):
    """Делает копию базы (безопасно, даже когда сайт работает) и сжимает. Возвращает путь и статистику."""
    raw = os.path.join(folder, "copy.db")
    src = database.connect()
    dst = sqlite3.connect(raw)
    src.backup(dst)
    stats = {t: dst.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
             for t in ("users", "stations", "bookings")}
    dst.close()
    src.close()
    name = f"avtoservis-{now_kz():%Y-%m-%d_%H-%M}.db.gz"
    path = os.path.join(folder, name)
    with open(raw, "rb") as f_in, gzip.open(path, "wb") as f_out:
        shutil.copyfileobj(f_in, f_out)
    return path, stats


def send_backup(reason="Ежедневная копия"):
    """Отправляет копию в канал (или админам). Возвращает куда отправлено: 'channel', 'admins' или None."""
    if not tg.ENABLED:
        return None
    with LOCK:
        conn = database.connect()
        try:
            folder = tempfile.mkdtemp(prefix="backup-")
            try:
                path, st = make_copy(folder)
                size = os.path.getsize(path) / 1024
                caption = (f"💾 <b>{reason}</b>\n{now_kz():%d.%m.%Y %H:%M}\n\n"
                           f"Пользователей: {st['users']}\nСТО: {st['stations']}\nЗаписей: {st['bookings']}\n"
                           f"Размер: {size:.0f} КБ\n\n"
                           "Восстановить: переслать этот файл боту (только админ).")
                chat = database.get_setting(conn, "backup_chat")
                where = None
                if chat and tg.send_document(chat, path, caption):
                    where = "channel"
                else:
                    if chat:
                        caption += "\n\n⚠️ В канал отправить не удалось — проверьте, что бот там администратор."
                    for admin in admin_chats(conn):
                        if tg.send_document(admin, path, caption):
                            where = "admins"
                if where:
                    database.set_setting(conn, "last_backup", now_kz().date().isoformat())
                    log.info("Резервная копия отправлена (%s)", where)
                else:
                    log.warning("Резервную копию отправить не удалось")
                return where
            finally:
                shutil.rmtree(folder, ignore_errors=True)
        finally:
            conn.close()


def send_backup_async(reason="Ежедневная копия"):
    threading.Thread(target=send_backup, args=(reason,), daemon=True).start()


def scheduler():
    """Раз в минуту проверяет, пора ли делать копию. При ошибке повторяет не чаще раза в 30 минут."""
    last_try = 0
    while True:
        time.sleep(60)
        try:
            now = now_kz()
            if now.hour < HOUR or time.time() - last_try < 1800:
                continue
            conn = database.connect()
            done = database.get_setting(conn, "last_backup")
            conn.close()
            if done != now.date().isoformat():
                last_try = time.time()
                send_backup()
        except Exception:
            log.exception("Ошибка резервного копирования")


def start():
    if tg.ENABLED:
        threading.Thread(target=scheduler, daemon=True).start()


def restore(data):
    """Восстанавливает базу из присланного файла (.db.gz или .db).
    Возвращает (True, статистика) или (False, причина)."""
    try:
        if data[:2] == b"\x1f\x8b":
            data = gzip.decompress(data)
    except Exception:
        return False, "файл повреждён (не распаковывается)"
    if not data.startswith(b"SQLite format 3\x00"):
        return False, "это не файл базы"
    folder = tempfile.mkdtemp(prefix="restore-")
    try:
        path = os.path.join(folder, "in.db")
        with open(path, "wb") as f:
            f.write(data)
        src = sqlite3.connect(path)
        try:
            if src.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                return False, "база в файле повреждена"
            tables = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            if not {"users", "stations", "bookings"} <= tables:
                return False, "в файле нет нужных таблиц"
            if not src.execute("SELECT COUNT(*) FROM users WHERE role = 'admin'").fetchone()[0]:
                return False, "в копии нет ни одного администратора"
            stats = {t: src.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                     for t in ("users", "stations", "bookings")}
            # Перед заменой — копия текущей базы, на случай если восстановили не то
            send_backup("Копия перед восстановлением")
            with LOCK:
                dst = database.connect()
                keep_chat = database.get_setting(dst, "backup_chat")
                src.backup(dst)
                database.migrate(dst)
                dst.commit()
                if keep_chat:  # канал для копий оставляем текущий
                    database.set_setting(dst, "backup_chat", keep_chat)
                dst.close()
            return True, stats
        finally:
            src.close()
    finally:
        shutil.rmtree(folder, ignore_errors=True)
