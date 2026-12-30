with staged as (
    select
        *,
        sum(case when date_evidence = 'dmy' then 1 else 0 end)
            over (partition by _source_file, date_sep) as sep_dmy_votes,
        sum(case when date_evidence = 'mdy' then 1 else 0 end)
            over (partition by _source_file, date_sep) as sep_mdy_votes,
        sum(case when date_evidence = 'dmy' then 1 else 0 end)
            over (partition by _source_file) as file_dmy_votes,
        sum(case when date_evidence = 'mdy' then 1 else 0 end)
            over (partition by _source_file) as file_mdy_votes
    from {{ ref('stg_customers') }}
),

dates_resolved as (
    select
        *,
        case
            when date_kind = 'missing' then null
            when date_kind = 'iso_ymd' then try_strptime(joined_on_text, '%Y-%m-%d')
            when date_kind = 'ymd_slash' then try_strptime(joined_on_text, '%Y/%m/%d')
            when date_kind = 'dmy_mon' then coalesce(
                try_strptime(joined_on_text, '%d %b %Y'),
                try_strptime(joined_on_text, '%d %B %Y')
            )
            when date_kind in ('numeric_slash', 'numeric_dash') and date_evidence in ('dmy', 'symmetric') then
                case
                    when date_sep = '/' then try_strptime(joined_on_text, '%d/%m/%Y')
                    else try_strptime(joined_on_text, '%d-%m-%Y')
                end
            when date_kind in ('numeric_slash', 'numeric_dash') and date_evidence = 'mdy' then
                case
                    when date_sep = '/' then try_strptime(joined_on_text, '%m/%d/%Y')
                    else try_strptime(joined_on_text, '%m-%d-%Y')
                end
            when date_kind in ('numeric_slash', 'numeric_dash') and date_evidence = 'ambiguous' then
                case
                    -- First check unambiguous evidence from other rows using the same separator
                    when sep_dmy_votes > 0 and sep_mdy_votes = 0 then
                        case when date_sep = '/' then try_strptime(joined_on_text, '%d/%m/%Y')
                             else try_strptime(joined_on_text, '%d-%m-%Y') end
                    when sep_mdy_votes > 0 and sep_dmy_votes = 0 then
                        case when date_sep = '/' then try_strptime(joined_on_text, '%m/%d/%Y')
                             else try_strptime(joined_on_text, '%m-%d-%Y') end
                    when sep_dmy_votes > 0 and sep_mdy_votes > 0 then null
                    -- Otherwise fall back to unambiguous evidence across the whole column
                    when file_dmy_votes > 0 and file_mdy_votes = 0 then
                        case when date_sep = '/' then try_strptime(joined_on_text, '%d/%m/%Y')
                             else try_strptime(joined_on_text, '%d-%m-%Y') end
                    when file_mdy_votes > 0 and file_dmy_votes = 0 then
                        case when date_sep = '/' then try_strptime(joined_on_text, '%m/%d/%Y')
                             else try_strptime(joined_on_text, '%m-%d-%Y') end
                    else null
                end
            else null
        end as parsed_date,

        case
            when date_kind = 'missing' then 'missing'
            when date_kind in ('iso_ymd', 'ymd_slash', 'dmy_mon') then 'unambiguous'
            when date_kind in ('numeric_slash', 'numeric_dash') and date_evidence in ('dmy', 'mdy', 'symmetric') then 'unambiguous_' || date_evidence
            when date_kind in ('numeric_slash', 'numeric_dash') and date_evidence = 'ambiguous' then
                case
                    when sep_dmy_votes > 0 and sep_mdy_votes = 0 then 'inferred_dmy_from_separator'
                    when sep_mdy_votes > 0 and sep_dmy_votes = 0 then 'inferred_mdy_from_separator'
                    when sep_dmy_votes > 0 and sep_mdy_votes > 0 then 'ambiguous_needs_review'
                    when file_dmy_votes > 0 and file_mdy_votes = 0 then 'inferred_dmy_from_column'
                    when file_mdy_votes > 0 and file_dmy_votes = 0 then 'inferred_mdy_from_column'
                    else 'ambiguous_needs_review'
                end
            else 'unparseable_needs_review'
        end as date_resolution_raw,

        case
            when date_kind in ('numeric_slash', 'numeric_dash') and date_evidence = 'ambiguous' then
                case
                    when sep_dmy_votes > 0 and sep_mdy_votes > 0 then 'conflicting_dmy_and_mdy_in_column'
                    when sep_dmy_votes = 0 and sep_mdy_votes = 0 and file_dmy_votes > 0 and file_mdy_votes > 0
                        then 'conflicting_dmy_and_mdy_in_column'
                    when sep_dmy_votes = 0 and sep_mdy_votes = 0 and file_dmy_votes = 0 and file_mdy_votes = 0
                        then 'no_column_evidence_for_dmy_or_mdy'
                    else null
                end
            when date_kind in ('unparseable') then 'unparseable_date'
            when date_kind in ('numeric_slash', 'numeric_dash') and date_evidence = 'invalid_parts' then 'unparseable_date'
            else null
        end as date_review_reason_raw
    from staged
),

