// ===== Хранилище записей (пока в браузере, localStorage) =====
function loadBookings() {
  return JSON.parse(localStorage.getItem("bookings") || "[]");
}
function saveBookings(list) {
  localStorage.setItem("bookings", JSON.stringify(list));
}

// ===== Вспомогательные функции =====
function pad(n) { return String(n).padStart(2, "0"); }

// Дата в формате "2026-12-10"
function dateKey(d) {
  return d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate());
}

function formatDate(key) {
  const [y, m, d] = key.split("-");
  return d + "." + m + "." + y;
}

// Имитация занятости другими клиентами: «случайное», но всегда одинаковое
// число для одной и той же СТО, даты и часа.
function fakeTaken(stationId, day, hour) {
  let seed = stationId * 1000 + hour * 37;
  for (const ch of day) seed = (seed * 31 + ch.charCodeAt(0)) % 100000;
  return seed % 100;
}

// Сколько боксов занято в конкретный час
function takenBoxes(station, day, hour) {
  const fake = Math.floor((fakeTaken(station.id, day, hour) / 100) * (station.boxes + 1));
  const mine = loadBookings().filter(
    b => b.stationId === station.id && b.date === day && b.hour === hour
  ).length;
  return Math.min(station.boxes, fake + mine);
}

function isSlotFree(station, day, hour) {
  return takenBoxes(station, day, hour) < station.boxes;
}

// Статус СТО прямо сейчас
function currentStatus(station) {
  const now = new Date();
  const hour = now.getHours();
  const day = dateKey(now);
  if (hour < station.open || hour >= station.close) {
    return { cls: "closed", text: "Закрыто сейчас" };
  }
  const free = station.boxes - takenBoxes(station, day, hour);
  if (free > 0) {
    return { cls: "free", text: "Свободно боксов: " + free + " из " + station.boxes };
  }
  // ищем ближайший свободный час сегодня
  for (let h = hour + 1; h < station.close; h++) {
    if (isSlotFree(station, day, h)) {
      return { cls: "busy", text: "Занято, ближайшее окно в " + pad(h) + ":00" };
    }
  }
  return { cls: "busy", text: "Занято до конца дня" };
}

function hoursText(s) {
  return s.open === 0 && s.close === 24 ? "Круглосуточно" : pad(s.open) + ":00–" + pad(s.close) + ":00";
}

function showToast(text) {
  const t = document.getElementById("toast");
  t.textContent = text;
  t.hidden = false;
  setTimeout(() => (t.hidden = true), 2500);
}

// ===== Список СТО =====
const searchInput = document.getElementById("search");
const serviceFilter = document.getElementById("service-filter");
const freeOnly = document.getElementById("free-only");

// Заполняем фильтр услуг
const allServices = [...new Set(STATIONS.flatMap(s => s.services))].sort();
allServices.forEach(name => {
  const opt = document.createElement("option");
  opt.value = name;
  opt.textContent = name;
  serviceFilter.appendChild(opt);
});

function renderStations() {
  const q = searchInput.value.trim().toLowerCase();
  const service = serviceFilter.value;
  const container = document.getElementById("stations");
  container.innerHTML = "";

  const list = STATIONS.filter(s => {
    if (q && !(s.name + " " + s.address).toLowerCase().includes(q)) return false;
    if (service && !s.services.includes(service)) return false;
    if (freeOnly.checked && currentStatus(s).cls !== "free") return false;
    return true;
  });

  if (list.length === 0) {
    container.innerHTML = '<p class="muted">Ничего не найдено</p>';
    return;
  }

  list.forEach(s => {
    const st = currentStatus(s);
    const card = document.createElement("div");
    card.className = "card";
    card.innerHTML = `
      <div class="card-top">
        <h3>${s.name}</h3>
        <span class="rating">★ ${s.rating}</span>
      </div>
      <p class="muted">📍 ${s.address}</p>
      <p class="muted">🕒 ${hoursText(s)} · 📞 ${s.phone}</p>
      <span class="status ${st.cls}">${st.text}</span>
      <div class="tags">${s.services.map(x => `<span class="tag">${x}</span>`).join("")}</div>
      <button class="btn">Записаться</button>
    `;
    card.querySelector(".btn").addEventListener("click", () => openModal(s));
    container.appendChild(card);
  });
}

searchInput.addEventListener("input", renderStations);
serviceFilter.addEventListener("change", renderStations);
freeOnly.addEventListener("change", renderStations);

// ===== Окно записи =====
const modal = document.getElementById("modal");
let current = { station: null, date: null, hour: null };

