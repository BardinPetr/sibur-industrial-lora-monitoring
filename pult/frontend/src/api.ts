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
export type KitOptions = {
  host: string; port: number; local: boolean; enabled: boolean; version: string
  architectures: Record<string, string>
  rooms: { id: number; code: string; path: string; blocks: number; points: number; radios: Record<string, string> }[]
}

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
  tag: string
  location_id: number
  instance_id: number
  slot_number: number
  address: number
  data_type: string
  key: string
  received_at: string
  parameter: string
  value: number
  unit: string | null
}

export type Report = {
  status: 'decoded' | 'ignored' | 'pending' | 'duplicate' | 'rejected' | 'failed'
  event_id: string
  note?: string
  error?: string
  data?: Record<string, number | boolean>
  start?: number
  words?: number[]
  count?: number
  asset?: string
  poll?: string
  order?: string
  version?: number
}

export type EventRow = {
  event_id?: string
  hex?: string
  at?: string
  object?: Record<string, unknown>
  result?: Report
  seq: number
  time: string
  type: string
  dev_eui: string
  device: string | null
  text: string
}

export type Mutation = { ok: boolean; created?: boolean; message: string }
export type PipelineStats = {
  counters: Record<string, number>
  heartbeat: Record<string, number | null>
  enabled: Record<string, boolean>
  errors: { at: number; topic: string; reason: string }[]
}
export type MapPreview = {
  revision: number[]
  locations: { id: number; path: string; topic: string }[]
  settings: {
    number: number; start: number; count: number; location_id: number | null
    fields: {
      address: number; bit: number | null; label: string; unit: string | null
      position: string; key: string; unit_code: string
    }[]
  }[]
}

export type MapImport = {
  ok: boolean
  message: string
  map_name: string
  settings: number
  parameters: number
  already_imported: boolean
}

// ---------- структура предприятия ----------
export type StructureSetting = {
  id: number
  device_eui: string | null
  device_name: string
  setting_number: number | null
  simulator?: boolean
  register_count: number
  word_order?: string
  poll_id: string
  valid_from: string | null
}

export type StructureInstance = {
  id: number
  template_id: number
  template_code: string
  template_name: string
  base_address: number
  valid_from: string | null
  settings: StructureSetting[]
}

export type StructureNode = {
  id: number
  parent_id: number | null
  code: string
  name: string
  type: string
  children: StructureNode[]
  instances: StructureInstance[]
}

// ---------- шаблоны и параметры ----------
export type TemplateSlot = {
  slot_number: number
  parameter_id: number
  parameter_version?: number
  bit?: number | null
  data_type?: string
  parameter_code: string
  parameter_name: string
  modbus_offset: number
  raw_data_type: string
  multiplier: number
  unit: string | null
  output_key: string
}

export type Template = {
  id: number
  parent_id: number | null
  version: number
  code: string
  name: string
  created_at: string
  slots: TemplateSlot[]
  words: number
}

export type Parameter = {
  id: number
  code: string
  name: string
  version: number
  raw_data_type: string
  data_type: string
  multiplier: number
  unit: string | null
  output_key: string
}

export async function request(url: string, init?: RequestInit): Promise<Response> {
  const r = await fetch(url, init)
  if (!r.ok) {
    let msg = `HTTP ${r.status}`
    try {
      const j = await r.json()
      if (Array.isArray(j.detail)) msg = j.detail.map((e: {loc?:string[]; msg:string}) =>
        [e.loc?.slice(1).join('.'), e.msg].filter(Boolean).join(' — ')).join(' · ')
      else if (typeof j.detail === 'string') msg = j.detail
    } catch {
      /* не json — оставляем код */
    }
    throw new Error(msg)
  }
  return r
}

export async function req<T>(url: string, init?: RequestInit): Promise<T> {
  return (await request(url, init)).json() as Promise<T>
}

export const post = (url: string, body: unknown) =>
  ({ method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })

