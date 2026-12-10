import { useEffect, useState } from 'react'
import { EventRow, fmtTime, fmtVal, Measurement } from '../api'

export default function Data() {
  const [rows, setRows] = useState<Measurement[]>([])
  const [events, setEvents] = useState<EventRow[]>([])
  const [live, setLive] = useState(false)
  const [total, setTotal] = useState(0)

  useEffect(() => {
    let ws: WebSocket | null = null
    let timer: number | undefined
    let closed = false

    const connect = () => {
      const proto = location.protocol === 'https:' ? 'wss' : 'ws'
      ws = new WebSocket(`${proto}://${location.host}/ws/live`)
      ws.onopen = () => setLive(true)
      ws.onclose = () => {
        setLive(false)
        if (!closed) timer = window.setTimeout(connect, 2000)
      }
      ws.onmessage = (m) => {
        const msg = JSON.parse(m.data)
        if (msg.kind === 'measurements') {
          setRows((prev) => [...prev, ...msg.rows].slice(-300))
          setTotal((c) => c + (msg.rows.length as number))
        } else if (msg.kind === 'events') {
          setEvents((prev) => [...prev, ...(msg.events as EventRow[])].slice(-60))
        }
      }
    }
    connect()
    return () => {
      closed = true
      ws?.close()
      if (timer) window.clearTimeout(timer)
    }
  }, [])

  const shown = [...rows].reverse().slice(0, 15) // самые свежие сверху

  return (
    <div className="data-grid">
      <div className="card">
        <h2>Измерения (telemetry.measurement){live ? ' — живой поток' : ' — переподключение…'}</h2>
        <div className="scroll">
          <table>
            <thead>
              <tr><th>время</th><th>шкаф</th><th>параметр</th><th>значение</th><th>ед.</th></tr>
            </thead>
            <tbody>
              {shown.map((r) => (
                <tr key={r.id}>
                  <td className="mono">{fmtTime(r.time)}</td>
                  <td>{r.location}</td>
                  <td>{r.parameter}</td>
                  <td className="mono">{fmtVal(r.value)}</td>
                  <td>{r.unit || ''}</td>
                </tr>
              ))}
              {!shown.length && <tr><td colSpan={5}>Ждём данные…</td></tr>}
            </tbody>
          </table>
        </div>
        <div className="counter">получено с открытия страницы: {total} · хранится в браузере: {rows.length}</div>
      </div>

      <div className="card">
        <h2>События устройств</h2>
        <ul className="feed">
          {events.map((e) => (
            <li key={e.seq} className={e.type === 'log' ? 'warn' : ''}>
              <span className="t">{e.time}</span>{e.text}
            </li>
          ))}
          {!events.length && <li>Пока пусто — ждём join и uplink'ы…</li>}
        </ul>
      </div>
    </div>
  )
}
