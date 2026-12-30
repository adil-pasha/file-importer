select
    _source_file,
    _source_row,
    row_key,
    full_name_raw,
    phone_raw,
    email_raw,
    city_raw,
    joined_on_raw,
    reject_reason
from {{ ref('clean_customers') }}
where row_status = 'rejected'
order by _source_file, _source_row
