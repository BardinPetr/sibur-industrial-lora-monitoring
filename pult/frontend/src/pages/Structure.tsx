import { type Ref, useEffect, useMemo, useRef, useState } from 'react'
import { api, fmtVal, Measurement, Mutation, StructureNode, Template } from '../api'
import { childrenOf, instanceSize, levels, pathTo, rooms } from '../structureApi'
import { hex } from './CatalogShared'
import { Editor, StructureForm } from './StructureForms'
import '../structure.css'

type Props = {
  focusId?: number
  navigate: (tab: 'structure' | 'templates' | 'parameters' | 'data' | 'import', id?: number) => void
}

function sortByName(nodes: StructureNode[]): StructureNode[] {
  return nodes.map(n => ({ ...n, children: sortByName(n.children) }))
    .sort((a, b) => a.name.localeCompare(b.name, 'ru', { numeric: true }))
}

function flatten(nodes: StructureNode[]): StructureNode[] {
  return nodes.flatMap(n => [n, ...flatten(n.children)])
}

export default function Structure({ focusId, navigate }: Props) {
  const [tree, setTree] = useState<StructureNode[]>()
  const [templates, setTemplates] = useState(new Map<number, Template>())
  const [selected, setSelected] = useState(focusId)
  const [editingRoomId, setEditingRoomId] = useState<number>()
  const [form, setForm] = useState<{ editor: Editor; node?: StructureNode }>()
  const [request, setRequest] = useState<{ selectAfter?: number }>({})
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')
  const [busy, setBusy] = useState(false)
  const detailsHeading = useRef<HTMLHeadingElement>(null)
  const index = useMemo(() => new Map(flatten(tree ?? []).map(n => [n.id, n])), [tree])
  const node = (selected && index.get(selected)) || tree?.[0]
  const path = node ? pathTo(node, index) : []
  const room = path.find(p => p.type === 'room')
  const editingRoom = !!room && editingRoomId === room.id
  const heading = room ?? node
  const headingPath = room ? path.slice(0, path.indexOf(room) + 1) : path
  const reload = (selectAfter?: number) => {
    setLoading(true)
    setRequest({ selectAfter })
  }

  useEffect(() => {
    let cancelled = false
    setError('')
    setLoading(true)
    Promise.all([api.structure(), api.templates()]).then(([nodes, layouts]) => {
      if (cancelled) return
      setTree(sortByName(nodes))
      setTemplates(new Map(layouts.map(t => [t.id, t])))
      if (request.selectAfter !== undefined) setSelected(request.selectAfter)
    }).catch((e: Error) => {
      if (!cancelled) setError(e.message)
    }).finally(() => { if (!cancelled) setLoading(false) })
    return () => { cancelled = true }
  }, [request])
  useEffect(() => {
    setSelected(focusId)
    setEditingRoomId(undefined)
  }, [focusId])

  useEffect(() => {
    if (!node) return
    const url = new URL(location.href)
    url.searchParams.set('tab', 'structure')
    url.searchParams.set('id', String(node.id))
    history.replaceState(null, '', url)
  }, [node?.id])

  const done = (text: string, id?: number) => {
    setForm(undefined)
    setMessage(text)
    reload(id)
  }
  const remove = async (prompt: string, task: () => Promise<Mutation>, id?: number) => {
    if (!window.confirm(prompt)) return
    setBusy(true)
    setMessage('')
    setError('')
    try {
      const result = await task()
      done(result.message, id)
    } catch (e) {
      setError((e as Error).message)
    } finally { setBusy(false) }
  }
  const pick = (id: number) => {
    const target = index.get(id)
    if (!target || !pathTo(target, index).some(p => p.id === editingRoomId)) {
      setEditingRoomId(undefined)
    }
    setSelected(id)
    setMessage('')
  }
  const pickComponent = (id: number) => {
    pick(id)
    window.requestAnimationFrame(() => detailsHeading.current?.focus())
  }
  const edit = (editor: Editor, target = node) => setForm({ editor, node: target })
  const blocks = room ? [room, ...room.children].flatMap(n => n.instances) : []
  const assigned = blocks.flatMap(i => i.settings)
  const addressBindings = assigned.filter(s => s.setting_number === null)
  const deleteNode = (target: StructureNode) => remove(
    `Удалить «${target.name}»?`, () => api.delLocation(target.id), target.parent_id ?? 0,
  )
  const controls = <>
    <button className="btn secondary" onClick={() => reload()} disabled={loading || busy}>{loading ? 'Загрузка…' : 'Обновить'}</button>
    <button className="btn" onClick={() => edit({ kind: 'root' })} disabled={loading || busy || !tree}>+ Предприятие</button>
  </>
  return <div className="ent">
    <aside className="card ent-tree">
      <div className="ent-row"><h2>Структура</h2>{controls}</div>
      {tree && !!tree.length && <Tree nodes={tree} path={path} pick={pick} disabled={busy || loading} />}
      {!tree?.length && <p className="hint">{loading ? 'Загружаем структуру…' : error ? 'Структура недоступна' : 'Нет предприятий'}</p>}
    </aside>
    <section className="ent-body">
      {message && <div role="status" className="msg ok">{message}</div>}
      {error && <div role="alert" className="msg err">{error} <button className="btn secondary" onClick={() => reload()}>Обновить структуру</button></div>}
      {tree && !node && <div className="card">
        <h2>Создайте первое предприятие</h2>
        <p>После предприятия добавьте производство, титул и помещение. Внутри помещения можно разместить шкафы и общие датчики.</p>
        <button className="btn" onClick={() => edit({ kind: 'root' })}>Создать предприятие</button>
      </div>}
      {node && heading && <fieldset className="ent-content" disabled={busy || loading}>
        <div className={`card${editingRoom ? ' ent-editing' : ''}`}>
          <nav className="ent-path" aria-label="Расположение">
            {headingPath.map(p => p.id === heading.id ? <span key={p.id} aria-current="location">{p.name}</span> :
              <button key={p.id} className="ent-link" onClick={() => pick(p.id)}>{p.name}</button>)}
          </nav>
          <div className="ent-row">
            <div className="ent-title"><small>{levels[heading.type]} · {heading.code}</small><h2>{heading.name}</h2></div>
            {room ? <>
              <button className={editingRoom ? 'btn secondary' : 'btn'}
                onClick={() => setEditingRoomId(editingRoom ? undefined : room.id)}>
                {editingRoom ? 'Завершить редактирование' : 'Редактировать помещение'}
              </button>
              <button className="btn secondary" onClick={() => navigate('data', room.id)}>Все точки помещения</button>
              <button className="btn secondary" onClick={() => navigate('import', room.id)}>Импортировать карту</button>
              {blocks.some(b => !b.settings.length) && assigned.length === addressBindings.length &&
                <button className="btn" onClick={() => edit({kind: 'roomDevice'}, room)}>Привязать СИ-23</button>}
              {!!addressBindings.length && editingRoom && <button className="btn danger" onClick={() => remove(
                `Отвязать СИ-23 от помещения «${room.name}»? Карта и история измерений сохранятся.`,
                () => api.unbindRoom(room.id, addressBindings.map(s => s.id)))}>Отвязать СИ-23</button>}
            </> : node.type !== 'cabinet' && <>
              <button className="btn secondary" onClick={() => edit({ kind: 'rename' })}>Свойства</button>
              <button className="btn" onClick={() => edit({ kind: 'create' })}>
                + {levels[childrenOf[node.type][0]]}
              </button>
              {!node.children.length && !node.instances.length &&
                <button className="btn danger" onClick={() => deleteNode(node)}>Удалить</button>}
            </>}
          </div>
          {editingRoom && <p className="hint">Изменения сохраняются в каждой форме отдельно. «Завершить редактирование» возвращает к просмотру.</p>}
          {editingRoom && room && <div className="ent-row ent-room-actions">
            <button className="btn secondary" onClick={() => edit({ kind: 'rename' }, room)}>Переименовать помещение</button>
            <button className="btn secondary" onClick={() => edit({ kind: 'copy' }, room)}>Копировать помещение</button>
            {!room.children.length && !room.instances.length &&
              <button className="btn danger" onClick={() => deleteNode(room)}>Удалить помещение</button>}
          </div>}
          {!room && node.type !== 'cabinet' && <div className="ent-children">
            {node.children.map(n => <button key={n.id} onClick={() => pick(n.id)}>
              <small>{levels[n.type]}</small><b>{n.name}</b>
              <small>{n.type === 'room' ? 'Шкафов' : 'Внутри'} · {n.children.length}</small>
            </button>)}
            {!node.children.length && <p className="hint">Вложенных объектов пока нет.</p>}
          </div>}
        </div>
        <div className={room ? 'ent-room' : ''}>
          {room && <Floor room={room} node={node} pick={pickComponent} templates={templates}
            editing={editingRoom} create={() => edit({ kind: 'create' }, room)}
            series={() => edit({ kind: 'series' }, room)} />}
          {(room || node.type === 'cabinet' || !!node.instances.length) &&
            <Details key={node.id} node={node} templates={templates} navigate={navigate} edit={edit} remove={remove}
              headingRef={detailsHeading} editing={!room || editingRoom} deleteCabinet={deleteNode} />}
        </div>
      </fieldset>}
    </section>
    {form && <StructureForm editor={form.editor} node={form.node}
      room={room} templates={templates} index={index} close={() => setForm(undefined)}
      done={(text, id) => {
        if (form.editor.kind === 'copy') setEditingRoomId(undefined)
        done(text, id)
      }} />}
  </div>
}

