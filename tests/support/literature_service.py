"""Small shared L1 physical objects; no algorithm implementation."""

from oilfield_energy.workflows.baseline_study.contracts import StudyInput
from oilfield_energy.workflows.cluster_execution.api import bind_cluster_domain
from tests.support.baseline_study import small_study


def dedicated_study(minutes=10, *, asymmetric=False):
    original = small_study(minutes)
    first = original.domain.regions[0]
    model = first.devices.model_copy(
        update={
            "resources": (
                first.devices.resources[0].model_copy(
                    update={"alpha_p": 1.0, "ramp_p_mw": 2.0}
                ),
            )
        }
    )
    first = first.model_copy(update={"devices": model})
    second = first.model_copy(update={"region": "B"})
    if asymmetric:
        # A has only 0.1 MW of PCC headroom; B can take the whole request.
        first = first.model_copy(
            update={"network": first.network.model_copy(update={"pcc_min_mw": 0.9})}
        )
    return StudyInput.model_validate(
        original.model_copy(
            update={
                "domain": bind_cluster_domain(
                    original.domain.model_copy(
                        update={"regions": (first, second), "import_limit_mw": 6}
                    )
                ),
                "terminal": original.terminal * 2,
                "prefixes": tuple(
                    tuple(u * 2 for u in prefix) for prefix in original.prefixes
                ),
                "observations": tuple(row * 2 for row in original.observations),
                "tasks": (),
            }
        ).model_dump()
    )
