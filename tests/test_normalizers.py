"""Unit tests for cell-level normalizers, date/numeric coercers, and TOML fallback."""

from __future__ import annotations

import pytest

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
    normalize_header_name,
    normalize_null_set,
)
from csv_schema_heal.toml_compat import TOMLDecodeError, dumps_toml, loads_toml, parse_toml_fallback


def test_clean_whitespace_strips_nbsp_invisible_and_control_chars() -> None:
    raw = " \ufeff\u200bHello\xa0\x07  World \t "
    cleaned, reasons = clean_whitespace(raw, strip=True, collapse=True)
    assert cleaned == "Hello World"
    assert "nbsp_normalized" in reasons
    assert "invisible_chars_removed" in reasons
    assert "control_chars_removed" in reasons
    assert "whitespace_trimmed" in reasons
    assert "whitespace_collapsed" in reasons


def test_null_token_matching_case_insensitive() -> None:
    null_set = normalize_null_set(DEFAULT_NULL_TOKENS)
    for token in ("", "   ", "N/A", "n/a", "NULL", "null", "None", "nil", "NaN", "-", "--", "?"):
        assert is_null_token(token, null_set)
    assert not is_null_token("0", null_set)
    assert not is_null_token("false", null_set)


def test_currency_coercion_handles_symbols_accounting_negatives_and_eu_format() -> None:
    assert coerce_currency("$1,234.50").value == "1234.50"
    assert coerce_currency("($1,234.5)").value == "-1234.50"
    assert coerce_currency("EUR 1.234,56").value == "1234.56"
    assert coerce_currency("-£99.9").value == "-99.90"
    assert coerce_currency("0.00").value == "0.00"
    assert not coerce_currency("12.5%").ok
    assert not coerce_currency("not-money").ok


def test_percent_coercion_ratio_and_number_modes() -> None:
    ratio = coerce_percent("45.25%", percent_mode="ratio")
    assert ratio.ok and ratio.value == "0.4525"
    assert "percent_converted_to_ratio" in ratio.reasons

    num = coerce_percent("45.25%", percent_mode="number")
    assert num.ok and num.value == "45.25"
    assert "percent_coerced_to_number" in num.reasons

    already_decimal = coerce_percent("0.15", percent_mode="ratio")
    assert already_decimal.ok and already_decimal.value == "0.15"

    assert not coerce_percent("$50").ok


def test_integer_and_float_coercion_edge_cases() -> None:
    assert coerce_integer("1,250").value == "1250"
    assert coerce_integer("+42").value == "42"
    assert coerce_integer("-0").value == "0"
    assert not coerce_integer("12.34").ok
    assert not coerce_integer("abc").ok

    assert coerce_float_or_decimal("1,250.500").value == "1250.5"
    assert coerce_float_or_decimal("12,75").value == "12.75"
    assert coerce_float_or_decimal("3.14159", decimal_places=2).value == "3.14"
    assert not coerce_float_or_decimal("$10.00", allow_currency=False).ok


def test_date_and_datetime_iso8601_standardization() -> None:
    assert coerce_date("03/15/2024", date_order="mdy").value == "2024-03-15"
    assert coerce_date("15/03/2024", date_order="mdy").value == "2024-03-15"
    assert coerce_date("04/05/2024", date_order="dmy").value == "2024-05-04"
    assert coerce_date("04/05/2024", date_order="mdy").value == "2024-04-05"
    assert coerce_date("Jan 5, 2024").value == "2024-01-05"
    assert coerce_date("5 January 2024").value == "2024-01-05"
    assert coerce_date("20240229").value == "2024-02-29"
    assert coerce_date("2024-05-01 14:30:00").value == "2024-05-01"
    # Invalid calendar dates must be rejected cleanly
    assert not coerce_date("2024-02-30").ok
    assert not coerce_date("2023-02-29").ok

    dt = coerce_datetime("03/15/2024 2:05 PM")
    assert dt.ok and dt.value == "2024-03-15T14:05:00"
    dt_tz = coerce_datetime("2024-03-15 08:00:00 +0000")
    assert dt_tz.ok and dt_tz.value == "2024-03-15T08:00:00Z"
    dt_date_only = coerce_datetime("2024-03-15")
    assert dt_date_only.ok and dt_date_only.value == "2024-03-15T00:00:00"


def test_boolean_and_header_normalization() -> None:
    assert coerce_boolean("YES").value == "true"
    assert coerce_boolean("0").value == "false"
    assert coerce_boolean("Off").value == "false"
    assert not coerce_boolean("maybe").ok

    assert normalize_header_name("  Order Date (USD)  ", mode="snake_case") == "order_date_usd"
    assert normalize_header_name("firstName", mode="snake_case") == "first_name"
    assert normalize_header_name("  Price  ", mode="strip") == "Price"


def test_toml_fallback_parser_and_roundtrip() -> None:
    sample = {
        "version": "1.0",
        "delimiter": ",",
        "null_tokens": ["", "N/A", "null", "-"],
        "ragged_rows": {"policy": "pad_truncate", "pad_value": "", "drop_empty_rows": True},
        "duplicates": {"key_columns": ["id"], "strategy": "merge_non_null"},
        "columns": [
            {"name": "id", "type": "integer", "nullable": False, "min_value": 1.0},
            {"name": "amount", "type": "currency", "nullable": True, "decimal_places": 2},
        ],
    }
    toml_text = dumps_toml(sample)
    parsed_fallback = parse_toml_fallback(toml_text)
    parsed_native = loads_toml(toml_text)
    assert parsed_fallback == sample
    assert parsed_native == sample

    with pytest.raises(TOMLDecodeError):
        parse_toml_fallback("not a valid line without equals")
