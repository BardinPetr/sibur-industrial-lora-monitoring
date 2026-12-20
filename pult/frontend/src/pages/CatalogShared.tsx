import { ReactNode, useEffect, useRef, useState } from 'react'
import { catalog, CatalogProps, Impact, Revision } from '../catalogApi'
import '../catalog.css'

export function hex(value: number) {
  return Number.isInteger(value) ? '0x' + value.toString(16).toUpperCase().padStart(4, '0') : '—'
}

export function integer(value: string) {
  return /^(\d+|0x[\da-f]+)$/i.test(value.trim()) ? Number(value) : NaN
}

export function move<T>(rows: T[], from: number, to: number) {
  const copy = [...rows]
  copy.splice(to, 0, ...copy.splice(from, 1))
  return copy
}

export function MoveButtons({ index, total, onMove, onDelete }: {
  index: number
  total: number
  onMove: (to: number) => void
  onDelete: () => void
}) {
  return <div className="cat-controls">
    <button className="btn secondary" title="На строку вверх" disabled={!index} onClick={() => onMove(index - 1)}>↑</button>
    <button className="btn secondary" title="На строку вниз" disabled={index === total - 1} onClick={() => onMove(index + 1)}>↓</button>
    <button className="btn danger" title="Убрать из состава" onClick={onDelete}>×</button>
  </div>
}

export function Field({ label, children }: { label: string; children: ReactNode }) {
  return <label className="field"><span>{label}</span>{children}</label>
}

export function RevisionFields({ code, name, locked, onChange }: {
  code: string
  name: string
  locked: boolean
  onChange: (patch: { name?: string; code?: string }) => void
}) {
  return <>
    <Field label="Название">
      <input value={name} onChange={e => onChange({ name: e.target.value })} maxLength={255} />
    </Field>
    <Field label={locked ? 'Код версии' : 'Код (латиница)'}>
      <input className="mono" title={code} readOnly={locked} value={code}
        maxLength={80} onChange={e => onChange({ code: e.target.value })} />
    </Field>
  </>
}

export function Modal({ title, children, close }: { title: string; children: ReactNode; close: () => void }) {
  const ref = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const el = ref.current!
    el.showModal()
    return () => el.close()
  }, [])
  return <dialog className="cat-dialog" aria-label={title} ref={ref}
    onCancel={e => { e.preventDefault(); close() }}>
    <div className="cat-row">
      <h2>{title}</h2>
      <button className="btn secondary" aria-label="Закрыть" onClick={close}>×</button>
    </div>
    {children}
  </dialog>
}

export function useImpact(kind: 'parameters' | 'templates', id?: number) {
  const [data, setData] = useState<Impact>()
  const [error, setError] = useState('')
  const [attempt, retry] = useState(0)
  useEffect(() => {
    setData(undefined)
    setError('')
    if (!id) return
    let cancelled = false
    catalog.impact(kind, id).then(result => {
      if (!cancelled) setData(result)
    }).catch((e: Error) => { if (!cancelled) setError(e.message) })
    return () => { cancelled = true }
  }, [kind, id, attempt])
  return { data, error, reload: () => retry(n => n + 1) }
}

type ImpactState = ReturnType<typeof useImpact>
type SaveOptions = Pick<Revision, 'update_all' | 'impact_token'>

function Usage({ state, parameter, navigate }: {
  state: ImpactState
  parameter: boolean
  navigate?: CatalogProps['navigate']
}) {
  const { data, error, reload } = state
  if (error) return <div className="msg err">Не удалось проверить назначения. {error} <button className="btn secondary" onClick={reload}>Повторить</button></div>
  if (!data) return <p className="hint">Проверяем назначения…</p>
  const link = (tab: 'templates' | 'structure', id: number, text: string) =>
    navigate ? <button className="cat-link" onClick={() => navigate(tab, id)}>{text} ↗</button> : text
  return <div className="cat-usage">
    {parameter && data.templates.map(t => <div key={t.id}>
      {link('templates', t.id, t.name + ' · v' + t.version)}
      <small>{t.code}</small>
    </div>)}
    {data.instances.map(i => <div key={i.id}>
      {link('structure', i.location_id, i.location_name + ' · ' + i.location_code)}
      <small>База {hex(i.base_address)} · опросов {i.settings}</small>
    </div>)}
    {!data.instances.length && <p className="hint">Нет действующих назначений.</p>}
  </div>
}

export function SaveRevision({ kind, parent, state, navigate, disabled, save, children }: {
  kind: 'templates' | 'parameters'
  parent?: { name: string; version: number }
  state: ImpactState
  navigate: CatalogProps['navigate']
  disabled: boolean
  save: (options: SaveOptions) => Promise<void>
  children?: ReactNode
}) {
  const [open, setOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const parameter = kind === 'parameters'
  const { data } = state
  const summary = data && (parameter ? 'шаблонов ' + data.templates.length + ' · ' : '') +
    'назначений ' + data.instances.length + ' · опросов ' + data.instances.reduce((n, i) => n + i.settings, 0)
  const submit = async (all: boolean) => {
    setBusy(true)
    setError('')
    try {
      await save({ update_all: all, impact_token: all ? data?.token : undefined })
      setOpen(false)
    } catch (e) {
      setError((e as Error).message)
      if (all) state.reload()
    } finally { setBusy(false) }
  }
  return <>
    {parent && <details className="cat-section">
      <summary>Где используется {summary && ' · ' + summary}</summary>
      <Usage state={state} parameter={parameter} navigate={navigate} />
    </details>}
    {!open && error && <div role="alert" className="msg err">{error}</div>}
    <div className="cat-row">
      <button className="btn" disabled={busy || disabled} onClick={() => {
        if (parent) { setOpen(true); setError(''); state.reload() }
        else submit(false)
      }}>{parent ? 'Сохранить…' : parameter ? 'Создать параметр' : 'Создать шаблон'}</button>
      {children}
    </div>
    {open && parent && <Modal title="Как применить изменения?" close={() => { if (!busy) setOpen(false) }}>
      <p>Основа — {parent.name} · v{parent.version}. Старая версия останется в истории.</p>
      <button className="btn" disabled={busy} onClick={() => submit(false)}>Сохранить новую версию</button>
      <p className="hint">Оставить текущие назначения без изменений.</p>
      <div className="cat-section">
        <h3>Обновить все {summary && ' · ' + summary}</h3>
        <p>Новая версия сразу заменит эту {parameter ? 'в перечисленных шаблонах и назначениях' : 'во всех перечисленных назначениях'}. Проверьте конфигурацию опросов на устройстве. Пульт её не меняет.</p>
        <Usage state={state} parameter={parameter} />
        {error && <div role="alert" className="msg err">{error}</div>}
        <button className="btn secondary" disabled={busy || !data || (!data.instances.length && !(parameter && data.templates.length))}
          onClick={() => submit(true)}>Обновить все</button>
      </div>
    </Modal>}
  </>
}