function openModal(station) {
  current = { station, date: dateKey(new Date()), hour: null };
  document.getElementById("m-name").textContent = station.name;
  document.getElementById("m-address").textContent = "📍 " + station.address + " · 🕒 " + hoursText(station);
  document.getElementById("m-info").textContent = "Боксов: " + station.boxes + " · Рейтинг ★ " + station.rating;

  const serviceSelect = document.getElementById("m-service");
  serviceSelect.innerHTML = '<option value="">Выберите услугу</option>' +
    station.services.map(x => `<option>${x}</option>`).join("");
  if (serviceFilter.value && station.services.includes(serviceFilter.value)) {
    serviceSelect.value = serviceFilter.value;
  }

  renderDates();
  renderSlots();
  modal.hidden = false;
}

function closeModal() { modal.hidden = true; }
document.getElementById("modal-close").addEventListener("click", closeModal);
modal.addEventListener("click", e => { if (e.target === modal) closeModal(); });

function renderDates() {
  const box = document.getElementById("m-dates");
  box.innerHTML = "";
  const names = ["Вс", "Пн", "Вт", "Ср", "Чт", "Пт", "Сб"];
  for (let i = 0; i < 7; i++) {
    const d = new Date();
    d.setDate(d.getDate() + i);
    const key = dateKey(d);
    const btn = document.createElement("button");
    btn.className = "chip" + (key === current.date ? " active" : "");
    btn.textContent = (i === 0 ? "Сегодня" : names[d.getDay()]) + " " + pad(d.getDate()) + "." + pad(d.getMonth() + 1);
    btn.addEventListener("click", () => {
      current.date = key;
      current.hour = null;
      renderDates();
      renderSlots();
    });
    box.appendChild(btn);
  }
}

function renderSlots() {
  const box = document.getElementById("m-slots");
  box.innerHTML = "";
  const s = current.station;
  const now = new Date();
  const isToday = current.date === dateKey(now);
  // Для круглосуточных показываем с 8 до 22, чтобы не было слишком много кнопок
  const from = s.open === 0 && s.close === 24 ? 8 : s.open;
  const to = s.open === 0 && s.close === 24 ? 22 : s.close;

  for (let h = from; h < to; h++) {
    const past = isToday && h <= now.getHours();
    const free = !past && isSlotFree(s, current.date, h);
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "slot " + (free ? "free" : "taken") + (current.hour === h ? " selected" : "");
    btn.textContent = pad(h) + ":00";
    btn.disabled = !free;
    btn.addEventListener("click", () => {
      current.hour = h;
      renderSlots();
    });
    box.appendChild(btn);
  }
}

document.getElementById("booking-form").addEventListener("submit", e => {
  e.preventDefault();
  if (current.hour === null) {
    showToast("Выберите время");
    return;
  }
  const form = e.target;
  const list = loadBookings();
  list.push({
    id: Date.now(),
    stationId: current.station.id,
    date: current.date,
    hour: current.hour,
    service: form.service.value,
    name: form.name.value,
    phone: form.phone.value,
    car: form.car.value
  });
  saveBookings(list);
  form.reset();
  closeModal();
  showToast("Вы записаны на " + formatDate(current.date) + " в " + pad(current.hour) + ":00");
  renderStations();
  renderBookings();
});

// ===== Мои записи =====
function renderBookings() {
  const list = loadBookings().sort((a, b) => (a.date + pad(a.hour)).localeCompare(b.date + pad(b.hour)));
  document.getElementById("bookings-count").textContent = list.length;
  const box = document.getElementById("bookings-list");

  if (list.length === 0) {
    box.innerHTML = '<p class="muted">У вас пока нет записей</p>';
    return;
  }
  box.innerHTML = "";
  list.forEach(b => {
    const s = STATIONS.find(x => x.id === b.stationId);
    const el = document.createElement("div");
    el.className = "booking";
    el.innerHTML = `
      <div>
        <strong>${s.name}</strong> — ${b.service}<br>
        <span class="muted">${formatDate(b.date)} в ${pad(b.hour)}:00 · ${s.address}</span><br>
        <span class="muted small">${b.car} · ${b.name}, ${b.phone}</span>
      </div>
      <button class="btn secondary">Отменить</button>
    `;
    el.querySelector("button").addEventListener("click", () => {
      saveBookings(loadBookings().filter(x => x.id !== b.id));
      renderBookings();
      renderStations();
      showToast("Запись отменена");
    });
    box.appendChild(el);
  });
}

// ===== Переключение вкладок =====
document.querySelectorAll(".nav-btn").forEach(btn => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".nav-btn").forEach(b => b.classList.remove("active"));
    btn.classList.add("active");
    document.getElementById("view-list").hidden = btn.dataset.view !== "list";
    document.getElementById("view-bookings").hidden = btn.dataset.view !== "bookings";
  });
});

// Старт
renderStations();
renderBookings();
