"""Load one CSV or Excel dev file into DuckDB with every data column as text.

Steps:
1. Read raw rows as pure text (no type guessing or leading-zero stripping).
2. Auto-detect the real header row (skipping title and blank spacer rows).
3. Load all non-blank raw columns into DuckDB table `raw_rows` (all VARCHAR).
4. Validate and apply a hand-written JSON column mapping into `mapped_customers` (all VARCHAR).
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from datetime import date, datetime
from pathlib import Path
from typing import Any

import duckdb
from openpyxl import load_workbook

CANONICAL_FIELDS = ("full_name", "phone", "email", "city", "joined_on")
CANONICAL_SET = set(CANONICAL_FIELDS)

DATE_PATTERNS = [
    re.compile(r"^\d{4}[-/]\d{1,2}[-/]\d{1,2}$"),
    re.compile(r"^\d{1,2}[-/]\d{1,2}[-/]\d{4}$"),
    re.compile(r"^\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4}$"),
]
NUMERIC_PATTERN = re.compile(r"^\d+(\.\d+)?$")


def quote_ident(identifier: str) -> str:
    """Safely quote a DuckDB column identifier (supports spaces, symbols, Hindi/Telugu)."""
    return '"' + identifier.replace('"', '""') + '"'


def cell_to_text(value: Any) -> str | None:
    """Convert an Excel cell value to exact text without guessing types."""
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.hour == 0 and value.minute == 0 and value.second == 0 and value.microsecond == 0:
            return value.strftime("%Y-%m-%d")
        return value.isoformat(sep=" ")
    if isinstance(value, date):
        return value.strftime("%Y-%m-%d")
    return str(value)


def read_csv_as_text_with_encoding(path: Path) -> tuple[list[list[str | None]], str]:
    """Read CSV rows strictly as strings: try utf-8-sig first, then fall back to cp1252."""
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            with path.open("r", encoding=encoding, newline="") as f:
                return [list(row) for row in csv.reader(f)], encoding
        except UnicodeDecodeError:
            continue
    raise ValueError(f"Could not decode CSV '{path.name}' as UTF-8 or cp1252.")


def read_csv_as_text(path: Path) -> list[list[str | None]]:
    """Read CSV rows strictly as strings (UTF-8 / BOM, falling back to cp1252)."""
    rows, _ = read_csv_as_text_with_encoding(path)
    return rows


def count_non_empty_rows(rows: list[list[str | None]]) -> int:
    return sum(1 for row in rows if any(c is not None and c.strip() != "" for c in row))


def read_excel_as_text(path: Path, sheet_name: str | None = None) -> tuple[list[list[str | None]], str]:
    """Read one Excel sheet strictly as text rows; auto-pick the fullest sheet if omitted."""
    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        if sheet_name is not None:
            if sheet_name not in wb.sheetnames:
                raise ValueError(
                    f"Sheet '{sheet_name}' not found in '{path.name}'. "
                    f"Available sheets: {wb.sheetnames}"
                )
            ws = wb[sheet_name]
            rows = [[cell_to_text(v) for v in row] for row in ws.iter_rows(values_only=True)]
            return rows, sheet_name

        best_name: str | None = None
        best_rows: list[list[str | None]] = []
        best_score = -1
        for name in wb.sheetnames:
            ws = wb[name]
            candidate_rows = [[cell_to_text(v) for v in row] for row in ws.iter_rows(values_only=True)]
            score = count_non_empty_rows(candidate_rows)
            if score > best_score:
                best_score = score
                best_name = name
                best_rows = candidate_rows

        assert best_name is not None
        return best_rows, best_name
    finally:
        wb.close()


def looks_like_data_value(text: str) -> bool:
    """Return True if a cell looks like an email, phone, date, or plain number."""
    val = text.strip()
    if not val:
        return False
    if "@" in val and "." in val:
        return True
    if NUMERIC_PATTERN.fullmatch(val):
        return True
    for pat in DATE_PATTERNS:
        if pat.fullmatch(val):
            return True
    digits = re.sub(r"\D", "", val)
    if len(digits) >= 7 and re.fullmatch(r"[+\d\s().-]+", val):
        return True
    return False


def detect_header_row(rows: list[list[str | None]], max_scan: int = 20) -> int:
    """Return 0-based index of the most likely header row within the first `max_scan` rows."""
    best_idx: int | None = None
    best_score: tuple[int, int, int, int] | None = None

    for idx, row in enumerate(rows[:max_scan]):
        non_empty = [c.strip() for c in row if c is not None and c.strip() != ""]
        if len(non_empty) < 2:
            continue

        header_like_count = sum(1 for v in non_empty if not looks_like_data_value(v))
        unique_count = len({v.lower() for v in non_empty})
        score = (header_like_count, unique_count, len(non_empty), -idx)

        if best_score is None or score > best_score:
            best_score = score
            best_idx = idx

    if best_idx is None:
        raise ValueError(
            f"Could not detect a header row in the first {min(max_scan, len(rows))} rows."
        )
    return best_idx


def extract_columns_and_data(
    rows: list[list[str | None]],
    header_idx_0based: int,
) -> tuple[list[str], list[int], list[tuple[int, list[str | None]]]]:
    """Separate active non-blank columns, skipped blank column indices, and data rows.

    Returns:
    - active_headers: list of header names (trimmed) for kept columns
    - skipped_blank_cols: 1-based column indices that were completely blank
    - data_rows: list of (1-based source_row_number, list of raw text values matching active_headers)
    """
    raw_header = rows[header_idx_0based]
    raw_data = rows[header_idx_0based + 1 :]
    num_cols = max([len(raw_header)] + [len(r) for r in raw_data], default=0)

    active_col_indices: list[int] = []
    active_headers: list[str] = []
    skipped_blank_cols: list[int] = []
    seen_headers: set[str] = set()

    for col_idx in range(num_cols):
        hdr_val = raw_header[col_idx] if col_idx < len(raw_header) else None
        hdr_text = hdr_val.strip() if hdr_val is not None else ""
        if not hdr_text:
            col_has_data = any(
                col_idx < len(r) and r[col_idx] is not None and r[col_idx].strip() != ""
                for r in raw_data
            )
            if not col_has_data:
                skipped_blank_cols.append(col_idx + 1)
                continue
            hdr_text = f"_unnamed_col_{col_idx + 1}"

        if hdr_text in seen_headers:
            raise ValueError(f"Duplicate column header detected: '{hdr_text}'")
        seen_headers.add(hdr_text)
        active_col_indices.append(col_idx)
        active_headers.append(hdr_text)

    data_rows: list[tuple[int, list[str | None]]] = []
    for offset, r in enumerate(raw_data):
        source_row = header_idx_0based + 2 + offset
        values = [r[c] if c < len(r) else None for c in active_col_indices]
        data_rows.append((source_row, values))

    return active_headers, skipped_blank_cols, data_rows


def load_and_validate_mapping(mapping_path: Path, detected_headers: list[str]) -> dict[str, str]:
    """Load hand-written JSON mapping and verify targets and source headers."""
    data = json.loads(mapping_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not data:
        raise ValueError(f"Mapping file '{mapping_path}' must be a non-empty JSON object.")

    mapping: dict[str, str] = {}
    used_targets: dict[str, str] = {}
    header_set = set(detected_headers)

    for raw_col, target in data.items():
        if not isinstance(raw_col, str) or not isinstance(target, str):
            raise ValueError(f"Mapping keys and values must be strings: {raw_col!r}: {target!r}")
        raw_key = raw_col.strip()
        target_key = target.strip()

        if target_key not in CANONICAL_SET:
            raise ValueError(
                f"Invalid target field '{target_key}' for header '{raw_key}'. "
                f"Allowed targets: {list(CANONICAL_FIELDS)}"
            )
        if target_key in used_targets:
            raise ValueError(
                f"Target field '{target_key}' is mapped more than once "
                f"('{used_targets[target_key]}' and '{raw_key}')."
            )
        if raw_key not in header_set:
            raise ValueError(
                f"Mapped header '{raw_key}' not found in detected headers: {detected_headers}"
            )
        mapping[raw_key] = target_key
        used_targets[target_key] = raw_key

    return mapping


def load_into_duckdb(
    input_path: Path,
    mapping_path: Path,
    db_path: Path,
    sheet_name: str | None = None,
    header_row_index_override: int | None = None,
) -> dict[str, Any]:
    suffix = input_path.suffix.lower()
    if suffix == ".csv":
        rows = read_csv_as_text(input_path)
        selected_sheet: str | None = None
    elif suffix in (".xlsx", ".xlsm"):
        rows, selected_sheet = read_excel_as_text(input_path, sheet_name=sheet_name)
    else:
        raise ValueError(f"Unsupported file type '{suffix}'. Use .csv or .xlsx.")

    if header_row_index_override is not None:
        if header_row_index_override < 1 or header_row_index_override > len(rows):
            raise ValueError(
                f"Header row {header_row_index_override} is out of range (1..{len(rows)})."
            )
        header_idx_0based = header_row_index_override - 1
    else:
        header_idx_0based = detect_header_row(rows)
    active_headers, skipped_blank_cols, data_rows = extract_columns_and_data(rows, header_idx_0based)
    mapping = load_and_validate_mapping(mapping_path, active_headers)

    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(db_path))
    try:
        # 1. Create raw_rows with every file data column as VARCHAR
        raw_col_defs = [
            "_source_file VARCHAR",
            "_source_row INTEGER",
        ] + [f"{quote_ident(h)} VARCHAR" for h in active_headers]

        con.execute("DROP TABLE IF EXISTS mapped_customers")
        con.execute("DROP TABLE IF EXISTS raw_rows")
        con.execute(f"CREATE TABLE raw_rows ({', '.join(raw_col_defs)})")

        placeholders = ", ".join(["?"] * (2 + len(active_headers)))
        insert_sql = f"INSERT INTO raw_rows VALUES ({placeholders})"
        payload = [
            [input_path.name, source_row, *vals]
            for source_row, vals in data_rows
        ]
        if payload:
            con.executemany(insert_sql, payload)

        # 2. Apply hand-written mapping to create mapped_customers (all customer cols VARCHAR)
        reverse_map = {target: src for src, target in mapping.items()}
        select_exprs = ["_source_file", "_source_row"]
        for field in CANONICAL_FIELDS:
            if field in reverse_map:
                src_col = quote_ident(reverse_map[field])
                select_exprs.append(f"CAST({src_col} AS VARCHAR) AS {quote_ident(field)}")
            else:
                select_exprs.append(f"CAST(NULL AS VARCHAR) AS {quote_ident(field)}")

        con.execute(f"CREATE TABLE mapped_customers AS SELECT {', '.join(select_exprs)} FROM raw_rows")

        raw_count = con.execute("SELECT COUNT(*) FROM raw_rows").fetchone()[0]
        mapped_count = con.execute("SELECT COUNT(*) FROM mapped_customers").fetchone()[0]
        assert raw_count == mapped_count == len(data_rows), (
            f"Row count mismatch: file={len(data_rows)}, raw={raw_count}, mapped={mapped_count}"
        )

        raw_schema = con.execute("DESCRIBE raw_rows").fetchall()
        mapped_schema = con.execute("DESCRIBE mapped_customers").fetchall()
        preview_rows = con.execute("SELECT * FROM mapped_customers LIMIT 5").fetchall()
    finally:
        con.close()

    return {
        "input_file": str(input_path),
        "sheet_name": selected_sheet,
        "header_row_index": header_idx_0based + 1,
        "title_rows_skipped": header_idx_0based,
        "detected_headers": active_headers,
        "skipped_blank_columns": skipped_blank_cols,
        "mapping_applied": mapping,
        "rows_in": len(data_rows),
        "raw_count": raw_count,
        "mapped_count": mapped_count,
        "raw_schema": raw_schema,
        "mapped_schema": mapped_schema,
        "preview_rows": preview_rows,
        "db_path": str(db_path),
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Load one CSV or Excel file into DuckDB as text, detect header row, and apply JSON mapping."
    )
    parser.add_argument("--input", required=True, type=Path, help="Path to one .csv or .xlsx file")
    parser.add_argument("--mapping", required=True, type=Path, help="Path to hand-written JSON mapping file")
    parser.add_argument(
        "--db",
        type=Path,
        default=Path("data/importer.duckdb"),
        help="DuckDB database file path (default: data/importer.duckdb)",
    )
    parser.add_argument("--sheet", default=None, help="Optional Excel sheet name (auto-picked if omitted)")
    return parser.parse_args()


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    args = parse_args()
    summary = load_into_duckdb(args.input, args.mapping, args.db, sheet_name=args.sheet)

    print(f"Loaded: {summary['input_file']}")
    if summary["sheet_name"]:
        print(f"Sheet picked: {summary['sheet_name']}")
    print(f"DuckDB: {summary['db_path']}")
    print(f"Detected header row (1-based): {summary['header_row_index']} (skipped {summary['title_rows_skipped']} title/spacer rows)")
    print(f"Detected non-blank headers: {summary['detected_headers']}")
    print(f"Skipped blank columns (1-based): {summary['skipped_blank_columns']}")
    print(f"Mapping applied: {summary['mapping_applied']}")
    print(f"Row counts -> file: {summary['rows_in']}, raw_rows: {summary['raw_count']}, mapped_customers: {summary['mapped_count']}")

    print("\nSchema: raw_rows")
    for col in summary["raw_schema"]:
        print(f"  - {col[0]}: {col[1]}")

    print("\nSchema: mapped_customers")
    for col in summary["mapped_schema"]:
        print(f"  - {col[0]}: {col[1]}")

    print("\nFirst 5 rows of mapped_customers:")
    for row in summary["preview_rows"]:
        print(f"  {row}")


if __name__ == "__main__":
    main()
