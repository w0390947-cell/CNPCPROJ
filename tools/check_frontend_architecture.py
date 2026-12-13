"""Check frontend boundaries using the TypeScript compiler and project registry."""

import json
import subprocess
from pathlib import Path

import tomllib


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    registry = tomllib.loads((root / "docs/architecture/modules.toml").read_text(encoding="utf-8"))
    frontend = root / "web/frontend"
    features = [
        {**component, "path": (root / component["path"]).relative_to(frontend).as_posix()}
        for component in registry["components"]
        if component.get("language") == "typescript"
        and component["path"].startswith("web/frontend/features/")
    ]
    shells = {item["path"]: item["name"] for item in registry["frontend_shell_consumers"]}
    return subprocess.run(
        ["node", str(frontend / "tools/check-architecture.mjs")],
        input=json.dumps({"features": features, "shells": shells}),
        text=True,
        cwd=frontend,
        check=False,
    ).returncode


if __name__ == "__main__":
    raise SystemExit(main())
