import { useEffect, useRef, useState } from 'react'
import { api, Mutation, post, req, request, StructureNode } from '../api'
import { Field, hex, integer, Modal } from './CatalogShared'
import '../mapReview.css'

type Props = { focusId?: number; navigate: (tab: 'structure', id?: number) => void }
type Register = {
  offset: number
  key: string
  position?: string | null
  type: 'uint16' | 'int16' | 'uint32' | 'bit'
  bit: number | null
  scale: number
  unit: string | null
}
type Group = { prefix: string; first: number; count: number; start: number; step: number; fields: Register[] }
type PortableMap = { groups: Group[]; warnings: string[] }
type Recognition = PortableMap & { model?: string; cost?: number | null }
type Row = {
  name: string
  status: 'new' | 'changed' | 'same' | 'absent' | 'conflict'
  before: number | null
  after: number | null
  points: number
  settings: number
  detail: string
}
type Preview = { rows: Row[]; token: string }
type DraftRegister = Omit<Register, 'offset' | 'scale'> & { offset: string; scale: string }
type Draft = { prefix: string; first: string; count: string; start: string; step: string; fields: DraftRegister[] }

const titles = { new: 'Новый', changed: 'Изменён', same: 'Совпадает', absent: 'Нет в карте', conflict: 'Конфликт' }
const label = (name: string) => name === 'ROOM' ? 'Общие датчики' : name
const draft = (g: Group): Draft => ({
  prefix: g.prefix, first: String(g.first), count: String(g.count), start: hex(g.start), step: hex(g.step),
  fields: g.fields.map(f => ({ ...f, position: f.position ?? f.key, offset: hex(f.offset), scale: String(f.scale) })),
})
const blankField = (offset: number): DraftRegister => ({
  offset: hex(offset), key: '', type: 'uint16', bit: null, scale: '1', unit: null,
})

function payload(groups: Draft[]): Group[] {
  if (groups.length > 64) throw Error('Карта может содержать до 64 групп.')
  let objects = 0, points = 0
  return groups.map((g, index) => {
    const prefix = g.prefix.trim().toUpperCase()
    const first = integer(g.first), count = integer(g.count), start = integer(g.start), step = integer(g.step)
    const title = 'Группа ' + (index + 1)
    if (prefix && !/^[A-Z][A-Z0-9_]{0,31}$/.test(prefix)) {
      throw Error(title + ' · префикс до 32 символов. Сначала латинская буква, далее буквы, цифры или подчёркивание.')
    }
    if (![first, count, start, step].every(Number.isSafeInteger) || start > 65535 || step > 65535 ||
      first < 1 || first > 9999 || count < 1 || count > 256 || (count > 1 && !step)) {
      throw Error(title + ' · проверьте номер, количество, начальный адрес и шаг.')
    }
    if (!prefix && count !== 1) throw Error(title + ' · для группы шкафов нужен префикс.')
    if (!g.fields.length) throw Error(title + ' · добавьте хотя бы один параметр.')
    objects += count
    points += count * g.fields.length
    if (objects > 512 || points > 10000) throw Error('Допустимо до 512 объектов и 10 000 точек в карте.')
    const fields = g.fields.map((f, i) => {
      const offset = integer(f.offset)
      const scale = Number(f.scale.trim().replace(',', '.'))
      const row = title + ' · строка ' + (i + 1)
      if (!/^[a-zA-Z][a-zA-Z0-9_]{0,79}$/.test(f.key.trim())) {
        throw Error(row + ' · ключ до 80 символов. Сначала латинская буква, далее буквы, цифры или подчёркивание.')
      }
      if (!Number.isSafeInteger(offset) || offset + (f.type === 'uint32' ? 2 : 1) > 125) {
        throw Error(row + ' · параметр должен помещаться в 125 регистров.')
      }
      if (!Number.isFinite(scale) || scale <= 0 || (f.type === 'bit' && (f.bit == null || scale !== 1))) {
        throw Error(row + ' · проверьте множитель и номер бита.')
      }
      const position = (f.position ?? f.key).trim()
      if (!/^[a-zA-Z][a-zA-Z0-9_]{0,79}$/.test(position)) {
        throw Error('Проверьте позицию тега в строке ' + (i + 1) + '. Начните с латинской буквы.')
      }
      return { ...f, position, offset, scale, key: f.key.trim(), unit: f.unit?.trim() || null }
    })
    return { prefix, first, count, start, step, fields }
  })
}

