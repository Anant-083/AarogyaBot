"""Download the Ministry of Health hospital directory from data.gov.in.

Set DATA_GOV_IN_API_KEY before running. The OGD API key must stay server-side.
This importer writes a reviewed data file and manifest; pass --activate to make
the app use that file. Unknown ownership is preserved as unknown, never guessed.
"""

import argparse
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

import requests

PROJECT_DIR = Path(__file__).resolve().parent.parent
OUTPUT_FILE = PROJECT_DIR / "data" / "hospitals_official_enriched.json"
MANIFEST_FILE = PROJECT_DIR / "data" / "hospital_import_manifest.json"
DEFAULT_RESOURCE_ID = "98fa254e-c5f8-4910-a19b-4828939b477d"
API_URL = "https://api.data.gov.in/resource/{}"
PAGE_SIZE = 10000


def clean(value):
    value = str(value or "").strip()
    return "" if value in {"0", "NA", "N/A", "NULL", "None"} else value


def ownership(category):
    value = clean(category).casefold()
    if not value:
        return "unknown"
    if "private" in value or "corporate" in value:
        return "private"
    if any(word in value for word in ("government", "govt", "public", "central", "state")):
        return "government"
    return "unknown"


def coordinates(value):
    match = re.fullmatch(r"\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*", clean(value))
    if not match:
        return None, None
    lat, lon = map(float, match.groups())
    if not (6.5 <= lat <= 37.5 and 68 <= lon <= 97.5):
        return None, None
    return lat, lon


def fetch_records(api_key, resource_id):
    rows = []
    offset = 0
    expected_total = None
    while expected_total is None or offset < expected_total:
        response = requests.get(
            API_URL.format(resource_id),
            params={"api-key": api_key, "format": "json", "limit": PAGE_SIZE, "offset": offset},
            timeout=60,
        )
        response.raise_for_status()
        payload = response.json()
        if payload.get("success") is False or not isinstance(payload.get("records"), list):
            raise RuntimeError("data.gov.in returned no records; check the API key and resource ID")
        if expected_total is None:
            expected_total = int(payload.get("total", payload.get("count", 0)))
        page = payload["records"]
        if not page:
            break
        rows.extend(row for row in page if isinstance(row, dict))
        offset += len(page)
        if len(page) < PAGE_SIZE:
            break
    if not rows:
        raise RuntimeError("The official API returned an empty directory")
    return rows, expected_total


def normalize(row):
    lat, lon = coordinates(row.get("location_coordinates"))
    category = clean(row.get("hospital_category"))
    facility_kind = clean(row.get("hospital_care_type"))
    name = clean(row.get("hospital_name"))
    address = clean(row.get("address_original_first_line")) or clean(row.get("location"))
    state, district = clean(row.get("state")), clean(row.get("district"))
    service_fields = {
        key: clean(row.get(key))
        for key in ("specialties", "facilities", "emergency_services", "discipline_systems_of_medicine")
        if clean(row.get(key))
    }
    return {
        "name": name,
        "state": state,
        "district": district,
        "address": address,
        "pin": clean(row.get("pincode")),
        "phone": clean(row.get("telephone")) or clean(row.get("mobile_number")),
        "emergency_phone": clean(row.get("emergency_num")),
        "ambulance_phone": clean(row.get("ambulance_phone_no")),
        "website": clean(row.get("website")),
        "email": clean(row.get("hospital_primary_email_id")),
        "type": ownership(category).title(),
        "ownership_status": ownership(category),
        "source_category": category,
        "care_type": facility_kind,
        "services": service_fields,
        "lat": lat,
        "lon": lon,
        "gps_status": "provisional" if lat is not None else "missing",
        "location_verified": False,
        "gps_verification_source": "",
        "gps_verification_date": "",
        "coordinate_status": "provisional" if lat is not None else "missing",
        "source": "data.gov.in National Hospital Directory",
        "source_record": row,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--activate", action="store_true", help="make the imported full directory the app's active hospitals.json")
    parser.add_argument("--resource-id", default=os.getenv("DATA_GOV_IN_RESOURCE_ID", DEFAULT_RESOURCE_ID))
    args = parser.parse_args()
    api_key = os.getenv("DATA_GOV_IN_API_KEY", "").strip()
    if not api_key:
        sys.exit("Set DATA_GOV_IN_API_KEY in the server environment, then rerun this command.")

    rows, expected_total = fetch_records(api_key, args.resource_id)
    hospitals = [normalize(row) for row in rows]
    ownership_counts = {key: sum(h["ownership_status"] == key for h in hospitals)
                        for key in ("government", "private", "unknown")}
    encoded = json.dumps(hospitals, ensure_ascii=False, indent=2).encode("utf-8")
    OUTPUT_FILE.parent.mkdir(exist_ok=True)
    OUTPUT_FILE.write_bytes(encoded)
    manifest = {
        "source_name": "National Hospital Directory with Geo Code and additional parameters",
        "source_url": "https://data.gov.in/catalog/hospital-directory-national-health-portal",
        "resource_id": args.resource_id,
        "retrieved_at_utc": datetime.now(timezone.utc).isoformat(),
        "source_reported_total": expected_total,
        "records_received": len(hospitals),
        "ownership_counts": ownership_counts,
        "sha256": hashlib.sha256(encoded).hexdigest(),
        "coordinate_policy": "Coordinates preserved for review; none are marked independently verified by this import.",
    }
    MANIFEST_FILE.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if args.activate:
        active = PROJECT_DIR / "hospitals.json"
        active.write_bytes(encoded)
        print(f"Activated {len(hospitals)} official-source records in {active}")
    else:
        print(f"Imported {len(hospitals)} records to {OUTPUT_FILE}; run again with --activate to use them in the app")
    print(f"Ownership fields from source: {ownership_counts}")
    print(f"Manifest: {MANIFEST_FILE}")


if __name__ == "__main__":
    main()
