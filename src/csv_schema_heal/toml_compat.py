"""Pure-Python TOML reader/writer with Python 3.10 fallback.

Uses stdlib ``tomllib`` on Python 3.11+ and provides a deterministic stdlib-only
TOML parser for Python 3.10 compatibility, plus a TOML serializer for exporting
schema contracts.
"""

from __future__ import annotations

import json
import re
from typing import Any

try:
    import tomllib as _tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10 fallback path
    _tomllib = None  # type: ignore[assignment]


class TOMLDecodeError(ValueError):
    """Raised when a TOML document cannot be parsed."""


def loads_toml(text: str) -> dict[str, Any]:
    """Parse a TOML string into a Python dictionary."""
    if _tomllib is not None:
        try:
            return _tomllib.loads(text)
        except Exception as exc:
            raise TOMLDecodeError(str(exc)) from exc
    return parse_toml_fallback(text)


def _strip_comment(line: str) -> str:
    """Strip an unquoted ``#`` comment from a TOML line."""
    in_double = False
    in_single = False
    escaped = False
    for idx, ch in enumerate(line):
        if escaped:
            escaped = False
            continue
        if ch == "\\" and in_double:
            escaped = True
            continue
        if ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "'" and not in_double:
            in_single = not in_single
        elif ch == "#" and not in_double and not in_single:
            return line[:idx]
    return line


def _split_top_level(text: str, sep: str = ",") -> list[str]:
    """Split text by ``sep`` ignoring separators inside quotes, brackets, or braces."""
    parts: list[str] = []
    buf: list[str] = []
    in_double = False
    in_single = False
    escaped = False
    depth_bracket = 0
    depth_brace = 0

    for ch in text:
        if escaped:
            buf.append(ch)
            escaped = False
            continue
        if ch == "\\" and in_double:
            buf.append(ch)
            escaped = True
            continue
        if ch == '"' and not in_single:
            in_double = not in_double
            buf.append(ch)
        elif ch == "'" and not in_double:
            in_single = not in_single
            buf.append(ch)
        elif not in_double and not in_single:
            if ch == "[":
                depth_bracket += 1
                buf.append(ch)
            elif ch == "]":
                depth_bracket -= 1
                buf.append(ch)
            elif ch == "{":
                depth_brace += 1
                buf.append(ch)
            elif ch == "}":
                depth_brace -= 1
                buf.append(ch)
            elif ch == sep and depth_bracket == 0 and depth_brace == 0:
                parts.append("".join(buf))
                buf = []
            else:
                buf.append(ch)
        else:
            buf.append(ch)

    if buf:
        parts.append("".join(buf))
    return parts


def _parse_key_segment(segment: str) -> str:
    seg = segment.strip()
    if not seg:
        raise TOMLDecodeError("Empty TOML key segment")
    if (seg.startswith('"') and seg.endswith('"')) or (seg.startswith("'") and seg.endswith("'")):
        if seg.startswith('"'):
            return str(json.loads(seg))
        return seg[1:-1]
    if not re.fullmatch(r"[A-Za-z0-9_-]+", seg):
        raise TOMLDecodeError(f"Invalid bare key: {seg!r}")
    return seg


def _parse_dotted_key(raw: str) -> list[str]:
    segments = _split_top_level(raw, sep=".")
    return [_parse_key_segment(s) for s in segments]


def _parse_value(raw: str) -> Any:
    val = raw.strip()
    if not val:
        raise TOMLDecodeError("Empty TOML value")
    if val == "true":
        return True
    if val == "false":
        return False
    if val.startswith('"') and val.endswith('"') and len(val) >= 2:
        try:
            return json.loads(val)
        except json.JSONDecodeError as exc:
            raise TOMLDecodeError(f"Invalid basic string {val!r}: {exc}") from exc
    if val.startswith("'") and val.endswith("'") and len(val) >= 2:
        return val[1:-1]
    if val.startswith("[") and val.endswith("]"):
        inner = val[1:-1].strip()
        if not inner:
            return []
        items: list[Any] = []
        for item in _split_top_level(inner, sep=","):
            item_s = item.strip()
            if not item_s:
                continue
            items.append(_parse_value(item_s))
        return items
    if val.startswith("{") and val.endswith("}"):
        inner = val[1:-1].strip()
        result: dict[str, Any] = {}
        if not inner:
            return result
        for pair in _split_top_level(inner, sep=","):
            pair_s = pair.strip()
            if not pair_s:
                continue
            k_raw, eq, v_raw = pair_s.partition("=")
            if not eq:
                raise TOMLDecodeError(f"Invalid inline table entry: {pair_s!r}")
            keys = _parse_dotted_key(k_raw)
            _assign_nested(result, keys, _parse_value(v_raw))
        return result

    cleaned_num = val.replace("_", "")
    if re.fullmatch(r"[+-]?\d+", cleaned_num):
        return int(cleaned_num)
    if re.fullmatch(
        r"[+-]?(?:\d+\.\d*|\.\d+|\d+(?:[eE][+-]?\d+)|\d+\.\d+[eE][+-]?\d+)", cleaned_num
    ):
        return float(cleaned_num)

    raise TOMLDecodeError(f"Unsupported TOML value: {val!r}")


def _assign_nested(target: dict[str, Any], keys: list[str], value: Any) -> None:
    cur = target
    for key in keys[:-1]:
        nxt = cur.get(key)
        if nxt is None:
            nxt = {}
            cur[key] = nxt
        elif isinstance(nxt, list) and nxt and isinstance(nxt[-1], dict):
            nxt = nxt[-1]
        elif not isinstance(nxt, dict):
            raise TOMLDecodeError(f"Key conflict at {key!r}")
        cur = nxt
    leaf = keys[-1]
    if leaf in cur:
        raise TOMLDecodeError(f"Duplicate TOML key: {leaf!r}")
    cur[leaf] = value


