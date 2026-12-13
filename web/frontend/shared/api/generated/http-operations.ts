// Generated from simulation.openapi.json by tools/export_economic_contracts.py v2; do not edit.
export const httpOperations = {
  cancel_simulation: (simulation_id: string): HttpOperation => ({ path: `/api/simulations/${encodeURIComponent(simulation_id)}/cancel`, method: 'POST' }),
  cases: (): HttpOperation => ({ path: `/api/research/cases`, method: 'GET' }),
  compose_cases: (): HttpOperation => ({ path: `/api/research/clusters/draft`, method: 'POST' }),
  copy_name: (): HttpOperation => ({ path: `/api/research/cases/copy-name`, method: 'GET' }),
  create_case: (case_id: string): HttpOperation => ({ path: `/api/research/cases/${encodeURIComponent(case_id)}`, method: 'POST' }),
  create_simulation: (): HttpOperation => ({ path: `/api/simulations`, method: 'POST' }),
  default_tariff: (): HttpOperation => ({ path: `/api/research/tariff/default`, method: 'GET' }),
  get_simulation: (simulation_id: string): HttpOperation => ({ path: `/api/simulations/${encodeURIComponent(simulation_id)}`, method: 'GET' }),
  get_simulation_result: (simulation_id: string): HttpOperation => ({ path: `/api/simulations/${encodeURIComponent(simulation_id)}/result`, method: 'GET' }),
  health: (): HttpOperation => ({ path: `/api/health`, method: 'GET' }),
  history: (): HttpOperation => ({ path: `/api/research/runs`, method: 'GET' }),
  hour_case_options: (): HttpOperation => ({ path: `/api/research/hour-cases`, method: 'GET' }),
  hour_run_input: (job_id: string): HttpOperation => ({ path: `/api/research/runs/${encodeURIComponent(job_id)}/hour-input`, method: 'GET' }),
  hour_run_result: (job_id: string): HttpOperation => ({ path: `/api/research/runs/${encodeURIComponent(job_id)}/hour-study`, method: 'GET' }),
  inspect: (): HttpOperation => ({ path: `/api/research/preflight`, method: 'POST' }),
  inspect_cluster: (): HttpOperation => ({ path: `/api/research/clusters/preflight`, method: 'POST' }),
  read_case: (case_id: string): HttpOperation => ({ path: `/api/research/cases/${encodeURIComponent(case_id)}`, method: 'GET' }),
  read_case_draft: (case_id: string): HttpOperation => ({ path: `/api/research/cases/${encodeURIComponent(case_id)}/draft`, method: 'GET' }),
  recent_single_results: (): HttpOperation => ({ path: `/api/simulations/recent-single`, method: 'GET' }),
  record: (job_id: string): HttpOperation => ({ path: `/api/research/runs/${encodeURIComponent(job_id)}/input`, method: 'GET' }),
  run_history: (): HttpOperation => ({ path: `/api/simulations/history`, method: 'GET' }),
  simulation_algorithm_trace: (simulation_id: string): HttpOperation => ({ path: `/api/simulations/${encodeURIComponent(simulation_id)}/algorithm-trace`, method: 'GET' }),
  simulation_live: (simulation_id: string): HttpOperation => ({ path: `/api/simulations/${encodeURIComponent(simulation_id)}/live`, method: 'GET' }),
  single_initial_preview: (case_id: string): HttpOperation => ({ path: `/api/research/cases/${encodeURIComponent(case_id)}/initial-state`, method: 'POST' }),
  submit_case: (case_id: string): HttpOperation => ({ path: `/api/research/cases/${encodeURIComponent(case_id)}/runs`, method: 'POST' }),
  submit_hour_case: (case_id: string): HttpOperation => ({ path: `/api/research/cases/${encodeURIComponent(case_id)}/hour-runs`, method: 'POST' }),
  update_case: (case_id: string): HttpOperation => ({ path: `/api/research/cases/${encodeURIComponent(case_id)}`, method: 'PUT' }),
  version: (digest: string): HttpOperation => ({ path: `/api/research/versions/${encodeURIComponent(digest)}`, method: 'GET' }),
} as const;

export type HttpOperation = {
  path: string;
  method: 'GET' | 'POST' | 'PUT';
};
