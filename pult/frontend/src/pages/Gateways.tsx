import { useCallback, useEffect, useState } from 'react'
import { api, fmtTime, Gateway, normHex } from '../api'
import StationKit from './StationKit'

export default function Gateways() {
  const [rows, setRows] = useState<Gateway[]>([])
  const [gid, setGid] = useState('')
  const [name, setName] = useState('')
  const [msg, setMsg] = useState('')
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)
  const [selected, setSelected] = useState<{id:string; sim:boolean}>()
  const [local, setLocal] = useState(false)

  const load = useCallback(() => {
    api.gateways().then(setRows).catch((e: Error) => setErr(e.message))
  }, [])

  useEffect(() => {
    api.kitOptions().then(c => setLocal(c.local && c.enabled)).catch(e => setErr(e.message))
    load()
    const t = setInterval(load, 5000)
    return () => clearInterval(t)
  }, [load])

  const add = async () => {
    setMsg(''); setErr(''); setBusy(true)
    try {
      const r = await api.addGateway(normHex(gid), name.trim() || undefined)
      setMsg(r.message)
      setSelected({id: normHex(gid).toLowerCase(), sim: false})
      setGid(''); setName('')
      load()
    } catch (e: any) {
      setErr(e.message)
    } finally {
      setBusy(false)
    }
  }

  const del = async (g: Gateway) => {
    if (!window.confirm(`Удалить шлюз ${g.gateway_id} (${g.name})?`)) return
    setMsg(''); setErr('')
    try {
      const r = await api.delGateway(g.gateway_id)
      if (selected?.id === g.gateway_id) setSelected(undefined)
      setMsg(r.message)
      load()
    } catch (e: any) {
      setErr(e.message)
    }
  }

  const online = (g: Gateway) => {
    if (!g.last_seen) return false
    const iso = /[Z]|[+-]\d{2}:?\d{2}$/.test(g.last_seen) ? g.last_seen : g.last_seen + 'Z'
    return Date.now() - new Date(iso).getTime() < 120_000
  }

  return (
    <div>
      <div className="card">
        <h2>Добавить шлюз</h2>
        <div className="form">
          <div className="field">
            <label>Gateway ID (16 hex — с наклейки БС)</label>
            <input value={gid} onChange={(e) => setGid(e.target.value)} placeholder="020000000007c2e8" />
          </div>
          <div className="field">
            <label>Имя (необязательно)</label>
            <input value={name} onChange={(e) => setName(e.target.value)} placeholder="БС-1" />
          </div>
          <button className="btn" disabled={busy || !gid.trim()} onClick={add}>Добавить</button>
        </div>
        <div className="hint">БС принимает пакеты всей сети. Карту помещения привязывают к СИ-23. Время последней связи появится после первого сообщения станции.</div>
      </div>

      {msg && <div className="msg ok">{msg}</div>}
      {err && <div className="msg err">{err}</div>}
      {selected && <StationKit key={selected.id + selected.sim} {...selected} close={() => setSelected(undefined)} />}

      <div className="card">
        <h2>Шлюзы ({rows.length})</h2>
        <div className="scroll"><table>
          <thead>
            <tr><th></th><th>Имя</th><th>Gateway ID</th><th>Последняя связь</th><th>Настройка БС</th><th></th></tr>
          </thead>
          <tbody>
            {rows.map((g) => (
              <tr key={g.gateway_id}>
                <td><span className={online(g) ? 'dot on' : 'dot off'} title={online(g) ? 'в сети' : 'молчит'} /></td>
                <td>{g.name}</td>
                <td className="mono">{g.gateway_id}</td>
                <td className="mono">{fmtTime(g.last_seen)}</td>
                <td><div className="form">
                  <button className="btn kit-open" onClick={() => setSelected({id: g.gateway_id, sim: false})}>Архив БС</button>
                  {local && <button className="btn kit-open" onClick={() => setSelected({id: g.gateway_id, sim: true})}>Локальный симулятор</button>}
                </div></td>
                <td><button className="btn danger" onClick={() => del(g)}>Удалить</button></td>
              </tr>
            ))}
            {!rows.length && <tr><td colSpan={6}>Пока ни одного шлюза.</td></tr>}
          </tbody>
        </table></div>
      </div>
    </div>
  )
}
