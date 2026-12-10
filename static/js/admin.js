// Панель администратора площадки

const el = id => document.getElementById(id);
const ROLE_NAMES = { client: "Клиент", owner: "Владелец СТО", admin: "Администратор" };

async function loadStats() {
  const s = await api("/api/admin/stats");
  el("stats").innerHTML = `
    <div class="stat"><b>${s.users}</b>пользователей</div>
    <div class="stat"><b>${s.stations}</b>СТО всего</div>
    <div class="stat"><b style="color:#c26100">${s.pending}</b>ждут проверки</div>
    <div class="stat"><b>${s.bookings_today}</b>записей сегодня</div>`;
}

async function loadStations() {
  const list = await api("/api/admin/stations");
  el("tab-stations").innerHTML = `
    <table>
      <tr><th>СТО</th><th>Город, адрес</th><th>Владелец</th><th>Услуги</th><th>Статус</th><th></th></tr>
      ${list.map(s => `
        <tr>
          <td><b>${esc(s.name)}</b><br><span class="muted small">📞 ${esc(s.phone)} · ${hoursText(s)} · боксов: ${s.boxes}</span></td>
          <td>${esc(s.city)}<br><span class="muted small">${esc(s.address)}</span></td>
          <td>${orgCell(s)}${esc(s.owner_name)}<br><span class="muted small">${formatPhone(s.owner_phone)}</span></td>
          <td class="small">${s.services.map(x => esc(x.name)).join(", ")}</td>
          <td>${s.approved
            ? '<span class="pill confirmed">Опубликовано</span>'
            : '<span class="pill new">На проверке</span>'}</td>
          <td>${s.approved
            ? `<button class="btn small secondary" onclick="approve(${s.id}, false)">Скрыть</button>`
            : `<button class="btn small green" onclick="approve(${s.id}, true)">Одобрить</button>`}</td>
        </tr>`).join("")}
    </table>`;
}

// Данные ИП/ТОО (БИН/ИИН админ проверяет вручную перед одобрением СТО)
function orgCell(x) {
  if (!x.bin) return "";
  const label = x.org_type === "ИП" ? "ИИН" : "БИН";
  return `<b>${esc(x.org_name)}</b><br>
    <span class="small">${esc(x.org_type)} · ${label}: ${esc(x.bin)}</span><br>`;
}

async function approve(id, approved) {
  await api(`/api/admin/stations/${id}/approve`, "POST", { approved });
  loadStations();
  loadStats();
}

async function loadUsers() {
  const list = await api("/api/admin/users");
  el("tab-users").innerHTML = `
    <table>
      <tr><th>Имя</th><th>Телефон</th><th>ИП/ТОО</th><th>Регистрация</th><th>Роль</th></tr>
      ${list.map(u => `
        <tr>
          <td>${esc(u.name)}</td>
          <td>${formatPhone(u.phone)}</td>
          <td class="small">${orgCell(u) || '<span class="muted">—</span>'}</td>
          <td class="small">${esc(u.created_at.slice(0, 10))}</td>
          <td>
            <select onchange="setRole(${u.id}, this.value)" ${u.id === ME.id ? "disabled" : ""} style="width:auto">
              ${Object.entries(ROLE_NAMES).map(([k, v]) =>
                `<option value="${k}" ${k === u.role ? "selected" : ""}>${v}</option>`).join("")}
            </select>
          </td>
        </tr>`).join("")}
    </table>`;
}

async function setRole(id, role) {
  try {
    await api(`/api/admin/users/${id}/role`, "POST", { role });
    showToast("Роль изменена");
  } catch (err) {
    showToast(err.message);
    loadUsers();
  }
}

document.querySelectorAll("#tabs button").forEach(b => {
  b.onclick = () => {
    document.querySelectorAll("#tabs button").forEach(x => x.classList.toggle("active", x === b));
    el("tab-stations").hidden = b.dataset.tab !== "stations";
    el("tab-users").hidden = b.dataset.tab !== "users";
  };
});

initHeader("admin").then(me => {
  if (!me) return goLogin();
  if (me.role !== "admin") {
    document.querySelector("main").innerHTML = '<p class="muted">Нет доступа.</p>';
    return;
  }
  loadStats();
  loadStations();
  loadUsers();
});
