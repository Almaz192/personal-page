#!/usr/bin/env python3
"""MercyMed Staff CMS backend.

Serves the team's MercyMed website (the untouched files in this folder), the Staff CMS
(cms.html + cms.css) and REST endpoints for managing five sections of the site:
  1. Opening Hours (with strict 24-hour time validation blocking fake times like 27:00)
  2. Team Cards (edit / add / remove)
  3. Services (name, optional price in som, description; prices must be positive)
  4. FAQ (question + answer)
  5. Announcements (title, message, start date and optional end date as YYYY-MM-DD)

Storage:
  - If SUPABASE_URL and SUPABASE_KEY are set (and --offline is not used), the whole
    CMS state is saved as one JSON row in the Supabase table "cms_state" (id = "mercymed").
  - Otherwise it falls back to the local file cms_data.json.

Modes:
  - Live AI mode (default): Uses the Google Antigravity Python SDK with model="gemini-3.5-flash-lite".
  - Offline mode (--offline): Uses a deterministic local plain-English parser (0 tokens, no API key).

The team site:
  - The team's site files sit in this folder exactly as the team built them (index.html,
    en/, ru/, ky/, assets/, images/ ...). This app never changes those files.
  - When a visitor opens an English page (/en/...), the app fills in the CMS content
    (hours, team cards, services, FAQ, announcements) before sending the page.
  - The CMS preview (left side of cms.html) shows that same English home page.

Binds to 0.0.0.0:$PORT (default 8000) for Render.com deployment.
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import html
import json
import os
import re
import sys
import urllib.error
import urllib.request
import uuid
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

BASE_DIR = Path(__file__).resolve().parent
DATA_FILE = BASE_DIR / "cms_data.json"
# FuMing's starter prompt names gemini-2.5-flash, but Google no longer gives that model to new
# API keys (it answers 404 and suggests gemini-3.5-flash-lite), so we use the lightest free model.
MODEL_NAME = "gemini-3.5-flash-lite"

# Supabase settings: one table, one row that holds the whole CMS state as JSON
SUPABASE_TABLE = "cms_state"
SUPABASE_ROW_ID = "mercymed"
# Filled in by main(): stays empty when Supabase is not used
SUPABASE_URL = ""
SUPABASE_KEY = ""

# The five editable sections, in the order they appear in the CMS
SECTION_KEYS = ["openingHours", "team", "services", "faq", "announcements"]

# Dates must look like 2026-12-23 (year-month-day)
DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# Blocks HTML tags such as <script> and links that run code (javascript:)
UNSAFE_TEXT_PATTERN = re.compile(r"<\s*/?\s*[a-zA-Z!]|javascript\s*:", re.IGNORECASE)

TIME_PATTERN = re.compile(r"^(\d{1,2}):(\d{2})$")
ANY_TIME_IN_TEXT = re.compile(r"\b(\d{1,2}):(\d{2})\b")
NEGATIVE_PRICE_IN_TEXT = re.compile(r"\b(?:price|cost|som)\b[^0-9\n]{0,20}(?:-|\u2212)\s*\d", re.IGNORECASE)

WEEKDAYS = [
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
]

DAY_ALIASES = {
    "mon": "Monday",
    "monday": "Monday",
    "tue": "Tuesday",
    "tues": "Tuesday",
    "tuesday": "Tuesday",
    "wed": "Wednesday",
    "weds": "Wednesday",
    "wednesday": "Wednesday",
    "thu": "Thursday",
    "thur": "Thursday",
    "thurs": "Thursday",
    "thursday": "Thursday",
    "fri": "Friday",
    "friday": "Friday",
    "sat": "Saturday",
    "saturday": "Saturday",
    "sun": "Sunday",
    "sunday": "Sunday",
}


def default_state() -> dict[str, Any]:
    """Initial MercyMed seed content, taken from the team's website (hours are an example)."""
    return {
        "openingHours": [
            {
                "id": "hrs-mon",
                "day": "Monday",
                "open": "08:30",
                "close": "18:00",
                "closed": False,
                "note": "Walk-ins & scheduled visits",
            },
            {
                "id": "hrs-tue",
                "day": "Tuesday",
                "open": "08:30",
                "close": "18:00",
                "closed": False,
                "note": "Walk-ins & scheduled visits",
            },
            {
                "id": "hrs-wed",
                "day": "Wednesday",
                "open": "08:30",
                "close": "18:00",
                "closed": False,
                "note": "Walk-ins & scheduled visits",
            },
            {
                "id": "hrs-thu",
                "day": "Thursday",
                "open": "08:30",
                "close": "18:00",
                "closed": False,
                "note": "Walk-ins & scheduled visits",
            },
            {
                "id": "hrs-fri",
                "day": "Friday",
                "open": "08:30",
                "close": "18:00",
                "closed": False,
                "note": "Walk-ins & scheduled visits",
            },
            {
                "id": "hrs-sat",
                "day": "Saturday",
                "open": "09:00",
                "close": "14:00",
                "closed": False,
                "note": "Morning consultations",
            },
            {
                "id": "hrs-sun",
                "day": "Sunday",
                "open": "",
                "close": "",
                "closed": True,
                "note": "Closed",
            },
        ],
        # Team cards: the same people, roles, bios and photos as the team's site (src/data/team.json).
        "team": [
            {"id": "tm-jonathan", "name": "Dr. Jonathan Williams", "role": "Chief doctor, pediatrics", "languages": "English, Russian",
             "bio": "Pediatrician and chief doctor. Began MercyMed's mobile clinics over ten years ago together with Mahabat.",
             "photoUrl": "/images/team/jonathan-williams.jpg"},
            {"id": "tm-mahabat", "name": "Mahabat Alieva", "role": "Director, nurse, doula", "languages": "Kyrgyz, Russian",
             "bio": "Co-founder of MercyMed and a certified doula. Supports families through pregnancy, birth and the weeks after.",
             "photoUrl": "/images/team/mahabat-alieva.jpg"},
            {"id": "tm-lukas", "name": "Dr. Lukas Meyer-Landholt", "role": "Pediatrics, pediatric oncology", "languages": "English, German, French",
             "bio": "Pediatrician from Switzerland. Also sees children with blood and oncological conditions.",
             "photoUrl": "/images/team/lukas-meyer-landholt.jpg"},
            {"id": "tm-irina", "name": "Dr. Irina Pak", "role": "Pediatrics, family medicine", "languages": "Russian, Kyrgyz",
             "bio": "Cares for children and adults as a pediatrician and family doctor.",
             "photoUrl": "/images/team/irina-pak.jpg"},
            {"id": "tm-nancy", "name": "Dr. Nancy Yau", "role": "Pediatrics", "languages": "English, Chinese",
             "bio": "Pediatrician for babies, children and teenagers.",
             "photoUrl": "/images/team/nancy-yau.jpg"},
            {"id": "tm-nasyikat", "name": "Dr. Nasyikat Dononbaeva", "role": "Internal medicine, pulmonology", "languages": "Kyrgyz, Russian",
             "bio": "Adult medicine with a focus on the lungs and breathing.",
             "photoUrl": "/images/team/nasyikat-dononbaeva.jpg"},
            {"id": "tm-nabat", "name": "Dr. Nabat Gasimova", "role": "Pediatrics, intensive care", "languages": "Kyrgyz, Russian",
             "bio": "Pediatrician with experience in pediatric intensive care.",
             "photoUrl": "/images/team/nabat-gasimova.jpg"},
            {"id": "tm-simbat", "name": "Dr. Symbat Sadyrbaeva", "role": "Gynecology", "languages": "Kyrgyz, Russian",
             "bio": "Gynecologist for women's health and pregnancy care.",
             "photoUrl": "/images/team/simbat-sadyrbaeva.jpg"},
            {"id": "tm-madison", "name": "Madison Smith", "role": "Physical therapist", "languages": "English",
             "bio": "Physiotherapy for children and adults: recovery, movement and strength.",
             "photoUrl": "/images/team/madison-smith.jpg"},
            {"id": "tm-nargiza", "name": "Nargiza Islamova", "role": "Ultrasound", "languages": "Kyrgyz, Russian",
             "bio": "Ultrasound examinations, including pregnancy scans, after a consultation.",
             "photoUrl": ""},
        ],
        # Services: the six featured services from the team's site (src/data/services.json).
        # PLACEHOLDER: MercyMed did not share prices, so every price is blank
        # ("Price at reception") until staff type the real price in som.
        "services": [
            {"id": "svc-pediatrics", "name": "Pediatrics", "price": "",
             "description": "Babies, children and teenagers, from check-ups to illness.",
             "photoUrl": "https://images.unsplash.com/photo-1758691462322-be12d399df01?auto=format&fit=crop&q=80&w=1400"},
            {"id": "svc-family-medicine", "name": "Family medicine", "price": "",
             "description": "Adults of every age, and the whole family in one place.",
             "photoUrl": "https://images.unsplash.com/photo-1757926068119-b2001d25dc9a?auto=format&fit=crop&q=80&w=1400"},
            {"id": "svc-gynecology", "name": "Gynecology", "price": "",
             "description": "Women's health, check-ups and pregnancy care.",
             "photoUrl": "https://images.unsplash.com/photo-1590781829813-d54dcd4eef49?auto=format&fit=crop&q=80&w=1400"},
            {"id": "svc-ultrasound", "name": "Ultrasound", "price": "",
             "description": "Pregnancy, abdomen and more, after a consultation.",
             "photoUrl": "https://images.unsplash.com/photo-1687360844749-76cd4043d92d?auto=format&fit=crop&q=80&w=1400"},
            {"id": "svc-laboratory", "name": "Laboratory tests", "price": "",
             "description": "Express Lab, right inside the clinic. Results by QR code.",
             "photoUrl": "https://images.unsplash.com/photo-1599556147783-7edf67c327e0?auto=format&fit=crop&q=80&w=1400"},
            {"id": "svc-doula", "name": "Doula care and birth preparation", "price": "",
             "description": "Courses and support from our certified doula.",
             "photoUrl": ""},
        ],
        # FAQ: the "Good to know" questions from the team's site (src/i18n/en.json).
        "faq": [
            {"id": "faq-english", "question": "Do your doctors speak English?",
             "answer": "Yes. We consult in Kyrgyz, Russian and English, and some doctors also in Chinese, German and French."},
            {"id": "faq-choose-doctor", "question": "Can I choose a specific doctor?",
             "answer": "Yes, choose a doctor in the booking form. Or leave \"Any available doctor\" and reception will find the right one by age and need."},
            {"id": "faq-tests-first", "question": "Can I book an ultrasound or lab test directly?",
             "answer": "We see you for a consultation first, then the doctor arranges the tests you really need."},
            {"id": "faq-lab-results", "question": "Where do I see my lab results?",
             "answer": "Express Lab gives you a QR code to see your results. Send them to us on WhatsApp and your doctor adds them to your record."},
            {"id": "faq-documents", "question": "Do you prepare travel and insurance documents?",
             "answer": "Yes, medical documents for travel, insurance, school and employment."},
        ],
        # Announcements: the 30% lab discount is real (from the slides and the site's lab promo).
        # PLACEHOLDER: the start date is an example for the demo.
        "announcements": [
            {"id": "ann-lab-discount", "title": "30% off all lab tests",
             "message": "Our patients get a 30% discount on every test at the partner laboratory inside the clinic.",
             "date": "2026-12-01", "until": ""},
        ],
    }


