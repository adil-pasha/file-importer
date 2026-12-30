"""Persistent DuckDB store for approved column mappings.

Keyed by (normalized client_name, order-independent SHA-256 header fingerprint).
Stored in data/mappings.duckdb (separate from data/importer.duckdb) so rebuilding
cleaning tables never wipes saved client mappings.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any

import duckdb

ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_MAPPINGS_DB = ROOT_DIR / "data" / "mappings.duckdb"
DEMO_MAPPING_JSON = ROOT_DIR / "mappings" / "dev_04_mapping.json"
DEMO_CLIENT_NAME = "Demo Client"


def normalize_client_name(client_name: str) -> str:
    return re.sub(r"\s+", " ", (client_name or "").strip().lower())


def normalize_header(header: str) -> str:
    return re.sub(r"\s+", " ", (header or "").strip().lower())


def compute_header_fingerprint(headers: list[str]) -> str:
    """Order-independent, Unicode-safe SHA-256 fingerprint of normalized header names."""
    norm_sorted = sorted(normalize_header(h) for h in headers)
    payload = json.dumps(norm_sorted, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def init_mappings_db(db_path: Path = DEFAULT_MAPPINGS_DB) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(db_path))
    try:
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS saved_mappings (
                client_name_norm VARCHAR NOT NULL,
                header_fingerprint VARCHAR NOT NULL,
                client_name VARCHAR NOT NULL,
                headers_json VARCHAR NOT NULL,
                mapping_json VARCHAR NOT NULL,
                created_at TIMESTAMP DEFAULT now(),
                updated_at TIMESTAMP DEFAULT now(),
                last_used_at TIMESTAMP DEFAULT now(),
                use_count INTEGER DEFAULT 1,
                PRIMARY KEY (client_name_norm, header_fingerprint)
            )
            """
        )
    finally:
        con.close()


def save_mapping(
    client_name: str,
    headers: list[str],
    mapping: dict[str, str],
    db_path: Path = DEFAULT_MAPPINGS_DB,
) -> dict[str, Any]:
    """Insert or update an approved mapping for (client_name, header_fingerprint)."""
    client_norm = normalize_client_name(client_name)
    if not client_norm:
        raise ValueError("Client name cannot be blank when saving a mapping.")
    if not headers:
        raise ValueError("Headers cannot be empty when saving a mapping.")

    init_mappings_db(db_path)
    fingerprint = compute_header_fingerprint(headers)
    display_name = re.sub(r"\s+", " ", client_name.strip())
    full_mapping = {h: mapping.get(h, "ignore") for h in headers}

    headers_json = json.dumps(headers, ensure_ascii=False)
    mapping_json = json.dumps(full_mapping, ensure_ascii=False)

    con = duckdb.connect(str(db_path))
    try:
        con.execute(
            """
            INSERT INTO saved_mappings (
                client_name_norm, header_fingerprint, client_name,
                headers_json, mapping_json,
                created_at, updated_at, last_used_at, use_count
            )
            VALUES (?, ?, ?, ?, ?, now(), now(), now(), 1)
            ON CONFLICT (client_name_norm, header_fingerprint) DO UPDATE SET
                client_name = excluded.client_name,
                headers_json = excluded.headers_json,
                mapping_json = excluded.mapping_json,
                updated_at = now(),
                last_used_at = now()
            """,
            [client_norm, fingerprint, display_name, headers_json, mapping_json],
        )
        row = con.execute(
            """
            SELECT client_name, client_name_norm, header_fingerprint, use_count, updated_at
            FROM saved_mappings
            WHERE client_name_norm = ? AND header_fingerprint = ?
            """,
            [client_norm, fingerprint],
        ).fetchone()
    finally:
        con.close()

    return {
        "client_name": row[0],
        "client_name_norm": row[1],
        "header_fingerprint": row[2],
        "use_count": int(row[3]),
        "updated_at": str(row[4]),
        "mapping": full_mapping,
    }


