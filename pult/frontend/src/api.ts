// Общение с бэкендом пульта + общие типы и хелперы.
export type Health = {
  token: boolean
  chirpstack: boolean
  mqtt: string
  db: boolean
  chirpstack_error?: string
  db_error?: string
}

export type Gateway = { gateway_id: string; name: string; last_seen: string | null }

export type Device = {
  dev_eui: string
  name: string
  last_seen: string | null
  activated: boolean
  dev_addr: string | null
  class: string | null
}

export type Measurement = {
  id: number
  time: string
  location: string
  parameter: string
  value: number
  unit: string | null
}

export type EventRow = {
  seq: number
  time: string
  type: string
  dev_eui: string
  device: string | null
  text: string
}

export type Mutation = { ok: boolean; created: boolean; message: string }
export type MapImport = {
  ok: boolean
  message: string
  map_name: string
  settings: number
  parameters: number
  already_imported: boolean
}

async function req<T>(url: string, init?: RequestInit): Promise<T> {
  const r = await fetch(url, init)
  if (!r.ok) {
    let msg = `HTTP ${r.status}`
    try {
      const j = await r.json()
      if (j.detail) msg = j.detail
    } catch {
      /* не json — оставляем код */
    }
    throw new Error(msg)
  }
  return r.json() as Promise<T>
}

const post = (url: string, body: unknown) =>
  ({ method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })

export const api = {
  health: () => req<Health>('/api/health'),
  gateways: () => req<Gateway[]>('/api/gateways'),
  addGateway: (gateway_id: string, name?: string) =>
    req<Mutation>('/api/gateways', post('/api/gateways', { gateway_id, name })),
  delGateway: (id: string) => req<Mutation>(`/api/gateways/${id}`, { method: 'DELETE' }),
  devices: () => req<Device[]>('/api/devices'),
  bindDevice: (name: string, dev_eui: string, nwk_key: string) =>
    req<Mutation>('/api/devices', post('/api/devices', { name, dev_eui, nwk_key })),
  delDevice: (eui: string) => req<Mutation>(`/api/devices/${eui}`, { method: 'DELETE' }),
  importMap: (dev_eui: string, file: File) => {
    const form = new FormData()
    form.append('dev_eui', dev_eui)
    form.append('file', file)
    return req<MapImport>('/api/device-maps/import', { method: 'POST', body: form })
  },
  measurements: (limit = 100) => req<Measurement[]>(`/api/measurements?limit=${limit}`),
}

/** «70:b3:d5:…» / «70B3D5…» → «70b3d5…» без разделителей */
export function normHex(v: string): string {
  return v.replace(/[^0-9a-fA-F]/g, '').toLowerCase()
}

/** ISO-время (UTC) → ЧЧ:ММ:СС локальное; null → «—» */
export function fmtTime(iso: string | null): string {
  if (!iso) return '—'
  const s = /[Z]|[+-]\d{2}:?\d{2}$/.test(iso) ? iso : iso + 'Z'
  const d = new Date(s)
  return isNaN(d.getTime()) ? iso : d.toLocaleTimeString('ru-RU', { hour12: false })
}

/** Число без лишних знаков: 42947051.54 → «42947051.5», -0.05 → «-0.05» */
export function fmtVal(v: number): string {
  if (v === 0) return '0'
  const a = Math.abs(v)
  if (a >= 1000) return v.toFixed(1)
  if (a >= 1) return v.toFixed(2)
  return String(Number(v.toFixed(4)))
}
