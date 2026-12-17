// Страница клиента: карта, список СТО, запись

let STATIONS = [];
let NOW = null; // текущие дата и час по Казахстану (от сервера)
const markers = {}; // id СТО → маркер на карте

// Иконки в статичной разметке
document.getElementById("search-ico").setAttribute("d", ICONS.search);
document.querySelectorAll("label.chip .chk").forEach(c => (c.outerHTML = icon("check")));
document.getElementById("modal-close").innerHTML = icon("close");

// ----- Карта -----
const map = L.map("map").setView([48.0, 67.5], 5);
L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
  maxZoom: 18,
  attribution: "© OpenStreetMap"
}).addTo(map);
map.setMaxBounds([[38, 44], [58, 90]]);

const COLORS = { free: "#1f6c34", busy: "#ba1a1a", closed: "#85746a" };
function markerIcon(code) {
  return L.divIcon({
    className: "",
    html: `<div style="width:18px;height:18px;border-radius:50%;background:${COLORS[code]};border:3px solid #fff;box-shadow:0 1px 4px rgba(0,0,0,.4)"></div>`,
    iconSize: [18, 18],
    iconAnchor: [9, 9]
  });
}

// ----- Фильтры -----
const el = id => document.getElementById(id);
let FAVS = new Set(); // id избранных СТО
["city", "service", "free-only", "fav-only"].forEach(id => el(id).addEventListener("change", render));
el("search").addEventListener("input", render);

async function load() {
  const data = await api("/api/stations");
  STATIONS = data.stations;
  NOW = data.now;
  if (ME) {
    FAVS = new Set(await api("/api/favorites").catch(() => []));
    el("fav-chip").hidden = false;
  }

  fillSelect(el("city"), [...new Set(STATIONS.map(s => s.city))].sort());
  // При первом открытии — город из профиля (задаётся в боте: 👤 Профиль)
  if (!load.done && ME && ME.city && [...el("city").options].some(o => o.value === ME.city)) el("city").value = ME.city;
  load.done = true;
  fillSelect(el("service"), [...new Set(STATIONS.flatMap(s => s.services.map(x => x.name)))].sort());
  render();
}

function fillSelect(select, values) {
  const keep = select.value;
  select.length = 1; // оставляем только «Все ...»
  values.forEach(v => select.add(new Option(v, v)));
  select.value = keep;
}

function filtered() {
  const city = el("city").value;
  const service = el("service").value;
  const q = el("search").value.trim().toLowerCase();
  return STATIONS.filter(s =>
    (!city || s.city === city) &&
    (!service || s.services.some(x => x.name === service)) &&
    (!q || (s.name + " " + s.address).toLowerCase().includes(q)) &&
    (!el("free-only").checked || s.status.code === "free") &&
    (!el("fav-only").checked || FAVS.has(s.id))
  );
}

function render() {
  const list = filtered();
  el("found").textContent = "Найдено СТО: " + list.length;

  // Маркеры
  Object.values(markers).forEach(m => m.remove());
  list.forEach(s => {
    const m = L.marker([s.lat, s.lng], { icon: markerIcon(s.status.code) }).addTo(map);
    m.bindPopup(`
      <div class="popup-title">${esc(s.name)}</div>
      <div class="muted" style="margin-bottom:8px">${esc(s.city)}, ${esc(s.address)}</div>
      <span class="status ${s.status.code}">${esc(s.status.text)}</span>
      <div class="popup-actions">
        <button class="btn small secondary" onclick="showCard(${s.id})">Подробнее</button>
        <button class="btn small" onclick="openBooking(${s.id})">Записаться</button>
      </div>`);
    markers[s.id] = m;
  });

  // Если выбран город — приближаем карту к нему
  if (el("city").value && list.length) {
    map.fitBounds(L.latLngBounds(list.map(s => [s.lat, s.lng])).pad(0.3), { maxZoom: 13 });
  }

  // Карточки
  const box = el("stations");
  if (!list.length) {
    box.innerHTML = el("fav-only").checked && !FAVS.size
      ? '<p class="muted empty">В избранном пока пусто. Нажмите ☆ на карточке СТО, чтобы добавить.</p>'
      : '<p class="muted empty">Ничего не найдено. Попробуйте изменить фильтры.</p>';
    return;
  }
  box.innerHTML = list.map(s => `
    <div class="card" id="card-${s.id}">
      <div class="card-head">
        <span class="avatar-lg">${icon("car_repair")}</span>
        <div>
          <h3>${esc(s.name)}</h3>
          <div class="muted small">${esc(s.city)}</div>
        </div>
        <button class="icon-btn state fav-btn ${FAVS.has(s.id) ? "on" : ""}" onclick="toggleFav(${s.id})"
          title="${FAVS.has(s.id) ? "Убрать из избранного" : "В избранное"}" aria-label="Избранное">
          ${icon(FAVS.has(s.id) ? "star-fill" : "star")}</button>
      </div>
      <span class="status ${s.status.code}">${esc(s.status.text)}</span>
      <div class="meta">
        <div class="meta-line">${icon("location_on")}<span>${esc(s.address)}</span></div>
        <div class="meta-line">${icon("schedule")}<span>${hoursText(s)}</span></div>
        <div class="meta-line">${icon("call")}<a href="tel:${esc(s.phone.replace(/\s/g, ""))}">${esc(s.phone)}</a></div>
      </div>
      <div class="tags">${s.services.map(x =>
        `<span class="tag">${esc(x.name)}<b>от ${formatPrice(x.price)}</b></span>`).join("")}</div>
      <div class="card-actions">
        <button class="btn outlined" onclick="showOnMap(${s.id})">${icon("map")}На карте</button>
        <button class="btn" onclick="openBooking(${s.id})">Записаться</button>
      </div>
    </div>`).join("");
}

