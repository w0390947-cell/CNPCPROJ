"""Run the six frozen Yan'an single-grid cases through the Web job service."""

import argparse
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
from shutil import copyfile, disk_usage
import signal
import subprocess
import sys
from time import sleep
from uuid import uuid4

from oilfield_energy.bootstrap.adapters.research_catalog import freeze_network
from oilfield_energy.bootstrap.adapters.runtime_versions import research_runtime
from oilfield_energy.bootstrap.adapters.single_fleet_input import verify_fleet_profile
from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.bootstrap.research_lab import ResearchLab
from oilfield_energy.job_manager import SimulationJobManager
from oilfield_energy.runtime.job_files import atomic_write_json
from oilfield_energy.workflows.simulation.contracts_job import JobState, JobStatus
from oilfield_energy.modules.studies.contracts import DisturbanceSettings
from oilfield_energy.runtime.job_budget import JobExecutionLimits
from oilfield_energy.runtime.job_lease import JobRootLease
from oilfield_energy.runtime.retention import RetentionPolicy
from oilfield_energy.service import SimulationResult
from oilfield_energy.workflows.research_case.api import editor_energy_events
from oilfield_energy.workflows.research_case.contracts_inventory import NetworkResearchCase


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = ROOT / "results" / "yanan-single-optimized" / "formal-01"
DEFAULT_JOB_HOURS = 24
SOLVE_SECONDS = (180, 600, 1800)
STUDY_START = datetime(2025, 9, 1, tzinfo=timezone(timedelta(hours=8)))
PERIODS = 96
MINUTES = 1440
MANIFEST_VERSION = "yanan-single-optimized-batch-v1"
FILES_TO_ARCHIVE = (
    "request.json", "execution_policy.json", "status.json", "input_provenance.json", "result.json",
)

# The six optimization revisions currently published in the Yan'an Web catalog.
# The source files have been compared to those revisions and travel independently
# of the workstation's mutable catalog.
CASES = (
    ("xinghe", "杏河", "f540084954c85066a630967c9ef5d55e", "6c8d6eff297868afc82af414af5de36d034ef6ca97ff7a26478b9d807b370182"),
    ("huaziping", "化子坪", "b0cb6c1e53c256b4aa4527c4b1bd12bc", "2da3449690e1b3047f5bf525e2da894d3a2cef8a1055aac531c493323840b80d"),
    ("pingqiao", "坪桥", "8c1fe712443c58cda4447217a15fb229", "b82005852e58d926d82ef0a7875af787378307fdf86512a716fdca199c9684e5"),
    ("yushu", "榆树", "2cabc435a4765763b2839fd0af591b64", "59bdafeb48a1194c462d702d4322ba9797205ed2f4b4f437712c700d305254e3"),
    ("shaji", "沙集", "c93801544c315bf881ba8bbdd51ddb7a", "51b81f4f6fdc40d92abb31ffb4777b13783ef2e42af3c5216c0d3f3b45dbcb24"),
    ("xinzhai", "新寨", "c314d4549d605e0fa296632ae3854c1e", "0bf2efaad46ff0cab55c957c3e1456f3d17328d06ebf902d8e4d6f45ff9e0279"),
)


def frozen_cases(directory: Path) -> tuple[list[dict], dict[str, bytes]]:
    rows, inputs = [], {}
    for region, name, case_id, expected in CASES:
        path = directory / f"{region}-day.json"
        case = editor_energy_events(NetworkResearchCase.model_validate_json(path.read_bytes()))
        revision, raw = freeze_network(case)
        profile = case.fleet_profile
        if (
            revision != expected or case.title != f"{name}单微网" or profile is None
            or case.cluster_limits is not None or case.network.members != [region]
            or profile.local_rules is not None or profile.periods != PERIODS
            or profile.step_minutes != 15 or profile.start != STUDY_START
            or profile.start.utcoffset() != STUDY_START.utcoffset()
        ):
            raise ValueError(f"{path.name} 与正式优化算例的冻结版本或时间轴不一致")
        verify_fleet_profile(profile, case.network.regions[0])
        rows.append({
            "region": region.upper(), "title": case.title, "case_id": case_id, "input_sha256": revision,
        })
        inputs[case_id] = raw
    return rows, inputs


def settings(job_hours: float) -> dict:
    limits = JobExecutionLimits(total_seconds=job_hours * 3600)
    return {
        "code_sha256": source_digest(), "runtime_versions": research_runtime(),
        "runner_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
        "job_limits": limits.model_dump(mode="json"),
        "solver": {"formulation": "misocp", "quality_policy": "quality-first-v1",
                   "single_objective": "purchased_energy",
                   "single_solve_seconds": list(SOLVE_SECONDS)},
        "scenario_type": "single_microgrid", "storage_enabled": True,
        "sample_step_seconds": 1, "disturbance": DisturbanceSettings().model_dump(mode="json"),
    }


