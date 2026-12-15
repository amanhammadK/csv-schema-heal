# csv-schema-heal

Deterministic CSV profiler, schema contract validator, and reproducible data-healing CLI with a full machine-readable JSON audit trail.

`csv-schema-heal` runs on the Python 3.10+ standard library with zero third-party runtime dependencies. Given a messy CSV file and either an inferred or explicit JSON/TOML schema contract, it produces clean UTF-8 (no BOM, LF) output and logs every modified cell, row-level repair, deduplication decision, and unresolved constraint violation.

## Capabilities

- **Encoding and BOM cleanup**: strips UTF-8/UTF-16/UTF-32 BOMs, decodes UTF-8 or falls back cleanly from Windows-1252/Latin-1, normalizes CRLF/CR line endings to LF, and sniffs delimiters (`,`, `;`, `\t`, `|`).
- **Ragged row repair**: drops blank rows and repairs rows shorter or longer than the header using `pad_truncate`, `merge_last`, `quarantine` (with separate quarantine CSV export), or strict `error`.
- **Whitespace and null-token normalization**: removes NBSP, zero-width, and control characters, trims/collapses whitespace, and maps configurable null tokens (`""`, `N/A`, `NA`, `null`, `None`, `nil`, `NaN`, `-`, `--`, `?`) to a canonical null representation or column default.
- **ISO-8601 date and datetime standardization**: normalizes slash/dash/dot dates (`mdy` or `dmy`), named-month dates (`Jan 5, 2024`, `5 January 2024`), compact `YYYYMMDD`, and timestamps with 12-hour clocks or timezone offsets to ISO-8601.
- **Currency and percent numeric coercion**: uses `decimal.Decimal` for exact financial math, converting currency symbols (`$`, `EUR`, `GBP`, etc.), accounting negatives (`($1,234.50)` -> `-1234.50`), European decimal commas (`1.234,56` -> `1234.56`), and percentages (`45.2%` -> `0.452` in `ratio` mode or `45.2` in `number` mode).
- **Duplicate-key resolution**: resolves duplicate composite or single keys deterministically using `keep_first`, `keep_last`, `merge_non_null` (backfills empty cells on the surviving row and logs every merged cell), or `drop_all`.
- **Full JSON healing receipt**: records input/output/contract SHA-256 hashes, file-level repairs, counts by transformation reason, every row action, every modified cell (`row`, `column`, `original`, `healed`, `reasons`), and any unresolved validation issues.

## Dataflow Architecture

```text
  messy.csv (BOM, CP1252, CRLF, ragged rows, "$1,200.50", "N/A", duplicates)
       |
       v
  +-----------------------+     +-----------------------------------+
  | io_utils              |     | schema (explicit JSON / TOML      |
  | BOM strip, transcode, |     | contract or profiler inference)   |
  | EOL & delimiter sniff |     +-----------------------------------+
  +-----------+-----------+                       |
              |                                   |
              v                                   v
  +-----------------------------------------------------------------+
  | CSVHealer                                                       |
  | 1. Header normalization & alias resolution                      |
  | 2. Ragged row repair (pad / truncate / merge_last / quarantine) |
  | 3. Cell normalization & typed Decimal/ISO-8601 coercion         |
  | 4. Constraint checks (nullable, min/max, enum, regex)           |
  | 5. Deterministic duplicate-key resolution                       |
  +-------------------------+--------------------+------------------+
                            |                    |
                            v                    v
                    healed.csv            receipt.json
                (UTF-8, LF, clean)    (SHA-256 + every cell/row diff)
```

## Installation

Install directly from GitHub:

```bash
pip install git+https://github.com/amanhammadK/csv-schema-heal.git
```

Or run via module invocation from a local clone:

```bash
python -m csv_schema_heal --help
```

## Quick Start

### 1. Profile a messy CSV

```bash
csv-schema-heal profile messy_orders.csv
```

Sample output:

```text
File: messy_orders.csv
SHA-256: 4f1a9c0e72b8d410...
Encoding: utf-8-sig (BOM: UTF-8, EOL: CRLF, Delimiter: ',')
Rows: 5 total, 1 empty, 1 short, 0 long
Candidate keys: order_id

Column       | Inferred Type | Non-Null | Nulls      | Distinct | Signals
-------------+---------------+----------+------------+----------+--------------
order_id     | integer       | 4        | 0 (0.0%)   | 3        | ws:4
signup_date  | date          | 3        | 1 (25.0%)  | 3        | ws:4
spend        | currency      | 3        | 1 (25.0%)  | 3        | ws:4, cur:3
margin       | percent       | 3        | 1 (25.0%)  | 3        | ws:4, pct:3
```

