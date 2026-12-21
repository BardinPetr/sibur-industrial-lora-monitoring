import { useEffect, useState } from 'react'
import { api, Device, Mutation, StructureInstance, StructureNode, StructureSetting, Template } from '../api'
import { checkAddress, childrenOf, levels, occupied, pathTo, rooms } from '../structureApi'
import { Field, hex, integer, Modal } from './CatalogShared'

export type Editor =
  | { kind: 'root' | 'create' | 'rename' | 'copy' | 'series' | 'roomDevice' }
  | { kind: 'assign'; instance?: StructureInstance }
  | { kind: 'bind'; instance: StructureInstance; setting?: StructureSetting }

type Props = {
  node?: StructureNode
  index: Map<number, StructureNode>
  templates: Map<number, Template>
  room?: StructureNode
  save: (task: () => Promise<Mutation & { id?: number }>) => void
}

export function StructureForm({ editor, node, index, room, templates, close, done }: Omit<Props, 'save'> & {
  editor: Editor
  close: () => void
  done: (message: string, id?: number) => void
}) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [dirty, setDirty] = useState(false)
  const titles = {
    root: 'Новое предприятие', create: node ? 'Добавить ' + levels[childrenOf[node.type][0]]?.toLowerCase() : 'Добавить объект',
    rename: node?.type === 'room' ? 'Переименовать помещение' : node?.type === 'cabinet' ? 'Переименовать шкаф' : 'Свойства объекта',
    copy: 'Копировать помещение', series: 'Добавить серию шкафов',
    roomDevice: 'Привязать СИ-23 к помещению',
    assign: editor.kind === 'assign' && editor.instance ? 'Изменить шаблон или адрес' : 'Назначить шаблон',
    bind: editor.kind === 'bind' && editor.setting ? 'Изменить опрос' : 'Добавить опрос',
  }
  const save: Props['save'] = async task => {
    setBusy(true)
    setError('')
    try {
      const result = await task()
      done(result.message, result.id)
    } catch (e) {
      setError((e as Error).message)
      setBusy(false)
    }
  }
  const props = { index, room, templates, save }
  return <Modal title={titles[editor.kind]} close={() => {
    if (!busy && (!dirty || window.confirm('Закрыть без сохранения изменений?'))) close()
  }}>
    <fieldset className="ent-form" disabled={busy} data-dirty={dirty}
      onChange={() => { setDirty(true); setError('') }}>
      {node && editor.kind !== 'root' && <p className="ent-path">{pathTo(node, index).map(p => p.name).join(' / ')}</p>}
      {error && <div role="alert" className="msg err">{error}</div>}
      {editor.kind === 'series' && node ? <Series {...props} node={node} /> :
        editor.kind === 'roomDevice' && node ? <RoomDevice {...props} node={node} /> :
        editor.kind === 'assign' && node ? <>
          {node.type === 'room' && <p className="hint">Общие датчики помещения</p>}
          <Assignment {...props} node={node} previous={editor.instance} />
        </> :
        editor.kind === 'bind' && node ? <Binding {...props} node={node} instance={editor.instance} setting={editor.setting} /> :
        <Location {...props} node={editor.kind === 'root' ? undefined : node} kind={editor.kind} />}
    </fieldset>
  </Modal>
}

