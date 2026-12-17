// Панель администратора площадки

const el = id => document.getElementById(id);
const ROLE_NAMES = { client: "Клиент", owner: "Владелец СТО", admin: "Администратор" };

async function loadStats() {
  const s = await api("/api/admin/stats");
  el("stats").innerHTML = `
    <div class="stat"><b>${s.users}</b>пользователей</div>
    <div class="stat"><b>${s.stations}</b>СТО всего</div>
    <div class="stat accent"><b>${s.pending}</b>ждут проверки</div>
    <div class="stat"><b>${s.bookings_today}</b>записей сегодня</div>`;
}

async function loadStations() {
  const list = await api("/api/admin/stations");
  el("tab-stations").innerHTML = `
    <table>
      <thead><tr><th>СТО</th><th>Город, адрес</th><th>Владелец</th><th>Услуги</th><th>Статус</th><th></th></tr></thead><tbody>
      ${list.map(s => `
        <tr>
          <td data-label="СТО"><b>${esc(s.name)}</b><br><span class="muted small">📞 ${esc(s.phone)} · ${hoursText(s)} · боксов: ${s.boxes}</span></td>
          <td data-label="Адрес">${esc(s.city)}<br><span class="muted small">${esc(s.address)}</span></td>
          <td data-label="Владелец">${orgCell(s)}${esc(s.owner_name)}<br><span class="muted small">${formatPhone(s.owner_phone)}</span></td>
          <td data-label="Услуги" class="small">${s.services.map(x => esc(x.name)).join(", ")}</td>
          <td data-label="Статус" style="white-space:nowrap">${s.approved
            ? '<span class="pill confirmed">Опубликовано</span>'
            : '<span class="pill new">На проверке</span>'}</td>
          <td>${s.approved
            ? `<button class="btn small outlined" onclick="approve(${s.id}, false)">Скрыть</button>`
            : `<button class="btn small green" onclick="approve(${s.id}, true)">Одобрить</button>`}</td>
        </tr>`).join("")}
    </tbody></table>`;
  wrapCells(el("tab-stations"));
}

// Содержимое ячейки — в один блок, чтобы на телефоне подпись и значение стояли ровно в 2 колонки
function wrapCells(root) {
  root.querySelectorAll("td").forEach(td => (td.innerHTML = `<div>${td.innerHTML}</div>`));
}

// Данные ИП/ТОО (БИН/ИИН админ проверяет вручную перед одобрением СТО)
function orgCell(x) {
  if (!x.bin) return "";
  const label = x.org_type === "ИП" ? "ИИН" : "БИН";
  return `<b>${esc(x.org_name)}</b><br>
    <span class="small">${esc(x.org_type)} · ${label}: <span class="nowrap">${esc(x.bin)}</span></span><br>
    ${x.org_check ? `<span class="small org-check">${esc(x.org_check)}</span><br>` : ""}`;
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
      <thead><tr><th>Имя</th><th>Телефон</th><th>ИП/ТОО</th><th>Регистрация</th><th>Роль</th><th>Пароль</th></tr></thead><tbody>
      ${list.map(u => `
        <tr>
          <td data-label="Имя"><b>${esc(u.name)}</b></td>
          <td data-label="Телефон">${formatPhone(u.phone)}${u.tg_username ? `<br><span class="muted small">@${esc(u.tg_username)}</span>` : u.tg_id ? '<br><span class="muted small">Telegram</span>' : ""}</td>
          <td data-label="ИП/ТОО" class="small">${orgCell(u) || '<span class="muted">—</span>'}</td>
          <td data-label="Регистрация" class="small">${esc(u.created_at.slice(0, 10))}</td>
          <td data-label="Роль">
            <select onchange="setRole(${u.id}, this.value)" ${u.id === ME.id ? "disabled" : ""} style="width:auto">
              ${Object.entries(ROLE_NAMES).map(([k, v]) =>
                `<option value="${k}" ${k === u.role ? "selected" : ""}>${v}</option>`).join("")}
            </select>
            ${u.tg_id && u.role !== "admin" && u.id !== ME.id
              ? `<br><button class="btn small text" onclick="resetRole(${u.id}, '${esc(u.name).replace(/'/g, "")}')">Сбросить выбор роли</button>` : ""}
          </td>
          <td data-label="Пароль">${u.id === ME.id ? "" :
            `<button class="btn small text" onclick="resetPassword(${u.id}, '${esc(u.name).replace(/'/g, "")}')">Сбросить</button>`}</td>
        </tr>`).join("")}
    </tbody></table>`;
  wrapCells(el("tab-users"));
}

// Временный пароль для тех, у кого нет Telegram (с Telegram пользователь восстановит сам по коду)
async function resetPassword(id, name) {
  if (!confirm(`Выдать временный пароль пользователю ${name}? Старый пароль перестанет работать.`)) return;
  try {
    const r = await api(`/api/admin/users/${id}/password`, "POST");
    prompt("Временный пароль — передайте его пользователю. Он сможет сменить его в «Мои записи»:", r.password);
  } catch (err) {
    showToast(err.message);
  }
}

// Пользователь ошибся с ролью в боте: сбрасываем, на /start он выберет заново
async function resetRole(id, name) {
  if (!confirm(`Сбросить роль пользователю ${name}? На /start в боте он выберет её заново.`)) return;
  try {
    const r = await api(`/api/admin/users/${id}/reset-role`, "POST");
    showToast(r.message);
    loadUsers();
  } catch (err) {
    showToast(err.message);
  }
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
