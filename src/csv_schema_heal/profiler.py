"""Deterministic CSV profiler and schema contract inference."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from csv_schema_heal.io_utils import read_csv_file
from csv_schema_heal.normalizers import (
    DEFAULT_NULL_TOKENS,
    clean_whitespace,
    coerce_boolean,
    coerce_currency,
    coerce_date,
    coerce_datetime,
    coerce_float_or_decimal,
    coerce_integer,
    coerce_percent,
    is_null_token,
    looks_like_currency,
    looks_like_percent,
    normalize_header_name,
    normalize_null_set,
)
from csv_schema_heal.schema import ColumnContract, DuplicateConfig, RaggedRowConfig, SchemaContract


@dataclass
class ColumnProfile:
    """Statistical and type-inference profile for a single CSV column."""

    index: int
    raw_name: str
    normalized_name: str
    inferred_type: str
    total_rows: int
    non_null_count: int
    null_count: int
    distinct_count: int
    uniqueness_ratio: float
    null_tokens_seen: dict[str, int] = field(default_factory=dict)
    whitespace_anomalies: int = 0
    currency_values: int = 0
    percent_values: int = 0
    parse_failures: int = 0
    sample_values: list[str] = field(default_factory=list)
    decimal_places_observed: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "raw_name": self.raw_name,
            "normalized_name": self.normalized_name,
            "inferred_type": self.inferred_type,
            "total_rows": self.total_rows,
            "non_null_count": self.non_null_count,
            "null_count": self.null_count,
            "null_rate": round(self.null_count / self.total_rows, 4) if self.total_rows else 0.0,
            "distinct_count": self.distinct_count,
            "uniqueness_ratio": round(self.uniqueness_ratio, 4),
            "null_tokens_seen": dict(sorted(self.null_tokens_seen.items())),
            "whitespace_anomalies": self.whitespace_anomalies,
            "currency_values": self.currency_values,
            "percent_values": self.percent_values,
            "parse_failures": self.parse_failures,
            "sample_values": list(self.sample_values),
            "decimal_places_observed": self.decimal_places_observed,
        }


@dataclass
class DatasetProfile:
    """Complete file-level and column-level profile of a CSV dataset."""

    path: str
    input_sha256: str
    detected_encoding: str
    bom_detected: str | None
    transcoded_to_utf8: bool
    original_line_endings: str
    delimiter: str
    raw_headers: list[str]
    normalized_headers: list[str]
    total_rows: int
    empty_rows: int
    ragged_short_rows: int
    ragged_long_rows: int
    columns: list[ColumnProfile]
    candidate_key_columns: list[str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "input_sha256": self.input_sha256,
            "detected_encoding": self.detected_encoding,
            "bom_detected": self.bom_detected,
            "transcoded_to_utf8": self.transcoded_to_utf8,
            "original_line_endings": self.original_line_endings,
            "delimiter": self.delimiter,
            "raw_headers": list(self.raw_headers),
            "normalized_headers": list(self.normalized_headers),
            "total_rows": self.total_rows,
            "empty_rows": self.empty_rows,
            "ragged_short_rows": self.ragged_short_rows,
            "ragged_long_rows": self.ragged_long_rows,
            "candidate_key_columns": list(self.candidate_key_columns),
            "columns": [c.to_dict() for c in self.columns],
        }


def _deduplicate_headers(headers: list[str]) -> list[str]:
    counts: Counter[str] = Counter()
    result: list[str] = []
    for idx, h in enumerate(headers):
        base = h if h else f"column_{idx + 1}"
        counts[base] += 1
        if counts[base] == 1:
            result.append(base)
        else:
            result.append(f"{base}_{counts[base]}")
    return result


def _infer_column_type(
    values: list[str],
    *,
    date_order: str = "mdy",
    threshold: float = 0.85,
) -> tuple[str, int, int | None]:
    """Infer the most specific column type from non-null cleaned string values.

    Returns ``(inferred_type, failure_count, observed_decimal_places)``.
    """
    n = len(values)
    if n == 0:
        return "string", 0, None

    # Check currency and percent first if explicitly marked in at least one value
    currency_hits = sum(1 for v in values if looks_like_currency(v))
    if currency_hits > 0:
        cur_ok = sum(1 for v in values if coerce_currency(v, decimal_places=None).ok)
        if cur_ok / n >= threshold:
            return "currency", n - cur_ok, 2

    percent_hits = sum(1 for v in values if looks_like_percent(v))
    if percent_hits > 0:
        pct_ok = sum(1 for v in values if coerce_percent(v, percent_mode="ratio").ok)
        if pct_ok / n >= threshold:
            return "percent", n - pct_ok, None

    # Boolean: require non-numeric tokens OR exclusively 0/1/true/false/yes/no;
    # prefer integer if all values are purely 0/1 digits unless text booleans exist.
    bool_ok = sum(1 for v in values if coerce_boolean(v).ok)
    has_text_bool = any(
        v.lower() in {"true", "false", "yes", "no", "y", "n", "t", "f", "on", "off"} for v in values
    )
    if bool_ok / n >= threshold and has_text_bool:
        return "boolean", n - bool_ok, None

    # Dates before integers so compact YYYYMMDD isn't misread, but only if non-8-digit
    # or clearly formatted dates exist, otherwise check strict formatted dates first.
    has_date_sep_or_month = any(
        any(ch in v for ch in ("-", "/", ".")) or any(ch.isalpha() for ch in v) for v in values
    )
    if has_date_sep_or_month:
        dt_results = [coerce_datetime(v, date_order=date_order) for v in values]
        dt_ok = sum(1 for r in dt_results if r.ok)
        has_time = any(":" in v and r.ok for v, r in zip(values, dt_results, strict=True))
        if has_time and dt_ok / n >= threshold:
            return "datetime", n - dt_ok, None

        date_ok = sum(1 for v in values if coerce_date(v, date_order=date_order).ok)
        if date_ok / n >= threshold:
            return "date", n - date_ok, None

    # Integer vs Float
    int_ok = sum(1 for v in values if coerce_integer(v).ok)
    if int_ok / n >= threshold:
        return "integer", n - int_ok, None

    num_results = [coerce_float_or_decimal(v, allow_currency=False) for v in values]
    num_ok = sum(1 for r in num_results if r.ok)
    if num_ok / n >= threshold:
        max_dp = 0
        for r in num_results:
            if r.ok and "." in r.value:
                max_dp = max(max_dp, len(r.value.split(".", 1)[1]))
        return "float", n - num_ok, (max_dp if max_dp > 0 else None)

    return "string", 0, None


class CSVProfiler:
    """Profiles messy CSV datasets and infers deterministic schema contracts."""

    def __init__(
        self,
        *,
        null_tokens: list[str] | tuple[str, ...] = DEFAULT_NULL_TOKENS,
        header_normalization: str = "strip",
        date_order: str = "mdy",
        inference_threshold: float = 0.85,
    ) -> None:
        self.null_tokens = list(null_tokens)
        self.null_set = normalize_null_set(self.null_tokens)
        self.header_normalization = header_normalization
        self.date_order = date_order
        self.inference_threshold = inference_threshold

    def profile(
        self,
        path: str | Path,
        *,
        delimiter: str | None = None,
        encoding: str | None = None,
    ) -> DatasetProfile:
        p = Path(path)
        decoded = read_csv_file(p, delimiter=delimiter, encoding=encoding)
        expected_cols = len(decoded.headers)
        norm_headers = _deduplicate_headers(
            [normalize_header_name(h, mode=self.header_normalization) for h in decoded.headers]
        )

        empty_rows = 0
        ragged_short = 0
        ragged_long = 0
        non_empty_rows: list[list[str]] = []

        for row in decoded.rows:
            if not row or all(cell.strip() == "" for cell in row):
                empty_rows += 1
                continue
            if len(row) < expected_cols:
                ragged_short += 1
            elif len(row) > expected_cols:
                ragged_long += 1
            non_empty_rows.append(row)

        col_profiles: list[ColumnProfile] = []
        candidate_keys: list[str] = []

        for col_idx, (raw_h, norm_h) in enumerate(zip(decoded.headers, norm_headers, strict=True)):
            non_null_vals: list[str] = []
            null_counter: Counter[str] = Counter()
            ws_anomalies = 0
            cur_vals = 0
            pct_vals = 0

            for row in non_empty_rows:
                raw_cell = row[col_idx] if col_idx < len(row) else ""
                cleaned, ws_reasons = clean_whitespace(raw_cell, strip=True, collapse=False)
                if ws_reasons:
                    ws_anomalies += 1
                if is_null_token(cleaned, self.null_set):
                    token_label = cleaned if cleaned else "<empty>"
                    null_counter[token_label] += 1
                else:
                    non_null_vals.append(cleaned)
                    if looks_like_currency(cleaned):
                        cur_vals += 1
                    if looks_like_percent(cleaned):
                        pct_vals += 1

            inferred_type, failures, observed_dp = _infer_column_type(
                non_null_vals,
                date_order=self.date_order,
                threshold=self.inference_threshold,
            )

            distinct = len(set(non_null_vals))
            non_null_count = len(non_null_vals)
            null_count = len(non_empty_rows) - non_null_count
            uniq_ratio = (distinct / non_null_count) if non_null_count else 0.0

            samples: list[str] = []
            for v in non_null_vals:
                if v not in samples:
                    samples.append(v)
                if len(samples) >= 5:
                    break

            if non_null_count > 0 and null_count == 0 and uniq_ratio == 1.0:
                candidate_keys.append(norm_h)

            col_profiles.append(
                ColumnProfile(
                    index=col_idx,
                    raw_name=raw_h,
                    normalized_name=norm_h,
                    inferred_type=inferred_type,
                    total_rows=len(non_empty_rows),
                    non_null_count=non_null_count,
                    null_count=null_count,
                    distinct_count=distinct,
                    uniqueness_ratio=uniq_ratio,
                    null_tokens_seen=dict(null_counter),
                    whitespace_anomalies=ws_anomalies,
                    currency_values=cur_vals,
                    percent_values=pct_vals,
                    parse_failures=failures,
                    sample_values=samples,
                    decimal_places_observed=observed_dp,
                )
            )

        return DatasetProfile(
            path=str(p),
            input_sha256=decoded.input_sha256,
            detected_encoding=decoded.detected_encoding,
            bom_detected=decoded.bom_detected,
            transcoded_to_utf8=decoded.transcoded_to_utf8,
            original_line_endings=decoded.original_line_endings,
            delimiter=decoded.delimiter,
            raw_headers=decoded.headers,
            normalized_headers=norm_headers,
            total_rows=len(decoded.rows),
            empty_rows=empty_rows,
            ragged_short_rows=ragged_short,
            ragged_long_rows=ragged_long,
            columns=col_profiles,
            candidate_key_columns=candidate_keys,
        )

    def infer_contract(
        self,
        profile: DatasetProfile,
        *,
        key_columns: list[str] | None = None,
        dedup_strategy: str = "none",
        percent_mode: str = "ratio",
        ragged_policy: str = "pad_truncate",
    ) -> SchemaContract:
        """Convert a DatasetProfile into a ready-to-use SchemaContract."""
        cols: list[ColumnContract] = []
        for cp in profile.columns:
            aliases = [cp.raw_name] if cp.raw_name != cp.normalized_name else []
            dec_places = 2 if cp.inferred_type == "currency" else None
            cols.append(
                ColumnContract(
                    name=cp.normalized_name,
                    type=cp.inferred_type,
                    nullable=cp.null_count > 0 or cp.total_rows == 0,
                    aliases=aliases,
                    strip_whitespace=True,
                    decimal_places=dec_places,
                )
            )

        dup_keys = list(key_columns) if key_columns else []
        strategy = dedup_strategy
        if dup_keys and strategy == "none":
            strategy = "keep_first"

        contract = SchemaContract(
            columns=cols,
            delimiter=profile.delimiter,
            output_delimiter=",",
            header_normalization=self.header_normalization,
            null_tokens=list(self.null_tokens),
            date_order=self.date_order,
            percent_mode=percent_mode,
            ragged_rows=RaggedRowConfig(policy=ragged_policy, pad_value="", drop_empty_rows=True),
            duplicates=DuplicateConfig(key_columns=dup_keys, strategy=strategy),
        )
        contract.validate()
        return contract


def profile_csv(
    path: str | Path,
    *,
    delimiter: str | None = None,
    encoding: str | None = None,
    header_normalization: str = "strip",
    date_order: str = "mdy",
) -> DatasetProfile:
    """Convenience wrapper to profile a CSV file."""
    profiler = CSVProfiler(header_normalization=header_normalization, date_order=date_order)
    return profiler.profile(path, delimiter=delimiter, encoding=encoding)


def infer_contract(
    path: str | Path,
    *,
    delimiter: str | None = None,
    encoding: str | None = None,
    header_normalization: str = "strip",
    date_order: str = "mdy",
    percent_mode: str = "ratio",
    key_columns: list[str] | None = None,
    dedup_strategy: str = "none",
    ragged_policy: str = "pad_truncate",
) -> SchemaContract:
    """Convenience wrapper to profile a CSV file and infer a SchemaContract."""
    profiler = CSVProfiler(header_normalization=header_normalization, date_order=date_order)
    prof = profiler.profile(path, delimiter=delimiter, encoding=encoding)
    return profiler.infer_contract(
        prof,
        key_columns=key_columns,
        dedup_strategy=dedup_strategy,
        percent_mode=percent_mode,
        ragged_policy=ragged_policy,
    )
