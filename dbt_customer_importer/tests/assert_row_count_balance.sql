-- Fails if rows_in != accepted + rejected + duplicates (either per file or across final tables).
with per_file_check as (
    select
        _source_file,
        rows_in,
        accepted + rejected + duplicates as accounted_for
    from {{ ref('import_run_summary') }}
    where rows_in != accepted + rejected + duplicates
),

table_totals_check as (
    select
        (select count(*) from {{ ref('stg_customers') }}) as stg_count,
        (select count(*) from {{ ref('final_customers') }}) as final_count,
        (select count(*) from {{ ref('rejected_customers') }}) as rejected_count,
        (select count(*) from {{ ref('duplicate_customers') }}) as duplicate_count
)

select
    _source_file as issue_scope,
    rows_in as expected_count,
    accounted_for as actual_count
from per_file_check

union all

select
    'GLOBAL_TABLES' as issue_scope,
    stg_count as expected_count,
    final_count + rejected_count + duplicate_count as actual_count
from table_totals_check
where stg_count != final_count + rejected_count + duplicate_count