async function toggleFav(id) {
  if (!ME) return goLogin();
  const on = !FAVS.has(id);
  try {
    await api(`/api/favorites/${id}`, "POST", { on });
    on ? FAVS.add(id) : FAVS.delete(id);
    haptic();
    showToast(on ? "Добавлено в избранное" : "Убрано из избранного");
    render();
  } catch (err) {
    showToast(err.message);
  }
}

function showOnMap(id) {
  const s = STATIONS.find(x => x.id === id);
  map.setView([s.lat, s.lng], 15);
  markers[id].openPopup();
  window.scrollTo({ top: 0, behavior: "smooth" });
}

function showCard(id) {
  const card = el("card-" + id);
  document.querySelectorAll(".card.highlight").forEach(c => c.classList.remove("highlight"));
  card.classList.add("highlight");
  card.scrollIntoView({ behavior: "smooth", block: "center" });
}

// ----- Запись -----
let current = { station: null, date: null, hour: null };

function openBooking(id) {
  if (!ME) return goLogin();
  const s = STATIONS.find(x => x.id === id);
  current = { station: s, date: NOW.date, hour: null };
  el("m-name").textContent = s.name;
  el("m-address").textContent = s.city + ", " + s.address + " · " + hoursText(s) + " · " + s.phone;
  el("m-desc").textContent = s.description || "";
  el("m-error").textContent = "";

  const sel = el("m-service");
  sel.innerHTML = '<option value="">Выберите услугу</option>' +
    s.services.map(x => `<option value="${esc(x.name)}">${esc(x.name)} — от ${formatPrice(x.price)}</option>`).join("");
  const wanted = el("service").value;
  if (s.services.some(x => x.name === wanted)) sel.value = wanted;

  // Номер спрашиваем только у тех, кто вошёл через Telegram и ещё не указал его
  el("m-phone-box").hidden = !!ME.phone;
  el("m-share-phone").hidden = !(IN_TG && TG.requestContact);

  renderDates();
  renderSlots();
  el("modal").hidden = false;
  if (IN_TG) TG.BackButton.show();
}

function closeModal() {
  el("modal").hidden = true;
  if (IN_TG) TG.BackButton.hide();
}
el("modal-close").addEventListener("click", closeModal);
el("modal").addEventListener("click", e => { if (e.target === el("modal")) closeModal(); });
if (IN_TG) TG.BackButton.onClick(closeModal); // системная кнопка «Назад» в Telegram

// Кнопка «Поделиться номером»: Telegram сам отправит номер боту, а мы потом заберём его с сервера
el("m-share-phone").addEventListener("click", () => {
  TG.requestContact(async ok => {
    if (!ok) return;
    for (let i = 0; i < 10; i++) {           // ждём, пока бот получит номер (обычно 1–2 секунды)
      await new Promise(r => setTimeout(r, 700));
      const me = await api("/api/me").catch(() => null);
      if (me && me.phone) {
        ME = me;
        el("m-phone-box").hidden = true;
        haptic();
        return showToast("Номер сохранён: " + formatPhone(me.phone));
      }
    }
    showToast("Номер пока не пришёл — введите его вручную");
  });
});

function renderDates() {
  const box = el("m-dates");
  box.innerHTML = "";
  for (let i = 0; i < 14; i++) {
    const key = addDays(NOW.date, i);
    const b = document.createElement("button");
    b.type = "button";
    b.className = "chip" + (key === current.date ? " active" : "");
    b.textContent = (i === 0 ? "Сегодня" : i === 1 ? "Завтра" : dayName(key)) + " " + key.slice(8) + "." + key.slice(5, 7);
    b.onclick = () => { current.date = key; current.hour = null; renderDates(); renderSlots(); };
    box.appendChild(b);
  }
}

async function renderSlots() {
  const box = el("m-slots");
  box.innerHTML = '<span class="muted small">Загрузка...</span>';
  const data = await api(`/api/stations/${current.station.id}/slots?date=${current.date}`);
  if (!data.slots.some(s => s.free)) {
    box.innerHTML = '<span class="hint">На этот день свободного времени нет — выберите другую дату</span>';
    return;
  }
  box.innerHTML = "";
  data.slots.forEach(slot => {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "slot " + (slot.free ? "free" : "taken") + (slot.hour === current.hour ? " selected" : "");
    b.textContent = pad(slot.hour) + ":00";
    b.disabled = !slot.free;
    b.title = slot.free ? `Свободно боксов: ${data.boxes - slot.taken}` : "Занято";
    b.onclick = () => { current.hour = slot.hour; renderSlots(); };
    box.appendChild(b);
  });
}

el("booking-form").addEventListener("submit", async e => {
  e.preventDefault();
  const form = e.target;
  const errBox = el("m-error");
  if (!el("m-service").value) return (errBox.textContent = "Выберите услугу");
  if (current.hour === null) return (errBox.textContent = "Выберите время");
  try {
    await api("/api/bookings", "POST", {
      station_id: current.station.id,
      date: current.date,
      hour: current.hour,
      service: el("m-service").value,
      car: form.car.value,
      note: form.note.value,
      phone: form.phone.value
    });
    if (!ME.phone && form.phone.value) ME = await api("/api/me");
    form.reset();
    closeModal();
    haptic();
    showToast(`Готово! Вы записаны на ${formatDate(current.date)} в ${pad(current.hour)}:00. Статус — в «Мои записи».`);
    load();
  } catch (err) {
    errBox.textContent = err.message;
    haptic("error");
    renderSlots();
  }
});

// ----- Старт -----
initHeader("index").then(load);
// Обновляем статусы каждую минуту
setInterval(load, 60000);
