import { useCallback, useEffect, useState } from 'react'
import { catalog, CatalogParameter, CatalogProps, Conversion, Unit } from '../catalogApi'
import { Field, integer, Modal, move, MoveButtons, RevisionFields, SaveRevision, useImpact } from './CatalogShared'

const operators = { '*': 'Умножить', '/': 'Разделить', '+': 'Прибавить', '-': 'Вычесть', min: 'Минимум с', max: 'Максимум с' }
type Operation = { op: keyof typeof operators; value: string }
type Draft = {
  name: string
  code: string
  key: string
  unit: string
  raw: string
  signal: boolean
  bit: string
  inverted: boolean
  multiplier: string
  custom: boolean
  source: string
  operations: Operation[]
}

function decimal(text: string) {
  const clean = text.trim().replace(',', '.')
  return /^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$/.test(clean) ? Number(clean) : NaN
}

function expression(d: Draft) {
  if (d.signal) return (d.inverted ? 'not ' : '') + 'read_bit(words[0], ' + Number(d.bit) + ')'
  if (d.raw === 'int16') return 'read_s16(words[0])'
  if (d.raw === 'uint32') return 'read_u32(words, order)'
  return 'words[0]'
}

function toSource(d: Draft) {
  const lines = ['def convert(words, order):']
  if (d.signal || !d.operations.length) lines.push('    return ' + expression(d))
  else {
    lines.push('    x = ' + expression(d))
    for (const { op, value } of d.operations) {
      const n = decimal(value)
      lines.push(op === 'min' || op === 'max' ? '    x = ' + op + '(x, ' + n + ')' : '    x = x ' + op + ' ' + n)
    }
    lines.push('    return x')
  }
  return lines.join('\n') + '\n'
}

// Разбираем только код, порождённый конструктором. Незнакомую функцию показываем целиком.
function fromParameter(p?: CatalogParameter, initialBit?: number): Draft {
  const d: Draft = {
    code: p?.code ?? '', name: p?.name ?? '', key: p?.output_key ?? '', unit: p?.unit ?? '',
    raw: p?.raw_data_type ?? 'uint16', signal: p?.data_type === 'boolean' || initialBit != null, multiplier: String(p?.multiplier ?? 1),
    bit: String(p?.bit ?? initialBit ?? 0), inverted: !!p?.source?.includes('return not read_bit('),
    custom: !!p?.custom, source: p?.source ?? '', operations: [],
  }
  if (!p?.source) return d
  const lines = p.source.trimEnd().split('\n')
  for (const line of lines.slice(2, -1)) {
    const m = line.match(/^    x = x ([+*/-]) (.+)$/) || line.match(/^    x = (min|max)\(x, (.+)\)$/)
    if (m) d.operations.push({ op: m[1] as Operation['op'], value: m[2] })
  }
  d.custom = p.source.trimEnd() !== toSource(d).trimEnd()
  if (d.custom) d.operations = []
  return d
}

function UnitEditor({ close, created }: { close: () => void; created: (u: Unit) => void }) {
  const [code, setCode] = useState('')
  const [name, setName] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const save = async () => {
    setBusy(true)
    try { created(await catalog.createUnit({ code: code.trim(), name: name.trim() })) }
    catch (e) { setError((e as Error).message) }
    finally { setBusy(false) }
  }
  return <Modal title="Новая единица измерения" close={() => { if (!busy) close() }}>
    <div className="cat-fields">
      <Field label="Код"><input value={code} maxLength={80} placeholder="deg_c" onChange={e => setCode(e.target.value)} /></Field>
      <Field label="Обозначение"><input value={name} maxLength={255} placeholder="°C" onChange={e => setName(e.target.value)} /></Field>
    </div>
    {error && <div role="alert" className="msg err">{error}</div>}
    <button className="btn" disabled={busy || !code.trim() || !name.trim()} onClick={save}>Создать единицу</button>
  </Modal>
}

