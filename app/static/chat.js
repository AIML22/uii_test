const dialog = document.querySelector('#llm-dialog');
const configForm = document.querySelector('#llm-form');
const keyInput = document.querySelector('#llm-key');
const urlInput = document.querySelector('#llm-url');
const modelInput = document.querySelector('#llm-model');
const configStatus = document.querySelector('#llm-status');
const closeConfig = document.querySelector('#llm-close');
const auxForm = document.querySelector('#aux-form');
let auxiliaryKind = 'embedding';
let profileLoadGeneration = 0;
const countdownDeadlines = {};
function formatLifetime(seconds) {
  seconds = Math.max(0, Math.floor(seconds));
  const days = Math.floor(seconds / 86400);
  const hours = Math.floor(seconds % 86400 / 3600);
  const minutes = Math.floor(seconds % 3600 / 60);
  return `${days} / ${String(hours).padStart(2, '0')} : ${String(minutes).padStart(2, '0')} : ${String(seconds % 60).padStart(2, '0')}`;
}
function startCountdown(id, seconds) { countdownDeadlines[id] = performance.now() + seconds * 1000; updateCountdowns(); }
function updateCountdowns() {
  for (const [id, deadline] of Object.entries(countdownDeadlines)) {
    const node = document.getElementById(id);
    if (node) node.textContent = formatLifetime(deadline ? (deadline - performance.now()) / 1000 : 0);
    if (deadline && performance.now() >= deadline) {
      countdownDeadlines[id] = 0;
      if (id === 'llm-countdown') clearKey(); else clearAuxKey();
    }
  }
}
setInterval(updateCountdowns, 1000);
function clearAuxKey() {
  const key = document.querySelector('#aux-key');
  if (key) { key.value = ''; key.type = 'password'; document.querySelector('#aux-reveal').textContent = t('Показать'); }
}
let configured = false;
function clearKey() {
  if (!keyInput) return;
  keyInput.value = '';
  keyInput.type = 'password';
  document.querySelector('#toggle-key').textContent = t('Показать');
}
async function openSettings() {
  if (!dialog) return;
  if (typeof appUser === 'undefined' || !appUser || !['admin', 'auditor'].includes(appUser.role)) return;
  const generation = ++profileLoadGeneration;
  clearKey(); clearAuxKey();
  configForm.hidden = false; auxForm.hidden = true;
  configStatus.textContent = '';
  if (!dialog.open) dialog.showModal();
  try {
    const response = await fetch('/api/llm-config?reveal=true', {cache: 'no-store'});
    if (!response.ok) throw new Error(t('Не удалось загрузить настройки.'));
    const data = await response.json();
    if (generation !== profileLoadGeneration || !dialog.open) return;
    configured = data.configured;
    keyInput.value = data.api_key;
    keyInput.readOnly = data.read_only; urlInput.readOnly = data.read_only; modelInput.readOnly = data.read_only;
    document.querySelector('#toggle-key').hidden = data.read_only;
    document.querySelector('#save-llm').hidden = data.read_only;
    document.querySelector('#delete-llm').hidden = data.read_only;
    document.querySelector('#llm-ttl').value = data.ttl_minutes;
    document.querySelector('#llm-ttl').readOnly = data.read_only;
    startCountdown('llm-countdown', data.remaining_seconds);
    configStatus.textContent = data.read_only ? t('Аудитор: только просмотр маски.') : t('Ключ хранится только в RAM.');
    urlInput.value = data.base_url;
    modelInput.value = data.model;
    closeConfig.hidden = false;
  } catch (error) { configStatus.textContent = error.message; }
}
document.querySelector('#menu-api').addEventListener('click', () => { document.querySelector('#settings-menu').close(); openSettings(); });
document.querySelector('#toggle-key')?.addEventListener('click', (event) => {
  keyInput.type = keyInput.type === 'password' ? 'text' : 'password';
  event.currentTarget.textContent = keyInput.type === 'password' ? t('Показать') : t('Скрыть');
});
closeConfig?.addEventListener('click', () => { clearKey(); clearAuxKey(); dialog.close(); });

