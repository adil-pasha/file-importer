"""Column mapping helpers: privacy-safe masking, strict JSON validation,
a simple English header-name matcher, and Gemini Flash mapping via google-genai.

Per AGENTS.md:
- Send Gemini ONLY column headers and masked sample values (never raw customer data).
- Return JSON only and validate strictly against the 5 canonical fields or 'ignore'.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any

CANONICAL_FIELDS = ("full_name", "phone", "email", "city", "joined_on")
ALLOWED_TARGETS = set(CANONICAL_FIELDS) | {"ignore"}

MISSING_TOKENS = {"", "n/a", "na", "null", "none", "-", "--", "nil", "tbd", "nan"}

EMAIL_PATTERN = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
DATE_PATTERN = re.compile(
    r"^(\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d{1,2}[-/]\d{1,2}[-/]\d{4}|\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4})$"
)
PHONE_PATTERN = re.compile(r"^[+\d\s().-]+$")
FLOAT_PHONE_PATTERN = re.compile(r"^\d{7,}\.0+$")


# ---------------------------------------------------------------------------
# Privacy-safe masking
# ---------------------------------------------------------------------------

def _mask_chars_shape(text: str) -> str:
    """Replace letters with X/x and digits with X, preserving spaces and punctuation."""
    out: list[str] = []
    for ch in text:
        if ch.isdigit():
            out.append("X")
        elif ch.isalpha():
            out.append("X" if ch.isupper() else "x")
        else:
            out.append(ch)
    return "".join(out)


def mask_sample_value(value: str | None) -> str | None:
    """Mask a raw cell value so only its format/shape is visible (zero raw PII)."""
    if value is None:
        return None
    text = str(value).strip()
    if text.lower() in MISSING_TOKENS:
        return None

    # Email -> constant-shape masked pattern (no username/domain characters leaked)
    if EMAIL_PATTERN.fullmatch(text):
        return "x***@x***.xxx"

    # Float-formatted phone (e.g. 9000123456.0)
    if FLOAT_PHONE_PATTERN.fullmatch(text):
        int_part, frac_part = text.split(".", 1)
        return ("X" * len(int_part)) + "." + ("X" * len(frac_part))

    # Date -> preserve separator/month shape, mask all digits and letters
    if DATE_PATTERN.fullmatch(text):
        return _mask_chars_shape(text)

    # Phone -> preserve punctuation/spaces/length, mask all digits
    digits = re.sub(r"\D", "", text)
    if len(digits) >= 7 and PHONE_PATTERN.fullmatch(text):
        return _mask_chars_shape(text)

    # General text (names, cities, etc.) -> collapse spaces, mask letters & digits
    collapsed = re.sub(r"\s+", " ", text)
    return _mask_chars_shape(collapsed)


def collect_masked_samples(
    headers: list[str],
    data_rows: list[tuple[int, list[str | None]]],
    max_samples: int = 4,
) -> dict[str, list[str]]:
    """Build {header: [masked_sample_1, ...]} containing strictly masked shapes."""
    samples: dict[str, list[str]] = {h: [] for h in headers}
    seen: dict[str, set[str]] = {h: set() for h in headers}

    for _, values in data_rows:
        all_full = True
        for h, raw_val in zip(headers, values):
            if len(samples[h]) >= max_samples:
                continue
            all_full = False
            masked = mask_sample_value(raw_val)
            if masked is not None and masked not in seen[h]:
                seen[h].add(masked)
                samples[h].append(masked)
        if all_full:
            break

    return samples


# ---------------------------------------------------------------------------
# Strict JSON mapping validation
# ---------------------------------------------------------------------------

def validate_mapping(
    raw_mapping: Any,
    detected_headers: list[str],
) -> tuple[dict[str, str], list[str]]:
    """Validate a predicted mapping strictly against detected_headers and ALLOWED_TARGETS.

    - Unknown headers (not in detected_headers) are dropped.
    - Invalid target names (not one of the 5 fields or 'ignore') become 'ignore'.
    - Duplicate canonical targets keep the first column; later claims become 'ignore'.
    - Any detected header omitted from raw_mapping defaults to 'ignore'.
    """
    issues: list[str] = []
    if not isinstance(raw_mapping, dict):
        issues.append("Response was not a JSON object; defaulting all headers to 'ignore'.")
        return {h: "ignore" for h in detected_headers}, issues

    header_set = set(detected_headers)
    cleaned: dict[str, str] = {}
    used_targets: dict[str, str] = {}

    # Track unknown keys first
    for k in raw_mapping:
        if not isinstance(k, str) or k not in header_set:
            issues.append(f"Dropped unknown header key: {k!r}")

    # Validate in file header order for determinism
    for h in detected_headers:
        raw_target = raw_mapping.get(h, "ignore")
        if not isinstance(raw_target, str):
            issues.append(f"Invalid non-string target for '{h}': {raw_target!r} -> 'ignore'")
            cleaned[h] = "ignore"
            continue

        target = raw_target.strip().lower()
        if target not in ALLOWED_TARGETS:
            issues.append(f"Invalid target for '{h}': {raw_target!r} -> 'ignore'")
            cleaned[h] = "ignore"
            continue

        if target != "ignore":
            if target in used_targets:
                issues.append(
                    f"Duplicate target '{target}' for '{h}' (already assigned to '{used_targets[target]}') -> 'ignore'"
                )
                cleaned[h] = "ignore"
                continue
            used_targets[target] = h

        cleaned[h] = target

    return cleaned, issues


# ---------------------------------------------------------------------------
# Baseline: simple English header-name matcher (no AI)
# ---------------------------------------------------------------------------

def _normalize_header(text: str) -> str:
    lowered = text.strip().lower()
    cleaned = re.sub(r"[_/\-.:#]+", " ", lowered)
    return re.sub(r"\s+", " ", cleaned).strip()


def simple_header_match(headers: list[str]) -> tuple[dict[str, str], list[str]]:
    """Baseline rule-based English keyword matcher (intentionally simple)."""
    raw_pred: dict[str, str] = {}
    for h in headers:
        norm = _normalize_header(h)
        if any(kw in norm for kw in ("email", "e mail", "mail")):
            raw_pred[h] = "email"
        elif any(kw in norm for kw in ("phone", "mobile", "contact", "tel", "cell", "whatsapp")):
            raw_pred[h] = "phone"
        elif any(kw in norm for kw in ("join", "doj", "signup", "sign up", "date", "onboard", "enroll")):
            raw_pred[h] = "joined_on"
        elif any(kw in norm for kw in ("city", "town", "location", "district", "metro", "place")):
            raw_pred[h] = "city"
        elif any(kw in norm for kw in ("name", "customer", "client", "buyer", "member", "subscriber")):
            raw_pred[h] = "full_name"
        else:
            raw_pred[h] = "ignore"
    return validate_mapping(raw_pred, headers)


# ---------------------------------------------------------------------------
# Gemini Flash mapper (google-genai official Python SDK)
# ---------------------------------------------------------------------------

def build_gemini_prompt(headers: list[str], masked_samples: dict[str, list[str]]) -> str:
    """Build JSON-only mapping prompt containing ONLY headers and masked sample shapes."""
    payload = [
        {"header": h, "masked_samples": masked_samples.get(h, [])}
        for h in headers
    ]
    return (
        "Map each spreadsheet column header to exactly one of these canonical fields:\n"
        "- full_name\n"
        "- phone\n"
        "- email\n"
        "- city\n"
        "- joined_on\n"
        "- ignore\n\n"
        "Rules:\n"
        "1. Headers may be in English, Hindi (Devanagari), Telugu, or mixed languages.\n"
        "2. Sample values are masked shapes only (X/x = masked letter/digit, *** = masked email part).\n"
        "3. Return ONLY a single valid JSON object mapping each exact input header string "
        "to one of the 6 allowed target values above.\n"
        "4. Assign each canonical field (except 'ignore') to at most one header.\n"
        "5. Do not include any extra text or markdown.\n\n"
        "Columns:\n"
        + json.dumps(payload, ensure_ascii=False, indent=2)
    )


def map_with_gemini(
    headers: list[str],
    masked_samples: dict[str, list[str]],
    client: Any,
    model_name: str,
    max_retries: int = 3,
) -> tuple[dict[str, str], list[str], float, str | None]:
    """Call Gemini Flash via google-genai and validate JSON output strictly.

    Returns: (validated_mapping, validation_issues, latency_ms, error_message)
    """
    from google.genai import types

    prompt = build_gemini_prompt(headers, masked_samples)
    config = types.GenerateContentConfig(
        response_mime_type="application/json",
        temperature=0.0,
    )

    last_err: str | None = None
    start = time.perf_counter()
    for attempt in range(max_retries):
        try:
            response = client.models.generate_content(
                model=model_name,
                contents=prompt,
                config=config,
            )
            latency_ms = round((time.perf_counter() - start) * 1000.0, 1)
            raw_text = (response.text or "").strip()
            try:
                parsed = json.loads(raw_text)
            except json.JSONDecodeError as exc:
                return (
                    {h: "ignore" for h in headers},
                    [f"Invalid JSON returned by model: {exc}"],
                    latency_ms,
                    f"json_decode_error: {exc}",
                )
            cleaned, issues = validate_mapping(parsed, headers)
            return cleaned, issues, latency_ms, None
        except Exception as exc:
            last_err = f"{type(exc).__name__}: {exc}"
            msg = str(exc).lower()
            is_transient = any(tok in msg for tok in ("429", "rate", "quota", "unavailable", "503", "504", "deadline", "timeout"))
            if is_transient and attempt < max_retries - 1:
                time.sleep(2 ** (attempt + 1))
                continue
            break

    latency_ms = round((time.perf_counter() - start) * 1000.0, 1)
    return {h: "ignore" for h in headers}, [f"API error: {last_err}"], latency_ms, last_err


def resolve_flash_model(client: Any, preferred: str) -> str:
    """Return preferred model if accessible on this key, else pick newest available Flash model."""
    try:
        names: list[str] = []
        for m in client.models.list():
            name = getattr(m, "name", "") or ""
            short = name.removeprefix("models/")
            methods = getattr(m, "supported_actions", None) or getattr(m, "supported_generation_methods", None) or []
            if "generateContent" in methods or not methods:
                names.append(short)
    except Exception:
        return preferred

    if preferred in names:
        return preferred

    flash_candidates = [
        n for n in names
        if "gemini" in n and "flash" in n and "image" not in n and "audio" not in n and "tts" not in n and "live" not in n
    ]
    if "gemini-flash-latest" in flash_candidates:
        return "gemini-flash-latest"
    if flash_candidates:
        # Sort descending so newest version wins (e.g. gemini-2.5-flash over gemini-2.0-flash)
        return sorted(flash_candidates, reverse=True)[0]
    return preferred
