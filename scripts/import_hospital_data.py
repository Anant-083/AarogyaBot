"""Import an official or local hospital CSV/JSON file into a cleaned application dataset.

Example:
  python scripts/import_hospital_data.py data_source.csv --source-name "State Health Directory" \
    --source-url "https://example.gov.in/directory" --activate

Use --field-map mapping.json to map source fields to AarogyaBot fields. JSON files may contain
a top-level list or an object with a "records" key.
"""

import argparse
import csv
import json
import sys
from datetime import datetime
from pathlib import Path

from hospital_data import (
    clean,
    classify_facility,
    duplicate_key,
    normalize_district,
    normalize_name,
    normalize_ownership,
    normalize_state,
    pin_code,
    stable_facility_id,
    utc_now,
    validate_coordinates,
)


PROJECT_DIR = Path(__file__).resolve().parent.parent
OUTPUT_FILE = PROJECT_DIR / "data" / "hospitals_application.json"
REPORT_FILE = PROJECT_DIR / "data" / "hospital_import_report.json"

DEFAULT_MAP = {
    "name": ["name", "hospital_name", "facility_name", "health_facility_name"],
    "state": ["state", "state_name", "state_ut"],
    "district": ["district", "district_name"],
    "address": ["address", "address_original_first_line", "address_line", "location"],
    "locality": ["locality", "location", "town", "subtown", "village", "subdistrict"],
    "pin": ["pin", "pincode", "postal_code", "postcode"],
    "phone": ["phone", "telephone", "mobile_number", "contact_number"],
    "type": ["type", "ownership", "hospital_category", "category"],
    "care_type": ["care_type", "hospital_care_type", "facility_type"],
    "lat": ["lat", "latitude", "location_latitude"],
    "lon": ["lon", "longitude", "location_longitude"],
    "coordinates": ["location_coordinates", "coordinates", "gps_coordinates"],
    "source_record_id": ["source_record_id", "record_id", "id", "facility_id", "hospital_id", "sr_no"],
    "emergency_phone": ["emergency_phone", "emergency_num"],
    "ambulance_phone": ["ambulance_phone", "ambulance_phone_no"],
    "services": ["services", "facilities", "specialties", "miscellaneous_facilities"],
    "opening_hours": ["opening_hours", "hours", "opd_hours"],
    "website": ["website", "facility_url", "url"],
}


def read_input(path):
    path = Path(path)
    if path.suffix.casefold() == ".csv":
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            return list(csv.DictReader(handle))
    with path.open("r", encoding="utf-8") as handle:
        payload = json.load(handle)
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("records", "data", "hospitals", "facilities"):
            if isinstance(payload.get(key), list):
                return payload[key]
    return []


def mapped_value(row, mapping, field, row_keys=None):
    if row_keys is None:
        row_keys = {str(key).strip().casefold(): key for key in row}
    for key in mapping.get(field, DEFAULT_MAP.get(field, [field])):
        actual_key = row_keys.get(str(key).strip().casefold())
        if actual_key is not None and clean(row.get(actual_key)):
            return clean(row.get(actual_key))
    return ""


def normalize_record(row, mapping, source_name, source_url, publication_date):
    row_keys = {str(key).strip().casefold(): key for key in row}
    value = lambda field: mapped_value(row, mapping, field, row_keys)
    name = value("name")
    if not name:
        return None
    raw_lat = value("lat")
    raw_lon = value("lon")
    coordinate_pair = value("coordinates")
    if coordinate_pair and (not raw_lat or not raw_lon):
        pair = [value.strip() for value in coordinate_pair.split(",")]
        if len(pair) == 2:
            raw_lat = raw_lat or pair[0]
            raw_lon = raw_lon or pair[1]
    lat_status, lat, lon = validate_coordinates(raw_lat, raw_lon)
    raw_ownership = value("type")
    ownership = normalize_ownership(raw_ownership)
    record = {
        "name": name,
        "state": normalize_state(value("state")),
        "district": normalize_district(value("district")),
        "address": value("address"),
        "locality": value("locality"),
        "pin": pin_code(value("pin")),
        "phone": value("phone"),
        "emergency_phone": value("emergency_phone"),
        "ambulance_phone": value("ambulance_phone"),
        "website": value("website"),
        "services": value("services"),
        "opening_hours": value("opening_hours"),
        "care_type": value("care_type"),
        "type": ownership,
        "ownership": ownership,
        "ownership_status": ownership.casefold(),
        "source_category": raw_ownership,
        "ownership_source": "source category" if ownership != "Unknown" else "",
        "lat": lat,
        "lon": lon,
        "gps_status": lat_status,
        "location_verified": False,
        "gps_verification_source": "",
        "gps_verification_date": "",
        "source": source_name,
        "source_url": source_url,
        "source_record_id": value("source_record_id"),
        "source_publication_date": publication_date,
        "import_date": utc_now(),
        "source_record": row,
    }
    record["facility_type"] = classify_facility(record)
    record["facility_id"] = stable_facility_id(record)
    return record