dialog?.addEventListener('cancel', () => { profileLoadGeneration++; clearKey(); clearAuxKey(); });
dialog?.addEventListener('close', () => { profileLoadGeneration++; clearKey(); clearAuxKey(); });
window.addEventListener('pagehide', () => { clearKey(); clearAuxKey(); });
configForm?.addEventListener('submit', async (event) => {
  event.preventDefault();
  const save = configForm.querySelector('[type="submit"]');
  save.disabled = true;
  configStatus.textContent = t('Сохраняем общий ключ…');
  try {
    const response = await fetch('/api/llm-config', {method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({api_key: keyInput.value, base_url: urlInput.value, model: modelInput.value, ttl_minutes: Number(document.querySelector('#llm-ttl').value)})});
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || t('Не удалось сохранить настройки.'));
    configured = true;
    clearKey();
    dialog.close();
    document.querySelector('#connection-note').textContent = t('Общий LLM API доступен для всех пользователей.');
  } catch (error) { configStatus.textContent = error.message; }
  finally { save.disabled = false; }
});
document.querySelector('#delete-llm')?.addEventListener('click', async () => {
  if (!confirm(t('Удалить общий ключ для всех пользователей?'))) return;
  const response = await fetch('/api/llm-config', {method: 'DELETE'});
  if (response.ok) { clearKey(); dialog.close(); await checkSession(); }
  else configStatus.textContent = t('Нет прав или сессия завершена');
});
document.querySelectorAll('[data-profile]').forEach(tab => tab.addEventListener('click', () => {
  if (tab.dataset.profile === 'llm') openSettings();
  else openAuxiliary(tab.dataset.profile);
}));
async function openAuxiliary(kind) {
  if (!dialog || !appUser || !['admin', 'auditor'].includes(appUser.role)) return;
  const generation = ++profileLoadGeneration;
  clearKey(); clearAuxKey(); auxiliaryKind = kind;
  configForm.hidden = true; auxForm.hidden = false;
  document.querySelector('#embedding-fields').hidden = kind !== 'embedding';
  document.querySelector('#voice-fields').hidden = kind !== 'voice';
  document.querySelector('#aux-title').textContent = kind === 'embedding' ? t('Модель эмбеддингов для будущего RAG') : t('Голосовой ввод и озвучка');
  const status = document.querySelector('#aux-status'); status.textContent = t('Загрузка…');
  try {
    const response = await fetch(`/api/model-config/${kind}?reveal=true`, {cache: 'no-store'});
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || t('Не удалось загрузить настройки'));
    if (generation !== profileLoadGeneration || !dialog.open) return;
    const fields = {'aux-url': 'base_url', 'aux-model': 'model', 'aux-dimensions': 'dimensions',
      'aux-transcription': 'transcription_model', 'aux-tts': 'tts_model', 'aux-voice': 'voice', 'aux-ttl': 'ttl_minutes', 'aux-key': 'api_key'};
    for (const [id, field] of Object.entries(fields)) {
      document.getElementById(id).value = data[field] ?? '';
      document.getElementById(id).readOnly = data.read_only;
    }
    for (const id of ['aux-save', 'aux-delete', 'aux-reveal']) document.getElementById(id).hidden = data.read_only;
    startCountdown('aux-countdown', data.remaining_seconds);
    status.textContent = data.read_only ? t('Аудитор: только просмотр маски.') : t('Настройки подготовки интеграции; ключ этого профиля независим от LLM.');
  } catch (error) { status.textContent = error.message; }
}
document.querySelector('#aux-close')?.addEventListener('click', () => { clearAuxKey(); clearKey(); dialog.close(); });
document.querySelector('#aux-reveal')?.addEventListener('click', event => {
  const key = document.querySelector('#aux-key'); key.type = key.type === 'password' ? 'text' : 'password';
  event.currentTarget.textContent = key.type === 'password' ? t('Показать') : t('Скрыть');
});
auxForm?.addEventListener('submit', async event => {
  event.preventDefault();
  const status = document.querySelector('#aux-status'); const save = document.querySelector('#aux-save'); save.disabled = true;
  try {
    const payload = {api_key: document.querySelector('#aux-key').value, base_url: document.querySelector('#aux-url').value,
      ttl_minutes: Number(document.querySelector('#aux-ttl').value)};
    if (auxiliaryKind === 'embedding') Object.assign(payload, {model: document.querySelector('#aux-model').value, dimensions: Number(document.querySelector('#aux-dimensions').value)});
    else Object.assign(payload, {transcription_model: document.querySelector('#aux-transcription').value, tts_model: document.querySelector('#aux-tts').value, voice: document.querySelector('#aux-voice').value});
    const response = await fetch(`/api/model-config/${auxiliaryKind}`, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload)});
    const data = await response.json(); if (!response.ok) throw new Error(data.detail || t('Не удалось сохранить'));
    clearAuxKey(); await openAuxiliary(auxiliaryKind); status.textContent = t('Сохранено только в RAM.');
  } catch (error) { status.textContent = error.message; }
  finally { save.disabled = false; }
});
document.querySelector('#aux-delete')?.addEventListener('click', async () => {
  if (!confirm(t('Удалить ключ и параметры этого профиля из памяти?'))) return;
  const response = await fetch(`/api/model-config/${auxiliaryKind}`, {method: 'DELETE'});
  if (response.ok) { clearAuxKey(); await openAuxiliary(auxiliaryKind); }
});
async function checkSession() {
  try {
    const response = await fetch('/api/llm-status', {cache: 'no-store'});
    const data = await response.json();
    const previouslyConfigured = configured;
    configured = response.ok && data.configured;
    if (previouslyConfigured && !configured) clearKey();
    if (!configured) document.querySelector('#connection-note').textContent = t('Общий API-ключ не задан или истёк. Готовые ответы доступны без него. Для LLM обратитесь к администратору.');
    else document.querySelector('#connection-note').textContent = t('Общий LLM API доступен для всех пользователей.');
  } catch { document.querySelector('#connection-note').textContent = t('Не удалось проверить доступность общего ключа.'); }
}
checkSession();
setInterval(checkSession, 30000);
const form = document.querySelector('#chat-form');
const input = document.querySelector('#message');
const messages = document.querySelector('#messages');
const status = document.querySelector('#status');
const button = form.querySelector('button[type=submit]');
function append(role, text, messageId) {
  const item = document.createElement('div');
  item.className = `message ${role}`;
  if (messageId) item.dataset.messageId = messageId;
  const label = document.createElement('span');
  label.textContent = role === 'user' ? t('Вы') : t('Администратор');
  const body = document.createElement('p');
  body.textContent = text;
  item.append(label, body);
  messages.append(item);
  messages.scrollTop = messages.scrollHeight;
}
form.addEventListener('submit', async (event) => {
  event.preventDefault();
  const text = input.value;
  if (!text.trim() || button.disabled) return;
  hideQuestions();
  button.disabled = true;
  input.disabled = true;
  status.textContent = t('Администратор готовит ответ…');
  try {
    const response = await fetch('/api/chat', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({message: text})
    });
    const data = await response.json();
    if (response.status === 401 && typeof expireIdentity === 'function') await expireIdentity();
    if (response.status === 428) { configured = false; await checkSession(); }
    if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : t('Проверьте сообщение и повторите попытку.'));
    append('user', text);
    append('assistant', data.answer, data.message_id);
    input.value = '';
    status.textContent = '';
  } catch (error) {
    status.textContent = error instanceof TypeError ? t('Нет связи с сервером. Повторите попытку.') : error.message;
  } finally {
    button.disabled = false;
    input.disabled = false;
    input.focus();
  }
});
messages.scrollTop = messages.scrollHeight;