dates_finalized as (
    select
        *,
        case
            when parsed_date is not null then strftime(parsed_date, '%Y-%m-%d')
            else null
        end as joined_on,
        case
            when date_kind = 'missing' then 'missing'
            when date_resolution_raw = 'ambiguous_needs_review' then 'ambiguous_needs_review'
            when parsed_date is null then 'unparseable_needs_review'
            else date_resolution_raw
        end as date_resolution,
        case
            when date_kind = 'missing' then false
            when parsed_date is null then true
            else false
        end as date_needs_review,
        case
            when date_kind = 'missing' then null
            when date_resolution_raw = 'ambiguous_needs_review' then date_review_reason_raw
            when parsed_date is null then coalesce(date_review_reason_raw, 'unparseable_date')
            else null
        end as date_review_reason
    from dates_resolved
),

validated as (
    select
        *,
        case
            when full_name is null and phone is null and email is null then 'missing_name_and_contact'
            when full_name is null then 'missing_name'
            when phone is null and email is null then 'missing_contact'
            else null
        end as reject_reason,
        (full_name is not null and (phone is not null or email is not null)) as is_valid
    from dates_finalized
),

-- Pass 1: flag duplicate non-null emails among valid rows
dup_email_pass as (
    select
        row_key,
        _source_file,
        _source_row,
        full_name,
        phone,
        email,
        case
            when email is not null then
                row_number() over (partition by _source_file, email order by _source_row)
            else 1
        end as email_rn,
        case
            when email is not null then
                first_value(_source_row) over (
                    partition by _source_file, email
                    order by _source_row
                    rows between unbounded preceding and unbounded following
                )
            else null
        end as email_dup_of
    from validated
    where is_valid
),

-- Pass 2: among rows surviving Pass 1, flag duplicate non-null (phone, lower(full_name))
dup_phone_pass as (
    select
        row_key,
        case
            when phone is not null then
                row_number() over (partition by _source_file, phone, lower(full_name) order by _source_row)
            else 1
        end as phone_name_rn,
        case
            when phone is not null then
                first_value(_source_row) over (
                    partition by _source_file, phone, lower(full_name)
                    order by _source_row
                    rows between unbounded preceding and unbounded following
                )
            else null
        end as phone_name_dup_of
    from dup_email_pass
    where email_rn = 1
)

select
    v._source_file,
    v._source_row,
    v.row_key,
    v.full_name,
    v.phone,
    v.email,
    v.city,
    v.joined_on,
    v.full_name_raw,
    v.phone_raw,
    v.email_raw,
    v.city_raw,
    v.joined_on_raw,
    v.date_resolution,
    v.date_needs_review,
    v.date_review_reason,
    v.is_valid,
    v.reject_reason,
    case
        when not v.is_valid then 'rejected'
        when coalesce(e.email_rn, 1) > 1 then 'duplicate'
        when coalesce(p.phone_name_rn, 1) > 1 then 'duplicate'
        else 'accepted'
    end as row_status,
    case
        when coalesce(e.email_rn, 1) > 1 then 'same_email'
        when coalesce(p.phone_name_rn, 1) > 1 then 'same_phone_and_name'
        else null
    end as duplicate_reason,
    case
        when coalesce(e.email_rn, 1) > 1 then e.email_dup_of
        when coalesce(p.phone_name_rn, 1) > 1 then p.phone_name_dup_of
        else null
    end as duplicate_of_source_row
from validated v
left join dup_email_pass e on v.row_key = e.row_key
left join dup_phone_pass p on v.row_key = p.row_key
order by v._source_file, v._source_row
