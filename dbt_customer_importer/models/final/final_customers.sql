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
    date_resolution,
    date_needs_review,
    date_review_reason
from {{ ref('clean_customers') }}
where row_status = 'accepted'
order by _source_file, _source_row
