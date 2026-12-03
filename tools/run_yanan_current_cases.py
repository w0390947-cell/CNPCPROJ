"""Run the six saved Yan'an current-operation studies via the local Web API."""

import argparse
import json
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from time import monotonic, sleep
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener

ROOT = Path(__file__).resolve().parents[1]
API = "http://127.0.0.1:8000"
HTTP = build_opener(ProxyHandler({}))
REGIONS = {
    "HUAZIPING": "化子坪",
    "PINGQIAO": "坪桥",
    "XINZHAI": "新寨",
    "XINGHE": "杏河",
    "YUSHU": "榆树",
    "SHAJI": "沙集",
}
PERIODS, PERIOD_MINUTES, SAMPLE_SECONDS = 96, 15, 1
DAY_MINUTES = PERIODS * PERIOD_MINUTES
DISTURBANCE = {
    "seed": 20261110,
    "correlation_seconds": 30,
    "load_fraction": 0.002,
    "renewable_fraction": 0.01,
}
DONE = {"succeeded", "failed", "cancelled", "interrupted"}
SUCCESS = {"complete", "complete_with_warnings"}
EVENT_KEYS = (
    "events",
    "execution_events",
    "storage_energy_events",
    "device_command_events",
)


class BatchError(RuntimeError):
    pass


class ApiError(BatchError):
    def __init__(self, status, path, detail):
        self.status = status
        super().__init__(f"HTTP {status} {path} {detail}")


def api(path, payload=None):
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    req = Request(API + path, data=data, headers={"Content-Type": "application/json"})
    try:
        with HTTP.open(req, timeout=60) as response:
            return json.load(response)
    except HTTPError as exc:
        detail = exc.read(4096).decode("utf-8", errors="replace")
        raise ApiError(exc.code, path, detail) from exc


def save_json(path, data, *, compact=False):
    temporary = path.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8", newline="\n") as stream:
        json.dump(
            data,
            stream,
            ensure_ascii=False,
            allow_nan=False,
            indent=None if compact else 2,
        )
        stream.write("\n")
    temporary.replace(path)


def ensure_backend(output):
    try:
        health = api("/api/health")
    except URLError as exc:
        if not isinstance(exc.reason, ConnectionRefusedError):
            raise
    else:
        if health.get("status") != "ok":
            raise BatchError(f"后端健康检查未通过（{health}）")
        return

    log = output / "backend.log"
    windows_flags = (
        subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        if sys.platform == "win32"
        else 0
    )
    with log.open("wb") as stream:
        process = subprocess.Popen(
            [sys.executable, "-B", "-m", "oilfield_energy.web_api"],
            cwd=ROOT,
            stdin=subprocess.DEVNULL,
            stdout=stream,
            stderr=subprocess.STDOUT,
            creationflags=windows_flags,
            start_new_session=sys.platform != "win32",
        )
    print(f"正在启动 Web 后端（PID {process.pid}），日志 {log}", flush=True)
    deadline = monotonic() + 60
    while process.poll() is None and monotonic() < deadline:
        try:
            if api("/api/health").get("status") == "ok":
                return
        except URLError as exc:
            if not isinstance(exc.reason, ConnectionRefusedError):
                raise
        sleep(1)
    raise BatchError(f"后端启动失败或尚未就绪，请查看 {log}")


def case_details(catalog, title, region, rules):
    matches = [entry for entry in catalog if entry["title"] == title]
    if len(matches) != 1:
        raise BatchError(f"算例目录应有且只有一个「{title}」")
    entry = matches[0]
    if (
        entry.get("regions") != [region]
        or entry.get("operating_rules") != rules
        or not entry.get("fixed_profile")
        or entry.get("intervals") != PERIODS
        or entry.get("interval_minutes") != PERIOD_MINUTES
    ):
        raise BatchError(f"「{title}」的区域、运行规则或全天时段与实验要求不一致")
    revision = entry["input_sha256"]
    pinned = api(f"/api/research/cases/{entry['case_id']}/draft?revision={revision}")
    if pinned["input_sha256"] != revision:
        raise BatchError(f"「{title}」的输入版本与目录不一致")
    return entry, pinned["case"]


def common_case_inputs(case):
    profile = case["fleet_profile"]
    return (
        {
            key: value
            for key, value in profile.items()
            if key not in {"assumptions", "local_rules"}
        },
        *(case.get(key) for key in EVENT_KEYS),
    )


