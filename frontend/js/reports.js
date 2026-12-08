const reports = { incidentStatus: 'all', incidentOffset: 0, unreadOnly: false, notificationOffset: 0, usagePeriod: 'day' };
const reportPageSize = 30;
const scopeLabels = { router: 'Роутер', wan: 'WAN', internet: 'Внешние проверки', icmp: 'ICMP' };
const usagePeriods = { day: '24 часа', week: '7 дней', month: '30 дней' };
let newestNotificationId;

function reportDate(value) {
  return utcDate(value)?.toLocaleString() || '—';
}

function durationLabel(value) {
  const days = Math.floor(value / 86400);
  const hours = Math.floor(value / 3600) % 24;
  const minutes = Math.floor(value / 60) % 60;
  const seconds = value % 60;
  return [
    days && `${days} д`, hours && `${hours} ч`, minutes && `${minutes} мин`, `${seconds} с`,
  ].filter(Boolean).join(' ');
}

function pager(key, hasMore) {
  const offset = reports[key];
  if (!offset && !hasMore) return '';
  return `<div class="report-pager toolbar">
    <button class="secondary" id="report-back" ${offset ? '' : 'disabled'}>Назад</button>
    <span class="muted">Страница ${Math.floor(offset / reportPageSize) + 1}</span>
    <button class="secondary" id="report-next" ${hasMore ? '' : 'disabled'}>Дальше</button>
  </div>`;
}

function bindPager(key) {
  const previous = document.querySelector('#report-back');
  const next = document.querySelector('#report-next');
  if (previous) previous.onclick = () => {
    reports[key] = Math.max(0, reports[key] - reportPageSize);
    render(state.page);
  };
  if (next) next.onclick = () => {
    reports[key] += reportPageSize;
    render(state.page);
  };
}

async function renderIncidents(revision) {
  const params = new URLSearchParams({
    status: reports.incidentStatus, offset: reports.incidentOffset, limit: reportPageSize,
  });
  const { items, has_more: hasMore } = await api('/incidents?' + params);
  if (state.revision !== revision) return;
  shell(`
    <section class="card table-wrap">
      <div class="section-heading"><h2>Обрывы и восстановление</h2></div>
      <p class="muted">Сбой записывается после двух неудачных проверок подряд. Внешние адреса проверяются с компьютера, где запущен NetScope.</p>
      <div class="toolbar">
        <label>Состояние <select id="incident-status">
          <option value="all">Все</option><option value="open">Активные</option><option value="closed">Завершённые</option>
        </select></label>
      </div>
      <table class="data-table">
        <thead><tr><th>Проверка</th><th>Объект</th><th>Начало</th><th>Окончание</th><th>Длительность</th><th>Состояние</th></tr></thead>
        <tbody>${items.map(item => `<tr>
          <td>${escapeHtml(scopeLabels[item.scope] || item.scope)}</td>
          <td>${escapeHtml(item.subject)}</td>
          <td>${reportDate(item.started_at)}</td><td>${reportDate(item.ended_at)}</td>
          <td>${durationLabel(item.duration_seconds)}</td>
          <td><span class="pill ${item.ended_at ? '' : 'warn'}">${item.ended_reason === 'removed'
            ? 'Мониторинг завершён' : item.ended_at ? 'Восстановлено' : 'Продолжается'}</span></td>
        </tr>`).join('') || '<tr><td colspan="6">По этому фильтру обрывов пока нет.</td></tr>'}</tbody>
      </table>
      ${pager('incidentOffset', hasMore)}
    </section>`);
  const filter = document.querySelector('#incident-status');
  filter.value = reports.incidentStatus;
  filter.onchange = () => {
    reports.incidentStatus = filter.value;
    reports.incidentOffset = 0;
    render('events');
  };
  bindPager('incidentOffset');
}

function paintNotificationBadge(count) {
  const badge = document.querySelector('#notification-count');
  badge.hidden = !count;
  badge.textContent = count > 99 ? '99+' : count;
  badge.setAttribute('aria-label', `Непрочитанных оповещений: ${count}`);
}

async function pollNotifications() {
  try {
    const data = await api('/notifications?limit=1');
    paintNotificationBadge(data.unread);
    const latest = data.items[0];
    if (latest && newestNotificationId !== undefined && latest.id > newestNotificationId && !latest.acknowledged) {
      showToast(latest.message);
    }
    if (latest) newestNotificationId = Math.max(latest.id, newestNotificationId || 0);
  } catch {
    // An unavailable API should not interrupt the current view.
  }
}

