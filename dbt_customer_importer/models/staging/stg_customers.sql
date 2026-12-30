with source_rows as (
    select
        _source_file,
        _source_row,
        _source_file || ':' || cast(_source_row as varchar) as row_key,
        full_name as full_name_raw,
        phone as phone_raw,
        email as email_raw,
        city as city_raw,
        joined_on as joined_on_raw
    from {{ source('raw_import', 'mapped_customers') }}
),

trimmed as (
    select
        _source_file,
        _source_row,
        row_key,
        full_name_raw,
        phone_raw,
        email_raw,
        city_raw,
        joined_on_raw,
        nullif(regexp_replace(trim(coalesce(full_name_raw, '')), '\s+', ' ', 'g'), '') as full_name_t,
        nullif(trim(coalesce(phone_raw, '')), '') as phone_t,
        nullif(regexp_replace(trim(coalesce(email_raw, '')), '\s+', '', 'g'), '') as email_t,
        nullif(regexp_replace(trim(coalesce(city_raw, '')), '\s+', ' ', 'g'), '') as city_t,
        nullif(regexp_replace(trim(coalesce(joined_on_raw, '')), '\s+', ' ', 'g'), '') as joined_on_t
    from source_rows
),

placeholders_cleaned as (
    select
        _source_file,
        _source_row,
        row_key,
        full_name_raw,
        phone_raw,
        email_raw,
        city_raw,
        joined_on_raw,

        case
            when full_name_t is null
                or lower(full_name_t) in ('n/a', 'na', 'null', 'none', '-', '--', 'nil', 'tbd', 'nan')
                then null
            else full_name_t
        end as full_name,

        case
            when phone_t is null
                or lower(phone_t) in ('n/a', 'na', 'null', 'none', '-', '--', 'nil', 'tbd', 'nan')
                then null
            when regexp_matches(phone_t, '^\d+\.0+$')
                then split_part(phone_t, '.', 1)
            else regexp_replace(phone_t, '\D', '', 'g')
        end as phone_digits_raw,

        case
            when email_t is null
                or lower(email_t) in ('n/a', 'na', 'null', 'none', '-', '--', 'nil', 'tbd', 'nan')
                then null
            when not regexp_matches(lower(email_t), '^[a-z0-9._%+\-]+@[a-z0-9.\-]+\.[a-z]{2,}$')
                then null
            when contains(email_t, '..')
                or starts_with(split_part(lower(email_t), '@', 1), '.')
                or ends_with(split_part(lower(email_t), '@', 1), '.')
                or starts_with(split_part(lower(email_t), '@', 2), '.')
                or starts_with(split_part(lower(email_t), '@', 2), '-')
                or ends_with(split_part(lower(email_t), '@', 2), '-')
                or contains(split_part(lower(email_t), '@', 2), '.-')
                or contains(split_part(lower(email_t), '@', 2), '-.')
                then null
            else lower(email_t)
        end as email,

        case
            when city_t is null
                or lower(city_t) in ('n/a', 'na', 'null', 'none', '-', '--', 'nil', 'tbd', 'nan')
                then null
            else city_t
        end as city,

        case
            when joined_on_t is null
                or lower(joined_on_t) in ('n/a', 'na', 'null', 'none', '-', '--', 'nil', 'tbd', 'nan')
                then null
            else joined_on_t
        end as joined_on_text
    from trimmed
),