def plan_batch(batch_name):
    catalog = api("/api/research/cases?cluster=false")["cases"]
    planned = []
    start = None
    for region, label in REGIONS.items():
        base_title = f"{label}单微网"
        current, current_case = case_details(
            catalog, f"{base_title}（现行运行对照）", region, "local-pv-v1"
        )
        optimized, optimized_case = case_details(catalog, base_title, region, None)
        clock = datetime.fromisoformat(current["start"]).astimezone(
            timezone(timedelta(hours=8))
        )
        if (start is not None and start != clock) or any(
            (clock.hour, clock.minute, clock.second, clock.microsecond)
        ):
            raise BatchError(f"「{base_title}」的仿真起点未对齐北京时自然日")
        start = clock
        if common_case_inputs(current_case) != common_case_inputs(optimized_case):
            raise BatchError(f"「{base_title}」的现行版与优化版共同输入不一致")
        body = {
            "expected_revision": current["input_sha256"],
            "request": {
                "name": f"{label}单微网现行版正式实验 {batch_name}",
                "scenario_type": "single_microgrid",
                "region": region,
                "steps": PERIODS,
                "storage_enabled": True,
                "sample_step_seconds": SAMPLE_SECONDS,
                "disturbance": DISTURBANCE,
            },
        }
        planned.append(
            {
                "region": region,
                "title": current["title"],
                "start": clock.isoformat(),
                "case_id": current["case_id"],
                "input_sha256": current["input_sha256"],
                "optimized_case_id": optimized["case_id"],
                "optimized_input_sha256": optimized["input_sha256"],
                "submission": body,
                "outcome": "pending",
            }
        )
    return planned


def wait_for_job(job_id, label):
    deadline = (
        monotonic() + 3700
    )  # The local server admits up to 3,600 seconds per job.
    next_progress = 0.0
    while monotonic() < deadline:
        try:
            status = api(f"/api/simulations/{job_id}")
        except (URLError, TimeoutError) as exc:
            if monotonic() >= next_progress:
                print(f"{label} · 暂时无法读取状态（{exc}）", flush=True)
                next_progress = monotonic() + 30
        else:
            if status["state"] in DONE:
                return status
            if monotonic() >= next_progress:
                print(
                    f"{label} · {status.get('stage_label') or status['state']}",
                    flush=True,
                )
                next_progress = monotonic() + 30
        sleep(3)
    raise BatchError(f"任务 {job_id} 在等待时限内未返回终态，编号已保存，可在 Web 查看")


def summarize(result, frozen, run):
    request = result["request"]
    evidence = result["local_operation"]
    metadata = result["metadata"]
    region = run["region"]
    wanted = run["submission"]["request"]
    if (
        any(
            request.get(key) != wanted[key]
            for key in (
                "scenario_type",
                "region",
                "steps",
                "storage_enabled",
                "sample_step_seconds",
                "disturbance",
            )
        )
        or metadata["formulation"] != "local_operating_rules"
        or metadata.get("research_run")
        != {
            "simulation_id": run["simulation_id"],
            "case_id": run["case_id"],
            "case_revision": run["input_sha256"],
        }
        or metadata["dataset_sha256"] != frozen["profile_sha256"]
        or set(evidence["regions"]) != {region}
        or evidence["sample_seconds"] != SAMPLE_SECONDS
        or evidence["requested_minutes"] != DAY_MINUTES
        or datetime.fromisoformat(evidence["start"])
        != datetime.fromisoformat(run["start"])
    ):
        raise BatchError("结果的算例、版本、时段或采样设置与提交记录不一致")
    bill = result["execution_bill"]
    security = result["execution_network"]
    daily_pf = result["daily_power_factor"]
    checks = security["checks"]
    rows = daily_pf["rows"]
    completed = len(evidence["regions"][region])
    executed = completed == DAY_MINUTES and not evidence["failure"]
    metered = (
        bill["metered_minutes"] == DAY_MINUTES
        and bill["full_period_purchased_mwh"] is not None
        and bill["full_period_cost_cny"] is not None
    )
    assessed = (
        security["basis"] == "sampled_ac_points"
        and security["missing_point_minutes"] == 0
        and all(row["assessed_minutes"] == DAY_MINUTES for row in checks)
    )
    line_covered = bool(rows) and all(
        row["status"] == "open" or row["metered_minutes"] == DAY_MINUTES for row in rows
    )
    warnings = any(row["violation_minutes"] for row in checks) or any(
        row["status"] == "violated" for row in rows
    )
    complete = executed and metered and assessed and line_covered
    return {
        "outcome": ("complete_with_warnings" if warnings else "complete")
        if complete
        else "incomplete",
        "completed_minutes": completed,
        "metered_minutes": bill["metered_minutes"],
        "pcc_import_mwh": bill["full_period_purchased_mwh"],
        "cost_cny": bill["full_period_cost_cny"],
        "metered_charges": bill["metered_charges"],
        "comparison_input_sha256": bill["comparison_input_sha256"],
        "point_checks": checks,
        "missing_point_minutes": security["missing_point_minutes"],
        "network_stop": security["stop"],
        "daily_power_factor": rows,
        "execution_failure": evidence["failure"],
        "complete_execution": executed,
        "complete_metering": metered,
        "complete_point_assessment": assessed,
        "complete_line_metering": line_covered,
    }