def get_saved_mapping(
    client_name: str,
    headers: list[str],
    db_path: Path = DEFAULT_MAPPINGS_DB,
    mark_used: bool = False,
) -> dict[str, Any] | None:
    """Look up a saved mapping by (client_name, header_fingerprint).

    If found, aligns keys to the current file's exact header strings (matching
    by normalized header name). Optionally increments use_count and last_used_at.
    """
    client_norm = normalize_client_name(client_name)
    if not client_norm or not headers or not db_path.exists():
        return None

    fingerprint = compute_header_fingerprint(headers)
    con = duckdb.connect(str(db_path))
    try:
        table_exists = con.execute(
            "SELECT COUNT(*) FROM information_schema.tables WHERE table_name = 'saved_mappings'"
        ).fetchone()[0]
        if not table_exists:
            return None

        row = con.execute(
            """
            SELECT client_name, client_name_norm, header_fingerprint, mapping_json, use_count, updated_at
            FROM saved_mappings
            WHERE client_name_norm = ? AND header_fingerprint = ?
            """,
            [client_norm, fingerprint],
        ).fetchone()
        if row is None:
            return None

        use_count = int(row[4])
        if mark_used:
            con.execute(
                """
                UPDATE saved_mappings
                SET use_count = use_count + 1, last_used_at = now()
                WHERE client_name_norm = ? AND header_fingerprint = ?
                """,
                [client_norm, fingerprint],
            )
            use_count += 1
    finally:
        con.close()

    saved_raw: dict[str, str] = json.loads(row[3])
    norm_to_target = {normalize_header(k): v for k, v in saved_raw.items()}
    aligned_mapping = {h: norm_to_target.get(normalize_header(h), "ignore") for h in headers}

    return {
        "client_name": row[0],
        "client_name_norm": row[1],
        "header_fingerprint": row[2],
        "mapping": aligned_mapping,
        "use_count": use_count,
        "updated_at": str(row[5]),
    }


def list_saved_mappings(db_path: Path = DEFAULT_MAPPINGS_DB) -> list[dict[str, Any]]:
    if not db_path.exists():
        return []
    con = duckdb.connect(str(db_path), read_only=True)
    try:
        table_exists = con.execute(
            "SELECT COUNT(*) FROM information_schema.tables WHERE table_name = 'saved_mappings'"
        ).fetchone()[0]
        if not table_exists:
            return []
        rows = con.execute(
            """
            SELECT client_name, header_fingerprint, mapping_json, use_count, updated_at, last_used_at
            FROM saved_mappings
            ORDER BY updated_at DESC
            """
        ).fetchall()
    finally:
        con.close()

    return [
        {
            "client_name": r[0],
            "header_fingerprint": r[1],
            "mapping": json.loads(r[2]),
            "use_count": int(r[3]),
            "updated_at": str(r[4]),
            "last_used_at": str(r[5]),
        }
        for r in rows
    ]


def seed_demo_mapping(db_path: Path = DEFAULT_MAPPINGS_DB) -> dict[str, Any]:
    """Idempotently seed one sample mapping ('Demo Client' for data/dev/dev_04.csv)."""
    init_mappings_db(db_path)
    demo_map = json.loads(DEMO_MAPPING_JSON.read_text(encoding="utf-8"))
    headers = list(demo_map.keys())
    existing = get_saved_mapping(DEMO_CLIENT_NAME, headers, db_path=db_path, mark_used=False)
    if existing is not None:
        return existing
    return save_mapping(DEMO_CLIENT_NAME, headers, demo_map, db_path=db_path)


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    seeded = seed_demo_mapping(DEFAULT_MAPPINGS_DB)
    print(
        f"Initialized '{DEFAULT_MAPPINGS_DB}' and ensured demo mapping: "
        f"client='{seeded['client_name']}', fp={seeded['header_fingerprint'][:12]}..."
    )
    all_rows = list_saved_mappings(DEFAULT_MAPPINGS_DB)
    print(f"Total saved mappings: {len(all_rows)}")
    for item in all_rows:
        print(
            f"  - {item['client_name']} | fp={item['header_fingerprint'][:12]}... "
            f"| uses={item['use_count']} | mapping={item['mapping']}"
        )


if __name__ == "__main__":
    main()
