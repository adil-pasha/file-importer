"""Generate 30 messy fake customer files (CSV & Excel) with matching answer JSONs.

Creates:
- data/dev/: 20 input files (10 CSV, 10 XLSX) + data/dev/answers/*.json
- data/holdout/: 10 input files (5 CSV, 5 XLSX) + data/holdout/answers/*.json
- data/manifest.json: summary index of all 30 files

Uses only Python stdlib + openpyxl, with a fixed random seed for reproducibility.
All data is 100% fake/synthetic.
"""

from __future__ import annotations

import argparse
import csv
import json
import random
import re
import shutil
import zlib
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from openpyxl import Workbook

DEFAULT_SEED = 42
FIXED_TIMESTAMP = datetime(2026, 1, 1, 0, 0, 0)
BASE_EXPORT_DATE = date(2026, 12, 15)

FIELDS = ("full_name", "phone", "email", "city", "joined_on")

MISSING_TOKENS_LOWER = {"", "n/a", "na", "null", "none", "-", "--", "nil", "tbd", "nan"}
PLACEHOLDER_CHOICES = ("", "   ", "N/A", "na", "null", "-", "None")
INVALID_DATE_CHOICES = ("", "   ", "N/A", "TBD", "-", "not a date")
INVALID_EMAIL_CHOICES = (
    "not-an-email",
    "user@",
    "@example.com",
    "foo@bar",
    "a..b@example.com",
    "user@.com",
)
INVALID_PHONE_CHOICES = (
    "5551234567",
    "1234567890",
    "04009876543",
    "+91 50001 23456",
    "30012-34567",
)
EMAIL_VALID_RE = re.compile(r"^[a-z0-9._%+\-]+@[a-z0-9.\-]+\.[a-z]{2,}$")
PHONE_VALID_RE = re.compile(r"^[6-9]\d{9}$")

# ---------------------------------------------------------------------------
# Fake synthetic data pools (no real customer data)
# ---------------------------------------------------------------------------

FIRST_NAMES = [
    "Aarav", "Ananya", "Arjun", "Bhavna", "Chaitanya", "Deepak", "Divya",
    "Esha", "Farhan", "Gauri", "Harish", "Ishita", "Jatin", "Kavya",
    "Karthik", "Lakshmi", "Manish", "Meera", "Nikhil", "Nisha", "Omkar",
    "Pooja", "Pranav", "Priya", "Rahul", "Rhea", "Rohan", "Sakshi",
    "Sameer", "Shruti", "Siddharth", "Sneha", "Suresh", "Tanvi", "Varun",
    "Vidya", "Vikram", "Yash", "Zoya", "Kiran", "Madhav", "Neha",
    "Ramesh", "Swathi", "Tejas", "Uma", "Vamsi", "Rekha",
]

LAST_NAMES = [
    "Sharma", "Verma", "Reddy", "Nair", "Iyer", "Patel", "Rao", "Gupta",
    "Singh", "Menon", "Joshi", "Kulkarni", "Desai", "Bhat", "Das", "Bose",
    "Choudhary", "Mehta", "Kapoor", "Naidu", "Pillai", "Shetty", "Mishra",
    "Pandey", "Banerjee", "Saxena", "Tiwari", "Prasad", "Murthy", "Gowda",
]

CITIES = [
    "Mumbai", "Delhi", "Bengaluru", "Hyderabad", "Chennai", "Pune",
    "Kolkata", "Ahmedabad", "Jaipur", "Lucknow", "Kochi", "Indore",
    "Visakhapatnam", "Vijayawada", "Nagpur", "Coimbatore", "Surat", "Bhopal",
    "Chandigarh", "Mysuru",
]

CITY_RAW_ALIASES: dict[str, list[str]] = {
    "Bengaluru": ["Bangalore", "BLR", "Bengalore", "Banglore"],
    "Mumbai": ["Bombay", "BOM", "Mumbai City"],
    "Chennai": ["Madras", "MAA"],
    "Kolkata": ["Calcutta", "CCU"],
    "Delhi": ["New Delhi", "Delhi NCR", "NCR"],
    "Mysuru": ["Mysore"],
    "Visakhapatnam": ["Vizag"],
    "Kochi": ["Cochin"],
    "Pune": ["Poona"],
    "Hyderabad": ["Hyd", "Secunderabad"],
    "Ahmedabad": ["Ahmd", "Amdavad"],
    "Coimbatore": ["CBE"],
}

FAKE_EMAIL_DOMAINS = ["example.com", "example.org", "example.net"]

PHONE_PREFIXES = ["900", "800", "700", "600"]

# ---------------------------------------------------------------------------
# Header synonym dictionaries (dev and holdout are intentionally disjoint)
# ---------------------------------------------------------------------------

DEV_HEADERS: dict[str, dict[str, list[str]]] = {
    "en": {
        "full_name": ["Customer Name", "Full Name", "Name", "Client Name", "Cust_Name"],
        "phone": ["Phone", "Mobile", "Contact No.", "Phone Number", "Mobile No"],
        "email": ["Email", "E-mail", "Email Address", "Mail ID", "Email_ID"],
        "city": ["City", "Town", "Location", "City/District", "Branch City"],
        "joined_on": ["Join Date", "Date Joined", "Joined On", "DOJ", "Signup Date"],
    },
    "hi": {
        "full_name": ["पूरा नाम", "ग्राहक का नाम", "नाम"],
        "phone": ["फ़ोन नंबर", "मोबाइल नंबर", "मोबाइल"],
        "email": ["ईमेल", "ईमेल पता", "ई-मेल"],
        "city": ["शहर", "नगर", "स्थान"],
        "joined_on": ["जुड़ने की तारीख", "पंजीकरण तिथि", "शामिल होने की तारीख"],
    },
    "te": {
        "full_name": ["పూర్తి పేరు", "కస్టమర్ పేరు", "పేరు"],
        "phone": ["ఫోన్ నంబర్", "మొబైల్ నంబర్", "మొబైల్"],
        "email": ["ఈమెయిల్", "ఈమెయిల్ చిరునామా", "ఇమెయిల్"],
        "city": ["నగరం", "పట్టణం", "ఊరు"],
        "joined_on": ["చేరిన తేదీ", "నమోదు తేదీ", "జాయిన్ తేదీ"],
    },
}