def merge_records(existing, incoming):
    merged = existing.copy()
    for key, value in incoming.items():
        if key in {"source_record", "ownership", "ownership_status", "ownership_source"}:
            continue
        if key in {"lat", "lon", "gps_status", "location_verified",
                   "gps_verification_source", "gps_verification_date"}:
            continue
        if not clean(merged.get(key)) and clean(value):
            merged[key] = value
    existing_owner = normalize_ownership(existing.get("ownership") or existing.get("type"))
    incoming_owner = normalize_ownership(incoming.get("ownership") or incoming.get("type"))
    if existing.get("ownership_conflict") or (
            existing_owner != "Unknown" and incoming_owner != "Unknown"
            and existing_owner != incoming_owner):
        merged["ownership"] = "Unknown"
        merged["ownership_status"] = "unknown"
        merged["ownership_source"] = ""
        merged["ownership_conflict"] = True
    else:
        ownership = incoming_owner if existing_owner == "Unknown" else existing_owner
        merged["ownership"] = ownership
        merged["ownership_status"] = ownership.casefold()
        if ownership == incoming_owner and incoming.get("ownership_source"):
            merged["ownership_source"] = incoming["ownership_source"]
        elif not merged.get("ownership_source"):
            merged["ownership_source"] = ""
    sources = merged.get("_sources", [])
    source = incoming.get("source")
    if source and source not in sources:
        sources.append(source)
    merged["_sources"] = sources
    merged["source_record_id"] = clean(merged.get("source_record_id")) or clean(incoming.get("source_record_id"))
    return merged


def report_gps_status(record):
    status = clean(record.get("gps_status")).casefold()
    if status == "verified" and record.get("location_verified") is True:
        return "verified"
    if status in {"needs_review", "suspicious"}:
        return "needs_review"
    if status == "invalid":
        return "invalid"
    return validate_coordinates(record.get("lat"), record.get("lon"))[0]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", help="CSV or JSON source file")
    parser.add_argument("--source-name", required=True)
    parser.add_argument("--source-url", default="")
    parser.add_argument("--source-publication-date", default="")
    parser.add_argument("--field-map", help="JSON object mapping AarogyaBot fields to source field names")
    parser.add_argument("--activate", action="store_true", help="create the application-ready merge output")
    args = parser.parse_args()

    mapping = {}
    if args.field_map:
        mapping = json.loads(Path(args.field_map).read_text(encoding="utf-8"))

    source_rows = read_input(args.input)
    records = []
    rejected = 0
    for row in source_rows:
        record = normalize_record(row, mapping, args.source_name, args.source_url,
                                  args.source_publication_date)
        if record:
            records.append(record)
        else:
            rejected += 1

    merged = {}
    existing_file = OUTPUT_FILE if OUTPUT_FILE.exists() else PROJECT_DIR / "hospitals.json"
    try:
        existing_rows = json.loads(existing_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        existing_rows = []
    existing_seeded = 0
    for existing in existing_rows if isinstance(existing_rows, list) else []:
        if not isinstance(existing, dict) or not clean(existing.get("name")):
            continue
        key = duplicate_key(existing)
        if key not in merged:
            merged[key] = existing
            existing_seeded += 1

    seeded_keys = set(merged)
    imported_keys = set()
    duplicates_with_existing = 0
    duplicates_within_import = 0
    for record in records:
        key = duplicate_key(record)
        if key in merged:
            if key in seeded_keys:
                duplicates_with_existing += 1
            if key in imported_keys:
                duplicates_within_import += 1
            merged[key] = merge_records(merged[key], record)
        else:
            merged[key] = record
        imported_keys.add(key)

    application_records = [
        {key: value for key, value in record.items() if key != "source_record"}
        for record in merged.values()
    ]
    gps_status_counts = {
        status: sum(report_gps_status(record) == status for record in application_records)
        for status in ("verified", "provisional", "needs_review", "missing", "invalid")
    }
    REPORT_FILE.write_text(json.dumps({
        "source_name": args.source_name,
        "source_url": args.source_url,
        "source_publication_date": args.source_publication_date,
        "import_date": utc_now(),
        "input_records": len(source_rows),
        "normalized_records": len(records),
        "rejected_records": rejected,
        "duplicates_within_import": duplicates_within_import,
        "duplicates_with_existing": duplicates_with_existing,
        "existing_records_seeded": existing_seeded,
        "application_records": len(application_records),
        "ownership_counts": {
            ownership: sum(
                normalize_ownership(r.get("ownership") or r.get("type")) == ownership
                for r in application_records
            )
            for ownership in ("Government", "Private", "Unknown")
        },
        "ownership_conflicts": sum(bool(r.get("ownership_conflict")) for r in application_records),
        "gps_status_counts": gps_status_counts,
        "missing_coordinates": gps_status_counts["missing"],
        "invalid_coordinates": gps_status_counts["invalid"],
        "gps_verification": "Imported coordinates remain unverified; existing verified records are retained",
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    if args.activate:
        OUTPUT_FILE.write_text(json.dumps(application_records, ensure_ascii=False, indent=2) + "\n",
                               encoding="utf-8")
        print(f"Activated {len(application_records)} imported records in {OUTPUT_FILE}")
    else:
        print(f"Normalized {len(application_records)} records; use --activate to write {OUTPUT_FILE}")
    print(f"Duplicates with existing data: {duplicates_with_existing}; duplicate input rows: {duplicates_within_import}; rejected: {rejected}")
    print(f"Report: {REPORT_FILE}")


if __name__ == "__main__":
    main()