def _bracket_balance(text: str) -> int:
    in_double = False
    in_single = False
    escaped = False
    balance = 0
    for ch in text:
        if escaped:
            escaped = False
            continue
        if ch == "\\" and in_double:
            escaped = True
            continue
        if ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "'" and not in_double:
            in_single = not in_single
        elif not in_double and not in_single:
            if ch in "[{":
                balance += 1
            elif ch in "]}":
                balance -= 1
    return balance


def parse_toml_fallback(text: str) -> dict[str, Any]:
    """Parse a practical subset of TOML (tables, array-of-tables, scalars, arrays, inline tables).

    Designed as a deterministic stdlib-only fallback for Python 3.10 where
    ``tomllib`` is not yet in the standard library.
    """
    root: dict[str, Any] = {}
    current_table: dict[str, Any] = root

    lines = text.splitlines()
    idx = 0
    while idx < len(lines):
        raw_line = _strip_comment(lines[idx]).strip()
        idx += 1
        if not raw_line:
            continue

        if raw_line.startswith("[[") and raw_line.endswith("]]"):
            keys = _parse_dotted_key(raw_line[2:-2])
            cur = root
            for key in keys[:-1]:
                nxt = cur.get(key)
                if nxt is None:
                    nxt = {}
                    cur[key] = nxt
                elif isinstance(nxt, list) and nxt and isinstance(nxt[-1], dict):
                    nxt = nxt[-1]
                elif not isinstance(nxt, dict):
                    raise TOMLDecodeError(f"Cannot descend into non-table {key!r}")
                cur = nxt
            leaf = keys[-1]
            arr = cur.get(leaf)
            if arr is None:
                arr = []
                cur[leaf] = arr
            elif not isinstance(arr, list):
                raise TOMLDecodeError(f"Key {leaf!r} is not an array of tables")
            new_table: dict[str, Any] = {}
            arr.append(new_table)
            current_table = new_table
            continue

        if raw_line.startswith("[") and raw_line.endswith("]"):
            keys = _parse_dotted_key(raw_line[1:-1])
            cur = root
            for key in keys:
                nxt = cur.get(key)
                if nxt is None:
                    nxt = {}
                    cur[key] = nxt
                elif isinstance(nxt, list) and nxt and isinstance(nxt[-1], dict):
                    nxt = nxt[-1]
                elif not isinstance(nxt, dict):
                    raise TOMLDecodeError(f"Cannot reopen non-table {key!r}")
                cur = nxt
            current_table = cur
            continue

        key_part, eq, val_part = raw_line.partition("=")
        if not eq:
            raise TOMLDecodeError(f"Expected key = value on line {idx}: {raw_line!r}")

        val_accum = val_part.strip()
        balance = _bracket_balance(val_accum)
        while balance > 0 and idx < len(lines):
            cont = _strip_comment(lines[idx]).strip()
            idx += 1
            if cont:
                val_accum = f"{val_accum} {cont}"
                balance = _bracket_balance(val_accum)

        if balance != 0:
            raise TOMLDecodeError(f"Unclosed bracket/brace near line {idx}")

        keys = _parse_dotted_key(key_part)
        _assign_nested(current_table, keys, _parse_value(val_accum))

    return root


def _format_toml_key(key: str) -> str:
    if re.fullmatch(r"[A-Za-z0-9_-]+", key):
        return key
    return json.dumps(key)


def _format_toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return repr(value)
    if isinstance(value, str):
        return json.dumps(value)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_format_toml_value(v) for v in value) + "]"
    if isinstance(value, dict):
        entries = ", ".join(
            f"{_format_toml_key(k)} = {_format_toml_value(v)}"
            for k, v in value.items()
            if v is not None
        )
        return "{" + entries + "}"
    raise TypeError(f"Cannot serialize value of type {type(value).__name__} to TOML")


def dumps_toml(data: dict[str, Any]) -> str:
    """Serialize a schema contract dictionary into clean, readable TOML."""
    lines: list[str] = []

    def emit_table(mapping: dict[str, Any], prefix: list[str]) -> None:
        scalars: list[tuple[str, Any]] = []
        subtables: list[tuple[str, dict[str, Any]]] = []
        table_arrays: list[tuple[str, list[dict[str, Any]]]] = []

        for key, val in mapping.items():
            if val is None:
                continue
            if isinstance(val, dict):
                subtables.append((key, val))
            elif isinstance(val, list) and val and all(isinstance(x, dict) for x in val):
                table_arrays.append((key, val))
            else:
                scalars.append((key, val))

        if prefix and scalars:
            header = ".".join(_format_toml_key(k) for k in prefix)
            lines.append(f"[{header}]")

        for key, val in scalars:
            lines.append(f"{_format_toml_key(key)} = {_format_toml_value(val)}")

        if scalars and (subtables or table_arrays):
            lines.append("")

        for key, sub in subtables:
            emit_table(sub, [*prefix, key])
            if lines and lines[-1] != "":
                lines.append("")

        for key, items in table_arrays:
            header = ".".join(_format_toml_key(k) for k in [*prefix, key])
            for item in items:
                lines.append(f"[[{header}]]")
                for sub_k, sub_v in item.items():
                    if sub_v is None:
                        continue
                    lines.append(f"{_format_toml_key(sub_k)} = {_format_toml_value(sub_v)}")
                lines.append("")

    emit_table(data, [])
    while lines and lines[-1] == "":
        lines.pop()
    return "\n".join(lines) + "\n"
