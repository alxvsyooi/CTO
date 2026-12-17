// Кабинет владельца СТО

const el = id => document.getElementById(id);
let STATIONS = [];
let station = null;     // выбранное СТО (null = создаём новое)
let TODAY = null;
let selectedDate = null;

async function start() {
  const me = await initHeader("owner");
  if (!me) return goLogin();
  if (me.role === "client") {
    document.querySelector("main").innerHTML = '<p class="muted">Кабинет доступен только владельцам СТО.</p>';
    return;
  }
  TODAY = (await api("/api/stations")).now.date;
  selectedDate = TODAY;
  await loadStations();
}

async function loadStations(selectId) {
  STATIONS = await api("/api/owner/stations");
  const sel = el("station-select");
  sel.innerHTML = STATIONS.map(s => `<option value="${s.id}">${esc(s.name)} (${esc(s.city)})</option>`).join("");
  sel.hidden = STATIONS.length < 2;

  if (!STATIONS.length) return newStation();
  station = STATIONS.find(s => s.id === selectId) || STATIONS.find(s => s.id === station?.id) || STATIONS[0];
  sel.value = station.id;
  showStation();
}

el("station-select").onchange = e => {
  station = STATIONS.find(s => s.id === Number(e.target.value));
  showStation();
};
el("add-station").onclick = newStation;

function showStation() {
  el("tabs").hidden = false;
  el("pending").hidden = !!station.approved;
  el("settings-title").textContent = "Данные СТО";
  fillForm(station);
  switchTab(document.querySelector("#tabs .active").dataset.tab);
  renderDates();
  loadSchedule();
}

function newStation() {
  station = null;
  el("tabs").hidden = true;
  el("pending").hidden = true;
  el("settings-title").textContent = STATIONS.length ? "Новое СТО" : "Добавьте ваше СТО";
  fillForm({ open_hour: 9, close_hour: 20, boxes: 1, services: [{ name: "", price: "" }] });
  switchTab("settings");
}

// ----- Вкладки -----
document.querySelectorAll("#tabs button").forEach(b => (b.onclick = () => switchTab(b.dataset.tab)));
function switchTab(tab) {
  document.querySelectorAll("#tabs button").forEach(b => b.classList.toggle("active", b.dataset.tab === tab));
  el("tab-schedule").hidden = tab !== "schedule";
  el("tab-settings").hidden = tab !== "settings";
  if (tab === "settings") setTimeout(() => pickMap.invalidateSize(), 50); // карта должна узнать свой размер
}

// ----- Расписание -----
function renderDates() {
  const box = el("dates");
  box.innerHTML = "";
  for (let i = -1; i < 14; i++) {
    const key = addDays(TODAY, i);
    const b = document.createElement("button");
    b.className = "chip" + (key === selectedDate ? " active" : "");
    b.textContent = (i === 0 ? "Сегодня" : i === -1 ? "Вчера" : dayName(key)) + " " + key.slice(8) + "." + key.slice(5, 7);
    b.onclick = () => { selectedDate = key; renderDates(); loadSchedule(); };
    box.appendChild(b);
  }
}

async function loadSchedule() {
  const data = await api(`/api/owner/stations/${station.id}/bookings?date=${selectedDate}`);
  const rows = data.hours.map(h => {
    const list = data.bookings.filter(b => b.hour === h);
    const active = list.filter(b => b.status === "new" || b.status === "confirmed").length;
    const color = active >= data.boxes ? "var(--md-error)" : active ? "var(--md-primary)" : "var(--md-success)";
    return `
      <div class="hour-row">
        <div class="time">${pad(h)}:00</div>
        <div class="load" style="color:${color}">${active} / ${data.boxes}</div>
        <div class="list">
          ${list.map(bookingLine).join("")}
          ${active < data.boxes
            ? `<div><button class="btn small text" onclick="walkIn(${h})">${icon("add")}Занять бокс</button></div>` : ""}
        </div>
      </div>`;
  });
  el("schedule").innerHTML = rows.join("");
}

