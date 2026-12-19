import { useCallback, useEffect, useState } from 'react'
import { api, Template } from '../api'
import { catalog, CatalogParameter, CatalogProps, Unit } from '../catalogApi'
import { Field, hex, integer, Modal, move, MoveButtons, RevisionFields, SaveRevision, useImpact } from './CatalogShared'
import { ParameterEditor } from './Parameters'

const isImported = (t: Template) => /^(map_|doc_)/.test(t.code)
const width = (p: CatalogParameter) => p.raw_data_type === 'uint32' ? 2 : 1
type Slot = { parameter: CatalogParameter; offset: string }
type PickTarget = { index?: number; offset?: number; bit?: number }

// Номер слота задаёт порядок в списке. Только режим «По порядку» сдвигает адреса.
// Биты с одним исходным адресом продолжают занимать одно слово при перестановке.
function pack(slots: Slot[]) {
  let next = 0
  const offsets = new Map<number, number>()
  return slots.map(({ parameter, offset }) => {
    const group = integer(offset)
    let addr = parameter.bit == null ? undefined : offsets.get(group)
    if (addr == null) {
      addr = next
      next += width(parameter)
      if (parameter.bit != null && Number.isInteger(group)) offsets.set(group, addr)
    }
    return { parameter, offset: String(addr) }
  })
}

function inspect(slots: Slot[]) {
  const keys = new Set<string>()
  const issues = new Set<string>()
  const occupied = new Map<number, Slot[]>()
  let words = 0
  for (const slot of slots) {
    const { parameter: p, offset } = slot
    if (!p.output_key || keys.has(p.output_key)) issues.add('Проверьте ключ SCADA у ' + p.name + ' · ' + (p.output_key || 'нет ключа'))
    keys.add(p.output_key)
    const start = integer(offset)
    if (!Number.isInteger(start) || start + width(p) > 125) {
      issues.add('У ' + p.name + ' смещение выходит за блок из 125 слов.')
      continue
    }
    words = Math.max(words, start + width(p))
    for (let i = start; i < start + width(p); i++) {
      const row = occupied.get(i) ?? []
      if (row.some(s => s.parameter.bit == null || p.bit == null || s.parameter.bit === p.bit)) {
        issues.add('Пересечение в слове ' + i + ' · ' + row.map(s => s.parameter.name).join(', ') + ' и ' + p.name)
      }
      occupied.set(i, [...row, slot])
    }
  }
  return { words, occupied, issues: [...issues] }
}

type Library = {
  params: CatalogParameter[]
  created: (p: CatalogParameter) => void
  navigate: CatalogProps['navigate']
}

function ParameterPicker({ params, target, slots, pick, close, created, navigate }: Library & {
  target: PickTarget
  slots: Slot[]
  pick: (p: CatalogParameter) => void
  close: () => void
}) {
  const [query, setQuery] = useState('')
  const [units, setUnits] = useState<Unit[]>()
  const [error, setError] = useState('')
  const [dirty, setDirty] = useState(false)
  const keys = new Set(slots.filter((_, i) => i !== target.index).map(s => s.parameter.output_key))
  const visible = params.filter(p => (target.bit == null || p.bit === target.bit) &&
    [p.code, p.name, p.output_key].some(v => v?.toLowerCase().includes(query.trim().toLowerCase())))
  if (units) return <Modal title="Добавить в библиотеку и в шаблон" close={() => {
    if (!dirty || confirm('Отменить создание параметра?')) { setUnits(undefined); setDirty(false) }
  }}>
    <p className="hint">Параметр сохранится в библиотеке сразу, даже если позже отменить правки шаблона.</p>
    <ParameterEditor initialBit={target.bit} template={{ keys }} units={units} addUnit={u => setUnits([...units, u])}
      dirty={dirty} mark={setDirty} navigate={navigate} onSaved={p => { created(p); pick(p) }} />
  </Modal>
  return <Modal title={target.bit != null ? 'Добавить сигнал · бит ' + target.bit :
    target.index == null ? 'Добавить параметр' : 'Заменить параметр · слот ' + target.index} close={close}>
    <div className="cat-row">
      <Field label="Название, код или ключ SCADA"><input type="search" autoFocus value={query} onChange={e => setQuery(e.target.value)} /></Field>
      <button className="btn secondary" onClick={() => catalog.units().then(setUnits).catch((e: Error) => setError(e.message))}>+ Новый параметр</button>
    </div>
    {error && <div role="alert" className="msg err">{error}</div>}
    <div className="cat-list">
      {visible.map(p => <button key={p.id} disabled={keys.has(p.output_key)} onClick={() => pick(p)}>
        <strong>{p.name} · v{p.version}{p.bit != null && ' · бит ' + p.bit}</strong>
        <small>{p.code} · {p.raw_data_type} · {p.output_key}{p.unit && ' · ' + p.unit} · #{p.id}</small>
        {keys.has(p.output_key) && <small>Ключ SCADA уже занят</small>}
      </button>)}
      {!visible.length && <p className="hint">Подходящих параметров нет. Можно создать новый.</p>}
    </div>
  </Modal>
}

