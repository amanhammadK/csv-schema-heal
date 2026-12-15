"""Command-line interface for csv-schema-heal."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from csv_schema_heal.healer import PACKAGE_VERSION, CSVHealer
from csv_schema_heal.profiler import CSVProfiler
from csv_schema_heal.reporter import (
    format_healing_text,
    format_profile_text,
    format_validation_text,
)
from csv_schema_heal.schema import (
    SUPPORTED_DATE_ORDERS,
    SUPPORTED_DEDUP_STRATEGIES,
    SUPPORTED_HEADER_MODES,
    SUPPORTED_PERCENT_MODES,
    SUPPORTED_RAGGED_POLICIES,
    SchemaError,
    load_contract,
    save_contract,
)
from csv_schema_heal.toml_compat import dumps_toml
from csv_schema_heal.validator import CSVValidator


def _parse_csv_list(raw: str | None) -> list[str] | None:
    if not raw:
        return None
    items = [item.strip() for item in raw.split(",") if item.strip()]
    return items or None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="csv-schema-heal",
        description=(
            "Deterministic CSV profiler, schema contract validator, and reproducible "
            "data-healing CLI with full audit trail."
        ),
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {PACKAGE_VERSION}",
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    # --- profile ---
    p_profile = subparsers.add_parser(
        "profile",
        help="Inspect encoding, delimiter, ragged rows, null tokens, and inferred column types.",
    )
    p_profile.add_argument("input", help="Path to input CSV file")
    p_profile.add_argument("--delimiter", help="Override CSV delimiter (auto-detected by default)")
    p_profile.add_argument("--encoding", help="Override input text encoding")
    p_profile.add_argument(
        "--header-mode",
        choices=sorted(SUPPORTED_HEADER_MODES),
        default="strip",
        help="Header normalization strategy (default: strip)",
    )
    p_profile.add_argument(
        "--date-order",
        choices=sorted(SUPPORTED_DATE_ORDERS),
        default="mdy",
        help="Ambiguous numeric date order: mdy or dmy (default: mdy)",
    )
    p_profile.add_argument("--json", action="store_true", help="Emit machine-readable JSON")
    p_profile.add_argument("-o", "--output", help="Write profile output to file instead of stdout")

    # --- infer ---
    p_infer = subparsers.add_parser(
        "infer",
        help="Infer a JSON or TOML schema contract from a CSV file.",
    )
    p_infer.add_argument("input", help="Path to input CSV file")
    p_infer.add_argument("-o", "--output", help="Write inferred contract to this file")
    p_infer.add_argument(
        "--format",
        choices=("json", "toml"),
        help="Contract format (inferred from --output extension or defaults to json)",
    )
    p_infer.add_argument("--delimiter", help="Override CSV delimiter")
    p_infer.add_argument("--encoding", help="Override input text encoding")
    p_infer.add_argument(
        "--header-mode",
        choices=sorted(SUPPORTED_HEADER_MODES),
        default="strip",
        help="Header normalization strategy (default: strip)",
    )
    p_infer.add_argument(
        "--date-order",
        choices=sorted(SUPPORTED_DATE_ORDERS),
        default="mdy",
        help="Ambiguous numeric date order (default: mdy)",
    )
    p_infer.add_argument(
        "--percent-mode",
        choices=sorted(SUPPORTED_PERCENT_MODES),
        default="ratio",
        help="Percent coercion mode: ratio (45%% -> 0.45) or number (45%% -> 45)",
    )
    p_infer.add_argument(
        "--key-columns",
        help="Comma-separated key columns for duplicate detection/resolution",
    )
    p_infer.add_argument(
        "--dedup-strategy",
        choices=sorted(SUPPORTED_DEDUP_STRATEGIES),
        default="none",
        help="Duplicate resolution strategy (default: none)",
    )
    p_infer.add_argument(
        "--ragged-policy",
        choices=sorted(SUPPORTED_RAGGED_POLICIES),
        default="pad_truncate",
        help="Ragged row repair policy (default: pad_truncate)",
    )

    # --- validate ---
    p_val = subparsers.add_parser(
        "validate",
        help="Validate a CSV file against a JSON or TOML schema contract (exit 1 on violations).",
    )
    p_val.add_argument("input", help="Path to CSV file to validate")
    p_val.add_argument("-s", "--schema", required=True, help="Path to JSON or TOML schema contract")
    p_val.add_argument("--delimiter", help="Override CSV delimiter")
    p_val.add_argument("--encoding", help="Override input text encoding")
    p_val.add_argument(
        "--lenient",
        action="store_true",
        help="Allow coercible non-canonical formats (check only structural/uncoercible errors)",
    )
    p_val.add_argument(
        "--max-issues",
        type=int,
        default=50,
        help="Maximum issues shown in plain-text output (default: 50)",
    )
    p_val.add_argument("--json", action="store_true", help="Emit machine-readable JSON report")

    # --- heal ---
    p_heal = subparsers.add_parser(
        "heal",
        help="Deterministically repair a CSV file and emit a JSON healing receipt.",
    )
    p_heal.add_argument("input", help="Path to messy input CSV file")
    p_heal.add_argument("-o", "--output", required=True, help="Path for healed UTF-8 CSV output")
    p_heal.add_argument(
        "-s",
        "--schema",
        help="Optional path to explicit JSON or TOML schema contract (inferred if omitted)",
    )
    p_heal.add_argument(
        "-r",
        "--receipt",
        help="Path to write full machine-readable JSON healing receipt",
    )
    p_heal.add_argument(
        "--quarantine",
        help="Optional CSV path for rows quarantined under ragged_policy=quarantine",
    )
    p_heal.add_argument("--delimiter", help="Override input CSV delimiter")
    p_heal.add_argument("--encoding", help="Override input text encoding")
    p_heal.add_argument(
        "--date-order",
        choices=sorted(SUPPORTED_DATE_ORDERS),
        default="mdy",
        help="Ambiguous numeric date order when inferring contract (default: mdy)",
    )
    p_heal.add_argument(
        "--percent-mode",
        choices=sorted(SUPPORTED_PERCENT_MODES),
        default="ratio",
        help="Percent coercion mode when inferring contract (default: ratio)",
    )
    p_heal.add_argument(
        "--key-columns",
        help="Comma-separated key columns for duplicate-key resolution",
    )
    p_heal.add_argument(
        "--dedup-strategy",
        choices=sorted(SUPPORTED_DEDUP_STRATEGIES),
        help="Duplicate resolution strategy override",
    )
    p_heal.add_argument(
        "--ragged-policy",
        choices=sorted(SUPPORTED_RAGGED_POLICIES),
        help="Ragged row repair policy override",
    )
    p_heal.add_argument(
        "--fail-on-unresolved",
        action="store_true",
        help="Return exit code 1 if any unresolved schema issues remain after healing",
    )
    p_heal.add_argument("--json", action="store_true", help="Print full JSON receipt to stdout")

    return parser


def _cmd_profile(args: argparse.Namespace) -> int:
    profiler = CSVProfiler(
        header_normalization=args.header_mode,
        date_order=args.date_order,
    )
    prof = profiler.profile(args.input, delimiter=args.delimiter, encoding=args.encoding)
    rendered = (
        json.dumps(prof.to_dict(), indent=2) + "\n"
        if args.json
        else format_profile_text(prof) + "\n"
    )
    if args.output:
        out_p = Path(args.output)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(rendered, encoding="utf-8")
    else:
        sys.stdout.write(rendered)
    return 0


def _cmd_infer(args: argparse.Namespace) -> int:
    profiler = CSVProfiler(
        header_normalization=args.header_mode,
        date_order=args.date_order,
    )
    prof = profiler.profile(args.input, delimiter=args.delimiter, encoding=args.encoding)
    contract = profiler.infer_contract(
        prof,
        key_columns=_parse_csv_list(args.key_columns),
        dedup_strategy=args.dedup_strategy,
        percent_mode=args.percent_mode,
        ragged_policy=args.ragged_policy,
    )

    if args.output:
        save_contract(contract, args.output, fmt=args.format)
        sys.stdout.write(f"Wrote schema contract to {args.output}\n")
    else:
        fmt = args.format or "json"
        if fmt == "toml":
            sys.stdout.write(dumps_toml(contract.to_dict()))
        else:
            sys.stdout.write(json.dumps(contract.to_dict(), indent=2) + "\n")
    return 0


def _cmd_validate(args: argparse.Namespace) -> int:
    contract = load_contract(args.schema)
    report = CSVValidator().validate(
        args.input,
        contract,
        strict=not args.lenient,
        delimiter=args.delimiter,
        encoding=args.encoding,
    )
    if args.json:
        sys.stdout.write(json.dumps(report.to_dict(), indent=2) + "\n")
    else:
        sys.stdout.write(format_validation_text(report, max_issues=args.max_issues) + "\n")
    return 0 if report.valid else 1


def _cmd_heal(args: argparse.Namespace) -> int:
    contract = load_contract(args.schema) if args.schema else None
    receipt = CSVHealer().heal(
        args.input,
        args.output,
        contract=contract,
        receipt_path=args.receipt,
        quarantine_path=args.quarantine,
        delimiter=args.delimiter,
        encoding=args.encoding,
        date_order=args.date_order,
        percent_mode=args.percent_mode,
        key_columns=_parse_csv_list(args.key_columns),
        dedup_strategy=args.dedup_strategy,
        ragged_policy=args.ragged_policy,
    )
    if args.json:
        sys.stdout.write(receipt.to_json())
    else:
        sys.stdout.write(format_healing_text(receipt) + "\n")

    if args.fail_on_unresolved and receipt.summary["unresolved_issues"] > 0:
        return 1
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint returning a standard POSIX exit code."""
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "profile":
            return _cmd_profile(args)
        if args.command == "infer":
            return _cmd_infer(args)
        if args.command == "validate":
            return _cmd_validate(args)
        if args.command == "heal":
            return _cmd_heal(args)
        parser.error(f"Unknown command: {args.command}")
    except (FileNotFoundError, SchemaError, ValueError) as exc:
        sys.stderr.write(f"Error: {exc}\n")
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