def normalize_and_validate_time(raw: str, field_label: str) -> tuple[str | None, str | None]:
    """Validate a 24-hour HH:MM string. Rejects fake times like 27:00, 24:00, or 12:75."""
    value = str(raw or "").strip()
    if not value:
        return None, f"{field_label} is required when the day is open (use HH:MM, 00:00-23:59)."

    match = TIME_PATTERN.match(value)
    if not match:
        return None, f"Invalid {field_label} '{value}'. Use 24-hour HH:MM format (00:00-23:59)."

    hour = int(match.group(1))
    minute = int(match.group(2))
    if hour < 0 or hour > 23:
        return None, f"Blocked invalid {field_label} '{value}': hour must be 00-23 (not {hour:02d})."
    if minute < 0 or minute > 59:
        return None, f"Blocked invalid {field_label} '{value}': minutes must be 00-59 (not {minute:02d})."

    return f"{hour:02d}:{minute:02d}", None


def to_minutes(hhmm: str) -> int:
    hour, minute = hhmm.split(":")
    return int(hour) * 60 + int(minute)


def sanitize_photo_url(raw: str) -> tuple[str, str | None]:
    url = str(raw or "").strip()
    if not url:
        return "", None
    lower = url.lower()
    if lower.startswith("https://") or lower.startswith("http://") or lower.startswith("/"):
        return url, None
    return "", "Photo URL must start with https://, http://, or / (or leave blank)."


def validate_hours_row(row: dict[str, Any], index: int = 0) -> tuple[dict[str, Any], list[str]]:
    errors: list[str] = []
    row_id = str(row.get("id") or f"hrs-{uuid.uuid4().hex[:8]}").strip()
    day = str(row.get("day") or "").strip()
    closed = bool(row.get("closed", False))
    note = str(row.get("note") or "").strip()[:140]
    label = day or f"Row {index + 1}"

    if not day:
        errors.append(f"Opening Hours row {index + 1}: Day name is required.")
    for text_value in (day, note):
        unsafe_error = check_unsafe_text(text_value, f"Opening Hours row {index + 1}")
        if unsafe_error:
            errors.append(unsafe_error)

    norm_open = ""
    norm_close = ""
    if not closed:
        norm_open_res, err_open = normalize_and_validate_time(row.get("open", ""), f"{label} opening time")
        norm_close_res, err_close = normalize_and_validate_time(row.get("close", ""), f"{label} closing time")
        if err_open:
            errors.append(err_open)
        else:
            norm_open = norm_open_res or ""
        if err_close:
            errors.append(err_close)
        else:
            norm_close = norm_close_res or ""

        if norm_open and norm_close and to_minutes(norm_open) >= to_minutes(norm_close):
            errors.append(
                f"Blocked invalid range for {label}: closing time ({norm_close}) must be after opening time ({norm_open})."
            )
    else:
        if not note:
            note = "Closed"

    return (
        {
            "id": row_id,
            "day": day[:60],
            "open": norm_open,
            "close": norm_close,
            "closed": closed,
            "note": note,
        },
        errors,
    )


def validate_team_card(card: dict[str, Any], index: int = 0) -> tuple[dict[str, Any], list[str]]:
    errors: list[str] = []
    card_id = str(card.get("id") or f"tm-{uuid.uuid4().hex[:8]}").strip()
    name = str(card.get("name") or "").strip()
    role = str(card.get("role") or "").strip()
    languages = str(card.get("languages") or "").strip()[:120]
    bio = str(card.get("bio") or "").strip()[:400]
    photo_url, photo_err = sanitize_photo_url(card.get("photoUrl", ""))

    if not name:
        errors.append(f"Team Card {index + 1}: Full name is required.")
    if not role:
        errors.append(f"Team Card {index + 1} ({name or 'unnamed'}): Role / specialty is required.")
    if photo_err:
        errors.append(f"Team Card {index + 1} ({name or 'unnamed'}): {photo_err}")
    for text_value in (name, role, languages, bio):
        unsafe_error = check_unsafe_text(text_value, f"Team Card {index + 1}")
        if unsafe_error:
            errors.append(unsafe_error)

    return (
        {
            "id": card_id,
            "name": name[:80],
            "role": role[:100],
            "languages": languages,
            "bio": bio,
            "photoUrl": photo_url,
        },
        errors,
    )


def check_unsafe_text(value: str, where: str) -> str | None:
    """Return an error if the text contains an HTML tag like <script> or a javascript: link."""
    if UNSAFE_TEXT_PATTERN.search(str(value or "")):
        return f"Blocked unsafe text in {where}: HTML tags like <script> and javascript: links are not allowed."
    return None


def check_date(raw: str, field_label: str) -> tuple[str, str | None]:
    """Check a YYYY-MM-DD date and make sure it is a real calendar day (no 2026-02-30)."""
    value = str(raw or "").strip()
    if not DATE_PATTERN.match(value):
        return "", f"{field_label} must use the format YYYY-MM-DD (for example 2026-12-23)."
    try:
        date.fromisoformat(value)
    except ValueError:
        return "", f"Blocked fake date '{value}' in {field_label}: that day does not exist."
    return value, None


def validate_service(item: dict[str, Any], index: int = 0) -> tuple[dict[str, Any], list[str]]:
    """Check one service: name required, price blank or a positive whole number of som."""
    errors: list[str] = []
    item_id = str(item.get("id") or f"svc-{uuid.uuid4().hex[:8]}").strip()
    name = str(item.get("name") or "").strip()
    price = str(item.get("price") if item.get("price") is not None else "").strip().replace(" ", "")
    description = str(item.get("description") or "").strip()
    photo_url, photo_err = sanitize_photo_url(item.get("photoUrl", ""))
    label = f"Service {index + 1} ({name or 'unnamed'})"

    if not name:
        errors.append(f"Service {index + 1}: Service name is required.")
    if len(name) > 80:
        errors.append(f"{label}: Name must be 80 characters or less.")
    if len(description) > 300:
        errors.append(f"{label}: Description must be 300 characters or less.")
    # A price is optional, but if staff type one it must be a positive whole number
    if price and (not price.isdigit() or int(price) <= 0 or int(price) > 1000000):
        errors.append(f"Blocked invalid price '{price}' for {label}: use a positive whole number of som, like 1200.")
    if photo_err:
        errors.append(f"{label}: {photo_err}")
    for text_value in (name, description):
        unsafe_error = check_unsafe_text(text_value, label)
        if unsafe_error:
            errors.append(unsafe_error)

    clean_price = str(int(price)) if price.isdigit() and int(price) > 0 else ""
    return {"id": item_id, "name": name, "price": clean_price, "description": description, "photoUrl": photo_url}, errors


def validate_faq_item(item: dict[str, Any], index: int = 0) -> tuple[dict[str, Any], list[str]]:
    """Check one FAQ entry: question and answer are both required."""
    errors: list[str] = []
    item_id = str(item.get("id") or f"faq-{uuid.uuid4().hex[:8]}").strip()
    question = str(item.get("question") or "").strip()
    answer = str(item.get("answer") or "").strip()
    label = f"FAQ {index + 1}"

    if not question:
        errors.append(f"{label}: Question is required.")
    if not answer:
        errors.append(f"{label}: Answer is required.")
    if len(question) > 150:
        errors.append(f"{label}: Question must be 150 characters or less.")
    if len(answer) > 500:
        errors.append(f"{label}: Answer must be 500 characters or less.")
    for text_value in (question, answer):
        unsafe_error = check_unsafe_text(text_value, label)
        if unsafe_error:
            errors.append(unsafe_error)

    return {"id": item_id, "question": question, "answer": answer}, errors


def validate_announcement(item: dict[str, Any], index: int = 0) -> tuple[dict[str, Any], list[str]]:
    """Check one announcement: title, message and a real start date; end date is optional."""
    errors: list[str] = []
    item_id = str(item.get("id") or f"ann-{uuid.uuid4().hex[:8]}").strip()
    title = str(item.get("title") or "").strip()
    message = str(item.get("message") or "").strip()
    label = f"Announcement {index + 1} ({title or 'untitled'})"

    if not title:
        errors.append(f"Announcement {index + 1}: Title is required.")
    if not message:
        errors.append(f"{label}: Message is required.")
    if len(title) > 80:
        errors.append(f"{label}: Title must be 80 characters or less.")
    if len(message) > 300:
        errors.append(f"{label}: Message must be 300 characters or less.")

    start, start_error = check_date(item.get("date", ""), f"{label} start date")
    if start_error:
        errors.append(start_error)

    until = ""
    if str(item.get("until") or "").strip():
        until, until_error = check_date(item.get("until", ""), f"{label} end date")
        if until_error:
            errors.append(until_error)
        elif start and until < start:
            errors.append(f"Blocked invalid dates for {label}: end date ({until}) is before start date ({start}).")

    for text_value in (title, message):
        unsafe_error = check_unsafe_text(text_value, label)
        if unsafe_error:
            errors.append(unsafe_error)

    return {"id": item_id, "title": title, "message": message, "date": start, "until": until}, errors