function RoomDevice({ node, templates, save }: Props & { node: StructureNode }) {
  const rows = [node, ...node.children].flatMap(n => n.instances.map(i => ({
    label: n === node ? 'Общие датчики' : n.code, instance: i, width: templates.get(i.template_id)?.words ?? 0,
  }))).sort((a, b) => a.instance.base_address - b.instance.base_address)
  const previous = rows.flatMap(r => r.instance.settings)[0]
  const [devices, setDevices] = useState<Device[]>()
  const [error, setError] = useState('')
  const [eui, setEui] = useState(previous?.device_eui ?? '')
  const [order, setOrder] = useState(previous?.word_order ?? 'high_first')
  const [counts, setCounts] = useState<Record<number, number>>(() => Object.fromEntries(
    rows.map(({instance: i, width}) => [i.id, i.settings[0]?.register_count ?? width])))
  useEffect(() => { api.devices().then(setDevices).catch(e => setError(e.message)) }, [])
  if (error) return <div className="msg err">{error}</div>
  if (!devices) return <p>Загружаем устройства…</p>
  if (!devices.length) return <p>Сначала зарегистрируйте СИ-23 в разделе «Устройства».</p>
  return <>
    <Field label="Устройство СИ-23">
      <select value={eui} disabled={!!previous} onChange={e => setEui(e.target.value)}>
        <option value="">Выберите устройство</option>
        {devices.map(d => <option key={d.dev_eui} value={d.dev_eui}>{d.name} · {d.dev_eui}</option>)}
      </select>
    </Field>
    <p className="hint">Сверьте начальный регистр и число регистров каждого запроса с конфигуратором СИ-23. Пульт использует адрес из пакета Modbus RTU. Настройки устройства останутся прежними.</p>
    <div className="ent-scroll"><table>
      <thead><tr><th>Объект</th><th>Начальный регистр</th><th>Регистров</th></tr></thead>
      <tbody>{rows.map(({label, instance: i, width}) => <tr key={i.id}>
        <td>{label}</td><td>{i.base_address} · {hex(i.base_address)}</td>
        <td><input aria-label={`Регистров · ${label} · ${i.base_address}`} type="number" min={width} max={125}
          value={counts[i.id] || ''} disabled={!!i.settings.length}
          onChange={e => setCounts({...counts, [i.id]: Number(e.target.value)})} /></td>
      </tr>)}</tbody>
    </table></div>
    <Field label="Порядок слов uint32"><select value={order} disabled={!!previous} onChange={e => setOrder(e.target.value)}>
      <option value="high_first">Старшее первым</option><option value="low_first">Младшее первым</option>
    </select></Field>
    <button className="btn" disabled={!devices.some(d => d.dev_eui === eui)}
      onClick={() => save(() => api.bindRoom(node.id, eui, counts, order))}>Привязать карту</button>
  </>
}

function Location({ index, node, save, kind }: Props & { kind: string }) {
  const copy = kind === 'copy'
  const edit = kind === 'rename'
  const options = node ? childrenOf[node.type] : ['enterprise']
  const parents = copy ? [...index.values()].filter(n => childrenOf[n.type].includes('room')) : []
  const type = options[0]
  const [parent, setParent] = useState(parents.find(n => n.id === node?.parent_id)?.id ?? parents[0]?.id ?? 0)
  const [name, setName] = useState(edit ? node!.name : copy ? node!.name + ' — копия' : '')
  const [code, setCode] = useState('')
  const parentId = copy ? parent : edit ? node!.parent_id : node?.id ?? null
  const duplicate = !edit && [...index.values()].some(n => n.parent_id === parentId
    && n.code.toLowerCase() === code.trim().toLowerCase())
  const canSave = !!name.trim() && (edit || !!code.trim()) && !duplicate && (!edit || name.trim() !== node?.name) && (!copy || !!parent)
  const submit = () => save(async () => {
    if (edit) {
      await api.renameLocation(node!.id, name.trim())
      return { ok: true, message: 'Название изменено' }
    }
    if (copy) return rooms.copy(node!.id, parent, name.trim(), code.trim())
    const created = await api.addLocation(parentId, code.trim(), name.trim(), type)
    return { ok: true, message: `Создан объект «${created.name}»`, id: created.id }
  })
  return <form onSubmit={e => { e.preventDefault(); if (canSave) submit() }}>
    {copy && <Field label="Куда скопировать"><select value={parent} onChange={e => setParent(+e.target.value)}>
      {!parents.length && <option value={0}>Нет доступных разделов</option>}
      {parents.map(n => <option key={n.id} value={n.id}>{pathTo(n, index).map(p => p.name).join(' / ')}</option>)}
    </select></Field>}
    <Field label="Название">
      <input value={name} onChange={e => setName(e.target.value)} maxLength={255} required autoFocus={!copy} />
    </Field>
    {edit ? <div className="hint">Код в теге — <span className="mono">{node!.code}</span></div> :
      <Field label="Код в теге">
        <input value={code} onChange={e => setCode(e.target.value)} maxLength={80} required
          pattern="[A-Za-z0-9_\-]+" title="Латинские буквы, цифры, дефис или подчёркивание" />
        <small>Латинские буквы, цифры, дефис или _. После создания код не меняется.</small>
      </Field>}
    {duplicate && <p className="msg err">В этом разделе уже есть объект с таким кодом.</p>}
    {copy && <div className="hint">Скопируются шкафы ({node!.children.length}), их коды, адреса и шаблоны.
      Привязки к устройствам и показания останутся в исходном помещении.</div>}
    <button className="btn" disabled={!canSave}>
      {copy ? 'Копировать без опросов' : edit ? 'Сохранить название' : type === 'cabinet' ? 'Создать шкаф' : 'Создать'}
    </button>
  </form>
}

