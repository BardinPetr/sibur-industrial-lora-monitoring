import { useCallback, useEffect, useState } from 'react'
import { api, Parameter } from '../api'

// Дубли (одинаковые код+output_key+тип+множитель) группируем в одну строку с счётчиком:
// импорт YAML создаёт по строке на каждый setting, поэтому физически строк больше,
// чем уникальных параметров — слоты шаблонов ссылаются на них каждую отдельно.
export default function Parameters() {
  const [rows, setRows] = useState<Parameter[]>([])
  const [query, setQuery] = useState('')
  const [code, setCode] = useState('')
  const [name, setName] = useState('')
  const [raw, setRaw] = useState('uint16')
  const [multiplier, setMultiplier] = useState('1')
  const [unit, setUnit] = useState('')
  const [outputKey, setOutputKey] = useState('')
  const [msg, setMsg] = useState('')
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)

  const load = useCallback(() => {
    api.parameters().then(setRows).catch((e: Error) => setErr(e.message))
  }, [])

  useEffect(load, [load])

  const queryLower = query.trim().toLowerCase()
  const groups = new Map<string, { sample: Parameter; count: number }>()
  for (const p of rows) {
    const key = `${p.code}|${p.output_key}|${p.multiplier}|${p.raw_data_type}|${p.unit ?? ''}`
    const entry = groups.get(key)
    if (entry) entry.count += 1
    else groups.set(key, { sample: p, count: 1 })
  }
  const unique = [...groups.values()].sort((a, b) =>
    a.sample.code > b.sample.code ? 1 : -1,
  )
  const visible = unique.filter(({ sample }) => {
    if (!queryLower) return true
    return (
      sample.code.toLowerCase().includes(queryLower) ||
      sample.name.toLowerCase().includes(queryLower) ||
      (sample.output_key ?? '').toLowerCase().includes(queryLower)
    )
  })

  const add = async () => {
    setMsg(''); setErr(''); setBusy(true)
    try {
      const created = await api.addParameter(
        code.trim(), name.trim(), raw, Number(multiplier) || 1,
        unit.trim() || null, outputKey.trim(),
      )
      setMsg(`Параметр ${created.code} v${created.version} создан (output_key: ${created.output_key})`)
      setCode(''); setName(''); setOutputKey('')
      load()
    } catch (e: any) {
      setErr(e.message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div>
      <div className="card">
        <h2>Создать параметр</h2>
        <div className="form">
          <div className="field">
            <label>Позиция в теге</label>
            <input value={code} onChange={(e) => setCode(e.target.value)} placeholder="Temp" />
          </div>
          <div className="field">
            <label>Название</label>
            <input value={name} onChange={(e) => setName(e.target.value)} placeholder="Температура подачи" />
          </div>
          <div className="field">
            <label>Тип регистра</label>
            <select value={raw} onChange={(e) => setRaw(e.target.value)}>
              <option value="uint16">uint16 (1 слово)</option>
              <option value="int16">int16 (1 слово)</option>
              <option value="uint32">uint32 (2 слова)</option>
            </select>
          </div>
          <div className="field">
            <label>Множитель</label>
            <input value={multiplier} onChange={(e) => setMultiplier(e.target.value)} placeholder="0.1" />
          </div>
          <div className="field">
            <label>Единица (код)</label>
            <input value={unit} onChange={(e) => setUnit(e.target.value)} placeholder="°C" />
          </div>
          <div className="field">
            <label>Ключ MQTT внутри object</label>
            <input value={outputKey} onChange={(e) => setOutputKey(e.target.value)} placeholder="temperature" />
          </div>
          <button className="btn" disabled={busy || !code.trim() || !name.trim() || !outputKey.trim()} onClick={add}>
            Создать
          </button>
        </div>
        <div className="hint">
          Если параметр с такими же ключами уже есть — будет переиспользован, дубли не плодятся.
          В пределах объекта позиции и ключи MQTT должны быть уникальны.
        </div>
      </div>

      {msg && <div className="msg ok">{msg}</div>}
      {err && <div className="msg err">{err}</div>}

      <div className="card">
        <h2>
          Параметры: {unique.length} уникальных ({rows.length} строк в БД)
        </h2>
        <div className="form">
          <div className="field">
            <label>Поиск по коду/названию/output_key</label>
            <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="alarm…" />
          </div>
        </div>
        <table>
          <thead>
            <tr><th>код</th><th>название</th><th>v</th><th>регистр</th><th>множитель</th><th>ед.</th><th>output_key</th><th>повторов</th></tr>
          </thead>
          <tbody>
            {visible.map(({ sample, count }) => (
              <tr key={`${sample.id}-${sample.code}`}>
                <td className="mono">{sample.code}</td>
                <td>{sample.name}</td>
                <td>{sample.version}</td>
                <td>{sample.raw_data_type}</td>
                <td>{sample.multiplier}</td>
                <td>{sample.unit ?? '—'}</td>
                <td className="mono">{sample.output_key ?? '—'}</td>
                <td>{count > 1 ? `×${count}` : '1'}</td>
              </tr>
            ))}
            {!visible.length && <tr><td colSpan={8}>Ничего не найдено.</td></tr>}
          </tbody>
        </table>
        <div className="hint">
          Строки в БД создаются импортом по одной на setting (так требует привязка слотов шаблонов).
          Одинаковые сгруппированы здесь для наглядности.
        </div>
      </div>
    </div>
  )
}