# The three newer sections share the same add / edit / remove code.
# Each entry: state key -> (validator, id prefix, name of the field shown in summaries)
SIMPLE_SECTIONS = {
    "services": (validate_service, "svc", "name"),
    "faq": (validate_faq_item, "faq", "question"),
    "announcements": (validate_announcement, "ann", "title"),
}
# URL path -> state key, e.g. /api/services -> "services"
SIMPLE_SECTION_PATHS = {"services": "services", "faq": "faq", "announcements": "announcements"}


def validate_state(payload: Any) -> tuple[dict[str, Any], list[str]]:
    if not isinstance(payload, dict):
        return default_state(), ["Invalid payload: expected a JSON object."]

    hours_raw = payload.get("openingHours")
    team_raw = payload.get("team")
    errors: list[str] = []

    if not isinstance(hours_raw, list):
        errors.append("openingHours must be a list.")
        hours_raw = []
    if not isinstance(team_raw, list):
        errors.append("team must be a list.")
        team_raw = []

    clean_hours: list[dict[str, Any]] = []
    seen_hours_ids: set[str] = set()
    for idx, row in enumerate(hours_raw):
        if not isinstance(row, dict):
            errors.append(f"Opening Hours row {idx + 1} must be an object.")
            continue
        cleaned, row_errors = validate_hours_row(row, idx)
        if cleaned["id"] in seen_hours_ids:
            cleaned["id"] = f"hrs-{uuid.uuid4().hex[:8]}"
        seen_hours_ids.add(cleaned["id"])
        clean_hours.append(cleaned)
        errors.extend(row_errors)

    clean_team: list[dict[str, Any]] = []
    seen_team_ids: set[str] = set()
    for idx, card in enumerate(team_raw):
        if not isinstance(card, dict):
            errors.append(f"Team Card {idx + 1} must be an object.")
            continue
        cleaned, card_errors = validate_team_card(card, idx)
        if cleaned["id"] in seen_team_ids:
            cleaned["id"] = f"tm-{uuid.uuid4().hex[:8]}"
        seen_team_ids.add(cleaned["id"])
        clean_team.append(cleaned)
        errors.extend(card_errors)

    clean_state: dict[str, Any] = {"openingHours": clean_hours, "team": clean_team}

    # Check the three newer sections with their own validators
    for key, (validator, prefix, _label_field) in SIMPLE_SECTIONS.items():
        raw_list = payload.get(key)
        if not isinstance(raw_list, list):
            errors.append(f"{key} must be a list.")
            raw_list = []
        clean_list: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for idx, item in enumerate(raw_list):
            if not isinstance(item, dict):
                errors.append(f"{key} item {idx + 1} must be an object.")
                continue
            cleaned, item_errors = validator(item, idx)
            if cleaned["id"] in seen_ids:
                cleaned["id"] = f"{prefix}-{uuid.uuid4().hex[:8]}"
            seen_ids.add(cleaned["id"])
            clean_list.append(cleaned)
            errors.extend(item_errors)
        clean_state[key] = clean_list

    return clean_state, errors


def fill_missing_sections(partial: Any, current_state: dict[str, Any]) -> Any:
    """If a proposal or an old saved file leaves out a section, keep that section as it is now.

    This keeps sections isolated: an edit to one section can never erase another one.
    """
    if not isinstance(partial, dict):
        return partial
    merged = dict(partial)
    for key in SECTION_KEYS:
        if key not in merged:
            merged[key] = copy.deepcopy(current_state.get(key, []))
    return merged


def compute_diff_summary(old_state: dict[str, Any], new_state: dict[str, Any]) -> list[str]:
    changes: list[str] = []

    old_hours = {r["id"]: r for r in old_state.get("openingHours", [])}
    new_hours = {r["id"]: r for r in new_state.get("openingHours", [])}

    for row in new_state.get("openingHours", []):
        rid = row["id"]
        if rid not in old_hours:
            hrs_txt = "Closed" if row["closed"] else f"{row['open']}-{row['close']}"
            changes.append(f"Added Opening Hours row: {row['day']} ({hrs_txt})")
        else:
            prev = old_hours[rid]
            if prev != row:
                prev_txt = "Closed" if prev["closed"] else f"{prev['open']}-{prev['close']}"
                new_txt = "Closed" if row["closed"] else f"{row['open']}-{row['close']}"
                if prev["day"] != row["day"]:
                    changes.append(f"Renamed hours row: {prev['day']} -> {row['day']} ({new_txt})")
                elif prev_txt != new_txt:
                    changes.append(f"Updated {row['day']} hours: {prev_txt} -> {new_txt}")
                else:
                    changes.append(f"Updated {row['day']} note: '{row['note']}'")

    for rid, prev in old_hours.items():
        if rid not in new_hours:
            changes.append(f"Removed Opening Hours row: {prev['day']}")

    old_team = {c["id"]: c for c in old_state.get("team", [])}
    new_team = {c["id"]: c for c in new_state.get("team", [])}

    for card in new_state.get("team", []):
        cid = card["id"]
        if cid not in old_team:
            changes.append(f"Added Team Card: {card['name']} ({card['role']})")
        else:
            prev = old_team[cid]
            if prev != card:
                fields = [
                    k for k in ("name", "role", "languages", "bio", "photoUrl") if prev.get(k) != card.get(k)
                ]
                detail = ", ".join(fields) if fields else "details"
                changes.append(f"Updated Team Card {card['name']} ({detail})")

    for cid, prev in old_team.items():
        if cid not in new_team:
            changes.append(f"Removed Team Card: {prev['name']}")

    # Same added / updated / removed summary for Services, FAQ and Announcements
    section_names = {"services": "Service", "faq": "FAQ", "announcements": "Announcement"}
    for key, (_validator, _prefix, label_field) in SIMPLE_SECTIONS.items():
        old_items = {item["id"]: item for item in old_state.get(key, [])}
        new_items = {item["id"]: item for item in new_state.get(key, [])}
        name = section_names[key]
        for item in new_state.get(key, []):
            if item["id"] not in old_items:
                changes.append(f"Added {name}: {item[label_field]}")
            elif old_items[item["id"]] != item:
                prev = old_items[item["id"]]
                fields = [k for k in item if prev.get(k) != item.get(k)]
                changes.append(f"Updated {name} {item[label_field]} ({', '.join(fields)})")
        for item_id, prev in old_items.items():
            if item_id not in new_items:
                changes.append(f"Removed {name}: {prev[label_field]}")

    return changes


def supabase_enabled() -> bool:
    """Supabase is used only when both env vars were found at start-up."""
    return bool(SUPABASE_URL and SUPABASE_KEY)


def _supabase_request(method: str, url: str, body: Any = None, extra_headers: dict[str, str] | None = None) -> Any:
    """Send one request to the Supabase REST API (no extra library needed, only urllib)."""
    headers = {
        "apikey": SUPABASE_KEY,
        "Content-Type": "application/json",
    }
    # Old-style keys are JWTs (start with "eyJ") and also go in Authorization.
    # New keys (sb_secret_...) must only be sent as apikey, or Supabase answers 401.
    if SUPABASE_KEY.startswith("eyJ"):
        headers["Authorization"] = f"Bearer {SUPABASE_KEY}"
    if extra_headers:
        headers.update(extra_headers)
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(request, timeout=10) as response:
        raw = response.read().decode("utf-8")
    return json.loads(raw) if raw else None


def load_from_supabase() -> dict[str, Any] | None:
    """Read the saved CMS row from Supabase. Returns None if the row does not exist yet."""
    url = f"{SUPABASE_URL}/rest/v1/{SUPABASE_TABLE}?id=eq.{SUPABASE_ROW_ID}&select=data"
    rows = _supabase_request("GET", url)
    if rows:
        return rows[0].get("data")
    return None


def save_to_supabase(state: dict[str, Any]) -> None:
    """Insert or update (upsert) the one CMS row in Supabase."""
    url = f"{SUPABASE_URL}/rest/v1/{SUPABASE_TABLE}"
    _supabase_request(
        "POST",
        url,
        body=[{"id": SUPABASE_ROW_ID, "data": state}],
        extra_headers={"Prefer": "resolution=merge-duplicates,return=minimal"},
    )


