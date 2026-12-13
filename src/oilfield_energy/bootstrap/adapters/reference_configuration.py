"""Legacy configuration projection for the centralized convex reference."""

from oilfield_energy.modules.dispatch.contracts_coordination import ADMMConfig

from .baseline_planner_contracts import PackagedStudyRecipe


def reference_configuration(
    recipe: PackagedStudyRecipe, *, max_iterations: int | None = None
) -> ADMMConfig:
    if max_iterations is not None and (isinstance(max_iterations, bool) or max_iterations < 1):
        raise ValueError("reference iteration limit must be positive")
    p = recipe.planner
    return ADMMConfig(
        network_model="aggregate-v1" if p.coordination_ablation == "A3" else "branch-flow-socp-v1",
        aggregate_pf_target=p.policy.cluster_power_factor.target
        if p.policy.cluster_power_factor
        else 0.95,
        max_iterations=p.admm_iterations if max_iterations is None else max_iterations,
        absolute_tolerance=p.admm_absolute_tolerance,
        relative_tolerance=p.admm_relative_tolerance,
    )
