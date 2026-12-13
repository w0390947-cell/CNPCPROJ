"""Export license metadata and notices from the installed release environment."""

import json
from argparse import ArgumentParser
from hashlib import sha256
from importlib.metadata import Distribution, distributions
from pathlib import Path


def _license_record(distribution: Distribution) -> dict[str, object]:
    metadata = distribution.metadata
    notices = {}
    for entry in distribution.files or ():
        parts = entry.parts
        if not parts or not parts[0].endswith(".dist-info"):
            continue
        if "licenses" in parts[1:] or parts[-1].casefold().startswith(
            ("license", "copying", "notice")
        ):
            data = entry.read_binary()
            notices[entry.as_posix()] = sha256(data).hexdigest()
    return {
        "name": metadata["Name"],
        "version": distribution.version,
        "license_expression": metadata.get("License-Expression"),
        "license_classifiers": [
            item for item in metadata.get_all("Classifier", ()) if item.startswith("License :: ")
        ],
        "legacy_license": metadata.get("License"),
        "notice_sha256": notices,
    }


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    target: Path = args.destination
    packages = [
        _license_record(distribution)
        for distribution in sorted(distributions(), key=lambda row: row.metadata["Name"].casefold())
    ]
    target.write_text(
        json.dumps({"packages": packages}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