function roomList(nodes: StructureNode[], path = ''): { id: number; name: string }[] {
  return nodes.flatMap(n => {
    const name = path + n.name
    return n.type === 'room' ? [{ id: n.id, name: name + ' · ' + n.code }] : roomList(n.children, name + ' / ')
  })
}

function GroupEditor({ group: g, update, remove, split }: {
  group: Draft
  update: (patch: Partial<Draft>) => void
  remove: () => void
  split: (groups: Draft[], index: number) => void
}) {
  const [number, setNumber] = useState('')
  const first = integer(g.first), count = integer(g.count), start = integer(g.start), step = integer(g.step)
  const pos = integer(number) - first
  const canSplit = !!g.prefix && first > 0 && count > 1 && count <= 256 && step > 0 && start + step * (count - 1) <= 65535
  const isolate = () => {
    const parts: Draft[] = []
    const addPart = (index: number, length: number) => {
      if (length > 0) parts.push({
        ...g, first: String(first + index), count: String(length), start: hex(start + step * index),
      })
    }
    addPart(0, pos)
    addPart(pos, 1)
    addPart(pos + 1, count - pos - 1)
    split(parts, pos > 0 ? 1 : 0)
  }
  const change = (i: number, patch: Partial<DraftRegister>) => update({
    fields: g.fields.map((f, n) => n === i ? { ...f, ...patch } : f),
  })
  const add = () => {
    let next = 0
    for (const f of g.fields) {
      const offset = integer(f.offset)
      if (Number.isSafeInteger(offset)) next = Math.max(next, offset + (f.type === 'uint32' ? 2 : 1))
    }
    update({ fields: [...g.fields, blankField(next)] })
  }
  return <div className="map-fields">
    <div className="map-settings">
      <Field label="Префикс шкафов">
        <input value={g.prefix} placeholder="Общие датчики" onChange={e => update({ prefix: e.target.value.toUpperCase() })} />
      </Field>
      <Field label="Первый номер"><input inputMode="numeric" value={g.first} onChange={e => update({ first: e.target.value })} /></Field>
      <Field label="Количество"><input inputMode="numeric" value={g.count} onChange={e => update({ count: e.target.value })} /></Field>
      <Field label="Базовый адрес"><input className="mono" value={g.start} onChange={e => update({ start: e.target.value })} /></Field>
      <Field label="Шаг адреса"><input className="mono" value={g.step} onChange={e => update({ step: e.target.value })} /></Field>
    </div>
    <p className="hint">Пустой префикс обозначает общие датчики помещения. Для адресов допустимы dec и hex, например 256 или 0x0100.</p>
    {canSplit && <div className="map-split">
      <Field label={'Номер шкафа от ' + first + ' до ' + (first + count - 1)}>
        <input inputMode="numeric" value={number} onChange={e => setNumber(e.target.value)} />
      </Field>
      <button className="btn secondary" disabled={!(pos >= 0 && pos < count)} onClick={isolate}>Выделить шкаф в отдельную группу</button>
      <span className="hint">Для индивидуального адреса или состава</span>
    </div>}
    <div className="map-table">
      <table>
        <thead><tr><th>Смещение</th><th>Позиция в теге</th><th>Ключ MQTT</th><th>Тип</th><th>Бит</th><th>Множитель</th><th>Единица</th><th /></tr></thead>
        <tbody>
          {g.fields.map((f, i) => <tr key={i}>
            <td><input aria-label={'Смещение ' + (i + 1)} className="mono" value={f.offset} onChange={e => change(i, { offset: e.target.value })} /></td>
            <td><input aria-label={'Позиция в теге ' + (i + 1)} value={f.position ?? f.key} onChange={e => change(i, { position: e.target.value })} /></td>
            <td><input aria-label={'Ключ MQTT ' + (i + 1)} value={f.key} onChange={e => change(i, { key: e.target.value })} /></td>
            <td><select aria-label={'Тип ' + (i + 1)} value={f.type} onChange={e => {
              const type = e.target.value as Register['type']
              change(i, type === 'bit' ? { type, bit: 0, scale: '1', unit: null } : { type, bit: null })
            }}>
              {['uint16', 'int16', 'uint32', 'bit'].map(t => <option key={t}>{t}</option>)}
            </select></td>
            <td>{f.type === 'bit' ? <select aria-label={'Бит ' + (i + 1)} value={f.bit ?? ''} onChange={e => change(i, { bit: Number(e.target.value) })}>
              <option value="" disabled>—</option>
              {Array.from({ length: 16 }, (_, n) => <option key={n}>{n}</option>)}
            </select> : '—'}</td>
            <td><input aria-label={'Множитель ' + (i + 1)} disabled={f.type === 'bit'} value={f.scale} onChange={e => change(i, { scale: e.target.value })} /></td>
            <td><input aria-label={'Единица ' + (i + 1)} maxLength={80} disabled={f.type === 'bit'} value={f.unit ?? ''} onChange={e => change(i, { unit: e.target.value })} /></td>
            <td><button className="btn danger" title="Исключить параметр из черновика" onClick={() =>
              update({ fields: g.fields.filter((_, n) => n !== i) })}>×</button></td>
          </tr>)}
        </tbody>
      </table>
    </div>
    <div className="cat-row">
      <button className="btn secondary" onClick={add}>+ Параметр</button>
      <button className="btn danger" onClick={remove}>Исключить группу</button>
    </div>
  </div>
}