HOLDOUT_HEADERS: dict[str, dict[str, list[str]]] = {
    "en": {
        "full_name": ["Subscriber", "Account Holder", "Member Name", "Buyer"],
        "phone": ["Telephone", "Cell", "Primary Phone", "Contact Number", "Tel"],
        "email": ["Electronic Mail", "Contact Email", "Registered Email", "E-Mail ID"],
        "city": ["Metro", "Home City", "Place", "Region City"],
        "joined_on": ["Onboarded", "Enrollment Date", "Member Since", "Start Date"],
    },
    "hi": {
        "full_name": ["सदस्य का नाम", "खरीदार का नाम"],
        "phone": ["संपर्क नंबर", "दूरभाष"],
        "email": ["संपर्क ईमेल", "पंजीकृत ईमेल"],
        "city": ["जिला शहर", "निवास शहर"],
        "joined_on": ["सदस्यता तिथि", "शुरुआत की तारीख"],
    },
    "te": {
        "full_name": ["సభ్యుని పేరు", "వినియోగదారు పేరు"],
        "phone": ["సంప్రదింపు నంబర్", "టెలిఫోన్"],
        "email": ["సంప్రదింపు ఈమెయిల్", "నమోదిత ఈమెయిల్"],
        "city": ["నివాస నగరం", "ప్రాంతం"],
        "joined_on": ["సభ్యత్వ తేదీ", "ప్రారంభ తేదీ"],
    },
}

TITLE_TEMPLATES = [
    "Customer Export Report",
    "Monthly Customer Directory",
    "Regional Client Roster",
    "CRM Customer Dump",
    "Confidential - Internal Use Only",
    "Exported via Legacy Tracker",
]

DATE_FORMATS = [
    "iso",          # 2025-03-19
    "dmy_slash",    # 19/03/2025
    "dmy_dash",     # 19-03-2025
    "dmy_mon",      # 19 Mar 2025
    "ymd_slash",    # 2025/03/19
    "mdy_slash",    # 03/19/2025
]

EXCEL_DATE_NUMBER_FORMATS = [
    "yyyy-mm-dd",
    "dd/mm/yyyy",
    "dd-mmm-yy",
    "dd mmm yyyy",
]

PHONE_FORMATS = [
    "plain",        # 9000123456
    "plus91_space", # +91 90001 23456
    "plus91_dash",  # +91-9000123456
    "leading_zero", # 09000123456
    "cc_plain",     # 919000123456
    "hyphen",       # 90001-23456
    "parens",       # (900) 012-3456
    "float_str",    # 9000123456.0
    "excel_num",    # numeric int (in Excel) / plain str (in CSV)
]

SHEET_NAME_CHOICES = [
    "Customers",
    "Data",
    "Export_Q4",
    "Client_List",
    "Raw_Data",
    "Sheet1",
    "Members",
    "CRM_Export",
]


@dataclass(frozen=True)
class FileProfile:
    file_id: str
    split: str          # "dev" or "holdout"
    fmt: str            # "csv" or "xlsx"
    header_lang: str    # "en", "hi", "te", "mixed"
    num_base_rows: int
    title_rows: int
    blank_cols: int
    date_styles: tuple[str, ...]
    phone_styles: tuple[str, ...]
    num_exact_dupes: int
    num_email_dupes: int
    num_phone_name_dupes: int
    num_shared_phone_non_dupes: int
    num_missing_name: int
    num_missing_contact: int
    num_missing_both: int
    num_phone_only: int
    num_email_only: int
    num_missing_city: int
    num_missing_date: int
    encoding: str | None = None
    sheet_name: str | None = None
    decoy_sheet: str | None = None
    use_excel_native_dates: bool = False
    add_whitespace_noise: bool = True


# ---------------------------------------------------------------------------
# Normalization & rule helpers (matching AGENTS.md)
# ---------------------------------------------------------------------------

def is_missing_token(value: Any) -> bool:
    if value is None:
        return True
    text = str(value).strip().lower()
    return text in MISSING_TOKENS_LOWER


def normalize_name(value: Any) -> str | None:
    if is_missing_token(value):
        return None
    return re.sub(r"\s+", " ", str(value).strip())


def normalize_email(value: Any) -> str | None:
    if is_missing_token(value):
        return None
    text = re.sub(r"\s+", "", str(value).strip().lower())
    if not text or not EMAIL_VALID_RE.fullmatch(text):
        return None
    local, domain = text.split("@", 1)
    if (
        ".." in text
        or local.startswith(".")
        or local.endswith(".")
        or domain.startswith((".", "-"))
        or domain.endswith("-")
        or ".-" in domain
        or "-." in domain
    ):
        return None
    return text


def normalize_phone(value: Any) -> str | None:
    if is_missing_token(value):
        return None
    text = str(value).strip()
    if re.fullmatch(r"\d+\.0+", text):
        text = text.split(".", 1)[0]
    digits = re.sub(r"\D", "", text)
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    if not PHONE_VALID_RE.fullmatch(digits):
        return None
    return digits


