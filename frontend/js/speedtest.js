const speedtestServer = 'https://spd-rudp.hostkey.ru';
const speedtestMiB = 1024 * 1024;
const speedtestLimits = { downloadMiB: 96, uploadMiB: 32 };
const speedtestState = { provider: 'librespeed', controller: null, stage: null, result: null, notice: null };
const ooklaStorageKey = 'netscope.speedtest.ookla';

function ooklaEmbedUrl(value) {
  try {
    const url = new URL(value);
    if (url.protocol === 'https:' && !url.port && !url.username && !url.password
      && /^[a-z0-9-]+\.speedtestcustom\.com$/.test(url.hostname)) {
      return url.href;
    }
  } catch {
    return null;
  }
  return null;
}

let ooklaUrl = null;
try {
  ooklaUrl = ooklaEmbedUrl(localStorage.getItem(ooklaStorageKey));
} catch {
  // A browser with storage disabled can still use the configuration for this visit.
}

function speedtestRequest(path, signal, options = {}) {
  const url = new URL(path, speedtestServer);
  url.searchParams.set('_', crypto.getRandomValues(new Uint32Array(1))[0]);
  return fetch(url, {
    signal, cache: 'no-store', credentials: 'omit', redirect: 'error', referrerPolicy: 'no-referrer',
    ...options,
  }).then(response => {
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    return response;
  });
}

async function speedtestTransfer(duration, signal, operation) {
  signal.throwIfAborted();
  const controller = new AbortController();
  const cancel = () => controller.abort(signal.reason);
  signal.addEventListener('abort', cancel, { once: true });
  const timeout = setTimeout(() => controller.abort(new DOMException('Истекло время замера', 'TimeoutError')), duration);
  try {
    return await operation(controller.signal);
  } finally {
    clearTimeout(timeout);
    signal.removeEventListener('abort', cancel);
    controller.abort();
  }
}

function speedtestMedian(samples) {
  const ordered = [...samples].sort((a, b) => a - b);
  const mid = Math.floor(ordered.length / 2);
  return ordered.length % 2 ? ordered[mid] : (ordered[mid - 1] + ordered[mid]) / 2;
}

async function measureSpeedtestLatency(signal) {
  const samples = [];
  for (let attempt = 0; attempt < 6; attempt++) {
    await speedtestTransfer(3500, signal, async transfer => {
      const start = performance.now();
      const response = await speedtestRequest('/empty', transfer);
      const elapsed = performance.now() - start;
      await response.arrayBuffer();
      if (attempt > 0) samples.push(elapsed);
    });
  }
  const differences = samples.slice(1).map((sample, index) => Math.abs(sample - samples[index]));
  return { latency: speedtestMedian(samples), jitter: speedtestMedian(differences) };
}

function speedtestChunks(total, unit) {
  const chunks = [];
  for (let remaining = total; remaining > 0; remaining -= unit) {
    chunks.push(Math.min(remaining, unit));
  }
  return chunks;
}

async function measureSpeedtestDownload(sizes, duration, signal) {
  return speedtestTransfer(duration, signal, async transfer => {
    let received = 0;
    const start = performance.now();
    try {
      await Promise.all(sizes.map(async size => {
        const response = await speedtestRequest(`/garbage?ckSize=${size}`, transfer);
        const contentType = response.headers.get('Content-Type') || '';
        if (!response.body || !contentType.toLowerCase().startsWith('application/octet-stream')) {
          throw new Error('Сервер вернул неожиданный ответ');
        }
        const reader = response.body.getReader();
        let count = 0;
        try {
          for (;;) {
            const { done, value } = await reader.read();
            if (done) break;
            count += value.byteLength;
            if (count > size * speedtestMiB) throw new Error('Сервер превысил объём запроса');
            received += value.byteLength;
          }
        } finally {
          reader.releaseLock();
        }
        if (count !== size * speedtestMiB) throw new Error('Тестовый файл загружен не полностью');
      }));
    } catch (error) {
      if (signal.aborted || transfer.reason?.name !== 'TimeoutError' || received === 0) throw error;
    }
    return { bytes: received, seconds: (performance.now() - start) / 1000 };
  });
}

function randomSpeedtestData(size) {
  const bytes = new Uint8Array(size);
  for (let offset = 0; offset < size; offset += 65536) {
    crypto.getRandomValues(bytes.subarray(offset, offset + 65536));
  }
  return new Blob([bytes], { type: 'text/plain' });
}