function TemplateEditor({ parent, params, navigate, dirty, mark, onSaved, onDelete, created }: Library & {
  parent?: Template
  dirty: boolean
  mark: (dirty: boolean) => void
  onSaved: (t: Template, all: boolean) => void
  onDelete: (t: Template) => void
}) {
  const initial = () => [...(parent?.slots ?? [])].sort((a, b) => a.slot_number - b.slot_number).map(s =>
    ({ parameter: params.find(p => p.id === s.parameter_id)!, offset: String(s.modbus_offset) }))
  const [identity, setIdentity] = useState({ code: parent?.code ?? '', name: parent?.name ?? '' })
  const [copy, setCopy] = useState(false)
  const [slots, setSlots] = useState<Slot[]>(initial)
  const [base, setBase] = useState('0x0000')
  const [auto, setAuto] = useState(!parent)
  const [target, setTarget] = useState<PickTarget>()
  const origin = copy ? undefined : parent
  const impact = useImpact('templates', origin?.id)
  const { code, name } = identity
  const { words, issues, occupied } = inspect(slots)
  const start = integer(base)
  const validBase = Number.isInteger(start) && start + words <= 65536 && start <= 65535
  const reset = () => {
    setIdentity({ code: parent?.code ?? '', name: parent?.name ?? '' })
    setSlots(initial()); setCopy(false); setAuto(!parent); mark(false)
  }
  const update = (rows: Slot[]) => { mark(true); setSlots(auto ? pack(rows) : rows) }
  const pick = (p: CatalogParameter) => {
    if (!target) return
    if (target.index != null) {
      update(slots.map((s, i) => i === target.index ? { ...s, parameter: p } : s))
    } else {
      const available = p.bit == null ? undefined : [...occupied.entries()].find(([, list]) =>
        list.every(s => s.parameter.bit != null && s.parameter.bit !== p.bit))
      const offset = target.offset ?? available?.[0] ?? words
      update([...slots, { parameter: p, offset: String(offset) }])
    }
    setTarget(undefined)
  }
  const reorder = (from: number, to: number) => update(move(slots, from, to))

  return <div className="card cat-editor" data-dirty={dirty}>
    <div className="cat-row">
      <h2>{origin ? origin.name + ' · v' + origin.version : copy ? 'Копия шаблона' : 'Новый шаблон'}</h2>
      {origin && <button className="btn secondary" onClick={() => { setCopy(true); mark(true); setIdentity({ code: '', name }) }}>Создать копию</button>}
    </div>
    <div className="cat-fields">
      <RevisionFields code={code} name={name} locked={!!origin} onChange={patch => { setIdentity({ ...identity, ...patch }); mark(true) }} />
      <Field label="База для примера · dec / hex">
        <input className="mono" value={base} onChange={e => setBase(e.target.value)} list="example-base" />
        <datalist id="example-base">
          {impact.data?.instances.map(i => <option key={i.id} value={hex(i.base_address)}>{i.location_name}</option>)}
        </datalist>
      </Field>
    </div>
    <div className="cat-section">
      <div className="cat-row">
        <h3>Карта регистров · слотов {slots.length} · слов {words}</h3>
        <div className="cat-tabs">
          <button aria-pressed={auto} onClick={() => {
            if (auto) return
            const packed = pack(slots)
            if (packed.some((s, i) => integer(s.offset) !== integer(slots[i].offset))) {
              if (!window.confirm('Пересчитать смещения по порядку слотов? Промежутки между регистрами исчезнут.')) return
              setSlots(packed); mark(true)
            }
            setAuto(true)
          }}>По порядку</button>
          <button aria-pressed={!auto} onClick={() => setAuto(false)}>Фиксированные</button>
        </div>
      </div>
      <p className="hint">{auto ? 'Перетаскивание и стрелки меняют слоты и адреса. Биты одного слова остаются вместе.' :
        'Перестановка меняет только слоты. Укажите смещения в dec или hex. Разные биты могут занимать одно слово.'} База применяется при назначении.</p>
      {!validBase && <p className="msg err">Проверьте базу примера. Последний адрес должен быть не больше 0xFFFF.</p>}
      {words > 0 && <div className="cat-map" aria-label="Занятость регистров">
        {Array.from({ length: words }, (_, i) => {
          const entries = occupied.get(i)
          const bits = entries?.some(s => s.parameter.bit != null)
          return <span key={i} className={!entries ? 'free' : bits ? 'bits' : ''}
            title={hex(start + i) + ' · ' + (entries?.map(s => s.parameter.name).join(', ') ?? 'Свободно')}>{i}</span>
        })}
      </div>}
      {!!slots.length && <div className="cat-table">
        <table>
          <thead><tr><th>Слот</th><th>Параметр</th><th>Смещение</th><th>Адрес</th><th>Порядок</th></tr></thead>
          <tbody>{slots.map(({ parameter: p, offset }, i) => {
            const address = start + integer(offset)
            return <tr key={i} draggable onDragStart={e => e.dataTransfer.setData('application/x-slot', String(i))}
              onDragOver={e => e.preventDefault()} onDrop={e => {
                e.preventDefault()
                const from = integer(e.dataTransfer.getData('application/x-slot'))
                if (from < slots.length && from !== i) reorder(from, i)
              }}>
              <td className="mono">{i}</td>
              <td>
                <button className="cat-link" title="Открыть в параметрах" onClick={() => navigate('parameters', p.id)}>{p.name} · v{p.version} ↗</button>
                <small>{p.output_key} · {p.raw_data_type}{p.bit != null && ' · бит ' + p.bit}{p.unit && ' · ' + p.unit}</small>
                <button className="cat-link" onClick={() => setTarget({ index: i })}>Заменить</button>
              </td>
              <td><input aria-label={'Смещение слота ' + i} className="mono" readOnly={auto} value={offset}
                onChange={e => update(slots.map((s, n) => n === i ? { ...s, offset: e.target.value } : s))} /></td>
              <td className="mono">{hex(address)}{width(p) === 2 && <><br />{hex(address + 1)}</>}</td>
              <td><MoveButtons index={i} total={slots.length} onMove={to => reorder(i, to)} onDelete={() => update(slots.filter((_, n) => n !== i))} /></td>
            </tr>
          })}</tbody>
        </table>
      </div>}
      {[...occupied].map(([offset, entries]) => {
        if (!entries.every(s => s.parameter.bit != null)) return null
        return <div className="cat-bit-group" key={offset}>
          <div className="hint">Сигналы · {hex(start + offset)} · выберите свободный бит для добавления</div>
          <div className="cat-bits">{Array.from({ length: 16 }, (_, bit) => {
            const assigned = entries.find(s => s.parameter.bit === bit)
            return <button key={bit} disabled={!!assigned} title={assigned?.parameter.name ?? 'Добавить сигнал · бит ' + bit}
              onClick={() => setTarget({ offset, bit })}>{bit}</button>
          })}</div>
        </div>
      })}
      <div className="cat-row">
        <button className="btn secondary" onClick={() => setTarget({})}>+ Добавить параметр</button>
      </div>
      {target && <ParameterPicker params={params} created={created} navigate={navigate} target={target} slots={slots} pick={pick} close={() => setTarget(undefined)} />}
      {issues.map(issue => <div key={issue} role="alert" className="msg err">{issue}</div>)}
    </div>
    <SaveRevision kind="templates" parent={origin} state={impact} navigate={navigate}
      disabled={!code.trim() || !name.trim() || !slots.length || !!issues.length || !validBase || (!!origin && !dirty)}
      save={async options => {
        const created = await catalog.createTemplate({
          ...options, code: code.trim(), name: name.trim(), parent_id: origin?.id ?? null,
          slots: slots.map(s => ({ parameter_id: s.parameter.id, modbus_offset: integer(s.offset) })),
        })
        onSaved(created, options.update_all)
      }}>
      {dirty && <button className="btn secondary" onClick={reset}>Сбросить изменения</button>}
      {origin && !dirty && !isImported(origin) && <button className="btn danger" onClick={() => onDelete(origin)}>Удалить шаблон</button>}
    </SaveRevision>
  </div>
}