def normalize_city(value: Any) -> str | None:
    if is_missing_token(value):
        return None
    return re.sub(r"\s+", " ", str(value).strip())


def format_date_value(d: date, style: str) -> str:
    if style == "iso":
        return d.strftime("%Y-%m-%d")
    if style == "dmy_slash":
        return d.strftime("%d/%m/%Y")
    if style == "dmy_dash":
        return d.strftime("%d-%m-%Y")
    if style == "dmy_mon":
        return d.strftime("%d %b %Y")
    if style == "ymd_slash":
        return d.strftime("%Y/%m/%d")
    if style == "mdy_slash":
        return d.strftime("%m/%d/%Y")
    raise ValueError(f"Unknown date style: {style}")


def format_phone_value(digits10: str, style: str, fmt: str) -> Any:
    if style == "plain":
        return digits10
    if style == "plus91_space":
        return f"+91 {digits10[:5]} {digits10[5:]}"
    if style == "plus91_dash":
        return f"+91-{digits10}"
    if style == "leading_zero":
        return f"0{digits10}"
    if style == "cc_plain":
        return f"91{digits10}"
    if style == "hyphen":
        return f"{digits10[:5]}-{digits10[5:]}"
    if style == "parens":
        return f"({digits10[:3]}) {digits10[3:6]}-{digits10[6:]}"
    if style == "float_str":
        return f"{digits10}.0"
    if style == "excel_num":
        return int(digits10) if fmt == "xlsx" else digits10
    raise ValueError(f"Unknown phone style: {style}")


def add_noise_to_text(text: str, rng: random.Random, allow_case: bool = True) -> str:
    out = text
    roll = rng.random()
    if roll < 0.25:
        out = f" {out} "
    elif roll < 0.40:
        out = out.replace(" ", "  ", 1)
    if allow_case and rng.random() < 0.15:
        out = out.upper() if rng.random() < 0.5 else out.lower()
    return out


# ---------------------------------------------------------------------------
# Profile definitions (20 dev + 10 holdout)
# ---------------------------------------------------------------------------

def build_profiles(rng: random.Random) -> list[FileProfile]:
    profiles: list[FileProfile] = []

    # 20 Dev files: 10 CSV (dev_01..10) + 10 XLSX (dev_11..20)
    # Language balance: 10 en, 4 hi, 4 te, 2 mixed
    dev_langs = [
        # CSV (10)
        "en", "en", "en", "en", "en", "hi", "hi", "te", "te", "mixed",
        # XLSX (10)
        "en", "en", "en", "en", "en", "hi", "hi", "te", "te", "mixed",
    ]
    for idx in range(20):
        fmt = "csv" if idx < 10 else "xlsx"
        file_id = f"dev_{idx + 1:02d}"
        lang = dev_langs[idx]
        title_rows = [0, 1, 2, 3, 4][idx % 5]
        blank_cols = [0, 1, 1, 2][idx % 4]
        if idx % 3 == 0:
            date_styles = tuple(rng.sample(["iso", "dmy_slash", "dmy_dash", "dmy_mon", "ymd_slash"], k=3))
        elif idx % 3 == 1:
            date_styles = ("dmy_slash", "mdy_slash", "dmy_mon")
        else:
            date_styles = (rng.choice(["iso", "dmy_slash", "dmy_dash", "dmy_mon"]),)

        phone_styles = tuple(rng.sample(PHONE_FORMATS, k=4))
        encoding = "utf-8-sig" if (fmt == "csv" and idx in (2, 5, 7, 9)) else ("utf-8" if fmt == "csv" else None)
        sheet_name = SHEET_NAME_CHOICES[(idx - 10) % len(SHEET_NAME_CHOICES)] if fmt == "xlsx" else None
        decoy_sheet = None
        if fmt == "xlsx" and idx in (12, 16, 19):
            decoy_sheet = "README" if idx != 16 else "Empty_Sheet"
        profiles.append(
            FileProfile(
                file_id=file_id,
                split="dev",
                fmt=fmt,
                header_lang=lang,
                num_base_rows=rng.randint(24, 42),
                title_rows=title_rows,
                blank_cols=blank_cols,
                date_styles=date_styles,
                phone_styles=phone_styles,
                num_exact_dupes=rng.randint(1, 2),
                num_email_dupes=rng.randint(1, 3),
                num_phone_name_dupes=rng.randint(1, 2),
                num_shared_phone_non_dupes=rng.randint(1, 2),
                num_missing_name=rng.randint(1, 3),
                num_missing_contact=rng.randint(1, 3),
                num_missing_both=1 if idx % 2 == 0 else 0,
                num_phone_only=rng.randint(2, 4),
                num_email_only=rng.randint(2, 4),
                num_missing_city=rng.randint(2, 4),
                num_missing_date=rng.randint(1, 3),
                encoding=encoding,
                sheet_name=sheet_name,
                decoy_sheet=decoy_sheet,
                use_excel_native_dates=(fmt == "xlsx" and idx % 2 == 0),
                add_whitespace_noise=True,
            )
        )

    # 10 Holdout files: 5 CSV (holdout_01..05) + 5 XLSX (holdout_06..10)
    # Language balance: 4 en, 2 hi, 2 te, 2 mixed
    holdout_langs = [
        # CSV (5)
        "en", "en", "hi", "te", "mixed",
        # XLSX (5)
        "en", "en", "hi", "te", "mixed",
    ]
    for idx in range(10):
        fmt = "csv" if idx < 5 else "xlsx"
        file_id = f"holdout_{idx + 1:02d}"
        lang = holdout_langs[idx]
        title_rows = [1, 2, 3, 4, 0][idx % 5]
        blank_cols = [1, 2, 1, 0, 2][idx % 5]
        if idx % 2 == 0:
            date_styles = ("iso", "mdy_slash", "dmy_mon", "ymd_slash")
        else:
            date_styles = tuple(rng.sample(["dmy_slash", "dmy_dash", "dmy_mon", "iso"], k=3))

        phone_styles = tuple(rng.sample(PHONE_FORMATS, k=5))
        encoding = "utf-8-sig" if (fmt == "csv" and idx in (2, 4)) else ("utf-8" if fmt == "csv" else None)
        sheet_name = SHEET_NAME_CHOICES[(idx + 2) % len(SHEET_NAME_CHOICES)] if fmt == "xlsx" else None
        decoy_sheet = "Notes" if (fmt == "xlsx" and idx in (6, 9)) else None
        profiles.append(
            FileProfile(
                file_id=file_id,
                split="holdout",
                fmt=fmt,
                header_lang=lang,
                num_base_rows=rng.randint(25, 45),
                title_rows=title_rows,
                blank_cols=blank_cols,
                date_styles=date_styles,
                phone_styles=phone_styles,
                num_exact_dupes=rng.randint(1, 2),
                num_email_dupes=rng.randint(1, 3),
                num_phone_name_dupes=rng.randint(1, 2),
                num_shared_phone_non_dupes=rng.randint(1, 2),
                num_missing_name=rng.randint(1, 3),
                num_missing_contact=rng.randint(1, 3),
                num_missing_both=1 if idx % 3 == 0 else 0,
                num_phone_only=rng.randint(2, 4),
                num_email_only=rng.randint(2, 4),
                num_missing_city=rng.randint(2, 4),
                num_missing_date=rng.randint(1, 3),
                encoding=encoding,
                sheet_name=sheet_name,
                decoy_sheet=decoy_sheet,
                use_excel_native_dates=(fmt == "xlsx" and idx % 2 == 1),
                add_whitespace_noise=True,
            )
        )

    return profiles


