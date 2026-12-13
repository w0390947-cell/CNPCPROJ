"""Version identities of installed numerical runtimes, captured at admission."""

import platform
from importlib.metadata import PackageNotFoundError, version


def installed_versions(names: tuple[str, ...]) -> dict[str, str]:
    versions: dict[str, str] = {}
    for name in names:
        try:
            versions[name] = version(name)
        except PackageNotFoundError:
            versions[name] = "not-installed"
    return versions


def research_runtime() -> dict[str, str]:
    return {
        "python": platform.python_version(),
        "platform": platform.platform(),
        **installed_versions(
            (
                "oilfield-energy-optimization",
                "numpy",
                "scipy",
                "pydantic",
                "cvxpy",
                "pyscipopt",
                "clarabel",
                "osqp",
                "scs",
                "threadpoolctl",
            )
        ),
    }
