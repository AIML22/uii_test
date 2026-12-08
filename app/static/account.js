// UI restrictions are mirrored by server-side role checks on every endpoint.
let appUser = null;
let selectedUser = null;
const roles = {client: t('Клиент'), admin: t('Администратор'), auditor: t('Аудитор'), master: t('Мастер')};
const el = id => document.getElementById(id);
function notice(text) { el('notice-text').textContent = text; el('notice-dialog').showModal(); }
async function api(path, method = 'GET', body) {
  const response = await fetch(path, {method, cache: 'no-store', headers: {'Content-Type': 'application/json'}, body: body === undefined ? undefined : JSON.stringify(body)});
  const data = await response.json();
  if (!response.ok) throw new Error(data.detail || t('Не удалось выполнить запрос'));
  return data;
}
async function refreshIdentity() {
  const previousUser = appUser;
  appUser = (await api('/api/auth/me')).user;
  if (previousUser && appUser && previousUser.role !== appUser.role) { location.reload(); return; }
  if (previousUser && !appUser) { await expireIdentity(); return; }
  el('identity-label').textContent = appUser ? t(`${appUser.login} · ${roles[appUser.role]}${appUser.is_bootstrap ? t(' (аварийный вход)') : ''}`) : t('Гость');
  el('login-button').hidden = Boolean(appUser);
  el('logout-button').hidden = !appUser;
  el('inline-auth-form').hidden = Boolean(appUser);
  if (appUser) el('inline-password').value = '';
  const privileged = appUser && ['admin', 'auditor'].includes(appUser.role);
  el('menu-api').hidden = !privileged;
  el('menu-api').textContent = appUser?.role === 'auditor' ? t('API-ключ LLM (маска)') : t('Общий API-ключ LLM');
  el('menu-users').hidden = !privileged;
  el('dialog-history').hidden = !appUser || !appUser.id;
  // Admins/auditors open their own account from the user list.
  el('menu-account').hidden = !appUser || Boolean(privileged);
}
for (const button of document.querySelectorAll('[data-close]')) button.addEventListener('click', () => el(button.dataset.close).close());
el('settings-button').addEventListener('click', async () => {
  try { await refreshIdentity(); el('settings-menu').showModal(); } catch (error) { notice(error.message); }
});
el('login-button').addEventListener('click', () => el('auth-dialog').showModal());
el('auth-dialog').addEventListener('close', () => { el('auth-password').value = ''; });
el('auth-form').addEventListener('submit', async event => {
  event.preventDefault();
  try {
    await api(`/api/auth/${event.submitter.value}`, 'POST', {login: el('auth-login').value, password: el('auth-password').value});
    el('auth-password').value = '';
    location.reload(); // Login rotates the conversation and clears the old API session.
  } catch (error) { el('auth-status').textContent = error.message; }
});
el('inline-auth-form').addEventListener('submit', async event => {
  event.preventDefault();
  const buttons = event.currentTarget.querySelectorAll('button');
  for (const button of buttons) button.disabled = true;
  try {
    const action = event.submitter?.value || 'login';
    await api(`/api/auth/${action}`, 'POST', {login: el('inline-login').value, password: el('inline-password').value});
    el('inline-password').value = '';
    location.reload();
  } catch (error) { el('inline-auth-status').textContent = error.message; }
  finally { for (const button of buttons) button.disabled = false; }
});
el('logout-button').addEventListener('click', async () => { try { await api('/api/logout', 'POST'); location.reload(); } catch (error) { notice(error.message); } });
async function showUser(id) {
  selectedUser = await api(`/api/users/${id}`);
  el('user-login').value = selectedUser.login;
  el('user-role').value = selectedUser.role;
  el('user-comment').value = selectedUser.comment;
  el('user-context').value = selectedUser.context;
  el('user-dialog-select').replaceChildren();
  for (const dialog of selectedUser.dialogs || []) {
    const option = document.createElement('option'); option.value = dialog.id;
    option.textContent = new Date(dialog.started_at * 1000).toLocaleString(document.documentElement.lang) + (dialog.ended_at ? t(' · завершён') : t(' · активен'));
    el('user-dialog-select').append(option);
  }
  const admin = appUser.role === 'admin';
  const own = selectedUser.id === appUser.id;
  el('user-role').disabled = !admin;
  el('user-comment').readOnly = !admin;
  el('user-context').readOnly = !admin;
  el('save-user').disabled = !admin && !own;
  el('own-password').hidden = !own;
  el('reset-user-password').hidden = !admin || own;
  el('delete-user').hidden = !admin || own;
  el('user-status').textContent = selectedUser.must_change_password && own ? t('После сброса рекомендуется сменить временный пароль.') : '';
  el('current-password').value = '';
  el('new-password').value = '';
  el('user-dialog').showModal();
}
el('menu-account').addEventListener('click', async () => {
  el('settings-menu').close();
  if (!appUser) { notice(t('Войдите или зарегистрируйтесь для просмотра учётной записи.')); return; }
  try { await showUser(appUser.id); } catch (error) { notice(error.message); }
});
async function loadUsers() {
  const users = await api('/api/users');
  el('users-list').replaceChildren();
  for (const user of users) {
    const row = document.createElement('div'); row.className = 'user-row';
    const text = document.createElement('span'); text.textContent = `${user.login} · ${roles[user.role]} · ${user.comment}`;
    const button = document.createElement('button'); button.type = 'button'; button.textContent = '⚙'; button.setAttribute('aria-label', t(`Открыть ${user.login}`));
    button.addEventListener('click', () => showUser(user.id).catch(error => notice(error.message)));
    const actions = document.createElement('div'); actions.className = 'user-actions'; actions.append(button);
    if (appUser.role === 'admin') {
      const remove = document.createElement('button'); remove.type = 'button'; remove.className = 'danger-button'; remove.textContent = t('Удалить');
      remove.setAttribute('aria-label', t(`Удалить ${user.login}`));
      remove.disabled = user.id === appUser.id || (user.role === 'admin' && users.filter(u => u.role === 'admin').length === 1);
      remove.addEventListener('click', () => removeUser(user.id, user.login));
      actions.append(remove);
    }
    row.append(text, actions); el('users-list').append(row);
  }
}
async function removeUser(id, login) {
  if (!confirm(t(`Удалить пользователя ${login}, его контекст и переписку? Отменить удаление нельзя.`))) return;
  try {
    await api(`/api/users/${id}`, 'DELETE');
    if (selectedUser?.id === id && el('user-dialog').open) el('user-dialog').close();
    await loadUsers();
  } catch (error) { notice(error.message); }
}
el('delete-user').addEventListener('click', () => removeUser(selectedUser.id, selectedUser.login));
el('menu-users').addEventListener('click', async () => {
  el('settings-menu').close();
  try { await loadUsers(); el('users-dialog').showModal(); } catch (error) { notice(error.message); }
});
el('user-form').addEventListener('submit', async event => {
  event.preventDefault();
  try {
    if (appUser.role === 'admin') {
      selectedUser = await api(`/api/users/${selectedUser.id}`, 'PATCH', {role: el('user-role').value, comment: el('user-comment').value, context: el('user-context').value, context_dialog_id: el('user-dialog-select').value ? Number(el('user-dialog-select').value) : null});
      el('user-status').textContent = t('Изменения сохранены');
      await refreshIdentity();
      if (appUser && ['admin', 'auditor'].includes(appUser.role)) await loadUsers();
      else if (!appUser) {
        el('user-dialog').close(); el('users-dialog').close();
        notice(t('Первый администратор назначен. Аварийный вход отключён; войдите под зарегистрированным администратором.'));
        await checkSession();
        return;
      }
    }
    if (selectedUser.id === appUser?.id && el('new-password').value) {
      await changeOwnPassword(false);
    } else if (appUser.role !== 'admin') {
      el('user-status').textContent = t('Для смены пароля введите текущий и новый пароль. Остальные поля доступны только для просмотра.');
    }
  } catch (error) { el('user-status').textContent = error.message; }
});
el('show-new-password').addEventListener('change', event => { el('new-password').type = event.target.checked ? 'text' : 'password'; });
async function changeOwnPassword(reset) {
  try {
    const data = await api('/api/account/password', 'POST', {current_password: el('current-password').value, new_password: reset ? null : el('new-password').value});
    el('current-password').value = ''; el('new-password').value = '';
    el('user-status').textContent = data.temporary_password ? t(`Новый временный пароль (скопируйте сейчас): ${data.temporary_password}`) : t('Пароль изменён. Остальные сессии завершены.');
    // Password rotation starts a new authenticated dialog: discard the old
    // transcript in this page while keeping the one-time password notice visible.
    const greeting = el('messages').firstElementChild?.cloneNode(true);
    el('messages').replaceChildren(...(greeting ? [greeting] : []));
    el('message').value = '';
    el('dialog-history').open = false;
    el('dialog-history-text').textContent = '';
    await checkSession();
  } catch (error) { el('user-status').textContent = error.message; }
}
el('change-password').addEventListener('click', () => changeOwnPassword(false));
el('reset-own-password').addEventListener('click', () => changeOwnPassword(true));
el('reset-user-password').addEventListener('click', async () => {
  if (!confirm(t(`Сбросить пароль ${selectedUser.login}? Его сессии входа будут завершены.`))) return;
  try {
    const data = await api(`/api/users/${selectedUser.id}/reset-password`, 'POST');
    el('user-status').textContent = t(`Временный пароль (передайте пользователю): ${data.temporary_password}`);
  } catch (error) { el('user-status').textContent = error.message; }
});
el('user-dialog').addEventListener('close', () => {
  el('current-password').value = ''; el('new-password').value = ''; el('new-password').type = 'password'; el('show-new-password').checked = false; el('user-status').textContent = '';
});
function readQuestions() {
  return [...el('knowledge-editor').querySelectorAll('.knowledge-row')].map(row => ({
    question: row.querySelector('.knowledge-question').value,
    answer: row.querySelector('.knowledge-answer').value
  }));
}
function renderQuestions(rows) {
  const editable = appUser?.role === 'admin';
  el('knowledge-editor').replaceChildren();
  rows.forEach((item, index) => {
    const row = document.createElement('section'); row.className = 'knowledge-row';
    const questionLabel = document.createElement('label'); questionLabel.textContent = t(`Вопрос ${index + 1} (@вопрос_${index + 1})`);
    const question = document.createElement('input'); question.className = 'knowledge-question'; question.value = item.question; question.required = true; question.maxLength = 500; question.readOnly = !editable;
    const answerLabel = document.createElement('label'); answerLabel.textContent = t(`Ответ или шаблон (@ответ_${index + 1})`);
    const answer = document.createElement('textarea'); answer.className = 'knowledge-answer'; answer.value = item.answer; answer.required = true; answer.maxLength = 6000; answer.readOnly = !editable;
    questionLabel.append(question); answerLabel.append(answer); row.append(questionLabel, answerLabel);
    if (editable) {
      const actions = document.createElement('div'); actions.className = 'dialog-actions';
      for (const [label, change] of [[t('↑ Выше'), -1], [t('↓ Ниже'), 1], [t('Удалить вопрос'), 0]]) {
        const move = document.createElement('button'); move.type = 'button'; move.textContent = label;
        move.disabled = (change === -1 && index === 0) || (change === 1 && index === rows.length - 1);
        move.addEventListener('click', () => {
          const updated = readQuestions();
          if (change === 0) updated.splice(index, 1);
          else [updated[index], updated[index + change]] = [updated[index + change], updated[index]];
          renderQuestions(updated);
        });
        actions.append(move);
      }
      row.append(actions);
    }
    el('knowledge-editor').append(row);
  });
  el('add-question').hidden = !editable;
}
el('add-question').addEventListener('click', () => renderQuestions([...readQuestions(), {question: '', answer: ''}]));
const interfaceTextFields = ['header_eyebrow', 'header_tagline', 'sidebar_heading', 'sidebar_intro', 'sidebar_note', 'footer_tagline', 'welcome_message'];
el('menu-app').addEventListener('click', async () => {
  el('settings-menu').close();
  if (!appUser || !['admin', 'auditor'].includes(appUser.role)) { notice(t('Необходимо войти под ролью администратора. Аудитору доступен просмотр.')); return; }
  try {
    const data = await api('/api/application-config');
    for (const name of ['name', 'hours', 'contacts', 'address', 'services']) {
      el(`business-${name}`).value = name === 'services' ? JSON.stringify(data[name], null, 2) : data[name];
      el(`business-${name}`).readOnly = appUser.role !== 'admin';
    }
    for (const name of interfaceTextFields) {
      el(`copy-${name}`).value = data.interface_texts[name];
      el(`copy-${name}`).readOnly = appUser.role !== 'admin';
    }
    for (const [id, key] of [['business-session-timeout', 'session_timeout_minutes'], ['business-key-ttl', 'llm_key_ttl_minutes'], ['business-system-prompt', 'system_prompt']]) {
      el(id).value = data[key]; el(id).readOnly = appUser.role !== 'admin';
    }
    renderQuestions(data.questions || []);
    el('translate-settings').hidden = appUser.role !== 'admin';
    el('save-business').disabled = appUser.role !== 'admin';
    el('business-status').textContent = appUser.role === 'auditor' ? t('Режим аудитора: только просмотр') : '';
    el('business-dialog').showModal();
  } catch (error) { notice(error.message); }
});
el('business-form').addEventListener('submit', async event => {
  event.preventDefault();
  try {
    const data = {};
    for (const name of ['name', 'hours', 'contacts', 'address']) data[name] = el(`business-${name}`).value;
    data.services = JSON.parse(el('business-services').value);
    data.questions = readQuestions();
    data.session_timeout_minutes = Number(el('business-session-timeout').value);
    data.llm_key_ttl_minutes = Number(el('business-key-ttl').value);
    data.system_prompt = el('business-system-prompt').value;
    data.interface_texts = Object.fromEntries(interfaceTextFields.map(name => [name, el(`copy-${name}`).value]));
    await api('/api/application-config', 'PUT', data);
    await refreshQuestions();
    el('business-status').textContent = t('Сохранено. Для обновления названия и контактов на странице обновите её.');
  } catch (error) { el('business-status').textContent = error.message; }
});
refreshIdentity().catch(error => { el('identity-label').textContent = error.message; });

