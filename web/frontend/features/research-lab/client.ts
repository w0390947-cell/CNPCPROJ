import { inputRevision } from './run-input-view.ts';
import { codedRegionDisplay } from '../../shared/lib/coded-region-display';
import { isPackagedRegion } from '../../shared/lib/region-presentation';
import { changedFields, sameRequest } from './comparison';
import researchSchema from '@/shared/api/generated/research-case.schema.json';
import jobStatusSchema from '@/shared/api/generated/job-status.schema.json';
import { validate, type Schema } from '@/shared/api/schema';
import type {
  FrozenRun,
  FrozenFleetRun,
  FrozenClusterFleetRun,
  ResearchSimulationRequest as SimulationRequest,
  SolverOptions,
  Inspection,
  NetworkModelV2,
  ResearchCase,
  StudySpec,
  CustomStudySpec,
  ClusterSelection,
  ClusterCaseSelection,
  SavedCase,
  SavedCases,
  EditorCaseCatalog,
  NetworkResearchCase,
  NetworkCaseEntry,
  OpenedResearchCase,
  HourStudyResult,
  HourCaseOption,
  HourRunInput,
  CaseName,
  SingleInitialPreview,
  TariffPreview,
} from '@/shared/api/generated/research-case';
import type {
  JobStatus,
  SimulationResult as WebResult,
} from '@/lib/simulation-api';

export type ResearchResult = WebResult<string>;
export type HourRunSnapshot = Omit<HourRunInput, 'study'> & {
  study: Omit<HourRunInput['study'], 'network'> & { network: NetworkModelV2 };
};

type EditableRegion<T extends StudySpec | CustomStudySpec> = Omit<
  T,
  'network' | 'region_id'
> & {
  region_id: NonNullable<T['region_id']>;
  network: Omit<
    NetworkModelV2,
    'operating_modes' | 'default_operating_mode_id'
  >;
};
export type RegionDraft =
  | EditableRegion<StudySpec>
  | EditableRegion<CustomStudySpec>;
export type Draft = Omit<ResearchCase, 'regions'> & { regions: RegionDraft[] };
export type RunOptions = Required<
  Omit<
    SimulationRequest,
    | 'single_research'
    | 'single_boundary'
    | 'patent2_case'
    | 'solver'
    | 'disturbance'
    | 'regional_plan_workers'
    | 'events'
  >
> &
  Pick<
    SimulationRequest,
    | 'single_research'
    | 'single_boundary'
    | 'disturbance'
    | 'regional_plan_workers'
  > & {
    target?: FrozenRun['pcc_target'];
    solver: Required<
      Pick<SolverOptions, 'time_limit_seconds' | 'formulation'>
    > &
      Pick<SolverOptions, 'quality_policy' | 'single_solve_seconds'>;
  };
type RecipeRunInput = Omit<FrozenRun, 'case' | 'request' | 'experiment'> & {
  case: Draft;
  request: RunOptions & {
    events: NonNullable<FrozenRun['request']['events']>;
  };
};
type FleetRunInput = Omit<FrozenFleetRun, 'request' | 'experiment' | 'research_version'> & {
  research_version: 3;
  request: RecipeRunInput['request'];
};

type FleetClusterRunInput = Omit<FrozenClusterFleetRun, 'request' | 'experiment' | 'research_version'> & {
  research_version: 4;
  request: RecipeRunInput['request'];
  pcc_target?: never;
};

export type RunInput = RecipeRunInput | FleetRunInput | FleetClusterRunInput;

export type Evidence = {
  input: RunInput;
  status: JobStatus;
  result?: ResearchResult;
};
const base = process.env.NEXT_PUBLIC_API_BASE_URL ?? 'http://127.0.0.1:8000';

type Contract =
  | keyof typeof researchSchema.$defs
  | 'JobStatus'
  | 'JobList'
  | 'FrozenInput'
  | 'HourCaseList';
