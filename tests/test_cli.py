"""End-to-end CLI tests covering subcommands, JSON/text outputs, and exit codes."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from csv_schema_heal.cli import main


def test_cli_profile_text_and_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    sample = tmp_path / "sample.csv"
    sample.write_text(
        "id,joined,revenue\n1,01/10/2024,$250.00\n2,01/11/2024,N/A\n",
        encoding="utf-8",
    )

    rc_text = main(["profile", str(sample)])
    assert rc_text == 0
    out_text = capsys.readouterr().out
    assert "Inferred Type" in out_text
    assert "currency" in out_text

    rc_json = main(["profile", str(sample), "--json"])
    assert rc_json == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["total_rows"] == 2
    assert payload["columns"][2]["inferred_type"] == "currency"


def test_cli_infer_validate_heal_roundtrip(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    messy = tmp_path / "messy.csv"
    messy.write_text(
        "id,signup_date,amount,rate\n"
        '1,02/20/2024,"$1,000.00",15%\n'
        '1,02/20/2024,"$1,000.00",15%\n'
        "2,null,($25.5),N/A\n",
        encoding="utf-8",
    )
    schema_toml = tmp_path / "contract.toml"
    rc_infer = main(
        [
            "infer",
            str(messy),
            "-o",
            str(schema_toml),
            "--key-columns",
            "id",
            "--dedup-strategy",
            "keep_first",
        ]
    )
    assert rc_infer == 0
    assert schema_toml.exists()
    capsys.readouterr()

    # Validate raw messy file -> exit 1
    rc_val_fail = main(["validate", str(messy), "-s", str(schema_toml), "--json"])
    assert rc_val_fail == 1
    val_payload = json.loads(capsys.readouterr().out)
    assert val_payload["valid"] is False
    assert val_payload["error_count"] > 0

    # Heal messy file with receipt -> exit 0
    healed = tmp_path / "healed.csv"
    receipt_path = tmp_path / "receipt.json"
    rc_heal = main(
        [
            "heal",
            str(messy),
            "-o",
            str(healed),
            "-s",
            str(schema_toml),
            "-r",
            str(receipt_path),
            "--fail-on-unresolved",
        ]
    )
    assert rc_heal == 0
    heal_out = capsys.readouterr().out
    assert "Healed:" in heal_out
    assert receipt_path.exists()

    # Validate healed file -> exit 0
    rc_val_ok = main(["validate", str(healed), "-s", str(schema_toml)])
    assert rc_val_ok == 0
    assert "Validation: VALID" in capsys.readouterr().out


def test_cli_fail_on_unresolved_and_error_exit_codes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    schema_json = tmp_path / "schema.json"
    schema_json.write_text(
        json.dumps(
            {
                "columns": [
                    {"name": "id", "type": "integer", "nullable": False},
                    {"name": "qty", "type": "integer", "nullable": False},
                ]
            }
        ),
        encoding="utf-8",
    )
    bad_csv = tmp_path / "bad.csv"
    bad_csv.write_text("id,qty\n1,abc\n", encoding="utf-8")
    out_csv = tmp_path / "out.csv"

    rc_unresolved = main(
        [
            "heal",
            str(bad_csv),
            "-o",
            str(out_csv),
            "-s",
            str(schema_json),
            "--fail-on-unresolved",
            "--json",
        ]
    )
    assert rc_unresolved == 1
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["summary"]["unresolved_issues"] == 1

    # Missing file -> exit 2
    rc_missing = main(["profile", str(tmp_path / "does_not_exist.csv")])
    assert rc_missing == 2
    assert "Error:" in capsys.readouterr().err

    # Malformed contract -> exit 2
    bad_schema = tmp_path / "broken.json"
    bad_schema.write_text("{not valid json", encoding="utf-8")
    rc_bad_schema = main(["validate", str(bad_csv), "-s", str(bad_schema)])
    assert rc_bad_schema == 2
    assert "Error:" in capsys.readouterr().err
