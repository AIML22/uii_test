const byId = id => document.getElementById(id)
const tabHeaders = {'X-Tab':crypto.randomUUID().replaceAll('-', '')}
const dialog = byId('settings'), menu = byId('menu'), gear = byId('gear')
const connection = byId('connection'), secret = byId('secret')
function details(parent, text) {
  const button = add(parent,'button','ПОДРОБНЕЕ','more')
  button.type = 'button'
  const trace = add(parent,'pre',text || 'Диагностика отсутствует. Повторите загрузку.', 'debug')
  trace.hidden = true
  button.setAttribute('aria-expanded','false')
  button.onclick = () => {
    trace.hidden = !trace.hidden
    button.setAttribute('aria-expanded',String(!trace.hidden))
  }
}
function toggleMenu(show) {
  menu.hidden = !show
  gear.setAttribute('aria-expanded',String(show))
}
gear.onclick = () => toggleMenu(menu.hidden)
document.addEventListener('click', e => {
  if (!e.target.closest('.tools')) toggleMenu(false)
})
document.addEventListener('keydown', e => {
  if (e.key === 'Escape') toggleMenu(false)
})
async function settings(open=false, options={}) {
  const failure = byId('failure')
  failure.replaceChildren()
  try {
    const response = await fetch('/settings',{headers:{...tabHeaders,'Content-Type':'application/json'},...options})
    const data = await response.json()
    if (!response.ok) {
      failure.textContent = data.error
      details(failure,data.details || response.status + ' ' + data.error)
      return
    }
    connection.textContent = data.configured ? 'Ключ введён · ' + data.api_url + ' · ' + data.model :
      'Введите API-KEY через ⚙ → AI API'
    if (open) {
      byId('url').value = data.api_url
      byId('model').value = data.model
      dialog.showModal()
    } else if (options.method) dialog.close()
  } catch (err) {
    const target = dialog.open ? failure : connection
    target.textContent = 'Не удалось получить настройки.'
    details(target,err.stack)
  }
}
byId('api').onclick = () => { toggleMenu(false); settings(true) }
byId('cancel').onclick = () => dialog.close()
dialog.onclose = () => { secret.value = '' }
byId('prefs').onsubmit = event => {
  event.preventDefault()
  settings(false,{method:'POST',body:JSON.stringify({
    api_url:byId('url').value,model:byId('model').value,key:secret.value.trim()
  })})
  secret.value = ''
}
window.addEventListener('pagehide', () => {
  secret.value = ''
  fetch('/settings',{method:'DELETE',headers:tabHeaders,keepalive:true}).catch(()=>{})
})
window.addEventListener('pageshow', () => settings())
setInterval(async () => {
  try {
    const result = await fetch('/settings',{method:'PATCH',headers:tabHeaders})
    if (!(await result.json()).configured) connection.textContent = 'Введите API-KEY через ⚙ → AI API'
  } catch { /* The history poll reports network failures. */ }
},60000)
const file = document.querySelector('#file'), choose = document.querySelector('#choose')
const historyBox = document.querySelector('#history'), warning = document.querySelector('#warning')
const states = {processing:'Обрабатывается', ready:'Готово', error:'Ошибка'}
const sections = [
  ['overview','Краткое содержание'],
  ['decisions','Решения','Решений не зафиксировано'],
  ['tasks','Задачи','Задач не зафиксировано'],
  ['questions','Открытые вопросы','Открытых вопросов не осталось']
]
let debugInfo, busy = false, pending, message = '', sequence = 0
function add(parent, tag, text = '', cls = '') {
  const el = document.createElement(tag)
  el.textContent = text
  el.className = cls
  parent.append(el)
  return el
}
const cloud = byId('cloud'), link = byId('link')
function selectSource(remote) {
  cloud.hidden = !remote
  choose.hidden = remote
  byId('local').setAttribute('aria-pressed', String(!remote))
  byId('remote').setAttribute('aria-pressed', String(remote))
  if (remote) link.focus()
}
byId('local').onclick = () => selectSource(false)
byId('remote').onclick = () => selectSource(true)
function retry(parent, remote = !cloud.hidden) {
  const button = add(parent,'button','Загрузить повторно','retry')
  button.onclick = () => {
    selectSource(remote)
    if (!remote) file.click()
  }
}
function card(row, previous) {
  const el = document.createElement('article')
  el.id = 'm' + row.id
  el.dataset.status = row.status
  add(el,'span',states[row.status],row.status)
  add(el,'h3',row.name)
  add(el,'time',new Date(row.date).toLocaleString('ru-RU'))
  if (row.status === 'error') {
    add(el,'p',row.error)
    details(el,row.details)
    retry(el,row.source === 'cloud')
  }
  if (row.status === 'ready') {
    const notes = add(el,'details')
    notes.open = previous === 'processing' || pending === row.id
    add(notes,'summary','Конспект')
    for (const [key,title,empty] of sections) {
      add(notes,'h4',title)
      const value = row.notes[key]
      if (key === 'overview') add(notes,'p',value)
      else if (!value.length) add(notes,'p',empty)
      else {
        const list = add(notes,'ul')
        for (const item of value) add(list,'li',item)
      }
    }
    const transcript = add(el,'details')
    add(transcript,'summary','Расшифровка')
    add(transcript,'p',row.transcript)
  }
  return el
}
function disable(on) {
  link.disabled = file.disabled = choose.disabled = on
  byId('progress').textContent = on ? 'Обрабатывается' : ''
  choose.textContent = on ? 'Обрабатывается' : 'Загрузить запись'
  document.querySelectorAll('.retry').forEach(b => b.disabled = on)
}
async function refresh() {
  const n = ++sequence
  try {
    const data = await (await fetch('/meetings')).json()
    if (n !== sequence) return
    const notice = message || data.warning
    if (warning.dataset.notice !== notice) {
      warning.dataset.notice = notice
      warning.textContent = notice
      if (notice) details(warning,debugInfo || data.details)
      if (message) retry(warning)
    }
    const ids = new Set(data.rows.map(r => 'm'+r.id))
    for (const el of [...historyBox.children]) if (!ids.has(el.id)) el.remove()
    if (!ids.size) add(historyBox,'p','Здесь появятся обработанные встречи')
    data.rows.forEach((row,i) => {
      const old = document.getElementById('m'+row.id)
      if (old?.dataset.status === row.status && old.querySelector('h3').textContent === row.name) return
      const el = card(row,old?.dataset.status)
      if (old) old.replaceWith(el)
      else historyBox.insertBefore(el,historyBox.children[i] || null)
    })
    disable(busy || data.busy)
  } catch (err) {
    if (warning.dataset.notice !== 'offline') {
      warning.dataset.notice = 'offline'
      warning.textContent = 'Нет связи с приложением. Проверьте запуск сервера.'
      details(warning,err.stack)
    }
    disable(busy)
  }
}
choose.onclick = () => file.click()
file.onchange = async () => {
  if (busy || !file.files.length) return
  const form = new FormData()
  form.append('video',file.files[0])
  file.value = ''
  submitMeeting(form)
}
cloud.onsubmit = event => {
  event.preventDefault()
  if (busy || link.disabled || !link.value.trim()) return
  const url = link.value.trim()
  link.value = ''
  submitMeeting(JSON.stringify({url}), {'Content-Type':'application/json'})
}
link.oninput = event => {
  if (event.inputType === 'insertFromPaste' && link.value.trim()) cloud.requestSubmit()
}
link.onchange = () => {
  if (link.value.trim() && link.validity.valid && !cloud.hidden) cloud.requestSubmit()
}
async function submitMeeting(form, headers = {}) {
  busy = true
  message = ''
  disable(true)
  try {
    const result = await (await fetch('/meetings',{method:'POST',headers:{...tabHeaders,...headers,'X-Meeting':'1'},body:form})).json()
    pending = result.id
    debugInfo = result.details || result.error
    message = result.error || ''
  } catch (err) {
    debugInfo = err.stack
    message = 'Соединение прервано. Проверьте историю перед повторной загрузкой.'
  } finally {
    busy = false
    refresh()
  }
}
refresh()
setInterval(refresh, 1800)