function Tree({ nodes, path, pick, disabled }: {
  nodes: StructureNode[]; path: StructureNode[]; pick: (id: number) => void; disabled: boolean
}) {
  const [query, setQuery] = useState('')
  const [expanded, setExpanded] = useState<Set<number>>(new Set())
  const selected = path[path.length - 1]?.id
  const filter = query.trim().toLowerCase()
  useEffect(() => {
    setExpanded(old => new Set([...old, ...path.map(n => n.id)]))
  }, [selected])

  const branch = (n: StructureNode): JSX.Element | null => {
    const open = !!filter || expanded.has(n.id)
    const children = open ? n.children.map(branch).filter(Boolean) : []
    if (filter && !children.length && !(n.name + ' ' + n.code).toLowerCase().includes(filter)) return null
    return <li key={n.id}>
      <div className={n.id === selected ? 'ent-current' : ''}>
        {!!n.children.length && <button className="ent-toggle" aria-expanded={open}
          aria-label={`Ветвь ${n.name}`} disabled={!!filter} onClick={() => {
            const next = new Set(expanded)
            if (open) next.delete(n.id)
            else next.add(n.id)
            setExpanded(next)
          }}>{open ? '▾' : '▸'}</button>}
        <button className="ent-pick" title={levels[n.type] + ' · ' + n.name} aria-current={n.id === selected}
          disabled={disabled} onClick={() => pick(n.id)}>
          <span>{n.name}</span><small>{levels[n.type]} · {n.code}</small>
        </button>
      </div>
      {!!children.length && <ul>{children}</ul>}
    </li>
  }
  const branches = nodes.map(branch).filter(Boolean)
  return <>
    <input type="search" value={query} onChange={e => setQuery(e.target.value)}
      placeholder="Поиск по названию или коду" aria-label="Поиск по структуре" />
    {branches.length ? <ul>{branches}</ul> : <p className="hint">Объекты не найдены</p>}
  </>
}

