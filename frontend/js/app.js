const API = '/api';
const headers = { Authorization: 'Bearer netscope-local-token', 'Content-Type': 'application/json' };
const state = { page: 'dashboard', routerId: null, deviceId: null, period: 'all', search: '', revision: 0 };
const periods = { all: 'Всё время', 30: '30 минут', 15: '15 минут', 5: '5 минут', 1: '1 минута' };
const charts = [];
let toastTimer;

async function api(path, options = {}) {
  const response = await fetch(API + path, { headers, ...options });
  if (!response.ok) throw new Error(await response.text());
  return response.status === 204 ? null : response.json();
}

function fmt(value, unit = '') {
  if (value == null) return 'N/A';
  if (unit !== 'bps') return String(value) + unit;
  if (value < 1e3) return value.toFixed(0) + ' bps';
  if (value < 1e6) return (value / 1e3).toFixed(1) + ' Kbps';
  return (value / 1e6).toFixed(2) + ' Mbps';
}

function formatBytes(value) {
  if (value == null) return 'N/A';
  let unit = 0;
  const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB', 'PiB'];
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit++;
  }
  return value.toFixed(unit ? 1 : 0) + ' ' + units[unit];
}

function escapeHtml(value) {
  const replacements = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
  return String(value ?? '').replace(/[&<>"']/g, character => replacements[character]);
}

function utcDate(timestamp) {
  if (!timestamp) return null;
  const hasZone = /(?:Z|[+-]\d{2}:\d{2})$/.test(timestamp);
  return new Date(hasZone ? timestamp : timestamp + 'Z');
}

function card(label, value, caption, icon) {
  return `<div class="card stat-card">
    <div class="stat-label">${label}<i data-lucide="${icon}"></i></div>
    <div class="stat-value">${value}</div>
    <div class="stat-sub">${caption}</div>
  </div>`;
}

function shell(html) {
  for (const chart of charts.splice(0)) chart.destroy();
  document.querySelector('#app').innerHTML = html;
  window.lucide?.createIcons();
}

function series(points, field, label, color, divisor = 1) {
  return {
    label, borderColor: color,
    data: points.map(point => ({
      x: utcDate(point.recorded_at).getTime(),
      y: point[field] == null ? null : point[field] / divisor,
    })),
  };
}

function drawChart(id, datasets, showLoss = false) {
  const canvas = document.getElementById(id);
  if (!canvas || !window.Chart) return;
  const labels = { color: '#8ea0b0', maxTicksLimit: 7 };
  const grid = { color: '#1e2a36' };
  const formatTick = value => {
    const date = new Date(value);
    return state.period === 'all'
      ? date.toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })
      : date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
  };
  const scales = {
    x: { type: 'linear', grid, ticks: { ...labels, callback: formatTick } },
    y: { beginAtZero: true, grid, ticks: labels },
  };
  if (showLoss) {
    scales.loss = { position: 'right', min: 0, max: 100, ticks: { ...labels, callback: value => value + '%' } };
  }
  charts.push(new window.Chart(canvas, {
    type: 'line',
    data: { datasets },
    options: {
      responsive: true, maintainAspectRatio: false, animation: false, parsing: false,
      interaction: { mode: 'index', intersect: false },
      plugins: {
        legend: { labels },
        tooltip: { callbacks: { title: rows => new Date(rows[0].parsed.x).toLocaleString() } },
      },
      scales,
      elements: { line: { borderWidth: 2 }, point: { radius: datasets[0].data.length <= 12 ? 3 : 0 } },
    },
  }));
}

function drawTraffic(id, points) {
  drawChart(id, [
    series(points, 'download_bps', 'Download Mbps', '#38d7c7', 1e6),
    series(points, 'upload_bps', 'Upload Mbps', '#6aa8ff', 1e6),
  ]);
}

function chartPanel(title, id, points, fields) {
  const visible = window.Chart && points.some(point => fields.some(field => point[field] != null));
  const message = window.Chart ? 'Нет замеров за выбранный период' : 'Не удалось загрузить графики';
  return `<section class="card">
    <div class="section-heading"><h2>${escapeHtml(title)}</h2><span>${periods[state.period]}</span></div>
    ${visible ? `<div class="chart-wrap"><canvas id="${id}"></canvas></div>` : `<div class="empty">${message}</div>`}
  </section>`;
}

