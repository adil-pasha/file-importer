"""Score header detection, column mapping, and end-to-end dbt cleaning on data/holdout (10 files).

Sends Gemini ONLY column headers and masked sample values (per AGENTS.md).
Saves real measured metrics to reports/holdout_eval.json (no secrets, no raw customer data).
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

import duckdb
from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT_DIR / "scripts"
DBT_DIR = ROOT_DIR / "dbt_customer_importer"
HOLDOUT_DIR = ROOT_DIR / "data" / "holdout"
REPORT_PATH = ROOT_DIR / "reports" / "holdout_eval.json"
DEFAULT_MODEL = "gemini-3.5-flash-lite"

sys.path.insert(0, str(SCRIPTS_DIR))
import column_mapping as cm  # noqa: E402
import load_file_to_duckdb as loader  # noqa: E402


def score_mapping(predicted: dict[str, str], truth: dict[str, str]) -> tuple[int, int, bool, list[str]]:
    total = len(truth)
    correct = 0
    misses: list[str] = []
    for raw_hdr, expected in truth.items():
        got = predicted.get(raw_hdr, "ignore")
        if got == expected:
            correct += 1
        else:
            misses.append(f"{raw_hdr}: got '{got}', want '{expected}'")
    return correct, total, (correct == total), misses


def summarize_group(label: str, items: list[dict[str, Any]], use_gemini: bool) -> dict[str, Any]:
    n = len(items)
    total_cols = sum(x["total_cols"] for x in items)
    s_cols = sum(x["simple_correct"] for x in items)
    g_cols = sum(x["gemini_correct"] for x in items) if use_gemini else 0
    return {
        "group": label,
        "files": n,
        "header_exact": sum(1 for x in items if x["header_exact"]),
        "total_cols": total_cols,
        "simple_correct": s_cols,
        "simple_pct": round(100.0 * s_cols / total_cols, 1) if total_cols else 0.0,
        "simple_exact_files": sum(1 for x in items if x["simple_exact"]),
        "gemini_correct": g_cols if use_gemini else None,
        "gemini_pct": round(100.0 * g_cols / total_cols, 1) if (use_gemini and total_cols) else None,
        "gemini_exact_files": sum(1 for x in items if x["gemini_exact"]) if use_gemini else None,
        "gemini_errors": sum(1 for x in items if x["gemini_error"]) if use_gemini else None,
        "gemini_avg_ms": round(sum(x["gemini_latency_ms"] for x in items) / n, 1) if (use_gemini and n) else None,
        "dbt_exact_files": sum(1 for x in items if x["dbt_exact_match"]),
        "dbt_balanced_files": sum(1 for x in items if x["dbt_balanced"]),
    }


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description="Score pipeline strictly on data/holdout (10 unseen files).")
    parser.add_argument("--model", default=DEFAULT_MODEL, help=f"Gemini Flash model (default: {DEFAULT_MODEL})")
    parser.add_argument("--delay", type=float, default=0.5, help="Delay seconds between Gemini calls")
    parser.add_argument("--skip-gemini", action="store_true", help="Run offline without Gemini calls")
    args = parser.parse_args()

    answer_paths = sorted((HOLDOUT_DIR / "answers").glob("*.json"))
    assert len(answer_paths) == 10, f"Expected 10 holdout answer files, found {len(answer_paths)}"

    client = None
    model_used = None
    if not args.skip_gemini:
        load_dotenv(ROOT_DIR / ".env")
        api_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
        if not api_key:
            raise RuntimeError("GEMINI_API_KEY not found. Set it in .env or pass --skip-gemini.")
        from google import genai
        from google.genai import types

        client = genai.Client(api_key=api_key, http_options=types.HttpOptions(timeout=20000))
        model_used = args.model

    per_file: list[dict[str, Any]] = []
    by_lang: dict[str, list[dict[str, Any]]] = defaultdict(list)

    with tempfile.TemporaryDirectory() as tmp:
        tmp_db = Path(tmp) / "holdout.duckdb"
        con = duckdb.connect(str(tmp_db))
        con.execute(
            """
            CREATE TABLE mapped_customers (
                _source_file VARCHAR,
                _source_row INTEGER,
                full_name VARCHAR,
                phone VARCHAR,
                email VARCHAR,
                city VARCHAR,
                joined_on VARCHAR
            )
            """
        )

        truth_by_file: dict[str, dict[str, Any]] = {}

        for idx, ans_path in enumerate(answer_paths):
            ans = json.loads(ans_path.read_text(encoding="utf-8"))
            assert ans["split"] == "holdout"
            fname = ans["file"]
            truth_by_file[fname] = ans
            data_path = HOLDOUT_DIR / fname

            if ans["format"] == "csv":
                rows = loader.read_csv_as_text(data_path)
                picked_sheet = None
                sheet_exact = True
            else:
                rows, picked_sheet = loader.read_excel_as_text(data_path)
                sheet_exact = picked_sheet == ans["sheet_name"]

            detected_hdr_1based = loader.detect_header_row(rows) + 1
            header_exact = (detected_hdr_1based == ans["header_row_index"]) and sheet_exact

            headers, _, data_rows = loader.extract_columns_and_data(rows, ans["header_row_index"] - 1)
            masked = cm.collect_masked_samples(headers, data_rows, max_samples=4)
            truth_map = ans["column_mapping"]

            # 1. Simple English baseline
            simple_pred, _ = cm.simple_header_match(headers)
            s_ok, total_cols, s_exact, s_miss = score_mapping(simple_pred, truth_map)

            # 2. Gemini Flash mapper (masked shapes only)
            g_ok: int | None = None
            g_exact: bool | None = None
            g_miss: list[str] = []
            g_issues: list[str] = []
            g_latency = 0.0
            g_err: str | None = None
            if client is not None and model_used is not None:
                if idx > 0 and args.delay > 0:
                    time.sleep(args.delay)
                g_pred, g_issues, g_latency, g_err = cm.map_with_gemini(
                    headers, masked, client, model_used, max_retries=3
                )
                g_ok, _, g_exact, g_miss = score_mapping(g_pred, truth_map)

            # 3. Stage mapped rows using ground-truth mapping into the shared temp DuckDB for dbt cleaning check
            reverse_truth = {target: src for src, target in truth_map.items()}
            hdr_pos = {h: i for i, h in enumerate(headers)}
            payload = []
            for source_row, vals in data_rows:
                mapped_vals = [
                    vals[hdr_pos[reverse_truth[field]]] if field in reverse_truth else None
                    for field in ("full_name", "phone", "email", "city", "joined_on")
                ]
                payload.append([fname, source_row, *mapped_vals])
            con.executemany("INSERT INTO mapped_customers VALUES (?, ?, ?, ?, ?, ?, ?)", payload)

            record = {
                "file": fname,
                "format": ans["format"],
                "header_language": ans["header_language"],
                "header_exact": header_exact,
                "detected_header_row": detected_hdr_1based,
                "expected_header_row": ans["header_row_index"],
                "sheet_exact": sheet_exact,
                "total_cols": total_cols,
                "simple_correct": s_ok,
                "simple_exact": s_exact,
                "simple_mismatches": s_miss,
                "gemini_correct": g_ok,
                "gemini_exact": g_exact,
                "gemini_issues": g_issues,
                "gemini_mismatches": g_miss,
                "gemini_latency_ms": g_latency,
                "gemini_error": g_err,
            }
            per_file.append(record)
            print(
                f"[{idx + 1:02d}/10] {fname} ({ans['header_language']}): "
                f"hdr={'OK' if header_exact else 'MISS'}, simple={s_ok}/5"
                + (f", gemini={g_ok}/5 ({g_latency:.0f}ms)" if not args.skip_gemini else "")
                + (f" ERR={g_err[:50]}" if g_err else ""),
                flush=True,
            )

        con.close()

        # Run dbt build ONCE across all 10 holdout files
        env = os.environ.copy()
        env["DBT_DUCKDB_PATH"] = str(tmp_db)
        proc = subprocess.run(
            [
                sys.executable, "-m", "dbt.cli.main", "build",
                "--project-dir", str(DBT_DIR),
                "--profiles-dir", str(DBT_DIR),
                "--log-path", str(Path(tmp) / "logs"),
                "--target-path", str(Path(tmp) / "target"),
            ],
            env=env,
            capture_output=True,
            text=True,
            cwd=str(ROOT_DIR),
        )
        dbt_passed = proc.returncode == 0
        if not dbt_passed:
            print("WARNING: dbt build failed:\n" + proc.stdout[-1500:] + "\n" + proc.stderr[-1500:])

        con = duckdb.connect(str(tmp_db), read_only=True)
        try:
            summaries = {
                r[0]: r[1:]
                for r in con.execute(
                    "SELECT _source_file, rows_in, accepted, rejected, duplicates, is_balanced, dates_needing_review FROM import_run_summary"
                ).fetchall()
            }
            for rec in per_file:
                fname = rec["file"]
                ans = truth_by_file[fname]
                s_row = summaries.get(fname)
                if s_row is None:
                    rec["dbt_balanced"] = False
                    rec["dbt_exact_match"] = False
                    rec["dbt_dates_needing_review"] = 0
                    rec["dbt_note"] = "missing_summary"
                    continue

                rows_in, acc, rej, dup, is_bal, needs_rev = s_row
                rec["dbt_balanced"] = bool(is_bal)
                rec["dbt_dates_needing_review"] = int(needs_rev)
                rec["dbt_counts"] = {
                    "rows_in": int(rows_in),
                    "accepted": int(acc),
                    "rejected": int(rej),
                    "duplicates": int(dup),
                }
                counts_match = rec["dbt_counts"] == ans["counts"]

                actual_acc = [
                    {
                        "full_name": r[0],
                        "phone": r[1],
                        "email": r[2],
                        "city": r[3],
                        "joined_on": r[4],
                    }
                    for r in con.execute(
                        "SELECT full_name, phone, email, city, joined_on FROM final_customers WHERE _source_file = ? ORDER BY _source_row",
                        [fname],
                    ).fetchall()
                ]
                rows_match = actual_acc == ans["accepted_rows"]
                rec["dbt_exact_match"] = counts_match and rows_match
                if not rec["dbt_exact_match"]:
                    rec["dbt_note"] = (
                        f"counts_match={counts_match}, rows_match={rows_match}, "
                        f"needs_review={needs_rev}"
                    )
                else:
                    rec["dbt_note"] = "exact_match"
                by_lang[rec["header_language"]].append(rec)
        finally:
            con.close()

    use_gemini = not args.skip_gemini
    summary_rows = [summarize_group("OVERALL", per_file, use_gemini)]
    for lang in ("en", "hi", "te", "mixed"):
        if by_lang[lang]:
            summary_rows.append(summarize_group(lang, by_lang[lang], use_gemini))

    print("\n### Per-File Holdout Results (`data/holdout`, 10 unseen files)")
    print("| File | Lang | Format | Header | Simple | Gemini | Gemini ms | dbt Clean | Note |")
    print("| --- | :---: | :---: | :---: | :---: | :---: | ---: | :---: | --- |")
    for r in per_file:
        g_cell = f"{r['gemini_correct']}/5" if use_gemini else "skipped"
        ms_cell = f"{r['gemini_latency_ms']:.0f}" if use_gemini else "-"
        print(
            f"| {r['file']} | {r['header_language']} | {r['format']} | "
            f"{'OK' if r['header_exact'] else 'MISS'} | {r['simple_correct']}/5 | "
            f"{g_cell} | {ms_cell} | "
            f"{'EXACT' if r['dbt_exact_match'] else 'DIFF'} | {r['dbt_note']} |"
        )

    print("\n### Holdout Summary Table")
    print("| Group | Files | Header Exact | Simple Col Acc | Gemini Col Acc | Gemini 5/5 | dbt Balanced | dbt Exact |")
    print("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for s in summary_rows:
        g_acc = f"{s['gemini_correct']}/{s['total_cols']} ({s['gemini_pct']:.1f}%)" if use_gemini else "skipped"
        g_ex = f"{s['gemini_exact_files']}/{s['files']}" if use_gemini else "skipped"
        print(
            f"| {s['group']} | {s['files']} | {s['header_exact']}/{s['files']} | "
            f"{s['simple_correct']}/{s['total_cols']} ({s['simple_pct']:.1f}%) | "
            f"{g_acc} | {g_ex} | {s['dbt_balanced_files']}/{s['files']} | {s['dbt_exact_files']}/{s['files']} |"
        )

    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    report = {
        "split": "holdout",
        "model_used": model_used,
        "dbt_build_passed": dbt_passed,
        "summary": summary_rows,
        "per_file": per_file,
    }
    REPORT_PATH.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"\nSaved holdout report to {REPORT_PATH}")


if __name__ == "__main__":
    main()
