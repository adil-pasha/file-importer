# Messy Customer File Importer

Lightweight Python app that takes messy CSV and Excel customer exports (renamed English/Hindi/Telugu headers, title rows, blank columns, mixed date styles, inconsistent phone formats, duplicates, and missing values), maps columns safely with Gemini Flash (or by hand), cleans and deduplicates rows in DuckDB + dbt, and exports clean, rejected, and duplicate CSVs.

**Stack:** Python, pandas, openpyxl, DuckDB, dbt-duckdb, Streamlit, Gemini API (`google-genai`).  
No Docker. No Supabase. Designed to run smoothly on a low-spec laptop.

---

## Rules & Privacy

- **Canonical fields:** `full_name`, `phone`, `email`, `city`, `joined_on`
- **Validity rule:** Every accepted row needs a `full_name` and either a valid `phone` or a valid `email` (otherwise rejected). Badly shaped emails (e.g. `not-an-email`, `user@`, `foo@bar`, `a..b@example.com`) and 10-digit phones not starting with `6–9` are treated as missing (`NULL`, preserving `*_raw`).
- **City aliases:** Mapped via the dbt seed `dbt_customer_importer/seeds/city_aliases.csv` (e.g. `Bangalore`/`BLR` → `Bengaluru`, `Bombay` → `Mumbai`, `Madras` → `Chennai`, `Calcutta` → `Kolkata`, `New Delhi` → `Delhi`, `Mysore` → `Mysuru`, `Vizag` → `Visakhapatnam`, `Cochin` → `Kochi`).
- **CSV encoding:** Reads CSVs as UTF-8 (`utf-8-sig`) first, then falls back cleanly to `cp1252`.
- **Isolation:** Each Streamlit run executes in its own temporary DuckDB file, dbt `target/`, and dbt `logs/` folder so users never share data.
- **Dates:** Stored as `YYYY-MM-DD`. Ambiguous numeric dates (`04/05/2025`, `08-05-2023`) are resolved using other valid dates in the column; if column evidence is missing or conflicting, the row stays accepted with `joined_on = NULL`, `joined_on_raw` preserved, `date_needs_review = true`, and a clear `date_review_reason`.
- **Duplicates:** Same normalized `email`, OR same normalized `phone` and same `full_name` (case-insensitive). Different people sharing a phone number remain accepted.
- **Row-count invariant:** `rows_in = accepted + rejected + duplicates`, enforced by a dbt test that fails the run if unbalanced.
- **Privacy:** Uploaded files are processed temporarily in an isolated workspace on the hosting server (your computer locally, or Streamlit Community Cloud when hosted) and discarded after each run. Only column headers and masked sample shapes (e.g. `Xxxxx Xxxxxx`, `x***@x***.xxx`, `XXXXX-XXXXX`, `XX-XX-XXXX`) are sent to Gemini. Use fake/sample data only on the public demo.
- **Never commit `.env`.**

---

## Project Layout

```text
app.py                         # Streamlit UI (upload, review dropdowns, clean, download)
requirements.txt               # Python dependencies
scripts/
  generate_messy_data.py       # Generates 30 fake files (20 dev, 10 holdout) with seed 42
  load_file_to_duckdb.py       # Reads CSV/XLSX strictly as text, detects header row, loads VARCHAR tables
  column_mapping.py            # Masking, JSON validator, simple baseline matcher, Gemini Flash mapper
  mapping_store.py             # Persists approved mappings in data/mappings.duckdb
  eval_mapping_dev.py          # Benchmarks Simple vs Gemini Flash on data/dev only
  score_holdout.py             # Benchmarks header detection, mapping, and dbt cleaning on data/holdout
dbt_customer_importer/         # Self-contained dbt-duckdb project (staging, clean, rejected, final, tests)
tests/test_offline_ci.py       # Offline unittest suite (runs with NO API key)
.github/workflows/ci.yml       # GitHub Actions CI (no API key + verifies .env is not tracked)
mappings/dev_04_mapping.json   # Sample hand-written mapping (also seeded as "Demo Client")
reports/                       # Saved real JSON evaluation reports (no secrets, no raw customer data)
```

---

## Real Measured Results

All numbers below come directly from running the scripts in this repo (`seed = 42`, **100% fake data**).

### 1. Offline Test Suite (GitHub Actions / No API Key)
- Command: `python -m unittest discover -s tests -v` (with `GEMINI_API_KEY=""` and `GOOGLE_API_KEY=""`)
- Result: **15/15 tests passed (`OK`)** in `58.509s`

### 2. Column Mapping on `data/dev` (20 files, 100 columns)
Saved in `reports/dev_mapping_eval.json` using model **`gemini-3.5-flash-lite`** *(run sequentially with `--delay 4.5` to stay within free-tier rate limits)*.