# ---------------------------------------------------------------------------
# Row generation & ground-truth evaluation
# ---------------------------------------------------------------------------

def pick_headers(profile: FileProfile, rng: random.Random) -> tuple[list[str], dict[str, str]]:
    pool = DEV_HEADERS if profile.split == "dev" else HOLDOUT_HEADERS
    field_order = list(FIELDS)
    rng.shuffle(field_order)

    headers: list[str] = []
    mapping: dict[str, str] = {}

    if profile.header_lang in ("en", "hi", "te"):
        lang_pool = pool[profile.header_lang]
        for field in field_order:
            h = rng.choice(lang_pool[field])
            headers.append(h)
            mapping[h] = field
    else:
        # mixed: guarantee at least one English header and at least one Indic header
        indic_lang = rng.choice(["hi", "te"])
        lang_assignments = ["en", indic_lang] + [rng.choice(["en", indic_lang]) for _ in range(len(FIELDS) - 2)]
        rng.shuffle(lang_assignments)
        for field, lang in zip(field_order, lang_assignments):
            h = rng.choice(pool[lang][field])
            headers.append(h)
            mapping[h] = field

    return headers, mapping


def choose_date(rng: random.Random, unambiguous_day_gt_12: bool) -> date:
    start = date(2023, 1, 1)
    max_days = (BASE_EXPORT_DATE - start).days
    while True:
        candidate = start + timedelta(days=rng.randint(0, max_days))
        if not unambiguous_day_gt_12 or candidate.day > 12:
            return candidate


def make_unique_person(
    rng: random.Random,
    used_names: set[str],
    used_phones: set[str],
    used_emails: set[str],
    unambiguous_dates: bool,
) -> dict[str, Any]:
    while True:
        full_name = f"{rng.choice(FIRST_NAMES)} {rng.choice(LAST_NAMES)}"
        if full_name.lower() not in used_names:
            used_names.add(full_name.lower())
            break

    while True:
        prefix = rng.choice(PHONE_PREFIXES)
        phone = prefix + "".join(str(rng.randint(0, 9)) for _ in range(7))
        if phone not in used_phones:
            used_phones.add(phone)
            break

    slug = re.sub(r"[^a-z0-9]+", ".", full_name.lower()).strip(".")
    domain = rng.choice(FAKE_EMAIL_DOMAINS)
    email = f"{slug}{rng.randint(1, 999)}@{domain}"
    while email in used_emails:
        email = f"{slug}{rng.randint(1, 9999)}@{domain}"
    used_emails.add(email)

    city = rng.choice(CITIES)
    joined_on = choose_date(rng, unambiguous_dates)
    return {
        "full_name": full_name,
        "phone": phone,
        "email": email,
        "city": city,
        "joined_on": joined_on,
    }


