import { useEffect, useState } from 'react'
import { api, Health } from './api'
import Gateways from './pages/Gateways'
import Devices from './pages/Devices'
import Data from './pages/Data'
import Structure from './pages/Structure'
import Templates from './pages/Templates'
import Parameters from './pages/Parameters'
import Pipeline from './pages/Pipeline'

type Tab = 'structure' | 'templates' | 'parameters' | 'pipeline' | 'gateways' | 'devices' | 'data'
const TABS: [Tab, string][] = [
  ['structure', 'Структура'],
  ['templates', 'Шаблоны'],
  ['parameters', 'Параметры'],
  ['pipeline', 'Поток данных'],
  ['gateways', 'Шлюзы'],
  ['devices', 'Устройства'],
  ['data', 'Данные'],
]

export default function App() {
  const [tab, setTab] = useState<Tab>('structure')
  const [health, setHealth] = useState<Health | null>(null)

  useEffect(() => {
    const load = () => api.health().then(setHealth).catch(() => setHealth(null))
    load()
    const t = setInterval(load, 5000)
    return () => clearInterval(t)
  }, [])

  return (
    <div className="app">
      <header>
        <h1>Пульт ChirpStack</h1>
        <nav>
          {TABS.map(([id, label]) => (
            <button key={id} className={tab === id ? 'tab active' : 'tab'} onClick={() => setTab(id)}>
              {label}
            </button>
          ))}
        </nav>
        <div className="health">
          <Badge ok={!!health?.chirpstack} label="ChirpStack" title={health?.chirpstack_error} />
          <Badge ok={!!health?.db} label="БД" title={health?.db_error} />
          <Badge ok={health?.mqtt === 'подключён'} label="MQTT" title={health?.mqtt} />
        </div>
      </header>

      {health && !health.token && (
        <div className="warn">
          Нет API-ключа ChirpStack. Открой <b>http://localhost:8080</b> (admin/admin) → <b>Network Server → API
          Keys → Add API key</b>, поставь галку <b>Is admin</b>, скопируй ключ и вставь одной строкой в файл{' '}
          <b>emulator/research/api_token.txt</b>. Пульт подхватит его сам через 5 секунд.
        </div>
      )}

      {tab === 'structure' && <Structure />}
      {tab === 'templates' && <Templates />}
      {tab === 'parameters' && <Parameters />}
      {tab === 'pipeline' && <Pipeline />}
      {tab === 'gateways' && <Gateways />}
      {tab === 'devices' && <Devices />}
      {tab === 'data' && <Data />}
    </div>
  )
}

function Badge({ ok, label, title }: { ok: boolean; label: string; title?: string }) {
  return (
    <span className={ok ? 'badge ok' : 'badge bad'} title={title}>
      {label}
    </span>
  )
}
