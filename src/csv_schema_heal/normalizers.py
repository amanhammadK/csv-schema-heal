"""Deterministic cell-level normalizers, parsers, and type coercers."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

DEFAULT_NULL_TOKENS: tuple[str, ...] = (
    "",
    "n/a",
    "na",
    "null",
    "none",
    "nil",
    "nan",
    "-",
    "--",
    "?",
)

TRUE_TOKENS: frozenset[str] = frozenset({"true", "t", "yes", "y", "1", "on"})
FALSE_TOKENS: frozenset[str] = frozenset({"false", "f", "no", "n", "0", "off"})

# Invisible characters often introduced by spreadsheet exports or web scrapes.
_INVISIBLE_CHARS_RE = re.compile(r"[\ufeff\u200b\u200c\u200d\u2060]")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_MULTI_SPACE_RE = re.compile(r"[ \t\r\n]+")

_CURRENCY_PREFIX_SUFFIX_RE = re.compile(
    r"^(?:USD|EUR|GBP|CAD|AUD|JPY|INR|CHF|CNY|NZD|SGD|HKD|SEK|NOK|DKK|[$€£¥₹])\s*"
    r"|\s*(?:USD|EUR|GBP|CAD|AUD|JPY|INR|CHF|CNY|NZD|SGD|HKD|SEK|NOK|DKK|[$€£¥₹])$",
    re.IGNORECASE,
)

_MONTH_NAMES: dict[str, int] = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}

_ISO_DATE_RE = re.compile(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})$")
_COMPACT_DATE_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})$")
_SLASH_DATE_RE = re.compile(r"^(\d{1,2})[-/.](\d{1,2})[-/.](\d{2,4})$")
_MONTH_DAY_YEAR_RE = re.compile(r"^([A-Za-z]{3,9})\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})$")
_DAY_MONTH_YEAR_RE = re.compile(
    r"^(\d{1,2})(?:st|nd|rd|th)?[\s-]+([A-Za-z]{3,9})\.?[\s,-]+(\d{4})$"
)
_YEAR_MONTH_DAY_TEXT_RE = re.compile(r"^(\d{4})[\s-]+([A-Za-z]{3,9})\.?[\s-]+(\d{1,2})$")

_DATETIME_SPLIT_RE = re.compile(
    r"^(.+?)(?:[T\s]+)(\d{1,2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?)\s*(AM|PM|am|pm)?\s*(Z|[+-]\d{2}:?\d{2})?$"
)


@dataclass(frozen=True)
class CoercionResult:
    """Result of coercing a single non-null string value to a target type."""

    ok: bool
    value: str
    reasons: tuple[str, ...] = ()
    error: str | None = None


def clean_whitespace(
    raw: str,
    *,
    strip: bool = True,
    collapse: bool = False,
) -> tuple[str, list[str]]:
    """Clean invisible/control characters, NBSP, and whitespace deterministically."""
    reasons: list[str] = []
    val = raw

    if "\xa0" in val:
        val = val.replace("\xa0", " ")
        reasons.append("nbsp_normalized")

    cleaned_inv = _INVISIBLE_CHARS_RE.sub("", val)
    if cleaned_inv != val:
        val = cleaned_inv
        reasons.append("invisible_chars_removed")

    cleaned_ctrl = _CONTROL_CHARS_RE.sub("", val)
    if cleaned_ctrl != val:
        val = cleaned_ctrl
        reasons.append("control_chars_removed")

    if strip:
        stripped = val.strip()
        if stripped != val:
            val = stripped
            reasons.append("whitespace_trimmed")

    if collapse:
        collapsed = _MULTI_SPACE_RE.sub(" ", val)
        if collapsed != val:
            val = collapsed
            reasons.append("whitespace_collapsed")

    return val, reasons


def normalize_null_set(tokens: list[str] | tuple[str, ...]) -> frozenset[str]:
    """Normalize configured null tokens to lowercase stripped strings."""
    return frozenset(t.strip().lower() for t in tokens)


def is_null_token(value: str, null_set: frozenset[str]) -> bool:
    """Return True if ``value`` represents a configured null token."""
    return value.strip().lower() in null_set


def normalize_header_name(name: str, mode: str = "strip") -> str:
    """Normalize a raw CSV header name."""
    cleaned, _ = clean_whitespace(name, strip=True, collapse=True)
    if mode == "none":
        return name
    if mode == "strip":
        return cleaned
    if mode == "snake_case":
        # Convert camelCase / spaces / punctuation to lowercase snake_case.
        s = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", cleaned)
        s = re.sub(r"[^A-Za-z0-9]+", "_", s)
        s = re.sub(r"_+", "_", s).strip("_").lower()
        return s or "column"
    raise ValueError(f"Unsupported header normalization mode: {mode!r}")


def _parse_numeric_decimal(raw: str) -> tuple[Decimal | None, list[str]]:
    """Parse a numeric string with optional currency, percent, accounting parens, or grouping.

    Returns ``(Decimal_value_or_None, transformation_reasons)``.
    """
    reasons: list[str] = []
    s = raw.strip()
    if not s:
        return None, []

    negative = False
    is_percent = False

    # Accounting negative format: ($1,234.50) or (123.45)
    if s.startswith("(") and s.endswith(")") and len(s) > 2:
        s = s[1:-1].strip()
        negative = True
        reasons.append("accounting_negative_normalized")

    # Leading sign before currency symbol: -$1,200.00 or +$50
    if s.startswith("-"):
        negative = not negative
        s = s[1:].strip()
    elif s.startswith("+"):
        s = s[1:].strip()
        reasons.append("leading_plus_removed")

    # Trailing percent sign
    if s.endswith("%"):
        is_percent = True
        s = s[:-1].strip()
        reasons.append("percent_symbol_stripped")

    # Strip currency symbols/codes (repeat once in case both prefix & suffix appear)
    for _ in range(2):
        stripped_cur = _CURRENCY_PREFIX_SUFFIX_RE.sub("", s).strip()
        if stripped_cur != s:
            s = stripped_cur
            if "currency_symbol_stripped" not in reasons:
                reasons.append("currency_symbol_stripped")

    # Handle sign placed after currency symbol: $-1,200.00
    if s.startswith("-"):
        negative = not negative
        s = s[1:].strip()
    elif s.startswith("+"):
        s = s[1:].strip()
        if "leading_plus_removed" not in reasons:
            reasons.append("leading_plus_removed")

    # Remove thin spaces / regular spaces used as thousands separators (e.g. "1 200.50")
    if " " in s and re.fullmatch(r"\d{1,3}(?: \d{3})+(?:[.,]\d+)?", s):
        s = s.replace(" ", "")
        reasons.append("thousands_separator_removed")

    # Handle comma and dot separators
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            # European format: 1.234,56
            if not re.fullmatch(r"\d{1,3}(?:\.\d{3})+,\d+", s):
                return None, []
            s = s.replace(".", "").replace(",", ".")
            reasons.append("european_number_normalized")
        else:
            # US/UK format: 1,234.56
            if not re.fullmatch(r"\d{1,3}(?:,\d{3})+\.\d+", s):
                return None, []
            s = s.replace(",", "")
            reasons.append("thousands_separator_removed")
    elif "," in s:
        if re.fullmatch(r"\d{1,3}(?:,\d{3})+", s):
            s = s.replace(",", "")
            reasons.append("thousands_separator_removed")
        elif re.fullmatch(r"\d+,\d{1,2}", s):
            # European decimal comma like "12,50"
            s = s.replace(",", ".")
            reasons.append("decimal_comma_normalized")
        else:
            return None, []
    elif s.count(".") > 1:
        if re.fullmatch(r"\d{1,3}(?:\.\d{3})+", s):
            s = s.replace(".", "")
            reasons.append("thousands_separator_removed")
        else:
            return None, []

    if not re.fullmatch(r"(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?", s):
        return None, []

    try:
        dec = Decimal(s)
    except InvalidOperation:
        return None, []

    if negative and dec != 0:
        dec = -dec

    if is_percent:
        reasons.append("_had_percent_sign")

    return dec, reasons


def _format_decimal_clean(dec: Decimal, decimal_places: int | None = None) -> str:
    """Format Decimal cleanly without scientific notation or -0."""
    if dec == 0:
        dec = Decimal(0)
    if decimal_places is not None:
        quant = Decimal("1") if decimal_places == 0 else Decimal("1." + "0" * decimal_places)
        dec = dec.quantize(quant, rounding=ROUND_HALF_UP)
        if dec == 0:
            dec = Decimal(0).quantize(quant)
        return format(dec, "f")
    rendered = format(dec.normalize(), "f")
    if "." in rendered:
        rendered = rendered.rstrip("0").rstrip(".")
    return rendered or "0"


def coerce_integer(raw: str) -> CoercionResult:
    """Coerce a cleaned string to a canonical base-10 integer string."""
    dec, reasons = _parse_numeric_decimal(raw)
    if dec is None or "_had_percent_sign" in reasons:
        return CoercionResult(ok=False, value=raw, error=f"Cannot parse {raw!r} as integer")

    if dec != dec.to_integral_value():
        return CoercionResult(
            ok=False,
            value=raw,
            error=f"Value {raw!r} has a fractional component and cannot be coerced to integer",
        )

    healed = str(int(dec))
    out_reasons = [r for r in reasons if not r.startswith("_")]
    if healed != raw and not out_reasons:
        out_reasons.append("integer_normalized")
    return CoercionResult(ok=True, value=healed, reasons=tuple(out_reasons))


def coerce_float_or_decimal(
    raw: str,
    *,
    decimal_places: int | None = None,
    allow_currency: bool = False,
) -> CoercionResult:
    """Coerce a cleaned string to a canonical decimal/float string."""
    dec, reasons = _parse_numeric_decimal(raw)
    if dec is None or "_had_percent_sign" in reasons:
        return CoercionResult(ok=False, value=raw, error=f"Cannot parse {raw!r} as number")
    if not allow_currency and "currency_symbol_stripped" in reasons:
        return CoercionResult(
            ok=False,
            value=raw,
            error=f"Currency symbol not allowed for numeric column: {raw!r}",
        )

    healed = _format_decimal_clean(dec, decimal_places=decimal_places)
    out_reasons = [r for r in reasons if not r.startswith("_")]
    if healed != raw and not out_reasons:
        out_reasons.append("number_normalized")
    return CoercionResult(ok=True, value=healed, reasons=tuple(out_reasons))


def coerce_currency(raw: str, *, decimal_places: int | None = 2) -> CoercionResult:
    """Coerce a currency string (e.g. ``($1,250.5)`` -> ``-1250.50``)."""
    dec, reasons = _parse_numeric_decimal(raw)
    if dec is None or "_had_percent_sign" in reasons:
        return CoercionResult(ok=False, value=raw, error=f"Cannot parse {raw!r} as currency")

    healed = _format_decimal_clean(dec, decimal_places=decimal_places)
    out_reasons = [r for r in reasons if not r.startswith("_")]
    if healed != raw and "currency_coerced" not in out_reasons:
        out_reasons.append("currency_coerced")
    return CoercionResult(ok=True, value=healed, reasons=tuple(out_reasons))


def coerce_percent(
    raw: str,
    *,
    percent_mode: str = "ratio",
    decimal_places: int | None = None,
) -> CoercionResult:
    """Coerce a percentage string to ratio (``45%`` -> ``0.45``) or number (``45%`` -> ``45``)."""
    dec, reasons = _parse_numeric_decimal(raw)
    if dec is None or "currency_symbol_stripped" in reasons:
        return CoercionResult(ok=False, value=raw, error=f"Cannot parse {raw!r} as percent")

    had_pct = "_had_percent_sign" in reasons
    out_reasons = [r for r in reasons if not r.startswith("_")]

    if percent_mode == "ratio":
        if had_pct:
            dec = dec / Decimal(100)
            out_reasons.append("percent_converted_to_ratio")
    elif percent_mode == "number":
        if had_pct:
            out_reasons.append("percent_coerced_to_number")
    else:
        raise ValueError(f"Invalid percent_mode: {percent_mode!r}")

    healed = _format_decimal_clean(dec, decimal_places=decimal_places)
    if healed != raw and not out_reasons:
        out_reasons.append("percent_normalized")
    return CoercionResult(ok=True, value=healed, reasons=tuple(out_reasons))


def coerce_boolean(raw: str) -> CoercionResult:
    """Coerce common boolean representations to ``true`` or ``false``."""
    low = raw.strip().lower()
    if low in TRUE_TOKENS:
        reasons = ("boolean_standardized",) if raw != "true" else ()
        return CoercionResult(ok=True, value="true", reasons=reasons)
    if low in FALSE_TOKENS:
        reasons = ("boolean_standardized",) if raw != "false" else ()
        return CoercionResult(ok=True, value="false", reasons=reasons)
    return CoercionResult(ok=False, value=raw, error=f"Cannot parse {raw!r} as boolean")


def _expand_two_digit_year(year: int) -> int:
    if year >= 100:
        return year
    return 2000 + year if year <= 69 else 1900 + year


def parse_date_value(raw: str, *, date_order: str = "mdy") -> date | None:
    """Parse common date formats into a ``datetime.date`` or return None."""
    s = raw.strip()
    if not s:
        return None

    # YYYY-MM-DD, YYYY/MM/DD, YYYY.MM.DD
    m = _ISO_DATE_RE.match(s)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        try:
            return date(y, mo, d)
        except ValueError:
            return None

    # Compact YYYYMMDD
    m = _COMPACT_DATE_RE.match(s)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 1900 <= y <= 2100:
            try:
                return date(y, mo, d)
            except ValueError:
                return None
        return None

    # Month name formats: "Jan 5, 2024", "5 Jan 2024", "2024-Jan-05"
    m = _MONTH_DAY_YEAR_RE.match(s)
    if m:
        mo = _MONTH_NAMES.get(m.group(1).lower())
        if mo is not None:
            try:
                return date(int(m.group(3)), mo, int(m.group(2)))
            except ValueError:
                return None

    m = _DAY_MONTH_YEAR_RE.match(s)
    if m:
        mo = _MONTH_NAMES.get(m.group(2).lower())
        if mo is not None:
            try:
                return date(int(m.group(3)), mo, int(m.group(1)))
            except ValueError:
                return None

    m = _YEAR_MONTH_DAY_TEXT_RE.match(s)
    if m:
        mo = _MONTH_NAMES.get(m.group(2).lower())
        if mo is not None:
            try:
                return date(int(m.group(1)), mo, int(m.group(3)))
            except ValueError:
                return None

    # Numeric slash/dash/dot dates: MM/DD/YYYY or DD/MM/YYYY
    m = _SLASH_DATE_RE.match(s)
    if m:
        a, b, y_raw = int(m.group(1)), int(m.group(2)), int(m.group(3))
        y = _expand_two_digit_year(y_raw)
        if a > 12 and b <= 12:
            mo, d = b, a
        elif b > 12 and a <= 12:
            mo, d = a, b
        elif date_order == "dmy":
            d, mo = a, b
        else:
            mo, d = a, b
        try:
            return date(y, mo, d)
        except ValueError:
            return None

    return None


def parse_datetime_value(raw: str, *, date_order: str = "mdy") -> tuple[str | None, bool]:
    """Parse common date/datetime formats into ISO-8601 string.

    Returns ``(iso_string_or_None, had_time_component)``.
    """
    s = raw.strip()
    if not s:
        return None, False

    m = _DATETIME_SPLIT_RE.match(s)
    if m:
        date_part, time_part, ampm, tz_part = m.groups()
        parsed_date = parse_date_value(date_part, date_order=date_order)
        if parsed_date is None:
            return None, False

        time_bits = time_part.split(":")
        hour = int(time_bits[0])
        minute = int(time_bits[1])
        sec_str = time_bits[2] if len(time_bits) > 2 else "00"
        if "." in sec_str:
            sec_i_str, frac = sec_str.split(".", 1)
            second = int(sec_i_str)
            microsecond = int(frac.ljust(6, "0")[:6])
        else:
            second = int(sec_str)
            microsecond = 0

        if ampm:
            ampm_u = ampm.upper()
            if not (1 <= hour <= 12):
                return None, False
            if ampm_u == "AM":
                hour = 0 if hour == 12 else hour
            else:
                hour = 12 if hour == 12 else hour + 12

        try:
            dt = datetime(
                parsed_date.year,
                parsed_date.month,
                parsed_date.day,
                hour,
                minute,
                second,
                microsecond,
            )
        except ValueError:
            return None, False

        base_iso = dt.strftime("%Y-%m-%dT%H:%M:%S")
        if microsecond:
            base_iso += f".{microsecond:06d}".rstrip("0")

        if tz_part:
            if tz_part == "Z":
                return f"{base_iso}Z", True
            if len(tz_part) == 5:  # +HHMM -> +HH:MM
                tz_norm = f"{tz_part[:3]}:{tz_part[3:]}"
            else:
                tz_norm = tz_part
            if tz_norm in ("+00:00", "-00:00"):
                return f"{base_iso}Z", True
            return f"{base_iso}{tz_norm}", True

        return base_iso, True

    # Date-only string promoted to midnight ISO datetime
    parsed_date = parse_date_value(s, date_order=date_order)
    if parsed_date is not None:
        return f"{parsed_date.isoformat()}T00:00:00", False

    return None, False


def coerce_date(raw: str, *, date_order: str = "mdy") -> CoercionResult:
    """Coerce a date (or datetime) string to strict ISO-8601 ``YYYY-MM-DD``."""
    parsed = parse_date_value(raw, date_order=date_order)
    if parsed is None:
        dt_iso, had_time = parse_datetime_value(raw, date_order=date_order)
        if dt_iso is not None and had_time:
            healed = dt_iso[:10]
            return CoercionResult(
                ok=True,
                value=healed,
                reasons=("date_standardized", "time_component_stripped"),
            )
        return CoercionResult(ok=False, value=raw, error=f"Cannot parse {raw!r} as date")

    healed = parsed.isoformat()
    reasons = ("date_standardized",) if healed != raw else ()
    return CoercionResult(ok=True, value=healed, reasons=reasons)


def coerce_datetime(raw: str, *, date_order: str = "mdy") -> CoercionResult:
    """Coerce a datetime string to ISO-8601 ``YYYY-MM-DDTHH:MM:SS[Z|±HH:MM]``."""
    iso_val, had_time = parse_datetime_value(raw, date_order=date_order)
    if iso_val is None:
        return CoercionResult(ok=False, value=raw, error=f"Cannot parse {raw!r} as datetime")

    reasons: list[str] = []
    if iso_val != raw:
        reasons.append("datetime_standardized")
        if not had_time:
            reasons.append("midnight_time_inferred")
    return CoercionResult(ok=True, value=iso_val, reasons=tuple(reasons))


def looks_like_currency(raw: str) -> bool:
    """Return True if ``raw`` contains a currency symbol/code and parses as numeric."""
    dec, reasons = _parse_numeric_decimal(raw)
    return dec is not None and "currency_symbol_stripped" in reasons


def looks_like_percent(raw: str) -> bool:
    """Return True if ``raw`` ends with a percent sign and parses as numeric."""
    dec, reasons = _parse_numeric_decimal(raw)
    return dec is not None and "_had_percent_sign" in reasons