function TemplateSelect({ templates, selected, select }: {
  templates: Map<number, Template>; selected: number; select: (id: number) => void
}) {
  const options = [...templates.values()].sort((a, b) =>
    Number(a.code.startsWith('map_')) - Number(b.code.startsWith('map_')) ||
    a.name.localeCompare(b.name, 'ru', { numeric: true }) || b.version - a.version)
  return options.length ? <Field label="Шаблон и версия">
    <select value={selected} onChange={e => select(+e.target.value)}>
      <option value={0}>Выберите шаблон</option>
      {options.map(t => <option key={t.id} value={t.id}>{t.name} · v{t.version} · {t.words} рег.
        {!t.code.startsWith('map_') && ' · ' + t.code}</option>)}
    </select>
  </Field> : <p className="hint">В разделе «Шаблоны» создайте раскладку регистров.</p>
}

type TargetProps = Props & { node: StructureNode }
function Series({ node, templates, save }: TargetProps) {
  const [id, select] = useState(0)
  const [prefix, setPrefix] = useState('CC')
  const [number, setNumber] = useState('01')
  const [count, setCount] = useState('1')
  const [base, setBase] = useState('0x0100')
  const [step, setStep] = useState('0x10')
  const [overrides, setOverrides] = useState<Record<number, string>>({})
  const template = templates.get(id)
  const first = integer(number)
  const total = integer(count)
  const width = template?.words ?? 0
  const valid = /^[A-Za-z0-9_-]+$/.test(prefix.trim()) && /^\d{1,6}$/.test(number) && /^\d+$/.test(count) && total >= 1 && total <= 256
    && integer(step) >= 1 && integer(step) <= 65535 && integer(base) <= 65535
  const ranges = occupied([node, ...node.children], templates)
  const names = new Set(node.children.map(n => n.code.toLowerCase()))
  const rows = Array.from({ length: valid && template ? total : 0 }, (_, i) => {
    const name = prefix.trim() + String(first + i).padStart(number.length, '0')
    const standard = integer(base) + i * integer(step)
    const start = overrides[i] === undefined ? standard : integer(overrides[i])
    const error = names.has(name.toLowerCase()) ? 'Шкаф уже есть' : checkAddress(start, width, ranges)
    ranges.push({ name, start, end: start + width })
    return { name, standard, start, error }
  })
  const apply = () => save(() => rooms.createSeries(node.id, id, rows.map(r => ({ name: r.name, base_address: r.start }))))
  return <>
    <TemplateSelect templates={templates} selected={id} select={select} />
    <div className="ent-fields">
      <Field label="Префикс"><input value={prefix} onChange={e => setPrefix(e.target.value)} maxLength={40} /></Field>
      <Field label="Первый номер"><input value={number} onChange={e => setNumber(e.target.value)} /></Field>
      <Field label="Количество"><input value={count} onChange={e => setCount(e.target.value)} /></Field>
      <Field label="Начальный адрес"><input value={base} onChange={e => setBase(e.target.value)} /></Field>
      <Field label="Шаг в регистрах"><input value={step} onChange={e => setStep(e.target.value)} /></Field>
    </div>
    {!valid ? <p className="msg err">Проверьте префикс, номер, количество (1–256), адрес и положительный шаг.</p> :
      !!rows.length && <>
        <div className="hint">Сверьте адреса. Для исключения введите другой адрес в строке шкафа.</div>
        <div className="ent-scroll"><table>
          <thead><tr><th>Шкаф</th><th>Начало</th><th>Конец</th><th>Проверка</th></tr></thead>
          <tbody>{rows.map((r, i) => <tr key={i}>
            <td>{r.name}</td>
            <td><input aria-label={`Адрес ${r.name}`} className="mono" value={overrides[i] ?? hex(r.standard)}
              onChange={e => setOverrides({ ...overrides, [i]: e.target.value })} />
              {overrides[i] !== undefined && <button className="ent-link" onClick={() => {
                const reset = { ...overrides }
                delete reset[i]
                setOverrides(reset)
              }}>Вернуть {hex(r.standard)}</button>}</td>
            <td className="mono">{hex(r.start + width - 1)}</td>
            <td>{r.error ? <span className="ent-error">{r.error}</span> : 'Свободно'}</td>
          </tr>)}</tbody>
        </table></div>
        <p className="hint">Шкафы получат шаблон «{template?.name}» v{template?.version}. Опросы назначаются отдельно.</p>
      </>}
    <button className="btn" disabled={!rows.length || rows.some(r => r.error)} onClick={apply}>
      Создать шкафы{rows.length ? ' · ' + rows.length : ''}
    </button>
  </>
}

