import { useEffect, useState } from 'react'
import { api, fmtVal, Measurement, req, StructureNode, Template } from '../api'
import { hex } from './CatalogShared'

type Props = {
  locationId: number
  scope: StructureNode[]
  liveRows: Measurement[]
  navigate: (tab: 'structure', id: number) => void
}

function mergeLatest(previous: Map<string, Measurement>, rows: Measurement[]) {
  const values = new Map(previous)
  for (const m of rows) {
    const key = m.instance_id + ':' + m.slot_number
    const prev = values.get(key)
    if (!prev || m.time > prev.time || (m.time === prev.time && m.id > prev.id)) values.set(key, m)
  }
  return values
}

export default function LatestPoints({ locationId, scope, liveRows, navigate }: Props) {
  const [templates, setTemplates] = useState<Map<number, Template>>()
  const [latest, setLatest] = useState(new Map<string, Measurement>())
  const [query, setQuery] = useState('')
  const [missing, setMissing] = useState(false)
  const [error, setError] = useState('')
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    let closed = false
    setError('')
    Promise.all([api.templates(), req<Measurement[]>('/api/locations/' + locationId + '/latest?include_cabinets=true')])
      .then(([templates, readings]) => {
        if (closed) return
        setTemplates(new Map(templates.map(t => [t.id, t])))
        setLatest(previous => mergeLatest(previous, readings))
      }).catch(e => { if (!closed) setError(e.message) })
    return () => { closed = true }
  }, [locationId, attempt])
  // Keep the newest sample even after a quiet point leaves the rolling events buffer.
  useEffect(() => {
    const active = new Set(scope.flatMap(n => n.instances.map(i => i.id)))
    const rows = liveRows.filter(m => active.has(m.instance_id))
    if (rows.length) setLatest(previous => mergeLatest(previous, rows))
  }, [liveRows, scope])
  if (error) return <div className="msg err">{error} <button className="btn secondary" onClick={() => setAttempt(n => n + 1)}>Повторить</button></div>
  if (!templates) return <p>Загружаем последние показания…</p>
  const points = scope.flatMap(n => n.instances.flatMap(i =>
    (templates.get(i.template_id)?.slots ?? []).map(slot => {
      const key = i.id + ':' + slot.slot_number
      return { key, node: n, address: i.base_address + slot.modbus_offset, slot, m: latest.get(key) }
    }))).sort((a, b) => a.address - b.address || (a.slot.bit ?? 0) - (b.slot.bit ?? 0))
  const shown = points.filter(({ node, slot, address, m }) => (!missing || !m) &&
    [node.name, m?.tag, slot.parameter_code, slot.output_key, slot.parameter_name, hex(address)].join(' ').toLowerCase().includes(query.trim().toLowerCase()))
  return <section className="card">
    <div className="form">
      <strong>Есть показания · {points.filter(p => p.m).length} из {points.length}</strong>
      <input aria-label="Поиск по точкам" placeholder="Шкаф, тег, ключ, параметр, адрес" value={query} onChange={e => setQuery(e.target.value)} />
      <label><input type="checkbox" checked={missing} onChange={e => setMissing(e.target.checked)} /> Только без показаний</label>
    </div>
    <p className="hint">Последнее измерение каждой точки. Время получения помогает заметить устаревшие данные. Нажмите на объект для перехода к настройкам.</p>
    <div className="scroll"><table>
      <thead><tr><th>Объект</th><th>Адрес</th><th>Ключ</th><th>Параметр</th><th>Значение</th><th>Получено</th></tr></thead>
      <tbody>{shown.map(({ key, node, address, slot, m }) => <tr key={key}>
        <td><button className="point-link" onClick={() => navigate('structure', node.id)}>{node.name}</button><small className="mono">{m?.tag ?? slot.parameter_code}</small></td>
        <td className="mono">{hex(address)}{slot.raw_data_type === 'uint32' && '–' + hex(address + 1)}{slot.bit != null && ' · бит ' + slot.bit}</td>
        <td className="mono">{slot.output_key}</td><td>{slot.parameter_name}</td>
        <td>{m ? <b>{m.data_type === 'boolean' ? (m.value ? 'Да' : 'Нет') : fmtVal(m.value)} {m.unit}</b> : 'Нет показаний'}</td>
        <td>{m ? new Date(m.received_at).toLocaleString('ru-RU') : '—'}</td>
      </tr>)}</tbody>
    </table></div>
    {!shown.length && <p className="hint">{points.length ? 'Нет точек по заданному фильтру' : 'Для объекта не назначены точки.'}</p>}
  </section>
}
