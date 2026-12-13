"""Compose the legacy Shancheng controller with simulated command identities."""

from uuid import uuid4

from ...modules.control.api_shancheng import (
    ShanchengCommandFactory,
    ShanchengController,
    ShanchengProtectionCoordinator,
)


def _new_command_id() -> str:
    return str(uuid4())


class LegacyCommandFactory(ShanchengCommandFactory):
    """Provide the legacy synthetic epoch and message IDs."""

    def __init__(
        self,
        source_id: str = "legacy-simulation",
        source_epoch: str | None = None,
        validity_seconds: float = 3600.0,
    ) -> None:
        super().__init__(
            source_id,
            source_epoch,
            validity_seconds,
            new_id=_new_command_id,
        )


class ShanchengSafetyCoordinator(ShanchengProtectionCoordinator):
    """Compose the legacy in-memory hard protection coordinator."""

    def __init__(
        self,
        controller: ShanchengController | None = None,
        *,
        source_id: str = "hard-protection",
        source_epoch: str | None = None,
    ) -> None:
        super().__init__(
            controller or ShanchengController(),
            LegacyCommandFactory(
                source_id=source_id,
                source_epoch=source_epoch,
                validity_seconds=60.0,
            ),
        )
