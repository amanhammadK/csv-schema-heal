"""Deterministic CSV healing engine with full cell- and row-level audit receipt."""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

from csv_schema_heal.io_utils import read_csv_file, write_csv_file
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
from csv_schema_heal.profiler import CSVProfiler
from csv_schema_heal.schema import ColumnContract, SchemaContract

PACKAGE_VERSION = "0.1.0"


@dataclass(frozen=True)
class CellChange:
    """Audit record for a single modified CSV cell."""

    row: int
    column: str
    original: str
    healed: str
    reasons: list[str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "row": self.row,
            "column": self.column,
            "original": self.original,
            "healed": self.healed,
            "reasons": list(self.reasons),
        }


@dataclass(frozen=True)
class RowAction:
    """Audit record for a row-level structural repair, dedup, or quarantine action."""

    row: int
    action: str
    detail: str
    key_values: dict[str, str] | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "row": self.row,
            "action": self.action,
            "detail": self.detail,
        }
        if self.key_values is not None:
            out["key_values"] = dict(self.key_values)
        return out


@dataclass(frozen=True)
class HealingIssue:
    """Unresolved issue that could not be safely repaired under the contract."""

    row: int
    column: str | None
    value: str | None
    rule: str
    message: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "row": self.row,
            "column": self.column,
            "value": self.value,
            "rule": self.rule,
            "message": self.message,
        }


@dataclass
class HealingReceipt:
    """Complete machine-readable JSON audit trail for a healing run."""

    tool: str
    version: str
    input_path: str
    output_path: str
    quarantine_path: str | None
    input_sha256: str
    output_sha256: str
    contract_source: str
    contract_sha256: str
    file_repairs: dict[str, Any]
    summary: dict[str, Any]
    row_actions: list[RowAction] = field(default_factory=list)
    cell_changes: list[CellChange] = field(default_factory=list)
    unresolved_issues: list[HealingIssue] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "tool": self.tool,
            "version": self.version,
            "input_path": self.input_path,
            "output_path": self.output_path,
            "quarantine_path": self.quarantine_path,
            "input_sha256": self.input_sha256,
            "output_sha256": self.output_sha256,
            "contract_source": self.contract_source,
            "contract_sha256": self.contract_sha256,
            "file_repairs": dict(self.file_repairs),
            "summary": dict(self.summary),
            "row_actions": [a.to_dict() for a in self.row_actions],
            "cell_changes": [c.to_dict() for c in self.cell_changes],
            "unresolved_issues": [u.to_dict() for u in self.unresolved_issues],
        }

    def to_json(self, *, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent, sort_keys=False) + "\n"

    def write(self, path: str | Path) -> None:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(self.to_json(), encoding="utf-8")


@dataclass
class _WorkingRow:
    source_row: int
    cells: list[str]


def _apply_string_case(val: str, mode: str) -> tuple[str, str | None]:
    if mode == "preserve":
        return val, None
    if mode == "lower":
        out = val.lower()
        return out, ("lowercased" if out != val else None)
    if mode == "upper":
        out = val.upper()
        return out, ("uppercased" if out != val else None)
    if mode == "title":
        out = val.title()
        return out, ("titlecased" if out != val else None)
    return val, None


