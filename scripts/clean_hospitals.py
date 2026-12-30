import json
import math
from collections import Counter
from pathlib import Path

# Project paths
PROJECT_DIR = Path(__file__).resolve().parent.parent

INPUT_FILE = PROJECT_DIR / "hospitals.json"
OUTPUT_DIR = PROJECT_DIR / "data"

OUTPUT_DIR.mkdir(exist_ok=True)

CLEAN_FILE = OUTPUT_DIR / "hospitals_cleaned.json"
REPORT_FILE = OUTPUT_DIR / "cleaning_report.json"


def valid_coordinates(lat, lon):
    """Check whether coordinates are numeric and within India's bounding box."""

    try:
        lat = float(lat)
        lon = float(lon)

        return (
            math.isfinite(lat)
            and math.isfinite(lon)
            and 6.5 <= lat <= 37.5
            and 68.0 <= lon <= 97.5
        )

    except (TypeError, ValueError):
        return False


def categorize_facility(hospital):
    """Classify facilities using their existing care_type and name."""

    text = (
        str(hospital.get("care_type", "")) + " " +
        str(hospital.get("name", ""))
    ).lower()

    if "primary health centre" in text or "phc" in text:
        return "PHC"

    if "community health centre" in text or "chc" in text:
        return "CHC"

    if "dispensary" in text:
        return "Dispensary"

    if "medical college" in text or "aiims" in text:
        return "Medical College"

    if "hospital" in text:
        return "Hospital"

    return "Other"


def clean_hospitals():

    with open(INPUT_FILE, "r", encoding="utf-8") as file:
        hospitals = json.load(file)

    cleaned = []
    seen = set()

    duplicates = 0
    missing_coordinates = 0
    invalid_coordinates = 0

    categories = Counter()

    for hospital in hospitals:

        if not isinstance(hospital, dict):
            continue

        name = str(hospital.get("name", "")).strip()
        state = str(hospital.get("state", "")).strip()
        district = str(hospital.get("district", "")).strip()
        address = str(hospital.get("address", "")).strip()

        # Identify exact matching records
        unique_key = (
            name.casefold(),
            state.casefold(),
            district.casefold(),
            address.casefold()
        )

        if unique_key in seen:
            duplicates += 1
            continue

        seen.add(unique_key)

        hospital = hospital.copy()

        category = categorize_facility(hospital)
        hospital["category"] = category

        lat = hospital.get("lat")
        lon = hospital.get("lon")

        if lat is None or lon is None or lat == "" or lon == "":
            hospital["gps_status"] = "missing"
            missing_coordinates += 1

        elif valid_coordinates(lat, lon):
            hospital["gps_status"] = "valid_bounds"

        else:
            hospital["gps_status"] = "invalid"
            invalid_coordinates += 1

        # Invalid coordinates must not be used for nearby searches.
        if hospital["gps_status"] == "invalid":
            hospital["lat"] = None
            hospital["lon"] = None

        categories[category] += 1

        cleaned.append(hospital)

    report = {
        "original_records": len(hospitals),
        "cleaned_records": len(cleaned),
        "duplicates_removed": duplicates,
        "missing_coordinates": missing_coordinates,
        "invalid_coordinates": invalid_coordinates,
        "categories": dict(categories)
    }

    with open(CLEAN_FILE, "w", encoding="utf-8") as file:
        json.dump(cleaned, file, indent=2, ensure_ascii=False)

    with open(REPORT_FILE, "w", encoding="utf-8") as file:
        json.dump(report, file, indent=2, ensure_ascii=False)

    print("\nHospital Cleaning Completed!")
    print("----------------------------")

    for key, value in report.items():
        print(f"{key}: {value}")

    print(f"\nCleaned data: {CLEAN_FILE}")
    print(f"Report: {REPORT_FILE}")


if __name__ == "__main__":
    clean_hospitals()