async function measureSpeedtestUpload(size, signal) {
  // The Moscow endpoint accepts uploads of at most 1 MiB per request.
  const bodies = speedtestChunks(size, speedtestMiB).map(randomSpeedtestData);
  return speedtestTransfer(9000, signal, async transfer => {
    let sent = 0;
    let next = 0;
    const start = performance.now();
    async function send() {
      while (next < bodies.length) {
        transfer.throwIfAborted();
        const body = bodies[next++];
        const response = await speedtestRequest('/empty', transfer, { method: 'POST', body });
        if ((await response.arrayBuffer()).byteLength !== 0) throw new Error('Сервер вернул неожиданный ответ');
        sent += body.size;
      }
    }
    try {
      await Promise.all(Array.from({ length: Math.min(3, bodies.length) }, send));
    } catch (error) {
      if (signal.aborted || transfer.reason?.name !== 'TimeoutError' || sent === 0) throw error;
    }
    return { bytes: sent, seconds: (performance.now() - start) / 1000 };
  });
}

function speedtestBps(measurement) {
  return measurement.seconds > 0 ? measurement.bytes * 8 / measurement.seconds : null;
}

async function runSpeedtest(signal, onStage, limits = speedtestLimits) {
  const result = { latency: null, jitter: null, download: null, upload: null, errors: [] };
  const stages = [
    ['Задержка', async () => Object.assign(result, await measureSpeedtestLatency(signal))],
    ['Загрузка', async () => {
      const warmup = await measureSpeedtestDownload([1], 3000, signal);
      const proposed = Math.ceil(warmup.bytes / Math.max(warmup.seconds, 0.001) * 3 / speedtestMiB);
      const size = Math.max(1, Math.min(limits.downloadMiB - 1, proposed));
      const parallel = size >= 8 ? 3 : 1;
      const measurement = await measureSpeedtestDownload(speedtestChunks(size, Math.ceil(size / parallel)), 6500, signal);
      result.download = speedtestBps(measurement);
    }],
    ['Отдача', async () => {
      const warmup = await measureSpeedtestUpload(65536, signal);
      const proposed = Math.ceil(warmup.bytes / Math.max(warmup.seconds, 0.001) * 2.5);
      const size = Math.max(65536, Math.min(limits.uploadMiB * speedtestMiB - 65536, proposed));
      const measurement = await measureSpeedtestUpload(size, signal);
      result.upload = speedtestBps(measurement);
    }],
  ];
  for (const [name, run] of stages) {
    signal.throwIfAborted();
    onStage(name, result);
    try {
      await run();
    } catch (error) {
      signal.throwIfAborted();
      result.errors.push(name);
    }
  }
  signal.throwIfAborted();
  return result;
}

function cancelSpeedtest() {
  speedtestState.controller?.abort();
}

function renderLibreSpeedPanel() {
  const { controller, stage, result, notice } = speedtestState;
  const download = fmt(result?.download, 'bps');
  const upload = fmt(result?.upload, 'bps');
  const latency = fmt(result?.latency?.toFixed(1), ' мс');
  const jitter = fmt(result?.jitter?.toFixed(1), ' мс');
  const errors = result?.errors || [];
  const message = stage
    ? `Измеряется: ${stage.toLowerCase()}…`
    : notice || (errors.length ? `Не удалось измерить: ${errors.map(error => error.toLowerCase()).join(', ')}.`
      : result ? 'Замер завершён.' : 'Готово к замеру.');
  return `
    <section class="card">
      <div class="section-heading"><h2>Скорость до HOSTKEY</h2><span>Москва · LibreSpeed</span></div>
      <p class="muted">Замер от этого браузера до тестового сервера. За один запуск — до 128 МиБ трафика.</p>
      <div class="toolbar">
        <button class="primary" type="button" id="speedtest-start" ${controller ? 'disabled' : ''}>Начать замер</button>
        <button class="secondary" type="button" id="speedtest-cancel" ${controller ? '' : 'hidden'}>Отменить</button>
      </div>
      <p class="muted" role="status">${message}</p>
      ${!controller && errors.length ? '<a class="speedtest-link" href="https://selectel.ru/speedtest/" target="_blank" rel="noopener noreferrer">Открыть тест Selectel</a>' : ''}
    </section>
    <div class="grid stats telemetry-block">
      ${card('Входящая скорость', download, 'Загрузка с сервера', 'arrow-down-to-line')}
      ${card('Исходящая скорость', upload, 'Отправка на сервер', 'arrow-up-to-line')}
      ${card('Задержка', latency, 'Медиана HTTPS-замеров', 'gauge')}
      ${card('Джиттер', jitter, 'Разброс задержки', 'activity')}
    </div>`;
}

