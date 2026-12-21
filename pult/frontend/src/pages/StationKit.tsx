import { useEffect, useState } from 'react'
import { api, KitOptions } from '../api'

const labels: Record<string, string> = {
  armv7: 'ARMv7', armv6: 'ARMv6', arm64: 'ARM 64', amd64: 'Intel / AMD 64',
}

export default function StationKit({ id, sim, close }: { id: string; sim: boolean; close: () => void }) {
  const [config, setConfig] = useState<KitOptions>()
  const [arch, setArch] = useState(sim ? 'amd64' : '')
  const [file, setFile] = useState('')
  const [room, setRoom] = useState<string | null>(null)
  const [target, setTarget] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  useEffect(() => {
    api.kitOptions(sim).then(setConfig).catch(e => setError(e.message))
  }, [sim])
  async function download() {
    setBusy(true); setFile(''); setError('')
    try {
      const kit = await api.downloadKit(id, arch, sim, sim ? Number(target) : undefined)
      setRoom(kit.room)
      setFile(kit.file)
    } catch (e: any) {
      setError(e.message)
    } finally { setBusy(false) }
  }
  const selected = config?.rooms.find(r => String(r.id) === target)
  const title = sim ? 'Локальный симулятор' : 'Архив БС'
  return <section className="card station-kit" aria-label={title}>
    <div className="kit-head">
      <h2>{title} <span className="mono">{id}</span></h2>
      <button className="btn kit-open" onClick={close} disabled={busy}>Закрыть</button>
    </div>
    {config && <>
      <div className="kit-meta">Gateway Bridge {config.version} · MQTT с сертификатом · <b className="mono">{config.host}:{config.port}</b></div>
      {sim ? <>
        {config.rooms.length === 0 ? <p className="warn">Нет помещений с картой. Откройте «Предприятие», создайте или импортируйте карту помещения и подтвердите перенос. Затем снова откройте «Локальный симулятор».</p> : <div className="field">
          <label htmlFor="kit-room">Карта помещения для тестового СИ-23</label>
          <select id="kit-room" value={target} disabled={busy}
            onChange={e => { setTarget(e.target.value); setFile(''); setError('') }}>
            <option value="">Выберите помещение</option>
            {config.rooms.map(r => <option key={r.id} value={r.id}>{r.path} · Опросы {r.blocks} · Точки {r.points}</option>)}
          </select>
        </div>}
        {selected && <>
          <p>Тестовые СИ-23 · {Object.entries(selected.radios).map(([eui, name]) => name + ' (' + eui + ')').join(', ')}</p>
          <p>Пульт зарегистрирует недостающие устройства и привяжет к ним опросы помещения. После запуска тестовые значения поступят всем включённым получателям под тегами помещения.</p>
        </>}
      </>
        : <>
          {config.local && <div className="warn">MQTT доступен только на этом компьютере. Для удалённой БС укажите адрес сервера в сети БС в MQTT_TLS_BIND и MQTT_SERVER_NAME до выпуска архива.</div>}
          <p>На БС выполните <code>uname -m</code> и выберите результат. В архиве будут программа для Linux, настройки, сертификаты и инструкция. Docker на БС не нужен.</p>
        </>}
      <div className="form">
        <div className="field">
          <label htmlFor="kit-arch">Архитектура Linux</label>
          <select id="kit-arch" disabled={busy} value={arch}
            onChange={e => { setArch(e.target.value); setFile(''); setError('') }}>
            <option value="">Выберите архитектуру</option>
            {Object.entries(config.architectures).map(([key, machine]) =>
              <option key={key} value={key}>{machine} · {labels[key]}</option>)}
          </select>
        </div>
        <button className="btn" onClick={download} disabled={!arch || (sim && !target) || busy || !config.enabled}>
          {busy ? 'Выпускаем сертификат…' : sim ? 'Привязать опросы и скачать архив' : 'Скачать архив'}
        </button>
      </div>
      {!config.enabled && <div className="warn">Для скачивания нужен локальный пульт с WEB_BIND=127.0.0.1.</div>}
      <div className="hint">Архив содержит закрытый ключ. Каждое скачивание выпускает новый сертификат. Предыдущий остаётся действительным.</div>
    </>}
    {error && <div className="msg err" role="alert">{error}</div>}
    {file && <div className="msg ok" role="status">{sim ? <>
      {room && <div>Помещение симулятора — <b>{room}</b>.</div>}
      Остановите прежний симулятор (Ctrl+C). Запустите новый архив из корня репозитория.
      <code className="kit-command">python3 -m emulator.run_bundle ~/Downloads/{file}</code>
    </> : <>Перенесите {file} на станцию. Распакуйте в /opt и откройте README.txt. Адрес для Packet Forwarder — 127.0.0.1, оба порта — 1700.</>}</div>}
  </section>
}