async function renderNotifications(revision) {
  const query = new URLSearchParams({
    unread_only: reports.unreadOnly, offset: reports.notificationOffset, limit: reportPageSize,
  });
  const { items, unread, has_more: hasMore } = await api('/notifications?' + query);
  if (state.revision !== revision) return;
  paintNotificationBadge(unread);
  shell(`
    <section class="card table-wrap">
      <div class="section-heading"><h2>Оповещения</h2><span>Непрочитанных: ${unread}</span></div>
      <div class="toolbar"><label class="report-checkbox">
        <input type="checkbox" id="notifications-unread" ${reports.unreadOnly ? 'checked' : ''}> Только непрочитанные
      </label></div>
      <table class="data-table">
        <thead><tr><th>Время</th><th>Уровень</th><th>Событие</th><th>Прочитано</th></tr></thead>
        <tbody>${items.map(item => `<tr class="${item.acknowledged ? '' : 'notification-unread'}">
          <td>${reportDate(item.created_at)}</td>
          <td><span class="pill ${item.severity === 'INFO' ? '' : 'warn'}">${escapeHtml(item.severity)}</span></td>
          <td>${escapeHtml(item.message)}</td>
          <td>${item.acknowledged ? '<span class="muted">Да</span>'
            : `<button class="secondary" type="button" data-notification="${item.id}">Отметить</button>`}</td>
        </tr>`).join('') || '<tr><td colspan="4">Оповещений по этому фильтру пока нет.</td></tr>'}</tbody>
      </table>
      ${pager('notificationOffset', hasMore)}
    </section>`);
  document.querySelector('#notifications-unread').onchange = event => {
    reports.unreadOnly = event.target.checked;
    reports.notificationOffset = 0;
    render('alerts');
  };
  for (const button of document.querySelectorAll('[data-notification]')) {
    button.onclick = async () => {
      button.disabled = true;
      try {
        await api(`/notifications/${button.dataset.notification}/read`, { method: 'PATCH' });
        if (state.page === 'alerts') {
          if (reports.unreadOnly && items.length === 1 && !hasMore) {
            reports.notificationOffset = Math.max(0, reports.notificationOffset - reportPageSize);
          }
          await render('alerts');
        } else {
          await pollNotifications();
        }
      } catch (error) {
        showToast(error.message);
      } finally {
        button.disabled = false;
      }
    };
  }
  bindPager('notificationOffset');
}

async function exportUsage(params) {
  const response = await fetch(API + '/usage.csv?' + params, { headers });
  if (!response.ok) throw new Error('Не удалось выгрузить отчёт');
  const url = URL.createObjectURL(await response.blob());
  const link = document.createElement('a');
  link.href = url;
  link.download = `netscope-usage-${params.get('period')}.csv`;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

async function renderUsage(revision) {
  const { routers, selected } = await selectedRouter();
  if (state.revision !== revision) return;
  if (!selected) {
    shell('<div class="empty">Добавьте роутер в разделе Routers.</div>');
    return;
  }
  const params = new URLSearchParams({ router_id: selected.id, period: reports.usagePeriod });
  const report = await api('/usage?' + params);
  if (state.revision !== revision) return;

  shell(`
    <div class="toolbar monitoring-controls">
      ${routers.length > 1 ? '<label>Роутер <select id="usage-router"></select></label>' : ''}
      <label>Период <select id="usage-period"></select></label>
      <button class="secondary" type="button" id="usage-export">Скачать CSV</button>
    </div>
    <div class="grid stats report-stats">
      ${trafficVolumeCards(report.wan, `WAN · ${usagePeriods[reports.usagePeriod]}`)}
    </div>
    <section class="card telemetry-block table-wrap">
      <div class="section-heading"><h2>Расход по устройствам</h2><span>${reportDate(report.started_at)} — ${reportDate(report.ended_at)}</span></div>
      <p class="muted">Устройства отсортированы по учтённому объёму. Учитываются изменения счётчиков между сохранёнными замерами внутри периода.</p>
      <table class="data-table">
        <thead><tr><th>Устройство</th><th>IP / MAC</th><th>Скачано</th><th>Отдано</th></tr></thead>
        <tbody>${report.devices.map(device => `<tr>
          <td><b>${escapeHtml(device.name)}</b></td>
          <td>${escapeHtml(device.ip_address || '—')}<br><small class="muted">${escapeHtml(device.mac_address || '—')}</small></td>
          <td>${formatBytes(device.download_bytes)}</td>
          <td>${formatBytes(device.upload_bytes)}</td>
        </tr>`).join('') || '<tr><td colspan="4">Устройств пока нет.</td></tr>'}</tbody>
      </table>
    </section>`);
  const router = document.querySelector('#usage-router');
  if (router) {
    for (const item of routers) router.add(new Option(`${item.name} · ${item.host}`, item.id));
    router.value = selected.id;
    router.onchange = () => {
      state.routerId = Number(router.value);
      state.deviceId = null;
      render('usage');
    };
  }
  const period = document.querySelector('#usage-period');
  for (const [value, title] of Object.entries(usagePeriods)) period.add(new Option(title, value));
  period.value = reports.usagePeriod;
  period.onchange = () => {
    reports.usagePeriod = period.value;
    render('usage');
  };
  const button = document.querySelector('#usage-export');
  button.onclick = async () => {
    button.disabled = true;
    try {
      await exportUsage(params);
    } catch (error) {
      showToast(error.message);
    } finally {
      button.disabled = false;
    }
  };
}