def load_from_json_file() -> dict[str, Any] | None:
    if DATA_FILE.exists():
        try:
            return json.loads(DATA_FILE.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
    return None


def save_state_to_disk(state: dict[str, Any]) -> None:
    DATA_FILE.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def load_initial_state() -> dict[str, Any]:
    """Load saved content: Supabase first (if set up), then cms_data.json, then the seed content."""
    loaded = None
    if supabase_enabled():
        try:
            loaded = load_from_supabase()
            print("[MercyMed CMS] Loaded content from Supabase." if loaded else "[MercyMed CMS] Supabase row is empty, using seed content.")
        except (urllib.error.URLError, ValueError, OSError) as exc:
            print(f"[MercyMed CMS] Could not reach Supabase ({exc}). Falling back to cms_data.json.")
    if loaded is None:
        loaded = load_from_json_file()
    if loaded is not None:
        # Older saved files may not have the 3 new sections yet: add them from the seed content
        clean, errs = validate_state(fill_missing_sections(loaded, default_state()))
        if not errs:
            return clean
    return default_state()


def save_state(state: dict[str, Any]) -> str:
    """Save to Supabase when it is set up, and always keep a local cms_data.json copy.

    Returns where the data was saved, so the panel can show it.
    """
    save_state_to_disk(state)
    if supabase_enabled():
        try:
            save_to_supabase(state)
            return "supabase"
        except (urllib.error.URLError, ValueError, OSError) as exc:
            print(f"[MercyMed CMS] Supabase save failed ({exc}). Saved to cms_data.json only.")
            return "json (Supabase failed)"
    return "json"


# ---------------------------------------------------------------------------
# Offline deterministic plain-English proposal engine (0 tokens, no API key)
# ---------------------------------------------------------------------------


def _extract_days_from_text(lower: str) -> list[str]:
    if "mon-fri" in lower or "mon to fri" in lower or "monday to friday" in lower or "monday-friday" in lower or "weekdays" in lower:
        return WEEKDAYS[:5]
    if "weekend" in lower:
        return WEEKDAYS[5:]
    if "every day" in lower or "all days" in lower:
        return list(WEEKDAYS)

    found: list[str] = []
    tokens = re.findall(r"[a-z]+", lower)
    for tok in tokens:
        day = DAY_ALIASES.get(tok)
        if day and day not in found:
            found.append(day)
    return found


def _offline_result(current_state: dict[str, Any], proposed: dict[str, Any], summary: str) -> dict[str, Any]:
    """Validate an offline proposal and package it for Preview (nothing is saved here)."""
    clean, errs = validate_state(proposed)
    if errs:
        return {"ok": False, "mode": "offline", "tokensUsed": 0, "error": " ".join(errs)}
    return {
        "ok": True,
        "mode": "offline",
        "tokensUsed": 0,
        "summary": summary + " Review before saving.",
        "changes": compute_diff_summary(current_state, clean),
        "proposedState": clean,
    }


def _find_item(items: list[dict[str, Any]], field: str, words: str) -> dict[str, Any] | None:
    """Find the first item whose field contains the given words (case does not matter)."""
    words = words.strip().strip(".?").lower()
    for item in items:
        if words and words in item[field].lower():
            return item
    return None


def propose_offline_new_sections(text: str, current_state: dict[str, Any]) -> dict[str, Any] | None:
    """Offline commands for Services, FAQ and Announcements.

    Returns None when the text is not about these sections, so the older
    Opening Hours / Team commands can try it next.
    """
    lower = text.lower()
    proposed = copy.deepcopy(current_state)

    # Block <script> and javascript: before doing anything else
    unsafe_error = check_unsafe_text(text, "your request")
    if unsafe_error:
        return {"ok": False, "mode": "offline", "tokensUsed": 0, "error": unsafe_error}

    # --- Services ---
    # "Add service Audiometry, 800, Hearing test for children"
    match = re.match(r"^add\s+service\s+(.+)$", text, flags=re.IGNORECASE)
    if match:
        parts = [p.strip() for p in match.group(1).split(",")]
        new_item = {"id": f"svc-{uuid.uuid4().hex[:8]}", "name": parts[0], "price": "", "description": ""}
        if len(parts) > 1:
            new_item["price"] = parts[1].lower().replace("som", "").strip()
        if len(parts) > 2:
            new_item["description"] = ", ".join(parts[2:])
        proposed["services"].append(new_item)
        return _offline_result(current_state, proposed, f"Proposed adding service '{parts[0]}'.")

    # "Set EKG price to 1200" or "Change price of EKG to 1200"
    match = re.match(r"^(?:set|change|update)\s+(?:the\s+)?(?:price\s+of\s+(.+?)|(.+?)\s+price)\s+to\s+(\S+)", text, flags=re.IGNORECASE)
    if match:
        service_words = match.group(1) or match.group(2)
        service = _find_item(proposed["services"], "name", service_words)
        if not service:
            return {"ok": False, "mode": "offline", "tokensUsed": 0, "error": f"No service matches '{service_words}'."}
        service["price"] = match.group(3).lower().replace("som", "").strip(" .")
        return _offline_result(current_state, proposed, f"Proposed setting the price of '{service['name']}'.")

    # "Remove service Audiometry"
    match = re.match(r"^(?:remove|delete)\s+service\s+(.+)$", text, flags=re.IGNORECASE)
    if match:
        service = _find_item(proposed["services"], "name", match.group(1))
        if not service:
            return {"ok": False, "mode": "offline", "tokensUsed": 0, "error": f"No service matches '{match.group(1)}'."}
        proposed["services"] = [s for s in proposed["services"] if s["id"] != service["id"]]
        return _offline_result(current_state, proposed, f"Proposed removing service '{service['name']}'.")

    # --- FAQ ---
    # "Add FAQ Do you accept walk-ins? Yes, during opening hours."
    match = re.match(r"^add\s+faq\s+(.+?\?)\s*(.*)$", text, flags=re.IGNORECASE)
    if match:
        proposed["faq"].append(
            {"id": f"faq-{uuid.uuid4().hex[:8]}", "question": match.group(1).strip(), "answer": match.group(2).strip()}
        )
        return _offline_result(current_state, proposed, "Proposed adding a new FAQ.")
    if lower.startswith("add faq"):
        return {"ok": False, "mode": "offline", "tokensUsed": 0, "error": "Write the question with a ? and then the answer, e.g. 'Add FAQ Do you accept walk-ins? Yes, during opening hours.'"}

    # "Remove FAQ walk-ins"
    match = re.match(r"^(?:remove|delete)\s+faq\s+(.+)$", text, flags=re.IGNORECASE)
    if match:
        faq_item = _find_item(proposed["faq"], "question", match.group(1))
        if not faq_item:
            return {"ok": False, "mode": "offline", "tokensUsed": 0, "error": f"No FAQ question matches '{match.group(1)}'."}
        proposed["faq"] = [f for f in proposed["faq"] if f["id"] != faq_item["id"]]
        return _offline_result(current_state, proposed, f"Proposed removing FAQ '{faq_item['question']}'.")

    # --- Announcements ---
    # "Post announcement New Year hours: Closed on January 1 on 2026-12-28 until 2027-01-02"
    match = re.match(r"^(?:post|add)\s+announcement\s+(.+?):\s*(.+)$", text, flags=re.IGNORECASE)
    if match:
        rest = match.group(2)
        dates = re.findall(r"\b\d{4}-\d{2}-\d{2}\b", rest)
        message = re.sub(r"\s*\b(?:on|from|until|to)?\s*\d{4}-\d{2}-\d{2}\b", "", rest).strip(" .,")
        new_item = {
            "id": f"ann-{uuid.uuid4().hex[:8]}",
            "title": match.group(1).strip(),
            "message": message,
            "date": dates[0] if dates else date.today().isoformat(),
            "until": dates[1] if len(dates) > 1 else "",
        }
        proposed["announcements"].append(new_item)
        return _offline_result(current_state, proposed, f"Proposed posting announcement '{new_item['title']}'.")
    if lower.startswith("post announcement") or lower.startswith("add announcement"):
        return {"ok": False, "mode": "offline", "tokensUsed": 0, "error": "Write a title, a colon, then the message, e.g. 'Post announcement Holiday hours: Closed on January 1 on 2026-12-28'."}

    # "Remove announcement residents"
    match = re.match(r"^(?:remove|delete)\s+announcement\s+(.+)$", text, flags=re.IGNORECASE)
    if match:
        announcement = _find_item(proposed["announcements"], "title", match.group(1))
        if not announcement:
            return {"ok": False, "mode": "offline", "tokensUsed": 0, "error": f"No announcement title matches '{match.group(1)}'."}
        proposed["announcements"] = [a for a in proposed["announcements"] if a["id"] != announcement["id"]]
        return _offline_result(current_state, proposed, f"Proposed removing announcement '{announcement['title']}'.")

    return None


def propose_offline(prompt: str, current_state: dict[str, Any]) -> dict[str, Any]:
    text = prompt.strip()
    lower = text.lower()
    if not text:
        return {"ok": False, "error": "Please describe the change you want in plain English."}

    # 1. Immediately check for fake/invalid HH:MM times in the user's request
    for m in ANY_TIME_IN_TEXT.finditer(text):
        hour = int(m.group(1))
        minute = int(m.group(2))
        if hour > 23 or minute > 59:
            return {
                "ok": False,
                "mode": "offline",
                "tokensUsed": 0,
                "error": (
                    f"Blocked fake/invalid time '{m.group(0)}'. "
                    "Opening and closing times must use valid 24-hour format (00:00–23:59)."
                ),
            }

    # 1b. Commands for Services, FAQ and Announcements
    new_section_result = propose_offline_new_sections(text, current_state)
    if new_section_result is not None:
        return new_section_result

    proposed = copy.deepcopy(current_state)
    hours_list = proposed["openingHours"]
    team_list = proposed["team"]

    # 2. Check for removing a team card
    remove_match = re.match(r"^(?:remove|delete|drop)\s+(.+)$", text, flags=re.IGNORECASE)
    if remove_match:
        target = remove_match.group(1).strip().strip(".").lower()
        target_clean = re.sub(r"^(?:dr\.?|doctor|row|hours?|team\s+member|card)\s+", "", target).strip()

        # Try removing opening hours row first if a day/holiday keyword is explicitly used
        target_days = _extract_days_from_text(target)
        if ("row" in lower or "hour" in lower or "holiday" in lower) or (target_days and not any(target_clean in c["name"].lower() for c in team_list)):
            before = len(hours_list)
            proposed["openingHours"] = [
                r for r in hours_list
                if r["day"].lower() not in target_clean
                and target_clean not in r["day"].lower()
                and r["day"] not in target_days
            ]
            if len(proposed["openingHours"]) < before:
                changes = compute_diff_summary(current_state, proposed)
                return {
                    "ok": True,
                    "mode": "offline",
                    "tokensUsed": 0,
                    "summary": f"Proposed removing {before - len(proposed['openingHours'])} opening hours row(s). Review before saving.",
                    "changes": changes,
                    "proposedState": proposed,
                }

        # Try removing a team card
        before_team = len(team_list)
        proposed["team"] = [
            c for c in team_list
            if target_clean not in c["name"].lower() and target not in c["name"].lower()
        ]
        if len(proposed["team"]) < before_team:
            changes = compute_diff_summary(current_state, proposed)
            return {
                "ok": True,
                "mode": "offline",
                "tokensUsed": 0,
                "summary": f"Proposed removing {before_team - len(proposed['team'])} team card(s). Review before saving.",
                "changes": changes,
                "proposedState": proposed,
            }

    # 3. Adding a team member (e.g. "Add Dr. Aida Sultanova, Pediatrician, Kyrgyz and Russian")
    if lower.startswith("add ") and not any(k in lower for k in ("holiday", "hours", "row", "opening", "closed")):
        body = text[4:].strip().strip(".")
        parts = [p.strip() for p in re.split(r"[,;\n|—–]+|\s+-\s+", body) if p.strip()]
        if len(parts) >= 2:
            name = re.sub(r"^dr\.?\s+", "", parts[0], flags=re.IGNORECASE).strip()
            role = parts[1].strip()
            languages = ""
            bio_parts: list[str] = []
            for extra in parts[2:]:
                extra_l = extra.lower()
                if extra_l.startswith("speaks ") or extra_l.startswith("languages:"):
                    languages = re.sub(r"^(?:speaks|languages:)\s*", "", extra, flags=re.IGNORECASE).strip()
                elif extra_l.startswith("bio:"):
                    bio_parts.append(re.sub(r"^bio:\s*", "", extra, flags=re.IGNORECASE).strip())
                else:
                    bio_parts.append(extra)
            new_card = {
                "id": f"tm-{uuid.uuid4().hex[:8]}",
                "name": name,
                "role": role,
                "languages": languages or "Kyrgyz, Russian",
                "bio": " ".join(bio_parts) if bio_parts else f"{role} joining the MercyMed care team in Bishkek.",
                "photoUrl": "",
            }
            team_list.append(new_card)
            clean, errs = validate_state(proposed)
            if errs:
                return {"ok": False, "mode": "offline", "tokensUsed": 0, "error": " ".join(errs)}
            return {
                "ok": True,
                "mode": "offline",
                "tokensUsed": 0,
                "summary": f"Proposed adding {new_card['name']} ({new_card['role']}). Review before saving.",
                "changes": compute_diff_summary(current_state, clean),
                "proposedState": clean,
            }

    # 4. Adding a custom opening hours row (e.g. "Add Public Holidays closed" or "Add Holiday 10:00-14:00")
    if lower.startswith("add ") and any(k in lower for k in ("holiday", "row", "hours", "closed", "special")):
        raw_day = re.sub(r"^add\s+", "", text, flags=re.IGNORECASE)
        raw_day = re.sub(r"\b(?:closed|open|hours?|row|\d{1,2}:\d{2}|to|-)\b", "", raw_day, flags=re.IGNORECASE).strip(" ,.-:")
        day_label = raw_day or "Public Holidays"
        times = [f"{int(m.group(1)):02d}:{m.group(2)}" for m in ANY_TIME_IN_TEXT.finditer(text)]
        if "closed" in lower or len(times) < 2:
            new_row = {
                "id": f"hrs-{uuid.uuid4().hex[:8]}",
                "day": day_label,
                "open": "",
                "close": "",
                "closed": True,
                "note": "Closed",
            }
        else:
            new_row = {
                "id": f"hrs-{uuid.uuid4().hex[:8]}",
                "day": day_label,
                "open": times[0],
                "close": times[1],
                "closed": False,
                "note": "Special hours",
            }
        hours_list.append(new_row)
        clean, errs = validate_state(proposed)
        if errs:
            return {"ok": False, "mode": "offline", "tokensUsed": 0, "error": " ".join(errs)}
        return {
            "ok": True,
            "mode": "offline",
            "tokensUsed": 0,
            "summary": f"Proposed adding opening hours row '{day_label}'. Review before saving.",
            "changes": compute_diff_summary(current_state, clean),
            "proposedState": clean,
        }

    # 5. Updating a team member's role / bio / languages
    for card in team_list:
        full_name_l = card["name"].lower()
        first_name_l = full_name_l.split()[0]
        if full_name_l in lower or (len(first_name_l) >= 4 and re.search(rf"\b{re.escape(first_name_l)}\b", lower)):
            role_match = re.search(r"\b(?:role|title|specialty)\s+(?:to|is)\s+(.+)$", text, flags=re.IGNORECASE)
            bio_match = re.search(r"\b(?:bio|description|about)\s+(?:to|is)\s+(.+)$", text, flags=re.IGNORECASE)
            lang_match = re.search(r"\b(?:languages?|speaks)\s+(?:to|is|:)?\s*(.+)$", text, flags=re.IGNORECASE)
            updated = False
            if role_match:
                card["role"] = role_match.group(1).strip().strip(".")
                updated = True
            if bio_match:
                card["bio"] = bio_match.group(1).strip()
                updated = True
            if lang_match and not role_match and not bio_match:
                card["languages"] = lang_match.group(1).strip().strip(".")
                updated = True
            if updated:
                clean, errs = validate_state(proposed)
                if errs:
                    return {"ok": False, "mode": "offline", "tokensUsed": 0, "error": " ".join(errs)}
                return {
                    "ok": True,
                    "mode": "offline",
                    "tokensUsed": 0,
                    "summary": f"Proposed updating {card['name']}. Review before saving.",
                    "changes": compute_diff_summary(current_state, clean),
                    "proposedState": clean,
                }

    # 6. Opening hours edits (close day, or set HH:MM-HH:MM)
    target_days = _extract_days_from_text(lower)
    times = [f"{int(m.group(1)):02d}:{m.group(2)}" for m in ANY_TIME_IN_TEXT.finditer(text)]

    if target_days and ("close" in lower or "closed" in lower) and len(times) < 2:
        for row in hours_list:
            if row["day"] in target_days:
                row["closed"] = True
                row["open"] = ""
                row["close"] = ""
                row["note"] = "Closed"
        clean, errs = validate_state(proposed)
        if errs:
            return {"ok": False, "mode": "offline", "tokensUsed": 0, "error": " ".join(errs)}
        changes = compute_diff_summary(current_state, clean)
        if not changes:
            return {"ok": True, "mode": "offline", "tokensUsed": 0, "summary": "Those days are already marked closed.", "changes": [], "proposedState": clean}
        return {
            "ok": True,
            "mode": "offline",
            "tokensUsed": 0,
            "summary": f"Proposed marking {', '.join(target_days)} as closed. Review before saving.",
            "changes": changes,
            "proposedState": clean,
        }

    if target_days and len(times) >= 2:
        open_t, close_t = times[0], times[1]
        for row in hours_list:
            if row["day"] in target_days:
                row["closed"] = False
                row["open"] = open_t
                row["close"] = close_t
                if row["note"] == "Closed":
                    row["note"] = "Scheduled visits"
        clean, errs = validate_state(proposed)
        if errs:
            return {"ok": False, "mode": "offline", "tokensUsed": 0, "error": " ".join(errs)}
        changes = compute_diff_summary(current_state, clean)
        return {
            "ok": True,
            "mode": "offline",
            "tokensUsed": 0,
            "summary": f"Proposed setting {', '.join(target_days)} to {open_t}–{close_t}. Review before saving.",
            "changes": changes,
            "proposedState": clean,
        }

    # If user didn't name a day, give clear guidance & examples
    return {
        "ok": False,
        "mode": "offline",
        "tokensUsed": 0,
        "error": (
            "Offline parser didn't match that command. Try examples like: "
            "'Change Saturday hours to 09:00-15:00', 'Close Sunday', "
            "'Add Public Holidays closed', 'Add Aida Sultanova, Pediatrician, Speaks Kyrgyz, Russian', "
            "'Update Lukas role to Lead Pediatrician', 'Remove Madison Smith', "
            "'Add service Audiometry, 800, Hearing test', 'Set EKG price to 1200', "
            "'Add FAQ Do you accept walk-ins? Yes, during opening hours.', "
            "'Post announcement Holiday hours: Closed on January 1 on 2026-12-28', or 'Remove announcement residents'."
        ),
    }


# ---------------------------------------------------------------------------
# Live Antigravity SDK AI proposal engine (model="gemini-3.5-flash-lite")
# ---------------------------------------------------------------------------

AI_SYSTEM_PROMPT = """You are the MercyMed Staff CMS assistant.
You receive:
1) Current JSON state containing five sections: "openingHours", "team", "services", "faq", "announcements".
2) A staff member's plain-English edit request.

Your job is to PROPOSE an updated JSON object for preview. NEVER invent fake clinic data.
Strict rules:
- Use valid 24-hour HH:MM times ONLY (00:00 to 23:59). Closing time must be strictly after opening time.
- If the user asks for an impossible/fake time (e.g., 27:00, 24:30, 12:99, or closing before opening), set "ok": false and explain why in "error".
- Service prices are text holding a positive whole number of som (e.g. "1200"), or "" if unknown. Block negative, zero or non-number prices.
- Announcement "date" and "until" use YYYY-MM-DD and must be real days; "until" may be "" and must not be before "date".
- Never put HTML tags (like <script>) or javascript: links in any text. If asked to, set "ok": false.
- Change ONLY the section the staff member asked about. Copy every other section exactly as it is.
- Preserve existing item "id" fields when editing or keeping rows/cards.
- Keep every field of an item you edit (like "photoUrl") unless the staff member asks to change it.
- For newly added items, generate short unique ids starting with "hrs-", "tm-", "svc-", "faq-" or "ann-".
- Respond with ONLY a valid JSON object (no markdown fences, no commentary).
- Put in "changedSections" ONLY the section(s) you change, each as its FULL updated list
  (every item of that section, edited or not). Leave every other section out: the server keeps it.
- Double-check the JSON: a comma between every two items and every two fields, all quotes closed.
The reply must match:
{
  "ok": true,
  "summary": "One sentence describing the proposed edit",
  "changedSections": { "openingHours": [...] }
}
OR on invalid/unsupported request:
{
  "ok": false,
  "error": "Clear explanation of what was blocked or missing"
}"""


_MISSING_COMMA_FIXES = [
    # a value or closing bracket followed (after spaces/newlines) by the next "key" or item,
    # with the comma between them left out by the model
    (re.compile(r'("|\d|true|false|null|\}|\])(\s*\n\s*)("|\{|\[)'), r"\1,\2\3"),
    (re.compile(r"\}(\s*)\{"), r"},\1{"),
    (re.compile(r"\](\s*)\["), r"],\1["),
]
_TRAILING_COMMA = re.compile(r",(\s*[}\]])")


def _json_candidate(raw: str) -> str:
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise ValueError("AI response did not contain a JSON object.")
    return text[start : end + 1]


def _repair_json_text(text: str) -> str:
    """Fix the two slips the model makes most: a missing comma at a line break, and a trailing comma."""
    fixed = text
    for pattern, repl in _MISSING_COMMA_FIXES:
        fixed = pattern.sub(repl, fixed)
    # a comma we just added after "[" or "{" or before "]" or "}" is never right
    fixed = re.sub(r"([\[{]\s*),", r"\1", fixed)
    return _TRAILING_COMMA.sub(r"\1", fixed)


def _candidate_objects(text: str) -> list[dict[str, Any]]:
    """Every top-level JSON object in the text that carries an "ok" field, in order.

    When Gemini is busy the SDK retries a step, and the text can then hold a cut-off
    first answer followed by the full second answer. Reading each object on its own
    lets us skip the broken piece and keep the complete one.
    """
    decoder = json.JSONDecoder(strict=False)
    found: list[dict[str, Any]] = []
    pos = text.find("{")
    while pos != -1:
        try:
            obj, end = decoder.raw_decode(text, pos)
        except json.JSONDecodeError:
            pos = text.find("{", pos + 1)
            continue
        if isinstance(obj, dict) and "ok" in obj:
            found.append(obj)
            pos = text.find("{", end)
        else:
            pos = text.find("{", pos + 1)
    return found


def _extract_json_object(raw: str) -> dict[str, Any]:
    text = _json_candidate(raw)
    # strict=False: the model sometimes puts raw line breaks or tabs inside a
    # JSON string, which plain json.loads rejects as "Invalid control character".
    try:
        parsed = json.loads(text, strict=False)
    except json.JSONDecodeError as first_error:
        objects = _candidate_objects(text) or _candidate_objects(_repair_json_text(text))
        if not objects:
            try:
                objects = [json.loads(_repair_json_text(text), strict=False)]
            except json.JSONDecodeError:
                raise first_error
        parsed = objects[-1]
    if not isinstance(parsed, dict):
        raise ValueError("AI response was not a JSON object.")
    return parsed


AI_MAX_ATTEMPTS = 3  # the first answer plus up to two retries when the answer is not readable JSON


async def _ask_antigravity(user_message: str) -> str:
    from google.antigravity import Agent, CapabilitiesConfig, LocalAgentConfig

    config = LocalAgentConfig(
        model=MODEL_NAME,
        system_instructions=AI_SYSTEM_PROMPT,
        capabilities=CapabilitiesConfig(enabled_tools=[]),
    )
    async with Agent(config) as agent:
        response = await agent.chat(user_message)
        return await response.text()


def _proposal_sections(parsed: dict[str, Any]) -> Any:
    """Read the changed sections from the AI answer (older answers send a whole proposedState)."""
    changed = parsed.get("changedSections")
    if changed is None:
        changed = parsed.get("proposedState")
    if not isinstance(changed, dict):
        raise ValueError("AI response had no changedSections object.")
    return {key: value for key, value in changed.items() if key in SECTION_KEYS}


async def _run_antigravity_proposal(prompt: str, current_state: dict[str, Any]) -> dict[str, Any]:
    base_message = (
        f"CURRENT_STATE:\n{json.dumps(current_state, ensure_ascii=False, separators=(',', ':'))}\n\n"
        f"STAFF_REQUEST:\n{prompt}"
    )
    message = base_message
    last_error: Exception | None = None
    parsed: dict[str, Any] | None = None
    changed: Any = None
    for attempt in range(AI_MAX_ATTEMPTS):
        raw_text = await _ask_antigravity(message)
        try:
            parsed = _extract_json_object(raw_text)
            if parsed.get("ok"):
                changed = _proposal_sections(parsed)
            break
        except (ValueError, json.JSONDecodeError) as exc:
            last_error = exc
            parsed = None
            snippet = raw_text if len(raw_text) <= 400 else raw_text[:200] + " ... " + raw_text[-200:]
            print(
                f"[MercyMed CMS] AI answer {attempt + 1} was not usable JSON ({len(raw_text)} chars): {exc} | "
                + snippet.replace("\n", " "),
                file=sys.stderr,
            )
            message = (
                base_message
                + "\n\nYOUR PREVIOUS ANSWER COULD NOT BE READ AS JSON "
                + f"({exc}). Answer again with ONLY one valid JSON object in the required format, "
                + "and only the changed section(s) in changedSections."
            )

    if parsed is None:
        # The model never gave readable JSON. The local plain-English parser handles the
        # common requests, so use it when it understands the request; its checks are the same.
        fallback = propose_offline(prompt, current_state)
        if fallback.get("ok"):
            fallback["mode"] = "ai"
            fallback.pop("tokensUsed", None)
            fallback["model"] = MODEL_NAME
            fallback["summary"] = (
                str(fallback.get("summary") or "Proposed changes ready for preview.")
                + " (The AI answer could not be read, so the built-in parser prepared this preview.)"
            )
            return fallback
        raise last_error or ValueError("AI response could not be read.")

    if not parsed.get("ok"):
        return {
            "ok": False,
            "mode": "ai",
            "model": MODEL_NAME,
            "error": str(parsed.get("error") or "The AI could not safely apply that edit."),
        }

    proposed_raw = fill_missing_sections(changed, current_state)
    clean, errs = validate_state(proposed_raw)
    if errs:
        return {
            "ok": False,
            "mode": "ai",
            "model": MODEL_NAME,
            "error": "Blocked invalid AI proposal: " + " ".join(errs),
        }

    return {
        "ok": True,
        "mode": "ai",
        "model": MODEL_NAME,
        "summary": str(parsed.get("summary") or "Proposed changes ready for preview."),
        "changes": compute_diff_summary(current_state, clean),
        "proposedState": clean,
    }


def propose_with_ai(prompt: str, current_state: dict[str, Any]) -> dict[str, Any]:
    if not prompt.strip():
        return {"ok": False, "mode": "ai", "model": MODEL_NAME, "error": "Please enter a request in plain English."}

    # Pre-block <script> and javascript: before spending tokens
    unsafe_error = check_unsafe_text(prompt, "your request")
    if unsafe_error:
        return {"ok": False, "mode": "ai", "model": MODEL_NAME, "tokensUsed": 0, "error": unsafe_error + " (0 tokens spent)"}

    # Pre-block obviously fake HH:MM times before spending tokens
    for m in ANY_TIME_IN_TEXT.finditer(prompt):
        hour = int(m.group(1))
        minute = int(m.group(2))
        if hour > 23 or minute > 59:
            return {
                "ok": False,
                "mode": "ai",
                "model": MODEL_NAME,
                "tokensUsed": 0,
                "error": (
                    f"Blocked fake/invalid time '{m.group(0)}' (0 tokens spent). "
                    "Use valid 24-hour times from 00:00 to 23:59."
                ),
            }

    # Pre-block negative prices before spending tokens (the model might drop the minus sign)
    if NEGATIVE_PRICE_IN_TEXT.search(prompt):
        return {
            "ok": False,
            "mode": "ai",
            "model": MODEL_NAME,
            "tokensUsed": 0,
            "error": "Blocked negative price (0 tokens spent). Prices must be a positive whole number of som, like 1200.",
        }

    try:
        import google.antigravity  # noqa: F401
    except ImportError:
        return {
            "ok": False,
            "mode": "ai",
            "model": MODEL_NAME,
            "error": (
                "google-antigravity SDK is not installed. Run `pip install -r requirements.txt` "
                "or start the server with `python3 app.py --offline`."
            ),
        }

    if not os.environ.get("GEMINI_API_KEY"):
        return {
            "ok": False,
            "mode": "ai",
            "model": MODEL_NAME,
            "error": (
                "GEMINI_API_KEY environment variable is missing. Set GEMINI_API_KEY for live "
                "gemini-3.5-flash-lite mode, or restart with `python3 app.py --offline`."
            ),
        }

    try:
        return asyncio.run(_run_antigravity_proposal(prompt, current_state))
    except Exception as exc:
        return {
            "ok": False,
            "mode": "ai",
            "model": MODEL_NAME,
            "error": f"AI proposal failed: {exc}",
        }


# ---------------------------------------------------------------------------
# Team site: put the CMS content into the team's MercyMed pages
# ---------------------------------------------------------------------------
# The team's site files stay exactly as the team built them. This code only
# changes the copy of a page that is being sent to the browser.

SITE_HOME_PAGE = BASE_DIR / "en" / "index.html"   # the English home page of the team site
SITE_HOURS_TEXT = "Opening hours to be confirmed"  # what the team site shows today for hours
NO_PHOTO_SERVICE = "/images/clinic/checkup-stethoscope.jpg"  # a clinic photo for services without one

# Files of the team site the app may send, and their content types
SITE_FILE_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
    ".xml": "application/xml; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
}


