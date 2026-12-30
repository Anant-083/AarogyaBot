import json
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent

DATA_DIR = PROJECT_DIR / "data"

HOSPITALS_FILE = DATA_DIR / "hospitals_cleaned.json"
AUDIT_FILE = DATA_DIR / "coordinate_audit.json"

OUTPUT_FILE = DATA_DIR / "hospitals_verified.json"


def normalize(value):
    return str(value or "").strip().casefold()


def main():

    with open(HOSPITALS_FILE, encoding="utf-8") as file:
        hospitals = json.load(file)

    with open(AUDIT_FILE, encoding="utf-8") as file:
        audit = json.load(file)

    suspicious_coordinates = set()

    for group in audit["shared_coordinate_groups"]:

        lat, lon = group["coordinates"]

        suspicious_coordinates.add(
            (round(float(lat), 5), round(float(lon), 5))
        )

    outlier_keys = set()

    for item in audit["district_outliers"]:

        key = (
            normalize(item["name"]),
            normalize(item["state"]),
            normalize(item["district"]),
            round(float(item["lat"]), 5),
            round(float(item["lon"]), 5)
        )

        outlier_keys.add(key)

    flagged = 0
    usable = 0

    for hospital in hospitals:

        lat = hospital.get("lat")
        lon = hospital.get("lon")

        hospital["location_verified"] = False
        hospital["gps_verification_source"] = ""
        hospital["gps_verification_date"] = ""

        if hospital.get("gps_status") != "valid_bounds":
            if hospital.get("gps_status") not in ("missing", "invalid"):
                hospital["gps_status"] = "missing"
            continue

        try:
            lat = float(lat)
            lon = float(lon)

        except (TypeError, ValueError):
            hospital["gps_status"] = "unavailable"
            continue

        coordinates = (
            round(lat, 5),
            round(lon, 5)
        )

        outlier_key = (
            normalize(hospital.get("name")),
            normalize(hospital.get("state")),
            normalize(hospital.get("district")),
            coordinates[0],
            coordinates[1]
        )

        if (
            coordinates in suspicious_coordinates
            or outlier_key in outlier_keys
        ):

            hospital["gps_status"] = "needs_review"
            flagged += 1

        else:

            hospital["gps_status"] = "provisional"
            usable += 1

    with open(OUTPUT_FILE, "w", encoding="utf-8") as file:

        json.dump(
            hospitals,
            file,
            indent=2,
            ensure_ascii=False
        )

    print("\nGPS Review Completed!")
    print("---------------------")
    print("Total facilities:", len(hospitals))
    print("Flagged for review:", flagged)
    print("Provisionally usable:", usable)
    print("Output:", OUTPUT_FILE)


if __name__ == "__main__":
    main()