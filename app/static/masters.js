(() => {
  const get = id => document.getElementById(id);
  const viewerRole = get('workshop-controls').dataset.role;
  const inbox = get('workshop-inbox');
  const filter = get('workshop-filter');
  const status = get('workshop-status');
  const composer = get('workshop-message-form');
  const recipient = get('workshop-recipient');
  const directory = get('master-directory');
  const masterSelect = get('master-entry');
  let masters = [];
  let activeId = null;
  let offset = 0;
  let listVersion = 0;
  let threadVersion = 0;

  async function request(url, method = 'GET', data) {
    const response = await fetch(url, {
      method,
      headers: data ? {'Content-Type': 'application/json'} : undefined,
      body: data ? JSON.stringify(data) : undefined
    });
    if (!response.ok) {
      if (response.status === 401) await expireIdentity();
      const error = await response.json();
      throw new Error(typeof error.detail === 'string' ? error.detail : t('Проверьте заполнение и длину полей.'));
    }
    return response.json();
  }

  async function run(target, action, button) {
    target.textContent = '';
    if (button) button.disabled = true;
    try {
      await action();
    } catch (error) {
      target.textContent = error.message;
    } finally {
      if (button) button.disabled = false;
    }
  }

  function setOptions(select, choices, baseCount) {
    if (!select) return;
    const old = select.value;
    select.options.length = baseCount;
    for (const master of choices) {
      const name = master.active ? master.name : master.name + ' · ' + t('Удалён');
      select.add(new Option(name, String(master.id)));
    }
    if ([...select.options].some(option => option.value === old)) select.value = old;
  }

  async function loadRecipients() {
    const choices = await request('/api/workshop-recipients');
    for (const [select, options, baseCount] of [[recipient, choices.start, 1], [filter, choices.filter, 2]]) {
      if (!select) continue;
      const previous = select.value;
      select.options.length = baseCount;
      for (const {name, value} of options) select.add(new Option(name, value));
      if ([...select.options].some(option => option.value === previous)) select.value = previous;
    }
  }

  async function loadMasters() {
    masters = await request('/api/masters');
    setOptions(masterSelect, masters.filter(master => master.active), 1);
  }

  function clearThread() {
    ++threadVersion;
    activeId = null;
    get('workshop-thread-title').textContent = '';
    get('workshop-transcript').replaceChildren();
    composer.hidden = true;
  }

  async function showThread(id) {
    const version = ++threadVersion;
    const thread = await request('/api/workshop-dialogs/' + id);
    if (version !== threadVersion) return;
    if (activeId !== id) get('workshop-message').value = '';
    activeId = id;
    get('workshop-thread-title').textContent = viewerRole === 'master' && thread.master_name !== 'LLM'
      ? thread.client : thread.master_name;
    const fragment = document.createDocumentFragment();
    for (const message of thread.messages) {
      const entry = document.createElement('div');
      entry.className = 'message ' + (message.role === 'user' ? 'user' : 'assistant');
      const at = document.createElement('span');
      at.textContent = message.role === 'user' ? thread.client : thread.master_name;
      const text = document.createElement('p');
      text.textContent = message.content;
      entry.append(at, text);
      fragment.append(entry);
    }
    const transcript = get('workshop-transcript');
    transcript.replaceChildren(fragment);
    transcript.scrollTop = transcript.scrollHeight;
    composer.hidden = !thread.can_write;
  }

  async function loadThreads() {
    const version = ++listVersion;
    const params = new URLSearchParams({recipient: filter.value, offset: String(offset)});
    const threads = await request('/api/workshop-dialogs?' + params);
    if (version !== listVersion) return;
    const list = get('workshop-threads');
    list.replaceChildren();
    for (const thread of threads) {
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = thread.master_name + ' · ' + thread.client + ' · ' +
        new Date(thread.started_at * 1000).toLocaleString(document.documentElement.lang);
      button.addEventListener('click', () => run(status, () => showThread(thread.conversation_id)));
      list.append(button);
    }
    if (!threads.length) list.textContent = t('Диалоги не найдены.');
    get('workshop-prev').hidden = offset === 0;
    get('workshop-next').hidden = threads.length < 50;
  }

  function navigateThreads(delta = 0) {
    offset = delta ? Math.max(0, offset + delta) : 0;
    clearThread();
    return run(status, loadThreads);
  }

  get('open-workshop-inbox').addEventListener('click', () => {
    inbox.showModal();
    run(status, async () => {
      await loadRecipients();
      await navigateThreads();
    });
  });
  get('refresh-workshop-inbox').addEventListener('click', event => run(status, async () => {
    await loadRecipients();
    await loadThreads();
    if (activeId) await showThread(activeId);
  }, event.currentTarget));
  filter.addEventListener('change', () => navigateThreads());
  get('workshop-prev').addEventListener('click', () => navigateThreads(-50));
  get('workshop-next').addEventListener('click', () => navigateThreads(50));
  get('new-workshop-dialog')?.addEventListener('submit', event => {
    event.preventDefault();
    run(get('workshop-start-status'), async () => {
      const choice = recipient.value;
      const payload = choice.startsWith('user-') ? {master_user_id: Number(choice.slice(5))}
        : {master_id: choice ? Number(choice) : null};
      const result = await request('/api/workshop-dialogs', 'POST', payload);
      if (!choice) {
        location.reload();
        return;
      }
      inbox.showModal();
      filter.value = choice;
      offset = 0;
      clearThread();
      await run(status, async () => {
        await loadThreads();
        await showThread(result.conversation_id);
        get('workshop-message').focus();
      });
    }, event.submitter);
  });
  composer.addEventListener('submit', event => {
    event.preventDefault();
    const message = get('workshop-message');
    const id = activeId;
    if (!id || !message.value.trim()) return;
    run(status, async () => {
      await request('/api/workshop-dialogs/' + id + '/messages', 'POST', {message: message.value});
      if (activeId === id) {
        message.value = '';
        await showThread(id);
      }
    }, event.submitter);
  });

  if (directory) {
    const masterStatus = get('master-status');
    function fillEditor() {
      const master = masters.find(entry => String(entry.id) === masterSelect.value);
      get('master-name').value = master?.stored_name || '';
      get('master-info').value = master?.info || '';
      const fallback = master && [1, 2].includes(master.id);
      get('master-login').disabled = Boolean(fallback);
      get('master-login').value = fallback ? '' : master?.account_login || '';
      get('master-tag').textContent = master?.tag || '';
      get('remove-master').hidden = !master;
    }
    get('menu-masters').addEventListener('click', () => {
      get('settings-menu').close();
      directory.showModal();
      run(masterStatus, async () => {
        await loadMasters();
        fillEditor();
      });
    });
    masterSelect.addEventListener('change', fillEditor);
    get('master-editor').addEventListener('submit', event => {
      event.preventDefault();
      run(masterStatus, async () => {
        const id = masterSelect.value;
        const result = await request(id ? '/api/masters/' + id : '/api/masters', id ? 'PUT' : 'POST', {
          name: get('master-name').value, info: get('master-info').value, account_login: get('master-login').value
        });
        await loadMasters();
        masterSelect.value = String(result.id);
        fillEditor();
        masterStatus.textContent = t('Сохранено.');
      }, event.submitter);
    });
    get('remove-master').addEventListener('click', event => {
      if (!confirm(t('Удалить мастера из списка новых диалогов?'))) return;
      run(masterStatus, async () => {
        await request('/api/masters/' + masterSelect.value, 'DELETE');
        await loadMasters();
        fillEditor();
        masterStatus.textContent = t('Мастер удалён.');
      }, event.currentTarget);
    });
  }

  run(get('workshop-start-status'), loadRecipients);
})();
