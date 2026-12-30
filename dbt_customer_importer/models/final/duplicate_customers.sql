select
    _source_file,
    _source_row,
    row_key,
    full_name,
    phone,
    email,
    city,
    joined_on,
    joined_on_raw,
    duplicate_reason,
    duplicate_of_source_row
from {{ ref('clean_customers') }}
where row_status = 'duplicate'
order by _source_file, _source_row
