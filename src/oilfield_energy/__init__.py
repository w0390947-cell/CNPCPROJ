"""Public compatibility exports loaded on explicit access only."""

from .bootstrap.package_exports import (
    EXPORT_PROVIDERS as _EXPORTS,  # noqa: F401  # pyright: ignore[reportUnusedImport] Legacy package introspection.
)
from .bootstrap.package_exports import (
    __all__ as __all__,
)
from .bootstrap.package_exports import (
    __dir__ as __dir__,
)
from .bootstrap.package_exports import (
    __getattr__ as __getattr__,
)