def render_raw_row(
    rec: dict[str, Any],
    profile: FileProfile,
    rng: random.Random,
    extra_rng: random.Random | None = None,
) -> tuple[dict[str, Any], dict[str, str | None]]:
    """Return (raw_cell_dict, canonical_expected_dict)."""
    raw: dict[str, Any] = {}
    canonical: dict[str, str | None] = {}

    # full_name
    if rec["full_name"] is None:
        raw["full_name"] = rng.choice(PLACEHOLDER_CHOICES)
        canonical["full_name"] = None
    else:
        raw["full_name"] = (
            add_noise_to_text(rec["full_name"], rng, allow_case=False)
            if profile.add_whitespace_noise and rng.random() < 0.35
            else rec["full_name"]
        )
        canonical["full_name"] = normalize_name(raw["full_name"])

    # phone
    if rec["phone"] is None:
        raw["phone"] = rng.choice(PLACEHOLDER_CHOICES)
        canonical["phone"] = None
    else:
        style = rng.choice(profile.phone_styles)
        raw["phone"] = format_phone_value(rec["phone"], style, profile.fmt)
        canonical["phone"] = normalize_phone(raw["phone"])

    # email
    if rec["email"] is None:
        raw["email"] = rng.choice(PLACEHOLDER_CHOICES)
        canonical["email"] = None
    else:
        em = rec["email"]
        if rng.random() < 0.35:
            # Mix case in email to test case-insensitive dedup
            em = em.title() if rng.random() < 0.5 else em.upper()
        if profile.add_whitespace_noise and rng.random() < 0.25:
            em = f" {em} "
        raw["email"] = em
        canonical["email"] = normalize_email(em)

    # city
    if rec["city"] is None:
        raw["city"] = rng.choice(PLACEHOLDER_CHOICES)
        canonical["city"] = None
    else:
        city_val = rec["city"]
        if extra_rng is not None and city_val in CITY_RAW_ALIASES and extra_rng.random() < 0.45:
            city_val = extra_rng.choice(CITY_RAW_ALIASES[city_val])
        raw["city"] = (
            add_noise_to_text(city_val, rng, allow_case=False)
            if profile.add_whitespace_noise and rng.random() < 0.30
            else city_val
        )
        canonical["city"] = rec["city"]

    # joined_on
    if rec["joined_on"] is None:
        raw["joined_on"] = rng.choice(INVALID_DATE_CHOICES)
        canonical["joined_on"] = None
    else:
        d: date = rec["joined_on"]
        if profile.use_excel_native_dates and rng.random() < 0.45:
            raw["joined_on"] = d  # Real Excel date object
        else:
            style = rng.choice(profile.date_styles)
            raw["joined_on"] = format_date_value(d, style)
        canonical["joined_on"] = d.strftime("%Y-%m-%d")

    return raw, canonical


