"""Deterministic CSV profiler, schema contract validator, and reproducible data-healing library."""

from csv_schema_heal.healer import (
    PACKAGE_VERSION,
    CellChange,
    CSVHealer,
    HealingIssue,
    HealingReceipt,
    RowAction,
    heal_csv,
)
from csv_schema_heal.profiler import (
    ColumnProfile,
    CSVProfiler,
    DatasetProfile,
    infer_contract,
    profile_csv,
)
from csv_schema_heal.schema import (
    ColumnContract,
    DuplicateConfig,
    RaggedRowConfig,
    SchemaContract,
    SchemaError,
    load_contract,
    save_contract,
)
from csv_schema_heal.validator import (
    CSVValidator,
    ValidationIssue,
    ValidationReport,
    validate_csv,
)

__version__ = PACKAGE_VERSION

__all__ = [
    "CSVHealer",
    "CSVProfiler",
    "CSVValidator",
    "CellChange",
    "ColumnContract",
    "ColumnProfile",
    "DatasetProfile",
    "DuplicateConfig",
    "HealingIssue",
    "HealingReceipt",
    "RaggedRowConfig",
    "RowAction",
    "SchemaContract",
    "SchemaError",
    "ValidationIssue",
    "ValidationReport",
    "__version__",
    "heal_csv",
    "infer_contract",
    "load_contract",
    "profile_csv",
    "save_contract",
    "validate_csv",
]
