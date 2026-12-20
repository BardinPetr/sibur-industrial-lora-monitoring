import { useEffect, useState } from 'react'
import { api, Health } from './api'
import Gateways from './pages/Gateways'
import Devices from './pages/Devices'
import Data from './pages/Data'
import MapReview from './pages/MapReview'
import Pipeline from './pages/Pipeline'
import Structure from './pages/Structure'
import Templates from './pages/Templates'
import Parameters from './pages/Parameters'

type Tab = 'pipeline' | 'import' | 'structure' | 'templates' | 'parameters' | 'gateways' | 'devices' | 'data'
const TABS: [Tab, string][] = [
  ['structure', 'Предприятие'],
  ['templates', 'Шаблоны'],
  ['parameters', 'Параметры'],
  ['import', 'Импорт'],
  ['gateways', 'Шлюзы'],
  ['devices', 'Устройства'],
  ['data', 'Диагностика'],
  ['pipeline', 'Поток данных'],
]

export default function App() {
  const [initial] = useState(() => {
    const params = new URLSearchParams(location.search)
    const tab = TABS.find(([key]) => params.get('tab') === key)?.[0] ?? 'structure'
    const id = Number(params.get('id'))
    return { tab, id: Number.isSafeInteger(id) && id > 0 ? id : undefined }
  })
  const [tab, setTab] = useState<Tab>(initial.tab)
  const [focusId, setFocus] = useState<number | undefined>(initial.id)
  const navigate = (next: Tab, id?: number) => {
    if (document.querySelector('[data-dirty="true"]') &&
        !confirm('Есть несохранённые изменения. Закрыть редактор и потерять их?')) return
    const url = new URL(location.href)
    url.searchParams.set('tab', next)
    if (id) url.searchParams.set('id', String(id))
    else url.searchParams.delete('id')
    history.replaceState(null, '', url)
    setTab(next)
    setFocus(id)
    window.scrollTo(0, 0)
  }
  useEffect(() => {
    const protect = (e: BeforeUnloadEvent) => {
      if (document.querySelector('[data-dirty="true"]')) {
        e.preventDefault()
        e.returnValue = true
      }
    }
    window.addEventListener('beforeunload', protect)
    return () => window.removeEventListener('beforeunload', protect)
  }, [])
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
        <h1><svg aria-hidden="true" width="25" height="25" viewBox="0 0 24 24" fill="currentColor">
          <path d="M1 6 12 0l11 6-11 6zM1 8l10 5.5V24L1 18.5zM13 13.5 23 8v4.3L13 18zm0 6.7 10-5.7v4L13 24z" />
        </svg>Пульт</h1>
        <nav>
          {TABS.map(([id, label]) => (
            <button key={id} className={tab === id ? 'tab active' : 'tab'} aria-current={tab === id ? "page" : undefined} onClick={() => navigate(id)}>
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
          <b>data/secrets/api_token.txt</b>. Пульт подхватит его сам через 5 секунд.
        </div>
      )}

      {tab === 'structure' && <Structure focusId={focusId} navigate={navigate} />}
      {tab === 'templates' && <Templates focusId={focusId} navigate={navigate} />}
      {tab === 'parameters' && <Parameters focusId={focusId} navigate={navigate} />}
      {tab === 'import' && <MapReview focusId={focusId} navigate={navigate} />}
      {tab === 'gateways' && <Gateways />}
      {tab === 'devices' && <Devices />}
      {tab === 'pipeline' && <Pipeline />}
      {tab === 'data' && <Data focusId={focusId} navigate={navigate} />}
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