function renderOoklaPanel() {
  return `
    <section class="card">
      <div class="section-heading"><h2>Speedtest by Ookla</h2></div>
      <a class="secondary speed-provider-link" href="https://www.speedtest.net/" target="_blank" rel="noopener noreferrer">
        Открыть Speedtest.net <i data-lucide="external-link" aria-hidden="true"></i>
      </a>
      <details class="telemetry-block" ${ooklaUrl ? 'open' : ''}>
        <summary>Подключить Speedtest Custom</summary>
        <p class="muted">Для встроенного теста нужен ваш адрес в Speedtest Custom. Разрешите адрес этой панели в настройке Embedded Test URLs у Ookla.</p>
        <form id="ookla-custom-form" class="form">
          <label>URL теста<input id="ookla-custom-url" type="url" value="${escapeHtml(ooklaUrl)}" placeholder="https://example.speedtestcustom.com/"></label>
          <div class="toolbar">
            <button class="secondary" type="submit">Применить</button>
            ${ooklaUrl ? '<button class="secondary" type="button" id="ookla-custom-clear">Убрать виджет</button>' : ''}
          </div>
        </form>
      </details>
      ${ooklaUrl ? `<iframe class="ookla-frame" title="Speedtest Custom by Ookla"
        src="${escapeHtml(ooklaUrl)}" sandbox="allow-scripts allow-same-origin allow-forms"></iframe>` : ''}
    </section>`;
}

function saveOoklaUrl(url) {
  ooklaUrl = url;
  try {
    if (url) localStorage.setItem(ooklaStorageKey, url);
    else localStorage.removeItem(ooklaStorageKey);
  } catch {
    // The current page can use the URL even when local storage is unavailable.
  }
  renderSpeedtest();
}

function renderSpeedtest() {
  const provider = speedtestState.provider;
  shell(`
    <div class="toolbar speed-providers" role="group" aria-label="Сервис проверки скорости">
      <button class="secondary" type="button" data-speed-provider="librespeed" aria-pressed="${provider === 'librespeed'}">LibreSpeed · HOSTKEY</button>
      <button class="secondary" type="button" data-speed-provider="ookla" aria-pressed="${provider === 'ookla'}">Speedtest by Ookla</button>
    </div>
    ${provider === 'librespeed' ? renderLibreSpeedPanel() : renderOoklaPanel()}`);
  for (const button of document.querySelectorAll('[data-speed-provider]')) {
    button.onclick = () => {
      if (button.dataset.speedProvider === provider) return;
      cancelSpeedtest();
      speedtestState.provider = button.dataset.speedProvider;
      renderSpeedtest();
    };
  }
  if (provider === 'librespeed') {
    document.querySelector('#speedtest-start').onclick = startSpeedtest;
    document.querySelector('#speedtest-cancel').onclick = cancelSpeedtest;
  } else {
    const input = document.querySelector('#ookla-custom-url');
    input.oninput = () => input.setCustomValidity('');
    document.querySelector('#ookla-custom-form').onsubmit = event => {
      event.preventDefault();
      const url = ooklaEmbedUrl(input.value);
      if (url) saveOoklaUrl(url);
      else {
        input.setCustomValidity('Введите HTTPS-адрес на поддомене speedtestcustom.com.');
        input.reportValidity();
      }
    };
    const clear = document.querySelector('#ookla-custom-clear');
    if (clear) clear.onclick = () => saveOoklaUrl(null);
  }
}

async function startSpeedtest() {
  if (speedtestState.controller) return;
  const controller = new AbortController();
  const previous = speedtestState.result;
  speedtestState.controller = controller;
  speedtestState.result = null;
  speedtestState.notice = null;
  try {
    speedtestState.result = await runSpeedtest(controller.signal, (stage, result) => {
      speedtestState.stage = stage;
      speedtestState.result = result;
      if (state.page === 'speedtest' && speedtestState.provider === 'librespeed') renderSpeedtest();
    });
  } catch {
    speedtestState.result = previous;
    speedtestState.notice = controller.signal.aborted ? 'Замер отменён.' : 'Не удалось завершить замер.';
  } finally {
    speedtestState.controller = null;
    speedtestState.stage = null;
    if (state.page === 'speedtest' && speedtestState.provider === 'librespeed') renderSpeedtest();
  }
}
