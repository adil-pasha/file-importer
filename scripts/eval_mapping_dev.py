"""Score Gemini Flash vs. simple header-name matcher strictly on data/dev (20 files).

NEVER reads or touches data/holdout.
Sends Gemini ONLY column headers and masked sample values (per AGENTS.md).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

sys.path.insert(0, str(Path(__file__).resolve().parent))
import column_mapping as cm
import load_file_to_duckdb as loader

DEFAULT_MODEL = "gemini-3.5-flash-lite"
DEV_DIR = Path("data/dev")
REPORT_PATH = Path("reports/dev_mapping_eval.json")


def score_prediction(predicted: dict[str, str], truth: dict[str, str]) -> tuple[int, int, bool, list[str]]:
    """Compare predicted mapping against ground-truth column_mapping for the 5 canonical headers."""
    total = len(truth)
    correct = 0
    mismatches: list[str] = []
    for raw_hdr, expected_field in truth.items():
        got_field = predicted.get(raw_hdr, "ignore")
        if got_field == expected_field:
            correct += 1
        else:
            mismatches.append(f"{raw_hdr}: got '{got_field}', want '{expected_field}'")
    return correct, total, (correct == total), mismatches


def make_summary_row(label: str, items: list[dict[str, Any]]) -> dict[str, Any]:
    n_files = len(items)
    total_cols = sum(x["total_cols"] for x in items)
    simple_cols = sum(x["simple_correct"] for x in items)
    gemini_cols = sum(x["gemini_correct"] for x in items)
    simple_exact = sum(1 for x in items if x["simple_exact"])
    gemini_exact = sum(1 for x in items if x["gemini_exact"])
    gemini_errors = sum(1 for x in items if x["gemini_error"] is not None)
    avg_ms = round(sum(x["gemini_latency_ms"] for x in items) / n_files, 1) if n_files else 0.0
    return {
        "group": label,
        "files": n_files,
        "total_cols": total_cols,
        "simple_correct": simple_cols,
        "simple_pct": round(100.0 * simple_cols / total_cols, 1) if total_cols else 0.0,
        "simple_exact_files": simple_exact,
        "gemini_correct": gemini_cols,
        "gemini_pct": round(100.0 * gemini_cols / total_cols, 1) if total_cols else 0.0,
        "gemini_exact_files": gemini_exact,
        "gemini_errors": gemini_errors,
        "gemini_avg_ms": avg_ms,
    }


def print_tables(model_used: str, per_file: list[dict[str, Any]], summary_rows: list[dict[str, Any]]) -> None:
    print(f"Model used: {model_used}\n")
    print("### Per-File Results (`data/dev` only)")
    print("| File | Lang | Format | Simple | Gemini | Gemini ms | Notes |")
    print("| --- | :---: | :---: | :---: | :---: | ---: | --- |")
    for r in per_file:
        notes = []
        if r["gemini_error"]:
            notes.append(f"ERROR: {r['gemini_error'][:60]}")
        elif r["gemini_issues"]:
            notes.append(f"{len(r['gemini_issues'])} validation fix(es)")
        if not r["gemini_exact"] and not r["gemini_error"]:
            notes.append(f"miss: {len(r['gemini_mismatches'])}")
        print(
            f"| {r['file']} | {r['header_language']} | {r['format']} | "
            f"{r['simple_correct']}/{r['total_cols']} | "
            f"{r['gemini_correct']}/{r['total_cols']} | "
            f"{r['gemini_latency_ms']:.0f} | {'; '.join(notes) or 'OK'} |"
        )

    print("\n### Summary Table (`data/dev` only)")
    print("| Group | Files | Simple Col Acc | Simple 5/5 | Gemini Col Acc | Gemini 5/5 | Gemini Errs | Avg ms |")
    print("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for s in summary_rows:
        print(
            f"| {s['group']} | {s['files']} | "
            f"{s['simple_correct']}/{s['total_cols']} ({s['simple_pct']:.1f}%) | "
            f"{s['simple_exact_files']}/{s['files']} | "
            f"{s['gemini_correct']}/{s['total_cols']} ({s['gemini_pct']:.1f}%) | "
            f"{s['gemini_exact_files']}/{s['files']} | "
            f"{s['gemini_errors']} | {s['gemini_avg_ms']:.0f} |"
        )


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description="Score simple vs Gemini Flash column mapping on data/dev only.")
    parser.add_argument("--model", default=DEFAULT_MODEL, help=f"Preferred Gemini Flash model (default: {DEFAULT_MODEL})")
    parser.add_argument("--delay", type=float, default=0.0, help="Optional sleep seconds between Gemini calls")
    parser.add_argument("--limit", type=int, default=0, help="Optional limit of dev files (0 = all 20)")
    parser.add_argument("--dry-run-payload", action="store_true", help="Print masked prompt for dev_04.csv and exit without calling Gemini")
    args = parser.parse_args()

    # Safety guard: strictly data/dev only
    if "holdout" in str(DEV_DIR).lower():
        raise ValueError("Refusing to evaluate on holdout data!")

    answer_paths = sorted((DEV_DIR / "answers").glob("*.json"))
    if args.limit > 0:
        answer_paths = answer_paths[: args.limit]
    assert answer_paths, f"No dev answer files found in {DEV_DIR / 'answers'}"

    if args.dry_run_payload:
        sample_ans = json.loads((DEV_DIR / "answers" / "dev_04.json").read_text(encoding="utf-8"))
        rows = loader.read_csv_as_text(DEV_DIR / sample_ans["file"])
        hdr_idx = loader.detect_header_row(rows)
        headers, _, data_rows = loader.extract_columns_and_data(rows, hdr_idx)
        masked = cm.collect_masked_samples(headers, data_rows, max_samples=4)
        print(cm.build_gemini_prompt(headers, masked))
        return

    load_dotenv()
    api_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is not set in .env or environment.")

    from google import genai
    from google.genai import types
    client = genai.Client(api_key=api_key, http_options=types.HttpOptions(timeout=20000))
    model_used = cm.resolve_flash_model(client, args.model)
    if model_used != args.model:
        print(f"Note: '{args.model}' not available on this key; using '{model_used}'.\n")

    per_file: list[dict[str, Any]] = []
    by_lang: dict[str, list[dict[str, Any]]] = defaultdict(list)

    for idx, ans_path in enumerate(answer_paths):
        ans = json.loads(ans_path.read_text(encoding="utf-8"))
        if ans.get("split") != "dev":
            raise ValueError(f"Non-dev file encountered: {ans_path}")

        data_path = DEV_DIR / ans["file"]
        if ans["format"] == "csv":
            rows = loader.read_csv_as_text(data_path)
        else:
            rows, _ = loader.read_excel_as_text(data_path)

        hdr_idx = loader.detect_header_row(rows)
        detected_headers, _, data_rows = loader.extract_columns_and_data(rows, hdr_idx)
        masked_samples = cm.collect_masked_samples(detected_headers, data_rows, max_samples=4)
        truth = ans["column_mapping"]

        # 1. Baseline simple header-name matcher
        simple_pred, simple_issues = cm.simple_header_match(detected_headers)
        s_ok, total_cols, s_exact, s_miss = score_prediction(simple_pred, truth)

        # 2. Gemini Flash mapper (ONLY headers + masked sample values)
        if idx > 0 and args.delay > 0:
            time.sleep(args.delay)
        gemini_pred, gemini_issues, latency_ms, gemini_err = cm.map_with_gemini(
            detected_headers, masked_samples, client, model_used
        )
        g_ok, _, g_exact, g_miss = score_prediction(gemini_pred, truth)

        record = {
            "file": ans["file"],
            "format": ans["format"],
            "header_language": ans["header_language"],
            "total_cols": total_cols,
            "simple_correct": s_ok,
            "simple_exact": s_exact,
            "simple_issues": simple_issues,
            "simple_mismatches": s_miss,
            "gemini_correct": g_ok,
            "gemini_exact": g_exact,
            "gemini_issues": gemini_issues,
            "gemini_mismatches": g_miss,
            "gemini_latency_ms": latency_ms,
            "gemini_error": gemini_err,
        }
        print(
            f"[{idx + 1:02d}/{len(answer_paths)}] {ans['file']} ({ans['header_language']}): "
            f"simple={s_ok}/{total_cols}, gemini={g_ok}/{total_cols} ({latency_ms:.0f}ms)"
            + (f" ERR={gemini_err[:50]}" if gemini_err else ""),
            flush=True,
        )
        per_file.append(record)
        by_lang[ans["header_language"]].append(record)

    summary_rows = [make_summary_row("OVERALL", per_file)]
    for lang in ("en", "hi", "te", "mixed"):
        if by_lang[lang]:
            summary_rows.append(make_summary_row(lang, by_lang[lang]))

    print_tables(model_used, per_file, summary_rows)

    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    report = {
        "split": "dev",
        "model_requested": args.model,
        "model_used": model_used,
        "summary": summary_rows,
        "per_file": per_file,
    }
    REPORT_PATH.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"\nSaved report to {REPORT_PATH}")


if __name__ == "__main__":
    main()
