import schema from './generated/simulation-result.schema.json' with { type: 'json' };
import type {
  SimulationRequestRecord,
  SolverOptions,
} from './generated/research-case';
import type { SimulationResult as SimulationResultWire } from './generated/simulation-result';
import { validate, type Schema } from './schema.ts';

const resultFields = [
  'cluster_timeseries',
  'admm_history',
  'communication',
] as const;
const requestFields = [
  'steps',
  'storage_enabled',
  'admm_max_iterations',
  'events',
  'region',
  'solver',
] as const;

export type RecordedSolverSummary = {
  status?: string | number | null;
  relative_gap?: number | null;
  model_lower_bound_cny?: number | null;
};

type RecordedRequest<Region extends string> = SimulationRequestRecord &
  Required<Pick<SimulationRequestRecord, (typeof requestFields)[number]>> & {
    region: Region;
    solver: SolverOptions & Required<Pick<SolverOptions, 'time_limit_seconds'>>;
  };

export type SimulationResult<Region extends string = string> = Omit<
  SimulationResultWire,
  'request' | 'solver'
> &
  Required<Pick<SimulationResultWire, (typeof resultFields)[number]>> & {
    request: RecordedRequest<Region>;
    solver?: SimulationResultWire['solver'] & {
      optimized?: RecordedSolverSummary;
    };
  };

const requestSchema = schema.$defs.SimulationRequestRecord as Schema;
const solverSchema = schema.$defs.SolverOptions as Schema;
const resultView: Schema = {
  type: 'object',
  required: [...schema.required, ...resultFields],
  properties: {
    metadata: schema.properties.metadata,
    request: {
      ...requestSchema,
      required: [...(requestSchema.required ?? []), ...requestFields],
      properties: {
        ...requestSchema.properties,
        solver: {
          ...solverSchema,
          required: [...(solverSchema.required ?? []), 'time_limit_seconds'],
        },
      },
    },
    executive_summary: schema.properties.executive_summary,
    validation_items: schema.properties.validation_items,
    topology_nodes: schema.properties.topology_nodes,
    topology_edges: schema.properties.topology_edges,
    timeseries: schema.properties.timeseries,
    cluster_timeseries: schema.properties.cluster_timeseries,
    admm_history: schema.properties.admm_history,
    communication: schema.properties.communication,
    comparison: schema.properties.comparison,
    solver: schema.properties.solver,
  },
};

export function readSimulationResult(value: unknown): SimulationResult {
  // Large trajectories were validated by the server. Check the result identity and dashboard fields here.
  validate(value, resultView, schema as Schema);
  return value as SimulationResult;
}