function Differences({ rows, selected, toggle, apply }: {
  rows: Row[]
  selected: string[]
  toggle: (names: string[]) => void
  apply: () => void
}) {
  return <>
    <div className="cat-row">
      <h2>Сверка с помещением · выбрано {selected.length} из {rows.length}</h2>
      <button className="btn secondary" onClick={() => toggle([])}>Снять выбор</button>
    </div>
    <p>Проверьте изменения и отметьте нужные строки. Объекты, которых нет в карте, останутся без изменений.</p>
    <div className="map-table">
      <table>
        <thead><tr><th>Перенести</th><th>Объект</th><th>Состояние</th><th>Сейчас</th><th>В карте</th><th>Точек</th><th>Опросов</th><th>Подробности</th></tr></thead>
        <tbody>{rows.map((r, i) => <tr key={i}>
          <td><input type="checkbox" aria-label={'Перенести ' + label(r.name)} checked={selected.includes(r.name)}
            disabled={!['new', 'changed'].includes(r.status)}
            onChange={e => toggle(e.target.checked ? [...selected, r.name] : selected.filter(n => n !== r.name))} /></td>
          <td><strong>{label(r.name)}</strong></td>
          <td><span className={'map-status ' + r.status}>{titles[r.status]}</span></td>
          <td className="mono">{r.before == null ? '—' : hex(r.before)}</td>
          <td className="mono">{r.after == null ? '—' : hex(r.after)}</td>
          <td>{r.points}</td><td>{r.settings}</td><td>{r.detail}</td>
        </tr>)}</tbody>
      </table>
    </div>
    <div className="cat-row">
      <p className="hint">Новые объекты используют СИ-23 помещения, если он привязан ко всей карте. Отдельные опросы сохраняются.</p>
      <button className="btn" disabled={!selected.length} onClick={apply}>Перенести выбранные…</button>
    </div>
  </>
}