date_classified as (
    select
        _source_file,
        _source_row,
        row_key,
        full_name_raw,
        phone_raw,
        email_raw,
        city_raw,
        joined_on_raw,
        full_name,
        case
            when phone_digits_raw is null then null
            when length(phone_digits_raw) = 12 and starts_with(phone_digits_raw, '91')
                then case when regexp_matches(substr(phone_digits_raw, 3), '^[6-9]\d{9}$') then substr(phone_digits_raw, 3) else null end
            when length(phone_digits_raw) = 11 and starts_with(phone_digits_raw, '0')
                then case when regexp_matches(substr(phone_digits_raw, 2), '^[6-9]\d{9}$') then substr(phone_digits_raw, 2) else null end
            when regexp_matches(phone_digits_raw, '^[6-9]\d{9}$')
                then phone_digits_raw
            else null
        end as phone,
        email,
        city,
        joined_on_text,

        case
            when joined_on_text is null then 'missing'
            when regexp_matches(joined_on_text, '^\d{4}-\d{1,2}-\d{1,2}$') then 'iso_ymd'
            when regexp_matches(joined_on_text, '^\d{4}/\d{1,2}/\d{1,2}$') then 'ymd_slash'
            when regexp_matches(joined_on_text, '^\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4}$') then 'dmy_mon'
            when regexp_matches(joined_on_text, '^\d{1,2}/\d{1,2}/\d{4}$') then 'numeric_slash'
            when regexp_matches(joined_on_text, '^\d{1,2}-\d{1,2}-\d{4}$') then 'numeric_dash'
            else 'unparseable'
        end as date_kind,

        case
            when joined_on_text is not null and regexp_matches(joined_on_text, '^\d{1,2}/\d{1,2}/\d{4}$') then '/'
            when joined_on_text is not null and regexp_matches(joined_on_text, '^\d{1,2}-\d{1,2}-\d{4}$') then '-'
            else null
        end as date_sep,

        case
            when joined_on_text is not null and regexp_matches(joined_on_text, '^\d{1,2}/\d{1,2}/\d{4}$')
                then try_cast(split_part(joined_on_text, '/', 1) as integer)
            when joined_on_text is not null and regexp_matches(joined_on_text, '^\d{1,2}-\d{1,2}-\d{4}$')
                then try_cast(split_part(joined_on_text, '-', 1) as integer)
            else null
        end as date_part1,

        case
            when joined_on_text is not null and regexp_matches(joined_on_text, '^\d{1,2}/\d{1,2}/\d{4}$')
                then try_cast(split_part(joined_on_text, '/', 2) as integer)
            when joined_on_text is not null and regexp_matches(joined_on_text, '^\d{1,2}-\d{1,2}-\d{4}$')
                then try_cast(split_part(joined_on_text, '-', 2) as integer)
            else null
        end as date_part2
    from placeholders_cleaned
)

select
    dc._source_file,
    dc._source_row,
    dc.row_key,
    dc.full_name_raw,
    dc.phone_raw,
    dc.email_raw,
    dc.city_raw,
    dc.joined_on_raw,
    dc.full_name,
    dc.phone,
    dc.email,
    coalesce(ca.canonical_city, dc.city) as city,
    dc.joined_on_text,
    dc.date_kind,
    dc.date_sep,
    dc.date_part1,
    dc.date_part2,
    case
        when dc.date_kind in ('numeric_slash', 'numeric_dash') then
            case
                when dc.date_part1 > 12 and dc.date_part2 between 1 and 12
                    and (
                        case
                            when dc.date_sep = '/' then try_strptime(dc.joined_on_text, '%d/%m/%Y')
                            else try_strptime(dc.joined_on_text, '%d-%m-%Y')
                        end
                    ) is not null
                    then 'dmy'
                when dc.date_part2 > 12 and dc.date_part1 between 1 and 12
                    and (
                        case
                            when dc.date_sep = '/' then try_strptime(dc.joined_on_text, '%m/%d/%Y')
                            else try_strptime(dc.joined_on_text, '%m-%d-%Y')
                        end
                    ) is not null
                    then 'mdy'
                when dc.date_part1 = dc.date_part2 and dc.date_part1 between 1 and 12 then 'symmetric'
                when dc.date_part1 between 1 and 12 and dc.date_part2 between 1 and 12 and dc.date_part1 != dc.date_part2 then 'ambiguous'
                else 'invalid_parts'
            end
        else null
    end as date_evidence
from date_classified dc
left join {{ ref('city_aliases') }} ca
    on lower(dc.city) = ca.alias