export function ParameterEditor({ parent, units, addUnit, onSaved, navigate, dirty, mark, initialBit, template }: {
  initialBit?: number
  template?: { keys: Set<string> }
  parent?: CatalogParameter
  units: Unit[]
  addUnit: (u: Unit) => void
  onSaved: (p: CatalogParameter, all: boolean) => void
  navigate: CatalogProps['navigate']
  dirty: boolean
  mark: (dirty: boolean) => void
}) {
  const [d, setDraft] = useState(() => fromParameter(parent, initialBit))
  const [copy, setCopy] = useState(false)
  const [newUnit, setNewUnit] = useState(false)
  const bitLocked = template != null && initialBit != null
  const startingBit = parent?.bit ?? initialBit
  const [first, setFirst] = useState(startingBit != null ? String(1 << startingBit) : '2350')
  const [second, setSecond] = useState('0')
  const [order, setOrder] = useState('high_first')
  const [testing, setTesting] = useState(false)
  const [result, setResult] = useState<{ input: string; value?: number | boolean; error?: string }>()
  const origin = copy ? undefined : parent
  const impact = useImpact('parameters', origin?.id)
  const change = (patch: Partial<Draft>) => { setDraft({ ...d, ...patch }); mark(true) }
  const reset = () => { setCopy(false); setDraft(fromParameter(parent, initialBit)); mark(false) }
  const words = d.raw === 'uint32' ? [integer(first), integer(second)] : [integer(first)]
  const opError = !d.custom && !d.signal && d.operations.some(o =>
    !Number.isFinite(decimal(o.value)) || (o.op === '/' && decimal(o.value) === 0))
  const multiplier = d.signal ? 1 : decimal(d.multiplier)
  const bit = d.signal && !d.custom ? integer(d.bit) : null
  const keyUsed = template?.keys.has(d.key.trim())
  const issue = opError ? 'Проверьте значения операций. Делить на ноль нельзя.'
    : !Number.isFinite(multiplier) || multiplier <= 0 ? 'Нужен положительный множитель.'
    : d.custom && !d.source.trim() ? 'Введите код функции convert.'
    : words.some(w => !Number.isInteger(w) || w > 65535) ? 'Каждое слово должно быть целым от 0 до 65535.'
    : ''
  const input: Conversion = {
    raw_data_type: d.raw, data_type: d.signal ? 'boolean' : 'double',
    multiplier, bit, words, word_order: order,
    source: d.custom ? d.source : (d.signal ? d.inverted : d.operations.length > 0) ? toSource(d) : null,
  }
  const signature = JSON.stringify(input)
  const run = async () => {
    if (issue) return
    setTesting(true)
    try { setResult({ input: signature, value: (await catalog.test(input)).value }) }
    catch (e) { setResult({ input: signature, error: (e as Error).message }) }
    finally { setTesting(false) }
  }
  const current = result?.input === signature ? result : undefined
  const symbol = units.find(u => u.code === d.unit)?.name ?? d.unit
  const setMode = (custom: boolean) => {
    if (custom === d.custom) return
    if (!custom && d.source.trimEnd() !== toSource(d).trimEnd() &&
      !window.confirm('Перейти к операциям? Ручные изменения кода будут потеряны.')) return
    change({ custom, source: custom ? toSource(d) : d.source,
      raw: !custom && d.signal ? 'uint16' : d.raw })
  }
  const editOperation = (index: number, patch: Partial<Operation>) =>
    change({ operations: d.operations.map((o, i) => i === index ? { ...o, ...patch } : o) })

  return <div className="card cat-editor" data-dirty={dirty}>
    <div className="cat-row">
      <h2>{origin ? origin.name + ' · v' + origin.version : copy ? 'Копия параметра' : 'Новый параметр'}</h2>
      {origin && <button className="btn secondary" onClick={() => { change({ code: '', key: '' }); setCopy(true) }}>Создать копию</button>}
    </div>
    <div className="cat-fields">
      <p className="hint">Код параметра завершает тег в озере данных. Ключ MQTT задаётся отдельно.</p>
      <RevisionFields code={d.code} name={d.name} locked={!!origin} onChange={change} />
      <Field label="Ключ MQTT для SCADA">
        <input className="mono" maxLength={80} value={d.key} placeholder="temperature_c"
          onChange={e => change({ key: e.target.value })} />
      </Field>
      <Field label="Результат">
        <select disabled={bitLocked} value={d.signal ? 'signal' : 'number'} onChange={e => {
          const signal = e.target.value === 'signal'
          change({ signal, raw: signal && !d.custom ? 'uint16' : d.raw })
        }}>
          <option value="number">Измерение · число</option>
          <option value="signal">Сигнал · да / нет</option>
        </select>
      </Field>
      <Field label="Входные регистры">
        <select value={d.raw} disabled={d.signal && !d.custom} onChange={e => change({ raw: e.target.value })}>
          <option value="uint16">uint16 · 1 слово</option>
          <option value="int16">int16 · 1 слово со знаком</option>
          <option value="uint32">uint32 · 2 слова</option>
        </select>
      </Field>
      {!d.signal && <Field label="Единица измерения">
        <div className="cat-controls">
          <select value={d.unit} onChange={e => change({ unit: e.target.value })}>
            <option value="">Без единицы</option>
            {units.map(u => <option key={u.id} value={u.code}>{u.name} · {u.code}</option>)}
          </select>
          <button className="btn secondary" title="Создать единицу" onClick={() => setNewUnit(true)}>+</button>
        </div>
      </Field>}
    </div>
    {keyUsed && <p className="msg err">Ключ SCADA уже занят другим параметром шаблона.</p>}
    {newUnit && <UnitEditor close={() => setNewUnit(false)}
      created={u => { addUnit(u); change({ unit: u.code }); setNewUnit(false) }} />}
    <div className="cat-section">
      <div className="cat-row">
        <h3>Преобразование</h3>
        <div className="cat-tabs">
          <button aria-pressed={!d.custom} onClick={() => setMode(false)}>Операции</button>
          <button aria-pressed={d.custom} disabled={opError || bitLocked} onClick={() => setMode(true)}>Свой код</button>
        </div>
      </div>
      {d.custom ? <>
        <textarea spellCheck={false} aria-label="Функция Starlark" className="mono" rows={6} maxLength={8192}
          value={d.source} onChange={e => change({ source: e.target.value })} />
        <p className="hint">Starlark · convert(words, order) возвращает {d.signal ? 'True или False' : 'число'}.
          Доступны read_s16(words[0]), read_u32(words, order) и read_bit(words[0], 0).</p>
      </> : d.signal ? <div className="cat-fields">
        <Field label="Бит в слове uint16">
          <select disabled={bitLocked} value={d.bit} onChange={e => { change({ bit: e.target.value }); setFirst(String(1 << Number(e.target.value))) }}>
            {Array.from({ length: 16 }, (_, i) => <option key={i}>{i}</option>)}
          </select>
        </Field>
        <Field label="Состояние сигнала">
          <select value={Number(d.inverted)} onChange={e => change({ inverted: e.target.value === '1' })}>
            <option value={0}>Как есть</option><option value={1}>Инверсия</option>
          </select>
        </Field>
      </div> : <>
        {d.operations.map((op, i) => <div key={i} className="cat-op" draggable
          onDragStart={e => e.dataTransfer.setData('application/x-operation', String(i))}
          onDragOver={e => e.preventDefault()} onDrop={e => {
            e.preventDefault()
            const from = integer(e.dataTransfer.getData('application/x-operation'))
            if (from < d.operations.length) change({ operations: move(d.operations, from, i) })
          }}>
          <span>{i + 1}</span>
          <select aria-label={'Операция ' + (i + 1)} value={op.op}
            onChange={e => editOperation(i, { op: e.target.value as Operation['op'] })}>
            {Object.entries(operators).map(([key, text]) => <option key={key} value={key}>{text}</option>)}
          </select>
          <input aria-label={'Значение ' + (i + 1)} value={op.value} inputMode="decimal" onChange={e => editOperation(i, { value: e.target.value })} />
          <MoveButtons index={i} total={d.operations.length}
            onMove={to => change({ operations: move(d.operations, i, to) })}
            onDelete={() => change({ operations: d.operations.filter((_, n) => n !== i) })} />
        </div>)}
        <button className="btn secondary" onClick={() => change({ operations: [...d.operations, { op: '*', value: '1' }] })}>+ Операция</button>
      </>}
      {!d.signal && <div className="cat-fields">
        <Field label="Итоговый множитель">
          <input inputMode="decimal" value={d.multiplier} onChange={e => change({ multiplier: e.target.value })} />
        </Field>
        <p className="hint">Множитель применяется после всех операций или функции convert.</p>
      </div>}
    </div>
    <div className="cat-test">
      <h3>Проверка на примере</h3>
      <div className="cat-fields">
        <Field label="Слово 1 · dec / hex"><input value={first} onChange={e => setFirst(e.target.value)} /></Field>
        {d.raw === 'uint32' && <>
          <Field label="Слово 2 · dec / hex"><input value={second} onChange={e => setSecond(e.target.value)} /></Field>
          <Field label="Порядок в опросе">
            <select value={order} onChange={e => setOrder(e.target.value)}>
              <option value="high_first">Старшее первым</option><option value="low_first">Младшее первым</option>
            </select>
          </Field>
        </>}
      </div>
      <div className="cat-row">
        <button className="btn secondary" onClick={run} disabled={testing || !!issue}>{testing ? 'Проверяем…' : 'Проверить'}</button>
        <output>{!testing && !issue && current?.value != null &&
          (typeof current.value === 'boolean' ? current.value ? 'Да' : 'Нет' : current.value + ' ' + symbol)}</output>
      </div>
      {(issue || current?.error) && <div role="alert" className="msg err">{issue || current?.error}</div>}
    </div>
    <SaveRevision kind="parameters" parent={origin} state={impact} navigate={navigate}
      disabled={!!keyUsed || !d.code.trim() || !d.name.trim() || !d.key.trim() || !!issue || testing || !!current?.error || (!!origin && !dirty)}
      save={async options => {
        const created = await catalog.createParameter({
          ...input, ...options, parent_id: origin?.id ?? null,
          name: d.name.trim(), code: d.code.trim(), output_key: d.key.trim(), unit_code: d.signal ? null : d.unit || null,
        })
        onSaved(created, options.update_all)
      }}>
      {dirty && <button className="btn secondary" onClick={reset}>Сбросить изменения</button>}
    </SaveRevision>
  </div>
}

