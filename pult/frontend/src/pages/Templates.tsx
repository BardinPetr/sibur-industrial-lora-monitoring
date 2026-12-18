import { Fragment, useCallback, useEffect, useState } from 'react'
import { api, Parameter, Template } from '../api'

// Шаблоны с кодом map_* создаются импортом YAML-карт автоматически
// (по одному на каждый setting). Они управляются импортом, не руками.
const isImported = (t: Template) => t.code.startsWith('map_')

export default function Templates() {
  const [rows, setRows] = useState<Template[]>([])
  const [params, setParams] = useState<Parameter[]>([])
  const [open, setOpen] = useState<number | null>(null)
  const [query, setQuery] = useState('')
  const [showImported, setShowImported] = useState(false)
  const [code, setCode] = useState('')
  const [name, setName] = useState('')
  const [slots, setSlots] = useState<{ parameter_id: number; modbus_offset: string }[]>([])
  const [msg, setMsg] = useState('')
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)

  const load = useCallback(() => {
    api.templates().then(setRows).catch((e: Error) => setErr(e.message))
    api.parameters().then(setParams).catch(() => setParams([]))
  }, [])

  useEffect(load, [load])

  const addSlot = () =>
    setSlots((s) => [...s, { parameter_id: params[0]?.id ?? 0, modbus_offset: '' }])
  const dropSlot = (index: number) => setSlots((s) => s.filter((_, i) => i !== index))
  const setSlot = (index: number, patch: Partial<{ parameter_id: number; modbus_offset: string }>) =>
    setSlots((s) => s.map((slot, i) => (i === index ? { ...slot, ...patch } : slot)))

  const words = slots.reduce((acc, slot) => {
    const p = params.find((item) => item.id === slot.parameter_id)
    const offset = parseInt(slot.modbus_offset, 10) || 0
    return Math.max(acc, offset + (p?.raw_data_type === 'uint32' ? 2 : 1))
  }, 0)

  const queryLower = query.trim().toLowerCase()
  const visible = rows
    .filter((t) => showImported || !isImported(t))
    .filter(
      (t) =>
        !queryLower ||
        t.code.toLowerCase().includes(queryLower) ||
        t.name.toLowerCase().includes(queryLower),
    )
    .sort((a, b) => (a.created_at < b.created_at ? 1 : -1)) // новые сверху

  const add = async () => {
    setMsg(''); setErr(''); setBusy(true)
    try {
      const prepared = slots.map((slot) => ({
        parameter_id: slot.parameter_id,
        modbus_offset: parseInt(slot.modbus_offset, 10) || 0,
      }))
      const created = await api.addTemplate(code.trim(), name.trim(), prepared)
      setMsg(`Шаблон ${created.code} создан: ${created.slots.length} слотов, ${created.words} слов`)
      setCode(''); setName(''); setSlots([]); setOpen(created.id)
      load()
    } catch (e: any) {
      setErr(e.message)
    } finally {
      setBusy(false)
    }
  }

  const del = async (t: Template) => {
    if (!window.confirm(`Удалить шаблон ${t.code}? (работает, только если он не назначен)`)) return
    setMsg(''); setErr('')
    try {
      const r = await api.delTemplate(t.id)
      setMsg(r.message)
      load()
    } catch (e: any) {
      setErr(e.message)
    }
  }

  const offset = (raw: number) => `0x${raw.toString(16).toUpperCase().padStart(4, '0')}`
  const fmtDate = (iso: string) => (iso || '').replace('T', ' ').slice(0, 16)

  return (
    <div>
      <div className="card">
        <h2>Создать шаблон</h2>
        <div className="form">
          <div className="field">
            <label>Код (латиница)</label>
            <input value={code} onChange={(e) => setCode(e.target.value)} placeholder="ventilation_cabinet" />
          </div>
          <div className="field">
            <label>Название</label>
            <input value={name} onChange={(e) => setName(e.target.value)} placeholder="Шкаф вентиляции" />
          </div>
          <button className="btn" onClick={addSlot} disabled={!params.length}>+ слот</button>
          <div className="field">
            <label>Блок займёт слов</label>
            <input value={words} readOnly />
          </div>
        </div>
        {slots.map((slot, index) => (
          <div className="form" key={index} style={{ marginTop: 8 }}>
            <div className="field">
              <label>Слот {index} — параметр</label>
              <select value={slot.parameter_id} onChange={(e) => setSlot(index, { parameter_id: Number(e.target.value) })}>
                {params.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.code} ({p.raw_data_type}, {p.output_key})
                  </option>
                ))}
              </select>
            </div>
            <div className="field">
              <label>Смещение от базы (dec)</label>
              <input value={slot.modbus_offset} onChange={(e) => setSlot(index, { modbus_offset: e.target.value })} placeholder="0" />
            </div>
            <button className="btn danger" onClick={() => dropSlot(index)}>убрать</button>
          </div>
        ))}
        {!params.length && <div className="hint">Сначала создай хотя бы один параметр на вкладке «Параметры».</div>}
        <button className="btn" style={{ marginTop: 10 }} disabled={busy || !code.trim() || !name.trim() || !slots.length} onClick={add}>
          Создать шаблон
        </button>
      </div>

      {msg && <div className="msg ok">{msg}</div>}
      {err && <div className="msg err">{err}</div>}

      <div className="card">
        <h2>Шаблоны (показано {visible.length} из {rows.length})</h2>
        <div className="form">
          <div className="field">
            <label>Поиск по коду/названию</label>
            <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="ventilation…" />
          </div>
          <div className="field">
            <label style={{ display: 'flex', gap: 6, alignItems: 'center', cursor: 'pointer' }}>
              <input
                type="checkbox"
                checked={showImported}
                onChange={(e) => setShowImported(e.target.checked)}
                style={{ minWidth: 'auto' }}
              />
              показывать импортированные (map_*)
            </label>
          </div>
        </div>
        <div className="hint">
          Шаблоны map_* создаются автоматически при импорте YAML-карт (по одному на каждый setting)
          и управляются импортом — руками их удалять не нужно.
        </div>
        <table>
          <thead>
            <tr><th></th><th>код</th><th>название</th><th>v</th><th>слотов</th><th>слов</th><th>создан</th><th></th></tr>
          </thead>
          <tbody>
            {visible.map((t) => (
              <Fragment key={t.id}>
                <tr>
                  <td>
                    <button className="btn danger" style={{ padding: '3px 8px' }}
                      onClick={() => setOpen(open === t.id ? null : t.id)}>
                      {open === t.id ? '▾' : '▸'}
                    </button>
                  </td>
                  <td className="mono">{t.code}</td>
                  <td>{t.name}</td>
                  <td>{t.version}</td>
                  <td>{t.slots.length}</td>
                  <td>{t.words}</td>
                  <td className="mono">{fmtDate(t.created_at)}</td>
                  <td>
                    {!isImported(t) && <button className="btn danger" onClick={() => del(t)}>Удалить</button>}
                  </td>
                </tr>
                {open === t.id && (
                  <tr>
                    <td colSpan={8}>
                      <table>
                        <thead>
                          <tr><th>слот</th><th>смещение</th><th>параметр</th><th>регистр</th><th>ед.</th><th>output_key</th></tr>
                        </thead>
                        <tbody>
                          {t.slots.map((slot) => (
                            <tr key={`${t.id}-${slot.slot_number}`}>
                              <td>{slot.slot_number}</td>
                              <td className="mono">{offset(slot.modbus_offset)}</td>
                              <td>{slot.parameter_name} ({slot.parameter_code})</td>
                              <td>{slot.raw_data_type}</td>
                              <td>{slot.unit ?? '—'}</td>
                              <td className="mono">{slot.output_key}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </td>
                  </tr>
                )}
              </Fragment>
            ))}
            {!visible.length && <tr><td colSpan={8}>Ничего не найдено (или все шаблоны — импортные: включи галочку выше).</td></tr>}
          </tbody>
        </table>
      </div>
    </div>
  )
}
