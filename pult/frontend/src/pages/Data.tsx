import { useEffect, useMemo, useState } from 'react'
import { api, EventRow, fmtTime, fmtVal, Measurement, Report, StructureNode } from '../api'
import LatestPoints from './LatestPoints'
import { hex } from './CatalogShared'
import { pathTo } from '../structureApi'

const statuses = {
  decoded: 'Преобразовано', ignored: 'Пропущено', rejected: 'Отклонено', failed: 'Сбой',
  pending: 'Ожидание частей', duplicate: 'Повтор',
}

function failed(event: EventRow, result?: Report) {
  return event.type === 'log' || result?.status === 'rejected' || result?.status === 'failed'
}

function Packet({ event, result }: {event: EventRow; result?: Report}) {
  return <section className="card packet">
    <h2>{event.device || event.dev_eui} · {event.time}</h2>
    <div>{event.text}</div>
    <div className="hint mono">{event.dev_eui} · {event.at}</div>
    {event.type === 'up' && <>
      <h3>Вход · данные СИ-23</h3>
      <pre>{event.hex || 'Нет данных'}</pre>
      <details>
        <summary>Результат кодека ChirpStack</summary>
        <pre>{JSON.stringify(event.object ?? null, null, 2)}</pre>
      </details>
      <h3>Выход · {result ? statuses[result.status] : 'нет ответа преобразователя'}</h3>
      {result?.note && <p className="hint">{result.note}</p>}
      {result?.error && <div className="msg err">{result.error}</div>}
      {!result && <p className="hint">Проверьте работу преобразователя и общий топик диагностики. Сохранённые измерения доступны ниже.</p>}
      {result?.poll && <p>{result.poll} · v{result.version} · {result.count} рег. · {result.order}</p>}
      {result?.words && <pre>{result.words.map((w, i) => hex((result.start ?? 0) + i) + '  ' + hex(w) + '  ' + w).join('\n')}</pre>}
      {result?.data && <table><thead><tr><th>Ключ результата</th><th>Значение</th></tr></thead>
        <tbody>{Object.entries(result.data).map(([k, v]) => <tr key={k}>
          <td className="mono">{k}</td><td>{typeof v === 'boolean' ? String(v) : fmtVal(v)}</td>
        </tr>)}</tbody></table>}
      <div className="hint mono">{event.event_id}</div>
    </>}
  </section>
}

type Props = { focusId?:number; navigate:(tab:'structure', id:number)=>void }

