"""Offline unittest suite for CI (runs with NO API key and NO Gemini network calls)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import duckdb

ROOT_DIR = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT_DIR / "scripts"
DBT_DIR = ROOT_DIR / "dbt_customer_importer"
DEV_DIR = ROOT_DIR / "data" / "dev"

sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(SCRIPTS_DIR))

import app  # noqa: E402
import column_mapping as cm  # noqa: E402
import generate_messy_data as gen  # noqa: E402
import load_file_to_duckdb as loader  # noqa: E402
import mapping_store as ms  # noqa: E402


class TestGenerator(unittest.TestCase):
    def test_disjoint_dev_and_holdout_headers(self) -> None:
        dev_all = {h for lang in gen.DEV_HEADERS.values() for vals in lang.values() for h in vals}
        hold_all = {h for lang in gen.HOLDOUT_HEADERS.values() for vals in lang.values() for h in vals}
        self.assertEqual(dev_all & hold_all, set())

    def test_deterministic_generation_and_invariants(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "data"
            manifest = gen.generate_all(out_dir, seed=42)
            self.assertEqual(manifest["total_files"], 30)
            self.assertEqual(manifest["dev_files"], 20)
            self.assertEqual(manifest["holdout_files"], 10)
            for entry in manifest["files"]:
                c = entry["counts"]
                self.assertEqual(c["rows_in"], c["accepted"] + c["rejected"] + c["duplicates"])


class TestLoaderAndHeaders(unittest.TestCase):
    def test_dev_header_and_sheet_detection(self) -> None:
        ans_files = sorted((DEV_DIR / "answers").glob("*.json"))
        self.assertEqual(len(ans_files), 20)
        for ans_path in ans_files:
            ans = json.loads(ans_path.read_text(encoding="utf-8"))
            fp = DEV_DIR / ans["file"]
            if ans["format"] == "csv":
                rows = loader.read_csv_as_text(fp)
            else:
                rows, picked = loader.read_excel_as_text(fp)
                self.assertEqual(picked, ans["sheet_name"], ans["file"])
            self.assertEqual(loader.detect_header_row(rows) + 1, ans["header_row_index"], ans["file"])

    def test_load_dev_04_all_varchar_and_raw_values_preserved(self) -> None:
        ans04 = json.loads((DEV_DIR / "answers" / "dev_04.json").read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.duckdb"
            summary = loader.load_into_duckdb(
                DEV_DIR / "dev_04.csv",
                ROOT_DIR / "mappings" / "dev_04_mapping.json",
                db_path,
            )
            self.assertEqual(summary["header_row_index"], 4)
            self.assertEqual(summary["skipped_blank_columns"], [2, 4])
            self.assertEqual(summary["raw_count"], ans04["counts"]["rows_in"])
            self.assertEqual(summary["mapped_count"], ans04["counts"]["rows_in"])
            for col_name, col_type, *_ in summary["mapped_schema"]:
                if col_name != "_source_row":
                    self.assertEqual(col_type, "VARCHAR")

            con = duckdb.connect(str(db_path), read_only=True)
            try:
                cities = [r[0] for r in con.execute("SELECT city FROM mapped_customers").fetchall()]
                phones = [r[0] for r in con.execute("SELECT phone FROM mapped_customers").fetchall()]
                self.assertIn(" Kochi ", cities)
                self.assertIn("na", cities)
                self.assertIn("09009941013", phones)
            finally:
                con.close()

    def test_csv_utf8_then_cp1252_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            utf8_csv = Path(tmp) / "utf8_sample.csv"
            utf8_csv.write_text("नाम,शहर\nअमन,दिल्ली\n", encoding="utf-8")
            rows_u, enc_u = loader.read_csv_as_text_with_encoding(utf8_csv)
            self.assertEqual(enc_u, "utf-8-sig")
            self.assertEqual(rows_u[1], ["अमन", "दिल्ली"])

            cp1252_csv = Path(tmp) / "cp1252_sample.csv"
            # Bytes invalid in UTF-8: café, José, £50, em-dash, curly quotes
            cp1252_text = "Name,City,Note\nJosé,Café Town,“VIP” – £50\n"
            cp1252_csv.write_bytes(cp1252_text.encode("cp1252"))
            rows_c, enc_c = loader.read_csv_as_text_with_encoding(cp1252_csv)
            self.assertEqual(enc_c, "cp1252")
            self.assertEqual(rows_c[1], ["José", "Café Town", "“VIP” – £50"])
            # Also verify wrapper returns the same rows
            self.assertEqual(loader.read_csv_as_text(cp1252_csv), rows_c)


class TestMaskingAndValidation(unittest.TestCase):
    def test_mask_sample_value(self) -> None:
        self.assertEqual(cm.mask_sample_value("Vidya Pandey"), "Xxxxx Xxxxxx")
        self.assertEqual(cm.mask_sample_value("kiran.iyer81@example.org"), "x***@x***.xxx")
        self.assertEqual(cm.mask_sample_value("+91 98765 43210"), "+XX XXXXX XXXXX")
        self.assertEqual(cm.mask_sample_value("09009941013"), "XXXXXXXXXXX")
        self.assertEqual(cm.mask_sample_value("31-03-2025"), "XX-XX-XXXX")
        self.assertEqual(cm.mask_sample_value("25 May 2024"), "XX Xxx XXXX")
        self.assertIsNone(cm.mask_sample_value("N/A"))
        self.assertIsNone(cm.mask_sample_value(""))

    def test_validate_mapping(self) -> None:
        cleaned, issues = cm.validate_mapping(
            {
                "Name": "full_name",
                "Mobile": "phone",
                "Email": "phone",
                "Extra": "unknown_field",
                "Ghost": "city",
            },
            ["Name", "Mobile", "Email", "Extra"],
        )
        self.assertEqual(
            cleaned,
            {"Name": "full_name", "Mobile": "phone", "Email": "ignore", "Extra": "ignore"},
        )
        self.assertEqual(len(issues), 3)


class TestMappingStore(unittest.TestCase):
    def test_fingerprint_and_no_gemini_on_repeat(self) -> None:
        headers_a = ["City/District", "DOJ", "Email", "Mobile", "Name"]
        headers_b = ["  name ", "mobile", "EMAIL", "doj", "city/district"]
        self.assertEqual(ms.compute_header_fingerprint(headers_a), ms.compute_header_fingerprint(headers_b))

        fp_te_a = ms.compute_header_fingerprint(["పేరు", "ఫోన్ నంబర్", "నగరం"])
        fp_te_b = ms.compute_header_fingerprint(["నగరం", "  పేరు  ", "ఫోన్ నంబర్"])
        self.assertEqual(fp_te_a, fp_te_b)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_db = Path(tmp) / "mappings.duckdb"
            ms.seed_demo_mapping(tmp_db)

            with mock.patch.object(app.cm, "map_with_gemini", side_effect=AssertionError("Gemini must not be called")):
                res = app.suggest_mapping(
                    "  demo  client ",
                    ["Name", "Mobile", "Email", "DOJ", "City/District"],
                    {},
                    app.DEFAULT_MODEL,
                    skip_gemini=False,
                    mappings_db_path=tmp_db,
                )
            self.assertTrue(res["reused"])
            self.assertEqual(res["mapping"]["Name"], "full_name")
            self.assertIn("used 2x", res["source"])
            self.assertIsNone(ms.get_saved_mapping("Other Client", headers_a, tmp_db))


class TestDbtPipeline(unittest.TestCase):
    def test_dev_04_exact_match_and_date_edge_cases(self) -> None:
        ans04 = json.loads((DEV_DIR / "answers" / "dev_04.json").read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as tmp:
            tmp_db = Path(tmp) / "ci.duckdb"
            loader.load_into_duckdb(
                DEV_DIR / "dev_04.csv",
                ROOT_DIR / "mappings" / "dev_04_mapping.json",
                tmp_db,
            )
            # Also inject synthetic ambiguous-date edge cases under separate _source_file keys
            con = duckdb.connect(str(tmp_db))
            edge_rows = [
                ("no_ev.csv", 2, "Alice One", "9000000001", "a1@example.com", "Pune", "04/05/2025"),
                ("conflict.csv", 2, "Carol Three", "9000000003", "c3@example.com", "Delhi", "13/05/2025"),
                ("conflict.csv", 3, "Dan Four", "9000000004", "d4@example.com", "Delhi", "05/20/2025"),
                ("conflict.csv", 4, "Eve Five", "9000000005", "e5@example.com", "Delhi", "04/06/2025"),
                ("mdy_only.csv", 2, "Frank Six", "9000000006", "f6@example.com", "Mumbai", "05/20/2025"),
                ("mdy_only.csv", 3, "Grace Seven", "9000000007", "g7@example.com", "Mumbai", "04/06/2025"),
                ("fallback.csv", 2, "Henry Eight", "9000000008", "h8@example.com", "Kochi", "25/06/2025"),
                ("fallback.csv", 3, "Ivy Nine", "9000000009", "i9@example.com", "Kochi", "04-05-2025"),
                ("fallback.csv", 4, "Kate Eleven", "9000000011", "k11@example.com", "Kochi", "31-02-2025"),
            ]
            con.executemany("INSERT INTO mapped_customers VALUES (?, ?, ?, ?, ?, ?, ?)", edge_rows)
            con.close()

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
            self.assertEqual(proc.returncode, 0, proc.stdout + "\n" + proc.stderr)

            con = duckdb.connect(str(tmp_db), read_only=True)
            try:
                summary04 = con.execute(
                    "SELECT rows_in, accepted, rejected, duplicates, is_balanced FROM import_run_summary WHERE _source_file = 'dev_04.csv'"
                ).fetchone()
                self.assertEqual(
                    summary04,
                    (
                        ans04["counts"]["rows_in"],
                        ans04["counts"]["accepted"],
                        ans04["counts"]["rejected"],
                        ans04["counts"]["duplicates"],
                        True,
                    ),
                )

                date_map = {
                    (r[0], r[1]): r[2:]
                    for r in con.execute(
                        "SELECT _source_file, joined_on_raw, joined_on, date_resolution, date_needs_review, date_review_reason FROM final_customers WHERE _source_file != 'dev_04.csv'"
                    ).fetchall()
                }
                self.assertEqual(
                    date_map[("no_ev.csv", "04/05/2025")],
                    (None, "ambiguous_needs_review", True, "no_column_evidence_for_dmy_or_mdy"),
                )
                self.assertEqual(
                    date_map[("conflict.csv", "04/06/2025")],
                    (None, "ambiguous_needs_review", True, "conflicting_dmy_and_mdy_in_column"),
                )
                self.assertEqual(
                    date_map[("mdy_only.csv", "04/06/2025")],
                    ("2025-04-06", "inferred_mdy_from_separator", False, None),
                )
                self.assertEqual(
                    date_map[("fallback.csv", "04-05-2025")],
                    ("2025-05-04", "inferred_dmy_from_column", False, None),
                )
                self.assertEqual(
                    date_map[("fallback.csv", "31-02-2025")],
                    (None, "unparseable_needs_review", True, "unparseable_date"),
                )
            finally:
                con.close()

    def test_city_aliases_seed_normalization(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_db = Path(tmp) / "cities.duckdb"
            con = duckdb.connect(str(tmp_db))
            con.execute(
                "CREATE TABLE mapped_customers (_source_file VARCHAR, _source_row INTEGER, full_name VARCHAR, phone VARCHAR, email VARCHAR, city VARCHAR, joined_on VARCHAR)"
            )
            sample_rows = [
                ("alias.csv", 2, "User One", "9000000001", "u1@example.com", "Bangalore", "2025-01-10"),
                ("alias.csv", 3, "User Two", "9000000002", "u2@example.com", "  BLR ", "2025-01-11"),
                ("alias.csv", 4, "User Three", "9000000003", "u3@example.com", "Bombay", "2025-01-12"),
                ("alias.csv", 5, "User Four", "9000000004", "u4@example.com", "Madras", "2025-01-13"),
                ("alias.csv", 6, "User Five", "9000000005", "u5@example.com", "Calcutta", "2025-01-14"),
                ("alias.csv", 7, "User Six", "9000000006", "u6@example.com", "New Delhi", "2025-01-15"),
                ("alias.csv", 8, "User Seven", "9000000007", "u7@example.com", "Mysore", "2025-01-16"),
                ("alias.csv", 9, "User Eight", "9000000008", "u8@example.com", "Vizag", "2025-01-17"),
                ("alias.csv", 10, "User Nine", "9000000009", "u9@example.com", "Cochin", "2025-01-18"),
                ("alias.csv", 11, "User Ten", "9000000010", "u10@example.com", "Shimla", "2025-01-19"),
            ]
            con.executemany("INSERT INTO mapped_customers VALUES (?, ?, ?, ?, ?, ?, ?)", sample_rows)
            con.close()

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
                env=env, capture_output=True, text=True, cwd=str(ROOT_DIR),
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + "\n" + proc.stderr)

            con = duckdb.connect(str(tmp_db), read_only=True)
            try:
                got = dict(con.execute("SELECT full_name, city FROM final_customers").fetchall())
                self.assertEqual(got["User One"], "Bengaluru")
                self.assertEqual(got["User Two"], "Bengaluru")
                self.assertEqual(got["User Three"], "Mumbai")
                self.assertEqual(got["User Four"], "Chennai")
                self.assertEqual(got["User Five"], "Kolkata")
                self.assertEqual(got["User Six"], "Delhi")
                self.assertEqual(got["User Seven"], "Mysuru")
                self.assertEqual(got["User Eight"], "Visakhapatnam")
                self.assertEqual(got["User Nine"], "Kochi")
                self.assertEqual(got["User Ten"], "Shimla")
            finally:
                con.close()

    def test_bad_emails_and_non_6_9_phones_treated_as_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_db = Path(tmp) / "contacts.duckdb"
            con = duckdb.connect(str(tmp_db))
            con.execute(
                "CREATE TABLE mapped_customers (_source_file VARCHAR, _source_row INTEGER, full_name VARCHAR, phone VARCHAR, email VARCHAR, city VARCHAR, joined_on VARCHAR)"
            )
            sample_rows = [
                # Both bad -> rejected (missing_contact)
                ("bad.csv", 2, "Bad Both One", "5551234567", "not-an-email", "Pune", "2025-01-10"),
                ("bad.csv", 3, "Bad Both Two", "+91 40001 23456", "user@", "Pune", "2025-01-11"),
                ("bad.csv", 4, "Bad Both Three", "01234567890", "a..b@example.com", "Pune", "2025-01-12"),
                ("bad.csv", 5, "Bad Both Four", "30012-34567", "foo@bar", "Pune", "2025-01-13"),
                # Valid phone + bad email -> accepted with email NULL
                ("bad.csv", 6, "Good Phone Bad Email", "+91 98765 43210", "@example.com", "Mumbai", "2025-01-14"),
                # Bad phone (starts with 5) + valid email -> accepted with phone NULL
                ("bad.csv", 7, "Bad Phone Good Email", "5999999999", "valid.user@example.com", "Delhi", "2025-01-15"),
            ]
            con.executemany("INSERT INTO mapped_customers VALUES (?, ?, ?, ?, ?, ?, ?)", sample_rows)
            con.close()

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
                env=env, capture_output=True, text=True, cwd=str(ROOT_DIR),
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + "\n" + proc.stderr)

            con = duckdb.connect(str(tmp_db), read_only=True)
            try:
                rej = con.execute("SELECT full_name_raw, reject_reason FROM rejected_customers ORDER BY _source_row").fetchall()
                self.assertEqual(len(rej), 4)
                self.assertTrue(all(reason == "missing_contact" for _, reason in rej))

                acc = {
                    r[0]: r[1:]
                    for r in con.execute("SELECT full_name, phone, email FROM final_customers").fetchall()
                }
                self.assertEqual(acc["Good Phone Bad Email"], ("9876543210", None))
                self.assertEqual(acc["Bad Phone Good Email"], (None, "valid.user@example.com"))
            finally:
                con.close()


class TestStreamlitAppSmoke(unittest.TestCase):
    def test_app_renders_without_api_key(self) -> None:
        from streamlit.testing.v1 import AppTest

        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("GEMINI_API_KEY", None)
            os.environ.pop("GOOGLE_API_KEY", None)
            at = AppTest.from_file(str(ROOT_DIR / "app.py")).run(timeout=20)
            self.assertFalse(at.exception, f"AppTest exception: {at.exception}")
            self.assertTrue(any("Messy Customer File Importer" in t.value for t in at.title))

    def test_concurrent_runs_use_isolated_temp_workspaces(self) -> None:
        from concurrent.futures import ThreadPoolExecutor

        ans02 = json.loads((DEV_DIR / "answers" / "dev_02.json").read_text(encoding="utf-8"))
        ans04 = json.loads((DEV_DIR / "answers" / "dev_04.json").read_text(encoding="utf-8"))
        bytes02 = (DEV_DIR / "dev_02.csv").read_bytes()
        bytes04 = (DEV_DIR / "dev_04.csv").read_bytes()

        shared_db = ROOT_DIR / "data" / "importer.duckdb"
        shared_target = DBT_DIR / "target"
        shared_logs = DBT_DIR / "logs"
        db_mtime_before = shared_db.stat().st_mtime_ns if shared_db.exists() else None
        target_mtime_before = shared_target.stat().st_mtime_ns if shared_target.exists() else None
        logs_mtime_before = shared_logs.stat().st_mtime_ns if shared_logs.exists() else None

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(
                app.run_cleaning_pipeline,
                bytes02, "dev_02.csv", None, ans02["header_row_index"], ans02["column_mapping"],
            )
            f2 = pool.submit(
                app.run_cleaning_pipeline,
                bytes04, "dev_04.csv", None, ans04["header_row_index"], ans04["column_mapping"],
            )
            res02 = f1.result()
            res04 = f2.result()

        self.assertEqual(set(res02["clean_df"]["_source_file"].unique()), {"dev_02.csv"})
        self.assertEqual(set(res04["clean_df"]["_source_file"].unique()), {"dev_04.csv"})
        self.assertEqual(int(res02["summary_df"].iloc[0]["rows_in"]), ans02["counts"]["rows_in"])
        self.assertEqual(int(res04["summary_df"].iloc[0]["rows_in"]), ans04["counts"]["rows_in"])
        # Shared paths must not be touched by app runs
        self.assertEqual(shared_db.stat().st_mtime_ns if shared_db.exists() else None, db_mtime_before)
        self.assertEqual(shared_target.stat().st_mtime_ns if shared_target.exists() else None, target_mtime_before)
        self.assertEqual(shared_logs.stat().st_mtime_ns if shared_logs.exists() else None, logs_mtime_before)

    def test_hosted_app_privacy_text(self) -> None:
        from streamlit.testing.v1 import AppTest

        app_source = (ROOT_DIR / "app.py").read_text(encoding="utf-8")
        self.assertNotIn("stay on your computer", app_source.lower())

        at = AppTest.from_file(str(ROOT_DIR / "app.py")).run(timeout=20)
        self.assertFalse(at.exception)
        captions_text = " ".join(c.value for c in at.caption).lower()
        self.assertNotIn("stay on your computer", captions_text)
        self.assertIn("isolated", captions_text)
        self.assertIn("streamlit community cloud", captions_text)
        self.assertIn("masked", captions_text)

    def test_try_sample_file_button(self) -> None:
        from streamlit.testing.v1 import AppTest

        with mock.patch.object(app.cm, "map_with_gemini", side_effect=AssertionError("Gemini must not be called for Demo Client sample")):
            at = AppTest.from_file(str(ROOT_DIR / "app.py")).run(timeout=20)
            self.assertFalse(at.exception)
            sample_btn = next(b for b in at.button if b.label == "Try a sample file")
            at = sample_btn.click().run(timeout=20)
            self.assertFalse(at.exception, f"AppTest exception after clicking sample: {at.exception}")
            self.assertTrue(any("dev_04.csv" in i.value for i in at.info))
            self.assertTrue(any("Gemini was NOT called" in s.value for s in at.success))
            # 5 non-blank columns should each have a selectbox
            mapped_boxes = [sb for sb in at.selectbox if sb.label.startswith("Map ")]
            self.assertEqual(len(mapped_boxes), 5)


if __name__ == "__main__":
    unittest.main()