function checked<T>(value: unknown, contract: Contract): T {
  if (contract === 'FrozenInput') {
    if (value && typeof value === 'object' && 'research_version' in value && value.research_version === 4) {
      const input = checked<FrozenClusterFleetRun>(value, 'FrozenClusterFleetRun');
      checked(input.request, 'SimulationRequestRecord');
      return value as T;
    }
    if (value && typeof value === 'object' && 'research_version' in value && value.research_version === 3) {
      const input = checked<FrozenFleetRun>(value, 'FrozenFleetRun');
      checked(input.request, 'SimulationRequestRecord');
      return value as T;
    }
    return checked<T>(value, 'FrozenRun');
  }
  if (contract === 'HourCaseList') {
    if (!Array.isArray(value)) throw Error('小时调度目录格式不匹配');
    for (const item of value) checked<HourCaseOption>(item, 'HourCaseOption');
    return value as T;
  }
  if (contract === 'JobList') {
    if (!Array.isArray(value)) throw Error('任务目录格式不匹配');
    for (const status of value) validate(status, jobStatusSchema);
  } else if (contract === 'JobStatus') validate(value, jobStatusSchema);
  else
    validate(
      value,
      researchSchema.$defs[contract] as Schema,
      researchSchema as Schema,
    );
  return value as T;
}
async function read<T>(
  path: string,
  contract: Contract,
  body?: string,
  abort?: AbortSignal,
  method: 'POST' | 'PUT' = 'POST',
): Promise<T> {
  const timeout = AbortSignal.timeout(90000);
  const signal = abort ? AbortSignal.any([timeout, abort]) : timeout;
  const response = await fetch(
    base + path,
    body === undefined
      ? { cache: 'no-store', signal }
      : {
          method,
          signal,
          headers: { 'Content-Type': 'application/json' },
          body,
        },
  );
  if (!response.ok) {
    const message = await response.text();
    let detail: unknown;
    try {
      detail = JSON.parse(message).detail;
    } catch {
      /* plain transport error */
    }
    throw new Error(
      typeof detail === 'string'
        ? detail
        : `HTTP ${response.status} · ${message.slice(0, 400)}`,
    );
  }
  return checked<T>(await response.json(), contract);
}

export function verifyEvidence(
  input: RunInput,
  status: JobStatus,
  result?: ResearchResult,
): Evidence {
  if (input.request.name !== status.name)
    throw Error('运行名称与冻结请求不一致');
  if (
    result &&
    (result.metadata.dataset_sha256 !== inputRevision(input) ||
      result.metadata.scenario_type !== input.request.scenario_type ||
      !sameRequest(input.request, result.request) ||
      result.metadata.steps !== input.request.steps)
  )
    throw Error('运行结果与冻结输入身份不一致');
  return { input, status, result };
}
export function readCaseFile(text: string): Draft {
  const parsed = JSON.parse(text);
  // JSON.parse accepts repeated keys. Preserve the server's strict import rule
  // before serializing the coded draft for preflight.
  const objects: Set<string>[] = [];
  for (const token of text.matchAll(/"(?:\\.|[^"\\])*"(\s*:)?|[{}]/g)) {
    if (token[0] === '{') objects.push(new Set());
    else if (token[0] === '}') objects.pop();
    else if (token[1]) {
      const key = JSON.parse(token[0].slice(0, -token[1].length));
      const keys = objects[objects.length - 1];
      if (keys.has(key)) throw Error('算例文件含重复字段');
      keys.add(key);
    }
  }
  const draft = checked<Draft>(codedRegionDisplay(parsed), 'ResearchCase');
  if (draft.version === 'research-case-custom-v1') {
    const [region] = draft.regions;
    if (
      draft.regions.length !== 1 ||
      region.schema_version !== 'custom-simulation-v2' ||
      draft.template_sha256 != null ||
      isPackagedRegion(region.region_id) ||
      parsed.regions[0].region_id !== region.region_id
    ) {
      throw Error('自建算例需要一个独立区域，不能使用项目预置区域或模板来源');
    }
    checked(
      {
        ...region.network,
        operating_modes: [{ mode_id: 'normal', description: '研究接线' }],
        default_operating_mode_id: 'normal',
      },
      'NetworkModelV2',
    );
  }
  return draft;
}