def esc(value: Any) -> str:
    """Make text safe to put inside HTML (turns < > & " into harmless codes)."""
    return html.escape(str(value or ""), quote=True)


def find_div_end(page: str, start: int) -> int:
    """Find where the <div> that opens at `start` closes, counting the divs inside it."""
    depth = 0
    pos = start
    while True:
        next_open = page.find("<div", pos)
        next_close = page.find("</div>", pos)
        if next_close == -1:
            return -1
        if next_open != -1 and next_open < next_close:
            depth += 1
            pos = next_open + 4
        else:
            depth -= 1
            pos = next_close + 6
            if depth == 0:
                return next_close


def replace_div_inside(page: str, after_marker: str, div_tag: str, new_inner: str) -> str:
    """Swap what is inside the first `div_tag` found after `after_marker`.

    If the team site ever changes and a marker is missing, the page is sent as it is.
    """
    marker_at = page.find(after_marker)
    if marker_at == -1:
        return page
    div_at = page.find(div_tag, marker_at)
    if div_at == -1:
        return page
    end = find_div_end(page, div_at)
    if end == -1:
        return page
    inner_start = div_at + len(div_tag)
    return page[:inner_start] + new_inner + page[end:]


def editable_attrs(preview: bool, section: str, item_id: str) -> tuple[str, str]:
    """In the CMS preview, mark an item so a click opens it in the editor (0 tokens).

    Returns an extra class and extra attributes. On the public site both are empty.
    """
    if not preview:
        return "", ""
    return " cms-editable", f' data-cms-section="{esc(section)}" data-cms-id="{esc(item_id)}"'


