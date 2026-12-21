import { useEffect, useState } from 'react'
import { api, PipelineStats } from '../api'

const STAGE_LABEL: Record<string, string> = {
  received: 'Получено кадров',
  decoded: 'Декодировано',
  rejected: 'Отклонено',
  pending: 'Промежуточных частей',
  ignored: 'Пропущено',
  duplicate: 'Дубликаты',
  scada_published: 'Ушло в SCADA',
  vertica_published: 'Ушло в Vertica',
}

const HEARTBEAT: [string, string][] = [
  ['worker', 'Обработчик'],
  ['scada', 'Отправка в SCADA'],
  ['vertica', 'Отправка в Vertica'],
]

export default function Pipeline() {
  const [stats, setStats] = useState<PipelineStats | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    const load = () =>
      api.pipeline().then(setStats).catch((e: Error) => setError(e.message))
    load()
    const t = setInterval(load, 4000)
    return () => clearInterval(t)
  }, [])

  if (error) return <div className="warn">Счётчики недоступны: {error}</div>
  if (!stats) return <p className="hint">Загрузка…</p>

  return (
    <div>
      <h2>Поток данных</h2>
      <p className="hint">
        СИ-23 → ChirpStack → обработчик → база измерений → SCADA и Vertica.
        Счётчики копятся с момента старта сервисов, обновление раз в 4 с.
      </p>

      <div className="cards">
        {Object.entries(STAGE_LABEL).map(([key, label]) => (
          <div className="card" key={key}>
            <div className="card-value">{(stats.counters[key] ?? 0).toLocaleString('ru-RU')}</div>
            <div className="card-label">{label}</div>
          </div>
        ))}
      </div>

      <h3>Состояние служб</h3>
      <table>
        <tbody>
          {HEARTBEAT.map(([stage, label]) => {
            const disabled = stats.enabled[stage] === false
            const age = stats.heartbeat[stage]
            const ok = age !== null && age !== undefined && age < 30
            return (
              <tr key={stage}>
                <td>{label}</td>
                <td>
                  {disabled ? <span className="badge">отключено</span> : <span className={ok ? 'badge ok' : 'badge bad'}>
                    {age === null || age === undefined ? 'нет сигнала' : `${age} с назад`}
                  </span>}
                </td>
              </tr>
            )
          })}
        </tbody>
      </table>

      <h3>Последние отклонения</h3>
      {stats.errors.length === 0 ? (
        <p className="hint">Пока пусто — всё декодируется.</p>
      ) : (
        <table>
          <thead>
            <tr>
              <th>Время</th>
              <th>Топик</th>
              <th>Причина</th>
            </tr>
          </thead>
          <tbody>
            {stats.errors.map((e, i) => (
              <tr key={i}>
                <td>{new Date(e.at * 1000).toLocaleTimeString('ru-RU', { hour12: false })}</td>
                <td className="mono">{e.topic}</td>
                <td>{e.reason}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  )
}
