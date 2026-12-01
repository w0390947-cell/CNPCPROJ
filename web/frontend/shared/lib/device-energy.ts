import type { UnifiedExecution } from '@/shared/api/generated/single-execution';

export type DeviceState = UnifiedExecution['initial'];
export type DeviceModel = UnifiedExecution['domain']['devices'];

export function storageDevices(model?: DeviceModel) {
  if (!model) return [];
  if ('storages' in model) return model.storages;
  const storage = model.resources?.find((device) => device.kind === 'storage');
  return storage ? [{
    resource_id: storage.resource_id,
    energy_mwh: model.energy_mwh,
    eta_charge: model.eta_charge,
    eta_discharge: model.eta_discharge,
  }] : [];
}

export function totalStorageBounds(model?: DeviceModel) {
  if (!model) return undefined;
  if (!('storages' in model)) return model.energy_mwh;
  if (!model.storages.length) return undefined;
  return model.storages.reduce(
    (total, { energy_mwh: bounds }) => ({ low: total.low + bounds.low, high: total.high + bounds.high }),
    { low: 0, high: 0 },
  );
}

export function storageEnergy(state?: DeviceState, id?: string): number | undefined {
  if (!state) return undefined;
  if ('energy_mwh' in state) return state.energy_mwh;
  if (id !== undefined) return state.storage_energy_mwh[id];
  const values = Object.values(state.storage_energy_mwh);
  return values.length ? values.reduce((total, value) => total + value, 0) : undefined;
}

export function sameStorageState(a: DeviceState, b: DeviceState): boolean {
  if ('energy_mwh' in a && 'energy_mwh' in b) return a.energy_mwh === b.energy_mwh;
  if ('storage_energy_mwh' in a && 'storage_energy_mwh' in b) {
    const values = Object.entries(a.storage_energy_mwh);
    return values.length === Object.keys(b.storage_energy_mwh).length &&
      values.every(([key, value]) => b.storage_energy_mwh[key] === value);
  }
  return false;
}

export function energyIntervals(
  box: NonNullable<UnifiedExecution['plans']>[number]['initial'],
  model: DeviceModel,
) {
  return storageDevices(model).map(({ resource_id: key }) => ({
    key,
    bounds: 'energy_mwh' in box ? box.energy_mwh : box.storage_energy_mwh[key],
  }));
}