def edit_pill(preview: bool) -> str:
    """The small "Edit" label shown on editable items in the CMS preview only."""
    return '<span class="edit-pill">Edit</span>' if preview else ""


def hours_line(row: dict[str, Any]) -> str:
    if row["closed"]:
        return f"{row['day']}: {row['note'] or 'Closed'}"
    return f"{row['day']}: {row['open']}–{row['close']}"


def render_hours(state: dict[str, Any], preview: bool) -> str:
    lines = []
    for row in state["openingHours"]:
        extra_class, attrs = editable_attrs(preview, "openingHours", row["id"])
        lines.append(f'<span class="cms-line{extra_class}"{attrs}>{esc(hours_line(row))}{edit_pill(preview)}</span>')
    return "<br>".join(lines) or "Opening hours to be confirmed"


def render_team_card(card: dict[str, Any], preview: bool) -> str:
    """One doctor card, written with the same classes the team site uses (mm-profile)."""
    extra_class, attrs = editable_attrs(preview, "team", card["id"])
    if card["photoUrl"]:
        picture = f'<img src="{esc(card["photoUrl"])}" alt="{esc(card["name"])}" width="480" height="600" loading="lazy">'
    else:
        letters = "".join(word[0] for word in card["name"].replace("Dr. ", "").split()[:2]).upper()
        picture = (
            '<span class="mm-profile__initials" aria-hidden="true">'
            '<img src="/images/logo/mercymed-emblem-no-red.svg" alt="" width="64" height="70">'
            f"<b>{esc(letters)}</b></span>"
        )
    languages = "".join(f"<span>{esc(lang.strip())}</span>" for lang in card["languages"].split(",") if lang.strip())
    return (
        f'<article class="mm-profile{extra_class}"{attrs}> {picture} <div class="mm-profile__info">'
        f'{edit_pill(preview)}<h3 class="mm-profile__name">{esc(card["name"])}</h3>'
        f'<p class="mm-profile__role">{esc(card["role"])}</p>'
        f'<div class="mm-profile__langs">{languages}</div>'
        f'<p class="mm-profile__bio">{esc(card["bio"])}</p>'
        '<div class="mm-profile__actions"><a class="mm-btn mm-btn--light" href="/en/book/">Book a visit</a></div>'
        "</div> </article>"
    )


