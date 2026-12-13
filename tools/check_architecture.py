"""Report all static differences and block additions to the exact debt baseline.

Run from the repository: python -m tools.check_architecture [--output report.json].
The checker cannot create or refresh the baseline. Baseline changes require review.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict
from datetime import date, datetime, timezone
from pathlib import Path
from typing import cast

from .architecture_rules import Finding, audit, read_registry, tomllib


def validate_exception_register(path: Path, today: date) -> None:
    """Reject invalid or expired records before evaluating an architecture candidate."""
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    if type(raw.get("schema_version")) is not int or raw["schema_version"] != 1:
        raise ValueError("unsupported architecture exception register version")
    entries: object = raw.get("exceptions")
    if not isinstance(entries, list):
        raise ValueError("architecture exception register must contain a list of active exceptions")
    identifiers: set[str] = set()
    for entry in cast(list[object], entries):
        if not isinstance(entry, dict):
            raise ValueError("each architecture exception must be a table")
        record = cast(dict[str, object], entry)
        identifier = record.get("id")
        if not isinstance(identifier, str) or not identifier or identifier in identifiers:
            raise ValueError("invalid or duplicate exception ID")
        identifiers.add(identifier)
        fields = ("reason", "risk", "owner", "approved_by", "migration_task", "acceptance")
        if any(
            not isinstance(value := record.get(name), str) or not value.strip() for name in fields
        ):
            raise ValueError(f"incomplete architecture exception: {identifier}")
        for name in ("rule_ids", "scope", "compensating_checks"):
            values = record.get(name)
            if (
                not isinstance(values, list)
                or not values
                or any(
                    not isinstance(value, str) or not value.strip()
                    for value in cast(list[object], values)
                )
            ):
                raise ValueError(f"exception {identifier} requires {name}")
        if any(
            marker in scope for scope in cast(list[str], record["scope"]) for marker in ("*", "?")
        ):
            raise ValueError(f"exception {identifier} requires an exact scope")
        try:
            created = date.fromisoformat(str(record["created_on"]))
            expires = date.fromisoformat(str(record["expires_on"]))
        except (KeyError, ValueError) as exc:
            raise ValueError(f"invalid exception dates: {identifier}") from exc
        if not created <= today <= expires:
            raise ValueError(f"exception is expired or outside its approved dates: {identifier}")
        if (expires - created).days > 30 and not record.get("extended_term_approval"):
            raise ValueError(
                f"exception term over 30 days requires the documented approval: {identifier}"
            )


def classify(
    findings: tuple[Finding, ...], baseline: Path
) -> tuple[list[Finding], list[Finding], list[str]]:
    raw = tomllib.loads(baseline.read_text(encoding="utf-8"))
    if type(raw.get("schema_version")) is not int or raw["schema_version"] != 1:
        raise ValueError("unsupported debt baseline version")
    known: set[str] = set()
    ids: set[str] = set()
    for item in raw["items"]:
        if item["id"] in ids or item["fingerprint"] in known:
            raise ValueError("duplicate baseline ID or fingerprint")
        ids.add(item["id"])
        if not all(
            item.get(field)
            for field in (
                "source_commit",
                "source_manifest",
                "source_sha256",
                "owner",
                "risk",
                "milestone_due",
                "migration_task",
                "compensating_checks",
                "acceptance",
            )
        ):
            raise ValueError(f"incomplete baseline record: {item['id']}")
        expected = Finding(item["rule"], item["path"], item["symbol"], item["target"])
        if expected.fingerprint != item["fingerprint"]:
            raise ValueError(f"baseline fingerprint disagrees with scope: {item['id']}")
        root = baseline.resolve().parents[2]
        manifest_path = (root / item["source_manifest"]).resolve()
        if not manifest_path.is_relative_to(root):
            raise ValueError("baseline manifest escapes the repository")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if (
            manifest["base_commit"] != item["source_commit"]
            or manifest["files"].get(item["source_path"]) != item["source_sha256"]
        ):
            raise ValueError(f"baseline source disagrees with recorded manifest: {item['id']}")
        known.add(item["fingerprint"])
    actual = {f.fingerprint for f in findings}
    return (
        [f for f in findings if f.fingerprint not in known],
        [f for f in findings if f.fingerprint in known],
        sorted(known - actual),
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--output", type=Path)
    parser.add_argument(
        "--audit", action="store_true", help="report raw findings without baseline subtraction"
    )
    args = parser.parse_args()
    root = args.root.resolve()
    validate_exception_register(
        root / "docs/architecture/exceptions.toml", datetime.now(timezone.utc).date()
    )
    registry = read_registry(root / "docs/architecture/modules.toml")
    findings = audit(root, registry)
    new, existing, stale = (
        (list(findings), [], [])
        if args.audit
        else classify(findings, root / "docs/architecture/debt-baseline.toml")
    )
    report = {
        "scope": "all Python source imports and registered boundary metadata; not full standard compliance",
        "findings": [asdict(f) | {"fingerprint": f.fingerprint} for f in findings],
        "new": [asdict(f) for f in new],
        "existing_count": len(existing),
        "closed_fingerprints_to_remove": stale,
    }
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    print(
        f"architecture: {len(findings)} raw, {len(existing)} known, {len(new)} new, {len(stale)} resolved baseline records"
    )
    for item in new[:20]:
        print(f"  {item.rule} {item.path}:{item.line} [{item.symbol}] -> {item.target}")
    return 1 if new or stale else 0


if __name__ == "__main__":
    raise SystemExit(main())
