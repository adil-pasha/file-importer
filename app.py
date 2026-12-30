"""Streamlit app for the messy customer file importer.

Flow:
1. Upload a CSV or Excel file (stored only in a temporary folder).
2. Auto-detect sheet (Excel) and header row (adjustable).
3. Suggest column mapping via Gemini Flash using ONLY headers + masked sample values.
   If Gemini fails or is skipped, fall back cleanly to manual dropdown mapping.
4. Let the user correct mappings with dropdowns and approve.
5. Load into DuckDB as text, run dbt build (cleaning, dedup, date checks, row-count balance).
6. Show summary metrics, date-review warnings, previews, and CSV downloads.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import duckdb
import pandas as pd
import streamlit as st
from dotenv import load_dotenv
from openpyxl import load_workbook

ROOT_DIR = Path(__file__).resolve().parent
SCRIPTS_DIR = ROOT_DIR / "scripts"
DBT_DIR = ROOT_DIR / "dbt_customer_importer"
MAPPINGS_DB_PATH = ROOT_DIR / "data" / "mappings.duckdb"
SAMPLE_FILE_PATH = ROOT_DIR / "data" / "dev" / "dev_04.csv"
DEFAULT_MODEL = "gemini-3.5-flash-lite"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import column_mapping as cm  # noqa: E402
import load_file_to_duckdb as loader  # noqa: E402
import mapping_store as ms  # noqa: E402

DROPDOWN_OPTIONS = ["ignore", *cm.CANONICAL_FIELDS]


def get_excel_sheet_names(path: Path) -> list[str]:
    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        return list(wb.sheetnames)
    finally:
        wb.close()


def read_uploaded_rows(file_bytes: bytes, file_name: str, selected_sheet: str | None) -> tuple[list[list[str | None]], str | None, list[str]]:
    suffix = Path(file_name).suffix.lower()
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp) / file_name
        tmp_path.write_bytes(file_bytes)
        if suffix == ".csv":
            rows = loader.read_csv_as_text(tmp_path)
            return rows, None, []
        if suffix in (".xlsx", ".xlsm"):
            sheets = get_excel_sheet_names(tmp_path)
            rows, picked_sheet = loader.read_excel_as_text(tmp_path, sheet_name=selected_sheet)
            return rows, picked_sheet, sheets
        raise ValueError(f"Unsupported file type '{suffix}'. Please upload a .csv or .xlsx file.")


def get_gemini_api_key() -> str | None:
    """Read GEMINI_API_KEY from environment/.env, falling back to Streamlit Cloud secrets."""
    load_dotenv(ROOT_DIR / ".env")
    key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    if key:
        return key
    try:
        secret_key = st.secrets.get("GEMINI_API_KEY") or st.secrets.get("GOOGLE_API_KEY")
        return str(secret_key) if secret_key else None
    except Exception:
        return None


def suggest_mapping(
    client_name: str,
    headers: list[str],
    masked_samples: dict[str, list[str]],
    model_name: str,
    skip_gemini: bool,
    mappings_db_path: Path = MAPPINGS_DB_PATH,
    force_gemini: bool = False,
) -> dict[str, Any]:
    """Check saved mappings first; otherwise call Gemini (or fall back safely)."""
    if not force_gemini:
        saved = ms.get_saved_mapping(client_name, headers, db_path=mappings_db_path, mark_used=True)
        if saved is not None:
            return {
                "mapping": saved["mapping"],
                "source": (
                    f"saved mapping in mappings.duckdb "
                    f"(client='{saved['client_name']}', fp={saved['header_fingerprint'][:10]}, used {saved['use_count']}x)"
                ),
                "reused": True,
                "warning": None,
                "issues": [],
            }

    if skip_gemini:
        fallback, issues = cm.simple_header_match(headers)
        return {
            "mapping": fallback,
            "source": "simple_matcher (manual mode)",
            "reused": False,
            "warning": None,
            "issues": issues,
        }

    api_key = get_gemini_api_key()
    if not api_key:
        fallback, issues = cm.simple_header_match(headers)
        return {
            "mapping": fallback,
            "source": "simple_matcher (Gemini fallback)",
            "reused": False,
            "warning": "GEMINI_API_KEY not found in .env, environment, or Streamlit secrets. Pre-filled with the simple English matcher — please review or map by hand.",
            "issues": issues,
        }

    try:
        from google import genai
        from google.genai import types

        client = genai.Client(api_key=api_key, http_options=types.HttpOptions(timeout=20000))
        cleaned, issues, latency_ms, err = cm.map_with_gemini(
            headers, masked_samples, client, model_name, max_retries=2
        )
        if err is not None:
            fallback, fb_issues = cm.simple_header_match(headers)
            return {
                "mapping": fallback,
                "source": "simple_matcher (Gemini fallback)",
                "reused": False,
                "warning": f"Gemini failed ({err[:140]}). Pre-filled with the simple English matcher — please map any remaining columns by hand.",
                "issues": fb_issues,
            }
        return {
            "mapping": cleaned,
            "source": f"Gemini ({model_name}, {latency_ms:.0f} ms)",
            "reused": False,
            "warning": None,
            "issues": issues,
        }
    except Exception as exc:
        fallback, fb_issues = cm.simple_header_match(headers)
        return {
            "mapping": fallback,
            "source": "simple_matcher (Gemini fallback)",
            "reused": False,
            "warning": f"Gemini could not be called ({type(exc).__name__}: {str(exc)[:120]}). Please map columns by hand.",
            "issues": fb_issues,
        }


def validate_user_mapping(user_mapping: dict[str, str]) -> tuple[list[str], list[str]]:
    """Return (blocking_errors, advisory_warnings) for dropdown selections."""
    errors: list[str] = []
    warnings: list[str] = []

    used: dict[str, str] = {}
    for hdr, target in user_mapping.items():
        if target == "ignore":
            continue
        if target in used:
            errors.append(
                f"Field **`{target}`** is assigned to both **`{used[target]}`** and **`{hdr}`**. Each field can only be mapped once."
            )
        else:
            used[target] = hdr

    mapped_fields = set(used.keys())
    if "full_name" not in mapped_fields:
        warnings.append("**`full_name`** is not mapped — every row would be rejected (`missing_name`).")
    if "phone" not in mapped_fields and "email" not in mapped_fields:
        warnings.append("Neither **`phone`** nor **`email`** is mapped — every row would be rejected (`missing_contact`).")

    return errors, warnings


def run_cleaning_pipeline(
    file_bytes: bytes,
    file_name: str,
    selected_sheet: str | None,
    header_row_1based: int,
    user_mapping: dict[str, str],
) -> dict[str, Any]:
    """Load file into an isolated per-run DuckDB + dbt workspace and return DataFrames."""
    active_mapping = {h: t for h, t in user_mapping.items() if t != "ignore"}
    if not active_mapping:
        raise ValueError("At least one column must be mapped before running cleaning.")

    with tempfile.TemporaryDirectory(prefix="importer_run_") as tmp:
        tmp_dir = Path(tmp)
        tmp_input = tmp_dir / file_name
        tmp_input.write_bytes(file_bytes)
        tmp_map = tmp_dir / "approved_mapping.json"
        tmp_map.write_text(json.dumps(active_mapping, ensure_ascii=False, indent=2), encoding="utf-8")

        run_db = tmp_dir / "run.duckdb"
        dbt_target_dir = tmp_dir / "dbt_target"
        dbt_log_dir = tmp_dir / "dbt_logs"

        loader_summary = loader.load_into_duckdb(
            tmp_input,
            tmp_map,
            run_db,
            sheet_name=selected_sheet,
            header_row_index_override=header_row_1based,
        )

        env = os.environ.copy()
        env["DBT_DUCKDB_PATH"] = str(run_db)
        cmd = [
            sys.executable, "-m", "dbt.cli.main", "build",
            "--project-dir", str(DBT_DIR),
            "--profiles-dir", str(DBT_DIR),
            "--target-path", str(dbt_target_dir),
            "--log-path", str(dbt_log_dir),
        ]
        proc = subprocess.run(cmd, env=env, capture_output=True, text=True, cwd=str(ROOT_DIR))
        if proc.returncode != 0:
            detail = (proc.stdout or "") + "\n" + (proc.stderr or "")
            raise RuntimeError(f"dbt build failed (exit code {proc.returncode}):\n{detail[-2500:]}")

        con = duckdb.connect(str(run_db), read_only=True)
        try:
            summary_df = con.execute("SELECT * FROM import_run_summary").fetchdf()
            clean_df = con.execute("SELECT * FROM final_customers ORDER BY _source_row").fetchdf()
            rejected_df = con.execute("SELECT * FROM rejected_customers ORDER BY _source_row").fetchdf()
            duplicate_df = con.execute("SELECT * FROM duplicate_customers ORDER BY _source_row").fetchdf()
        finally:
            con.close()

    return {
        "loader_summary": loader_summary,
        "summary_df": summary_df,
        "clean_df": clean_df,
        "rejected_df": rejected_df,
        "duplicate_df": duplicate_df,
        "dbt_output": proc.stdout,
    }


def df_to_csv_bytes(df: pd.DataFrame) -> bytes:
    """UTF-8 with BOM so Excel on Windows displays Hindi/Telugu text cleanly."""
    return df.to_csv(index=False).encode("utf-8-sig")


def main() -> None:
    st.set_page_config(page_title="Messy Customer File Importer", layout="wide")
    st.title("Messy Customer File Importer")
    st.caption("Upload CSV or Excel → Review column mapping → Clean in DuckDB/dbt → Download results.")

    if not MAPPINGS_DB_PATH.exists():
        ms.seed_demo_mapping(MAPPINGS_DB_PATH)
    else:
        ms.init_mappings_db(MAPPINGS_DB_PATH)

    with st.sidebar:
        st.header("Settings")
        model_name = st.text_input("Gemini model", value=DEFAULT_MODEL)
        skip_gemini = st.checkbox("Skip Gemini (map manually)", value=False)
        st.divider()
        st.caption(
            "**Privacy:** Uploaded files are processed temporarily in an isolated "
            "workspace on the server hosting this app (your computer when run locally, "
            "or Streamlit Community Cloud when hosted) and discarded after each run. "
            "Only column headers and masked sample shapes (e.g. `Xxxxx Xxxxxx`, "
            "`x***@x***.xxx`) are sent to Gemini. Use fake or sample data only on the public demo."
        )
        st.caption("**Isolation:** Each run uses its own temporary DuckDB file, dbt target, and dbt logs.")
        st.caption(f"**Mappings DB:** `{MAPPINGS_DB_PATH.relative_to(ROOT_DIR)}`")

        saved_list = ms.list_saved_mappings(MAPPINGS_DB_PATH)
        with st.expander(f"Saved Mappings ({len(saved_list)})"):
            if not saved_list:
                st.caption("No saved mappings yet.")
            else:
                for item in saved_list:
                    mapped_cnt = sum(1 for v in item["mapping"].values() if v != "ignore")
                    st.markdown(
                        f"- **{item['client_name']}** · fp `{item['header_fingerprint'][:8]}` · "
                        f"{mapped_cnt} cols · used **{item['use_count']}×**"
                    )

    if "client_name_input" not in st.session_state:
        st.session_state["client_name_input"] = ms.DEMO_CLIENT_NAME

    client_name = st.text_input(
        "Client name (used to save & reuse approved mappings)",
        key="client_name_input",
        help="Approved mappings are saved under (client name, header fingerprint) in data/mappings.duckdb.",
    )
    client_norm = ms.normalize_client_name(client_name)

    def _load_sample_file() -> None:
        st.session_state["sample_file_bytes"] = SAMPLE_FILE_PATH.read_bytes()
        st.session_state["sample_file_name"] = SAMPLE_FILE_PATH.name
        st.session_state["client_name_input"] = ms.DEMO_CLIENT_NAME

    def _clear_sample_file() -> None:
        st.session_state.pop("sample_file_bytes", None)
        st.session_state.pop("sample_file_name", None)

    uploaded = st.file_uploader("1. Upload a customer file (.csv or .xlsx)", type=["csv", "xlsx"])
    s_col1, s_col2, _ = st.columns([1.8, 1.8, 4.4])
    sample_available = SAMPLE_FILE_PATH.exists()
    s_col1.button(
        "Try a sample file",
        disabled=not sample_available,
        on_click=_load_sample_file,
    )

    sample_active = uploaded is None and "sample_file_bytes" in st.session_state
    if sample_active:
        s_col2.button("Clear sample file", on_click=_clear_sample_file)

    if uploaded is not None:
        # Real upload overrides sample file
        file_bytes = uploaded.getvalue()
        file_name = uploaded.name
    elif sample_active:
        file_bytes = st.session_state["sample_file_bytes"]
        file_name = st.session_state["sample_file_name"]
        st.info(f"Using sample file: **`{file_name}`** (fake demo data with title rows, blank columns, city aliases, and invalid contacts).")
    else:
        st.info("Upload a fake customer CSV or Excel file — or click **Try a sample file** to test right away.")
        return
    file_hash = hashlib.sha256(file_bytes).hexdigest()[:12]
    stem = Path(file_name).stem

    # Initial read to list sheets (for Excel) and detect header row
    try:
        rows, picked_sheet, sheet_names = read_uploaded_rows(file_bytes, file_name, selected_sheet=None)
    except Exception as exc:
        st.error(f"Could not read file: {exc}")
        return

    # Optional Excel sheet selector
    selected_sheet = picked_sheet
    col_opts1, col_opts2 = st.columns(2)
    with col_opts1:
        if sheet_names:
            default_idx = sheet_names.index(picked_sheet) if picked_sheet in sheet_names else 0
            selected_sheet = st.selectbox(
                "Excel sheet",
                options=sheet_names,
                index=default_idx,
                key=f"sheet_{file_hash}",
            )
            if selected_sheet != picked_sheet:
                rows, _, _ = read_uploaded_rows(file_bytes, file_name, selected_sheet=selected_sheet)
        else:
            st.text("Format: CSV (UTF-8 / UTF-8 BOM)")

    try:
        detected_hdr_0 = loader.detect_header_row(rows)
    except Exception as exc:
        st.error(f"Could not detect a header row: {exc}")
        return

    with col_opts2:
        header_row_1based = int(
            st.number_input(
                "Header row (1-based)",
                min_value=1,
                max_value=max(1, len(rows)),
                value=detected_hdr_0 + 1,
                step=1,
                key=f"hdr_{file_hash}_{selected_sheet}",
            )
        )

    active_headers, skipped_blank_cols, data_rows = loader.extract_columns_and_data(rows, header_row_1based - 1)
    masked_samples = cm.collect_masked_samples(active_headers, data_rows, max_samples=4)

    st.caption(
        f"Detected **{len(active_headers)}** columns and **{len(data_rows)}** data rows "
        f"(header row **{header_row_1based}**, skipped **{header_row_1based - 1}** title row(s), "
        f"skipped blank column(s): **{skipped_blank_cols or 'none'}**)."
    )

    with st.expander("Preview raw rows (first 5)"):
        preview_data = [vals for _, vals in data_rows[:5]]
        st.dataframe(pd.DataFrame(preview_data, columns=active_headers), use_container_width=True)

    # 2. Suggest mapping (saved mapping first -> cached -> Gemini/fallback)
    header_fp = ms.compute_header_fingerprint(active_headers)
    cache_key = (
        file_name, file_hash, selected_sheet, header_row_1based,
        client_norm, header_fp, skip_gemini, model_name.strip(),
    )
    if "mapping_cache" not in st.session_state:
        st.session_state["mapping_cache"] = {}

    st.subheader("2. Review & Correct Column Mapping")
    st.caption(f"Header fingerprint: `{header_fp[:12]}…` · Client key: `{client_norm or '(empty)'}`")
    btn_col1, btn_col2, _ = st.columns([1.2, 1.4, 4])
    retry_clicked = btn_col1.button("Retry Gemini", disabled=skip_gemini)
    clear_clicked = btn_col2.button("Clear all to ignore")

    if retry_clicked:
        with st.spinner("Calling Gemini for a fresh suggestion..."):
            st.session_state["mapping_cache"][cache_key] = suggest_mapping(
                client_name, active_headers, masked_samples,
                model_name.strip() or DEFAULT_MODEL, skip_gemini,
                mappings_db_path=MAPPINGS_DB_PATH,
                force_gemini=True,
            )
    elif cache_key not in st.session_state["mapping_cache"]:
        with st.spinner("Checking saved mappings..." if client_norm else "Suggesting column mapping..."):
            st.session_state["mapping_cache"][cache_key] = suggest_mapping(
                client_name, active_headers, masked_samples,
                model_name.strip() or DEFAULT_MODEL, skip_gemini,
                mappings_db_path=MAPPINGS_DB_PATH,
                force_gemini=False,
            )

    suggestion = st.session_state["mapping_cache"][cache_key]
    if suggestion.get("reused"):
        st.success(f"Reused saved mapping — **Gemini was NOT called**. ({suggestion['source']})")
    else:
        st.caption(f"Suggestion source: **{suggestion['source']}**")

    if suggestion["warning"]:
        st.warning(suggestion["warning"])
    if suggestion["issues"]:
        with st.expander(f"Validation notes ({len(suggestion['issues'])})"):
            for issue in suggestion["issues"]:
                st.write(f"- {issue}")

    with st.expander("Inspect masked sample shapes sent to Gemini"):
        st.json(masked_samples)

    # Dropdown editor (one row per column)
    user_mapping: dict[str, str] = {}
    hdr_c1, hdr_c2, hdr_c3 = st.columns([2, 3, 2])
    hdr_c1.markdown("**File Header**")
    hdr_c2.markdown("**Masked Samples**")
    hdr_c3.markdown("**Map To**")

    for i, raw_hdr in enumerate(active_headers):
        widget_key = f"map_{file_hash}_{selected_sheet}_{header_row_1based}_{client_norm}_{i}"
        if clear_clicked:
            st.session_state[widget_key] = "ignore"
        elif retry_clicked or widget_key not in st.session_state:
            suggested_target = suggestion["mapping"].get(raw_hdr, "ignore")
            st.session_state[widget_key] = suggested_target if suggested_target in DROPDOWN_OPTIONS else "ignore"

        c1, c2, c3 = st.columns([2, 3, 2])
        c1.write(f"`{raw_hdr}`")
        sample_str = ", ".join(f"`{s}`" for s in masked_samples.get(raw_hdr, [])[:3]) or "_empty_"
        c2.markdown(sample_str)
        chosen = c3.selectbox(
            label=f"Map {raw_hdr}",
            options=DROPDOWN_OPTIONS,
            key=widget_key,
            label_visibility="collapsed",
        )
        user_mapping[raw_hdr] = chosen

    errors, warnings = validate_user_mapping(user_mapping)
    if not client_norm:
        errors.append("Please enter a **Client name** so this approved mapping can be saved and reused.")
    for err in errors:
        st.error(err)
    for warn in warnings:
        st.warning(warn)

    # 3. Approve & Run Cleaning
    st.subheader("3. Approve & Run Cleaning")
    approve_clicked = st.button(
        "Approve Mapping & Run Cleaning",
        type="primary",
        disabled=bool(errors),
    )

    run_key = (file_hash, selected_sheet, header_row_1based, client_norm, tuple(sorted(user_mapping.items())))
    if approve_clicked:
        with st.spinner("Loading into DuckDB, running dbt models + tests, and saving mapping..."):
            try:
                results = run_cleaning_pipeline(
                    file_bytes,
                    file_name,
                    selected_sheet,
                    header_row_1based,
                    user_mapping,
                )
                saved_info = ms.save_mapping(client_name, active_headers, user_mapping, MAPPINGS_DB_PATH)
                results["saved_info"] = saved_info
                st.session_state["last_run_key"] = run_key
                st.session_state["last_run_results"] = results
                st.session_state["last_run_file_stem"] = stem
            except Exception as exc:
                st.error(str(exc))
                st.session_state.pop("last_run_results", None)

    # 4. Show results & downloads
    if "last_run_results" in st.session_state:
        res = st.session_state["last_run_results"]
        res_stem = st.session_state.get("last_run_file_stem", stem)
        summary_df: pd.DataFrame = res["summary_df"]
        clean_df: pd.DataFrame = res["clean_df"]
        rejected_df: pd.DataFrame = res["rejected_df"]
        duplicate_df: pd.DataFrame = res["duplicate_df"]

        if st.session_state.get("last_run_key") != run_key:
            st.info("You changed the file or mapping above. Click **Approve Mapping & Run Cleaning** to refresh these results.")

        st.subheader("4. Results & Downloads")
        s = summary_df.iloc[0]
        rows_in = int(s["rows_in"])
        accepted = int(s["accepted"])
        rejected = int(s["rejected"])
        duplicates = int(s["duplicates"])
        is_balanced = bool(s["is_balanced"])
        needs_review = int(s["dates_needing_review"])

        m1, m2, m3, m4, m5 = st.columns(5)
        m1.metric("Rows In", rows_in)
        m2.metric("Accepted", accepted)
        m3.metric("Rejected", rejected)
        m4.metric("Duplicates", duplicates)
        m5.metric("Dates Needing Review", needs_review)

        if is_balanced:
            st.success(f"Row count balanced: {rows_in} = {accepted} + {rejected} + {duplicates} (all dbt tests passed).")
        else:
            st.error(f"Row count mismatch: {rows_in} != {accepted} + {rejected} + {duplicates}")

        saved_info = res.get("saved_info")
        if saved_info:
            st.caption(
                f"Saved approved mapping for **{saved_info['client_name']}** "
                f"(fingerprint `{saved_info['header_fingerprint'][:12]}…`) in `data/mappings.duckdb`."
            )

        if needs_review > 0:
            st.warning(
                f"{needs_review} accepted row(s) have ambiguous or unparseable dates marked "
                "`date_needs_review = True`. Please check `joined_on_raw` in the Clean Rows tab."
            )

        tab_clean, tab_rej, tab_dup = st.tabs([
            f"Clean Rows ({len(clean_df)})",
            f"Rejected Rows ({len(rejected_df)})",
            f"Duplicate Rows ({len(duplicate_df)})",
        ])

        with tab_clean:
            st.download_button(
                "Download Clean CSV",
                data=df_to_csv_bytes(clean_df),
                file_name=f"{res_stem}_clean.csv",
                mime="text/csv",
            )
            st.dataframe(clean_df, use_container_width=True)

        with tab_rej:
            st.download_button(
                "Download Rejected CSV",
                data=df_to_csv_bytes(rejected_df),
                file_name=f"{res_stem}_rejected.csv",
                mime="text/csv",
            )
            st.dataframe(rejected_df, use_container_width=True)

        with tab_dup:
            st.download_button(
                "Download Duplicates CSV",
                data=df_to_csv_bytes(duplicate_df),
                file_name=f"{res_stem}_duplicates.csv",
                mime="text/csv",
            )
            st.dataframe(duplicate_df, use_container_width=True)


if __name__ == "__main__":
    main()