export default function Data({focusId, navigate}: Props) {
  const [rows, setRows] = useState<Measurement[]>([])
  const [events, setEvents] = useState<EventRow[]>([])
  const [live, setLive] = useState(false)
  const [error, setError] = useState('')
  const [locations, setLocations] = useState(new Map<number, StructureNode>())
  const [filter, setFilter] = useState(focusId)
  const [points, setPoints] = useState(true)
  const [session, setSession] = useState(0)
  const [selected, setSelected] = useState<number>()
  const [issuesOnly, setIssuesOnly] = useState(false)
  const [query, setQuery] = useState('')

  useEffect(() => {
    const index = new Map<number, StructureNode>()
    function visit(node: StructureNode) {
      index.set(node.id, node)
      node.children.forEach(visit)
    }
    api.structure().then(nodes => { nodes.forEach(visit); setLocations(index) })
      .catch(e => setError(e.message))
    let ws: WebSocket | null = null
    let timer: number | undefined
    let closed = false
    const connect = () => {
      const proto = location.protocol === 'https:' ? 'wss' : 'ws'
      const socket = ws = new WebSocket(proto + '://' + location.host + '/ws/live')
      socket.onopen = () => { setSession(v => v + 1); setLive(true); setSelected(undefined); setEvents([]); setRows([]) }
      socket.onclose = () => {
        if (closed) return
        setLive(false)
        timer = window.setTimeout(connect, 2000)
      }
      socket.onmessage = m => {
        if (closed) return
        const msg = JSON.parse(m.data)
        if (msg.kind === 'measurements') {
          setError('')
          setRows(prev => [...prev, ...msg.rows].slice(-1500))
        } else if (msg.kind === 'events') {
          setEvents(prev => [...prev, ...msg.events].slice(-500))
        } else if (msg.kind === 'error') setError(msg.text)
      }
    }
    connect()
    return () => { closed = true; ws?.close(); window.clearTimeout(timer) }
  }, [])

  const places = useMemo(() => Array.from(locations.values()).filter(n => n.type === 'cabinet' || n.type === 'room'), [locations])
  const scope = useMemo(() => places.filter(n => n.id === filter || n.parent_id === filter), [places, filter])
  const reports = new Map(events.flatMap(e => e.result ? [[e.result.event_id, e.result] as const] : []))
  const results = (e: EventRow) => e.event_id ? reports.get(e.event_id) : undefined
  const list = events.filter(e => {
    if (e.type === 'result') return false
    const result = results(e)
    if (issuesOnly && !failed(e, result)) return false
    if (!filter) return true
    const address = result?.start ?? e.object?.startAddress
    const count = result?.count ?? 1
    return scope.some(loc => loc.instances.some(i => i.settings.some(s => {
      if (s.device_eui ? e.dev_eui !== s.device_eui : e.device !== s.device_name) return false
      return typeof address === 'number' ? i.base_address < address + count && address < i.base_address + s.register_count :
        e.object?.setting == null || s.setting_number === e.object.setting
    })))
  }).reverse()
  const showPoints = points && !!filter && locations.has(filter)
  const current = list.find(e => e.seq === selected) ?? list[0]
  const shown = rows.filter(r => (!filter || scope.some(n => n.id === r.location_id)) &&
    [r.tag, r.key, r.parameter, r.location, hex(r.address)].join(' ').toLowerCase().includes(query.trim().toLowerCase()))
    .reverse().slice(0, 150)

  return <>
    <div className="card form">
      <label className="field"><span>Объект</span>
        <select value={filter ?? ''} onChange={e => {
          const id = Number(e.target.value) || undefined
          setFilter(id); setSelected(undefined)
          const url = new URL(location.href)
          if (id) url.searchParams.set('id', String(id))
          else url.searchParams.delete('id')
          history.replaceState(null, '', url)
        }}>
          <option value="">Все помещения и шкафы</option>
          {places.map(n => <option value={n.id} key={n.id}>{pathTo(n, locations).map(t => t.name).join(' / ')}</option>)}
        </select>
      </label>
      {!!filter && <div className="cat-tabs">
        <button aria-pressed={points} onClick={() => setPoints(true)}>Точки объекта</button>
        <button aria-pressed={!points} onClick={() => setPoints(false)}>Пакеты и преобразования</button>
      </div>}
      {showPoints && <button className="btn secondary" onClick={() => {
        setPoints(false)
        requestAnimationFrame(() => document.getElementById('measurement-search')?.focus())
      }}>Измерения в БД</button>}
      {!showPoints && <label><input type="checkbox" checked={issuesOnly} onChange={e => setIssuesOnly(e.target.checked)} /> Только ошибки событий</label>}
      <span className={'badge ' + (live ? 'ok' : 'bad')}>{live ? 'Поток подключён' : 'Переподключение…'}</span>
      {!showPoints && selected && <button className="btn secondary" onClick={() => setSelected(undefined)}>К последнему пакету</button>}
    </div>
    {error && <div className="msg err">{error}</div>}
    {showPoints && filter ? <LatestPoints key={filter + ':' + session} locationId={filter} scope={scope} liveRows={rows} navigate={navigate} /> : <>
    <div className="data-grid">
      <section className="card">
        <h2>События устройств</h2>
        <div className="scroll" style={{maxHeight:'46vh'}}>
          {list.map(e => {
            const result = results(e)
            return <button className="packet-row" key={e.seq} aria-pressed={e === current} onClick={() => setSelected(e.seq)}>
              <span className="mono">{e.time}</span>
              <span>{e.text}{e.object?.startAddress != null && ' · регистр ' + String(e.object.startAddress)}
                {e.object?.setting != null && ' · опрос ' + String(e.object.setting)}</span>
              <strong className={failed(e, result) ? 'packet-error' : result?.status === 'decoded' ? 'status-active' : 'status-wait'}>
                {result ? statuses[result.status] : e.type === 'up' ? 'Нет ответа' : e.type}
              </strong>
            </button>
          })}
          {!list.length && <div className="hint">{issuesOnly ? 'В буфере нет сообщений об ошибках' : 'Ожидание событий MQTT…'}</div>}
        </div>
      </section>
      {current && <Packet key={current.seq} event={current} result={results(current)} />}
    </div>
    <section className="card">
      <div className="form"><h2>Измерения в БД</h2>
        <input id="measurement-search" aria-label="Поиск по измерениям" placeholder="Тег, ключ, параметр, адрес" value={query} onChange={e => setQuery(e.target.value)} />
      </div>
      <p className="hint">До 150 последних строк из буфера потока. Нажмите на объект для перехода к настройкам.</p>
      <div className="scroll"><table>
        <thead><tr><th>Измерено</th><th>Получено</th><th>Тег</th><th>Адрес</th><th>Ключ</th><th>Параметр</th><th>Значение</th></tr></thead>
        <tbody>{shown.map(r => <tr key={r.id}>
          <td title={r.time}>{fmtTime(r.time)}</td><td title={r.received_at}>{fmtTime(r.received_at)}</td>
          <td><button className="point-link" onClick={() => navigate('structure', r.location_id)}>{r.tag}</button></td>
          <td className="mono">{hex(r.address)}</td><td className="mono">{r.key}</td><td>{r.parameter}</td>
          <td>{r.data_type === 'boolean' ? (r.value ? 'Да' : 'Нет') : fmtVal(r.value)} {r.unit}</td>
        </tr>)}</tbody>
      </table></div>
      {!shown.length && <div className="hint">Нет подходящих измерений в потоке.</div>}
    </section>
    </>}
  </>
}