// Suggestions live inside the message field and preserve the administrator's order.
const questionToggle = document.querySelector('#question-toggle');
const questionList = document.querySelector('#message-questions');
const messageField = document.querySelector('.message-field');
function hideQuestions() {
  questionList.hidden = true;
  questionToggle.setAttribute('aria-expanded', 'false');
}
function showQuestions() {
  if (input.disabled || !questionList.children.length) return;
  questionList.hidden = false;
  questionToggle.setAttribute('aria-expanded', 'true');
}
questionToggle.addEventListener('click', () => questionList.hidden ? showQuestions() : hideQuestions());
input.addEventListener('click', showQuestions);
input.addEventListener('input', hideQuestions);
questionList.addEventListener('click', event => {
  const choice = event.target.closest('.message-question');
  if (!choice || input.disabled) return;
  input.value = choice.dataset.question;
  hideQuestions();
  input.focus(); // Selection fills the field; sending is a separate explicit action.
});
messageField.addEventListener('keydown', event => {
  if (event.key === 'Escape') { hideQuestions(); input.focus(); return; }
  if (!['ArrowDown', 'ArrowUp'].includes(event.key)) return;
  event.preventDefault();
  showQuestions();
  const choices = [...questionList.querySelectorAll('.message-question')];
  if (!choices.length) return;
  const current = choices.indexOf(document.activeElement);
  const next = current < 0 ? (event.key === 'ArrowDown' ? 0 : choices.length - 1)
    : (current + (event.key === 'ArrowDown' ? 1 : -1) + choices.length) % choices.length;
  choices[next].focus();
});
document.addEventListener('click', event => { if (!messageField.contains(event.target)) hideQuestions(); });
messageField.addEventListener('focusout', event => { if (!messageField.contains(event.relatedTarget)) hideQuestions(); });
async function refreshQuestions() {
  const response = await fetch('/api/questions', {cache: 'no-store'});
  if (!response.ok) throw new Error(t('Не удалось обновить вопросы'));
  const questions = await response.json();
  hideQuestions();
  questionList.replaceChildren();
  for (const item of questions) {
    const choice = document.createElement('button');
    choice.type = 'button'; choice.className = 'message-question';
    choice.setAttribute('role', 'option'); choice.setAttribute('aria-selected', 'false');
    choice.textContent = item.question; choice.dataset.question = item.question;
    questionList.append(choice);
  }
  questionToggle.disabled = !questions.length;
}