const trafficFields = ['download_bps', 'upload_bps'];

async function selectedRouter() {
  const routers = await api('/routers');
  const selected = routers.find(router => router.id === state.routerId)
    || routers.find(router => router.capabilities.miwifi_traffic || router.capabilities.miwifi_clients != null
      || router.capabilities.snmp_interface_count != null || router.capabilities.openwrt_interface_count != null
      || router.capabilities.web_interface_count != null || router.capabilities.web_clients != null)
    || routers[0];
  return { routers, selected };
}

function controls(routers) {
  return `<div class="toolbar monitoring-controls">
    ${routers.length > 1 ? '<label>Роутер <select id="monitor-router"></select></label>' : ''}
    <label>Период <select id="monitor-period"></select></label>
  </div>`;
}

function bindControls(routers, selected) {
  const router = document.querySelector('#monitor-router');
  if (router) {
    for (const item of routers) {
      router.add(new Option(`${item.name} · ${item.host} · ${item.model || item.protocol}`, item.id));
    }
    router.value = selected.id;
    router.onchange = () => {
      state.routerId = Number(router.value);
      state.deviceId = null;
      render(state.page);
    };
  }
  const period = document.querySelector('#monitor-period');
  for (const key of ['all', '30', '15', '5', '1']) period.add(new Option(periods[key], key));
  period.value = state.period;
  period.onchange = () => {
    state.period = period.value;
    render(state.page);
  };
}

function trafficQuery(routerId, params = {}) {
  return '/telemetry?' + new URLSearchParams({ router_id: routerId, window: state.period, ...params });
}

function trafficVolumeCards(data, caption) {
  return [
    card('Скачано', formatBytes(data?.download_bytes), caption, 'download'),
    card('Отдано', formatBytes(data?.upload_bytes), caption, 'upload'),
  ].join('');
}

function statusLabel(value) {
  const translated = {
    Connecting: 'Подключается', Connected: 'Подключён', 'Connection failed': 'Ошибка подключения',
    Disconnected: 'Отключён', Enabled: 'Включена', Disabled: 'Выключена',
    'Link up': 'Интерфейс активен', 'Link down': 'Линк недоступен',
  };
  return translated[value] || 'N/A';
}

