"""Read-only CSV schema contract validator."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

from csv_schema_heal.io_utils import read_csv_file
from csv_schema_heal.normalizers import (
    clean_whitespace,
    coerce_boolean,
    coerce_currency,
    coerce_date,
    coerce_datetime,
    coerce_float_or_decimal,
    coerce_integer,
    coerce_percent,
    is_null_token,
    normalize_header_name,
    normalize_null_set,
)
from csv_schema_heal.schema import ColumnContract, SchemaContract

_STRICT_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_STRICT_DATETIME_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})?$"
)
_STRICT_INT_RE = re.compile(r"^-?\d+$")
_STRICT_DECIMAL_RE = re.compile(r"^-?\d+(?:\.\d+)?$")


@dataclass(frozen=True)
class ValidationIssue:
    """A single contract violation detected in a CSV file."""

    row: int | None
    column: str | None
    rule: str
    value: str | None
    message: str
    severity: str = "error"

    def to_dict(self) -> dict[str, Any]:
        return {
            "row": self.row,
            "column": self.column,
            "rule": self.rule,
            "value": self.value,
            "message": self.message,
            "severity": self.severity,
        }


@dataclass
class ValidationReport:
    """Aggregate result of validating a CSV file against a SchemaContract."""

    path: str
    valid: bool
    rows_checked: int
    error_count: int
    warning_count: int
    issues_by_rule: dict[str, int] = field(default_factory=dict)
    issues: list[ValidationIssue] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "valid": self.valid,
            "rows_checked": self.rows_checked,
            "error_count": self.error_count,
            "warning_count": self.warning_count,
            "issues_by_rule": dict(sorted(self.issues_by_rule.items())),
            "issues": [i.to_dict() for i in self.issues],
        }


def _check_canonical_value(
    col: ColumnContract,
    raw: str,
    contract: SchemaContract,
    *,
    strict: bool,
) -> tuple[str | None, str | None]:
    """Validate a non-null cell value against ``col``.

    Returns ``(normalized_value_for_bounds_check_or_None, error_message_or_None)``.
    """
    if strict and raw != raw.strip():
        return None, f"Leading or trailing whitespace in strict mode: {raw!r}"

    val, _ = clean_whitespace(raw, strip=True, collapse=col.collapse_whitespace)

    if col.type == "string":
        return val, None

    if col.type == "boolean":
        if strict and val not in ("true", "false"):
            return None, f"Non-canonical boolean {raw!r} (expected 'true' or 'false')"
        res = coerce_boolean(val)
        return (res.value, None) if res.ok else (None, res.error)

    if col.type == "integer":
        if strict and not _STRICT_INT_RE.fullmatch(val):
            return None, f"Non-canonical integer {raw!r}"
        res = coerce_integer(val)
        return (res.value, None) if res.ok else (None, res.error)

    if col.type in ("float", "decimal"):
        if strict and not _STRICT_DECIMAL_RE.fullmatch(val):
            return None, f"Non-canonical {col.type} {raw!r}"
        res = coerce_float_or_decimal(val, decimal_places=col.decimal_places, allow_currency=False)
        return (res.value, None) if res.ok else (None, res.error)

    if col.type == "currency":
        if strict and not _STRICT_DECIMAL_RE.fullmatch(val):
            return None, f"Non-canonical currency {raw!r} (expected normalized decimal)"
        res = coerce_currency(val, decimal_places=col.decimal_places)
        return (res.value, None) if res.ok else (None, res.error)

    if col.type == "percent":
        if strict and not _STRICT_DECIMAL_RE.fullmatch(val):
            return None, f"Non-canonical percent {raw!r} (expected normalized decimal)"
        mode = col.percent_mode or contract.percent_mode
        res = coerce_percent(val, percent_mode=mode, decimal_places=col.decimal_places)
        return (res.value, None) if res.ok else (None, res.error)

    if col.type == "date":
        if strict and not _STRICT_DATE_RE.fullmatch(val):
            return None, f"Non-ISO-8601 date {raw!r} (expected YYYY-MM-DD)"
        order = col.date_order or contract.date_order
        res = coerce_date(val, date_order=order)
        return (res.value, None) if res.ok else (None, res.error)

    if col.type == "datetime":
        if strict and not _STRICT_DATETIME_RE.fullmatch(val):
            return None, f"Non-ISO-8601 datetime {raw!r}"
        order = col.date_order or contract.date_order
        res = coerce_datetime(val, date_order=order)
        return (res.value, None) if res.ok else (None, res.error)

    return val, None


class CSVValidator:
    """Validates a CSV file against a SchemaContract without mutating the file."""

    def validate(
        self,
        path: str | Path,
        contract: SchemaContract,
        *,
        strict: bool = True,
        delimiter: str | None = None,
        encoding: str | None = None,
    ) -> ValidationReport:
        contract.validate()
        p = Path(path)
        decoded = read_csv_file(p, delimiter=delimiter or contract.delimiter, encoding=encoding)
        null_set = normalize_null_set(contract.null_tokens)
        issues: list[ValidationIssue] = []

        if strict and decoded.bom_detected:
            issues.append(
                ValidationIssue(
                    row=None,
                    column=None,
                    rule="bom_present",
                    value=decoded.bom_detected,
                    message=f"File contains {decoded.bom_detected} BOM",
                    severity="error",
                )
            )
        if strict and decoded.transcoded_to_utf8:
            issues.append(
                ValidationIssue(
                    row=None,
                    column=None,
                    rule="non_utf8_encoding",
                    value=decoded.detected_encoding,
                    message=f"File encoding is {decoded.detected_encoding}, expected UTF-8",
                    severity="error",
                )
            )

        # Build header mapping (supports aliases and normalized headers)
        norm_headers = [
            normalize_header_name(h, mode=contract.header_normalization) for h in decoded.headers
        ]
        header_to_idx: dict[str, int] = {}
        for idx, (raw_h, norm_h) in enumerate(zip(decoded.headers, norm_headers, strict=True)):
            header_to_idx.setdefault(raw_h, idx)
            header_to_idx.setdefault(norm_h, idx)

        col_indices: dict[str, int] = {}
        matched_indices: set[int] = set()
        for col in contract.columns:
            found_idx: int | None = None
            candidates = [col.name, *col.aliases]
            for cand in candidates:
                if cand in header_to_idx:
                    found_idx = header_to_idx[cand]
                    break
                norm_cand = normalize_header_name(cand, mode=contract.header_normalization)
                if norm_cand in header_to_idx:
                    found_idx = header_to_idx[norm_cand]
                    break
            if found_idx is None:
                issues.append(
                    ValidationIssue(
                        row=0,
                        column=col.name,
                        rule="missing_column",
                        value=None,
                        message=f"Required contract column {col.name!r} is missing from header",
                    )
                )
            else:
                col_indices[col.name] = found_idx
                matched_indices.add(found_idx)

        if not contract.keep_extra_columns:
            for idx, raw_h in enumerate(decoded.headers):
                if idx not in matched_indices:
                    issues.append(
                        ValidationIssue(
                            row=0,
                            column=raw_h,
                            rule="unexpected_column",
                            value=raw_h,
                            message=f"Column {raw_h!r} is not defined in schema contract",
                        )
                    )

        expected_width = len(decoded.headers)
        compiled_patterns: dict[str, re.Pattern[str]] = {
            c.name: re.compile(c.pattern) for c in contract.columns if c.pattern is not None
        }
        unique_trackers: dict[str, dict[str, int]] = {
            c.name: {} for c in contract.columns if c.unique
        }
        key_tracker: dict[tuple[str, ...], int] = {}
        key_cols = contract.duplicates.key_columns

        for row_num, row in enumerate(decoded.rows, start=1):
            if not row or all(cell.strip() == "" for cell in row):
                if strict:
                    issues.append(
                        ValidationIssue(
                            row=row_num,
                            column=None,
                            rule="empty_row",
                            value=None,
                            message=f"Row {row_num} is empty",
                        )
                    )
                continue

            if len(row) != expected_width:
                issues.append(
                    ValidationIssue(
                        row=row_num,
                        column=None,
                        rule="ragged_row",
                        value=str(len(row)),
                        message=f"Row {row_num} has {len(row)} columns, expected {expected_width}",
                    )
                )

            row_norm_values: dict[str, str] = {}

            for col in contract.columns:
                idx = col_indices.get(col.name)
                if idx is None:
                    continue
                raw_val = row[idx] if idx < len(row) else ""

                if is_null_token(raw_val, null_set):
                    if strict and raw_val != contract.null_replacement:
                        issues.append(
                            ValidationIssue(
                                row=row_num,
                                column=col.name,
                                rule="non_canonical_null",
                                value=raw_val,
                                message=(
                                    f"Null token {raw_val!r} should be normalized to "
                                    f"{contract.null_replacement!r}"
                                ),
                            )
                        )
                    if not col.nullable:
                        issues.append(
                            ValidationIssue(
                                row=row_num,
                                column=col.name,
                                rule="null_not_allowed",
                                value=raw_val,
                                message=f"Column {col.name!r} is non-nullable",
                            )
                        )
                    row_norm_values[col.name] = ""
                    continue

                norm_val, err = _check_canonical_value(col, raw_val, contract, strict=strict)
                if err is not None or norm_val is None:
                    issues.append(
                        ValidationIssue(
                            row=row_num,
                            column=col.name,
                            rule="type_mismatch",
                            value=raw_val,
                            message=err or f"Invalid {col.type} value {raw_val!r}",
                        )
                    )
                    row_norm_values[col.name] = raw_val
                    continue

                row_norm_values[col.name] = norm_val

                # Numeric bounds check
                if col.type in ("integer", "float", "decimal", "currency", "percent") and (
                    col.min_value is not None or col.max_value is not None
                ):
                    num = Decimal(norm_val)
                    if col.min_value is not None and num < Decimal(str(col.min_value)):
                        issues.append(
                            ValidationIssue(
                                row=row_num,
                                column=col.name,
                                rule="below_min",
                                value=norm_val,
                                message=f"Value {norm_val} is below minimum {col.min_value}",
                            )
                        )
                    if col.max_value is not None and num > Decimal(str(col.max_value)):
                        issues.append(
                            ValidationIssue(
                                row=row_num,
                                column=col.name,
                                rule="above_max",
                                value=norm_val,
                                message=f"Value {norm_val} exceeds maximum {col.max_value}",
                            )
                        )

                if col.allowed_values is not None:
                    if strict:
                        allowed_ok = norm_val in col.allowed_values
                    else:
                        allowed_ok = norm_val.lower() in {a.lower() for a in col.allowed_values}
                    if not allowed_ok:
                        issues.append(
                            ValidationIssue(
                                row=row_num,
                                column=col.name,
                                rule="invalid_enum",
                                value=raw_val,
                                message=(
                                    f"Value {raw_val!r} not in allowed_values {col.allowed_values}"
                                ),
                            )
                        )

                if col.name in compiled_patterns and not compiled_patterns[col.name].fullmatch(
                    norm_val
                ):
                    issues.append(
                        ValidationIssue(
                            row=row_num,
                            column=col.name,
                            rule="pattern_mismatch",
                            value=raw_val,
                            message=f"Value {raw_val!r} does not match pattern {col.pattern!r}",
                        )
                    )

                if col.unique:
                    seen_map = unique_trackers[col.name]
                    if norm_val in seen_map:
                        issues.append(
                            ValidationIssue(
                                row=row_num,
                                column=col.name,
                                rule="duplicate_unique_value",
                                value=norm_val,
                                message=(
                                    f"Duplicate value {norm_val!r} in unique column {col.name!r} "
                                    f"(first seen on row {seen_map[norm_val]})"
                                ),
                            )
                        )
                    else:
                        seen_map[norm_val] = row_num

            if key_cols and all(k in row_norm_values for k in key_cols):
                key_tuple = tuple(row_norm_values[k] for k in key_cols)
                if not (contract.duplicates.ignore_empty_keys and all(v == "" for v in key_tuple)):
                    if key_tuple in key_tracker:
                        issues.append(
                            ValidationIssue(
                                row=row_num,
                                column=",".join(key_cols),
                                rule="duplicate_key",
                                value="|".join(key_tuple),
                                message=(
                                    f"Duplicate key {key_tuple} on row {row_num} "
                                    f"(first seen on row {key_tracker[key_tuple]})"
                                ),
                            )
                        )
                    else:
                        key_tracker[key_tuple] = row_num

        rule_counts = Counter(i.rule for i in issues)
        error_count = sum(1 for i in issues if i.severity == "error")
        warning_count = sum(1 for i in issues if i.severity != "error")

        return ValidationReport(
            path=str(p),
            valid=error_count == 0,
            rows_checked=len(decoded.rows),
            error_count=error_count,
            warning_count=warning_count,
            issues_by_rule=dict(rule_counts),
            issues=issues,
        )


def validate_csv(
    path: str | Path,
    contract: SchemaContract,
    *,
    strict: bool = True,
    delimiter: str | None = None,
    encoding: str | None = None,
) -> ValidationReport:
    """Convenience wrapper to validate a CSV file against a SchemaContract."""
    return CSVValidator().validate(
        path,
        contract,
        strict=strict,
        delimiter=delimiter,
        encoding=encoding,
    )