function Floor({ room, node, templates, pick, editing, create, series }: {
  room: StructureNode; node: StructureNode; templates: Map<number, Template>
  pick: (id: number) => void; editing: boolean; create: () => void; series: () => void
}) {
  const cabinets = room.children
  const groups = new Map<string, StructureNode[]>()
  const settings = [room, ...cabinets].flatMap(n => n.instances.flatMap(i => i.settings))
  const devices = new Set(settings.map(s => s.device_name + (s.device_eui ? ` · ${s.device_eui}` : '')))
  for (const cabinet of cabinets) {
    const label = cabinet.instances.map(i => i.template_name).join(' + ') || 'Без шаблона'
    const list = groups.get(label) ?? []
    list.push(cabinet)
    groups.set(label, list)
  }
  return <div className="card ent-floor">
    <h2>Состав помещения</h2>
    <div className="hint">Шкафов · {cabinets.length} &nbsp; Устройств · {devices.size}
      {devices.size > 0 && <div>{[...devices].join(', ')}</div>}</div>
    {editing && <div className="ent-row ent-room-actions">
      <button className="btn" onClick={create}>Добавить шкаф</button>
      <button className="btn secondary" onClick={series}>Добавить серию шкафов</button>
    </div>}
    {editing && <p className="hint">Выберите общие датчики или шкаф, чтобы настроить шаблоны, адреса и опросы.</p>}
    <button className="ent-common" aria-pressed={node.id === room.id} onClick={() => pick(room.id)}>
      <b>Общие датчики</b><span>Точек · {room.instances.reduce((sum, i) => sum + (templates.get(i.template_id)?.slots.length ?? 0), 0)}</span>
    </button>
    {[...groups].map(([label, items]) => <section key={label}>
      <h3>{label} · {items.length}</h3>
      <div className="ent-cabinets">{items.map(n => {
        const bound = n.instances.filter(i => i.settings.length).length
        const title = !n.instances.length ? 'Без шаблона' : !bound ? 'Без устройства' : bound < n.instances.length ? 'Привязан частично' : 'Устройство привязано'
        return <button key={n.id} onClick={() => pick(n.id)} aria-pressed={node.id === n.id}
          title={n.name + ' · ' + title} className={bound ? 'ent-bound' : ''}>
          <svg width="30" height="38" viewBox="0 0 30 38" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
            <rect x="3" y="2" width="24" height="33" rx="3" /><path d="M7 8h16M7 11h16M7 29h16M22 17v6M7 35v3M23 35v3" />
          </svg>
          <b>{n.name}</b>
          <small>{n.instances.length ? hex(Math.min(...n.instances.map(i => i.base_address))) : '—'}</small>
          {(!bound || bound < n.instances.length) && <small>{title}</small>}
        </button>
      })}</div>
    </section>)}
    {!cabinets.length && <p className="hint">В помещении пока нет шкафов.</p>}
  </div>
}