| Group | Files | Simple Col Acc | Simple 5/5 | Gemini Col Acc | Gemini 5/5 | Gemini Errs | Avg ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| OVERALL | 20 | 54/100 (54.0%) | 10/20 | 100/100 (100.0%) | 20/20 | 0 | 3732 |
| en | 10 | 50/50 (100.0%) | 10/10 | 50/50 (100.0%) | 10/10 | 0 | 3479 |
| hi | 4 | 0/20 (0.0%) | 0/4 | 20/20 (100.0%) | 4/4 | 0 | 3653 |
| te | 4 | 0/20 (0.0%) | 0/4 | 20/20 (100.0%) | 4/4 | 0 | 2701 |
| mixed | 2 | 4/10 (40.0%) | 0/2 | 10/10 (100.0%) | 2/2 | 0 | 7216 |

### 3. Unseen `data/holdout` Evaluation (10 files, 50 columns, 467 rows)
Saved in `reports/holdout_eval.json` using disjoint unseen header synonyms (English, Hindi, Telugu, mixed), city aliases, invalid emails, and non-`6–9` phones with model **`gemini-3.5-flash-lite`** (`--delay 4.5`).

| Group | Files | Header Exact | Simple Col Acc | Gemini Col Acc | Gemini 5/5 | dbt Balanced | dbt Exact |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| OVERALL | 10 | 10/10 | 25/50 (50.0%) | 50/50 (100.0%) | 10/10 | 10/10 | 10/10 |
| en | 4 | 4/4 | 20/20 (100.0%) | 20/20 (100.0%) | 4/4 | 4/4 | 4/4 |
| hi | 2 | 2/2 | 0/10 (0.0%) | 10/10 (100.0%) | 2/2 | 2/2 | 2/2 |
| te | 2 | 2/2 | 0/10 (0.0%) | 10/10 (100.0%) | 2/2 | 2/2 | 2/2 |
| mixed | 2 | 2/2 | 5/10 (50.0%) | 10/10 (100.0%) | 2/2 | 2/2 | 2/2 |

- Dataset totals across all 30 files (`data/manifest.json`): **1,366 rows in = 1,062 accepted + 159 rejected + 145 duplicates** (holdout: **467 = 361 + 60 + 46**).
- Average Gemini latency on holdout: **2,160.5 ms** per file (0 errors).
- `dbt build` across all 10 holdout files: **passed (`True`)**, **10/10 balanced**, **10/10 exact row-for-row match** against `data/holdout/answers/*.json`.

---

## Run Locally

```powershell
# 1. Install dependencies
pip install -r requirements.txt

# 2. Add your API key to a local .env file (never commit it)
# GEMINI_API_KEY=your_key_here

# 3. Generate the 30 fake test files (CI also does this automatically)
python scripts/generate_messy_data.py --seed 42

# 4. Seed the demo mapping ("Demo Client" for dev_04.csv)
python scripts/mapping_store.py

# 5. Start the Streamlit app
streamlit run app.py
```

Run offline tests (no API key needed):
```powershell
python -m unittest discover -s tests -v
```

Re-run the holdout benchmark:
```powershell
python -u scripts/score_holdout.py --delay 0.5
# Or without Gemini:
python -u scripts/score_holdout.py --skip-gemini
```

> Note on `data/` and Git: `.gitignore` ignores `.env`, `.env.*`, `*.duckdb`, `target/`, `dbt_packages/`, and `logs/`. CI regenerates `data/` deterministically from seed `42`, so you do not need to commit `data/` unless you want sample files stored directly in the repo.

---

## Deploy on Streamlit Community Cloud

1. **Commit & push your repo to GitHub** (make sure `.env` is NOT staged):
   ```powershell
   git check-ignore -v .env
   git status
   git add .
   git commit -m "Initial messy customer file importer"
   git branch -M main
   git remote add origin https://github.com/<your-username>/<your-repo>.git
   git push -u origin main
   ```
2. **Create the app on Streamlit Community Cloud**:
   - Go to https://share.streamlit.io and sign in with GitHub.
   - Click **Create app** (or **New app**).
   - Pick your repository, branch (`main`), and main file path: **`app.py`**.
3. **Add your Gemini API key in Secrets** (NOT in Git):
   - Open **Advanced settings → Secrets** (or after creating: **⋮ → Settings → Secrets**).
   - Paste:
     ```toml
     GEMINI_API_KEY = "your_real_gemini_api_key_here"
     ```
   - Click **Save** and **Deploy** (or **Reboot app**).
   - `app.py` reads `GEMINI_API_KEY` from `os.environ` / `.env` locally and automatically falls back to `st.secrets` on Streamlit Community Cloud.
   - On a fresh cloud container, `app.py` automatically seeds the `"Demo Client"` sample mapping in `data/mappings.duckdb`.
4. **Verify after deployment**:
   - **Check `.env` is NOT on GitHub:** Open your repository on `github.com` and confirm `.env` does **not** appear in the file list (and check the **Actions** tab shows the CI workflow green with no API key!).
   - **Check the public link on your phone:** Open your `https://<app-name>.streamlit.app` URL on your phone browser, confirm the page loads cleanly, upload a fake CSV/Excel file (or test **Skip Gemini (map manually)**), run cleaning, and check the downloads work.