async function inspectDraft(
  draft: Draft | string,
  period: number,
  publish: boolean,
): Promise<Inspection> {
  const body = typeof draft === 'string' ? draft : JSON.stringify(draft);
  const query = `?period=${period}&publish=${publish}`;
  if (
    typeof draft === 'string' ||
    draft.version !== 'research-cluster-v1' ||
    new Blob([body]).size <= 2 * 1024 * 1024
  )
    return read<Inspection>(
      '/api/research/preflight' + query,
      'Inspection',
      body,
    );

  return read<Inspection>(
    '/api/research/clusters/preflight' + query,
    'Inspection',
    JSON.stringify(await compactCluster(draft)),
  );
}

async function compactCluster(draft: Draft): Promise<ClusterSelection> {
  // Transfer large portable clusters as their individually sealed single-grid inputs.
  const members = draft.members ?? [];
  const ids = new Set(members.map((m) => m.region));
  if (
    members.length !== draft.regions.length ||
    ids.size !== members.length ||
    draft.template_sha256 != null ||
    draft.disabled_resources?.length ||
    draft.curves?.some((c) => !ids.has(c.region))
  )
    throw Error('集群成员清单或曲线归属不一致');
  for (const [i, m] of members.entries()) {
    const area = draft.regions[i];
    if (
      area.region_id !== m.region ||
      m.region_name !==
        (area.schema_version === 'custom-simulation-v2'
          ? area.region_name
          : area.region_id)
    )
      throw Error('集群成员编号或名称不一致');
    const single: Draft = {
      version:
        area.schema_version === 'custom-simulation-v2'
          ? 'research-case-custom-v1'
          : 'research-case-v1',
      title: m.title,
      regions: [area],
      cluster_import_limit_mw: m.cluster_import_limit_mw,
      template_sha256: m.template_sha256,
      disabled_resources: m.disabled_resources,
      curves: draft.curves?.filter((c) => c.region === m.region),
      ...(m.tariff == null ? {} : { tariff: m.tariff }),
    };
    let source = JSON.stringify(single);
    if ('legacy_source_json' in m) {
      const original = readCaseFile(m.legacy_source_json);
      if (
        changedFields(
          {
            ...original,
            disabled_resources: original.disabled_resources ?? [],
            members: original.members ?? [],
            tariff: original.tariff ?? null,
          },
          {
            ...single,
            disabled_resources: single.disabled_resources ?? [],
            members: [],
            tariff: single.tariff ?? null,
          },
        ).length
      )
        throw Error(m.region + ' 的历史原文与成员输入不一致');
      source = m.legacy_source_json;
    }
    await read<Inspection>(
      '/api/research/preflight?publish=true&expected_revision=' +
        encodeURIComponent(m.revision),
      'Inspection',
      source,
    );
  }
  return {
    title: draft.title,
    cluster_import_limit_mw: draft.cluster_import_limit_mw,
    revisions: members.map((m) => m.revision),
    ...(draft.tariff == null ? {} : { tariff: draft.tariff }),
  };
}