function bookingLine(b) {
  const who = b.user_id
    ? esc(b.client_name) +
      (/^7\d{10}$/.test(b.client_phone || "") ? ` · <a href="tel:+${esc(b.client_phone)}">${formatPhone(b.client_phone)}</a>` : "") +
      (b.client_tg ? ` · <a href="https://t.me/${esc(b.client_tg)}" target="_blank">@${esc(b.client_tg)}</a>` : "")
    : `<span class="muted">без записи</span>`;
  const actions = [];
  if (b.status === "new") actions.push(`<button class="btn small green" onclick="setStatus(${b.id},'confirmed')">Подтвердить</button>`);
  if (b.status === "new" || b.status === "confirmed") {
    actions.push(`<button class="btn small secondary" onclick="setStatus(${b.id},'done')">Выполнено</button>`);
    actions.push(`<button class="btn small danger" onclick="setStatus(${b.id},'cancelled')">Отменить</button>`);
  }
  return `
    <div class="booking-line">
      <div class="who">
        <b>${esc(b.service)}</b> — ${who}<br>
        <span class="muted small">${[b.car, b.note].filter(Boolean).map(esc).join(" · ")}</span>
      </div>
      <span class="pill ${b.status}">${STATUS_NAMES[b.status]}</span>
      ${actions.join("")}
    </div>`;
}

async function setStatus(id, status) {
  if (status === "cancelled" && !confirm("Отменить запись?")) return;
  await api(`/api/owner/bookings/${id}/status`, "POST", { status });
  loadSchedule();
}

async function walkIn(hour) {
  const note = prompt(`Занять бокс на ${formatDate(selectedDate)} ${pad(hour)}:00.\nКомментарий (имя, телефон, авто):`, "");
  if (note === null) return;
  try {
    await api(`/api/owner/stations/${station.id}/walkin`, "POST", { date: selectedDate, hour, note });
    loadSchedule();
  } catch (err) {
    showToast(err.message);
  }
}

// ----- Форма данных СТО -----
const pickMap = L.map("pick-map").setView([48.0, 67.5], 4);
L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 18, attribution: "© OpenStreetMap" }).addTo(pickMap);
let pickMarker = null;

function setPoint(lat, lng, zoom) {
  const form = el("station-form");
  form.lat.value = lat.toFixed(6);
  form.lng.value = lng.toFixed(6);
  if (pickMarker) pickMarker.setLatLng([lat, lng]);
  else pickMarker = L.marker([lat, lng]).addTo(pickMap);
  if (zoom) pickMap.setView([lat, lng], zoom);
}
pickMap.on("click", e => setPoint(e.latlng.lat, e.latlng.lng));

function fillForm(s) {
  const form = el("station-form");
  ["name", "phone", "city", "address", "description", "open_hour", "close_hour", "boxes"].forEach(k => {
    form[k].value = s[k] ?? "";
  });
  form.lat.value = form.lng.value = "";
  if (pickMarker) { pickMarker.remove(); pickMarker = null; }
  if (s.lat) setPoint(s.lat, s.lng, 14);
  else pickMap.setView([48.0, 67.5], 4);

  el("services").innerHTML = "";
  s.services.forEach(addServiceRow);
  el("form-error").textContent = "";
}

function addServiceRow(svc = { name: "", price: "" }) {
  const row = document.createElement("div");
  row.className = "service-row";
  row.innerHTML = `
    <input placeholder="Название услуги" value="${esc(svc.name)}">
    <input placeholder="Цена от, ₸" type="number" min="0" value="${esc(svc.price)}">
    <button type="button" class="icon-btn state" title="Удалить" aria-label="Удалить">${icon("close")}</button>`;
  row.querySelector("button").onclick = () => row.remove();
  el("services").appendChild(row);
}
el("add-service").onclick = () => addServiceRow();

el("station-form").onsubmit = async e => {
  e.preventDefault();
  const form = e.target;
  if (!form.lat.value) return (el("form-error").textContent = "Поставьте точку на карте");
  const data = Object.fromEntries(new FormData(form));
  data.services = [...el("services").children].map(row => {
    const [name, price] = row.querySelectorAll("input");
    return { name: name.value, price: price.value };
  });
  try {
    if (station) {
      await api(`/api/owner/stations/${station.id}`, "PUT", data);
      showToast("Сохранено");
      loadStations(station.id);
    } else {
      const res = await api("/api/owner/stations", "POST", data);
      showToast("СТО добавлено");
      loadStations(res.id);
    }
  } catch (err) {
    el("form-error").textContent = err.message;
  }
};

start();