export default function Parameters({ focusId, navigate }: CatalogProps) {
  const [rows, setRows] = useState<CatalogParameter[]>([])
  const [units, setUnits] = useState<Unit[]>([])
  const [id, setId] = useState(focusId)
  const [query, setQuery] = useState('')
  const [filter, setFilter] = useState('all')
  const [dirty, setDirty] = useState(false)
  const [newUnit, setNewUnit] = useState(false)
  const [reset, setReset] = useState(0)
  const [msg, setMsg] = useState('')
  const [err, setErr] = useState('')
  const [loading, setLoading] = useState(true)
  const load = useCallback(() => {
    setErr(''); setLoading(true)
    Promise.all([catalog.parameters(), catalog.units()]).then(([params, u]) => {
      setRows(params); setUnits(u); setId(prev => prev ?? params[0]?.id)
    }).catch((e: Error) => setErr(e.message)).finally(() => setLoading(false))
  }, [])
  useEffect(load, [load])
  const active = rows.find(p => p.id === id)
  const needle = query.trim().toLowerCase()
  const visible = rows.filter(p => (filter === 'all' || filter === p.data_type) &&
    [p.code, p.name, p.output_key, p.unit].some(v => v?.toLowerCase().includes(needle)))
  const canLeave = () => !dirty || window.confirm('Сбросить несохранённые изменения параметра?')
  const select = (next?: number) => {
    if ((filter !== 'units' && id === next) || !canLeave()) return
    setDirty(false); setMsg(''); setId(next)
    if (filter === 'units') setFilter('all')
  }
  const addUnit = (u: Unit) => setUnits(prev => [...prev.filter(v => v.id !== u.id), u])
  if (loading) return <div className="card">Загружаем параметры…</div>
  if (err) return <div className="msg err">{err} <button className="btn secondary" onClick={load}>Повторить</button></div>
  return <div className="catalog">
    <div className="cat-row">
      <h2>Параметры</h2>
      <button className="btn" onClick={() => filter === 'units' ? setNewUnit(true) : select()}>
        {filter === 'units' ? '+ Единица' : '+ Параметр'}
      </button>
    </div>
    <div className="cat-tabs">
      {Object.entries({ all: 'Все', double: 'Измерения', boolean: 'Сигналы', units: 'Единицы' }).map(([value, name]) =>
        <button key={value} aria-pressed={filter === value} onClick={() => {
          if (value === filter || !canLeave()) return
          setFilter(value); setQuery(''); setDirty(false); setMsg(''); setReset(n => n + 1)
          setId(rows.find(p => value === 'all' || value === p.data_type)?.id)
        }}>{name}</button>)}
    </div>
    {msg && <div role="status" className="msg ok">{msg}</div>}
    {filter === 'units' ? <div className="card">
      <h2>Единицы измерения · {units.length}</h2>
      {newUnit && <UnitEditor close={() => setNewUnit(false)} created={u => { addUnit(u); setNewUnit(false) }} />}
      <table>
        <thead><tr><th>Код</th><th>Обозначение</th><th>Версий параметров</th></tr></thead>
        <tbody>{units.map(u => <tr key={u.id}>
          <td className="mono">{u.code}</td><td>{u.name}</td>
          <td>{rows.filter(p => p.unit === u.code).length}</td>
        </tr>)}</tbody>
      </table>
    </div> : <div className="cat-grid">
      <div className="card cat-library">
        <Field label={'Найдено · ' + visible.length}><input type="search" value={query} placeholder="Название, код или тег" onChange={e => setQuery(e.target.value)} /></Field>
        <div className="cat-list">
          {visible.map(p => <button key={p.id} aria-pressed={p.id === id} onClick={() => { if (p.id !== id) select(p.id) }}>
            <strong>{p.name} · v{p.version}</strong>
            <small>{p.code} · {p.raw_data_type}{p.bit != null ? ' · бит ' + p.bit : ''}{p.unit && ' · ' + p.unit}</small>
            <small>{p.output_key} · #{p.id}</small>
          </button>)}
          {!visible.length && <p className="hint">{rows.length ? 'Ничего не найдено.' : 'Добавьте первый параметр.'}</p>}
        </div>
      </div>
      {id != null && !active ? <div className="msg err">Параметр №{id} не найден.</div> :
        <ParameterEditor key={(id ?? 'new') + '-' + reset} parent={active} units={units} addUnit={addUnit} navigate={navigate}
          initialBit={!active && filter === 'boolean' ? 0 : undefined}
          dirty={dirty} mark={setDirty} onSaved={(created, all) => {
            setRows([created, ...rows]); setDirty(false); setQuery(''); setFilter('all'); setId(created.id); window.scrollTo(0, 0)
            setMsg(created.name + ' · v' + created.version + (all ? '. Все затронутые шаблоны и назначения обновлены.' : '. Сохранено без изменения назначений.'))
          }} />}
    </div>}
  </div>
}
