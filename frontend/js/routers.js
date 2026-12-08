function showRouterProbe(element, result) {
  element.replaceChildren();
  for (const [protocol, probe] of Object.entries(result.protocols)) {
    const row = document.createElement('p');
    const device = probe.device?.model;
    const details = probe.supported
      ? Object.entries(probe.capabilities || {}).filter(([, available]) => available).map(([name]) => name.replaceAll('_', ' ')).join(', ')
      : probe.reason;
    row.textContent = [protocol, device, probe.supported ? 'Connected' : 'Unavailable', details].filter(Boolean).join(' · ');
    element.append(row);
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
            <option value="icmp">ICMP</option><option value="snmp">SNMP</option>
            <option value="ssh">SSH</option><option value="http">HTTP API</option>
          </select></label>
          <label id="router-user">Router login <span>(optional)</span><input name="username" autocomplete="username"></label>
          <label id="router-secret">Router password<input type="password" name="secret" autocomplete="new-password">
            <span class="muted" id="router-password-hint"></span>
          </label>
          <div id="router-snmp" class="form">
            <label>SNMP version<select name="snmp_version">
              <option value="">Select a version</option>
              <option value="v2c">SNMP v2c</option><option value="v1">SNMP v1</option><option value="v3">SNMP v3</option>
            </select></label>
            <label>SNMP community<input name="snmp_community" type="password" autocomplete="new-password"></label>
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

  function toggleFields() {
    const protocol = fields.protocol.value;
    const showUsername = ['ssh', 'http'].includes(protocol);
    const showPassword = ['auto', 'xiaomi', 'ssh', 'http'].includes(protocol);
    const showSnmp = protocol === 'snmp';
    document.querySelector('#router-user').hidden = fields.username.disabled = !showUsername;
    document.querySelector('#router-secret').hidden = fields.secret.disabled = !showPassword;
    document.querySelector('#router-snmp').hidden = fields.snmp_version.disabled = fields.snmp_community.disabled = !showSnmp;
    document.querySelector('#router-password-hint').textContent = ['auto', 'xiaomi'].includes(protocol)
      ? 'For MiWiFi, enter the password you use in the router’s web page.' : '';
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
    toggleFields();
    result.textContent = '';
  }

  async function runTest(button, path, body) {
    button.disabled = true;
    result.textContent = 'Checking connection…';
    try {
      showRouterProbe(result, await api(path, { method: 'POST', body }));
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
      name.textContent = [item.name, item.host, item.model || item.protocol].join(' · ');
      const actions = document.createElement('div');
      actions.className = 'router-actions';
      const editButton = document.createElement('button');
      editButton.className = 'secondary';
      editButton.textContent = 'Edit';
      editButton.onclick = () => edit(item);
      const testButton = document.createElement('button');
      testButton.className = 'secondary';
      testButton.textContent = 'Test';
      testButton.onclick = () => runTest(testButton, `/routers/${item.id}/test`);
      actions.append(editButton, testButton);
      row.append(name, actions);
      list.append(row);
    }
  }

  fields.protocol.onchange = toggleFields;
  cancel.onclick = () => edit();
  const test = document.querySelector('#router-test');
  test.onclick = () => {
    if (!form.reportValidity()) return;
    const data = Object.fromEntries(new FormData(form));
    if (routerId && !data.secret && !data.snmp_community) {
      result.textContent = 'Use Test beside the saved router, or enter credentials to test this form.';
      return;
    }
    return runTest(test, '/routers/test', JSON.stringify(data));
  };
  form.onsubmit = async (event) => {
    event.preventDefault();
    const body = JSON.stringify(Object.fromEntries(new FormData(form)));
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