def _heal_cell(
    raw: str,
    col: ColumnContract,
    contract: SchemaContract,
    null_set: frozenset[str],
    compiled_pattern: re.Pattern[str] | None,
) -> tuple[str, list[str], list[tuple[str, str]]]:
    """Heal a single cell according to ``col``.

    Returns ``(healed_value, reasons, unresolved_rules_with_messages)``.
    """
    reasons: list[str] = []
    unresolved: list[tuple[str, str]] = []

    val, ws_reasons = clean_whitespace(
        raw,
        strip=col.strip_whitespace,
        collapse=col.collapse_whitespace,
    )
    reasons.extend(ws_reasons)

    # Null-token check (also catches raw empty strings)
    if is_null_token(val, null_set):
        if col.default is not None:
            if col.default != raw:
                if val != "":
                    reasons.append("null_token_normalized")
                reasons.append("default_value_applied")
            return col.default, reasons, unresolved

        target_null = contract.null_replacement
        if val != target_null:
            reasons.append("null_token_normalized")
        if not col.nullable:
            unresolved.append(("null_not_allowed", f"Column {col.name!r} is non-nullable"))
        return target_null, reasons, unresolved

    # Type coercion
    coerced = val
    if col.type == "string":
        coerced, case_reason = _apply_string_case(coerced, col.case)
        if case_reason:
            reasons.append(case_reason)
    elif col.type == "boolean":
        res = coerce_boolean(coerced)
        if res.ok:
            coerced = res.value
            reasons.extend(res.reasons)
        else:
            unresolved.append(("type_coercion_failed", res.error or "Invalid boolean"))
    elif col.type == "integer":
        res = coerce_integer(coerced)
        if res.ok:
            coerced = res.value
            reasons.extend(res.reasons)
        else:
            unresolved.append(("type_coercion_failed", res.error or "Invalid integer"))
    elif col.type in ("float", "decimal"):
        res = coerce_float_or_decimal(
            coerced, decimal_places=col.decimal_places, allow_currency=False
        )
        if res.ok:
            coerced = res.value
            reasons.extend(res.reasons)
        else:
            unresolved.append(("type_coercion_failed", res.error or f"Invalid {col.type}"))
    elif col.type == "currency":
        res = coerce_currency(coerced, decimal_places=col.decimal_places)
        if res.ok:
            coerced = res.value
            reasons.extend(res.reasons)
        else:
            unresolved.append(("type_coercion_failed", res.error or "Invalid currency"))
    elif col.type == "percent":
        mode = col.percent_mode or contract.percent_mode
        res = coerce_percent(coerced, percent_mode=mode, decimal_places=col.decimal_places)
        if res.ok:
            coerced = res.value
            reasons.extend(res.reasons)
        else:
            unresolved.append(("type_coercion_failed", res.error or "Invalid percent"))
    elif col.type == "date":
        order = col.date_order or contract.date_order
        res = coerce_date(coerced, date_order=order)
        if res.ok:
            coerced = res.value
            reasons.extend(res.reasons)
        else:
            unresolved.append(("type_coercion_failed", res.error or "Invalid date"))
    elif col.type == "datetime":
        order = col.date_order or contract.date_order
        res = coerce_datetime(coerced, date_order=order)
        if res.ok:
            coerced = res.value
            reasons.extend(res.reasons)
        else:
            unresolved.append(("type_coercion_failed", res.error or "Invalid datetime"))

    # Enum canonicalization (case-insensitive match -> canonical allowed value)
    if col.allowed_values is not None and not unresolved:
        if coerced not in col.allowed_values:
            lower_map = {a.lower(): a for a in col.allowed_values}
            matched = lower_map.get(coerced.lower())
            if matched is not None:
                coerced = matched
                reasons.append("enum_canonicalized")
            else:
                unresolved.append(
                    (
                        "invalid_enum",
                        f"Value {coerced!r} is not in allowed_values {col.allowed_values}",
                    )
                )

    # Numeric bounds checks
    if (
        col.type in ("integer", "float", "decimal", "currency", "percent")
        and not unresolved
        and (col.min_value is not None or col.max_value is not None)
    ):
        num = Decimal(coerced)
        if col.min_value is not None and num < Decimal(str(col.min_value)):
            unresolved.append(("below_min", f"Value {coerced} is below min_value {col.min_value}"))
        if col.max_value is not None and num > Decimal(str(col.max_value)):
            unresolved.append(("above_max", f"Value {coerced} exceeds max_value {col.max_value}"))

    # Regex pattern check
    if compiled_pattern is not None and not unresolved:
        if not compiled_pattern.fullmatch(coerced):
            unresolved.append(
                ("pattern_mismatch", f"Value {coerced!r} does not match pattern {col.pattern!r}")
            )

    # Deduplicate reasons preserving order
    unique_reasons: list[str] = []
    for r in reasons:
        if r not in unique_reasons:
            unique_reasons.append(r)

    return coerced, unique_reasons, unresolved