def load_manifest(output: Path, cases: list[dict], job_hours: float | None) -> dict:
    path = output / "summary.json"
    if not path.exists():
        return {
            "version": MANIFEST_VERSION, "batch_id": uuid4().hex,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "requested_minutes_per_case": MINUTES,
            "configuration": settings(DEFAULT_JOB_HOURS if job_hours is None else job_hours),
            "runs": [{**case, "outcome": "pending"} for case in cases],
        }
    manifest = json.loads(path.read_bytes())
    previous = manifest["configuration"]["job_limits"]["total_seconds"]
    hours = previous / 3600 if job_hours is None else job_hours
    if (
        manifest["version"] != MANIFEST_VERSION or manifest["requested_minutes_per_case"] != MINUTES
        or manifest["configuration"] != settings(hours)
        or [{key: row[key] for key in spec} for row, spec in zip(manifest["runs"], cases, strict=True)] != cases
    ):
        raise ValueError("批次输入、代码、运行环境或求解配置已变化，请使用新的 --output 目录")
    return manifest


def submission(manifest: dict, row: dict) -> dict:
    config = manifest["configuration"]
    return {
        "expected_revision": row["input_sha256"],
        "request": {
            "name": f"{row['title']}优化正式实验 {manifest['batch_id']}",
            "region": row["region"], "steps": PERIODS,
            **{key: config[key] for key in (
                "scenario_type", "storage_enabled", "sample_step_seconds", "disturbance", "solver",
            )},
        },
    }


def archive_file(source: Path, target: Path) -> None:
    if target.is_file() and os.path.samefile(source, target):
        return
    temporary = target.with_name(f".{target.name}.tmp")
    temporary.unlink(missing_ok=True)
    try:
        try:
            os.link(source, temporary)
        except OSError:
            copyfile(source, temporary)
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def collect_result(
    lab: ResearchLab, sources: Path, archive: Path, row: dict, status: JobStatus, configuration: dict,
) -> None:
    frozen = lab.record(status.simulation_id, local_editor=True)
    if (
        (frozen["case_id"], frozen["revision"]) != (row["case_id"], row["input_sha256"])
        or frozen["code_sha256"] != configuration["code_sha256"]
        or frozen["runtime_versions"] != configuration["runtime_versions"]
    ):
        raise ValueError(f"{row['title']}的任务与批次冻结环境不一致")
    archive.mkdir(parents=True, exist_ok=True)
    for filename in FILES_TO_ARCHIVE:
        path = sources / filename
        if path.is_file() and (filename != "result.json" or status.result_available):
            archive_file(path, archive / filename)

    if status.state != JobState.SUCCEEDED or not status.result_available:
        rolling = status.rolling
        row.update(
            outcome=status.state.value, error_code=status.error_code, reason=status.error_message,
            completed_minutes=rolling.completed_windows * 15 if rolling else None,
            coverage_basis="last_published_rolling_progress" if rolling else None,
        )
        return

    result = SimulationResult.model_validate_json((archive / "result.json").read_bytes())
    lab.verify_fleet_result(status.simulation_id, result, row["case_id"], row["input_sha256"])
    execution = result.single_execution
    if execution is None or execution.total_minutes != MINUTES:
        raise ValueError(f"{row['title']}的结果缺少全天单微网执行证据")
    bill = result.execution_bill
    daily_pf = result.daily_power_factor
    row.update(
        outcome="complete" if execution.completed_minutes == MINUTES else "incomplete",
        completed_minutes=execution.completed_minutes, coverage_basis="single_execution",
        execution_status=execution.status, overall_passed=result.executive_summary.overall_passed,
        reason=execution.reason or None, metered_minutes=bill.metered_minutes if bill else None,
        full_period_cost_cny=bill.full_period_cost_cny if bill else None,
        full_period_purchased_mwh=bill.full_period_purchased_mwh if bill else None,
        comparison_input_sha256=bill.comparison_input_sha256 if bill else None,
        daily_power_factor={line.line.branch_id: line.status for line in daily_pf.rows} if daily_pf else None,
    )


