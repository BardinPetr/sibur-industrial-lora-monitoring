import { Measurement, Mutation, post, req, StructureInstance, StructureNode, Template } from './api'

function send<T>(url: string, body: unknown) {
  return req<T>(url, post(url, body))
}

export type Cabinet = { name: string; base_address: number }
export const rooms = {
  latest: (id: number) => req<Measurement[]>(`/api/locations/${id}/latest`),
  createSeries: (id: number, template_id: number, cabinets: Cabinet[]) =>
    send<Mutation>(`/api/rooms/${id}/cabinets`, { template_id, cabinets }),
  copy: (id: number, parent_id: number, name: string, code: string) =>
    send<Mutation & { id: number }>(`/api/rooms/${id}/copy`, { parent_id, name, code }),
  replace: (instance: StructureInstance, template_id: number, base_address: number) =>
    send<Mutation>(`/api/assignments/${instance.id}/replace`, {
      template_id, base_address, expected_setting_ids: instance.settings.map(s => s.id),
    }),
}

export const levels: Record<string, string> = {
  enterprise: 'Предприятие', plant: 'Производство', workshop: 'Титул', room: 'Помещение', cabinet: 'Шкаф',
}
export const childrenOf: Record<string, string[]> = {
  enterprise: ['plant'], plant: ['workshop'],
  workshop: ['room'], room: ['cabinet'], cabinet: [],
}

export function instanceSize(instance: StructureInstance, templates: Map<number, Template>) {
  return Math.max(templates.get(instance.template_id)?.words ?? 0, ...instance.settings.filter(s => s.setting_number !== null && !s.simulator).map(s => s.register_count))
}

export function occupied(objects: StructureNode[], templates: Map<number, Template>, exclude?: number) {
  return objects.flatMap(node => node.instances.filter(i => i.id !== exclude).map(i => ({
    name: node.name, start: i.base_address, end: i.base_address + instanceSize(i, templates),
  })))
}

export function checkAddress(start: number, size: number, ranges: ReturnType<typeof occupied>) {
  if (!Number.isInteger(start) || start < 0 || !size || start + size > 65536) {
    return 'Блок должен помещаться в диапазон 0x0000–0xFFFF'
  }
  const conflict = ranges.find(r => start < r.end && start + size > r.start)
  return conflict ? `Пересечение с «${conflict.name}»` : ''
}

export function pathTo(node: StructureNode, index: Map<number, StructureNode>) {
  const path = [node]
  while (path[0].parent_id !== null) {
    const parent = index.get(path[0].parent_id)
    if (!parent || path.includes(parent)) break
    path.unshift(parent)
  }
  return path
}
