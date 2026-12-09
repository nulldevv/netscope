function showRouterProbe(element, result) {
  element.replaceChildren();
  for (const [protocol, probe] of Object.entries(result.protocols)) {
    const row = document.createElement('p');
    const device = probe.device?.model || probe.device?.manufacturer || probe.device?.description;
    const details = probe.supported
      ? Object.entries(probe.capabilities || {}).filter(([, available]) => available).map(([name]) => name.replaceAll('_', ' ')).join(', ')
      : probe.reason;
    row.textContent = [protocol, device, probe.device?.firmware, probe.supported ? 'Connected' : 'Unavailable', details].filter(Boolean).join(' · ');
    element.append(row);
    if (probe.supported && probe.reason) {
      const note = document.createElement('p');
      note.textContent = probe.reason;
      element.append(note);
    }
  }
}

async function renderRouters() {
  document.querySelector('#page-title').textContent = 'Routers';
  shell(`
    <div class="grid panel-row">
      <div class="card">
        <div class="section-heading"><h2 id="router-form-title">Add router</h2></div>
        <form class="form" id="router-form">
          <label>Name<input name="name" required placeholder="Core router"></label>
          <label>IP address<input name="host" required placeholder="192.168.31.1"></label>
          <label>Protocol<select name="protocol">
            <option value="auto">Auto detect</option>
            <option value="xiaomi">Xiaomi MiWiFi</option>
            <option value="asus">ASUS (ASUSWRT)</option>
            <option value="keenetic">Keenetic (KeeneticOS)</option>
            <option value="openwrt">OpenWrt (ubus)</option>
            <option value="icmp">ICMP</option><option value="snmp">SNMP</option>
            <option value="ssh">SSH</option><option value="http">HTTP API</option>
          </select></label>
          <label id="router-user">Router login <span id="router-user-optional">(optional)</span><input name="username" autocomplete="username"></label>
          <label id="router-secret">Router password<input type="password" name="secret" autocomplete="new-password">
            <span class="muted" id="router-password-hint"></span>
          </label>
          <div id="router-web" class="form" hidden>
            <label>Web transport<select name="web_scheme">
              <option value="http">HTTP (LAN)</option><option value="https">HTTPS</option>
            </select></label>
            <label>Web port <span class="muted">(optional)</span><input name="web_port" type="number" min="1" max="65535" placeholder="Default for selected transport"></label>
          </div>
          <div id="router-openwrt" class="form" hidden>
            <label>OpenWrt transport<select name="openwrt_scheme">
              <option value="https">HTTPS</option><option value="http">HTTP (LAN)</option>
            </select></label>
            <label>WAN interface<input name="openwrt_wan" value="wan" maxlength="64" required list="openwrt-interfaces"></label>
            <label>LAN interface<input name="openwrt_lan" value="lan" maxlength="64" required list="openwrt-interfaces"></label>
            <datalist id="openwrt-interfaces"></datalist>
          </div>
          <div id="router-snmp" class="form">
            <label>SNMP version<select name="snmp_version">
              <option value="v2c">SNMP v2c</option><option value="v1">SNMP v1</option><option value="v3">SNMP v3</option>
            </select></label>
            <label id="snmp-community-label">SNMP read-only community<input name="snmp_community" type="password" autocomplete="new-password"></label>
            <div id="snmp-v3" class="form" hidden>
              <label>SNMPv3 user<input name="snmp_user" autocomplete="off"></label>
              <label>Authentication<select name="snmp_auth_protocol"><option value="sha1">SHA-1 (SHA)</option><option value="sha256">SHA-256</option></select></label>
              <label>Authentication key<input name="snmp_auth_key" type="password" autocomplete="new-password"></label>
              <label>Privacy<select name="snmp_use_privacy"><option value="true">AES-128 (authPriv)</option><option value="false">No privacy (authNoPriv)</option></select></label>
              <label id="snmp-privacy-label">Privacy key<input name="snmp_privacy_key" type="password" autocomplete="new-password"></label>
            </div>
            <label>WAN interface<select name="snmp_wan"></select></label>
            <label>LAN interface<select name="snmp_lan"></select></label>
            <p class="muted">Test connection fills the interface list. Choose WAN and LAN only when their roles are known.</p>
          </div>
          <div class="toolbar">
            <button class="primary" type="submit">Save router</button>
            <button class="secondary" type="button" id="router-test">Test connection</button>
            <button class="secondary" type="button" id="router-cancel" hidden>Cancel</button>
          </div>
        </form>
        <div id="router-test-result" class="muted" role="status"></div>
      </div>
      <div class="card">
        <div class="section-heading"><h2>Configured routers</h2></div>
        <div id="router-list" class="list"></div>
      </div>
    </div>`);
  const form = document.querySelector('#router-form');
  const fields = form.elements;
  const result = document.querySelector('#router-test-result');
  const cancel = document.querySelector('#router-cancel');
  let routerId = null;

  function fillSnmpInterfaces(interfaces = [], saved = {}) {
    const names = interfaces.map(row => row.name);
    for (const [select, other] of [[fields.snmp_wan, 'snmp_wan'], [fields.snmp_lan, 'snmp_lan']]) {
      const chosen = saved[other] ?? select.value;
      select.replaceChildren(new Option('Unassigned', ''));
      for (const row of interfaces) {
        if (names.indexOf(row.name) !== names.lastIndexOf(row.name)) continue;
        select.add(new Option(`#${row.index} · ${row.name} · ${row.status}`, row.name));
      }
      if (chosen && !Array.from(select.options).some(option => option.value === chosen)) {
        select.add(new Option(chosen, chosen));
      }
      select.value = chosen || '';
    }
  }

  function toggleFields() {
    const protocol = fields.protocol.value;
    const showOpenWrt = protocol === 'openwrt';
    const showWeb = ['asus', 'keenetic'].includes(protocol);
    const showUsername = showWeb || ['ssh', 'http', 'openwrt'].includes(protocol);
    const showPassword = showWeb || ['auto', 'xiaomi', 'ssh', 'http', 'openwrt'].includes(protocol);
    const showSnmp = protocol === 'snmp';
    const v3 = showSnmp && fields.snmp_version.value === 'v3';
    const privacy = v3 && fields.snmp_use_privacy.value === 'true';
    document.querySelector('#router-user').hidden = fields.username.disabled = !showUsername;
    document.querySelector('#router-user-optional').hidden = showOpenWrt;
    document.querySelector('#router-secret').hidden = fields.secret.disabled = !showPassword;
    fields.username.required = showOpenWrt;
    fields.secret.required = (showOpenWrt || showWeb) && !routerId;
    document.querySelector('#router-web').hidden = fields.web_scheme.disabled = fields.web_port.disabled = !showWeb;
    document.querySelector('#router-openwrt').hidden = fields.openwrt_scheme.disabled
      = fields.openwrt_wan.disabled = fields.openwrt_lan.disabled = !showOpenWrt;
    document.querySelector('#router-snmp').hidden = fields.snmp_version.disabled = fields.snmp_wan.disabled = fields.snmp_lan.disabled = !showSnmp;
    document.querySelector('#snmp-community-label').hidden = fields.snmp_community.disabled = !showSnmp || v3;
    document.querySelector('#snmp-v3').hidden = fields.snmp_user.disabled = fields.snmp_auth_protocol.disabled
      = fields.snmp_auth_key.disabled = fields.snmp_use_privacy.disabled = !v3;
    document.querySelector('#snmp-privacy-label').hidden = fields.snmp_privacy_key.disabled = !privacy;
    document.querySelector('#router-password-hint').textContent = ['auto', 'xiaomi'].includes(protocol)
      ? 'For MiWiFi, enter the password you use in the router’s web page.'
      : showOpenWrt ? 'Use a read-only rpcd account.' : showWeb ? 'Use the router’s web credentials. The default login is admin.' : '';
    if (routerId && showPassword) fields.secret.placeholder = 'Leave blank to keep the saved password';
    else fields.secret.removeAttribute('placeholder');
  }

  function edit(item = null) {
    form.reset();
    routerId = item?.id ?? null;
    document.querySelector('#router-form-title').textContent = item ? 'Edit router connection' : 'Add router';
    cancel.hidden = !item;
    fields.name.readOnly = fields.host.readOnly = Boolean(item);
    if (item) {
      fields.name.value = item.name;
      fields.host.value = item.host;
      fields.protocol.value = item.protocol;
    }
    const options = item?.snmp_options || {};
    const openwrt = item?.openwrt_options || {};
    const web = item?.web_options || {};
    fields.username.value = item?.username || '';
    fields.web_scheme.value = web.web_scheme || 'http';
    fields.web_port.value = web.web_port ?? '';
    fields.openwrt_scheme.value = openwrt.openwrt_scheme || 'https';
    fields.openwrt_wan.value = openwrt.openwrt_wan || 'wan';
    fields.openwrt_lan.value = openwrt.openwrt_lan || 'lan';
    document.querySelector('#openwrt-interfaces').replaceChildren();
    fields.snmp_version.value = options.snmp_version || 'v2c';
    fields.snmp_user.value = options.snmp_user || '';
    fields.snmp_auth_protocol.value = options.snmp_auth_protocol || 'sha1';
    fields.snmp_use_privacy.value = String(options.snmp_use_privacy ?? true);
    fillSnmpInterfaces([], { snmp_wan: options.snmp_wan || '', snmp_lan: options.snmp_lan || '' });
    toggleFields();
    result.textContent = '';
  }

  async function runTest(button, path, body, refreshOptions = false) {
    button.disabled = true;
    result.textContent = 'Checking connection…';
    try {
      const probe = await api(path, { method: 'POST', body });
      showRouterProbe(result, probe);
      if (refreshOptions && probe.protocols.snmp?.interfaces) fillSnmpInterfaces(probe.protocols.snmp.interfaces);
      if (refreshOptions && probe.protocols.openwrt?.interfaces) {
        document.querySelector('#openwrt-interfaces').replaceChildren(
          ...probe.protocols.openwrt.interfaces.map(row => new Option(row.name, row.name)),
        );
      }
    } catch (error) {
      result.textContent = error.message;
    } finally {
      button.disabled = false;
    }
  }

  async function load() {
    const list = document.querySelector('#router-list');
    const items = await api('/routers');
    list.replaceChildren();
    if (!items.length) list.textContent = 'No routers configured';
    for (const item of items) {
      const row = document.createElement('div');
      row.className = 'list-row';
      const name = document.createElement('span');
      name.textContent = [item.name, item.host, item.manufacturer, item.model || item.protocol].filter(Boolean).join(' · ');
      const actions = document.createElement('div');
      actions.className = 'router-actions';
      const editButton = document.createElement('button');
      editButton.className = 'secondary';
      editButton.textContent = 'Edit';
      editButton.onclick = () => edit(item);
      const testButton = document.createElement('button');
      testButton.className = 'secondary';
      testButton.textContent = 'Test';
      testButton.onclick = () => runTest(testButton, `/routers/${item.id}/test`, undefined, item.id === routerId);
      actions.append(editButton, testButton);
      row.append(name, actions);
      list.append(row);
    }
  }

  fields.protocol.onchange = toggleFields;
  fields.snmp_version.onchange = toggleFields;
  fields.snmp_use_privacy.onchange = toggleFields;
  cancel.onclick = () => edit();
  function formData() {
    const data = Object.fromEntries(new FormData(form));
    if (data.web_port === '') data.web_port = null;
    return data;
  }
  const test = document.querySelector('#router-test');
  test.onclick = () => {
    if (!form.reportValidity()) return;
    const data = formData();
    const path = routerId ? `/routers/${routerId}/test` : '/routers/test';
    return runTest(test, path, JSON.stringify(data), ['snmp', 'openwrt'].includes(data.protocol));
  };
  form.onsubmit = async (event) => {
    event.preventDefault();
    const body = JSON.stringify(formData());
    const path = routerId ? `/routers/${routerId}/connection` : '/routers';
    try {
      await api(path, { method: routerId ? 'PATCH' : 'POST', body });
      edit();
      showToast('Router saved');
      await load();
    } catch (error) {
      result.textContent = error.message;
    }
  };
  edit();
  try {
    await load();
  } catch (error) {
    result.textContent = error.message;
  }
}