function Assignment({ node, room, templates, previous, save }: TargetProps & { previous?: StructureInstance }) {
  const [id, select] = useState(previous?.template_id ?? 0)
  const [base, setBase] = useState(hex(previous?.base_address ?? 0))
  const template = templates.get(id)
  const start = integer(base)
  const ranges = occupied(room ? [room, ...room.children] : [node], templates, previous?.id)
  const settings = previous?.settings ?? []
  const words = Math.max(template?.words ?? 0, ...settings.map(s => s.register_count))
  const keys = new Set(node.instances.filter(i => i.id !== previous?.id)
    .flatMap(i => templates.get(i.template_id)?.slots.map(s => s.output_key) ?? []))
  const duplicate = template?.slots.find(s => keys.has(s.output_key))
  const error = template && (checkAddress(start, words, ranges) ||
    (duplicate && `Ключ ${duplicate.output_key} уже есть в этом объекте`) ||
    (settings.some(s => s.register_count < template.words) && 'Новый шаблон не помещается в действующий опрос'))
  const apply = () => save(async () => {
    if (previous) return rooms.replace(previous, id, start)
    await api.assignTemplate(node.id, id, start)
    return { ok: true, message: `Шаблон «${template?.name}» назначен на «${node.name}»` }
  })
  return <>
    <TemplateSelect templates={templates} selected={id} select={select} />
    <Field label="Начальный адрес Modbus">
      <input className="mono" value={base} onChange={e => setBase(e.target.value)} />
    </Field>
    {error ? <div className="msg err">{error}</div> : template &&
      <div className="ent-preview"><b>{template.name} · v{template.version}</b> · {template.slots.length} точек
        <span className="mono">{hex(start)} – {hex(start + words - 1)}</span>
        <div className="hint">{template.slots.map(s => s.parameter_name).join(', ')}</div>
      </div>}
    {previous && <div className="hint">Будет заменён блок «{previous.template_name}» с базы {hex(previous.base_address)}.
      {settings.length > 0 && ' На новую раскладку сразу перейдут опросы ' +
        settings.map(s => s.device_name + (s.setting_number === null ? '' : ' №' + s.setting_number)).join(', ') + '.'} История сохранится.</div>}
    <button className="btn" disabled={!template || !!error || (previous?.template_id === id && previous.base_address === start)}
      onClick={apply}>{previous ? 'Сохранить назначение' : 'Назначить шаблон'}</button>
  </>
}