export const api = {
  health: () => req<Health>('/api/health'),
  gateways: () => req<Gateway[]>('/api/gateways'),
  kitOptions: (simulator = false) => req<KitOptions>(`/api/gateways/kit-options?simulator=${simulator}`),
  downloadKit: async (id: string, arch: string, simulator: boolean, roomId?: number) => {
    const r = await fetch(`/api/gateways/${id}/kit`, {
      method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Gateway-Download': '1' },
      body: JSON.stringify({ arch, simulator, room_id: roomId }),
    })
    if (!r.ok) {
      const error = await r.json().catch(() => null)
      throw new Error(error?.detail || 'Не удалось создать архив. Проверьте журнал пульта.')
    }
    const a = document.createElement('a')
    const room = r.headers.get('X-Simulator-Room')
    const mode = roomId && room ? `sim-${room}` : simulator ? 'sim' : 'bs'
    a.download = `${mode}-${id}-${arch}.tar.gz`
    a.href = URL.createObjectURL(await r.blob())
    document.body.appendChild(a)
    a.click()
    a.remove()
    setTimeout(() => URL.revokeObjectURL(a.href), 60000)
    return { file: a.download, room }
  },
  addGateway: (gateway_id: string, name?: string) =>
    req<Mutation>('/api/gateways', post('/api/gateways', { gateway_id, name })),
  delGateway: (id: string) => req<Mutation>(`/api/gateways/${id}`, { method: 'DELETE' }),
  devices: () => req<Device[]>('/api/devices'),
  bindDevice: (name: string, dev_eui: string, nwk_key: string) =>
    req<Mutation>('/api/devices', post('/api/devices', { name, dev_eui, nwk_key })),
  delDevice: (eui: string) => req<Mutation>(`/api/devices/${eui}`, { method: 'DELETE' }),
  previewMap: (dev_eui: string, file: File) => {
    const form = new FormData()
    form.append('dev_eui', dev_eui)
    form.append('file', file)
    return req<MapPreview>('/api/device-maps/preview', { method: 'POST', body: form })
  },
  importMap: (dev_eui: string, file: File, plan: MapPreview) => {
    const form = new FormData()
    form.append('dev_eui', dev_eui)
    form.append('file', file)
    form.append('plan', JSON.stringify({ revision: plan.revision, settings: plan.settings }))
    return req<MapImport>('/api/device-maps/import', { method: 'POST', body: form })
  },
  measurements: (limit = 100) => req<Measurement[]>(`/api/measurements?limit=${limit}`),
  structure: () => req<StructureNode[]>('/api/structure'),
  addLocation: (parent_id: number | null, code: string, name: string, type: string) =>
    req<StructureNode>('/api/structure', post('/api/structure', { parent_id, code, name, type })),
  renameLocation: (id: number, name: string) =>
    req<StructureNode>(`/api/structure/${id}`, { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name }) }),
  delLocation: (id: number) => req<Mutation>(`/api/structure/${id}`, { method: 'DELETE' }),
  templates: () => req<Template[]>('/api/templates'),
  addTemplate: (code: string, name: string, slots: { parameter_id: number; modbus_offset: number }[]) =>
    req<Template>('/api/templates', post('/api/templates', { code, name, slots })),
  delTemplate: (id: number) => req<Mutation>(`/api/templates/${id}`, { method: 'DELETE' }),
  parameters: () => req<Parameter[]>('/api/parameters'),
  pipeline: () => req<PipelineStats>('/api/pipeline/stats'),
  addParameter: (code: string, name: string, raw_data_type: string, multiplier: number, unit_code: string | null, output_key: string) =>
    req<Parameter>('/api/parameters', post('/api/parameters', { code, name, raw_data_type, multiplier, unit_code, output_key })),
  assignTemplate: (location_id: number, template_id: number, base_address: number) =>
    req<Mutation & { instance_id: number }>('/api/assignments', post('/api/assignments', { location_id, template_id, base_address })),
  unassignTemplate: (instance_id: number) =>
    req<Mutation>(`/api/assignments/${instance_id}`, { method: 'DELETE' }),
  bindRoom: (id: number, device_eui: string, expected_ids: number[], word_order: string) =>
    req<Mutation>(`/api/rooms/${id}/bind`, post('', { device_eui, expected_ids, word_order })),
  unbindRoom: (id: number, ids: number[]) =>
    req<Mutation>(`/api/rooms/${id}/unbind`, post('', ids)),
  bindSetting: (device_eui: string, device_name: string, setting_number: number, instance_id: number, word_order = 'high_first', register_count?: number, expected_setting_id?: number | null) =>
    req<Mutation>('/api/bindings', post('/api/bindings', { device_eui, device_name, setting_number, instance_id, word_order, register_count, expected_setting_id })),
  unbindSetting: (dev_eui: string, setting_number: number) =>
    req<Mutation>(`/api/bindings/${dev_eui}/${setting_number}`, { method: 'DELETE' }),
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

/** Не теряем точность маленьких величин (например, пыль с шагом 0,00001). */
const numberFormat = new Intl.NumberFormat('ru-RU', { maximumSignificantDigits: 12 })
export function fmtVal(v: number): string {
  return numberFormat.format(v)
}
