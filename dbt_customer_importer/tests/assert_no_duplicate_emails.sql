-- AGENTS.md rule: no duplicate non-null emails within the same source file in final_customers.
select
    _source_file,
    email,
    count(*) as cnt
from {{ ref('final_customers') }}
where email is not null
group by _source_file, email
having count(*) > 1
