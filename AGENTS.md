Project: messy customer file importer.
Stack: Python, pandas, openpyxl, DuckDB, dbt-duckdb, Streamlit, Gemini API.
No Docker. No Supabase. Must run on a low-spec laptop.
Fields: full_name, phone, email, city, joined_on.
Rules: each row needs a name and a phone or email. Dates stored as YYYY-MM-DD.
Duplicate = same email, or same phone and same name.
Rows in = accepted + rejected + duplicates, or the run fails.
Send Gemini only headers and masked sample values. Use fake data only.
Never commit .env. Build only the stage I ask for.
After each stage, explain the code in simple words and tell me how to test it.