async function renderDashboard(revision) {
  const { routers, selected } = await selectedRouter();
  if (revision !== state.revision) return;
  if (!selected) {
    shell('<div class="empty">Добавьте роутер в разделе Routers.</div>');
    return;
  }
  const [dashboard, telemetry, events] = await Promise.all([
    api(`/dashboard?router_id=${selected.id}`),
    api(trafficQuery(selected.id, { include_latency: true })),
    api('/events?' + new URLSearchParams({ router_id: selected.id, window: state.period })),
  ]);
  if (revision !== state.revision) return;
  const m = dashboard.metrics;
  shell(`
    ${controls(routers)}
    <div class="grid stats">
      ${card('WAN · загрузка', fmt(m.download_bps, 'bps'), 'Последний замер', 'arrow-down-to-line')}
      ${card('WAN · отдача', fmt(m.upload_bps, 'bps'), 'Последний замер', 'arrow-up-to-line')}
      ${card('Устройств онлайн', fmt(m.connected_devices), 'По данным роутера', 'laptop')}
      ${card('Задержка', fmt(m.latency_ms, ' ms'), 'Потери пакетов ' + fmt(m.packet_loss, '%'), 'gauge')}
      ${trafficVolumeCards(telemetry.wan, periods[state.period])}
      ${card('Время работы', fmt(m.uptime_seconds, ' с'), selected.capabilities.snmp_uptime_seconds != null ? 'SNMP-агент' : 'По данным роутера', 'clock')}
    </div>
    <div class="grid chart-grid">
      ${chartPanel('WAN · скорость', 'trafficChart', telemetry.wan_points, trafficFields)}
      ${chartPanel('Задержка и потери', 'latencyChart', telemetry.latency, ['latency_ms', 'packet_loss'])}
    </div>
    <div class="grid panel-row">
      <section class="card">
        <div class="section-heading"><h2>Состояние сети</h2><span>${escapeHtml(selected.name)}</span></div>
        ${selected.capabilities.snmp_message || selected.capabilities.openwrt_message || selected.capabilities.web_message ? `<p class="muted">${escapeHtml(dashboard.data_status)}</p>` : ''}
        <div class="list">
          ${selected.capabilities.openwrt_firmware ? `<div class="list-row"><span>Прошивка</span><b>OpenWrt ${escapeHtml(selected.capabilities.openwrt_firmware)}</b></div>` : ''}
          ${selected.capabilities.web_firmware ? `<div class="list-row"><span>Прошивка</span><b>${escapeHtml(selected.capabilities.web_firmware)}</b></div>` : ''}
          <div class="list-row"><span>Роутер</span><b>${escapeHtml(dashboard.router?.status || 'N/A')}</b></div>
          <div class="list-row"><span>WAN · интернет</span><b>${statusLabel(m.wan_status)}</b></div>
          <div class="list-row"><span>LAN · локальный интерфейс</span><b>${statusLabel(m.lan_status)}</b></div>
          <div class="list-row"><span>Активные интерфейсы</span><b>${fmt(m.active_interfaces)}</b></div>
        </div>
      </section>
      <section class="card">
        <div class="section-heading"><h2>Последние события</h2><span>${periods[state.period]}</span></div>
        <div class="list">${events.slice(0, 4).map(event => `<div class="list-row"><span>${escapeHtml(event.message)}</span><span class="muted">${escapeHtml(event.severity)}</span></div>`).join('') || '<div class="empty">Нет событий за выбранный период</div>'}</div>
      </section>
    </div>
  `);
  bindControls(routers, selected);
  drawTraffic('trafficChart', telemetry.wan_points);
  drawChart('latencyChart', [
    series(telemetry.latency, 'latency_ms', 'Задержка, мс', '#ffb35e'),
    { ...series(telemetry.latency, 'packet_loss', 'Потери, %', '#ff6e7d'), yAxisID: 'loss' },
  ], true);
}

function renderDeviceRows(devices, samples) {
  const summaries = new Map(samples.map(sample => [sample.device_id, sample]));
  const rows = document.querySelector('#device-rows');
  const term = state.search.trim().toLocaleLowerCase();
  const visible = devices.filter(device => !term || [device.name, device.hostname, device.mac_address, device.ip_address]
    .some(value => value?.toLocaleLowerCase().includes(term)));
  rows.innerHTML = visible.map(device => {
    const sample = summaries.get(device.id);
    return `<tr>
      <td><b>${escapeHtml(device.name || device.hostname || 'Без имени')}</b><br><small class="muted">${escapeHtml(device.mac_address || 'N/A')}</small></td>
      <td>${escapeHtml(device.ip_address || 'N/A')}<br><small class="muted">${escapeHtml(device.source)}</small></td>
      <td><span class="pill ${device.online ? '' : 'warn'}">${device.online ? 'Online' : 'Offline'}</span><br>
        <small class="muted">${utcDate(device.last_seen)?.toLocaleString() || 'N/A'}</small></td>
      <td>${fmt(sample?.download_bps, 'bps')}</td>
      <td>${fmt(sample?.upload_bps, 'bps')}</td>
      <td>${formatBytes(sample?.download_bytes)}</td>
      <td>${formatBytes(sample?.upload_bytes)}</td>
      <td>${utcDate(sample?.recorded_at)?.toLocaleTimeString() || 'N/A'}</td>
      <td><button class="secondary" type="button" data-device="${device.id}">${state.deviceId === device.id ? 'Выбрано' : 'График'}</button></td>
    </tr>`;
  }).join('') || '<tr><td colspan="9">Устройства не найдены.</td></tr>';
  for (const button of rows.querySelectorAll('[data-device]')) {
    button.onclick = () => {
      state.deviceId = Number(button.dataset.device);
      render(state.page, true);
    };
  }
}

