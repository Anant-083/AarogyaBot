import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

import app as aarogya_app
from hospital_data import classify_facility, duplicate_key, pin_code, validate_coordinates
from import_hospital_data import merge_records, normalize_record


def test_hospital_loading():
    assert len(aarogya_app.HOSPITALS_DATA) >= 32000
    assert all(isinstance(item, dict) for item in aarogya_app.HOSPITALS_DATA)
    assert aarogya_app.HOSPITAL_OWNERSHIP_COUNTS["Government"] > 0
    assert aarogya_app.HOSPITAL_OWNERSHIP_COUNTS["Private"] > 0
    assert aarogya_app.HOSPITAL_OWNERSHIP_COUNTS["Unknown"] > 0
    assert sum(aarogya_app.HOSPITAL_OWNERSHIP_COUNTS.values()) == len(aarogya_app.HOSPITALS_UNIQUE_DATA)
    assert all("source_record" not in item for item in aarogya_app.HOSPITALS_DATA)


def test_gps_validation():
    status, lat, lon = validate_coordinates("28.6139", "77.2090")
    assert status == "provisional"
    assert lat == 28.6139
    assert lon == 77.2090
    assert validate_coordinates("0", "0")[0] == "invalid"
    assert validate_coordinates("abc", "77")[0] == "missing"
    assert validate_coordinates("not-a-number", "77")[0] == "missing"
    assert pin_code("110 001") == "110001"


def test_duplicate_detection_and_facility_classification():
    first = {"name": "ABC Hospital", "state": "Delhi", "district": "New Delhi",
             "address": "Main Road", "care_type": "Hospital"}
    duplicate = {"name": "ABC Hospital", "state": "Delhi", "district": "New Delhi",
                 "address": "Main Road", "care_type": "Hospital"}
    assert duplicate_key(first) == duplicate_key(duplicate)
    assert classify_facility({"name": "AIIMS Delhi", "care_type": "Hospital"}) == "AIIMS"
    assert classify_facility({"name": "Patna PHC", "care_type": "Primary Health Centre"}) == "Primary Health Centre (PHC)"
    assert aarogya_app.normalize_ownership("Government of Bihar") == "Government"
    assert aarogya_app.normalize_ownership("Private clinic") == "Private"
    assert aarogya_app.normalize_ownership("Community health facility") == "Unknown"
    assert aarogya_app.normalize_ownership("Government and Private") == "Unknown"


def test_search_by_state_and_pagination():
    client = aarogya_app.app.test_client()
    response = client.post("/api/hospitals/search",
                           json={"state": "Bihar", "page": 1, "page_size": 10})
    assert response.status_code == 200
    body = response.get_json()
    assert body["total"] >= 1
    assert len(body["hospitals"]) <= 10
    assert all("Bihar" in item["state"] for item in body["hospitals"])


def test_search_by_district_name_and_pin():
    client = aarogya_app.app.test_client()
    district = client.post("/api/hospitals/search",
                           json={"district": "South Andaman", "page": 1, "page_size": 10})
    assert district.status_code == 200
    assert district.get_json()["total"] >= 1

    name = client.post("/api/hospitals/search",
                       json={"q": "G B Pant", "page": 1, "page_size": 10})
    assert name.status_code == 200
    assert any("G B Pant" in item["name"] for item in name.get_json()["hospitals"])

    pin = client.post("/api/hospitals/search",
                      json={"pin": "12ab56", "page": 1, "page_size": 10})
    assert pin.status_code == 200
    assert set(pin.get_json()) >= {"hospitals", "total", "page", "page_size", "pages"}


def test_facility_filters():
    client = aarogya_app.app.test_client()
    response = client.post("/api/hospitals/search",
                           json={"type": "phc", "ownership": "government",
                                 "gps_status": "available", "page": 1, "page_size": 10})
    assert response.status_code == 200
    assert set(response.get_json()) >= {"hospitals", "total", "pages"}


def test_expanded_directory_searches_all_ownership_categories():
    client = aarogya_app.app.test_client()
    for ownership in ("government", "private", "unknown"):
        response = client.post("/api/hospitals/search", json={
            "ownership": ownership, "page": 1, "page_size": 5,
        })
        assert response.status_code == 200
        body = response.get_json()
        assert body["total"] > 0
        assert body["total"] == aarogya_app.HOSPITAL_OWNERSHIP_COUNTS[ownership.title()]
        assert all(item["ownership"].casefold() == ownership for item in body["hospitals"])


