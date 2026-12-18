import { Fragment, useCallback, useEffect, useState } from 'react'
import { api, StructureNode, Template } from '../api'

const TYPE_LABELS: Record<string, string> = {
  enterprise: 'предприятие',
  plant: 'завод/станция',
  workshop: 'цех',
  room: 'помещение',
  cabinet: 'шкаф',
}

export default function Structure() {
  const [tree, setTree] = useState<StructureNode[]>([])
  const [templates, setTemplates] = useState<Template[]>([])
  const [selected, setSelected] = useState<StructureNode | null>(null)
  const [msg, setMsg] = useState('')
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)

  const [childCode, setChildCode] = useState('')
  const [childName, setChildName] = useState('')
  const [childType, setChildType] = useState('cabinet')
  const [rootCode, setRootCode] = useState('')
  const [rootName, setRootName] = useState('')
  const [rootType, setRootType] = useState('enterprise')
  const [renameValue, setRenameValue] = useState('')
  const [assignTemplate, setAssignTemplate] = useState<number | null>(null)
  const [assignBase, setAssignBase] = useState('0x0000')
  const [bindEui, setBindEui] = useState('')
  const [bindSetting, setBindSetting] = useState('0')
  const [bindInstance, setBindInstance] = useState<number | null>(null)

  const load = useCallback(() => {
    api.structure().then((nodes) => {
      setTree(nodes)
      setSelected((prev) => (prev ? findNode(nodes, prev.id) : prev))
    }).catch((e: Error) => setErr(e.message))
    api.templates().then(setTemplates).catch(() => setTemplates([]))
  }, [])

  useEffect(load, [load])
  useEffect(() => { setRenameValue(selected?.name ?? '') }, [selected])

  const run = async (action: () => Promise<string | void>) => {
    setMsg(''); setErr(''); setBusy(true)
    try {
      const text = await action()
      if (text) setMsg(text)
      load()
    } catch (e: any) {
      setErr(e.message)
    } finally {
      setBusy(false)
    }
  }

  const hexOrInt = (value: string) => {
    const trimmed = value.trim()
    return trimmed.toLowerCase().startsWith('0x')
      ? parseInt(trimmed.slice(2), 16) || 0
      : parseInt(trimmed, 10) || 0
  }

  const addChild = (parent: StructureNode | null) =>
    run(async () => {
      const created = await api.addLocation(
        parent?.id ?? null,
        parent ? childCode : rootCode,
        parent ? childName : rootName,
        parent ? childType : rootType,
      )
      setSelected(created)
      setChildCode(''); setChildName(''); setRootCode(''); setRootName('')
      return `Объект ${created.code} создан`
    })

  const rename = () =>
    run(async () => {
      if (!selected) return
      const updated = await api.renameLocation(selected.id, renameValue.trim())
      setSelected(updated)
      return `Переименовано в «${updated.name}»`
    })

  const remove = () =>
    run(async () => {
      if (!selected) return
      if (!window.confirm(`Удалить объект ${selected.code}? (только пустой)`)) return
      const r = await api.delLocation(selected.id)
      setSelected(null)
      return r.message
    })

  const assign = () =>
    run(async () => {
      if (!selected || assignTemplate === null) return
      const r = await api.assignTemplate(selected.id, assignTemplate, hexOrInt(assignBase))
      setSelected(findNode(tree, selected.id))
      return r.message
    })

  const unassign = (instanceId: number) =>
    run(async () => {
      const r = await api.unassignTemplate(instanceId)
      if (selected) setSelected(findNode(tree, selected.id))
      return r.message
    })

  const bind = (instanceId: number) =>
    run(async () => {
      const device = window.prompt('Имя устройства (например, СИ-23 склад):')
      if (device === null) return
      const r = await api.bindSetting(bindEui.trim(), device, parseInt(bindSetting, 10) || 0, instanceId)
      if (selected) setSelected(findNode(tree, selected.id))
      return r.message
    })

  const unbind = (devEui: string, setting: number) =>
    run(async () => {
      const r = await api.unbindSetting(devEui, setting)
      if (selected) setSelected(findNode(tree, selected.id))
      return r.message
    })

  const offsetX = (raw: number) => `0x${raw.toString(16).toUpperCase().padStart(4, '0')}`

  return (
    <div className="data-grid">
      <div>
        <div className="card">
          <h2>Дерево предприятия</h2>
          {tree.map((node) => (
            <TreeNodeView
              key={node.id} node={node} depth={0} selected={selected}
              onSelect={(n) => { setSelected(n); setMsg(''); setErr('') }}
            />
          ))}
          {!tree.length && <div className="hint">Структура пуста — создай корневой объект справа.</div>}
        </div>

        <div className="card">
          <h2>Корневой объект (без родителя)</h2>
          <div className="form">
            <div className="field">
              <label>Код</label>
              <input value={rootCode} onChange={(e) => setRootCode(e.target.value)} placeholder="AGHK" />
            </div>
            <div className="field">
              <label>Название</label>
              <input value={rootName} onChange={(e) => setRootName(e.target.value)} placeholder="АГХК" />
            </div>
            <div className="field">
              <label>Тип</label>
              <select value={rootType} onChange={(e) => setRootType(e.target.value)}>
                {Object.entries(TYPE_LABELS).map(([value, label]) => (
                  <option key={value} value={value}>{label}</option>
                ))}
              </select>
            </div>
            <button className="btn" disabled={busy || !rootCode.trim() || !rootName.trim()} onClick={() => addChild(null)}>
              Создать корень
            </button>
          </div>
        </div>
      </div>

      <div>
        {msg && <div className="msg ok">{msg}</div>}
        {err && <div className="msg err">{err}</div>}

        {!selected && <div className="card"><h2>Выбери объект в дереве</h2></div>}

        {selected && (
          <>
            <div className="card">
              <h2>
                {selected.code} · {TYPE_LABELS[selected.type] ?? selected.type}
              </h2>
              <div className="form">
                <div className="field">
                  <label>Название</label>
                  <input value={renameValue} onChange={(e) => setRenameValue(e.target.value)} />
                </div>
                <button className="btn" disabled={busy} onClick={rename}>Переименовать</button>
                <button className="btn danger" disabled={busy} onClick={remove}>Удалить</button>
              </div>

              <h2 style={{ marginTop: 14 }}>Назначенные шаблоны</h2>
              <table>
                <thead>
                  <tr><th>шаблон</th><th>база</th><th>уст-ва</th><th></th></tr>
                </thead>
                <tbody>
                  {selected.instances.map((inst) => (
                    <Fragment key={inst.id}>
                      <tr>
                        <td className="mono">{inst.template_code}</td>
                        <td className="mono">{offsetX(inst.base_address)}</td>
                        <td>{inst.settings.length}</td>
                        <td><button className="btn danger" onClick={() => unassign(inst.id)}>Снять</button></td>
                      </tr>
                      {inst.settings.map((st) => (
                        <tr key={st.id}>
                          <td colSpan={2} style={{ paddingLeft: 24 }}>
                            ⤷ {st.device_name} <span className="mono">{st.device_eui}</span> · setting {st.setting_number}
                          </td>
                          <td colSpan={2}>
                            <button className="btn danger" onClick={() => unbind(st.device_eui ?? '', st.setting_number)}>
                              Отвязать
                            </button>
                          </td>
                        </tr>
                      ))}
                    </Fragment>
                  ))}
                  {!selected.instances.length && <tr><td>Назначений нет.</td></tr>}
                </tbody>
              </table>

              <h2 style={{ marginTop: 14 }}>Назначить шаблон на этот объект</h2>
              <div className="form">
                <div className="field">
                  <label>Шаблон</label>
                  <select value={assignTemplate ?? ''} onChange={(e) => setAssignTemplate(Number(e.target.value) || null)}>
                    <option value="">— выбери —</option>
                    {templates.map((t) => (
                      <option key={t.id} value={t.id}>{t.code} ({t.slots.length} слотов, {t.words} слов)</option>
                    ))}
                  </select>
                </div>
                <div className="field">
                  <label>Базовый адрес</label>
                  <input value={assignBase} onChange={(e) => setAssignBase(e.target.value)} placeholder="0x0100" />
                </div>
                <button className="btn" disabled={busy || assignTemplate === null} onClick={assign}>
                  Назначить
                </button>
              </div>
              {selected.instances.length > 0 && (
                <>
                  <h2 style={{ marginTop: 14 }}>Привязать устройство к назначению</h2>
                  <div className="form">
                    <div className="field">
                      <label>Назначение</label>
                      <select value={bindInstance ?? ''} onChange={(e) => setBindInstance(Number(e.target.value) || null)}>
                        <option value="">— выбери —</option>
                        {selected.instances.map((inst) => (
                          <option key={inst.id} value={inst.id}>
                            {inst.template_code} @ {offsetX(inst.base_address)}
                          </option>
                        ))}
                      </select>
                    </div>
                    <div className="field">
                      <label>DevEUI</label>
                      <input value={bindEui} onChange={(e) => setBindEui(e.target.value)} placeholder="0011223344556601" />
                    </div>
                    <div className="field">
                      <label>Setting (0-255)</label>
                      <input value={bindSetting} onChange={(e) => setBindSetting(e.target.value)} />
                    </div>
                    <button
                      className="btn"
                      disabled={busy || bindInstance === null || !bindEui.trim()}
                      onClick={() => bindInstance !== null && bind(bindInstance)}
                    >
                      Привязать
                    </button>
                  </div>
                  <div className="hint">
                    После привязки устройство начнёт декодироваться по шаблону этого объекта — данные появятся на вкладке «Данные».
                  </div>
                </>
              )}
            </div>

            <div className="card">
              <h2>Добавить дочерний объект</h2>
              <div className="form">
                <div className="field">
                  <label>Код</label>
                  <input value={childCode} onChange={(e) => setChildCode(e.target.value)} placeholder="CC15" />
                </div>
                <div className="field">
                  <label>Название</label>
                  <input value={childName} onChange={(e) => setChildName(e.target.value)} placeholder="Шкаф управления" />
                </div>
                <div className="field">
                  <label>Тип</label>
                  <select value={childType} onChange={(e) => setChildType(e.target.value)}>
                    {Object.entries(TYPE_LABELS).map(([value, label]) => (
                      <option key={value} value={value}>{label}</option>
                    ))}
                  </select>
                </div>
                <button className="btn" disabled={busy || !childCode.trim() || !childName.trim()} onClick={() => addChild(selected)}>
                  Добавить внутрь {selected.code}
                </button>
              </div>
            </div>
          </>
        )}
      </div>
    </div>
  )
}

