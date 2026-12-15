"""Schema contract model and JSON/TOML serialization."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from csv_schema_heal.normalizers import DEFAULT_NULL_TOKENS
from csv_schema_heal.toml_compat import dumps_toml, loads_toml

SUPPORTED_TYPES: frozenset[str] = frozenset(
    {
        "string",
        "integer",
        "float",
        "decimal",
        "currency",
        "percent",
        "boolean",
        "date",
        "datetime",
    }
)

SUPPORTED_RAGGED_POLICIES: frozenset[str] = frozenset(
    {"pad_truncate", "merge_last", "quarantine", "error"}
)

SUPPORTED_DEDUP_STRATEGIES: frozenset[str] = frozenset(
    {"none", "keep_first", "keep_last", "merge_non_null", "drop_all"}
)

SUPPORTED_CASE_MODES: frozenset[str] = frozenset({"preserve", "lower", "upper", "title"})
SUPPORTED_HEADER_MODES: frozenset[str] = frozenset({"none", "strip", "snake_case"})
SUPPORTED_DATE_ORDERS: frozenset[str] = frozenset({"mdy", "dmy"})
SUPPORTED_PERCENT_MODES: frozenset[str] = frozenset({"ratio", "number"})


class SchemaError(ValueError):
    """Raised when a schema contract is malformed or invalid."""


@dataclass
class ColumnContract:
    """Contract rules for a single CSV column."""

    name: str
    type: str = "string"
    nullable: bool = True
    aliases: list[str] = field(default_factory=list)
    default: str | None = None
    strip_whitespace: bool = True
    collapse_whitespace: bool = False
    case: str = "preserve"
    decimal_places: int | None = None
    percent_mode: str | None = None
    date_order: str | None = None
    min_value: float | None = None
    max_value: float | None = None
    allowed_values: list[str] | None = None
    pattern: str | None = None
    unique: bool = False

    def validate(self) -> None:
        if not self.name or not isinstance(self.name, str):
            raise SchemaError("Column name must be a non-empty string")
        if self.type not in SUPPORTED_TYPES:
            raise SchemaError(
                f"Column {self.name!r}: unsupported type {self.type!r} "
                f"(expected one of {sorted(SUPPORTED_TYPES)})"
            )
        if self.case not in SUPPORTED_CASE_MODES:
            raise SchemaError(
                f"Column {self.name!r}: unsupported case {self.case!r} "
                f"(expected one of {sorted(SUPPORTED_CASE_MODES)})"
            )
        if self.percent_mode is not None and self.percent_mode not in SUPPORTED_PERCENT_MODES:
            raise SchemaError(
                f"Column {self.name!r}: unsupported percent_mode {self.percent_mode!r}"
            )
        if self.date_order is not None and self.date_order not in SUPPORTED_DATE_ORDERS:
            raise SchemaError(f"Column {self.name!r}: unsupported date_order {self.date_order!r}")
        if self.decimal_places is not None and self.decimal_places < 0:
            raise SchemaError(f"Column {self.name!r}: decimal_places must be >= 0")
        if (
            self.min_value is not None
            and self.max_value is not None
            and self.min_value > self.max_value
        ):
            raise SchemaError(
                f"Column {self.name!r}: min_value ({self.min_value}) > max_value ({self.max_value})"
            )

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "name": self.name,
            "type": self.type,
            "nullable": self.nullable,
        }
        if self.aliases:
            data["aliases"] = list(self.aliases)
        if self.default is not None:
            data["default"] = self.default
        if not self.strip_whitespace:
            data["strip_whitespace"] = False
        if self.collapse_whitespace:
            data["collapse_whitespace"] = True
        if self.case != "preserve":
            data["case"] = self.case
        if self.decimal_places is not None:
            data["decimal_places"] = self.decimal_places
        if self.percent_mode is not None:
            data["percent_mode"] = self.percent_mode
        if self.date_order is not None:
            data["date_order"] = self.date_order
        if self.min_value is not None:
            data["min_value"] = float(self.min_value)
        if self.max_value is not None:
            data["max_value"] = float(self.max_value)
        if self.allowed_values is not None:
            data["allowed_values"] = list(self.allowed_values)
        if self.pattern is not None:
            data["pattern"] = self.pattern
        if self.unique:
            data["unique"] = True
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ColumnContract:
        if not isinstance(data, dict):
            raise SchemaError("Each column definition must be a mapping")
        col = cls(
            name=str(data.get("name", "")),
            type=str(data.get("type", "string")),
            nullable=bool(data.get("nullable", True)),
            aliases=[str(a) for a in data.get("aliases", [])],
            default=None if data.get("default") is None else str(data["default"]),
            strip_whitespace=bool(data.get("strip_whitespace", True)),
            collapse_whitespace=bool(data.get("collapse_whitespace", False)),
            case=str(data.get("case", "preserve")),
            decimal_places=(
                None if data.get("decimal_places") is None else int(data["decimal_places"])
            ),
            percent_mode=(None if data.get("percent_mode") is None else str(data["percent_mode"])),
            date_order=None if data.get("date_order") is None else str(data["date_order"]),
            min_value=None if data.get("min_value") is None else float(data["min_value"]),
            max_value=None if data.get("max_value") is None else float(data["max_value"]),
            allowed_values=(
                None
                if data.get("allowed_values") is None
                else [str(v) for v in data["allowed_values"]]
            ),
            pattern=None if data.get("pattern") is None else str(data["pattern"]),
            unique=bool(data.get("unique", False)),
        )
        col.validate()
        return col


@dataclass
class RaggedRowConfig:
    """Configuration for repairing rows whose cell count differs from header count."""

    policy: str = "pad_truncate"
    pad_value: str = ""
    drop_empty_rows: bool = True

    def validate(self) -> None:
        if self.policy not in SUPPORTED_RAGGED_POLICIES:
            raise SchemaError(
                f"Unsupported ragged_rows.policy {self.policy!r} "
                f"(expected one of {sorted(SUPPORTED_RAGGED_POLICIES)})"
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "policy": self.policy,
            "pad_value": self.pad_value,
            "drop_empty_rows": self.drop_empty_rows,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RaggedRowConfig:
        cfg = cls(
            policy=str(data.get("policy", "pad_truncate")),
            pad_value=str(data.get("pad_value", "")),
            drop_empty_rows=bool(data.get("drop_empty_rows", True)),
        )
        cfg.validate()
        return cfg


@dataclass
class DuplicateConfig:
    """Configuration for deterministic duplicate-key detection and resolution."""

    key_columns: list[str] = field(default_factory=list)
    strategy: str = "none"
    ignore_empty_keys: bool = True

    def validate(self, known_columns: set[str]) -> None:
        if self.strategy not in SUPPORTED_DEDUP_STRATEGIES:
            raise SchemaError(
                f"Unsupported duplicates.strategy {self.strategy!r} "
                f"(expected one of {sorted(SUPPORTED_DEDUP_STRATEGIES)})"
            )
        if self.strategy != "none" and not self.key_columns:
            raise SchemaError("duplicates.key_columns must be non-empty when strategy != 'none'")
        missing = [c for c in self.key_columns if c not in known_columns]
        if missing and known_columns:
            raise SchemaError(f"duplicates.key_columns references unknown columns: {missing}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "key_columns": list(self.key_columns),
            "strategy": self.strategy,
            "ignore_empty_keys": self.ignore_empty_keys,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> DuplicateConfig:
        return cls(
            key_columns=[str(c) for c in data.get("key_columns", [])],
            strategy=str(data.get("strategy", "none")),
            ignore_empty_keys=bool(data.get("ignore_empty_keys", True)),
        )


@dataclass
class SchemaContract:
    """Complete deterministic CSV schema and healing contract."""

    columns: list[ColumnContract]
    version: str = "1.0"
    delimiter: str = ","
    output_delimiter: str = ","
    header_normalization: str = "strip"
    null_tokens: list[str] = field(default_factory=lambda: list(DEFAULT_NULL_TOKENS))
    null_replacement: str = ""
    date_order: str = "mdy"
    percent_mode: str = "ratio"
    keep_extra_columns: bool = False
    ragged_rows: RaggedRowConfig = field(default_factory=RaggedRowConfig)
    duplicates: DuplicateConfig = field(default_factory=DuplicateConfig)

    def validate(self) -> None:
        if not self.columns:
            raise SchemaError("Schema contract must define at least one column")
        if self.header_normalization not in SUPPORTED_HEADER_MODES:
            raise SchemaError(f"Unsupported header_normalization {self.header_normalization!r}")
        if self.date_order not in SUPPORTED_DATE_ORDERS:
            raise SchemaError(f"Unsupported date_order {self.date_order!r}")
        if self.percent_mode not in SUPPORTED_PERCENT_MODES:
            raise SchemaError(f"Unsupported percent_mode {self.percent_mode!r}")

        seen: set[str] = set()
        for col in self.columns:
            col.validate()
            if col.name in seen:
                raise SchemaError(f"Duplicate column name in contract: {col.name!r}")
            seen.add(col.name)

        self.ragged_rows.validate()
        self.duplicates.validate(seen)

    def column_map(self) -> dict[str, ColumnContract]:
        return {col.name: col for col in self.columns}

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "delimiter": self.delimiter,
            "output_delimiter": self.output_delimiter,
            "header_normalization": self.header_normalization,
            "null_tokens": list(self.null_tokens),
            "null_replacement": self.null_replacement,
            "date_order": self.date_order,
            "percent_mode": self.percent_mode,
            "keep_extra_columns": self.keep_extra_columns,
            "ragged_rows": self.ragged_rows.to_dict(),
            "duplicates": self.duplicates.to_dict(),
            "columns": [c.to_dict() for c in self.columns],
        }

    def sha256(self) -> str:
        canonical = json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":")).encode(
            "utf-8"
        )
        return hashlib.sha256(canonical).hexdigest()

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SchemaContract:
        if not isinstance(data, dict):
            raise SchemaError("Schema contract root must be a mapping")
        raw_cols = data.get("columns")
        if not isinstance(raw_cols, list):
            raise SchemaError("Schema contract must include a 'columns' list")
        columns = [ColumnContract.from_dict(item) for item in raw_cols]
        ragged_raw = data.get("ragged_rows", {})
        dup_raw = data.get("duplicates", {})
        contract = cls(
            version=str(data.get("version", "1.0")),
            delimiter=str(data.get("delimiter", ",")),
            output_delimiter=str(data.get("output_delimiter", data.get("delimiter", ","))),
            header_normalization=str(data.get("header_normalization", "strip")),
            null_tokens=(
                [str(t) for t in data["null_tokens"]]
                if "null_tokens" in data
                else list(DEFAULT_NULL_TOKENS)
            ),
            null_replacement=str(data.get("null_replacement", "")),
            date_order=str(data.get("date_order", "mdy")),
            percent_mode=str(data.get("percent_mode", "ratio")),
            keep_extra_columns=bool(data.get("keep_extra_columns", False)),
            ragged_rows=RaggedRowConfig.from_dict(
                ragged_raw if isinstance(ragged_raw, dict) else {}
            ),
            duplicates=DuplicateConfig.from_dict(dup_raw if isinstance(dup_raw, dict) else {}),
            columns=columns,
        )
        contract.validate()
        return contract


def load_contract(path: str | Path) -> SchemaContract:
    """Load a SchemaContract from a ``.json`` or ``.toml`` file."""
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"Schema contract not found: {p}")
    text = p.read_text(encoding="utf-8")
    suffix = p.suffix.lower()
    if suffix == ".json":
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise SchemaError(f"Invalid JSON contract {p}: {exc}") from exc
    elif suffix == ".toml":
        try:
            data = loads_toml(text)
        except ValueError as exc:
            raise SchemaError(f"Invalid TOML contract {p}: {exc}") from exc
    else:
        # Attempt JSON first, then TOML.
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            try:
                data = loads_toml(text)
            except ValueError as exc:
                raise SchemaError(f"Could not parse contract {p} as JSON or TOML: {exc}") from exc
    return SchemaContract.from_dict(data)


def save_contract(
    contract: SchemaContract,
    path: str | Path,
    *,
    fmt: str | None = None,
) -> None:
    """Write a SchemaContract to JSON or TOML."""
    p = Path(path)
    resolved_fmt = fmt.lower() if fmt else ("toml" if p.suffix.lower() == ".toml" else "json")
    p.parent.mkdir(parents=True, exist_ok=True)
    if resolved_fmt == "json":
        p.write_text(json.dumps(contract.to_dict(), indent=2) + "\n", encoding="utf-8")
    elif resolved_fmt == "toml":
        p.write_text(dumps_toml(contract.to_dict()), encoding="utf-8")
    else:
        raise SchemaError(f"Unsupported contract format {resolved_fmt!r} (use 'json' or 'toml')")
