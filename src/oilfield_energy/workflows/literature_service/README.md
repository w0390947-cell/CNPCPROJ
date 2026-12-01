# Literature service experiments

Owner: 仿真研究维护负责人. Reviewers: 优化调度维护负责人、设备控制维护负责人.

`api.run_dlr_ac` applies the dispatch-owned causal DLR reference to one aggregate
cluster PCC request. Its finite AC/response adapter uses the registered shared
resource, network and baseline-study physical APIs. It never assigns a P/B method
identity to a literature result. `contracts` owns the versioned request/result.

The frozen counterfactual holds initial non-storage P/Q and zero storage P;
storage begins stopped. Calls are nonnegative discharge followed by a fixed
recovery observation horizon, with each device's initial energy as its target.
The packet is explicit ex-ante information; future requests do not enter the
causal dispatch step. Energy bookkeeping of the virtual packet is distinct from
the unclipped physical state. All attempted candidates and failures are retained.

This is `DLR-AC-adapted-v2`, **not** the original integrator guarantee. V2 adds
explicit bounded PCC-loss corrections; V1 records retain their original wheel
and schema and are not silently reinterpreted with the new default. Tracking is
reported separately at minute endpoints and all retained physical samples. A
finite candidate family cannot establish infeasibility of the continuous problem.
There is no infinite-horizon or robust future-recovery certificate.

See `docs/modeling/Paper_Capabilities.md` and ADR 0080. Tests:
`tests/workflows/test_literature_service.py`. Canonical CLI: `dlr-ac`.