function Binding({ node, room, templates, instance, setting, index, save }: TargetProps & {
  instance: StructureInstance; setting?: StructureSetting
}) {
  const [devices, setDevices] = useState<Device[]>()
  const [error, setError] = useState('')
  const [choice, setChoice] = useState(setting ? 'manual' : '')
  const [manualEui, setEui] = useState(setting?.device_eui ?? '')
  const [manualName, setName] = useState(setting?.device_name ?? '')
  const [number, setNumber] = useState(setting?.setting_number?.toString() ?? '')
  const [order, setOrder] = useState(setting?.word_order ?? 'high_first')
  const template = templates.get(instance.template_id)
  const width = template?.words ?? 0
  const [length, setLength] = useState(String(setting?.register_count ?? width))
  const [confirmed, setConfirmed] = useState<number>()
  useEffect(() => {
    if (setting) return
    let cancelled = false
    api.devices().then(rows => {
      if (cancelled) return
      setDevices(rows)
      if (!rows.length) setChoice('manual')
    }).catch((e: Error) => {
      if (cancelled) return
      setError(e.message)
      setChoice('manual')
    })
    return () => { cancelled = true }
  }, [setting])

  const device = devices?.find(d => d.dev_eui === choice)
  const eui = (device?.dev_eui ?? manualEui).replace(/[\s:-]/g, '').toLowerCase()
  const name = device?.name ?? manualName.trim()
  const count = integer(length)
  const num = integer(number)
  const ranges = occupied(room ? [room, ...room.children] : [node], templates, instance.id)
  const conflict = count < width || count > 125 ? `Опрос должен содержать от ${width} до 125 регистров` :
    checkAddress(instance.base_address, count, ranges)
  const bindings = [...index.values()].flatMap(n => n.instances.flatMap(i =>
    i.settings.filter(s => s.setting_number === num).map(s => ({ n, i, s }))))
  const previous = bindings.find(b => b.s.device_eui === eui) ??
    bindings.find(b => !b.s.device_eui && b.s.device_name === name)
  const replace = previous && !setting
  const ready = name && choice && /^[a-f0-9]{16}$/.test(eui) && /^\d+$/.test(number) && num <= 255 &&
    !conflict && !!width && (!replace || confirmed === previous.s.id)
  const submit = () => save(() => api.bindSetting(eui, name, num, instance.id, order, count,
    setting?.id ?? (previous?.s.device_eui ? previous.s.id : null)))
  return <>
    <div className="ent-preview">
      <b>{instance.template_name} · v{template?.version}</b>
      <span className="mono">{hex(instance.base_address)} – {hex(instance.base_address + count - 1)}</span>
    </div>
    {!setting && <Field label="Устройство ChirpStack">
      <select value={choice} onChange={e => setChoice(e.target.value)}>
        <option value="">{devices ? 'Выберите устройство' : 'Загружаем устройства…'}</option>
        {devices?.map(d => <option key={d.dev_eui} value={d.dev_eui}>{d.name} · {d.dev_eui}</option>)}
        <option value="manual">Ввести DevEUI вручную</option>
      </select>
    </Field>}
    {error && <div className="hint">Список устройств недоступен. {error}</div>}
    {choice === 'manual' && <div className="ent-fields">
      <Field label="DevEUI"><input className="mono" readOnly={!!setting} value={manualEui}
        onChange={e => setEui(e.target.value)} placeholder="16 hex-символов" /></Field>
      <Field label="Название устройства"><input readOnly={!!setting} value={manualName}
        onChange={e => setName(e.target.value)} /></Field>
    </div>}
    <div className="ent-fields">
      <Field label="Номер настройки (0–255)"><input value={number} readOnly={!!setting}
        onChange={e => setNumber(e.target.value)} inputMode="numeric" /></Field>
      <Field label="Регистров в опросе"><input value={length} onChange={e => setLength(e.target.value)} /></Field>
      <Field label="Порядок слов uint32"><select value={order} onChange={e => setOrder(e.target.value)}>
        <option value="high_first">Старшее первым</option>
        <option value="low_first">Младшее первым</option>
      </select></Field>
    </div>
    {conflict && <div className="msg err">{conflict}</div>}
    {replace && <label className="ent-alert">
      <input type="checkbox" checked={confirmed === previous.s.id}
        onChange={e => setConfirmed(e.target.checked ? previous.s.id : undefined)} />
      {previous.s.device_eui ? 'Заменить действующий опрос' : 'Перекрыть назначение по имени устройства привязкой DevEUI для опроса'} №{num} для «{pathTo(previous.n, index).map(p => p.name).join(' / ')}»
      ({previous.i.template_name}, {hex(previous.i.base_address)}) на этот
    </label>}
    <div className="hint">Сверьте номер, адрес и длину с настройками устройства.
      Сохранение изменит разбор входящих данных в пульте. Само устройство сохранит свои настройки.</div>
    <button className="btn" disabled={!ready} onClick={submit}>
      {setting ? 'Сохранить опрос' : replace ? 'Заменить опрос' : 'Привязать опрос'}
    </button>
  </>
}
