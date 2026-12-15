"""Integration tests for profiling, contract I/O, validation, and deterministic healing."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

from csv_schema_heal import (
    ColumnContract,
    DuplicateConfig,
    RaggedRowConfig,
    SchemaContract,
    SchemaError,
    heal_csv,
    infer_contract,
    load_contract,
    profile_csv,
    save_contract,
    validate_csv,
)


def _read_rows(path: Path) -> list[list[str]]:
    with path.open("r", encoding="utf-8", newline="") as fh:
        return list(csv.reader(fh))


def test_bom_cp1252_and_crlf_cleanup(tmp_path: Path) -> None:
    # UTF-8 with BOM + CRLF + messy whitespace/nulls/currency/dates
    raw_csv = (
        "\ufeff  id , Customer Name , Signup Date , Spend , Margin , Active \r\n"
        ' 1 , Alice , 01/15/2024 ," $1,200.50 ", 12.5% , YES \r\n'
        " 2 , Bob , N/A , ($45.00) , - , no \r\n"
        "\r\n"
        " 3 , Cara , 2024/03/01 , null , 5% , 1 \r\n"
    )
    in_file = tmp_path / "messy.csv"
    in_file.write_bytes(raw_csv.encode("utf-8"))

    prof = profile_csv(in_file)
    assert prof.bom_detected == "UTF-8"
    assert prof.original_line_endings == "CRLF"
    assert prof.empty_rows == 1
    types = {c.normalized_name: c.inferred_type for c in prof.columns}
    assert types == {
        "id": "integer",
        "Customer Name": "string",
        "Signup Date": "date",
        "Spend": "currency",
        "Margin": "percent",
        "Active": "boolean",
    }

    out_file = tmp_path / "healed.csv"
    receipt_file = tmp_path / "receipt.json"
    receipt = heal_csv(in_file, out_file, receipt_path=receipt_file)

    assert receipt.file_repairs["bom_stripped"] == "UTF-8"
    assert receipt.file_repairs["line_endings_normalized"] is True
    assert receipt.summary["empty_rows_dropped"] == 1
    assert receipt.summary["output_rows"] == 3
    assert receipt.summary["cells_modified"] > 0

    out_bytes = out_file.read_bytes()
    assert not out_bytes.startswith(b"\xef\xbb\xbf")
    assert b"\r\n" not in out_bytes

    rows = _read_rows(out_file)
    assert rows == [
        ["id", "Customer Name", "Signup Date", "Spend", "Margin", "Active"],
        ["1", "Alice", "2024-01-15", "1200.50", "0.125", "true"],
        ["2", "Bob", "", "-45.00", "", "false"],
        ["3", "Cara", "2024-03-01", "", "0.05", "true"],
    ]

    # Verify machine-readable receipt file matches returned object
    receipt_json = json.loads(receipt_file.read_text(encoding="utf-8"))
    assert receipt_json["summary"]["output_rows"] == 3
    assert len(receipt_json["cell_changes"]) == receipt.summary["cells_modified"]


def test_cp1252_non_utf8_transcoding(tmp_path: Path) -> None:
    in_file = tmp_path / "latin.csv"
    # Includes accented character and euro symbol encoded in cp1252
    content = 'id,label,price\n1,Caf\xe9,"\u20ac15,50"\n'
    in_file.write_bytes(content.encode("cp1252"))

    out_file = tmp_path / "utf8.csv"
    contract = SchemaContract(
        columns=[
            ColumnContract(name="id", type="integer", nullable=False),
            ColumnContract(name="label", type="string", nullable=False),
            ColumnContract(name="price", type="currency", nullable=False, decimal_places=2),
        ]
    )
    receipt = heal_csv(in_file, out_file, contract=contract)
    assert receipt.file_repairs["detected_encoding"] == "cp1252"
    assert receipt.file_repairs["transcoded_to_utf8"] is True
    rows = _read_rows(out_file)
    assert rows[1] == ["1", "Café", "15.50"]


def test_ragged_row_policies_pad_truncate_merge_and_quarantine(tmp_path: Path) -> None:
    in_file = tmp_path / "ragged.csv"
    in_file.write_text(
        "id,name,notes\n1,Alice\n2,Bob,part1,part2,part3\n3,Cara,ok\n",
        encoding="utf-8",
    )

    # 1. pad_truncate
    out_pt = tmp_path / "out_pt.csv"
    rec_pt = heal_csv(in_file, out_pt, ragged_policy="pad_truncate")
    assert rec_pt.summary["ragged_rows_repaired"] == 2
    assert _read_rows(out_pt) == [
        ["id", "name", "notes"],
        ["1", "Alice", ""],
        ["2", "Bob", "part1"],
        ["3", "Cara", "ok"],
    ]

    # 2. merge_last
    out_ml = tmp_path / "out_ml.csv"
    rec_ml = heal_csv(in_file, out_ml, ragged_policy="merge_last")
    assert rec_ml.summary["ragged_rows_repaired"] == 2
    assert _read_rows(out_ml)[2] == ["2", "Bob", "part1 part2 part3"]

    # 3. quarantine
    out_q = tmp_path / "out_q.csv"
    q_file = tmp_path / "quarantine.csv"
    rec_q = heal_csv(in_file, out_q, ragged_policy="quarantine", quarantine_path=q_file)
    assert rec_q.summary["quarantined_rows"] == 2
    assert rec_q.summary["output_rows"] == 1
    assert _read_rows(out_q) == [["id", "name", "notes"], ["3", "Cara", "ok"]]
    assert q_file.exists()
    assert len(_read_rows(q_file)) == 3  # header + 2 quarantined rows


@pytest.mark.parametrize(
    ("strategy", "expected_rows", "expected_resolved"),
    [
        (
            "keep_first",
            [
                ["id", "email", "city"],
                ["1", "a@example.com", ""],
                ["2", "b@example.com", "NYC"],
            ],
            2,
        ),
        (
            "keep_last",
            [
                ["id", "email", "city"],
                ["2", "b@example.com", "NYC"],
                ["1", "a-new@example.com", "Boston"],
            ],
            2,
        ),
        (
            "merge_non_null",
            [
                ["id", "email", "city"],
                ["1", "a@example.com", "Boston"],
                ["2", "b@example.com", "NYC"],
            ],
            2,
        ),
        (
            "drop_all",
            [
                ["id", "email", "city"],
                ["2", "b@example.com", "NYC"],
            ],
            3,
        ),
    ],
)
def test_duplicate_key_resolution_strategies(
    tmp_path: Path,
    strategy: str,
    expected_rows: list[list[str]],
    expected_resolved: int,
) -> None:
    in_file = tmp_path / "dups.csv"
    in_file.write_text(
        "id,email,city\n"
        "1,a@example.com,N/A\n"
        "1,a-mid@example.com,Boston\n"
        "2,b@example.com,NYC\n"
        "1,a-new@example.com,Boston\n",
        encoding="utf-8",
    )
    out_file = tmp_path / f"out_{strategy}.csv"
    rec = heal_csv(in_file, out_file, key_columns=["id"], dedup_strategy=strategy)
    assert _read_rows(out_file) == expected_rows
    assert rec.summary["duplicates_resolved"] == expected_resolved


def test_contract_json_and_toml_roundtrip_and_strict_validation(tmp_path: Path) -> None:
    contract = SchemaContract(
        header_normalization="snake_case",
        date_order="mdy",
        percent_mode="ratio",
        ragged_rows=RaggedRowConfig(policy="pad_truncate"),
        duplicates=DuplicateConfig(key_columns=["order_id"], strategy="keep_first"),
        columns=[
            ColumnContract(
                name="order_id", type="integer", nullable=False, unique=True, min_value=1
            ),
            ColumnContract(
                name="status",
                type="string",
                nullable=False,
                allowed_values=["open", "closed", "pending"],
                aliases=["Order Status"],
            ),
            ColumnContract(
                name="amount", type="currency", nullable=False, min_value=0.0, decimal_places=2
            ),
            ColumnContract(name="created_at", type="date", nullable=False),
        ],
    )

    json_path = tmp_path / "contract.json"
    toml_path = tmp_path / "contract.toml"
    save_contract(contract, json_path)
    save_contract(contract, toml_path)

    loaded_json = load_contract(json_path)
    loaded_toml = load_contract(toml_path)
    assert loaded_json.sha256() == contract.sha256()
    assert loaded_toml.sha256() == contract.sha256()

    messy = tmp_path / "orders.csv"
    messy.write_text(
        "Order ID,Order Status,Amount,Created At\n"
        "101,OPEN,$45.5,02/14/2024\n"
        '102,Closed,"$1,000.00",Feb 15 2024\n'
        "101,open,$45.50,2024-02-14\n",
        encoding="utf-8",
    )

    # Before healing: strict validation catches non-canonical formats & duplicate key
    before = validate_csv(messy, loaded_toml, strict=True)
    assert not before.valid
    assert "duplicate_key" in before.issues_by_rule

    # Heal with contract -> after healing, strict validation passes with zero errors
    healed = tmp_path / "orders_healed.csv"
    receipt = heal_csv(messy, healed, contract=loaded_toml)
    assert receipt.summary["unresolved_issues"] == 0
    assert receipt.summary["duplicates_resolved"] == 1

    after = validate_csv(healed, loaded_toml, strict=True)
    assert after.valid, after.to_dict()
    assert after.error_count == 0


def test_deterministic_reproducibility_identical_output_and_receipt(tmp_path: Path) -> None:
    in_file = tmp_path / "repro.csv"
    in_file.write_text(
        "id,date,price,rate\n1,03/01/2024,$10.5,5%\n2,N/A,($2.00),10%\n",
        encoding="utf-8",
    )
    out1 = tmp_path / "out1.csv"
    out2 = tmp_path / "out2.csv"
    r1 = heal_csv(in_file, out1)
    r2 = heal_csv(in_file, out2)

    assert out1.read_bytes() == out2.read_bytes()
    assert r1.output_sha256 == r2.output_sha256
    assert r1.summary == r2.summary
    assert [c.to_dict() for c in r1.cell_changes] == [c.to_dict() for c in r2.cell_changes]


def test_unresolved_issues_recorded_for_uncoercible_and_bounds_violations(tmp_path: Path) -> None:
    contract = SchemaContract(
        columns=[
            ColumnContract(name="id", type="integer", nullable=False, min_value=1),
            ColumnContract(
                name="email", type="string", nullable=False, pattern=r"^[^@]+@[^@]+\.[^@]+$"
            ),
            ColumnContract(name="score", type="float", nullable=True, max_value=100.0),
        ]
    )
    in_file = tmp_path / "bad.csv"
    in_file.write_text(
        "id,email,score\nnot-an-int,bad-email,150.5\n2,N/A,88.0\n",
        encoding="utf-8",
    )
    out_file = tmp_path / "bad_out.csv"
    receipt = heal_csv(in_file, out_file, contract=contract)
    rules = {u.rule for u in receipt.unresolved_issues}
    assert {"type_coercion_failed", "pattern_mismatch", "above_max", "null_not_allowed"} <= rules


def test_invalid_schema_raises_schema_error() -> None:
    with pytest.raises(SchemaError):
        SchemaContract.from_dict({"columns": []})
    with pytest.raises(SchemaError):
        SchemaContract.from_dict({"columns": [{"name": "a", "type": "bogus"}]})
    with pytest.raises(SchemaError):
        SchemaContract.from_dict(
            {
                "columns": [{"name": "a", "type": "integer"}],
                "duplicates": {"key_columns": ["missing"], "strategy": "keep_first"},
            }
        )


def test_semicolon_delimiter_auto_sniffing_and_infer_contract(tmp_path: Path) -> None:
    in_file = tmp_path / "eu.csv"
    in_file.write_text(
        "id;event_date;amount\n1;15/04/2024;€1.200,50\n2;16/04/2024;€85,00\n",
        encoding="utf-8",
    )
    contract = infer_contract(in_file, date_order="dmy")
    assert contract.delimiter == ";"
    assert contract.output_delimiter == ","
    assert [c.type for c in contract.columns] == ["integer", "date", "currency"]

    out_file = tmp_path / "eu_clean.csv"
    heal_csv(in_file, out_file, contract=contract)
    assert _read_rows(out_file) == [
        ["id", "event_date", "amount"],
        ["1", "2024-04-15", "1200.50"],
        ["2", "2024-04-16", "85.00"],
    ]
