-- AGENTS.md rule: non-null dates must be stored as YYYY-MM-DD.
select *
from {{ ref('final_customers') }}
where joined_on is not null
  and not regexp_matches(joined_on, '^\d{4}-\d{2}-\d{2}$')