def run_case(run, output, checkpoint):
    folder = output / run["region"].lower()
    folder.mkdir()
    save_json(folder / "submission.json", run["submission"])
    run["outcome"] = "submission_unconfirmed"
    checkpoint()
    try:
        accepted = api(f"/api/research/cases/{run['case_id']}/runs", run["submission"])
    except ApiError as exc:
        if 400 <= exc.status < 500:
            run["outcome"] = "submission_rejected"
        raise
    job_id = accepted["simulation_id"]
    if not re.fullmatch(r"[0-9a-f]{32}", job_id):
        raise BatchError("后端未返回有效任务编号")
    run.update(simulation_id=job_id, outcome="submitted")
    checkpoint()
    save_json(folder / "accepted.json", accepted)
    print(f"{run['title']} · 任务 {job_id}", flush=True)
    collect_case(run, output)


def collect_case(run, output):
    job_id = run["simulation_id"]
    if run["region"] not in REGIONS or not re.fullmatch(r"[0-9a-f]{32}", job_id):
        raise BatchError("归档记录中的区域或任务编号无效")
    folder = output / run["region"].lower()
    status = wait_for_job(job_id, run["title"])
    run["job_state"] = status["state"]
    save_json(folder / "status.json", status)
    result = None
    if status["result_available"]:
        query = urlencode(
            {"case_id": run["case_id"], "case_revision": run["input_sha256"]}
        )
        result = api(f"/api/simulations/{job_id}/result?{query}")
        save_json(folder / "result.json", result, compact=True)
    frozen = api(f"/api/research/runs/{job_id}/input")
    save_json(folder / "frozen-input.json", frozen, compact=True)
    if (frozen["case_id"], frozen["revision"]) != (run["case_id"], run["input_sha256"]):
        raise BatchError("冻结输入与选定算例版本不一致")
    run.pop("error", None)
    if result:
        run.update(summarize(result, frozen, run))
    if status["state"] != "succeeded" or result is None:
        run.update(
            outcome="job_failed", error=status.get("error_message") or status["state"]
        )


def main():
    for stream in (sys.stdout, sys.stderr):
        if not stream.isatty():
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--output", type=Path, help="new directory for this batch")
    mode.add_argument(
        "--collect",
        type=Path,
        help="recover archives for existing job IDs without rerunning",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="check and record the plan without submitting",
    )
    args = parser.parse_args()
    if args.check and args.collect:
        parser.error("--check cannot be used with --collect")
    batch_name = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    output = (
        args.collect
        or args.output
        or ROOT / "results" / "yanan-single-current" / batch_name
    )
    try:
        if args.collect is None:
            output.mkdir(parents=True)
        ensure_backend(output)
        summary = (
            json.loads((output / "summary.json").read_bytes())
            if args.collect
            else {
                "batch": batch_name,
                "sampling_seconds": SAMPLE_SECONDS,
                "requested_minutes_per_region": DAY_MINUTES,
                "runs": plan_batch(batch_name),
            }
        )
        runs = summary["runs"]
    except (BatchError, OSError, ValueError, KeyError) as exc:
        print(f"批次启动失败 · {exc}", file=sys.stderr, flush=True)
        return 1

    def checkpoint():
        save_json(output / "summary.json", summary)

    checkpoint()
    print(
        f"六个算例版本已核对 · 每区 {DAY_MINUTES} 分钟 · 步长 {SAMPLE_SECONDS} 秒 · {output.resolve()}",
        flush=True,
    )
    if args.check:
        return 0
    for run in runs:
        if args.collect and ("simulation_id" not in run or run["outcome"] in SUCCESS):
            continue
        try:
            if args.collect:
                collect_case(run, output)
            else:
                run_case(run, output, checkpoint)
        except (BatchError, OSError, ValueError, KeyError) as exc:
            uncertain = run["outcome"] == "submission_unconfirmed" or (
                "simulation_id" in run and "job_state" not in run
            )
            if not uncertain and run["outcome"] != "submission_rejected":
                run["outcome"] = "collection_error"
            run["error"] = str(exc)
        checkpoint()
        print(
            f"{run['title']} · {run['outcome']} · {run.get('completed_minutes', '—')}/{DAY_MINUTES} 分钟",
            flush=True,
        )
        if run["outcome"] == "submission_unconfirmed" or (
            run["outcome"] == "submitted" and "job_state" not in run
        ):
            print(
                "任务受理或终态未确认，暂停后续提交。请用批次记录核对 Web 运行状态。",
                flush=True,
            )
            break
    complete = sum(run["outcome"] in SUCCESS for run in runs)
    print(
        f"完整归档 {complete}/{len(runs)} · {output.resolve() / 'summary.json'}",
        flush=True,
    )
    return 0 if complete == len(runs) else 1


if __name__ == "__main__":
    raise SystemExit(main())