export const researchApi = {
  editorCases: () => read<EditorCaseCatalog>('/api/research/cases', 'EditorCaseCatalog'),
  hourCases: () => read<HourCaseOption[]>('/api/research/hour-cases', 'HourCaseList'),
  submitHour: (entry: HourCaseOption) => read<JobStatus>(
    '/api/research/cases/' + encodeURIComponent(entry.case_id) + '/hour-runs',
    'JobStatus',
    JSON.stringify({ input_sha256: entry.input_sha256 }),
  ),
  hourResult: (jobId: string, signal?: AbortSignal) => read<HourStudyResult>(
    '/api/research/runs/' + encodeURIComponent(jobId) + '/hour-study',
    'HourStudyResult',
    undefined,
    signal,
  ),
  async hourRunInput(jobId: string, signal: AbortSignal): Promise<HourRunSnapshot> {
    const snapshot = await read<HourRunInput>(
      '/api/research/runs/' + encodeURIComponent(jobId) + '/hour-input',
      'HourRunInput',
      undefined,
      signal,
    );
    if (snapshot.simulation_id !== jobId) throw Error('冻结输入与当前任务编号不一致');
    const network = checked<NetworkModelV2>(snapshot.study.network, 'NetworkModelV2');
    return { ...snapshot, study: { ...snapshot.study, network } };
  },
  openCase: (id: string) => read<NetworkResearchCase>(
    '/api/research/cases/' + encodeURIComponent(id), 'NetworkResearchCase'),
  openEditorCase: (id: string, revision?: string) =>
    read<OpenedResearchCase>(
      '/api/research/cases/' + encodeURIComponent(id) + '/draft' +
        (revision ? '?revision=' + encodeURIComponent(revision) : ''),
      'OpenedResearchCase',
    ),
  updateCase: (id: string, revision: string, draft: NetworkResearchCase) =>
    read<OpenedResearchCase>(
      '/api/research/cases/' + encodeURIComponent(id) +
        '?expected_revision=' + encodeURIComponent(revision),
      'OpenedResearchCase', JSON.stringify(draft), undefined, 'PUT',
    ),
  cases: (cluster: boolean) =>
    read<SavedCases>(
      '/api/research/cases?cluster=' + cluster,
      'SavedCases',
    ),
  copyName: (title: string) =>
    read<CaseName>(
      '/api/research/cases/copy-name?title=' + encodeURIComponent(title),
      'CaseName',
    ),
  saveCase(id: string, draft: NetworkResearchCase) {
    const body = JSON.stringify(draft);
    const key = encodeURIComponent(id);
    const contract = draft.portable ? 'SavedCase' : 'NetworkCaseEntry';
    return read<SavedCase | NetworkCaseEntry>('/api/research/cases/' + key, contract, body);
  },
  compose: (selection: ClusterCaseSelection) =>
    read<NetworkResearchCase>(
      '/api/research/clusters/draft',
      'NetworkResearchCase',
      JSON.stringify(selection),
    ),
  history: () => read<JobStatus[]>('/api/research/runs', 'JobList'),
  defaultTariff: (start: string, periods: number, signal?: AbortSignal) =>
    read<TariffPreview>(
      '/api/research/tariff/default?' + new URLSearchParams({ start, periods: String(periods) }),
      'TariffPreview', undefined, signal,
    ),
  case: (id: string, signal?: AbortSignal) =>
    read<Draft>(
      '/api/research/versions/' + encodeURIComponent(id),
      'ResearchCase',
      undefined,
      signal,
    ),
  inspect: inspectDraft,
  singleInitialPreview: (caseId: string, revision: string, body: string, signal: AbortSignal) =>
    read<SingleInitialPreview>(
      '/api/research/cases/' + encodeURIComponent(caseId) + '/initial-state?revision=' +
        encodeURIComponent(revision),
      'SingleInitialPreview', body, signal,
    ),
  run: (
    caseId: string,
    { target, ...request }: RunOptions,
    expectedRevision?: string,
  ) =>
    read<JobStatus>(
      '/api/research/cases/' + encodeURIComponent(caseId) + '/runs',
      'JobStatus',
      JSON.stringify({
        request,
        pcc_target: target,
        expected_revision: expectedRevision,
      }),
    ),
  input: (id: string) =>
    read<RunInput>(
      `/api/research/runs/${encodeURIComponent(id)}/input`,
      'FrozenInput',
    ),
  status: (id: string) =>
    read<JobStatus>(`/api/simulations/${encodeURIComponent(id)}`, 'JobStatus'),
  cancel: (id: string) =>
    read<JobStatus>(
      `/api/simulations/${encodeURIComponent(id)}/cancel`,
      'JobStatus',
      '{}',
    ),
};
