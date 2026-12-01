import assert from 'node:assert/strict';
import test from 'node:test';
import { newRegionCase } from '../features/research-lab/custom-region.ts';
import { validate } from '../shared/api/schema.ts';
import schema from '../shared/api/generated/research-case.schema.json' with { type: 'json' };

test('independent regional drafts start with one editable PCC and no installed assets', () => {
  const start = '2026-11-24T00:00:00+08:00';
  const draft = newRegionCase('TEST_D', '试验区 D', start);
  const other = newRegionCase('TEST_E', '试验区 E', start);
  const [area] = draft.network.regions;
  const profile = draft.fleet_profile;
  assert.equal(draft.version, 'research-network-v1');
  assert.equal(area.id, 'TEST_D');
  assert.equal(area.title, '试验区 D');
  assert.equal(profile.start, start);
  assert.equal(profile.network.buses.length, 1);
  assert.equal(profile.network.buses[0].bus_id, profile.network.pcc_bus_id);
  assert.deepEqual(
    [profile.network.branches, area.resources, profile.p_load_mw],
    [[], [], [[0.1], [0.1], [0.1], [0.1]]],
  );
  profile.network.buses[0].name = '新并网点';
  assert.notDeepEqual(profile.network, other.fleet_profile.network);
  assert.equal(other.fleet_profile.network.buses[0].name, '并网点');
  assert.deepEqual(JSON.parse(JSON.stringify(draft)), draft);
  validate(draft, schema.$defs.NetworkResearchCase, schema);
  profile.schema_version = 'unknown-version';
  assert.throws(() => validate(draft, schema.$defs.NetworkResearchCase, schema));
});