### 2. Infer a TOML or JSON schema contract

```bash
csv-schema-heal infer messy_orders.csv -o contract.toml \
  --key-columns order_id \
  --dedup-strategy merge_non_null
```

### 3. Heal the CSV with a full audit receipt

```bash
csv-schema-heal heal messy_orders.csv \
  -o clean_orders.csv \
  -s contract.toml \
  -r healing_receipt.json \
  --fail-on-unresolved
```

Sample output:

```text
Healed: messy_orders.csv -> clean_orders.csv
Contract: explicit (sha256: 91b3d20c45e67a12...)
Input SHA-256:  4f1a9c0e72b8d410...
Output SHA-256: a2c8e17f09d35b44...
File repairs: encoding=utf-8-sig, bom_stripped=UTF-8, eol_normalized=True, header_renames=4
Rows: 5 in -> 3 out (ragged_repaired=1, empty_dropped=1, duplicates_resolved=1, quarantined=0)
Cells: 11 modified / 16 inspected | Unresolved issues: 0
Changes by reason:
  - accounting_negative_normalized: 1
  - currency_coerced: 3
  - currency_symbol_stripped: 3
  - date_standardized: 3
  - null_token_normalized: 3
  - percent_converted_to_ratio: 3
  - whitespace_trimmed: 9
```

### 4. Validate output against the contract

```bash
csv-schema-heal validate clean_orders.csv -s contract.toml
```

```text
Validation: VALID
File: clean_orders.csv
Rows checked: 3 | Errors: 0 | Warnings: 0
```

## Schema Contract Example (TOML)

Contracts can be written in either `.toml` or `.json`:

```toml
version = "1.0"
delimiter = ","
output_delimiter = ","
header_normalization = "snake_case"
null_tokens = ["", "N/A", "NA", "null", "None", "nil", "NaN", "-", "--", "?"]
date_order = "mdy"
percent_mode = "ratio"

[ragged_rows]
policy = "pad_truncate"
pad_value = ""
drop_empty_rows = true

[duplicates]
key_columns = ["order_id"]
strategy = "merge_non_null"
ignore_empty_keys = true

[[columns]]
name = "order_id"
type = "integer"
nullable = false
unique = true
min_value = 1

[[columns]]
name = "status"
type = "string"
nullable = false
aliases = ["Order Status"]
allowed_values = ["open", "closed", "pending"]

[[columns]]
name = "spend"
type = "currency"
nullable = true
decimal_places = 2

[[columns]]
name = "signup_date"
type = "date"
nullable = true
```

## CLI Reference

| Command | Purpose | Key Flags | Exit Codes |
| :--- | :--- | :--- | :--- |
| `profile <input>` | Inspect encoding, BOM, delimiter, ragged rows, null tokens, and inferred column types | `--delimiter`, `--encoding`, `--header-mode`, `--date-order`, `--json`, `-o/--output` | `0` ok, `2` error |
| `infer <input>` | Generate a JSON or TOML schema contract from a sample CSV | `-o/--output`, `--format json\|toml`, `--key-columns`, `--dedup-strategy`, `--ragged-policy`, `--percent-mode`, `--date-order` | `0` ok, `2` error |
| `validate <input> -s <schema>` | Check a CSV against a schema contract without modifying it | `-s/--schema`, `--lenient`, `--max-issues`, `--json`, `--delimiter`, `--encoding` | `0` valid, `1` violations, `2` error |
| `heal <input> -o <output>` | Repair a CSV deterministically and emit a JSON healing receipt | `-o/--output`, `-s/--schema`, `-r/--receipt`, `--quarantine`, `--key-columns`, `--dedup-strategy`, `--ragged-policy`, `--fail-on-unresolved`, `--json` | `0` ok, `1` unresolved issues (with `--fail-on-unresolved`), `2` error |

## Python API

```python
from csv_schema_heal import heal_csv, load_contract, validate_csv

contract = load_contract("contract.toml")
receipt = heal_csv(
    "messy_orders.csv",
    "clean_orders.csv",
    contract=contract,
    receipt_path="healing_receipt.json",
)
report = validate_csv("clean_orders.csv", contract, strict=True)
assert report.valid
print(receipt.summary)
```

## Development and Testing

```bash
pip install -e ".[dev]"
ruff check src tests
ruff format --check src tests
pytest -q
```

## License

MIT License. See [LICENSE](LICENSE).