export default function Templates({ focusId, navigate }: CatalogProps) {
  const [rows, setRows] = useState<Template[]>([])
  const [params, setParams] = useState<CatalogParameter[]>([])
  const [id, setId] = useState(focusId)
  const [query, setQuery] = useState('')
  const [showImported, setShowImported] = useState(true)
  const [dirty, setDirty] = useState(false)
  const [msg, setMsg] = useState('')
  const [err, setErr] = useState('')
  const [loading, setLoading] = useState(true)
  const [ready, setReady] = useState(false)
  const load = useCallback(() => {
    setErr(''); setLoading(true)
    Promise.all([api.templates(), catalog.parameters()]).then(([templates, p]) => {
      setReady(true); setRows(templates); setParams(p); setId(prev => prev ?? templates[0]?.id)
    }).catch((e: Error) => setErr(e.message)).finally(() => setLoading(false))
  }, [])
  useEffect(load, [load])
  const active = rows.find(t => t.id === id)
  const needle = query.trim().toLowerCase()
  const visible = rows.filter(t => (showImported || !isImported(t)) &&
    (t.code.toLowerCase().includes(needle) || t.name.toLowerCase().includes(needle)))
  const select = (next?: number) => {
    if (id === next || (dirty && !window.confirm('Сбросить несохранённые изменения шаблона?'))) return
    setId(next); setDirty(false); setMsg(''); setErr('')
  }
  const del = async (t: Template) => {
    if (!window.confirm('Удалить ' + t.name + ' · v' + t.version + '? Это действие нельзя отменить.')) return
    setErr(''); setMsg('')
    try {
      const r = await api.delTemplate(t.id)
      setRows(rows.filter(row => row.id !== t.id)); setId(undefined); setMsg(r.message)
    } catch (e) { setErr((e as Error).message) }
  }

  return <div className="catalog">
    <div className="cat-row">
      <h2>Шаблоны</h2>
      <button className="btn" onClick={() => select()}>+ Шаблон</button>
    </div>
    {msg && <div role="status" className="msg ok">{msg}</div>}
    {err && <div role="alert" className="msg err">{err} <button className="btn secondary" onClick={load}>Обновить</button></div>}
    {loading ? <div className="card">Загружаем шаблоны…</div> : ready && <div className="cat-grid">
      <div className="card cat-library">
        <Field label={'Найдено · ' + visible.length}><input type="search" value={query} placeholder="Код или название" onChange={e => setQuery(e.target.value)} /></Field>
        <label><input type="checkbox" checked={showImported} onChange={e => setShowImported(e.target.checked)} /> Показывать импортированные</label>
        <div className="cat-list">
          {visible.map(t => <button key={t.id} aria-pressed={t.id === id} onClick={() => select(t.id)}>
            <strong>{t.name} · v{t.version}</strong>
            <small>{isImported(t) ? 'Из карты' : t.code} · слотов {t.slots.length} · слов {t.words}</small>
            <small>{new Date(t.created_at).toLocaleDateString('ru-RU')} · #{t.id}</small>
          </button>)}
          {!visible.length && <p className="hint">{rows.length ? 'Ничего не найдено.' : 'Добавьте первый шаблон.'}</p>}
        </div>
      </div>
      {id != null && !active ? <div className="msg err">Шаблон №{id} не найден.</div> :
        active?.slots.some(s => !params.some(p => p.id === s.parameter_id)) ?
          <div className="msg err">Не удалось найти все параметры шаблона. Обновите страницу.</div> :
          <TemplateEditor key={id ?? 'new'} parent={active} params={params} navigate={navigate} dirty={dirty} mark={setDirty}
            created={p => setParams(prev => [p, ...prev])} onDelete={del} onSaved={(created, all) => {
              setRows([created, ...rows]); setDirty(false); setQuery(''); setId(created.id); setShowImported(true); window.scrollTo(0, 0)
              setMsg(created.name + ' · v' + created.version + (all ? '. Все затронутые назначения обновлены.' : '. Сохранено без изменения назначений.'))
            }} />}
    </div>}
  </div>
}
