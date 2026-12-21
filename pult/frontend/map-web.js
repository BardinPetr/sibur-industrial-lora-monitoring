const byId = id => document.getElementById(id)
const input = byId('file')
const drop = byId('drop')
const submit = byId('submit')
const download = byId('download')
let selected
let configured = false

function showError(message) {
  byId('error').textContent = message
  byId('error').hidden = !message
}

function select(files) {
  if (input.disabled || !files.length) return
  if (download.hasAttribute('href')) URL.revokeObjectURL(download.href)
  download.removeAttribute('href')
  byId('done').hidden = true
  submit.hidden = false
  const file = files[0]
  if (files.length !== 1 || !/\.(pdf|docx|xlsx|txt)$/i.test(file.name) || !file.size || file.size > 8 * 1024 * 1024) {
    selected = undefined
    submit.disabled = true
    byId('pick').textContent = 'Выберите файл'
    byId('filename').textContent = ' или перетащите его сюда'
    showError('Выберите один непустой PDF, DOCX, XLSX или TXT размером до 8 МБ.')
    return
  }
  selected = file
  showError('')
  byId('pick').textContent = 'Заменить файл'
  byId('filename').textContent = ' · ' + file.name
  submit.disabled = !configured
}

input.onchange = () => {
  select(input.files)
  input.value = ''
}
drop.ondragover = event => {
  event.preventDefault()
  if (!input.disabled) drop.classList.add('over')
}
drop.ondragleave = () => drop.classList.remove('over')
drop.ondrop = event => {
  event.preventDefault()
  drop.classList.remove('over')
  select(event.dataTransfer.files)
}

async function setup() {
  const hint = byId('privacy')
  try {
    const response = await fetch('/api/maps/status')
    if (!response.ok) throw Error()
    const { enabled, model, provider, detail } = await response.json()
    configured = enabled
    hint.textContent = enabled
      ? 'При распознавании текст документа будет отправлен на ' + provider + '. Модель — ' + model + '. Доступ к модели проверяется при отправке.'
      : detail || 'Проверьте настройки провайдера и повторите запуск.'
    if (!enabled) hint.className = 'warn'
    submit.disabled = !enabled || !selected
  } catch {
    hint.textContent = 'Нет связи с утилитой. Проверьте, что она запущена, и обновите страницу.'
    hint.className = 'warn'
  }
}

submit.onclick = async () => {
  if (!selected || submit.disabled) return
  const body = new FormData()
  body.append('file', selected)
  showError('')
  submit.disabled = input.disabled = true
  submit.textContent = 'Распознаём карту…'
  try {
    const response = await fetch('/api/maps/yaml', {
      method: 'POST', headers: { 'X-Map-Request': '1' }, body,
    })
    const data = await response.json()
    if (!response.ok) {
      showError(typeof data.detail === 'string' ? data.detail : 'Не удалось обработать файл.')
      return
    }
    download.href = URL.createObjectURL(new Blob([data.yaml], { type: 'application/yaml' }))
    download.download = selected.name.replace(/\.[^.]+$/, '') + '.yaml'
    byId('name').textContent = download.download
    byId('summary').textContent = 'Карта готова. Точек в карте — ' + data.points + '.' +
      (typeof data.cost === 'number' ? ' Стоимость запроса — $' + data.cost.toFixed(6) : '')
    byId('warnings').replaceChildren(...data.warnings.map(text => {
      const row = document.createElement('div')
      row.className = 'warn'
      row.textContent = text
      return row
    }))
    byId('done').hidden = false
    submit.hidden = true
    download.click()
  } catch {
    showError('Не удалось получить ответ. Проверьте, что утилита запущена, и повторите попытку.')
  } finally {
    submit.disabled = input.disabled = false
    submit.textContent = 'Распознать и скачать YAML'
  }
}

setup()
