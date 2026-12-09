'use strict';

function isLanAddress(address) {
  const octets = address.split('.');
  if (octets.length !== 4 || octets.some(part => !/^(0|[1-9]\d{0,2})$/.test(part) || Number(part) > 255)) return false;
  const [first, second] = octets.map(Number);
  return first === 10 || (first === 172 && second >= 16 && second <= 31) || (first === 192 && second === 168);
}

function parseVlessLink(value) {
  let url;
  try {
    url = new URL(value.trim());
  } catch {
    throw new Error('Вставьте одну ссылку vless://.');
  }
  if (url.protocol !== 'vless:' || url.password || (url.pathname && url.pathname !== '/')) {
    throw new Error('Ожидается ссылка vless:// с адресом сервера и UUID.');
  }
  const uuid = url.username;
  if (!/^[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}$/i.test(uuid)) {
    throw new Error('В ссылке VLESS отсутствует корректный UUID.');
  }
  let host;
  try {
    host = new URL(`https://${url.host}`).hostname.replace(/^\[|\]$/g, '');
  } catch {
    throw new Error('Проверьте адрес VLESS-сервера.');
  }
  const port = Number(url.port || '443');
  if ((!url.port && url.host.endsWith(':')) || port < 1 || port > 65535) {
    throw new Error('Проверьте порт VLESS-сервера.');
  }

  const params = url.searchParams;
  const supported = new Set(['type', 'security', 'encryption', 'flow', 'fp', 'sni', 'alpn', 'pbk', 'sid', 'spx', 'host', 'path', 'serviceName', 'mode', 'headerType', 'allowInsecure', 'packetEncoding']);
  for (const key of params.keys()) {
    if (!supported.has(key) || params.getAll(key).length !== 1) {
      throw new Error('Ссылка содержит неизвестные или повторяющиеся параметры VLESS.');
    }
  }
  const type = params.get('type') || 'tcp';
  const security = params.get('security');
  const flow = params.get('flow') || '';
  const raw = type === 'tcp' || type === 'raw';
  if (!raw && !['ws', 'grpc', 'httpupgrade'].includes(type)) {
    throw new Error('Шлюз поддерживает VLESS с TCP, WebSocket, gRPC или HTTPUpgrade.');
  }
  if (!['tls', 'reality'].includes(security) || (security === 'reality' && !raw)) {
    throw new Error('Используйте VLESS с TLS или VLESS TCP с REALITY.');
  }
  if ((flow && (flow !== 'xtls-rprx-vision' || !raw)) ||
      ![null, 'none'].includes(params.get('encryption')) ||
      ![null, 'none'].includes(params.get('headerType')) ||
      ![null, '0', 'false'].includes(params.get('allowInsecure')) ||
      ![null, 'gun'].includes(params.get('mode'))) {
    throw new Error('Шлюз не поддерживает один из режимов, указанных в ссылке VLESS.');
  }

  const tls = { enabled: true, server_name: params.get('sni') || host };
  const fingerprint = params.get('fp') || (security === 'reality' ? 'chrome' : '');
  if (fingerprint) tls.utls = { enabled: true, fingerprint };
  if (params.has('alpn')) tls.alpn = params.get('alpn').split(',');
  if (security === 'reality') {
    const publicKey = params.get('pbk') || '';
    const shortId = params.get('sid') || '';
    if (!/^[a-zA-Z0-9_-]{43}$/.test(publicKey) || !/^(?:[\da-f]{2}){0,8}$/i.test(shortId)) {
      throw new Error('Проверьте публичный ключ и Short ID в ссылке REALITY.');
    }
    tls.reality = { enabled: true, public_key: publicKey, short_id: shortId };
  }

  const outbound = { type: 'vless', tag: 'vless', server: host, server_port: port, uuid, tls };
  if (flow) outbound.flow = flow;
  if (params.has('packetEncoding')) {
    const packetEncoding = params.get('packetEncoding');
    if (!['xudp', 'packetaddr'].includes(packetEncoding)) throw new Error('Неизвестный режим UDP в ссылке VLESS.');
    outbound.packet_encoding = packetEncoding;
  }
  const path = params.get('path') || '/';
  const headerHost = params.get('host');
  if (type === 'ws') {
    outbound.transport = { type, path };
    if (headerHost) outbound.transport.headers = { Host: headerHost };
  } else if (type === 'grpc') {
    outbound.transport = { type, service_name: params.get('serviceName') || '' };
  } else if (type === 'httpupgrade') {
    outbound.transport = { type, path };
    if (headerHost) outbound.transport.host = headerHost;
  }
  return outbound;
}

