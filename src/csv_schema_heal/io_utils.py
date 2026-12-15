"""Encoding detection, BOM cleanup, delimiter sniffing, and deterministic CSV I/O."""

from __future__ import annotations

import csv
import hashlib
import io
from dataclasses import dataclass
from pathlib import Path

BOM_SIGNATURES: tuple[tuple[bytes, str, str], ...] = (
    (b"\xef\xbb\xbf", "utf-8-sig", "UTF-8"),
    (b"\xff\xfe\x00\x00", "utf-32-le", "UTF-32-LE"),
    (b"\x00\x00\xfe\xff", "utf-32-be", "UTF-32-BE"),
    (b"\xff\xfe", "utf-16-le", "UTF-16-LE"),
    (b"\xfe\xff", "utf-16-be", "UTF-16-BE"),
)

CANDIDATE_DELIMITERS: tuple[str, ...] = (",", ";", "\t", "|")


@dataclass(frozen=True)
class DecodedCSV:
    """Result of reading and decoding a raw CSV file."""

    headers: list[str]
    rows: list[list[str]]
    detected_encoding: str
    bom_detected: str | None
    transcoded_to_utf8: bool
    original_line_endings: str
    line_endings_normalized: bool
    delimiter: str
    input_sha256: str


def sha256_bytes(data: bytes) -> str:
    """Return hex SHA-256 digest of ``data``."""
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    """Return hex SHA-256 digest of a file."""
    return sha256_bytes(path.read_bytes())


def detect_line_endings(text: str) -> str:
    """Classify line ending style in decoded text."""
    has_crlf = "\r\n" in text
    without_crlf = text.replace("\r\n", "")
    has_cr = "\r" in without_crlf
    has_lf = "\n" in without_crlf

    styles = [
        name for name, present in (("CRLF", has_crlf), ("LF", has_lf), ("CR", has_cr)) if present
    ]
    if not styles:
        return "NONE"
    if len(styles) == 1:
        return styles[0]
    return "MIXED(" + "+".join(styles) + ")"


def decode_raw_bytes(raw: bytes, encoding: str | None = None) -> tuple[str, str, str | None, bool]:
    """Decode raw file bytes into clean text with BOM removed.

    Returns ``(text, detected_encoding, bom_name, transcoded_to_utf8)``.
    """
    bom_name: str | None = None
    bom_encoding: str | None = None
    payload = raw

    for sig, enc_name, label in BOM_SIGNATURES:
        if raw.startswith(sig):
            bom_name = label
            bom_encoding = enc_name
            if enc_name == "utf-8-sig":
                payload = raw[len(sig) :]
            else:
                payload = raw[len(sig) :]
            break

    if encoding is not None:
        normalized_enc = encoding.lower()
        if bom_name == "UTF-8" and normalized_enc in ("utf-8", "utf8", "utf-8-sig"):
            text = payload.decode("utf-8")
            return text, "utf-8-sig", bom_name, False
        text = raw.decode(encoding)
        if text.startswith("\ufeff"):
            text = text[1:]
            bom_name = bom_name or "UTF-8"
        transcoded = normalized_enc not in ("utf-8", "utf8", "utf-8-sig")
        return text, encoding, bom_name, transcoded

    if bom_encoding is not None:
        if bom_encoding == "utf-8-sig":
            try:
                return payload.decode("utf-8"), "utf-8-sig", bom_name, False
            except UnicodeDecodeError:
                pass
        else:
            return payload.decode(bom_encoding), bom_encoding, bom_name, True

    # Try strict UTF-8 first, then Windows-1252, then Latin-1 as lossless fallback.
    try:
        return raw.decode("utf-8"), "utf-8", None, False
    except UnicodeDecodeError:
        pass

    try:
        return raw.decode("cp1252"), "cp1252", None, True
    except UnicodeDecodeError:
        return raw.decode("latin-1"), "latin-1", None, True


def sniff_delimiter(text: str) -> str:
    """Deterministically detect the delimiter for CSV text."""
    sample_lines = [line for line in text.splitlines() if line.strip()][:25]
    if not sample_lines:
        return ","

    sample = "\n".join(sample_lines)

    # Deterministic scoring across candidate delimiters first so single-column
    # or messy CSVs don't cause csv.Sniffer to pick characters inside values.
    best_delim = ","
    best_score = -1.0

    for delim in CANDIDATE_DELIMITERS:
        reader = csv.reader(io.StringIO(sample), delimiter=delim)
        counts = [len(row) for row in reader if row]
        if not counts:
            continue
        header_cols = counts[0]
        if header_cols <= 1:
            continue
        matching = sum(1 for c in counts if c == header_cols)
        consistency = matching / len(counts)
        score = consistency * 100.0 + min(header_cols, 50) * 0.5
        if score > best_score:
            best_score = score
            best_delim = delim

    if best_score > 0:
        return best_delim

    try:
        dialect = csv.Sniffer().sniff(sample, delimiters="".join(CANDIDATE_DELIMITERS))
        if dialect.delimiter in CANDIDATE_DELIMITERS:
            return dialect.delimiter
    except csv.Error:
        pass

    return ","


def read_csv_file(
    path: Path,
    *,
    delimiter: str | None = None,
    encoding: str | None = None,
) -> DecodedCSV:
    """Read and decode a CSV file with BOM, encoding, and line-ending tracking."""
    raw = path.read_bytes()
    digest = sha256_bytes(raw)
    text, detected_encoding, bom_detected, transcoded = decode_raw_bytes(raw, encoding=encoding)

    # Strip any stray leading BOM character that survived custom decoding.
    if text.startswith("\ufeff"):
        text = text[1:]
        bom_detected = bom_detected or "UTF-8"

    orig_eol = detect_line_endings(text)
    normalized_text = text.replace("\r\n", "\n").replace("\r", "\n")
    eol_normalized = orig_eol not in ("LF", "NONE")

    used_delim = delimiter if delimiter is not None else sniff_delimiter(normalized_text)

    reader = csv.reader(io.StringIO(normalized_text), delimiter=used_delim)
    all_rows = list(reader)

    if not all_rows:
        return DecodedCSV(
            headers=[],
            rows=[],
            detected_encoding=detected_encoding,
            bom_detected=bom_detected,
            transcoded_to_utf8=transcoded,
            original_line_endings=orig_eol,
            line_endings_normalized=eol_normalized,
            delimiter=used_delim,
            input_sha256=digest,
        )

    headers = list(all_rows[0])
    rows = [list(r) for r in all_rows[1:]]

    return DecodedCSV(
        headers=headers,
        rows=rows,
        detected_encoding=detected_encoding,
        bom_detected=bom_detected,
        transcoded_to_utf8=transcoded,
        original_line_endings=orig_eol,
        line_endings_normalized=eol_normalized,
        delimiter=used_delim,
        input_sha256=digest,
    )


def write_csv_file(
    path: Path,
    headers: list[str],
    rows: list[list[str]],
    *,
    delimiter: str = ",",
) -> str:
    """Write a clean UTF-8 (no BOM, LF) CSV file and return its SHA-256 digest."""
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=delimiter, lineterminator="\n")
    writer.writerow(headers)
    writer.writerows(rows)
    encoded = buf.getvalue().encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(encoded)
    return sha256_bytes(encoded)