function findNode(nodes: StructureNode[], id: number): StructureNode | null {
  for (const node of nodes) {
    if (node.id === id) return node
    const found = findNode(node.children, id)
    if (found) return found
  }
  return null
}

function TreeNodeView({ node, depth, selected, onSelect }: {
  node: StructureNode
  depth: number
  selected: StructureNode | null
  onSelect: (node: StructureNode) => void
}) {
  return (
    <Fragment key={node.id}>
      <div
        onClick={() => onSelect(node)}
        className={selected?.id === node.id ? 'msg ok' : ''}
        style={{
          padding: '6px 10px 6px ' + (10 + depth * 22) + 'px',
          cursor: 'pointer',
          borderRadius: 6,
          fontSize: 14,
          border: selected?.id === node.id ? '1px solid #1a73e8' : '1px solid transparent',
          background: selected?.id === node.id ? '#e8f1fd' : 'transparent',
        }}
      >
        <b>{node.code}</b> — {node.name} <span className="hint">({TYPE_LABELS[node.type] ?? node.type})</span>
        {node.instances.length > 0 && <span className="hint"> · шаблонов: {node.instances.length}</span>}
      </div>
      {node.children.map((child) => (
        <TreeNodeView key={child.id} node={child} depth={depth + 1} selected={selected} onSelect={onSelect} />
      ))
      }
    </Fragment>
  )
}
