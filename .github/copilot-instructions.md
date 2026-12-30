# AarogyaBot repository guidance

## Runtime and commands

- Python 3.11 / Flask app; no JavaScript package manifest or frontend build step.
- Install dependencies and run locally:

  ```powershell
  py -m pip install -r requirements.txt
  $env:GROQ_API_KEY = "your-groq-key"
  py app.py
  ```

  The app listens on `http://localhost:5000`. Set `OPENWEATHER_KEY` only when exercising `/api/weather`; set `FLASK_DEBUG=1` for Flask debug mode.

- Production-style run: `gunicorn app:app`.
- Syntax check:

  ```powershell
  py -m compileall -q app.py scripts
  ```

- Run the automated backend suite and a focused test:

  ```powershell
  py -m pip install -r requirements.txt
  py -m pytest -q
  py -m pytest -q tests/test_hospital_finder.py::test_search_by_state_and_pagination
  ```

  There is no configured lint/format command. Example manual smoke test:

  ```powershell
  Invoke-RestMethod -Method Post -Uri http://localhost:5000/api/hospitals -ContentType 'application/json' -Body '{"state":"Bihar","district":"Patna"}'
  ```

  Useful single-endpoint checks are documented in `README.md` (`/api/chat`, `/api/hospitals`, `/api/hospitals/nearby`, and `/api/medicine`). AI requests require `GROQ_API_KEY`; hospital search can be checked without it.

## Architecture

- `app.py` is the application monolith: Flask startup, page routes, API routes, hospital data loading/indexing, input validation, Groq integration, TTS, weather, and OpenStreetMap fallback all live here.
- Hospital records are loaded once from `hospitals.json` at startup. `HOSPITALS_INDEX` provides the state/district lookup used by page and API responses. Restart the app after changing that JSON file.
- The root JSON is a bundled hospital snapshot. `data/` contains cleaning/audit/verification artifacts and `scripts/` contains the corresponding offline pipeline.
- Public features are server-rendered Jinja templates in `templates/`, with shared navigation, theme, PWA, and localization behavior in `templates/base.html`; feature-specific JavaScript is embedded in each template.
- `static/js/main.js` owns global UI behavior and the `TRANSLATIONS` table. `static/css/style.css` is the shared visual system. `static/sw.js` and `static/manifest.json` implement the installable PWA/offline behavior.
- External integrations are accessed directly from Flask: Groq for chat/vision/medicine, gTTS for server-side speech, OpenWeatherMap for optional weather alerts, and OpenStreetMap Overpass for live hospital fallback.

## Hospital data conventions

- Use `scripts/clean_hospitals.py`, `scripts/audit_coordinates.py`, then `scripts/flag_suspicious_hospitals.py` to clean and review coordinates. Outputs belong in `data/` and must not silently become verified.
- Only coordinates with `location_verified is True` and `gps_status == "verified"` are trusted for nearby ranking and map pins in `app.py`. Other records may remain searchable but must not be presented as verified GPS.
- The official data.gov.in importer requires a server-side key:

  ```powershell
  $env:DATA_GOV_IN_API_KEY = "your-data.gov.in-key"
  py scripts/import_official_hospitals.py
  py scripts/import_official_hospitals.py --activate
  ```

  The first command imports to `data/hospitals_official_enriched.json`; `--activate` replaces `hospitals.json`. Imported coordinates remain unverified unless independently reviewed.

## Backend conventions

- Use `payload()` for JSON object handling and `text_field()`/`language()` for bounded string and language normalization. API endpoints use `error()` for consistent JSON error responses.
- AI calls go through `ai_complete()` and `safe_ai()`; preserve the existing cautious health prompts and emergency escalation language. Do not turn responses into diagnoses or personalized dose recommendations.
- Prescription uploads accept JPEG/PNG base64 or data URLs, are size-limited, and must be validated as real image signatures. Keep the existing uncertainty and prescriber/pharmacist clarification behavior.
- Nearby search uses the India coordinate bounds and Haversine distance. Keep OpenStreetMap results explicitly labelled `community-mapped`; never merge them into the trusted national-directory coordinate set.

## Frontend conventions

- Every page template extends `templates/base.html` and keeps page-specific behavior in its own `{% block scripts %}`.
- Language support spans 23 codes in `LANG_NAMES` (`app.py`) and the corresponding translation table in `static/js/main.js`. When adding visible shared UI text, add a `data-t` key and translations rather than introducing an English-only label.
- Theme and language preferences use browser `localStorage`; the app does not implement accounts or server-side user data storage.
- PWA asset URLs should continue to use cache-busting versioning from `inject_version()` and the service worker should be updated when cached asset behavior changes.
