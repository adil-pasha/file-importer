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
                then substr(phone_digits_raw, 3)
            when length(phone_digits_raw) = 11 and starts_with(phone_digits_raw, '0')
                then substr(phone_digits_raw, 2)
            when length(phone_digits_raw) = 10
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
    *,
    case
        when date_kind in ('numeric_slash', 'numeric_dash') then
            case
                when date_part1 > 12 and date_part2 between 1 and 12
                    and (
                        case
                            when date_sep = '/' then try_strptime(joined_on_text, '%d/%m/%Y')
                            else try_strptime(joined_on_text, '%d-%m-%Y')
                        end
                    ) is not null
                    then 'dmy'
                when date_part2 > 12 and date_part1 between 1 and 12
                    and (
                        case
                            when date_sep = '/' then try_strptime(joined_on_text, '%m/%d/%Y')
                            else try_strptime(joined_on_text, '%m-%d-%Y')
                        end
                    ) is not null
                    then 'mdy'
                when date_part1 = date_part2 and date_part1 between 1 and 12 then 'symmetric'
                when date_part1 between 1 and 12 and date_part2 between 1 and 12 and date_part1 != date_part2 then 'ambiguous'
                else 'invalid_parts'
            end
        else null
    end as date_evidence
from date_classified