export default function MapReview({ focusId, navigate }: Props) {
  const [rooms, setRooms] = useState<ReturnType<typeof roomList>>([])
  const [roomId, setRoomId] = useState(focusId)
  const [file, setFile] = useState<File>()
  const [result, setResult] = useState<(Recognition & { filename: string })>()
  const [groups, setGroups] = useState<Draft[]>([])
  const [active, setActive] = useState(0)
  const [preview, setPreview] = useState<Preview>()
  const [selected, setSelected] = useState<string[]>([])
  const [confirming, setConfirming] = useState(false)
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [done, setDone] = useState(false)
  const [loaded, setLoaded] = useState(false)
  const review = useRef<HTMLDivElement>(null)
  const notice = useRef<HTMLDivElement>(null)
  const target = rooms.find(r => roomId === r.id)
  const chosen = preview?.rows.filter(r => selected.includes(r.name)) ?? []
  const changed = chosen.filter(r => r.status === 'changed')
  const load = () => {
    setError(''); setLoaded(false)
    api.structure().then(nodes => setRooms(roomList(nodes))).catch((e: Error) => setError(e.message)).finally(() => setLoaded(true))
  }
  useEffect(load, [])
  useEffect(() => { if (done) navigate('structure', roomId) }, [done, navigate, roomId])
  useEffect(() => { if (error) notice.current?.scrollIntoView({ block: 'center' }) }, [error])
  useEffect(() => { if (preview) review.current?.scrollIntoView({ block: 'start' }) }, [preview])

  const resetPreview = () => { setPreview(undefined); setSelected([]); setError('') }
  const replace = (next: Draft[], index = active) => {
    setGroups(next); setActive(index); resetPreview()
  }
  const discard = () => {
    if (groups.length && !confirm('Отменить черновик карты? Все несохранённые изменения будут потеряны.')) return
    replace([], 0); setResult(undefined)
  }
  const download = async () => {
    setBusy('Проверяем карту…'); setError('')
    try {
      const url = '/api/maps/export'
      const response = await request(url, post(url, { groups: payload(groups), warnings: result?.warnings ?? [] }))
      const href = URL.createObjectURL(await response.blob())
      const link = document.createElement('a')
      link.href = href
      link.download = (result?.filename.replace(/\.[^.]+$/, '') || 'register-map') + '.yaml'
      link.click()
      setTimeout(() => URL.revokeObjectURL(href), 10000)
    } catch (e) { setError((e as Error).message) }
    finally { setBusy('') }
  }
  const readFile = async () => {
    if (!file) return
    if (file.size > 4 * 1024 * 1024 || !/\.ya?ml$/i.test(file.name)) {
      setError('Выберите подготовленную карту YAML размером до 4 МБ.')
      return
    }
    if (groups.length && !confirm('Заменить текущий черновик картой из файла?')) return
    setBusy('Проверяем файл…'); setError('')
    try {
      const body = new FormData()
      body.append('file', file)
      const data = await req<Recognition>('/api/maps/import', { method: 'POST', body })
      setResult({ ...data, filename: file.name }); replace(data.groups.map(draft), 0)
    } catch (e) { setError((e as Error).message) }
    finally { setBusy('') }
  }
  const compare = async () => {
    if (!target || !groups.length) return
    resetPreview(); setBusy('Сверяем карту…')
    try {
      const url = '/api/maps/preview'
      const diff = await req<Preview>(url, post(url, { room_id: target.id, groups: payload(groups) }))
      setPreview(diff); setSelected(diff.rows.filter(r => r.status === 'new').map(r => r.name))
    } catch (e) { setError((e as Error).message) }
    finally { setBusy('') }
  }
  const apply = async () => {
    if (!preview || !target || !selected.length) return
    setBusy('Переносим выбранные строки…'); setError('')
    try {
      const url = '/api/maps/apply'
      const r = await req<Mutation>(url, post(url, { room_id: target.id, groups: payload(groups), token: preview.token, selected }))
      if (!r.ok) throw Error(r.message)
      setDone(true)
    } catch (e) {
      setError((e as Error).message); setPreview(undefined)
    } finally { setConfirming(false); setBusy('') }
  }
  return <div className="map-review" data-dirty={!done && (!!groups.length || !!busy)}>
    <h2>Импорт карты регистров</h2>
    <fieldset disabled={!!busy || done}>
      <div className="card">
        <Field label="Целевое помещение">
          <select value={target?.id ?? ''} onChange={e => { setRoomId(Number(e.target.value)); resetPreview() }}>
            <option value="" disabled>{!loaded ? 'Загрузка…' : rooms.length ? 'Выберите помещение' : 'Нет доступных помещений'}</option>
            {rooms.map(room => <option key={room.id} value={room.id}>{room.name}</option>)}
          </select>
        </Field>
        {loaded && !rooms.length && <div className="cat-row">
          <button className="cat-link" onClick={() => navigate('structure')}>Перейти к созданию помещения ↗</button>
          <button className="cat-link" onClick={load}>Обновить список</button>
        </div>}
        <h3>Источник карты</h3>
        <p>Откройте YAML до 4 МБ или заполните карту вручную. До подтверждения изменений в базе не будет.</p>
        <div className="cat-row">
          <input type="file" aria-label="Готовая карта YAML" accept=".yaml,.yml"
            onChange={e => { setFile(e.target.files?.[0]); setError('') }} />
          <button className="btn secondary" disabled={!file} onClick={readFile}>Открыть карту</button>
        </div>
        <details>
          <summary>Как распознать PDF, DOCX, XLSX или TXT</summary>
          <p>На компьютере с интернетом запустите отдельный сервис распознавания. Адрес по умолчанию
            {' '}<a href="http://127.0.0.1:18082/" target="_blank" rel="noreferrer">127.0.0.1:18082</a>.
            Перед отправкой текста проверьте адрес сервиса и модель на странице распознавания. Перенесите скачанный YAML в пульт.</p>
          <p>Для файла настроек опросов одного устройства откройте «Устройства».</p>
        </details>
      </div>
      {(busy || error) && !confirming && <div ref={notice} role="status" className={error ? 'msg err' : 'msg ok'}>{busy || error}</div>}
      <div className="card">
        <div className="cat-row">
          <h2>Черновик карты · групп {groups.length}</h2>
          <div className="cat-controls">
            <button className="btn secondary" onClick={() => replace([...groups, {
              prefix: '', first: '1', count: '1', start: '0x0000', step: '0x0010', fields: [blankField(0)],
            }], groups.length)}>+ Группа</button>
            {!!groups.length && <button className="btn secondary" onClick={download}>Скачать карту для переноса</button>}
            {(!!groups.length || result) && <button className="btn secondary" onClick={discard}>Отменить</button>}
          </div>
        </div>
        {result && <>
          <p className="hint">{result.filename} · {result.model ?? 'Готовая карта'}{result.cost != null && ' · $' + result.cost.toFixed(5)} · Сверьте результат распознавания с оригиналом.</p>
          {result.warnings.map((w, i) => <p className="warn" key={i}>{w}</p>)}
        </>}
        {!groups.length && <p className="hint">Добавьте общие датчики или группу однотипных шкафов. Сверка не меняет конфигурацию.</p>}
        {!!groups.length && <>
          <div className="cat-tabs">
            {groups.map((g, i) => <button key={i} aria-pressed={i === active} onClick={() => setActive(i)}>
              {g.prefix ? g.prefix + g.first.padStart(2, '0') + (g.count === '1' ? '' : ' × ' + g.count) : 'Общие датчики'} · {g.fields.length}
            </button>)}
          </div>
          <GroupEditor key={active} group={groups[active]}
            split={(parts, index) => replace([...groups.slice(0, active), ...parts, ...groups.slice(active + 1)], active + index)}
            update={patch => replace(groups.map((g, i) => i === active ? { ...g, ...patch } : g))}
            remove={() => {
              if (confirm('Исключить группу из черновика? Объекты в помещении останутся на месте.')) {
                replace(groups.filter((_, i) => i !== active), Math.max(0, active - 1))
              }
            }} />
          <div className="cat-row">
            <button className="btn" disabled={!target} onClick={compare}>Сверить с помещением</button>
            {!target && <span className="hint">Выберите целевое помещение.</span>}
          </div>
        </>}
      </div>
      {preview && <div className="card" ref={review}>
        <Differences rows={preview.rows} selected={selected} toggle={setSelected} apply={() => setConfirming(true)} />
      </div>}
    </fieldset>
    {confirming && target && <Modal title="Применить изменения?" close={() => { if (!busy) setConfirming(false) }}>
      <p>{target.name}</p>
      <p>Новых объектов {chosen.length - changed.length} · изменяемых {changed.length} · затронутых опросов {changed.reduce((n, r) => n + r.settings, 0)}</p>
      {!!changed.length && <div className="warn">Перенесём существующие привязки для {changed.map(r => label(r.name)).join(', ')}. Проверьте конфигурацию самого устройства отдельно.</div>}
      <p>Объекты вне выбора останутся без изменений. При общей привязке новые объекты получат СИ-23 помещения.</p>
      <div className="cat-row">
        <button className="btn" disabled={!!busy} onClick={apply}>{busy || 'Подтвердить перенос'}</button>
        <button className="btn secondary" disabled={!!busy} onClick={() => setConfirming(false)}>Назад к сверке</button>
      </div>
    </Modal>}
  </div>
}