def test_invalid_nearby_input_and_missing_profile():
    client = aarogya_app.app.test_client()
    invalid = client.post("/api/hospitals/nearby",
                          json={"lat": "not-a-coordinate", "lon": 77.2})
    assert invalid.status_code == 400
    assert "error" in invalid.get_json()

    outside = client.post("/api/hospitals/nearby", json={"lat": 45, "lon": 77})
    assert outside.status_code == 400

    missing = client.get("/api/hospitals/not-a-real-id")
    assert missing.status_code == 404


def test_nearby_ownership_deduplication_and_coordinate_status(monkeypatch):
    base = {"state": "Delhi", "district": "New Delhi", "lat": 28.6139,
            "lon": 77.209, "gps_status": "provisional",
            "location_verified": False}
    monkeypatch.setattr(aarogya_app, "HOSPITALS_DATA", [
        {**base, "name": "City District Hospital", "facility_id": "dir-government-1",
         "type": "Government", "address": "Central Road", "source": "National directory"},
        {**base, "name": "Private Family Clinic", "facility_id": "dir-private-01",
         "type": "Private", "address": "Market Road"},
        {**base, "name": "Community Health Centre", "facility_id": "dir-unknown-01",
         "type": "Community", "address": "Village Road"},
    ])

    elements = [
        {"type": "node", "id": 101, "lat": 28.614, "lon": 77.209,
         "tags": {"name": "City District Hospital", "amenity": "hospital",
                  "operator:type": "government", "addr:street": "Central Road"}},
        {"type": "node", "id": 102, "lat": 28.614, "lon": 77.209,
         "tags": {"name": "Private Family Clinic", "amenity": "clinic",
                  "operator:type": "private", "addr:street": "Market Road"}},
        {"type": "node", "id": 103, "lat": 28.614, "lon": 77.209,
         "tags": {"name": "Community Health Centre", "amenity": "clinic",
                  "operator": "Local Trust", "addr:street": "Village Road"}},
        {"type": "node", "id": 104, "lat": 28.615, "lon": 77.209,
         "tags": {"name": "Unlisted Health Centre", "amenity": "clinic",
                  "operator": "Local Trust", "addr:street": "Fourth Road"}},
    ]

    class FakeResponse:
        def raise_for_status(self):
            pass

        def json(self):
            return {"elements": elements}

    monkeypatch.setattr(aarogya_app.requests, "post", lambda *args, **kwargs: FakeResponse())
    client = aarogya_app.app.test_client()

    response = client.post("/api/hospitals/nearby", json={
        "lat": 28.6139, "lon": 77.209, "ownership": "government",
    })
    assert response.status_code == 200
    government_results = response.get_json()["hospitals"]
    assert len(government_results) == 1
    assert government_results[0]["ownership"] == "Government"
    assert government_results[0]["source"] == "National directory"
    assert government_results[0]["gps_status"] == "provisional"
    assert government_results[0]["map_coordinate_status"] == "provisional"
    assert government_results[0]["distance_approximate"] is True

    private = client.post("/api/hospitals/nearby", json={
        "lat": 28.6139, "lon": 77.209, "ownership": "private",
    }).get_json()["hospitals"]
    assert len(private) == 1
    assert private[0]["ownership"] == "Private"
    assert private[0]["name"] == "Private Family Clinic"

    unknown = client.post("/api/hospitals/nearby", json={
        "lat": 28.6139, "lon": 77.209, "ownership": "unknown",
    }).get_json()["hospitals"]
    assert len(unknown) == 2
    assert {item["ownership"] for item in unknown} == {"Unknown"}

    all_results = client.post("/api/hospitals/nearby", json={
        "lat": 28.6139, "lon": 77.209,
    }).get_json()["hospitals"]
    assert len(all_results) == 4
    osm_result = next(item for item in all_results if item["source"] == "OpenStreetMap")
    assert osm_result["gps_status"] == "missing"
    assert osm_result["map_coordinate_status"] == "community-mapped"


