import { Parameter, Template, post, req } from './api'

export type CatalogProps = {
  focusId?: number
  navigate: (tab: 'structure' | 'templates' | 'parameters', id?: number) => void
}

export type CatalogParameter = Parameter & {
  parent_id: number | null
  bit: number | null
  source: string
  custom: boolean
  created_at: string
}

export type Unit = { id: number; code: string; name: string }

export type Impact = {
  token: string
  templates: Pick<Template, 'id' | 'code' | 'name' | 'version'>[]
  instances: {
    id: number
    location_id: number
    location_name: string
    location_code: string
    template_id: number
    base_address: number
    settings: number
  }[]
}

export type Revision = {
  name: string
  code: string
  parent_id: number | null
  update_all: boolean
  impact_token?: string
}

export type Conversion = {
  raw_data_type: string
  data_type: string
  multiplier: number
  bit: number | null
  source: string | null
  words: number[]
  word_order: string
}

type TemplateInput = Revision & { slots: { parameter_id: number; modbus_offset: number }[] }
type ParameterInput = Revision & Conversion & { unit_code: string | null; output_key: string }

function send<T>(url: string, body: unknown) {
  return req<T>(url, post(url, body))
}

export const catalog = {
  parameters: () => req<CatalogParameter[]>('/api/parameters'),
  units: () => req<Unit[]>('/api/units'),
  createUnit: (body: Omit<Unit, 'id'>) => send<Unit>('/api/units', body),
  impact: (kind: 'templates' | 'parameters', id: number) => req<Impact>(`/api/${kind}/${id}/impact`),
  createTemplate: (body: TemplateInput) => send<Template>('/api/templates', body),
  createParameter: (body: ParameterInput) => send<CatalogParameter>('/api/parameters', body),
  test: (body: Conversion) => send<{ value: number | boolean; source: string }>('/api/parameters/test', body),
}
