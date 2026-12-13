"""Verify a checkout's research cases without publishing defaults or touching live data."""

import argparse
import json
import re
import sqlite3
from contextlib import closing
from hashlib import sha256
from pathlib import Path

from oilfield_energy.workflows.research_case.contracts import ResearchCase
from oilfield_energy.workflows.research_case.contracts_hour import (
    HourStudyInput,
    HourStudyResult,
)
from oilfield_energy.workflows.research_case.contracts_inventory import (
    NetworkResearchCase,
)


def verify(directory: Path) -> dict[str, int | str]:
    path = directory / "cases.sqlite3"
    with path.open("rb") as stream:
        if stream.read(16) != b"SQLite format 3\x00":
            raise ValueError(
                "未找到完整的 SQLite 文件。请检查 Git LFS 下载和文件格式。"
            )
    for suffix in ("-wal", "-journal"):
        sidecar = path.with_name(path.name + suffix)
        if sidecar.exists() and sidecar.stat().st_size:
            raise ValueError(
                f"仍有数据库日志 {sidecar}，请停止写入并通过 SQLite 完成事务后重试"
            )
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("SQLite 完整性检查失败")
        if db.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("算例库存在失效外键")
        index = dict(db.execute("SELECT case_id,regions FROM network_case_index"))
        revisions = set(
            db.execute(
                "SELECT case_id,input_sha256 FROM cases JOIN network_case_index USING(case_id) "
                "UNION SELECT case_id,input_sha256 FROM network_case_archive"
            )
        )
        current = archives = links = 0
        for key, digest, raw, live in db.execute(
            "SELECT case_id,input_sha256,payload,1 FROM cases UNION ALL "
            "SELECT case_id,input_sha256,payload,0 FROM network_case_archive"
        ):
            if sha256(raw).hexdigest() != digest:
                raise ValueError(f"输入摘要不符 {key} {digest}")
            current += live
            archives += 1 - live
            if live and key not in index:
                ResearchCase.model_validate_json(raw)
                continue
            case = NetworkResearchCase.model_validate_json(raw)
            if live and list(case.network.members) != json.loads(index[key]):
                raise ValueError(f"区域索引不符 {key}")
            for member in case.member_cases:
                if (member.case_id, member.input_sha256) not in revisions:
                    raise ValueError(f"集群 {key} 缺少成员版本 {member.input_sha256}")
                links += 1
        for digest, raw in db.execute(
            "SELECT input_sha256,payload FROM member_inputs UNION ALL "
            "SELECT input_sha256,payload FROM legacy_case_archive"
        ):
            if sha256(raw).hexdigest() != digest:
                raise ValueError(f"旧版输入摘要不符 {digest}")
            ResearchCase.model_validate_json(raw)
        if not current:
            raise ValueError("算例库为空")
        database_hash = sha256(path.read_bytes()).hexdigest()
    recipes = 0
    for recipe in directory.glob("*.json"):
        if re.fullmatch("[a-f0-9]{64}", recipe.stem):
            raw = recipe.read_bytes()
            if sha256(raw).hexdigest() != recipe.stem:
                raise ValueError(f"配方摘要不符 {recipe}")
            ResearchCase.model_validate_json(raw)
            recipes += 1
    hours = legacy_hours = 0
    for folder in (directory / "hourly").glob("*"):
        if not folder.is_dir():
            continue
        for revision in folder.iterdir():
            if not revision.is_dir() or not re.fullmatch("[a-f0-9]{64}", revision.name):
                continue
            raw = (revision / "inputs.json").read_bytes()
            study = HourStudyInput.model_validate_json(raw)
            record = json.loads((revision / "result.json").read_bytes())
            # The earliest v1 archive has unit traces only. Reconstruct totals
            # for validation in memory, never rewrite evidence or the active input.
            if record.get("schema_version") == "research-hour-result-v1" and not (
                {"wind_mw", "pv_mw"} & record.keys()
            ):
                traces = record["renewable_mw"]
                if set(traces) != {r.id for r in (*study.wind, *study.pv)}:
                    raise ValueError(f"小时出力与设备不符 {revision}")
                for kind, devices in (("wind", study.wind), ("pv", study.pv)):
                    record[kind + "_mw"] = [
                        sum(traces[r.id][k] for r in devices) for k in range(4)
                    ]
                legacy_hours += 1
            result = HourStudyResult.model_validate(record)
            if not (
                study.source_case_id == result.case_id == folder.name
                and study.source_input_sha256 == result.source_input_sha256
                and (folder.name, result.source_input_sha256) in revisions
                and sha256(raw).hexdigest()
                == revision.name
                == result.study_input_sha256
            ):
                raise ValueError(f"小时输入与版本不符 {revision}")
            hours += 1
        accepted = folder / "current.json"
        if accepted.is_file():
            latest = HourStudyResult.model_validate_json(accepted.read_bytes())
            archived = folder / latest.study_input_sha256 / "result.json"
            if (
                not latest.passed
                or HourStudyResult.model_validate_json(archived.read_bytes()) != latest
            ):
                raise ValueError(f"小时验证结果不符 {accepted}")
    return dict(
        current=current,
        archived=archives,
        member_links=links,
        recipes=recipes,
        hourly=hours,
        legacy_hourly=legacy_hours,
        sha256=database_hash,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--catalog", type=Path, default=Path("artifacts/research-versions")
    )
    try:
        print(json.dumps(verify(parser.parse_args().catalog), indent=2))
    except (OSError, ValueError, sqlite3.Error) as error:
        raise SystemExit(str(error)) from error
