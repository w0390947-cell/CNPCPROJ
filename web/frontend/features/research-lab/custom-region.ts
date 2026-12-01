import type { NetworkResearchCase } from '@/shared/api/generated/research-case';

/** Editable research assumptions for an independent region. */
export function newRegionCase(
  regionId: string,
  name: string,
  start: string,
): NetworkResearchCase {
  const pcc = regionId + '_PCC';
  return {
    version: 'research-network-v1',
    portable: true,
    title: name,
    member_cases: [],
    network: {
      version: 'network-inventory-v1',
      title: name,
      members: [regionId],
      sources: [],
      ties: [],
      regions: [{
        id: regionId, title: name, boundary: '自建区域的并网点',
        notes: [], nodes: [{ id: pcc, name: '并网点', station: name, voltage_kv: 35, external: true }],
        branches: [], resources: [], impedances: [], meters: [],
        diagram_width: 1, diagram_height: 1, diagram_caption: '自建接线',
      }],
    },
    fleet_profile: {
      start, step_minutes: 15,
      network: {
        network_id: regionId, pcc_bus_id: pcc, base_mva: 10,
        buses: [{ bus_id: pcc, name: '并网点', nominal_voltage_kv: 35 }],
        branches: [],
        provenance: { source: '用户自建研发算例', dataset_version: 'custom-v1', synthetic: true },
      },
      p_load_mw: Array.from({ length: 4 }, () => [0.1]),
      q_load_mvar: Array.from({ length: 4 }, () => [0.02]),
      purchase_price: [500, 500, 500, 500],
      pcc_max_mw: 20, min_power_factor: 0.9,
      min_voltage_pu: 0.95, max_voltage_pu: 1.05,
      storage_throughput_cny_per_mwh: 25,
      assumptions: { 初始输入: '4 个 15 分钟时段采用相同的负荷和购电电价。' },
    },
  };
}
