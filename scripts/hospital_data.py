import hashlib
import math
import re
import unicodedata
from datetime import datetime, timezone


INDIA_LAT_RANGE = (6.5, 37.5)
INDIA_LON_RANGE = (68.0, 97.5)


def clean(value):
    if value is None:
        return ""
    value = unicodedata.normalize("NFKC", str(value)).strip()
    return "" if value.casefold() in {"", "0", "na", "n/a", "null", "none", "-"} else value


def normalize_name(value):
    value = unicodedata.normalize("NFKC", clean(value)).casefold()
    value = re.sub(r"[^\w]+", " ", value, flags=re.UNICODE)
    return re.sub(r"\s+", " ", value).strip()


def normalize_state(value):
    value = clean(value)
    aliases = {
        "orissa": "Odisha",
        "pondicherry": "Puducherry",
        "nct of delhi": "Delhi",
        "national capital territory of delhi": "Delhi",
        "uttaranchal": "Uttarakhand",
    }
    return aliases.get(value.casefold(), value)


def normalize_district(value):
    value = clean(value)
    replacements = {
        "bangalore": "Bengaluru",
        "bangalore urban": "Bengaluru Urban",
        "gurgaon": "Gurugram",
    }
    return replacements.get(value.casefold(), value)


def pin_code(value):
    digits = re.sub(r"\D", "", clean(value))
    return digits[:6] if len(digits) == 6 else ""


def validate_coordinates(lat, lon):
    try:
        lat, lon = float(lat), float(lon)
    except (TypeError, ValueError):
        return "missing", None, None
    if not math.isfinite(lat) or not math.isfinite(lon):
        return "invalid", None, None
    if not (INDIA_LAT_RANGE[0] <= lat <= INDIA_LAT_RANGE[1] and
            INDIA_LON_RANGE[0] <= lon <= INDIA_LON_RANGE[1]):
        return "invalid", None, None
    return "provisional", lat, lon


def classify_facility(hospital):
    value = " ".join(clean(hospital.get(key)) for key in (
        "name", "care_type", "category", "facility_type"
    )).casefold()
    if "aiims" in value or "all india institute" in value:
        return "AIIMS"
    if "sub-district" in value or "sub district" in value or "subdivision" in value:
        return "Sub-District Hospital"
    if "district hospital" in value or re.search(r"\bdistrict\b.*\bhospital\b", value):
        return "District Hospital"
    if "medical college" in value or "institute of medical sciences" in value:
        return "Medical College"
    if "primary health" in value or re.search(r"\bphc\b", value):
        return "Primary Health Centre (PHC)"
    if "community health" in value or re.search(r"\bchc\b", value):
        return "Community Health Centre (CHC)"
    if "dispensary" in value:
        return "Dispensary"
    if "government" in value:
        return "Government Hospital"
    if "hospital" in value or "clinic" in value:
        return "Other Healthcare Facility"
    return "Other Healthcare Facility"


def normalize_ownership(value):
    value = re.sub(r"[^a-z0-9]+", " ", clean(value).casefold()).strip()
    government = bool(re.search(r"\b(government|govt|gov)\b", value) or
                      re.search(r"\bpublic sector\b", value))
    private = bool(re.search(r"\b(private|privately owned|private sector)\b", value))
    if government != private:
        return "Government" if government else "Private"
    return "Unknown"


def duplicate_key(hospital):
    name = normalize_name(hospital.get("name"))
    state = normalize_name(hospital.get("state"))
    district = normalize_name(hospital.get("district"))
    pin = pin_code(hospital.get("pin") or hospital.get("pincode"))
    address = normalize_name(hospital.get("address"))
    if pin:
        return "pin", pin, name
    if address:
        return "address", state, district, address
    return "name", state, district, name


def stable_facility_id(hospital):
    payload = "|".join(str(hospital.get(key, "") or "") for key in (
        "source_record_id", "name", "state", "district", "address"
    ))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def utc_now():
    return datetime.now(timezone.utc).isoformat()
