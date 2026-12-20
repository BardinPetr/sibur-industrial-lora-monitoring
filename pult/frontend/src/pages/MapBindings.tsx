import type { MapPreview } from '../api'

type Props = {
  plan: MapPreview
  change: (plan: MapPreview) => void
  cancel: () => void
  save: () => void
  busy: boolean
}

export default function MapBindings({ plan, change, save, cancel, busy }: Props) {
  const ready = plan.settings.every(s => s.location_id &&
    s.fields.every(f => f.position.trim() && f.key.trim() && (!f.unit || f.unit_code.trim())))
  const update = (index: number, patch: Partial<MapPreview['settings'][number]>) =>
    change({ ...plan, settings: plan.settings.map((s, i) => i === index ? { ...s, ...patch } : s) })

  if (!plan.locations.length) return <p className="warn">
    Во вкладке «Структура» создайте предприятие, производство, титул, помещение и при необходимости шкаф. Затем откройте карту снова.
  </p>
  return <section className="bindings">
    <p>Выберите место каждого опроса. Для температуры пример позиции — <b>Temp</b>, ключа MQTT — <b>temperature</b>.</p>
    {plan.settings.map((setting, i) => {
      const location = plan.locations.find(l => l.id === setting.location_id)
      return <fieldset key={setting.number} disabled={busy}>
        <legend>Опрос №{setting.number} · с регистра {setting.start} · слов {setting.count}</legend>
        <div className="form">
          <div className="field">
            <label htmlFor={'loc-' + i}>Помещение или шкаф</label>
            <select id={'loc-' + i} value={setting.location_id ?? ''}
              onChange={e => update(i, { location_id: Number(e.target.value) || null })}>
              <option value="">Выберите объект</option>
              {plan.locations.map(l => <option key={l.id} value={l.id}>{l.path}</option>)}
            </select>
          </div>
          {location && <div>Тема MQTT · <code>{location.topic}</code></div>}
        </div>
        <div className="scroll">
          <table>
            <thead><tr><th>Регистр / бит</th><th>Позиция</th><th>Ключ MQTT</th><th>Ед.</th><th>Тег и путь в сообщении</th></tr></thead>
            <tbody>{setting.fields.map((field, j) => {
              const set = (key: 'position' | 'key' | 'unit_code', value: string) => update(i, {
                fields: setting.fields.map((f, index) => j === index ? { ...f, [key]: value } : f),
              })
              return <tr key={j}>
                <td>{field.address}{field.bit !== null && ' / ' + field.bit} · {field.label} {field.unit}</td>
                <td><input aria-label={'Позиция ' + field.label} maxLength={80}
                  value={field.position} onChange={e => set('position', e.target.value)} /></td>
                <td><input aria-label={'Ключ MQTT ' + field.label} maxLength={80}
                  value={field.key} onChange={e => set('key', e.target.value)} /></td>
                <td>{field.bit === null ? <input aria-label={'Единица ' + field.label} maxLength={80}
                  style={{width: 76}} value={field.unit_code} onChange={e => set('unit_code', e.target.value)} /> : '—'}</td>
                <td className="mono">{location && field.position ? location.path + '.' + field.position : '—'}
                  <div className="hint">{field.key && '$.object.' + field.key}</div></td>
              </tr>
            })}</tbody>
          </table>
        </div>
      </fieldset>
    })}
    {plan.revision.length > 0 && <p className="warn">Проверьте все опросы. Сохранённые позиции подставлены по адресу и биту. Опросы, которых нет в карте, будут отключены.</p>}
    <button className="btn" disabled={busy || !ready} onClick={save}>Применить карту</button>
    <button className="tab" disabled={busy} onClick={cancel}>Отмена</button>
  </section>
}
