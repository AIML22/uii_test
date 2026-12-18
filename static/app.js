const file = document.querySelector('#file'), choose = document.querySelector('#choose')
const historyBox = document.querySelector('#history'), warning = document.querySelector('#warning')
const states = {processing:'Обрабатывается', ready:'Готово', error:'Ошибка'}
const sections = [
  ['overview','Краткое содержание'],
  ['decisions','Решения','Решений не зафиксировано'],
  ['tasks','Задачи','Задач не зафиксировано'],
  ['questions','Открытые вопросы','Открытых вопросов не осталось']
]
let busy = false, pending, message = '', sequence = 0
function add(parent, tag, text = '', cls = '') {
  const el = document.createElement(tag)
  el.textContent = text
  el.className = cls
  parent.append(el)
  return el
}
function retry(parent) {
  const button = add(parent,'button','Загрузить повторно','retry')
  button.onclick = () => file.click()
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
    retry(el)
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
  file.disabled = choose.disabled = on
  choose.textContent = on ? 'Обрабатывается' : '↑　Выбрать запись'
  document.querySelectorAll('.retry').forEach(b => b.disabled = on)
}
async function refresh() {
  const n = ++sequence
  try {
    const data = await (await fetch('/meetings')).json()
    if (n !== sequence) return
    warning.textContent = message || data.warning
    if (message) retry(warning)
    const ids = new Set(data.rows.map(r => 'm'+r.id))
    for (const el of [...historyBox.children]) if (!ids.has(el.id)) el.remove()
    if (!ids.size) add(historyBox,'p','Здесь появятся обработанные встречи')
    data.rows.forEach((row,i) => {
      const old = document.getElementById('m'+row.id)
      if (old?.dataset.status === row.status) return
      const el = card(row,old?.dataset.status)
      if (old) old.replaceWith(el)
      else historyBox.insertBefore(el,historyBox.children[i] || null)
    })
    disable(busy || data.busy)
  } catch {
    warning.textContent = 'Нет связи с приложением. Проверьте запуск сервера.'
    disable(busy)
  }
}
choose.onclick = () => file.click()
file.onchange = async () => {
  if (busy || !file.files.length) return
  const form = new FormData()
  form.append('video',file.files[0])
  file.value = ''
  busy = true
  message = ''
  disable(true)
  try {
    const result = await (await fetch('/meetings',{method:'POST',headers:{'X-Meeting':'1'},body:form})).json()
    pending = result.id
    message = result.error || ''
  } catch {
    message = 'Соединение прервано. Проверьте историю перед повторной загрузкой.'
  } finally {
    busy = false
    refresh()
  }
}
refresh()
setInterval(refresh, 1800)
