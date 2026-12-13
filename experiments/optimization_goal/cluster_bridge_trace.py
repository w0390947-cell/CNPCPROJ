"""Write lossless native replay steps without retaining the entire bridge in memory."""

from pathlib import Path

from oilfield_energy.workflows.cluster_execution.contracts import ClusterSafetyStep

from .native_minute_archive import NativeMinuteArchive


class ClusterBridgeTrace:
    """One independent gzip member per native step on the bridge's local clock."""

    def __init__(self, path: Path) -> None:
        self._archive = NativeMinuteArchive(path, "cluster-safety-step-jsonl-gzip")

    def append(self, step: ClusterSafetyStep) -> None:
        self._archive.append(step.minute, step.model_dump_json())

    def manifest(self) -> dict[str, str | int]:
        return self._archive.manifest()