async function renderTrafficPage(revision, scrollToChart) {
  const { routers, selected } = await selectedRouter();
  if (revision !== state.revision) return;
  if (!selected) {
    shell('<div class="empty">Добавьте роутер в разделе Routers.</div>');
    return;
  }
  const devices = await api(`/devices?router_id=${selected.id}`);
  if (revision !== state.revision) return;
  const device = devices.find(item => item.id === state.deviceId);
  const telemetry = await api(trafficQuery(selected.id, device ? { device_id: device.id } : {}));
  if (revision !== state.revision) return;
  const showWan = state.page === 'traffic';
  shell(`
    ${controls(routers)}
    ${showWan ? `<div class="grid stats">${trafficVolumeCards(telemetry.wan, periods[state.period])}</div>
      <div class="telemetry-block">${chartPanel('WAN · скорость', 'trafficChart', telemetry.wan_points, trafficFields)}</div>` : ''}
    ${device ? `<div class="telemetry-block" id="device-history">
      ${chartPanel(device.name || device.ip_address || device.mac_address, 'deviceChart', telemetry.device_points, trafficFields)}
    </div>` : ''}
    <section class="card telemetry-block table-wrap">
      <div class="section-heading"><h2>Трафик устройств</h2><span>${periods[state.period]}</span></div>
      <div class="toolbar"><input id="device-search" type="search" placeholder="Имя, IP или MAC" aria-label="Поиск устройства"></div>
      <table class="data-table">
        <thead><tr><th>Устройство</th><th>IP / источник</th><th>Состояние / замечено</th>
        <th>Загрузка</th><th>Отдача</th><th>Скачано</th><th>Отдано</th><th>Замер скорости</th><th>История</th></tr></thead>
        <tbody id="device-rows"></tbody>
      </table>
      <p class="muted">Объём рассчитан между сохранёнными замерами внутри выбранного периода.</p>
    </section>`);
  bindControls(routers, selected);
  const search = document.querySelector('#device-search');
  search.value = state.search;
  search.oninput = () => {
    state.search = search.value;
    renderDeviceRows(devices, telemetry.devices);
  };
  renderDeviceRows(devices, telemetry.devices);
  if (showWan) drawTraffic('trafficChart', telemetry.wan_points);
  if (device) drawTraffic('deviceChart', telemetry.device_points);
  if (scrollToChart) document.querySelector('#device-history')?.scrollIntoView({ block: 'nearest' });
}

async function renderInterfaces(revision) {
  const { routers, selected } = await selectedRouter();
  if (revision !== state.revision) return;
  if (!selected) {
    shell('<div class="empty">Добавьте роутер в разделе Routers.</div>');
    return;
  }
  const adapter = ['openwrt', 'asus', 'keenetic'].includes(selected.protocol) ? selected.protocol : 'snmp';
  const rows = (await api(`/interfaces?router_id=${selected.id}`)).filter(row => row.source === adapter);
  if (revision !== state.revision) return;
  const capability = ['asus', 'keenetic'].includes(adapter) ? 'web' : adapter;
  const fresh = selected.capabilities[`${capability}_interface_count`] != null;
  const labelsByAdapter = { snmp: 'IF-MIB', openwrt: 'OpenWrt', asus: 'ASUSWRT', keenetic: 'KeeneticOS' };
  const labels = { up: 'Активен', down: 'Недоступен', 'lower layer down': 'Недоступен', dormant: 'Ожидает', testing: 'Тестируется', 'not present': 'Отсутствует' };
  shell(`
    ${routers.length > 1 ? '<div class="toolbar"><label>Роутер <select id="interfaces-router"></select></label></div>' : ''}
    <section class="card table-wrap">
      <div class="section-heading"><h2>Интерфейсы ${labelsByAdapter[adapter]}</h2><span>${escapeHtml(selected.name)}</span></div>
      <p class="muted">${escapeHtml(selected.capabilities[`${capability}_message`] || 'Таблица заполняется, когда адаптер получает данные об интерфейсах.')}</p>
      <table class="data-table">
        <thead><tr><th>Индекс</th><th>Интерфейс</th><th>Роль</th><th>Линк</th><th>Скорость порта</th><th>RX</th><th>TX</th><th>Замер</th></tr></thead>
        <tbody>${rows.map(row => `<tr>
          <td>${fmt(row.index)}</td><td><b>${escapeHtml(row.name)}</b><br><small class="muted">${escapeHtml(row.description)}</small></td>
          <td>${['WAN', 'LAN'].includes(row.series) ? row.series : '—'}</td>
          <td>${fresh ? (labels[row.status] || 'N/A') : 'N/A'}</td><td>${fmt(row.speed_mbps, ' Мбит/с')}</td>
          <td>${fmt(fresh && row.status !== 'unknown' ? row.download_bps : null, 'bps')}</td>
          <td>${fmt(fresh && row.status !== 'unknown' ? row.upload_bps : null, 'bps')}</td>
          <td>${utcDate(row.last_sample_at)?.toLocaleString() || '—'}</td>
        </tr>`).join('') || '<tr><td colspan="8">Подтверждённых интерфейсов пока нет.</td></tr>'}</tbody>
      </table>
    </section>`);
  const selector = document.querySelector('#interfaces-router');
  if (selector) {
    for (const router of routers) selector.add(new Option(`${router.name} · ${router.host}`, router.id));
    selector.value = selected.id;
    selector.onchange = () => {
      state.routerId = Number(selector.value);
      state.deviceId = null;
      render('interfaces');
    };
  }
}

