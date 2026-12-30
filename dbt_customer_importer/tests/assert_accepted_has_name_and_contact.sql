-- AGENTS.md rule: every accepted row needs a name and either a phone or an email.
select *
from {{ ref('final_customers') }}
where full_name is null
   or (phone is null and email is null)
