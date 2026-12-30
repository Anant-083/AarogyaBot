import json
import math
from pathlib import Path
from collections import defaultdict, Counter

PROJECT_DIR = Path(__file__).resolve().parent.parent

INPUT_FILE = PROJECT_DIR / "data" / "hospitals_cleaned.json"
REPORT_FILE = PROJECT_DIR / "data" / "coordinate_audit.json"


def haversine(lat1, lon1, lat2, lon2):
    """Calculate distance between two GPS coordinates in kilometres."""

    radius = 6371

    lat1, lon1 = math.radians(lat1), math.radians(lon1)
    lat2, lon2 = math.radians(lat2), math.radians(lon2)

    dlat = lat2 - lat1
    dlon = lon2 - lon1

    a = (
        math.sin(dlat / 2) ** 2
        + math.cos(lat1)
        * math.cos(lat2)
        * math.sin(dlon / 2) ** 2
    )

    return 2 * radius * math.asin(min(1, math.sqrt(a)))


def audit_coordinates():

    with open(INPUT_FILE, "r", encoding="utf-8") as file:
        hospitals = json.load(file)

    coordinate_groups = defaultdict(list)
    district_groups = defaultdict(list)

    for hospital in hospitals:

        if hospital.get("gps_status") != "valid_bounds":
            continue

        lat = hospital.get("lat")
        lon = hospital.get("lon")

        if lat is None or lon is None:
            continue

        lat = float(lat)
        lon = float(lon)

        coordinate_key = (round(lat, 5), round(lon, 5))

        coordinate_groups[coordinate_key].append(hospital)

        district_key = (
            hospital.get("state", ""),
            hospital.get("district", "")
        )

        district_groups[district_key].append(hospital)

    # Find shared coordinates
    shared_coordinates = []

    for coords, facilities in coordinate_groups.items():

        if len(facilities) >= 3:

            shared_coordinates.append({
                "coordinates": coords,
                "count": len(facilities),
                "facilities": [
                    h.get("name", "")
                    for h in facilities
                ]
            })

    # Find potential district outliers
    district_outliers = []

    for district_key, facilities in district_groups.items():

        if len(facilities) < 5:
            continue

        latitudes = sorted(float(h["lat"]) for h in facilities)
        longitudes = sorted(float(h["lon"]) for h in facilities)

        middle = len(facilities) // 2

        median_lat = latitudes[middle]
        median_lon = longitudes[middle]

        for hospital in facilities:

            distance = haversine(
                median_lat,
                median_lon,
                float(hospital["lat"]),
                float(hospital["lon"])
            )

            if distance > 100:

                district_outliers.append({
                    "name": hospital.get("name"),
                    "state": hospital.get("state"),
                    "district": hospital.get("district"),
                    "distance_from_district_center_km": round(
                        distance, 1
                    ),
                    "lat": hospital.get("lat"),
                    "lon": hospital.get("lon")
                })

    report = {
        "total_records": len(hospitals),
        "records_with_coordinates": sum(
            1 for h in hospitals
            if h.get("gps_status") == "valid_bounds"
        ),
        "shared_coordinate_groups": shared_coordinates,
        "district_outliers": district_outliers
    }

    with open(REPORT_FILE, "w", encoding="utf-8") as file:
        json.dump(report, file, indent=2, ensure_ascii=False)

    print("\nCoordinate Audit Completed!")
    print("---------------------------")

    print("Total records:", report["total_records"])

    print(
        "Records with coordinates:",
        report["records_with_coordinates"]
    )

    print(
        "Shared coordinate groups:",
        len(shared_coordinates)
    )

    print(
        "District outliers:",
        len(district_outliers)
    )

    print("\nReport saved to:", REPORT_FILE)


if __name__ == "__main__":
    audit_coordinates()