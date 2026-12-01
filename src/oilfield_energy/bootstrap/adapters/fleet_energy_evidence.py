"""Project committed fleet states onto the storage event reporting axis."""

from oilfield_energy.modules.resources.contracts import DeviceState, MultiDeviceState
from oilfield_energy.workflows.cluster_execution.contracts import ClusterExecution
from oilfield_energy.workflows.single_execution.contracts import SingleExecution, UnifiedExecution


def _energy(state: DeviceState) -> dict[str, float]:
    return state.storage_energy_mwh if isinstance(state, MultiDeviceState) else {}


def single_energy_history(execution: SingleExecution | None) -> tuple[dict[str, float], ...]:
    return completed_storage_energy(execution.unified) if execution and execution.unified else ()


def completed_storage_energy(proof: UnifiedExecution) -> tuple[dict[str, float], ...]:
    return tuple(_energy(step.after) for step in proof.steps)


def cluster_energy_history(execution: ClusterExecution | None) -> dict[str, tuple[dict[str, float], ...]]:
    safety = execution.safety if execution else None
    if safety is None:
        return {}
    return {
        region.region: tuple(_energy(step.after[index]) for step in safety.steps)
        for index, region in enumerate(safety.domain.regions)
    }
