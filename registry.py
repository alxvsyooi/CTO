"""Проверка организации по госреестру Казахстана (Бюро нацстатистики, stat.gov.kz).

По БИН/ИИН узнаём: есть ли организация, её название, руководителя и вид деятельности (ОКЭД).
Для СТО подходят коды 45.2 (техобслуживание и ремонт авто), 45.3 (запчасти), 45.1 и 45.4.
Решение всё равно принимает администратор — проверка только подсказывает.

Если реестр недоступен (сайт не отвечает, сменился формат), регистрация не блокируется:
результат будет «не удалось проверить».
"""
import json
import logging
import urllib.request

log = logging.getLogger("registry")

URLS = [
    "https://old.stat.gov.kz/api/juridical/counter/api/?bin={bin}&lang=ru",
    "https://stat.gov.kz/api/juridical/counter/api/?bin={bin}&lang=ru",
]
AUTO_OKED = ("452", "453", "451", "454")  # начало кода ОКЭД, связанного с автосервисом


def _get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=8) as resp:
        return resp.read().decode("utf-8", "replace")


def _pick(obj, *keys):
    for k in keys:
        if obj.get(k):
            return str(obj[k]).strip()
    return ""


def lookup(bin_code):
    """Возвращает словарь:
    status: ok (найдена, ОКЭД автосервиса) / other (найдена, другой вид деятельности) /
            notfound (реестр ответил, что такой нет) / error (не удалось проверить)
    name, oked, oked_name, director, address, text (готовая строка для админа)."""
    last_error = ""
    for url in URLS:
        try:
            raw = _get(url.format(bin=bin_code))
        except Exception as e:  # сеть, таймаут, блокировка
            last_error = str(e)
            log.warning("Реестр %s: %s", url.split("/api")[0], e)
            continue
        log.info("Реестр ответ для %s: %s", bin_code, raw[:600])
        try:
            data = json.loads(raw)
        except ValueError:
            last_error = "ответ не JSON"
            continue
        obj = data.get("obj") if isinstance(data, dict) else None
        if not obj:
            if isinstance(data, dict) and data.get("success") is not None:
                return _result("notfound")
            last_error = "неизвестный формат ответа"
            continue
        oked = _pick(obj, "okedCode", "oked", "okedcode").replace(".", "")
        second = _pick(obj, "secondOkeds", "secondOked").replace(".", "")
        codes = [oked] + [c.strip() for c in second.replace(";", ",").split(",") if c.strip()]
        is_auto = any(c.startswith(AUTO_OKED) for c in codes if c)
        return _result("ok" if is_auto else "other",
                       name=_pick(obj, "name", "nameRu", "fullName"),
                       oked=oked, oked_name=_pick(obj, "okedName", "okedNameRu"),
                       director=_pick(obj, "fio", "director", "head"),
                       address=_pick(obj, "katoAddress", "address"),
                       second_auto=is_auto and not oked.startswith(AUTO_OKED))
    return _result("error", error=last_error)


def _result(status, **kw):
    r = {"status": status, **kw}
    if status == "ok":
        r["text"] = f"✅ Реестр: {r['name']}. ОКЭД {r['oked']} — {r['oked_name']}" + \
                    (" (ремонт авто — дополнительный вид)" if kw.get("second_auto") else "")
    elif status == "other":
        r["text"] = f"⚠️ Реестр: {r['name']}. ОКЭД {r['oked']} — {r['oked_name']}. Не похоже на автосервис!"
    elif status == "notfound":
        r["text"] = "❌ В госреестре не найдена"
    else:
        r["text"] = "❔ Реестр не ответил — проверьте вручную"
    if r.get("director"):
        r["text"] += f". Руководитель: {r['director']}"
    return r
