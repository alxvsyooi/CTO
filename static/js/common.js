// Общие функции для всех страниц

// Запрос к серверу. Возвращает данные или выбрасывает ошибку с текстом от сервера.
async function api(url, method = "GET", body = null) {
  const opts = { method, headers: {} };
  if (body) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  const res = await fetch(url, opts);
  const data = await res.json().catch(() => null);
  if (!res.ok) {
    const err = new Error((data && data.error) || "Ошибка сервера");
    err.status = res.status;
    throw err;
  }
  return data;
}

// Экранирование текста перед вставкой в HTML (защита от вредного кода в названиях и т.п.)
function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  })[c]);
}

const pad = n => String(n).padStart(2, "0");
const formatDate = key => key.split("-").reverse().join(".");
const formatPhone = p => "+" + p[0] + " " + p.slice(1, 4) + " " + p.slice(4, 7) + " " + p.slice(7, 9) + " " + p.slice(9);
const formatPrice = n => Number(n).toLocaleString("ru-RU") + " ₸";

function hoursText(s) {
  return s.open_hour === 0 && s.close_hour === 24 ? "Круглосуточно" : pad(s.open_hour) + ":00–" + pad(s.close_hour) + ":00";
}

// Даты считаем в UTC, чтобы не мешал часовой пояс устройства
function addDays(key, n) {
  const d = new Date(key + "T00:00:00Z");
  d.setUTCDate(d.getUTCDate() + n);
  return d.toISOString().slice(0, 10);
}
function dayName(key) {
  return ["Вс", "Пн", "Вт", "Ср", "Чт", "Пт", "Сб"][new Date(key + "T00:00:00Z").getUTCDay()];
}

const STATUS_NAMES = {
  new: "Ожидает подтверждения",
  confirmed: "Подтверждена",
  done: "Выполнена",
  cancelled: "Отменена"
};

function showToast(text) {
  let t = document.getElementById("toast");
  if (!t) {
    t = document.createElement("div");
    t.id = "toast";
    t.className = "toast";
    document.body.appendChild(t);
  }
  t.textContent = text;
  t.hidden = false;
  clearTimeout(showToast.timer);
  showToast.timer = setTimeout(() => (t.hidden = true), 3000);
}

// Шапка сайта. Ссылки зависят от роли пользователя.
let ME = null;
async function initHeader(active) {
  ME = await api("/api/me").catch(() => null);
  // [адрес, иконка, текст, ключ]
  const links = [["index.html", "map", "Найти СТО", "index"]];
  if (ME) links.push(["my.html", "event_note", "Мои записи", "my"]);
  if (ME && (ME.role === "owner" || ME.role === "admin")) links.push(["owner.html", "car_repair", "Кабинет", "owner"]);
  if (ME && ME.role === "admin") links.push(["admin.html", "admin_panel_settings", "Админ", "admin"]);
  if (!ME) links.push(["login.html", "login", "Войти", "login"]);

  // Верхняя панель (top app bar)
  const header = document.createElement("header");
  header.className = "appbar";
  header.innerHTML = `
    <div class="appbar-inner">
      <a class="brand" href="index.html">
        <span class="brand-logo">${icon("car_repair-fill")}</span>
        <span class="brand-text">АвтоСервис KZ</span>
      </a>
      ${ME ? `
        <div class="user-chip">
          <span class="avatar">${esc(ME.name.trim()[0] || "?").toUpperCase()}</span>
          <span class="user-name">${esc(ME.name)}</span>
        </div>
        <button class="icon-btn state" id="logout" title="Выйти" aria-label="Выйти">${icon("logout")}</button>` : ""}
    </div>`;
  document.body.prepend(header);

  // Навигация: на телефоне снизу, на планшете/ПК — сбоку
  const nav = document.createElement("nav");
  nav.className = "nav";
  nav.innerHTML = links.map(([href, ico, text, key]) => `
    <a class="nav-item ${key === active ? "active" : ""}" href="${href}">
      <span class="indicator state">${icon(ico, "off")}${icon(ICONS[ico + "-fill"] ? ico + "-fill" : ico, "on")}</span>
      <span class="label">${text}</span>
    </a>`).join("");
  header.after(nav);

  // Тень у верхней панели при прокрутке, как в Material
  const onScroll = () => header.classList.toggle("scrolled", window.scrollY > 4);
  window.addEventListener("scroll", onScroll, { passive: true });
  onScroll();

  const out = document.getElementById("logout");
  if (out) out.addEventListener("click", async () => {
    await api("/api/logout", "POST");
    location.href = "index.html";
  });
  return ME;
}

// Заменяет <span data-icon="имя"> в разметке страницы на иконку
function fillIcons(root = document) {
  root.querySelectorAll("[data-icon]").forEach(el => (el.outerHTML = icon(el.dataset.icon)));
}
document.addEventListener("DOMContentLoaded", () => fillIcons());

// Отправляет на страницу входа и потом возвращает обратно
function goLogin() {
  location.href = "login.html?next=" + encodeURIComponent(location.pathname + location.search);
}

// Подключаем service worker — он делает сайт устанавливаемым приложением
if ("serviceWorker" in navigator) {
  navigator.serviceWorker.register("/sw.js");
}
