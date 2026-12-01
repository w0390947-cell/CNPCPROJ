import type { InitialSources } from '@/shared/api/generated/single-execution';

export function initialSourceLabel(source?: InitialSources['p_mw']) {
  return source
    ? {
        measured: '实测',
        specified: '指定',
        computed: '仿真计算',
        equipment: '设备固定值',
      }[source]
    : '';
}