def run_one(jobs: SimulationJobManager, lab: ResearchLab, output: Path, manifest: dict, row: dict) -> None:
    body = submission(manifest, row)
    summary = output / "summary.json"
    case_folder = output / row["region"].lower()
    case_folder.mkdir(exist_ok=True)
    if "simulation_id" not in row:
        matches = [item for item in jobs.research_runs(local_editor=True) if item.name == body["request"]["name"]]
        if len(matches) > 1:
            raise ValueError(f"{row['title']}有多个同名批次任务，请核对归档")
        atomic_write_json(case_folder / "submission.json", body)
        if matches:
            admitted = matches[0]
        else:
            admitted = JobStatus.model_validate(lab.submit_case(
                row["case_id"], json.dumps(body).encode("utf-8"), local_editor=True,
            ))
        row.update(simulation_id=admitted.simulation_id, outcome="submitted")
        atomic_write_json(summary, manifest)
    job_id = row["simulation_id"]
    if not isinstance(job_id, str) or len(job_id) != 32 or any(char not in "0123456789abcdef" for char in job_id):
        raise ValueError(f"{row['title']}的任务编号无效")
    print(f"{row['title']} · {job_id}", flush=True)
    previous = None
    while True:
        jobs.tick()
        status = jobs.get(job_id)
        if status.state not in (JobState.QUEUED, JobState.RUNNING):
            break
        progress = (status.stage_label, status.rolling)
        if progress != previous:
            rolling = status.rolling
            coverage = f" · 已完成 {rolling.completed_windows * 15}/{MINUTES} 分钟" if rolling else ""
            row["job_state"] = status.state.value
            if rolling:
                row.update(
                    completed_minutes=rolling.completed_windows * 15,
                    coverage_basis="last_published_rolling_progress",
                )
            atomic_write_json(summary, manifest)
            print(f"  {status.stage_label or status.state.value}{coverage}", flush=True)
            previous = progress
        sleep(1)
    row["job_state"] = status.state.value
    source = jobs.root / job_id
    collect_result(lab, source, case_folder, row, status, manifest["configuration"])
    atomic_write_json(summary, manifest)
    print(f"  {row['outcome']} · {row.get('completed_minutes')}/{MINUTES} 分钟", flush=True)


def run_batch(output: Path, cases: list[dict], inputs: dict[str, bytes], job_hours: float | None) -> int:
    output.mkdir(parents=True, exist_ok=True)
    lease = JobRootLease(output)
    try:
        manifest = load_manifest(output, cases, job_hours)
        atomic_write_json(output / "summary.json", manifest)
        print(f"结果目录 {output} · 可用磁盘 {disk_usage(output).free / 2**30:.1f} GiB", flush=True)
        if any(row["outcome"] in {"pending", "submitted"} for row in manifest["runs"]):
            limits = JobExecutionLimits.model_validate(manifest["configuration"]["job_limits"])
            jobs = SimulationJobManager(
                output / "web-jobs", execution_limits=limits,
                retention=RetentionPolicy(max_age_seconds=30 * 86400, max_bytes=100_000_000_000),
            )
            try:
                lab = ResearchLab(output / "research-versions", jobs)
                for case in cases:
                    case_id = case["case_id"]
                    if lab.catalog.network_case(case_id) is None:
                        lab.create_case(case_id, inputs[case_id], composed=False, local_editor=True)
                    if lab.catalog.digest(case_id) != case["input_sha256"]:
                        raise ValueError(f"{case['title']}的批次算例库版本已变化")
                for row in manifest["runs"]:
                    if row["outcome"] in {"pending", "submitted"}:
                        if source_digest() != manifest["configuration"]["code_sha256"]:
                            raise ValueError("计算代码在批次中已变化")
                        run_one(jobs, lab, output, manifest, row)
            finally:
                jobs.close()
        complete = sum(row["outcome"] == "complete" for row in manifest["runs"])
        print(f"全天执行 {complete}/{len(cases)}；汇总 {output / 'summary.json'}", flush=True)
        return 0 if complete == len(cases) else 1
    finally:
        lease.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--job-hours", type=float, help="total hours per case; new batches default to 24")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="verify all six frozen cases without submitting")
    mode.add_argument("--background", action="store_true", help="detach from the Ubuntu terminal")
    args = parser.parse_args()
    output = args.output.resolve()
    try:
        cases, inputs = frozen_cases(ROOT / "configs" / "cases")
        manifest = load_manifest(output, cases, args.job_hours)
        hours = manifest["configuration"]["job_limits"]["total_seconds"] / 3600
        if args.check:
            for case in cases:
                print(case["title"], case["input_sha256"])
            print(f"预检通过 · {MINUTES} 分钟/算例 · 1 秒采样 · {hours:g} 小时/任务")
            return 0
        if args.background:
            if os.name != "posix":
                parser.error("--background is intended for the Ubuntu workstation")
            output.mkdir(parents=True, exist_ok=True)
            log = output / "batch.log"
            command = [sys.executable, "-B", "-m", "tools.run_yanan_optimized_cases",
                       "--output", str(output), "--job-hours", str(hours)]
            with log.open("ab") as stream:
                process = subprocess.Popen(command, cwd=ROOT, stdin=subprocess.DEVNULL,
                                           stdout=stream, stderr=subprocess.STDOUT, start_new_session=True)
            print(f"批次后台进程 {process.pid} · 日志 {log}")
            return 0
        if os.name == "posix":
            signal.signal(signal.SIGTERM, interrupt)
        return run_batch(output, cases, inputs, args.job_hours)
    except KeyboardInterrupt:
        print("批次已停止。已保存的任务编号和结果可通过同一输出目录复核。", file=sys.stderr, flush=True)
        return 130
    except (OSError, ValueError, RuntimeError, KeyError) as exc:
        print(f"批次停止 · {exc}", file=sys.stderr, flush=True)
        return 1


def interrupt(_signal, _frame) -> None:
    raise KeyboardInterrupt


if __name__ == "__main__":
    raise SystemExit(main())
