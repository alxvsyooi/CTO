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
  const links = [["index.html", "🗺️ Найти СТО", "index"]];
  if (ME) links.push(["my.html", "📋 Мои записи", "my"]);
  if (ME && (ME.role === "owner" || ME.role === "admin")) links.push(["owner.html", "🔧 Кабинет СТО", "owner"]);
  if (ME && ME.role === "admin") links.push(["admin.html", "⚙️ Админ", "admin"]);

  const header = document.createElement("header");
  header.className = "header";
  header.innerHTML = `
    <a class="logo" href="index.html">🔧 АвтоСервис KZ</a>
    <nav>
      ${links.map(([href, text, key]) =>
        `<a class="nav-btn ${key === active ? "active" : ""}" href="${href}">${text}</a>`).join("")}
      ${ME
        ? `<span class="user">${esc(ME.name)}</span><button class="nav-btn" id="logout">Выйти</button>`
        : `<a class="nav-btn" href="login.html">Войти</a>`}
    </nav>`;
  document.body.prepend(header);

  const out = document.getElementById("logout");
  if (out) out.addEventListener("click", async () => {
    await api("/api/logout", "POST");
    location.href = "index.html";
  });
  return ME;
}

// Отправляет на страницу входа и потом возвращает обратно
function goLogin() {
  location.href = "login.html?next=" + encodeURIComponent(location.pathname + location.search);
}

// Подключаем service worker — он делает сайт устанавливаемым приложением
if ("serviceWorker" in navigator) {
  navigator.serviceWorker.register("/sw.js");
}
