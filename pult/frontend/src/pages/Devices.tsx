import { useCallback, useEffect, useState } from 'react'
import { api, Device, fmtTime, normHex } from '../api'

export default function Devices() {
  const [rows, setRows] = useState<Device[]>([])
  const [name, setName] = useState('')
  const [eui, setEui] = useState('')
  const [key, setKey] = useState('')
  const [msg, setMsg] = useState('')
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)

  const load = useCallback(() => {
    api.devices().then(setRows).catch((e: Error) => setErr(e.message))
  }, [])

  useEffect(() => {
    load()
    const t = setInterval(load, 5000)
    return () => clearInterval(t)
  }, [load])

  const bind = async () => {
    setMsg(''); setErr(''); setBusy(true)
    try {
      const r = await api.bindDevice(name.trim(), normHex(eui), normHex(key))
      setMsg(r.message)
      setEui(''); setKey('')
      load()
    } catch (e: any) {
      setErr(e.message)
    } finally {
      setBusy(false)
    }
  }

  const del = async (d: Device) => {
    if (!window.confirm(`Отвязать устройство ${d.name} (${d.dev_eui})?`)) return
    setMsg(''); setErr('')
    try {
      const r = await api.delDevice(d.dev_eui)
      setMsg(r.message)
      load()
    } catch (e: any) {
      setErr(e.message)
    }
  }

  const ready = name.trim() && normHex(eui).length === 16 && normHex(key).length === 32

  return (
    <div>
      <div className="card">
        <h2>Привязать устройство</h2>
        <div className="form">
          <div className="field">
            <label>Имя</label>
            <input value={name} onChange={(e) => setName(e.target.value)} placeholder="СИ-23 корпус 1" />
          </div>
          <div className="field">
            <label>DevEUI (16 hex с наклейки)</label>
            <input value={eui} onChange={(e) => setEui(e.target.value)} placeholder="70b3d57ee710f5cb" />
          </div>
          <div className="field">
            <label>Ключ (32 hex)</label>
            <input type="password" autoComplete="off" value={key} onChange={(e) => setKey(e.target.value)} placeholder="412cd75b6b82a46bd399c9a9de95bf11" />
          </div>
          <button className="btn" disabled={busy || !ready} onClick={bind}>Привязать</button>
        </div>
        <div className="hint">
          Всё остальное — регион, класс, профиль, JoinEUI, ключи — пульт сделает сам. От тебя только три строчки
          и кнопка.
        </div>
      </div>

      {msg && <div className="msg ok">{msg}</div>}
      {err && <div className="msg err">{err}</div>}

      <div className="card">
        <h2>Устройства ({rows.length})</h2>
        <table>
          <thead>
            <tr><th></th><th>имя</th><th>DevEUI</th><th>DevAddr</th><th>статус</th><th>Последний пакет</th><th></th></tr>
          </thead>
          <tbody>
            {rows.map((d) => (
              <tr key={d.dev_eui}>
                <td><span className={d.activated ? 'dot on' : 'dot off'} title={d.activated ? 'есть сессия' : 'нет сессии'} /></td>
                <td>{d.name}</td>
                <td className="mono">{d.dev_eui}</td>
                <td className="mono">{d.dev_addr || '—'}</td>
                <td>
                  {d.activated
                    ? <span className="status-active">активно{d.class ? ` (${d.class.replace('CLASS_', '')})` : ''}</span>
                    : <span className="status-wait">ждёт join</span>}
                </td>
                <td className="mono">{fmtTime(d.last_seen)}</td>
                <td><button className="btn danger" onClick={() => del(d)}>Отвязать</button></td>
              </tr>
            ))}
            {!rows.length && <tr><td colSpan={7}>Пока ни одного устройства — привяжи первое.</td></tr>}
          </tbody>
        </table>
      </div>
    </div>
  )
}