def service_page_link(item: dict[str, Any]) -> str:
    """The service's own page on the team site (like /en/services/pediatrics/), or the list of all services."""
    slug = item["id"].replace("svc-", "", 1)
    if (BASE_DIR / "en" / "services" / slug / "index.html").is_file():
        return f"/en/services/{slug}/"
    return "/en/services/"


def render_service_card(item: dict[str, Any], preview: bool, wide: bool = False) -> str:
    """One service card, written with the team site's classes (mm-service)."""
    extra_class, attrs = editable_attrs(preview, "services", item["id"])
    if wide:
        extra_class = " mm-service--wide" + extra_class
    photo = item["photoUrl"] or NO_PHOTO_SERVICE
    price = f"{int(item['price']):,} som".replace(",", " ") if item["price"] else "Price at reception"
    return (
        f'<a class="mm-service mm-service--photo{extra_class}" href="{service_page_link(item)}"{attrs}>'
        f'<img src="{esc(photo)}" alt="" width="960" height="720" loading="lazy">'
        '<div class="mm-service__info"><div class="mm-service__body">'
        f'{edit_pill(preview)}<h3 class="mm-service__title">{esc(item["name"])}</h3>'
        f'<p class="mm-service__text">{esc(item["description"])}</p>'
        f'<span class="mm-service__who"><span class="mm-service__names">{esc(price)}</span></span>'
        "</div></div></a>"
    )


def render_faq_item(item: dict[str, Any], preview: bool) -> str:
    """One question, written like the team site's FAQ (a <details> that opens on click)."""
    extra_class, attrs = editable_attrs(preview, "faq", item["id"])
    class_attr = f' class="{extra_class.strip()}"' if extra_class else ""
    return (
        f"<details{class_attr}{attrs}> <summary>{edit_pill(preview)}{esc(item['question'])}"
        '<span class="mm-plus" aria-hidden="true"></span></summary> '
        f'<div class="mm-faq__answer">{esc(item["answer"])}</div> </details>'
    )


def announcement_status(item: dict[str, Any], today: str) -> str:
    """'current', 'upcoming' or 'expired'. Dates are YYYY-MM-DD, so plain text comparison works."""
    if item["date"] > today:
        return "upcoming"
    if item["until"] and item["until"] < today:
        return "expired"
    return "current"


def render_announcements(state: dict[str, Any], preview: bool) -> str:
    """A new section under the hero. The public site shows only current announcements;
    the CMS preview shows all of them, with their dates, so staff can click any one."""
    today = date.today().isoformat()
    blocks = []
    for item in state["announcements"]:
        status = announcement_status(item, today)
        if status != "current" and not preview:
            continue
        extra_class, attrs = editable_attrs(preview, "announcements", item["id"])
        dates = f"From {item['date']}" + (f" until {item['until']}" if item["until"] else "")
        if preview and status != "current":
            dates += f" ({status}, not shown on the site)"
        blocks.append(
            f'<div class="cms-announcement{extra_class}"{attrs}>{edit_pill(preview)}'
            f'<p class="mm-eyebrow"><span class="mm-plus" aria-hidden="true"></span>{esc(dates)}</p>'
            f'<h2 class="title-3">{esc(item["title"])}</h2><p class="lead">{esc(item["message"])}</p></div>'
        )
    if not blocks:
        return ""
    return '<section class="mm-section"> <div class="mm-container">' + "".join(blocks) + "</div> </section>"


# Which team members each page of the team site shows (read once from the untouched pages).
# The doctors page shows everyone; the About and International pages show a few people.
def _team_ids_on_page(page_file: Path) -> list[str]:
    if not page_file.is_file():
        return []
    page = page_file.read_text(encoding="utf-8")
    team_at = page.find('<div class="mm-team">')
    if team_at == -1:
        return []
    block = page[team_at:find_div_end(page, team_at)]
    names = re.findall(r'class="mm-profile__name">([^<]+)<', block)
    seed_ids = {card["name"]: card["id"] for card in default_state()["team"]}
    return [seed_ids[html.unescape(name)] for name in names if html.unescape(name) in seed_ids]


PAGE_TEAM_IDS = {
    "about": _team_ids_on_page(BASE_DIR / "en" / "about" / "index.html"),
    "international": _team_ids_on_page(BASE_DIR / "en" / "international" / "index.html"),
}

def page_name(url_path: str) -> str:
    """'' for the home page, 'doctors' for /en/doctors/, 'services/ultrasound' for a service page."""
    name = url_path.strip("/")
    if name.startswith("en"):
        name = name[2:].strip("/")
    if name.endswith("index.html"):
        name = name[: -len("index.html")].strip("/")
    return name


def apply_cms_to_page(page: str, state: dict[str, Any], url_path: str, preview: bool = False) -> str:
    """Put the CMS content into one English page of the team site (a copy, never the file)."""
    name = page_name(url_path)
    # 1. Opening hours: every page with the contact block (home, contact, international)
    page = page.replace(SITE_HOURS_TEXT, render_hours(state, preview))
    team = state["team"]
    if name == "":
        # 2. Home: services grid, "Our team", "Good to know" questions and announcements
        services = "".join(render_service_card(item, preview) for item in state["services"])
        page = replace_div_inside(page, 'class="mm-section mm-services-home"', '<div class="mm-grid">', services)
        page = replace_div_inside(page, "<main", '<div class="mm-team">', "".join(render_team_card(c, preview) for c in team))
        page = replace_div_inside(page, "<main", '<div class="mm-faq">', "".join(render_faq_item(i, preview) for i in state["faq"]))
        hero_at = page.find('<section class="mm-hero">')
        hero_end = page.find("</section>", hero_at)
        if hero_at != -1 and hero_end != -1:
            cut = hero_end + len("</section>")
            page = page[:cut] + render_announcements(state, preview) + page[cut:]
    elif name == "doctors":
        # 3. Doctors page: the whole team
        page = replace_div_inside(page, "<main", '<div class="mm-team">', "".join(render_team_card(c, preview) for c in team))
    elif name == "services":
        # 4. Services page: the "Most asked for" cards (every 1st, 4th and 5th card is wide, like the team's layout)
        cards = "".join(
            render_service_card(item, preview, wide=(number % 6 in (0, 3, 4)))
            for number, item in enumerate(state["services"])
        )
        page = replace_div_inside(page, "<main", '<div class="mm-bentogrid">', cards)
    elif name in PAGE_TEAM_IDS:
        # 5. About and International pages: the same people as before, with their CMS cards
        cards = "".join(render_team_card(c, preview) for c in team if c["id"] in PAGE_TEAM_IDS[name])
        if cards:
            page = replace_div_inside(page, "<main", '<div class="mm-team">', cards)
        if name == "international":
            page = replace_div_inside(page, "<main", '<div class="mm-faq">', "".join(render_faq_item(i, preview) for i in state["faq"]))
    return page


def site_preview(state: dict[str, Any], url_path: str = "/en/") -> dict[str, Any]:
    """One English page for the CMS preview: its top menu, its <main> part and its stylesheets."""
    file_path = site_file_for(url_path) if url_path.startswith("/en/") else None
    if file_path is None or file_path.suffix != ".html":
        url_path, file_path = "/en/", SITE_HOME_PAGE
    page = apply_cms_to_page(file_path.read_text(encoding="utf-8"), state, url_path, preview=True)
    header_start = page.find('<header class="mm-nav"')
    header_end = page.find("</header>", header_start)
    header_html = page[header_start:header_end + len("</header>")] if header_start != -1 and header_end != -1 else ""
    main_start = page.find("<main")
    main_end = page.find("</main>")
    main_html = page[main_start:main_end + len("</main>")] if main_start != -1 and main_end != -1 else ""
    # The preview is a picture of the page, so the site's own scripts are left out
    body = re.sub(r"<script\b.*?</script>", "", header_html + main_html, flags=re.DOTALL | re.IGNORECASE)
    head = page[:page.find("</head>")]
    styles = re.findall(r'<link rel="stylesheet" href="(/assets/[^"]+\.css)"', head)
    title_match = re.search(r"<title>([^<]*)</title>", head)
    title = html.unescape(title_match.group(1)).strip() if title_match else "MercyMed"
    return {"html": body, "styles": styles, "path": url_path, "title": title}


def site_file_for(url_path: str) -> Path | None:
    """Turn an address like /en/ or /images/a.jpg into a team site file, safely.

    Only files inside this folder with a known type are sent, so app.py,
    cms_data.json or .env can never be downloaded.
    """
    relative = url_path.lstrip("/")
    if relative == "" or relative.endswith("/"):
        relative += "index.html"
    target = (BASE_DIR / relative).resolve()
    if BASE_DIR not in target.parents and target != BASE_DIR:
        return None
    if target.suffix.lower() not in SITE_FILE_TYPES or not target.is_file():
        return None
    return target


# ---------------------------------------------------------------------------
# HTTP Server
# ---------------------------------------------------------------------------


class CMSApp:
    def __init__(self, offline: bool) -> None:
        self.offline = offline
        self.state = load_initial_state()

    def ai_ready(self) -> bool:
        if self.offline:
            return False
        if not os.environ.get("GEMINI_API_KEY"):
            return False
        try:
            import google.antigravity  # noqa: F401
            return True
        except ImportError:
            return False