class CSVHealer:
    """Deterministically repairs CSV files according to a SchemaContract."""

    def heal(
        self,
        input_path: str | Path,
        output_path: str | Path,
        *,
        contract: SchemaContract | None = None,
        receipt_path: str | Path | None = None,
        quarantine_path: str | Path | None = None,
        delimiter: str | None = None,
        encoding: str | None = None,
        date_order: str = "mdy",
        percent_mode: str = "ratio",
        key_columns: list[str] | None = None,
        dedup_strategy: str | None = None,
        ragged_policy: str | None = None,
    ) -> HealingReceipt:
        in_path = Path(input_path)
        out_path = Path(output_path)
        q_path = Path(quarantine_path) if quarantine_path else None

        if contract is None:
            profiler = CSVProfiler(date_order=date_order)
            prof = profiler.profile(in_path, delimiter=delimiter, encoding=encoding)
            active_contract = profiler.infer_contract(
                prof,
                key_columns=key_columns,
                dedup_strategy=dedup_strategy or ("keep_first" if key_columns else "none"),
                percent_mode=percent_mode,
                ragged_policy=ragged_policy or "pad_truncate",
            )
            contract_source = "inferred"
        else:
            active_contract = SchemaContract.from_dict(contract.to_dict())
            if key_columns:
                active_contract.duplicates.key_columns = list(key_columns)
                if active_contract.duplicates.strategy == "none":
                    active_contract.duplicates.strategy = dedup_strategy or "keep_first"
            if dedup_strategy is not None:
                active_contract.duplicates.strategy = dedup_strategy
            if ragged_policy is not None:
                active_contract.ragged_rows.policy = ragged_policy
            active_contract.validate()
            contract_source = "explicit"

        effective_delim = delimiter if delimiter is not None else active_contract.delimiter
        decoded = read_csv_file(in_path, delimiter=effective_delim, encoding=encoding)
        null_set = normalize_null_set(active_contract.null_tokens)

        # Build header resolution map from raw CSV headers -> contract columns
        norm_raw_headers = [
            normalize_header_name(h, mode=active_contract.header_normalization)
            for h in decoded.headers
        ]
        raw_lookup: dict[str, int] = {}
        for idx, (raw_h, norm_h) in enumerate(zip(decoded.headers, norm_raw_headers, strict=True)):
            raw_lookup.setdefault(raw_h, idx)
            raw_lookup.setdefault(norm_h, idx)

        output_columns: list[ColumnContract] = list(active_contract.columns)
        col_source_idx: list[int | None] = []
        matched_raw_indices: set[int] = set()
        header_renames: list[dict[str, str]] = []

        for col in active_contract.columns:
            found_idx: int | None = None
            for cand in (col.name, *col.aliases):
                if cand in raw_lookup:
                    found_idx = raw_lookup[cand]
                    break
                norm_cand = normalize_header_name(cand, mode=active_contract.header_normalization)
                if norm_cand in raw_lookup:
                    found_idx = raw_lookup[norm_cand]
                    break
            col_source_idx.append(found_idx)
            if found_idx is not None:
                matched_raw_indices.add(found_idx)
                orig_header = decoded.headers[found_idx]
                if orig_header != col.name:
                    header_renames.append({"from": orig_header, "to": col.name})

        if active_contract.keep_extra_columns:
            existing_names = {c.name for c in output_columns}
            for idx, (raw_h, norm_h) in enumerate(
                zip(decoded.headers, norm_raw_headers, strict=True)
            ):
                if idx in matched_raw_indices:
                    continue
                extra_name = norm_h or f"extra_{idx + 1}"
                while extra_name in existing_names:
                    extra_name = f"{extra_name}_extra"
                existing_names.add(extra_name)
                output_columns.append(ColumnContract(name=extra_name, type="string", nullable=True))
                col_source_idx.append(idx)
                if raw_h != extra_name:
                    header_renames.append({"from": raw_h, "to": extra_name})

        output_headers = [c.name for c in output_columns]
        expected_raw_width = len(decoded.headers)
        compiled_patterns: dict[str, re.Pattern[str]] = {
            c.name: re.compile(c.pattern) for c in output_columns if c.pattern is not None
        }

        row_actions: list[RowAction] = []
        cell_changes: list[CellChange] = []
        unresolved_issues: list[HealingIssue] = []
        quarantined_rows: list[list[str]] = []
        working_rows: list[_WorkingRow] = []

        ragged_repaired = 0
        empty_dropped = 0
        cells_inspected = 0

        for row_num, raw_row in enumerate(decoded.rows, start=1):
            if not raw_row or all(c.strip() == "" for c in raw_row):
                if active_contract.ragged_rows.drop_empty_rows:
                    empty_dropped += 1
                    row_actions.append(
                        RowAction(
                            row=row_num,
                            action="empty_row_dropped",
                            detail="Dropped blank row",
                        )
                    )
                    continue

            aligned_raw = list(raw_row)
            if len(aligned_raw) != expected_raw_width:
                policy = active_contract.ragged_rows.policy
                if policy == "error":
                    raise ValueError(
                        f"Ragged row {row_num}: found {len(aligned_raw)} fields, "
                        f"expected {expected_raw_width}"
                    )
                if policy == "quarantine":
                    quarantined_rows.append(aligned_raw)
                    row_actions.append(
                        RowAction(
                            row=row_num,
                            action="quarantined_ragged",
                            detail=(
                                f"Quarantined row with {len(aligned_raw)} fields "
                                f"(expected {expected_raw_width})"
                            ),
                        )
                    )
                    continue

                if len(aligned_raw) < expected_raw_width:
                    missing = expected_raw_width - len(aligned_raw)
                    aligned_raw.extend([active_contract.ragged_rows.pad_value] * missing)
                    ragged_repaired += 1
                    row_actions.append(
                        RowAction(
                            row=row_num,
                            action="ragged_padded",
                            detail=(
                                f"Padded {missing} missing field(s) to reach {expected_raw_width}"
                            ),
                        )
                    )
                else:
                    extra = len(aligned_raw) - expected_raw_width
                    if policy == "merge_last" and expected_raw_width > 0:
                        merged_tail = " ".join(
                            part for part in aligned_raw[expected_raw_width - 1 :] if part != ""
                        )
                        aligned_raw = [*aligned_raw[: expected_raw_width - 1], merged_tail]
                        ragged_repaired += 1
                        row_actions.append(
                            RowAction(
                                row=row_num,
                                action="ragged_merged",
                                detail=f"Merged {extra} overflow field(s) into last column",
                            )
                        )
                    else:
                        aligned_raw = aligned_raw[:expected_raw_width]
                        ragged_repaired += 1
                        row_actions.append(
                            RowAction(
                                row=row_num,
                                action="ragged_truncated",
                                detail=(
                                    f"Truncated {extra} extra field(s) beyond {expected_raw_width}"
                                ),
                            )
                        )

            healed_cells: list[str] = []
            for col, src_idx in zip(output_columns, col_source_idx, strict=True):
                cells_inspected += 1
                raw_val = (
                    aligned_raw[src_idx]
                    if (src_idx is not None and src_idx < len(aligned_raw))
                    else ""
                )
                healed_val, reasons, cell_issues = _heal_cell(
                    raw_val,
                    col,
                    active_contract,
                    null_set,
                    compiled_patterns.get(col.name),
                )
                healed_cells.append(healed_val)

                if healed_val != raw_val:
                    cell_changes.append(
                        CellChange(
                            row=row_num,
                            column=col.name,
                            original=raw_val,
                            healed=healed_val,
                            reasons=reasons or ["normalized"],
                        )
                    )
                for rule, msg in cell_issues:
                    unresolved_issues.append(
                        HealingIssue(
                            row=row_num,
                            column=col.name,
                            value=raw_val,
                            rule=rule,
                            message=msg,
                        )
                    )

            working_rows.append(_WorkingRow(source_row=row_num, cells=healed_cells))

        # Duplicate-key resolution
        duplicates_resolved = 0
        dedup_cfg = active_contract.duplicates
        if dedup_cfg.strategy != "none" and dedup_cfg.key_columns:
            name_to_out_idx = {name: i for i, name in enumerate(output_headers)}
            key_indices = [name_to_out_idx[k] for k in dedup_cfg.key_columns]

            working_rows, dedup_actions, merge_changes, duplicates_resolved = (
                self._resolve_duplicates(
                    working_rows,
                    output_headers,
                    key_indices,
                    dedup_cfg.key_columns,
                    dedup_cfg.strategy,
                    dedup_cfg.ignore_empty_keys,
                )
            )
            row_actions.extend(dedup_actions)
            cell_changes.extend(merge_changes)

        # Sort row_actions and cell_changes deterministically by (row, column/action)
        row_actions.sort(key=lambda a: (a.row, a.action))
        cell_changes.sort(key=lambda c: (c.row, c.column))

        final_rows = [wr.cells for wr in working_rows]
        out_sha256 = write_csv_file(
            out_path,
            output_headers,
            final_rows,
            delimiter=active_contract.output_delimiter,
        )

        if q_path is not None and quarantined_rows:
            max_q_width = max(len(decoded.headers), max(len(r) for r in quarantined_rows))
            q_headers = list(decoded.headers)
            while len(q_headers) < max_q_width:
                q_headers.append(f"overflow_{len(q_headers) + 1}")
            write_csv_file(
                q_path,
                q_headers,
                quarantined_rows,
                delimiter=active_contract.output_delimiter,
            )

        reason_counts: Counter[str] = Counter()
        for cc in cell_changes:
            for r in cc.reasons:
                reason_counts[r] += 1

        repaired_row_nums = {c.row for c in cell_changes} | {a.row for a in row_actions}

        file_repairs: dict[str, Any] = {
            "detected_encoding": decoded.detected_encoding,
            "transcoded_to_utf8": decoded.transcoded_to_utf8,
            "bom_stripped": decoded.bom_detected,
            "original_line_endings": decoded.original_line_endings,
            "line_endings_normalized": decoded.line_endings_normalized,
            "input_delimiter": decoded.delimiter,
            "output_delimiter": active_contract.output_delimiter,
            "header_renames": header_renames,
        }

        summary: dict[str, Any] = {
            "input_rows": len(decoded.rows),
            "output_rows": len(final_rows),
            "cells_inspected": cells_inspected,
            "cells_modified": len(cell_changes),
            "rows_repaired": len(repaired_row_nums),
            "ragged_rows_repaired": ragged_repaired,
            "empty_rows_dropped": empty_dropped,
            "duplicates_resolved": duplicates_resolved,
            "quarantined_rows": len(quarantined_rows),
            "unresolved_issues": len(unresolved_issues),
            "changes_by_reason": dict(sorted(reason_counts.items())),
        }

        receipt = HealingReceipt(
            tool="csv-schema-heal",
            version=PACKAGE_VERSION,
            input_path=str(in_path),
            output_path=str(out_path),
            quarantine_path=str(q_path) if (q_path and quarantined_rows) else None,
            input_sha256=decoded.input_sha256,
            output_sha256=out_sha256,
            contract_source=contract_source,
            contract_sha256=active_contract.sha256(),
            file_repairs=file_repairs,
            summary=summary,
            row_actions=row_actions,
            cell_changes=cell_changes,
            unresolved_issues=unresolved_issues,
        )

        if receipt_path is not None:
            receipt.write(receipt_path)

        return receipt

    @staticmethod
    def _resolve_duplicates(
        rows: list[_WorkingRow],
        headers: list[str],
        key_indices: list[int],
        key_names: list[str],
        strategy: str,
        ignore_empty_keys: bool,
    ) -> tuple[list[_WorkingRow], list[RowAction], list[CellChange], int]:
        actions: list[RowAction] = []
        merge_changes: list[CellChange] = []
        resolved_count = 0

        def make_key(wr: _WorkingRow) -> tuple[str, ...]:
            return tuple(wr.cells[i] for i in key_indices)

        def key_dict(k: tuple[str, ...]) -> dict[str, str]:
            return dict(zip(key_names, k, strict=True))

        if strategy == "keep_first":
            seen: dict[tuple[str, ...], int] = {}
            kept: list[_WorkingRow] = []
            for wr in rows:
                k = make_key(wr)
                if ignore_empty_keys and all(v == "" for v in k):
                    kept.append(wr)
                    continue
                if k in seen:
                    resolved_count += 1
                    actions.append(
                        RowAction(
                            row=wr.source_row,
                            action="duplicate_dropped",
                            detail=(
                                f"Dropped duplicate row (kept first occurrence at row {seen[k]})"
                            ),
                            key_values=key_dict(k),
                        )
                    )
                else:
                    seen[k] = wr.source_row
                    kept.append(wr)
            return kept, actions, merge_changes, resolved_count

        if strategy == "keep_last":
            last_idx_for_key: dict[tuple[str, ...], int] = {}
            for pos, wr in enumerate(rows):
                k = make_key(wr)
                if ignore_empty_keys and all(v == "" for v in k):
                    continue
                last_idx_for_key[k] = pos

            kept = []
            for pos, wr in enumerate(rows):
                k = make_key(wr)
                if ignore_empty_keys and all(v == "" for v in k):
                    kept.append(wr)
                    continue
                if last_idx_for_key[k] != pos:
                    resolved_count += 1
                    winner_row = rows[last_idx_for_key[k]].source_row
                    actions.append(
                        RowAction(
                            row=wr.source_row,
                            action="duplicate_dropped",
                            detail=(
                                "Dropped earlier duplicate row "
                                f"(kept last occurrence at row {winner_row})"
                            ),
                            key_values=key_dict(k),
                        )
                    )
                else:
                    kept.append(wr)
            return kept, actions, merge_changes, resolved_count

        if strategy == "merge_non_null":
            first_row_for_key: dict[tuple[str, ...], _WorkingRow] = {}
            kept = []
            for wr in rows:
                k = make_key(wr)
                if ignore_empty_keys and all(v == "" for v in k):
                    kept.append(wr)
                    continue
                if k not in first_row_for_key:
                    first_row_for_key[k] = wr
                    kept.append(wr)
                else:
                    target = first_row_for_key[k]
                    merged_cols: list[str] = []
                    for col_idx, col_name in enumerate(headers):
                        if target.cells[col_idx] == "" and wr.cells[col_idx] != "":
                            target.cells[col_idx] = wr.cells[col_idx]
                            merged_cols.append(col_name)
                            merge_changes.append(
                                CellChange(
                                    row=target.source_row,
                                    column=col_name,
                                    original="",
                                    healed=wr.cells[col_idx],
                                    reasons=[f"duplicate_merged_from_row_{wr.source_row}"],
                                )
                            )
                    resolved_count += 1
                    col_note = f"; backfilled {', '.join(merged_cols)}" if merged_cols else ""
                    actions.append(
                        RowAction(
                            row=wr.source_row,
                            action="duplicate_merged",
                            detail=f"Merged into row {target.source_row}{col_note}",
                            key_values=key_dict(k),
                        )
                    )
            return kept, actions, merge_changes, resolved_count

        if strategy == "drop_all":
            counts: Counter[tuple[str, ...]] = Counter()
            for wr in rows:
                k = make_key(wr)
                if ignore_empty_keys and all(v == "" for v in k):
                    continue
                counts[k] += 1
            kept = []
            for wr in rows:
                k = make_key(wr)
                if ignore_empty_keys and all(v == "" for v in k):
                    kept.append(wr)
                    continue
                if counts[k] > 1:
                    resolved_count += 1
                    actions.append(
                        RowAction(
                            row=wr.source_row,
                            action="duplicate_dropped_all",
                            detail=f"Dropped row because key appeared {counts[k]} times",
                            key_values=key_dict(k),
                        )
                    )
                else:
                    kept.append(wr)
            return kept, actions, merge_changes, resolved_count

        return rows, actions, merge_changes, resolved_count


def heal_csv(
    input_path: str | Path,
    output_path: str | Path,
    *,
    contract: SchemaContract | None = None,
    receipt_path: str | Path | None = None,
    quarantine_path: str | Path | None = None,
    delimiter: str | None = None,
    encoding: str | None = None,
    date_order: str = "mdy",
    percent_mode: str = "ratio",
    key_columns: list[str] | None = None,
    dedup_strategy: str | None = None,
    ragged_policy: str | None = None,
) -> HealingReceipt:
    """Convenience wrapper to heal a CSV file and return its HealingReceipt."""
    return CSVHealer().heal(
        input_path,
        output_path,
        contract=contract,
        receipt_path=receipt_path,
        quarantine_path=quarantine_path,
        delimiter=delimiter,
        encoding=encoding,
        date_order=date_order,
        percent_mode=percent_mode,
        key_columns=key_columns,
        dedup_strategy=dedup_strategy,
        ragged_policy=ragged_policy,
    )
