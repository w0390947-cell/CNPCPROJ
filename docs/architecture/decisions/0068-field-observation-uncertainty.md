# 0068 — Bounded measurement and timestamp uncertainty

- Status: accepted for the user-authorized increment
- Date: 2026-11-05
- Owner: 仿真研究维护负责人
- Reviewers: 优化调度维护负责人、设备控制维护负责人
- Preceding decision: [0067](0067-field-bounded-timing.md)

## Decision

Add opt-in bounded_uncertain_v1 execution with bounded_observation_v1 metrology.
The trusted transport attests full approved timing and observation policy hashes,
not only client-supplied revision names. Each scalar retains original value,
source kind, sample timestamp, calibration and clock provenance. Error bounds
equal the independently approved deterministic bounds; they are not confidence
intervals. Service reference UTC remains trusted.

Align observations to the control minute with declared drift bounds. Validate
continuous held-setpoint history across all possible sample times and intersect
observations with independently approved settled-response sets. Storage P remains
exact ZOH; align energy by its known signed physical rate and uncertain sample
time. After complete delivery/application evidence, condition confirmation on
the batch's independent physical reachable endpoint. Never use safety, target or
task limits to contract the state estimate. Persist the actual set and provenance;
query distinguishes it from the representative used for proposal generation.

Expand physical application windows by clock error, enforce whole event ranges,
source watermarks, skew, immutable receipts and recovery fence ordering. Preserve
all existing send claims, no-resend, partial failure, stop, blocking and explicit
two-step recovery rules. Revalidate whole sets through planning/target updates
and recovery without changing absolute obligations or manufacturing past success.
Energy outcomes may be indeterminate; estimated energy remains explicitly labeled.

Treat the root AC voltage as an independently admitted parameter interval. Extend
the radial AC disc proof uniformly over this parameter, preserving per-source
contraction/uniqueness and outward-rounded voltage, branch and PCC enclosures.
Use v2 certificates with source interval evidence; retain v1 fixed-source behavior.
Validate using independent high-precision analytic and nodal solves as well as
whole-interval unsafe-source rejection.

## Limits and compatibility

The certificate remains finite and conditional on calibration, source-voltage
envelope, bounded stable sampling, monotone response, one exact-ZOH PCS, radial
quasi-static network and declared disturbance/timing bounds. No vendor adapter,
sensor estimator, online metrology-policy rollover, service-clock fault protocol,
arbitrary transient sampling or hard-real-time scheduler is introduced. Existing
exact profiles retain their original semantics. New strict contracts are exported
together; mixed executable versions must not write an active session database.

See [integration guide](../../guides/Field_Observation_Uncertainty.md).