// Real input/scroll activity extends authentication; status polling never does.
let lastActivitySent = 0;
let expiringIdentity = false;
async function expireIdentity() {
  if (expiringIdentity) return;
  expiringIdentity = true;
  clearKey();
  for (const dialog of document.querySelectorAll('dialog[open]')) dialog.close();
  // Reload discards the former user's transcript and server clears the expired cookie.
  location.reload();
}
for (const eventName of ['pointerdown', 'keydown', 'scroll']) {
  document.addEventListener(eventName, event => {
    if (!event.isTrusted || !appUser || Date.now() - lastActivitySent < 15000) return;
    lastActivitySent = Date.now();
    api('/api/activity', 'POST').catch(() => refreshIdentity().catch(() => {}));
  }, {passive: true, capture: true});
}
setInterval(() => { if (appUser) refreshIdentity().catch(() => {}); }, 10000);
el('user-dialog-select').addEventListener('change', () => {
  const dialog = selectedUser?.dialogs?.find(item => String(item.id) === el('user-dialog-select').value);
  el('user-context').value = dialog?.context || '';
});
el('dialog-history').addEventListener('toggle', async () => {
  if (!el('dialog-history').open || !appUser?.id) return;
  try {
    const dialogs = await api('/api/dialogs'); el('dialog-history-list').replaceChildren();
    for (const dialog of dialogs) {
      const button = document.createElement('button'); button.type = 'button';
      button.textContent = new Date(dialog.started_at * 1000).toLocaleString(document.documentElement.lang) + (dialog.ended_at ? t(' · завершён') : t(' · активен'));
      button.addEventListener('click', async () => {
        try {
          const data = await api(`/api/dialogs/${dialog.conversation_id}`);
          el('dialog-history-text').textContent = data.messages.length ? data.messages.map(m => t(`${m.role === 'user' ? t('Вы') : t('Администратор')}: ${m.content}`)).join('\n\n') : data.context;
        } catch (error) { el('dialog-history-text').textContent = error.message; }
      }); el('dialog-history-list').append(button);
    }
  } catch (error) { el('dialog-history-text').textContent = error.message; }
});

el('translate-settings').addEventListener('click', async () => {
  if (appUser?.role !== 'admin' || !confirm(t('Перевести настройки из другого языка? Тексты будут отправлены LLM-провайдеру и заменят текущий перевод.'))) return;
  el('translate-settings').disabled = true;
  try { await api('/api/application-config/translate', 'POST'); location.reload(); }
  catch(error) { el('business-status').textContent = error.message; }
  finally { el('translate-settings').disabled = false; }
});
