"""Command-line argument and exit-code handling for optimization studies."""

import argparse
from pathlib import Path

from ..bootstrap.adapters.cli_studies import (
    run,
    run_cluster,
    run_field_audit,
    run_hierarchy,
    run_network_scenario_suite,
)
from ..bootstrap.adapters.cluster_study import ClusterBatchLimits, run_cluster_batch


def main() -> None:
    parser = argparse.ArgumentParser(description="Oilfield source-grid-load-storage optimization")
    parser.add_argument(
        "command",
        nargs="?",
        default="run",
        choices=[
            "run",
            "cluster",
            "cluster-batch",
            "hierarchical",
            "field-audit",
            "network-scenarios",
            "compare-power-flow",
            "field-power-flow",
        ],
    )
    parser.add_argument(
        "--steps",
        type=int,
        default=96,
        help="for run: single-grid quarter-hour intervals and cluster full-day points; 96 covers one day",
    )
    parser.add_argument("--output", type=Path, default=Path("results"))
    parser.add_argument(
        "--input",
        type=Path,
        help="JSON request for cluster/compare-power-flow/field-power-flow, or request array for cluster-batch",
    )
    parser.add_argument("--at", help="field-power-flow target ISO timestamp with timezone")
    parser.add_argument(
        "--demo",
        action="store_true",
        help="explicitly allow synthetic field-power-flow demo inputs",
    )
    parser.add_argument(
        "--time-limit",
        type=float,
        default=180.0,
        help="seconds per solver call for cluster and network studies; single-grid budgets are managed",
    )
    parser.add_argument(
        "--job-deadline",
        type=float,
        help="total elapsed seconds for cluster, hierarchical, or all cases in cluster-batch (default 3600)",
    )
    parser.add_argument(
        "--short-circuit-workbook",
        type=Path,
        default=Path("母线容量、阻抗.xlsx"),
        help="project-party bus short-circuit workbook",
    )
    parser.add_argument(
        "--line-load-workbook",
        type=Path,
        default=Path("线路负荷统计0901.xlsx"),
        help="project-party line/load history workbook",
    )
    args = parser.parse_args()
    if args.job_deadline is not None and args.command not in {
        "cluster",
        "hierarchical",
        "cluster-batch",
    }:
        parser.error("--job-deadline applies to cluster, hierarchical and cluster-batch")
    budget = (
        ClusterBatchLimits()
        if args.job_deadline is None
        else ClusterBatchLimits(total_seconds=args.job_deadline)
    )
    if args.command == "field-power-flow":
        if args.input is None:
            parser.error("field-power-flow requires --input")
        from ..bootstrap.adapters.field_snapshot import run_field_power_flow_file

        raise SystemExit(
            run_field_power_flow_file(args.input, args.output, demo=args.demo, at=args.at)
        )
    elif args.command == "compare-power-flow":
        if args.input is None:
            parser.error("compare-power-flow requires --input")
        from ..bootstrap.adapters.fixed_state_comparison import run_comparison_file

        try:
            exit_code = run_comparison_file(args.input, args.output)
        except (ValueError, OSError) as exc:
            parser.exit(2, f"Fixed-state comparison input/output error: {exc}\n")
        raise SystemExit(exit_code)
    elif args.command == "cluster-batch":
        if args.input is None:
            parser.error("cluster-batch requires --input containing a JSON request array")
        if not run_cluster_batch(args.input, args.output, limits=budget):
            raise SystemExit(1)
    elif args.command == "cluster":
        run_cluster(
            args.steps,
            args.output,
            args.time_limit,
            request_file=args.input,
            total_seconds=budget.total_seconds,
        )
    elif args.command == "hierarchical":
        run_hierarchy(args.steps, args.output, args.time_limit, total_seconds=budget.total_seconds)
    elif args.command == "network-scenarios":
        run_network_scenario_suite(args.steps, args.output, args.time_limit)
    elif args.command == "field-audit":
        run_field_audit(
            args.output,
            args.short_circuit_workbook,
            args.line_load_workbook,
        )
    else:
        run(args.steps, args.output, args.time_limit)


if __name__ == "__main__":
    main()