function Details({ node, templates, navigate, edit, remove, headingRef, editing, deleteCabinet }: {
  node: StructureNode; templates: Map<number, Template>; navigate: Props['navigate']
  edit: (editor: Editor) => void; remove: (question: string, task: () => Promise<Mutation>) => void
  headingRef: Ref<HTMLHeadingElement>; editing: boolean; deleteCabinet: (node: StructureNode) => void
}) {
  const [latest, setLatest] = useState<Map<string, Measurement>>()
  const [error, setError] = useState('')
  useEffect(() => {
    if (!node.instances.length) return
    let cancelled = false
    let timer: number
    const refresh = async () => {
      try {
        const rows = await rooms.latest(node.id)
        if (!cancelled) {
          setLatest(new Map(rows.map(m => [m.instance_id + ':' + m.slot_number, m])))
          setError('')
        }
      } catch (e) {
        if (!cancelled) setError((e as Error).message)
      } finally {
        if (!cancelled) timer = window.setTimeout(refresh, 10000)
      }
    }
    refresh()
    return () => { cancelled = true; window.clearTimeout(timer) }
  }, [node])
  return <div className="card ent-details">
    <div className="ent-row">
      <h2 ref={headingRef} tabIndex={-1}>{node.type === 'room' ? 'Общие датчики' : node.name}</h2>
      {node.type !== 'room' && <button className="btn secondary" onClick={() => navigate('data', node.id)}>Измерения ↗</button>}
      {editing && ['room', 'cabinet'].includes(node.type) &&
        <button className="btn" onClick={() => edit({ kind: 'assign' })}>Назначить шаблон</button>}
    </div>
    {editing && node.type === 'cabinet' && <div className="ent-row ent-room-actions">
      <button className="btn secondary" onClick={() => edit({ kind: 'rename' })}>Переименовать шкаф</button>
      {!node.children.length && !node.instances.length &&
        <button className="btn danger" onClick={() => deleteCabinet(node)}>Удалить шкаф</button>}
    </div>}
    {!node.instances.length && <p className="hint">
      {node.type === 'room' ? 'Общие датчики пока не настроены.' : 'Нет назначенных шаблонов.'}
      {editing && <> Выберите шаблон или <button
        className="ent-link" onClick={() => navigate('templates')}>создайте раскладку регистров ↗</button>.</>}
    </p>}
    {error && <p className="msg err">Не удалось обновить измерения. {error}</p>}
    {node.instances.map(i => {
      const template = templates.get(i.template_id)
      return <section key={i.id} className="ent-block">
        <div className="ent-row">
          <button className="ent-link" onClick={() => navigate('templates', i.template_id)}>
            <b>{i.template_name}{template && ` · v${template.version}`} ↗</b>
          </button>
          <span className="mono">Modbus {hex(i.base_address)} – {hex(i.base_address + instanceSize(i, templates) - 1)}</span>
        </div>
        {editing && <div className="ent-row">
          <button className="btn secondary" onClick={() => edit({ kind: 'assign', instance: i })}>Изменить шаблон или адрес</button>
          <button className="btn danger" onClick={() => remove(
            `Снять «${i.template_name}» с «${node.name}»? Будет отключено опросов: ${i.settings.length}. Измерения сохранятся.`,
            () => api.unassignTemplate(i.id))}>Снять</button>
        </div>}
        {i.settings.map(s => <div key={s.id} className="ent-setting">
          <b>{s.device_name} · {s.setting_number === null ? 'По адресу регистра' : 'Опрос №' + s.setting_number}</b>
          <small className="mono">{s.device_eui ?? 'По имени устройства'}</small>
          <small>{s.setting_number !== null && `Регистров · ${s.register_count} · `}{s.word_order === 'low_first' ? 'младшее' : 'старшее'} слово первым</small>
          {editing && s.device_eui && s.setting_number !== null && <div className="ent-row">
            <button className="ent-link" onClick={() => edit({ kind: 'bind', instance: i, setting: s })}>Изменить опрос</button>
            <button className="ent-link ent-error" onClick={() => remove(
              `Отвязать опрос №${s.setting_number} устройства «${s.device_name}» от «${node.name}»?`,
              () => api.unbindSetting(s.device_eui!, s.setting_number!))}>Отвязать</button>
          </div>}
          {editing && !s.device_eui &&
            <small>Чтобы настроить этот опрос по DevEUI, добавьте его с тем же именем устройства и номером.</small>}
        </div>)}
        <div className="ent-row">
          {!i.settings.length && <small>Без привязки к устройству</small>}
          {editing && !i.settings.some(s => s.setting_number === null) &&
            <button className="ent-link" onClick={() => edit({ kind: 'bind', instance: i })}>+ Добавить опрос</button>}
        </div>
        <div className="ent-scroll"><table>
          <thead><tr><th>Точка</th><th>Адрес</th><th>Значение</th></tr></thead>
          <tbody>{template?.slots.map(slot => {
            const address = i.base_address + slot.modbus_offset
            const m = latest?.get(i.id + ':' + slot.slot_number)
            return <tr key={slot.slot_number}>
              <td><button className="ent-link" onClick={() => navigate('parameters', slot.parameter_id)}>
                {slot.parameter_name} {slot.parameter_version && 'v' + slot.parameter_version} ↗
              </button><small>{slot.parameter_code} · MQTT {slot.output_key}</small></td>
              <td className="mono">{hex(address)}{slot.raw_data_type === 'uint32' && '–' + hex(address + 1)}
                {slot.bit != null && ' · бит ' + slot.bit}</td>
              <td>{m ? <>
                <b>{slot.data_type === 'boolean' ? (m.value ? 'Да' : 'Нет') : fmtVal(m.value)} {m.unit}</b>
                <small>{new Date(m.time).toLocaleString('ru-RU')}</small>
              </> : !latest && !error ? '…' : <>— {slot.unit}</>}</td>
            </tr>
          })}</tbody>
        </table></div>
      </section>
    })}
  </div>
}
