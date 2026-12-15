"""Human-readable ASCII formatters for profile, validation, and healing outputs."""

from __future__ import annotations

from csv_schema_heal.healer import HealingReceipt
from csv_schema_heal.profiler import DatasetProfile
from csv_schema_heal.validator import ValidationReport


def _render_table(headers: list[str], rows: list[list[str]]) -> str:
    widths = [len(h) for h in headers]
    for row in rows:
        for idx, cell in enumerate(row):
            widths[idx] = max(widths[idx], len(cell))

    def fmt_row(cells: list[str]) -> str:
        return " | ".join(cell.ljust(widths[i]) for i, cell in enumerate(cells))

    sep = "-+-".join("-" * w for w in widths)
    lines = [fmt_row(headers), sep]
    lines.extend(fmt_row(r) for r in rows)
    return "\n".join(lines)


def format_profile_text(profile: DatasetProfile) -> str:
    """Render a DatasetProfile as a clean plain-text report."""
    lines = [
        f"File: {profile.path}",
        f"SHA-256: {profile.input_sha256[:16]}...",
        (
            f"Encoding: {profile.detected_encoding}"
            f" (BOM: {profile.bom_detected or 'none'}, "
            f"EOL: {profile.original_line_endings}, "
            f"Delimiter: {profile.delimiter!r})"
        ),
        (
            f"Rows: {profile.total_rows} total, {profile.empty_rows} empty, "
            f"{profile.ragged_short_rows} short, {profile.ragged_long_rows} long"
        ),
        (
            "Candidate keys: "
            + (
                ", ".join(profile.candidate_key_columns)
                if profile.candidate_key_columns
                else "none"
            )
        ),
        "",
    ]

    table_rows: list[list[str]] = []
    for col in profile.columns:
        null_pct = f"{(col.null_count / col.total_rows) * 100:.1f}%" if col.total_rows else "0.0%"
        anomalies: list[str] = []
        if col.whitespace_anomalies:
            anomalies.append(f"ws:{col.whitespace_anomalies}")
        if col.currency_values:
            anomalies.append(f"cur:{col.currency_values}")
        if col.percent_values:
            anomalies.append(f"pct:{col.percent_values}")
        if col.parse_failures:
            anomalies.append(f"bad:{col.parse_failures}")

        table_rows.append(
            [
                col.normalized_name,
                col.inferred_type,
                str(col.non_null_count),
                f"{col.null_count} ({null_pct})",
                str(col.distinct_count),
                ", ".join(anomalies) if anomalies else "-",
            ]
        )

    lines.append(
        _render_table(
            ["Column", "Inferred Type", "Non-Null", "Nulls", "Distinct", "Signals"],
            table_rows,
        )
    )
    return "\n".join(lines)


def format_validation_text(report: ValidationReport, *, max_issues: int = 50) -> str:
    """Render a ValidationReport as a clean plain-text summary."""
    status = "VALID" if report.valid else "INVALID"
    lines = [
        f"Validation: {status}",
        f"File: {report.path}",
        (
            f"Rows checked: {report.rows_checked} | "
            f"Errors: {report.error_count} | Warnings: {report.warning_count}"
        ),
    ]

    if report.issues_by_rule:
        lines.append("")
        lines.append("Issues by rule:")
        for rule, count in sorted(report.issues_by_rule.items()):
            lines.append(f"  - {rule}: {count}")

    if report.issues:
        lines.append("")
        shown = report.issues[:max_issues]
        table_rows = [
            [
                "-" if issue.row is None else str(issue.row),
                issue.column or "-",
                issue.rule,
                issue.message,
            ]
            for issue in shown
        ]
        lines.append(_render_table(["Row", "Column", "Rule", "Message"], table_rows))
        remaining = len(report.issues) - len(shown)
        if remaining > 0:
            lines.append(f"... and {remaining} more issue(s) omitted (use --max-issues or --json).")

    return "\n".join(lines)


def format_healing_text(receipt: HealingReceipt) -> str:
    """Render a HealingReceipt as a concise plain-text summary."""
    s = receipt.summary
    fr = receipt.file_repairs
    lines = [
        f"Healed: {receipt.input_path} -> {receipt.output_path}",
        f"Contract: {receipt.contract_source} (sha256: {receipt.contract_sha256[:16]}...)",
        f"Input SHA-256:  {receipt.input_sha256[:16]}...",
        f"Output SHA-256: {receipt.output_sha256[:16]}...",
        (
            f"File repairs: encoding={fr['detected_encoding']}, "
            f"bom_stripped={fr['bom_stripped'] or 'none'}, "
            f"eol_normalized={fr['line_endings_normalized']}, "
            f"header_renames={len(fr['header_renames'])}"
        ),
        (
            f"Rows: {s['input_rows']} in -> {s['output_rows']} out "
            f"(ragged_repaired={s['ragged_rows_repaired']}, "
            f"empty_dropped={s['empty_rows_dropped']}, "
            f"duplicates_resolved={s['duplicates_resolved']}, "
            f"quarantined={s['quarantined_rows']})"
        ),
        (
            f"Cells: {s['cells_modified']} modified / {s['cells_inspected']} inspected | "
            f"Unresolved issues: {s['unresolved_issues']}"
        ),
    ]

    if s["changes_by_reason"]:
        lines.append("Changes by reason:")
        for reason, count in sorted(s["changes_by_reason"].items()):
            lines.append(f"  - {reason}: {count}")

    if receipt.quarantine_path:
        lines.append(f"Quarantined rows written to: {receipt.quarantine_path}")

    return "\n".join(lines)