const monitoringPages = ['dashboard', 'devices', 'traffic', 'events', 'alerts', 'interfaces'];
const titles = {
  dashboard: 'Dashboard', devices: 'Devices', traffic: 'Traffic', topology: 'Network topology',
  interfaces: 'Interfaces', events: 'Журнал сети', alerts: 'Оповещения', usage: 'Расход трафика',
  settings: 'Settings', routers: 'Routers', speedtest: 'Тест скорости', vpn: 'VPN-шлюз',
};

async function render(page, scrollToChart = false) {
  if (state.page === 'speedtest' && page !== 'speedtest') cancelSpeedtest();
  state.page = page;
  const revision = ++state.revision;
  document.querySelector('#page-title').textContent = titles[page];
  try {
    if (page === 'dashboard') await renderDashboard(revision);
    else if (page === 'traffic' || page === 'devices') await renderTrafficPage(revision, scrollToChart);
    else if (page === 'speedtest') renderSpeedtest();
    else if (page === 'vpn') shell('<iframe class="vpn-frame" title="Настройка VPN-шлюза" src="/vpn.html" sandbox="allow-scripts allow-forms allow-downloads"></iframe>');
    else if (page === 'events') await renderIncidents(revision);
    else if (page === 'alerts') await renderNotifications(revision);
    else if (page === 'usage') await renderUsage(revision);
    else if (page === 'interfaces') await renderInterfaces(revision);
    else if (page === 'routers') await renderRouters();
    else if (page === 'settings') shell(`
      <section class="card">
        <div class="section-heading"><h2>Telegram</h2></div>
        <p class="muted">Отправляйте в Telegram сообщения об обрывах, восстановлении связи и новых устройствах.</p>
        <a class="primary settings-link" href="/telegram.html">Настроить Telegram</a>
      </section>`);
    else shell('<div class="empty">This view is ready for live adapter data. Configure a router to populate it.</div>');
    if (revision === state.revision) {
      document.querySelector('#last-updated').textContent = 'Updated ' + new Date().toLocaleTimeString();
    }
  } catch (error) {
    if (revision === state.revision) shell(`<div class="empty">${escapeHtml(error.message)}</div>`);
  }
}

function showToast(message) {
  const toast = document.querySelector('#toast');
  toast.textContent = message;
  toast.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toast.classList.remove('show'), 3000);
}

for (const button of document.querySelectorAll('.nav-item')) {
  button.onclick = () => {
    document.querySelector('.nav-item.active')?.classList.remove('active');
    button.classList.add('active');
    render(button.dataset.page);
  };
}
document.querySelector('#refresh').onclick = () => render(state.page);
render(state.page);
pollNotifications();
setInterval(() => {
  if (monitoringPages.includes(state.page) && !document.querySelector('#app :focus')) render(state.page);
  pollNotifications();
}, 15000);
window.lucide?.createIcons();