def test_nearby_rejects_unknown_ownership_filter():
    response = aarogya_app.app.test_client().post(
        "/api/hospitals/nearby",
        json={"lat": 28.6, "lon": 77.2, "ownership": "anything"},
    )
    assert response.status_code == 400
    assert "error" in response.get_json()


def test_directory_search_deduplicates_and_preserves_verified_coordinates(monkeypatch):
    duplicate = {
        "name": "Same District Hospital", "state": "Delhi", "district": "New Delhi",
        "address": "Central Road", "pin": "110001", "type": "Government",
        "facility_type": "District Hospital", "lat": 28.6139, "lon": 77.209,
        "gps_status": "provisional", "location_verified": False,
    }
    verified = {
        **duplicate, "facility_id": "verified-copy-001", "gps_status": "verified",
        "location_verified": True, "lat": 28.614, "lon": 77.2091,
    }
    monkeypatch.setattr(aarogya_app, "HOSPITALS_DATA", [
        {**duplicate, "facility_id": "provisional-copy-01"},
        verified,
    ])
    response = aarogya_app.app.test_client().post(
        "/api/hospitals/search", json={"q": "Same District Hospital"},
    )
    assert response.status_code == 200
    body = response.get_json()
    assert body["total"] == 1
    assert len(body["hospitals"]) == 1
    assert body["hospitals"][0]["gps_status"] == "verified"
    assert body["hospitals"][0]["location_verified"] is True


def test_duplicate_ownership_conflict_is_never_guessed(monkeypatch):
    common = {
        "name": "Shared Facility Name", "state": "Delhi", "district": "New Delhi",
        "lat": 28.6139, "lon": 77.209, "gps_status": "provisional",
        "location_verified": False,
    }
    records = [
        {**common, "facility_id": "government-copy-01", "ownership": "Government"},
        {**common, "facility_id": "private-copy-001", "ownership": "Private"},
    ]
    monkeypatch.setattr(aarogya_app, "HOSPITALS_DATA", records)
    results = aarogya_app.hospital_records_for_search()
    assert len(results) == 1
    assert results[0]["ownership"] == "Unknown"
    assert results[0]["ownership_conflict"] is True
    profile = aarogya_app.app.test_client().get(
        "/api/hospitals/" + results[0]["facility_id"],
    )
    assert profile.status_code == 200
    assert profile.get_json()["hospital"]["ownership"] == "Unknown"


def test_api_response_format_and_empty_search():
    client = aarogya_app.app.test_client()
    empty = client.post("/api/hospitals/search",
                        json={"q": "NoSuchFacilityXYZ", "page": 1, "page_size": 20})
    assert empty.status_code == 200
    body = empty.get_json()
    assert body["hospitals"] == []
    assert body["total"] == 0
    assert body["page"] == 1

    suggestions = client.post("/api/hospitals/suggestions", json={"q": "G B Pant"})
    assert suggestions.status_code == 200
    assert isinstance(suggestions.get_json()["suggestions"], list)


def test_legacy_hospital_api_remains_compatible():
    client = aarogya_app.app.test_client()
    response = client.post("/api/hospitals",
                           json={"state": "Bihar", "district": "Patna", "page": 1, "page_size": 5})
    assert response.status_code == 200
    body = response.get_json()
    assert "hospitals" in body
    assert "total" in body
    assert "source" in body


def test_hospital_profile_and_import_normalization():
    client = aarogya_app.app.test_client()
    hospital = aarogya_app.HOSPITALS_DATA[0]
    profile = client.get("/api/hospitals/" + hospital["facility_id"])
    assert profile.status_code == 200
    body = profile.get_json()["hospital"]
    assert body["name"] == hospital["name"]
    assert "facility_type" in body
    assert "gps_status" in body

    imported = normalize_record(
        {"facility_name": "Test Official PHC", "state_name": "Bihar",
         "district_name": "Patna", "latitude": "25.5941", "longitude": "85.1376",
         "postal_code": "800001", "telephone": "0612-000000"},
        {"name": ["facility_name"], "state": ["state_name"], "district": ["district_name"],
         "lat": ["latitude"], "lon": ["longitude"], "pin": ["postal_code"],
         "phone": ["telephone"]},
        "Test Source", "https://example.gov.in", "2026-01-01",
    )
    assert imported["gps_status"] == "provisional"
    assert imported["location_verified"] is False
    assert imported["pin"] == "800001"


