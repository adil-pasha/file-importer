select
    _source_file,
    count(*) as rows_in,
    sum(case when row_status = 'accepted' then 1 else 0 end) as accepted,
    sum(case when row_status = 'rejected' then 1 else 0 end) as rejected,
    sum(case when row_status = 'duplicate' then 1 else 0 end) as duplicates,
    count(*) = (
        sum(case when row_status = 'accepted' then 1 else 0 end)
        + sum(case when row_status = 'rejected' then 1 else 0 end)
        + sum(case when row_status = 'duplicate' then 1 else 0 end)
    ) as is_balanced,
    sum(case when row_status = 'accepted' and date_needs_review then 1 else 0 end) as dates_needing_review
from {{ ref('clean_customers') }}
group by _source_file
order by _source_file