def build_dataset_rows(
    profile: FileProfile,
    rng: random.Random,
) -> tuple[list[dict[str, Any]], list[dict[str, str | None]]]:
    """Build raw cell rows and parallel canonical rows, then shuffle non-base safely."""
    unambiguous_dates = "mdy_slash" in profile.date_styles and len(profile.date_styles) > 1
    used_names: set[str] = set()
    used_phones: set[str] = set()
    used_emails: set[str] = set()

    # 1. Valid base rows
    base_records: list[dict[str, Any]] = [
        make_unique_person(rng, used_names, used_phones, used_emails, unambiguous_dates)
        for _ in range(profile.num_base_rows)
    ]

    # Mark some base rows as accepted partials (still valid!)
    indices = list(range(len(base_records)))
    rng.shuffle(indices)
    cursor = 0

    phone_only_indices = indices[cursor : cursor + profile.num_phone_only]
    cursor += profile.num_phone_only
    for i in phone_only_indices:
        base_records[i]["email"] = None

    email_only_indices = indices[cursor : cursor + profile.num_email_only]
    cursor += profile.num_email_only
    for i in email_only_indices:
        base_records[i]["phone"] = None

    for i in rng.sample(indices, k=min(profile.num_missing_city, len(indices))):
        base_records[i]["city"] = None

    for i in rng.sample(indices, k=min(profile.num_missing_date, len(indices))):
        base_records[i]["joined_on"] = None

    # 2. Rejected rows
    extra_records: list[dict[str, Any]] = []
    for _ in range(profile.num_missing_name):
        rec = make_unique_person(rng, used_names, used_phones, used_emails, unambiguous_dates)
        rec["full_name"] = None
        extra_records.append(rec)

    for _ in range(profile.num_missing_contact):
        rec = make_unique_person(rng, used_names, used_phones, used_emails, unambiguous_dates)
        rec["phone"] = None
        rec["email"] = None
        extra_records.append(rec)

    for _ in range(profile.num_missing_both):
        rec = make_unique_person(rng, used_names, used_phones, used_emails, unambiguous_dates)
        rec["full_name"] = None
        rec["phone"] = None
        rec["email"] = None
        extra_records.append(rec)

    # 3. Shared-phone NON-duplicates (different person sharing family/office phone -> ACCEPTED)
    with_phone = [r for r in base_records if r["phone"] is not None]
    for _ in range(min(profile.num_shared_phone_non_dupes, len(with_phone))):
        target = rng.choice(with_phone)
        rec = make_unique_person(rng, used_names, used_phones, used_emails, unambiguous_dates)
        rec["phone"] = target["phone"]
        extra_records.append(rec)

    # Combine & shuffle before injecting duplicates so duplicates appear after originals
    all_records = base_records + extra_records
    rng.shuffle(all_records)

    # Build rendered rows (keeping exact duplicate raw copies handy)
    extra_rng = random.Random(zlib.crc32(profile.file_id.encode("utf-8")) + 101)
    rendered_pairs: list[tuple[dict[str, Any], dict[str, str | None]]] = [
        render_raw_row(r, profile, rng, extra_rng=extra_rng) for r in all_records
    ]

    # Candidate valid originals for duplicates (keep email/phone presence accurate)
    valid_with_email = [
        (idx, all_records[idx])
        for idx in range(len(all_records))
        if all_records[idx]["full_name"] is not None and all_records[idx]["email"] is not None
    ]
    valid_with_phone = [
        (idx, all_records[idx])
        for idx in range(len(all_records))
        if all_records[idx]["full_name"] is not None and all_records[idx]["phone"] is not None
    ]

    duplicate_insertions: list[tuple[int, tuple[dict[str, Any], dict[str, str | None]]]] = []

    # Exact duplicates
    for _ in range(min(profile.num_exact_dupes, len(rendered_pairs))):
        orig_idx = rng.randrange(len(rendered_pairs))
        if all_records[orig_idx]["full_name"] is not None and (
            all_records[orig_idx]["email"] is not None or all_records[orig_idx]["phone"] is not None
        ):
            raw_copy = dict(rendered_pairs[orig_idx][0])
            canon_copy = dict(rendered_pairs[orig_idx][1])
            insert_pos = rng.randint(orig_idx + 1, len(rendered_pairs))
            duplicate_insertions.append((insert_pos, (raw_copy, canon_copy)))

    # Same email duplicates (different name/phone/whitespace/casing)
    for _ in range(min(profile.num_email_dupes, len(valid_with_email))):
        orig_idx, orig = rng.choice(valid_with_email)
        new_phone = rng.choice(PHONE_PREFIXES) + "".join(str(rng.randint(0, 9)) for _ in range(7))
        dup_rec = {
            "full_name": f"  {orig['full_name']}  ",
            "phone": new_phone if rng.random() < 0.7 else None,
            "email": orig["email"].upper(),
            "city": orig["city"],
            "joined_on": orig["joined_on"],
        }
        insert_pos = rng.randint(orig_idx + 1, len(rendered_pairs))
        duplicate_insertions.append((insert_pos, render_raw_row(dup_rec, profile, rng)))

    # Same phone + same name duplicates (different or missing email, different phone formatting)
    for _ in range(min(profile.num_phone_name_dupes, len(valid_with_phone))):
        orig_idx, orig = rng.choice(valid_with_phone)
        alt_email = None
        if rng.random() < 0.5:
            alt_slug = re.sub(r"[^a-z0-9]+", ".", orig["full_name"].lower()).strip(".")
            alt_email = f"{alt_slug}.alt{rng.randint(10, 99)}@{rng.choice(FAKE_EMAIL_DOMAINS)}"
        dup_rec = {
            "full_name": orig["full_name"].lower() if rng.random() < 0.5 else f" {orig['full_name']} ",
            "phone": orig["phone"],
            "email": alt_email,
            "city": orig["city"],
            "joined_on": orig["joined_on"],
        }
        insert_pos = rng.randint(orig_idx + 1, len(rendered_pairs))
        duplicate_insertions.append((insert_pos, render_raw_row(dup_rec, profile, rng)))

    # Insert from highest index to lowest so earlier indices stay intact
    for insert_pos, pair in sorted(duplicate_insertions, key=lambda x: x[0], reverse=True):
        rendered_pairs.insert(min(insert_pos, len(rendered_pairs)), pair)

    # Inject 2 deterministic rows with badly shaped emails / non-[6-9] phones
    # using a separate RNG so main headers and existing row layouts stay stable.
    bad_rng = random.Random(zlib.crc32(profile.file_id.encode("utf-8")) + 202)
    bad_email_1 = bad_rng.choice(INVALID_EMAIL_CHOICES)
    bad_phone_1 = bad_rng.choice(INVALID_PHONE_CHOICES)
    bad_city_1 = bad_rng.choice(CITIES)
    bad_name_1 = f"{bad_rng.choice(FIRST_NAMES)} {bad_rng.choice(LAST_NAMES)}"
    while bad_name_1.lower() in used_names:
        bad_name_1 = f"{bad_rng.choice(FIRST_NAMES)} {bad_rng.choice(LAST_NAMES)}"
    used_names.add(bad_name_1.lower())
    raw_bad_1 = {
        "full_name": bad_name_1,
        "phone": bad_phone_1,
        "email": bad_email_1,
        "city": bad_city_1,
        "joined_on": "2025-05-14",
    }
    canon_bad_1 = {
        "full_name": normalize_name(bad_name_1),
        "phone": normalize_phone(bad_phone_1),
        "email": normalize_email(bad_email_1),
        "city": normalize_city(bad_city_1),
        "joined_on": "2025-05-14",
    }

    bad_email_2 = bad_rng.choice(INVALID_EMAIL_CHOICES)
    good_phone_2 = bad_rng.choice(PHONE_PREFIXES) + "".join(str(bad_rng.randint(0, 9)) for _ in range(7))
    while good_phone_2 in used_phones:
        good_phone_2 = bad_rng.choice(PHONE_PREFIXES) + "".join(str(bad_rng.randint(0, 9)) for _ in range(7))
    used_phones.add(good_phone_2)
    bad_city_2 = bad_rng.choice(CITIES)
    bad_name_2 = f"{bad_rng.choice(FIRST_NAMES)} {bad_rng.choice(LAST_NAMES)}"
    while bad_name_2.lower() in used_names:
        bad_name_2 = f"{bad_rng.choice(FIRST_NAMES)} {bad_rng.choice(LAST_NAMES)}"
    used_names.add(bad_name_2.lower())
    raw_bad_2 = {
        "full_name": bad_name_2,
        "phone": good_phone_2,
        "email": bad_email_2,
        "city": bad_city_2,
        "joined_on": "2025-06-18",
    }
    canon_bad_2 = {
        "full_name": normalize_name(bad_name_2),
        "phone": normalize_phone(good_phone_2),
        "email": normalize_email(bad_email_2),
        "city": normalize_city(bad_city_2),
        "joined_on": "2025-06-18",
    }

    rendered_pairs.append((raw_bad_1, canon_bad_1))
    rendered_pairs.append((raw_bad_2, canon_bad_2))

    raw_rows = [p[0] for p in rendered_pairs]
    canonical_rows = [p[1] for p in rendered_pairs]
    return raw_rows, canonical_rows