def test_attached_directory_csv_schema_and_explicit_ownership():
    source = {
        "Sr_No": "25",
        "Location_Coordinates": "19.0760, 72.8777",
        "Location": "Near Central Station",
        "Hospital_Name": "Example Private Clinic",
        "Hospital_Category": "Private",
        "Hospital_Care_Type": "Clinic",
        "Address_Original_First_Line": "42 Example Road",
        "State": "Maharashtra",
        "District": "Mumbai",
        "Pincode": "400001",
        "Telephone": "022-12345678",
    }
    record = normalize_record(source, {}, "Attached hospital directory", "", "")
    assert record["name"] == "Example Private Clinic"
    assert record["source_record_id"] == "25"
    assert record["ownership"] == "Private"
    assert record["address"] == "42 Example Road"
    assert record["locality"] == "Near Central Station"
    assert record["lat"] == 19.076
    assert record["lon"] == 72.8777
    assert record["gps_status"] == "provisional"
    assert record["location_verified"] is False

    government = normalize_record(
        {**source, "Hospital_Name": "Example Public Hospital",
         "Hospital_Category": "Public/ Government"},
        {}, "Attached hospital directory", "", "",
    )
    unknown = normalize_record(
        {**source, "Hospital_Category": "0"},
        {}, "Attached hospital directory", "", "",
    )
    assert government["ownership"] == "Government"
    assert unknown["ownership"] == "Unknown"
    assert aarogya_app.normalize_ownership("public") == "Unknown"
    assert merge_records({"type": "Government"}, {"ownership": "Unknown"})["ownership"] == "Government"
    conflict = merge_records(
        {"ownership": "Government"}, {"ownership": "Private"},
    )
    assert conflict["ownership"] == "Unknown"
    assert conflict["ownership_conflict"] is True


def test_hospital_frontend_layout_assets():
    client = aarogya_app.app.test_client()
    response = client.get("/hospitals")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert 'id="initialHospitalMap"' in html
    assert 'id="nameQuery"' in html
    assert 'id="gpsSelect"' in html
    assert 'function initializeInitialMap()' in html
    assert 'requestAnimationFrame(()=>initialMapInstance.invalidateSize())' in html
    assert "className='htype-btn map-toggle'" in html
    assert "mapToggle.dataset.t=hide?'map_show':'map_hide'" in html
    assert "function addBaseMapSwitch(map,controls)" in html
    assert "server.arcgisonline.com/ArcGIS/rest/services/World_Imagery" in html
    assert "Imagery © Esri, Vantor, Earthstar Geographics, and the GIS User Community" in html
    assert "map.removeLayer(satelliteMode?streetLayer:satelliteLayer)" in html
    assert "zoomControl:true,scrollWheelZoom:true,touchZoom:true,doubleClickZoom:true" in html
    assert "button.dataset.t='satellite_view'" in html
    assert "button.dataset.t=satelliteMode?'street_view':'satellite_view'" in html

    css = (PROJECT_ROOT / "static" / "css" / "style.css").read_text(encoding="utf-8")
    assert ".hosp-wrap{max-width:1180px" in css
    assert "color-scheme:dark" in css
    assert ".fg input,.fg select" in css
    assert ".hospital-results-layout" in css
    assert ".hospital-results-layout.map-hidden .map-pane{display:none}" in css
    assert ".install-toast" in css
    assert ".map-controls .basemap-switch" in css
    assert ".initial-map-controls" in css

    main_js = (PROJECT_ROOT / "static" / "js" / "main.js").read_text(encoding="utf-8")
    assert "window.location.pathname === '/hospitals'" in main_js
    assert "map_hide:'Hide map'" in main_js
    assert "satellite_view:'Satellite view'" in main_js
    assert "street_view:'Street map'" in main_js
    assert "nearby_ownership_hint:" in main_js
    assert "markerClusterGroup" in html
    assert "map_coordinate_status" in html
    assert "GPS not independently verified" in html
    assert "Search map by name/address" in html
    assert "Data source:" in html
    assert "h.gps_status==='verified'&&h.location_verified===true" in html
    assert html.count("function addressOf(h)") == 1
    assert "Government (" in html
    assert "Private (" in html
    assert "Unknown (" in html
    assert "All ownership (" in html
