'use strict';

const form = document.querySelector('#telegram-form');
const tokenField = document.querySelector('#telegram-token');
const chatField = document.querySelector('#telegram-chat');
const statusLine = document.querySelector('#telegram-status');
const errorLine = document.querySelector('#telegram-result');
const feedback = document.querySelector('#telegram-feedback');
const testButton = document.querySelector('#telegram-test');
const disableButton = document.querySelector('#telegram-disable');
const code = Array.from(crypto.getRandomValues(new Uint8Array(6)), byte => byte.toString(16).padStart(2, '0')).join('');
document.querySelector('#telegram-pairing').textContent = `/start ${code}`;
let configured = false;

async function telegramRequest(suffix = '', method = 'GET', body) {
  const response = await fetch(`/api/telegram${suffix}`, {
    method, headers: { Authorization: 'Bearer netscope-local-token', 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (response.status === 204) return null;
  const data = await response.json();
  if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Проверьте токен и Chat ID.');
  return data;
}

function showStatus(state) {
  configured = state.configured;
  chatField.value = state.chat_id || '';
  tokenField.placeholder = configured ? 'Оставьте пустым, чтобы сохранить токен' : '';
  const sent = state.last_sent_at ? ` Последнее уведомление ${new Date(state.last_sent_at).toLocaleString()}.` : '';
  statusLine.textContent = configured ? `Отправка включена.${sent}${state.last_error ? ` ${state.last_error}` : ''}` : 'Отправка выключена.';
  testButton.disabled = disableButton.disabled = !configured;
}

async function perform(operation) {
  for (const button of form.querySelectorAll('button')) button.disabled = true;
  errorLine.hidden = feedback.hidden = true;
  try {
    const message = await operation();
    if (message) {
      feedback.textContent = message;
      feedback.hidden = false;
    }
  } catch (error) {
    errorLine.textContent = error.message;
    errorLine.hidden = false;
  } finally {
    for (const button of form.querySelectorAll('button')) button.disabled = false;
    testButton.disabled = disableButton.disabled = !configured;
  }
}

document.querySelector('#telegram-find').onclick = () => perform(async () => {
  if (!tokenField.value.trim()) throw new Error('Введите токен бота.');
  const result = await telegramRequest('/chat', 'POST', { token: tokenField.value.trim(), code });
  chatField.value = result.chat_id;
  return 'Чат найден. Нажмите «Сохранить», чтобы включить отправку.';
});

form.onsubmit = event => {
  event.preventDefault();
  return perform(async () => {
    const state = await telegramRequest('', 'PUT', { token: tokenField.value.trim() || null, chat_id: chatField.value.trim() });
    tokenField.value = '';
    showStatus(state);
    return 'Настройки сохранены.';
  });
};

testButton.onclick = () => perform(async () => {
  await telegramRequest('/test', 'POST');
  return 'Тестовое сообщение отправлено.';
});

disableButton.onclick = () => perform(async () => {
  await telegramRequest('', 'DELETE');
  tokenField.value = '';
  showStatus({ configured: false });
  return 'Telegram отключён.';
});

perform(async () => showStatus(await telegramRequest()));