function downloadVpnProfile(profile) {
  const blob = new Blob([JSON.stringify(profile, null, 2) + '\n'], { type: 'application/json' });
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = 'netscope-vpn.json';
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function directRoutingDomains(value) {
  return [...new Set(value.split(/[\s,;]+/).filter(Boolean).map(suffix => {
    const name = suffix.replace(/^\./, '').replace(/\.$/, '');
    let hostname;
    try {
      if (!name || /[\/:?#@%*\\\[\]]/.test(name)) throw new Error();
      hostname = new URL(`https://${name}`).hostname;
    } catch {
      throw new Error('Укажите доменные имена без ссылок, портов и звёздочек.');
    }
    if (hostname.length > 253 || /^[0-9.]+$/.test(hostname) ||
        !hostname.split('.').every(label => /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/i.test(label))) {
      throw new Error('Укажите корректные доменные имена, например example.net.');
    }
    return hostname;
  }))];
}

const routingMode = document.querySelector('#vpn-routing-mode');
const routingDomains = document.querySelector('#vpn-direct-domains');
routingMode.addEventListener('change', () => {
  const split = routingMode.value === 'split';
  routingDomains.disabled = !split;
  document.querySelector('#vpn-direct-label').hidden = !split;
});

const routerNotes = {
  miwifi: 'Скрипт запустит шлюз и подключит MiWiFi по сохранённому в NetScope паролю админки.',
  'tp-link': 'Скрипт запустит шлюз. На совместимом ER605 или SafeStream добавьте L2TP Client в меню VPN и выберите Unencrypted.',
  'd-link': 'Скрипт запустит шлюз. На DSR настройте VPN → L2TP VPN → Client и подключите его в Active VPNs.',
  openwrt: 'Скрипт запустит шлюз. Добавьте --device и IPv4 устройства, чтобы получить скрипт настройки OpenWrt.',
  generic: 'Скрипт запустит шлюз. Введите параметры в штатный клиент L2TP своего роутера.',
};
document.querySelector('#vpn-router-kind').addEventListener('change', event => {
  const kind = event.target.value;
  document.querySelector('#vpn-setup-note').textContent = routerNotes[kind];
  document.querySelector('#vpn-setup-command').textContent = `python -m gateway.connect --router ${kind}`;
});

document.querySelector('#vpn-form').addEventListener('submit', event => {
  event.preventDefault();
  const error = document.querySelector('#vpn-error');
  try {
    const link = document.querySelector('#vpn-link');
    const listenIp = document.querySelector('#vpn-host').value.trim();
    const routerIp = document.querySelector('#vpn-router').value.trim();
    if (!isLanAddress(listenIp) || !isLanAddress(routerIp) || listenIp === routerIp) {
      throw new Error('Укажите два разных локальных IPv4-адреса.');
    }
    const vless = parseVlessLink(link.value);
    const routing = { mode: routingMode.value };
    if (routing.mode === 'split') routing.direct_domains = directRoutingDomains(routingDomains.value);
    const password = Array.from(crypto.getRandomValues(new Uint8Array(12)), value => value.toString(16).padStart(2, '0')).join('');
    downloadVpnProfile({ version: 1, listen_ip: listenIp, router_ip: routerIp, password, vless, routing });
    link.value = '';
    document.querySelector('#vpn-field-host').textContent = listenIp;
    document.querySelector('#vpn-field-password').textContent = password;
    document.querySelector('#vpn-fields').hidden = false;
    document.querySelector('#vpn-ready').hidden = false;
    error.hidden = true;
  } catch (problem) {
    error.textContent = problem.message;
    error.hidden = false;
  }
});