def make_handler(cms: CMSApp):
    class CMSHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            sys.stdout.write(f"[MercyMed CMS] {self.address_string()} - {fmt % args}\n")
            sys.stdout.flush()

        def _send_json(self, code: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _send_file(self, filename: str, content_type: str) -> None:
            file_path = BASE_DIR / filename
            if not file_path.exists():
                self._send_json(404, {"ok": False, "error": f"{filename} not found."})
                return
            data = file_path.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _read_json(self) -> dict[str, Any] | None:
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length <= 0:
                    return {}
                raw = self.rfile.read(length)
                parsed = json.loads(raw.decode("utf-8"))
                return parsed if isinstance(parsed, dict) else None
            except (ValueError, json.JSONDecodeError):
                return None

        def do_GET(self) -> None:
            path = urlparse(self.path).path
            if path == "/cms.html":
                self._send_file("cms.html", "text/html; charset=utf-8")
            elif path == "/cms.css":
                self._send_file("cms.css", "text/css; charset=utf-8")
            elif path == "/health":
                self._send_json(200, {"status": "ok", "mode": "offline" if cms.offline else "ai"})
            elif path == "/api/state":
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "mode": "offline" if cms.offline else "ai",
                        "model": MODEL_NAME,
                        "aiReady": cms.ai_ready(),
                        "storage": "supabase" if supabase_enabled() else "json",
                        "state": cms.state,
                    },
                )
            elif path.startswith("/api/"):
                self._send_json(404, {"ok": False, "error": "Not found."})
            else:
                self._send_site_file(path)

        def _send_site_file(self, path: str) -> None:
            """Send a file of the team site. English pages get the saved CMS content filled in."""
            file_path = site_file_for(path)
            if file_path is None:
                self._send_json(404, {"ok": False, "error": "Not found."})
                return
            data = file_path.read_bytes()
            if file_path.suffix == ".html" and path.startswith("/en/"):
                page = apply_cms_to_page(data.decode("utf-8"), cms.state, path)
                data = page.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", SITE_FILE_TYPES[file_path.suffix.lower()])
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            body = self._read_json()
            if body is None:
                self._send_json(400, {"ok": False, "error": "Invalid JSON body."})
                return

            if path == "/api/site-preview":
                # The CMS preview: one English page of the team site with these (maybe unsaved) contents
                candidate = body.get("state", cms.state)
                clean, errors = validate_state(fill_missing_sections(candidate, cms.state))
                if errors:
                    self._send_json(400, {"ok": False, "errors": errors, "error": " ".join(errors)})
                    return
                page_path = str(body.get("path") or "/en/")
                self._send_json(200, {"ok": True, **site_preview(clean, page_path)})
                return

            if path in ("/api/save", "/api/ai/approve"):
                candidate = body.get("state", body.get("proposedState", body))
                clean, errors = validate_state(fill_missing_sections(candidate, cms.state))
                if errors:
                    self._send_json(400, {"ok": False, "errors": errors, "error": " ".join(errors)})
                    return
                cms.state = clean
                saved_to = save_state(cms.state)
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "saved": True,
                        "savedTo": saved_to,
                        "state": cms.state,
                        "message": "Saved all CMS sections.",
                    },
                )
                return

            if path == "/api/hours":
                cleaned, errors = validate_hours_row(body, len(cms.state["openingHours"]))
                if errors:
                    self._send_json(400, {"ok": False, "errors": errors, "error": " ".join(errors)})
                    return
                cms.state["openingHours"].append(cleaned)
                save_state(cms.state)
                self._send_json(201, {"ok": True, "item": cleaned, "state": cms.state})
                return

            if path == "/api/team":
                cleaned, errors = validate_team_card(body, len(cms.state["team"]))
                if errors:
                    self._send_json(400, {"ok": False, "errors": errors, "error": " ".join(errors)})
                    return
                cms.state["team"].append(cleaned)
                save_state(cms.state)
                self._send_json(201, {"ok": True, "item": cleaned, "state": cms.state})
                return

            section_key = SIMPLE_SECTION_PATHS.get(path.replace("/api/", "", 1))
            if section_key:
                validator = SIMPLE_SECTIONS[section_key][0]
                cleaned, errors = validator(body, len(cms.state[section_key]))
                if errors:
                    self._send_json(400, {"ok": False, "errors": errors, "error": " ".join(errors)})
                    return
                cms.state[section_key].append(cleaned)
                save_state(cms.state)
                self._send_json(201, {"ok": True, "item": cleaned, "state": cms.state})
                return

            if path == "/api/ai/propose":
                prompt = str(body.get("prompt") or "")
                current = cms.state
                result = propose_offline(prompt, current) if cms.offline else propose_with_ai(prompt, current)
                status = 200 if result.get("ok") else 400
                if not result.get("ok") and not cms.offline:
                    err_txt = result.get("error", "")
                    if "GEMINI_API_KEY" in err_txt or "not installed" in err_txt:
                        status = 503
                self._send_json(status, result)
                return

            self._send_json(404, {"ok": False, "error": "Not found."})

        def do_PUT(self) -> None:
            path = urlparse(self.path).path
            body = self._read_json()
            if body is None:
                self._send_json(400, {"ok": False, "error": "Invalid JSON body."})
                return

            if path.startswith("/api/hours/"):
                row_id = path.split("/api/hours/", 1)[1]
                for idx, row in enumerate(cms.state["openingHours"]):
                    if row["id"] == row_id:
                        payload = {**row, **body, "id": row_id}
                        cleaned, errors = validate_hours_row(payload, idx)
                        if errors:
                            self._send_json(400, {"ok": False, "errors": errors, "error": " ".join(errors)})
                            return
                        cms.state["openingHours"][idx] = cleaned
                        save_state(cms.state)
                        self._send_json(200, {"ok": True, "item": cleaned, "state": cms.state})
                        return
                self._send_json(404, {"ok": False, "error": "Opening hours row not found."})
                return

            if path.startswith("/api/team/"):
                card_id = path.split("/api/team/", 1)[1]
                for idx, card in enumerate(cms.state["team"]):
                    if card["id"] == card_id:
                        payload = {**card, **body, "id": card_id}
                        cleaned, errors = validate_team_card(payload, idx)
                        if errors:
                            self._send_json(400, {"ok": False, "errors": errors, "error": " ".join(errors)})
                            return
                        cms.state["team"][idx] = cleaned
                        save_state(cms.state)
                        self._send_json(200, {"ok": True, "item": cleaned, "state": cms.state})
                        return
                self._send_json(404, {"ok": False, "error": "Team card not found."})
                return

            section_key, item_id = self._section_and_id(path)
            if section_key:
                validator = SIMPLE_SECTIONS[section_key][0]
                for idx, item in enumerate(cms.state[section_key]):
                    if item["id"] == item_id:
                        cleaned, errors = validator({**item, **body, "id": item_id}, idx)
                        if errors:
                            self._send_json(400, {"ok": False, "errors": errors, "error": " ".join(errors)})
                            return
                        cms.state[section_key][idx] = cleaned
                        save_state(cms.state)
                        self._send_json(200, {"ok": True, "item": cleaned, "state": cms.state})
                        return
                self._send_json(404, {"ok": False, "error": "Item not found."})
                return

            self._send_json(404, {"ok": False, "error": "Not found."})

        def _section_and_id(self, path: str) -> tuple[str | None, str]:
            """Split /api/services/svc-ekg into ("services", "svc-ekg")."""
            parts = path.strip("/").split("/")
            if len(parts) == 3 and parts[0] == "api" and parts[1] in SIMPLE_SECTION_PATHS:
                return SIMPLE_SECTION_PATHS[parts[1]], parts[2]
            return None, ""

        def do_DELETE(self) -> None:
            path = urlparse(self.path).path

            if path.startswith("/api/hours/"):
                row_id = path.split("/api/hours/", 1)[1]
                before = len(cms.state["openingHours"])
                cms.state["openingHours"] = [r for r in cms.state["openingHours"] if r["id"] != row_id]
                if len(cms.state["openingHours"]) == before:
                    self._send_json(404, {"ok": False, "error": "Opening hours row not found."})
                    return
                save_state(cms.state)
                self._send_json(200, {"ok": True, "state": cms.state})
                return

            if path.startswith("/api/team/"):
                card_id = path.split("/api/team/", 1)[1]
                before = len(cms.state["team"])
                cms.state["team"] = [c for c in cms.state["team"] if c["id"] != card_id]
                if len(cms.state["team"]) == before:
                    self._send_json(404, {"ok": False, "error": "Team card not found."})
                    return
                save_state(cms.state)
                self._send_json(200, {"ok": True, "state": cms.state})
                return

            section_key, item_id = self._section_and_id(path)
            if section_key:
                before = len(cms.state[section_key])
                cms.state[section_key] = [i for i in cms.state[section_key] if i["id"] != item_id]
                if len(cms.state[section_key]) == before:
                    self._send_json(404, {"ok": False, "error": "Item not found."})
                    return
                save_state(cms.state)
                self._send_json(200, {"ok": True, "state": cms.state})
                return

            self._send_json(404, {"ok": False, "error": "Not found."})

    return CMSHandler


def main() -> None:
    parser = argparse.ArgumentParser(description="MercyMed Staff CMS Server")
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Run with the local deterministic plain-English parser instead of the Antigravity SDK.",
    )
    args = parser.parse_args()

    # Supabase is used only when both env vars exist and --offline is not set.
    # The keys are read from the environment, never written in code or pushed to GitHub.
    global SUPABASE_URL, SUPABASE_KEY
    if not args.offline:
        SUPABASE_URL = os.environ.get("SUPABASE_URL", "").strip().rstrip("/")
        SUPABASE_KEY = os.environ.get("SUPABASE_KEY", "").strip()

    host = "0.0.0.0"
    port = int(os.environ.get("PORT", 8000))
    cms = CMSApp(offline=args.offline)
    server = ThreadingHTTPServer((host, port), make_handler(cms))

    mode_label = "OFFLINE (0-token local parser)" if cms.offline else f"LIVE AI (Antigravity SDK, model={MODEL_NAME})"
    storage_label = "Supabase table cms_state" if supabase_enabled() else "local cms_data.json"
    print(f"MercyMed Staff CMS running at http://{host}:{port} [{mode_label}] [saving to {storage_label}]")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down MercyMed Staff CMS...")
        server.server_close()


if __name__ == "__main__":
    main()