def classify_rows(
    canonical_rows: list[dict[str, str | None]],
    first_data_source_row: int,
) -> tuple[list[dict[str, str | None]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Apply AGENTS.md rules top-to-bottom and return (accepted, rejected, duplicates)."""
    accepted: list[dict[str, str | None]] = []
    rejected: list[dict[str, Any]] = []
    duplicates: list[dict[str, Any]] = []

    seen_emails: dict[str, int] = {}
    seen_phone_name: dict[tuple[str, str], int] = {}

    for offset, row in enumerate(canonical_rows):
        source_row = first_data_source_row + offset
        name = row["full_name"]
        phone = row["phone"]
        email = row["email"]

        if name is None and phone is None and email is None:
            rejected.append({"source_row": source_row, "reason": "missing_name_and_contact"})
            continue
        if name is None:
            rejected.append({"source_row": source_row, "reason": "missing_name"})
            continue
        if phone is None and email is None:
            rejected.append({"source_row": source_row, "reason": "missing_contact"})
            continue

        if email is not None and email in seen_emails:
            duplicates.append({
                "source_row": source_row,
                "reason": "same_email",
                "duplicate_of_source_row": seen_emails[email],
            })
            continue

        name_key = name.lower()
        if phone is not None and (phone, name_key) in seen_phone_name:
            duplicates.append({
                "source_row": source_row,
                "reason": "same_phone_and_name",
                "duplicate_of_source_row": seen_phone_name[(phone, name_key)],
            })
            continue

        # Accept
        accepted.append(dict(row))
        if email is not None:
            seen_emails[email] = source_row
        if phone is not None:
            seen_phone_name[(phone, name_key)] = source_row

    rows_in = len(canonical_rows)
    assert rows_in == len(accepted) + len(rejected) + len(duplicates), (
        f"Row count mismatch: {rows_in} != {len(accepted)} + {len(rejected)} + {len(duplicates)}"
    )
    return accepted, rejected, duplicates


# ---------------------------------------------------------------------------
# File writers (CSV and Excel)
# ---------------------------------------------------------------------------

def build_title_rows(profile: FileProfile, rng: random.Random) -> list[list[Any]]:
    if profile.title_rows == 0:
        return []
    rows: list[list[Any]] = []
    title = rng.choice(TITLE_TEMPLATES)
    rows.append([f"{title} ({profile.file_id.upper()})"])
    if profile.title_rows >= 2:
        export_d = BASE_EXPORT_DATE - timedelta(days=rng.randint(0, 14))
        rows.append([f"Exported on: {export_d.isoformat()}"])
    if profile.title_rows >= 3:
        rows.append(["Source: Regional CRM - Do not distribute"])
    if profile.title_rows >= 4:
        rows.append([])  # Blank spacer row right before header
    return rows


def choose_blank_column_positions(total_data_cols: int, num_blank: int, rng: random.Random) -> list[int]:
    """Return sorted 1-based column indices where blank columns will be placed.

    Picking from 1..total_data_cols guarantees at least one data column stays
    to the right so openpyxl and pandas visibly preserve every blank column.
    """
    positions = sorted(rng.sample(range(1, total_data_cols + 1), k=num_blank))
    return positions


def expand_row_with_blanks(values: list[Any], blank_positions_1based: list[int], blank_val: Any) -> list[Any]:
    blank_set = set(blank_positions_1based)
    total_cols = len(values) + len(blank_positions_1based)
    out: list[Any] = []
    src = iter(values)
    for col_1based in range(1, total_cols + 1):
        if col_1based in blank_set:
            out.append(blank_val)
        else:
            out.append(next(src))
    return out


def write_csv_file(
    path: Path,
    encoding: str,
    title_rows: list[list[Any]],
    header_row: list[str],
    data_rows: list[list[Any]],
    blank_positions_1based: list[int],
) -> None:
    total_cols = len(header_row) + len(blank_positions_1based)
    full_header = expand_row_with_blanks(header_row, blank_positions_1based, "")
    with path.open("w", encoding=encoding, newline="") as f:
        writer = csv.writer(f)
        for t_row in title_rows:
            padded = t_row + [""] * max(0, total_cols - len(t_row))
            writer.writerow(padded[:total_cols])
        writer.writerow(full_header)
        for row in data_rows:
            writer.writerow(expand_row_with_blanks(row, blank_positions_1based, ""))


def write_excel_file(
    path: Path,
    sheet_name: str,
    decoy_sheet: str | None,
    title_rows: list[list[Any]],
    header_row: list[str],
    data_rows: list[list[Any]],
    blank_positions_1based: list[int],
    rng: random.Random,
) -> None:
    wb = Workbook()
    wb.properties.created = FIXED_TIMESTAMP
    wb.properties.modified = FIXED_TIMESTAMP
    wb.properties.creator = "synthetic-generator"

    if decoy_sheet is not None:
        ws_decoy = wb.active
        ws_decoy.title = decoy_sheet
        if decoy_sheet in ("README", "Notes"):
            ws_decoy.append(["Internal Notes"])
            ws_decoy.append([f"Customer data is located on the '{sheet_name}' tab."])
            ws_decoy.append(["Synthetic test file - fake data only."])
        ws = wb.create_sheet(title=sheet_name)
    else:
        ws = wb.active
        ws.title = sheet_name

    for t_row in title_rows:
        if t_row:
            ws.append(t_row)
        else:
            ws.append([None])

    ws.append(expand_row_with_blanks(header_row, blank_positions_1based, None))

    for row in data_rows:
        expanded = expand_row_with_blanks(row, blank_positions_1based, None)
        ws.append(expanded)
        current_row_idx = ws.max_row
        for col_idx, val in enumerate(expanded, start=1):
            if isinstance(val, date):
                cell = ws.cell(row=current_row_idx, column=col_idx)
                cell.number_format = rng.choice(EXCEL_DATE_NUMBER_FORMATS)

    wb.save(path)


# ---------------------------------------------------------------------------
# Mess feature tagging & main generation pipeline
# ---------------------------------------------------------------------------

def collect_mess_features(
    profile: FileProfile,
    rejected: list[dict[str, Any]],
    duplicates: list[dict[str, Any]],
) -> list[str]:
    tags: list[str] = []
    if profile.header_lang == "hi":
        tags.append("hindi_headers")
    elif profile.header_lang == "te":
        tags.append("telugu_headers")
    elif profile.header_lang == "mixed":
        tags.append("mixed_language_headers")
    else:
        tags.append("renamed_english_headers")

    if profile.title_rows > 0:
        tags.append("title_rows")
    if profile.blank_cols > 0:
        tags.append("blank_columns")
    if len(profile.date_styles) > 1 or profile.use_excel_native_dates:
        tags.append("mixed_dates")
    if len(profile.phone_styles) > 1:
        tags.append("mixed_phone_formats")
    if duplicates:
        tags.append("duplicates")
    if profile.num_shared_phone_non_dupes > 0:
        tags.append("shared_phone_non_duplicates")
    if rejected or profile.num_phone_only or profile.num_email_only:
        tags.append("missing_values")
    if profile.encoding == "utf-8-sig":
        tags.append("utf8_bom")
    if profile.decoy_sheet is not None:
        tags.append("extra_sheet")
    if profile.use_excel_native_dates:
        tags.append("excel_native_dates")
    return tags


def clear_output_dirs(output_root: Path) -> None:
    for split in ("dev", "holdout"):
        split_dir = output_root / split
        if split_dir.exists():
            shutil.rmtree(split_dir)
        (split_dir / "answers").mkdir(parents=True, exist_ok=True)


def generate_all(output_root: Path, seed: int = DEFAULT_SEED) -> dict[str, Any]:
    rng = random.Random(seed)
    clear_output_dirs(output_root)

    profiles = build_profiles(rng)
    manifest_entries: list[dict[str, Any]] = []

    for profile in profiles:
        headers, column_mapping = pick_headers(profile, rng)
        canonical_order = [column_mapping[h] for h in headers]

        title_rows = build_title_rows(profile, rng)
        blank_positions = choose_blank_column_positions(len(headers), profile.blank_cols, rng)

        raw_dicts, canonical_dicts = build_dataset_rows(profile, rng)
        data_rows = [[r[field] for field in canonical_order] for r in raw_dicts]

        header_row_index = len(title_rows) + 1
        first_data_source_row = header_row_index + 1

        accepted, rejected, duplicates = classify_rows(canonical_dicts, first_data_source_row)

        filename = f"{profile.file_id}.{profile.fmt}"
        split_dir = output_root / profile.split
        data_path = split_dir / filename
        answer_path = split_dir / "answers" / f"{profile.file_id}.json"

        if profile.fmt == "csv":
            assert profile.encoding is not None
            write_csv_file(data_path, profile.encoding, title_rows, headers, data_rows, blank_positions)
        else:
            assert profile.sheet_name is not None
            write_excel_file(
                data_path,
                profile.sheet_name,
                profile.decoy_sheet,
                title_rows,
                headers,
                data_rows,
                blank_positions,
                rng,
            )

        rows_in = len(raw_dicts)
        counts = {
            "rows_in": rows_in,
            "accepted": len(accepted),
            "rejected": len(rejected),
            "duplicates": len(duplicates),
        }
        assert counts["rows_in"] == counts["accepted"] + counts["rejected"] + counts["duplicates"]

        mess_features = collect_mess_features(profile, rejected, duplicates)

        answer = {
            "file": filename,
            "split": profile.split,
            "format": profile.fmt,
            "encoding": profile.encoding,
            "sheet_name": profile.sheet_name,
            "decoy_sheet": profile.decoy_sheet,
            "header_row_index": header_row_index,
            "title_rows_count": len(title_rows),
            "header_language": profile.header_lang,
            "column_mapping": column_mapping,
            "blank_columns": blank_positions,
            "mess_features": mess_features,
            "counts": counts,
            "accepted_rows": accepted,
            "rejected_rows": rejected,
            "duplicate_rows": duplicates,
        }

        answer_path.write_text(json.dumps(answer, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

        manifest_entries.append({
            "file": f"{profile.split}/{filename}",
            "answer": f"{profile.split}/answers/{profile.file_id}.json",
            "split": profile.split,
            "format": profile.fmt,
            "header_language": profile.header_lang,
            "title_rows_count": len(title_rows),
            "blank_columns": blank_positions,
            "counts": counts,
            "mess_features": mess_features,
        })

    manifest = {
        "seed": seed,
        "total_files": len(manifest_entries),
        "dev_files": sum(1 for e in manifest_entries if e["split"] == "dev"),
        "holdout_files": sum(1 for e in manifest_entries if e["split"] == "holdout"),
        "files": manifest_entries,
    }
    (output_root / "manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return manifest


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Generate 30 messy fake customer files with answer JSONs.")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED, help=f"Random seed (default: {DEFAULT_SEED})")
    parser.add_argument(
        "--out",
        type=Path,
        default=Path("data"),
        help="Output root folder (default: data)",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    manifest = generate_all(args.out, seed=args.seed)
    print(
        f"Generated {manifest['total_files']} files "
        f"({manifest['dev_files']} dev, {manifest['holdout_files']} holdout) "
        f"in '{args.out}' using seed {manifest['seed']}."
    )


if __name__ == "__main__":
    main()
