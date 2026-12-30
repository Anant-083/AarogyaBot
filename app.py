import base64
import binascii
import io
import json
import logging
import math
import os
import time
import hashlib
import re
from pathlib import Path

import requests
from flask import Flask, jsonify, render_template, request, send_file, send_from_directory
from groq import Groq
from gtts import gTTS
from langdetect import detect

app = Flask(__name__)
app.config['MAX_CONTENT_LENGTH'] = 8 * 1024 * 1024
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)
BASE_DIR = Path(__file__).resolve().parent
WEATHER_KEY = os.getenv('OPENWEATHER_KEY', '')
CHAT_MODEL = os.getenv('GROQ_CHAT_MODEL', 'openai/gpt-oss-120b')
VISION_MODEL = os.getenv('GROQ_VISION_MODEL', 'meta-llama/llama-4-scout-17b-16e-instruct')

LANG_NAMES = {
    'en': 'English', 'hi': 'Hindi', 'bn': 'Bengali', 'ta': 'Tamil',
    'te': 'Telugu', 'mr': 'Marathi', 'gu': 'Gujarati', 'kn': 'Kannada',
    'ml': 'Malayalam', 'pa': 'Punjabi', 'or': 'Odia', 'as': 'Assamese',
    'ur': 'Urdu', 'sa': 'Sanskrit', 'ks': 'Kashmiri', 'sd': 'Sindhi',
    'ne': 'Nepali', 'kok': 'Konkani', 'doi': 'Dogri', 'mni': 'Manipuri',
    'sat': 'Santali', 'mai': 'Maithili', 'bho': 'Bhojpuri'
}


def error(message, status=400):
    return jsonify({'error': message}), status


def payload():
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def text_field(data, name, limit):
    value = data.get(name, '')
    return value.strip()[:limit] if isinstance(value, str) else ''


def language(data, fallback='en'):
    code = data.get('lang', fallback)
    return code if isinstance(code, str) and code in LANG_NAMES else fallback


def ai_client():
    key = os.getenv('GROQ_API_KEY')
    if not key:
        return None
    return Groq(api_key=key, timeout=25.0, max_retries=1)


def ai_error(exc):
    logger.exception('AI provider request failed')
    name = type(exc).__name__
    if 'Timeout' in name:
        return error('AI service timed out. Please try again.', 504)
    return error('AI service is temporarily unavailable.', 502)


def ai_complete(messages, model, max_tokens=600):
    client = ai_client()
    if client is None:
        raise RuntimeError('AI_NOT_CONFIGURED')
    response = client.chat.completions.create(
        model=model, messages=messages, max_tokens=max_tokens, temperature=0.3
    )
    content = response.choices[0].message.content
    if not isinstance(content, str) or not content.strip():
        raise ValueError('Empty AI response')
    return content


def safe_ai(messages, model, response_key, lang=None, max_tokens=600):
    try:
        content = ai_complete(messages, model, max_tokens)
        result = {response_key: content}
        if lang is not None:
            result['lang'] = lang
        return jsonify(result)
    except RuntimeError as exc:
        if str(exc) == 'AI_NOT_CONFIGURED':
            logger.error('GROQ_API_KEY missing')
            return error('AI service is not configured.', 503)
        return ai_error(exc)
    except Exception as exc:
        return ai_error(exc)


def normalize_hospital_status(hospital):
    status = hospital.get('gps_status', '')
    if hospital.get('location_verified') is True and status == 'verified':
        return 'verified'
    if status in ('provisionally_usable', 'provisional'):
        return 'provisional'
    if status in ('needs_review', 'suspicious'):
        return 'needs_review'
    if status == 'invalid':
        return 'invalid'
    lat, lon = hospital.get('lat'), hospital.get('lon')
    if lat in (None, '') or lon in (None, ''):
        return 'missing'
    try:
        lat, lon = float(lat), float(lon)
        valid = math.isfinite(lat) and math.isfinite(lon) and 6.5 <= lat <= 37.5 and 68 <= lon <= 97.5
    except (TypeError, ValueError):
        valid = False
    if not valid:
        return 'invalid'
    return 'provisional'


def normalize_ownership(value):
    normalized = re.sub(r'[^a-z0-9]+', ' ', str(value or '').casefold()).strip()
    government = bool(re.search(r'\b(government|govt|gov)\b', normalized) or
                      re.search(r'\bpublic sector\b', normalized) or
                      re.search(r'\b(state owned|central government)\b', normalized))
    private = bool(re.search(r'\b(private|privately owned|private sector)\b', normalized))
    if government != private:
        return 'Government' if government else 'Private'
    return 'Unknown'


def duplicate_hospital_key(hospital):
    name = str(hospital.get('name', '')).strip().casefold()
    state = str(hospital.get('state', '')).strip().casefold()
    district = str(hospital.get('district', '')).strip().casefold()
    address = str(hospital.get('address', '')).strip().casefold()
    pin = ''.join(c for c in str(hospital.get('pin', hospital.get('pincode', ''))) if c.isdigit())[:6]
    if pin and name:
        return (pin, name)
    if address:
        return (state, district, address)
    return (state, district, name)


def load_hospitals():
    application_file = BASE_DIR / 'data' / 'hospitals_application.json'
    source_file = application_file if application_file.exists() else (BASE_DIR / 'hospitals.json')
    try:
        with source_file.open(encoding='utf-8') as f:
            data = json.load(f)
        records = [h for h in data if isinstance(h, dict)] if isinstance(data, list) else []
    except (OSError, ValueError):
        logger.exception('Could not load hospital directory')
        return []

    verified_lookup = {}
    try:
        with (BASE_DIR / 'data' / 'hospitals_verified.json').open(encoding='utf-8') as f:
            verified = json.load(f)
        if isinstance(verified, list):
            for item in verified:
                if isinstance(item, dict):
                    verified_lookup[duplicate_hospital_key(item)] = item
    except (OSError, ValueError):
        logger.info('Hospital verification artifact unavailable')

    enriched = []
    for hospital in records:
        item = dict(hospital)
        audit = verified_lookup.get(duplicate_hospital_key(item))
        if audit:
            for field in ('gps_status', 'location_verified', 'lat', 'lon',
                          'category', 'address', 'phone', 'pin'):
                if field not in item or item.get(field) in (None, ''):
                    if field in audit:
                        item[field] = audit[field]
        status = normalize_hospital_status(item)
        item['gps_status'] = status
        item['location_verified'] = item.get('location_verified') is True and status == 'verified'
        item['coordinate_status'] = (
            'verified' if status == 'verified'
            else 'provisional' if status == 'provisional'
            else 'needs_review' if status == 'needs_review'
            else 'missing'
        )
        payload_key = '|'.join(str(item.get(k, '') or '') for k in (
            'source_record_id', 'name', 'state', 'district', 'address'
        ))
        item['facility_id'] = item.get('facility_id') or hashlib.sha256(payload_key.encode('utf-8')).hexdigest()[:16]
        item['facility_type'] = item.get('facility_type') or item.get('category') or item.get('care_type') or 'Hospital'
        item['ownership'] = normalize_ownership(item.get('ownership') or item.get('type'))
        enriched.append(item)
    return enriched


HOSPITALS_DATA = load_hospitals()
HOSPITALS_SOURCE_DATA = HOSPITALS_DATA
HOSPITALS_INDEX = {}
for hospital in HOSPITALS_DATA:
    state = hospital.get('state', '')
    district = hospital.get('district', '')
    if isinstance(state, str) and isinstance(district, str):
        HOSPITALS_INDEX.setdefault(state, {}).setdefault(district, []).append(hospital)
HOSPITAL_SOURCE = 'data.gov.in National Hospital Directory (local snapshot)'
HOSPITAL_SOURCE_URL = 'https://data.gov.in/catalog/hospital-directory-national-health-portal'
HOSPITAL_SNAPSHOT_DATE = 'date not provided with local file'


def classify_facility(hospital):
    value = ' '.join(str(hospital.get(k, '')) for k in ('name', 'care_type', 'category')).lower()
    if 'aiims' in value or 'all india institute of medical sciences' in value:
        return 'AIIMS'
    if 'sub-district' in value or 'sub district' in value:
        return 'Sub-District Hospital'
    if 'district hospital' in value:
        return 'District Hospital'
    if 'medical college' in value or 'institute of medical sciences' in value:
        return 'Medical College'
    if 'phc' in value or 'primary health centre' in value or 'primary health center' in value:
        return 'PHC'
    if 'chc' in value or 'community health centre' in value or 'community health center' in value:
        return 'CHC'
    if 'dispensary' in value:
        return 'Dispensary'
    if 'hospital' in value:
        return 'Hospital'
    return 'Other Healthcare Facility'


def hospital_coordinates_trusted(hospital):
    """Only provisional or explicitly verified in-bounds coordinates are map candidates."""
    status = hospital.get('gps_status')
    return status in ('verified', 'provisional') and is_valid_india_coord(
        hospital.get('lat'), hospital.get('lon')
    )


def hospital_matches_type(hospital, facility_type):
    if not facility_type or facility_type == 'all':
        return True
    if facility_type == 'government':
        return normalize_ownership(hospital.get('ownership') or hospital.get('type')) == 'Government'
    normalized = facility_type.lower()
    if normalized == 'government hospital':
        return (normalize_ownership(hospital.get('ownership') or hospital.get('type')) == 'Government'
                and 'hospital' in classify_facility(hospital).lower())
    return (normalized in classify_facility(hospital).lower() or
            normalized in str(hospital.get('facility_type', '')).lower())


def hospital_matches_ownership(hospital, ownership):
    return not ownership or normalize_ownership(
        hospital.get('ownership') or hospital.get('type')
    ).casefold() == ownership


def hospital_search(data):
    query = text_field(data, 'q', 120).casefold()
    state = text_field(data, 'state', 100).casefold()
    district = text_field(data, 'district', 100).casefold()
    pin = ''.join(c for c in text_field(data, 'pin', 12) if c.isdigit())[:6]
    facility_type = text_field(data, 'type', 30).lower()
    ownership = text_field(data, 'ownership', 30).lower()
    gps_status = text_field(data, 'gps_status', 30).lower()
    matches = []
    for hospital in hospital_records_for_search():
        if state and state not in str(hospital.get('state', '')).casefold():
            continue
        if district and district not in str(hospital.get('district', '')).casefold():
            continue
        if query and query not in ' '.join(str(hospital.get(k, '')) for k in ('name', 'address', 'district', 'state')).casefold():
            continue
        if pin and pin not in str(hospital.get('pin', hospital.get('pincode', hospital.get('pin_code', '')))):
            continue
        if not hospital_matches_type(hospital, facility_type):
            continue
        if not hospital_matches_ownership(hospital, ownership):
            continue
        if gps_status and gps_status not in ('any', 'all'):
            status = str(hospital.get('gps_status', 'missing')).lower()
            if gps_status == 'available' and status not in ('verified', 'provisional'):
                continue
            if gps_status not in ('available',) and status != gps_status:
                continue
        matches.append({**hospital, 'facility_type': classify_facility(hospital),
                        'coordinate_status': (
                            'verified' if hospital.get('gps_status') == 'verified'
                            else 'provisional' if hospital.get('gps_status') == 'provisional'
                            else 'needs_review' if hospital.get('gps_status') == 'needs_review'
                            else 'missing'
                        )})
    return deduplicate_hospital_records(matches)


def paginated_matches(matches, data):
    try:
        page = max(1, int(data.get('page', 1)))
        page_size = min(100, max(1, int(data.get('page_size', data.get('limit', 20)))))
    except (TypeError, ValueError):
        page, page_size = 1, 20
    start = (page - 1) * page_size
    end = start + page_size
    return matches[start:end], page, page_size, len(matches)


@app.context_processor
def inject_version():
    return {'ver': int(time.time())}


@app.after_request
def add_headers(response):
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['Referrer-Policy'] = 'strict-origin-when-cross-origin'
    if request.path == '/sw.js':
        response.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
    elif request.path in ('/', '/chat', '/hospitals', '/medicines', '/emergency', '/prescription'):
        response.headers['Cache-Control'] = 'no-cache, must-revalidate'
    return response


@app.errorhandler(413)
def too_large(_):
    return error('Request is too large.', 413)


def detect_lang(text):
    try:
        result = detect(text)
        return result if result in LANG_NAMES else 'en'
    except Exception:
        return 'en'


def system_prompt(lang):
    return (
        f'You are AarogyaBot, an educational health-information assistant for rural India. '
        f'Respond in {LANG_NAMES[lang]} using the appropriate script. '
        'Do not diagnose, prescribe, recommend personalized medication doses, or claim to be a doctor. '
        'Clearly distinguish general information from medical advice. '
        'For emergency warning signs such as severe breathing difficulty, chest pain, '
        'stroke symptoms, unconsciousness or severe bleeding, advise immediate emergency care. '
        'Do not delay emergency care with home remedies. '
        'When symptoms are unclear, recommend a qualified clinician. '
        'Keep the response short, accessible, and cautious.'
    )


@app.route('/')
def index():
    return render_template('index.html', state_count=len(HOSPITALS_INDEX))


@app.route('/chat')
def chat():
    return render_template('chat.html')


@app.route('/hospitals')
def hospitals():
    return render_template('hospitals.html', states=sorted(HOSPITALS_INDEX),
                           hospital_count=len(HOSPITALS_UNIQUE_DATA),
                           ownership_counts=HOSPITAL_OWNERSHIP_COUNTS,
                           source_url=HOSPITAL_SOURCE_URL, snapshot_date=HOSPITAL_SNAPSHOT_DATE)


@app.route('/medicines')
def medicines():
    return render_template('medicines.html')


@app.route('/emergency')
def emergency():
    return render_template('emergency.html')


@app.route('/prescription')
def prescription():
    return render_template('prescription.html')


@app.route('/offline.html')
def offline():
    return render_template('offline.html')


@app.route('/manifest.json')
def manifest():
    return send_from_directory(str(BASE_DIR / 'static'), 'manifest.json', mimetype='application/manifest+json')


@app.route('/sw.js')
def service_worker():
    response = send_from_directory(str(BASE_DIR / 'static'), 'sw.js', mimetype='application/javascript')
    response.headers['Service-Worker-Allowed'] = '/'
    return response


@app.route('/api/chat', methods=['POST'])
def api_chat():
    data = payload()
    message = text_field(data, 'message', 2000)
    if not message:
        return error('empty message')
    lang = language(data, detect_lang(message))
    history = data.get('history', [])
    if not isinstance(history, list):
        return error('Invalid chat history')
    clean_history = []
    for entry in history[-8:]:
        if not isinstance(entry, dict):
            continue
        role, content = entry.get('role'), entry.get('content')
        if role in ('user', 'assistant') and isinstance(content, str) and content.strip():
            clean_history.append({'role': role, 'content': content[:2000]})
    messages = [{'role': 'system', 'content': system_prompt(lang)}]
    messages.extend(clean_history)
    messages.append({'role': 'user', 'content': message})
    return safe_ai(messages, CHAT_MODEL, 'reply', lang)


@app.route('/api/prescription', methods=['POST'])
def api_prescription():
    data = payload()
    image = data.get('image')
    if not isinstance(image, str) or not image:
        return error('no image provided')
    lang = language(data)
    # Frontend can send raw base64 or a JPEG/PNG data URL.
    mime = 'image/jpeg'
    if image.startswith('data:'):
        header, separator, image = image.partition(',')
        if not separator or header not in ('data:image/jpeg;base64', 'data:image/png;base64'):
            return error('Only JPEG and PNG images are supported')
        mime = header[5:].split(';')[0]
    if len(image) > 7_000_000:
        return error('Image is too large', 413)
    try:
        raw = base64.b64decode(image, validate=True)
    except (ValueError, binascii.Error):
        return error('Invalid base64 image')
    if not raw or len(raw) > 5 * 1024 * 1024:
        return error('Image must be smaller than 5 MB', 413)
    if raw.startswith(b'\xff\xd8\xff'):
        mime = 'image/jpeg'
    elif raw.startswith(b'\x89PNG\r\n\x1a\n'):
        mime = 'image/png'
    else:
        return error('Invalid JPEG or PNG image')
    prompt = (
        f'Explain this prescription in {LANG_NAMES[lang]} using simple language. '
        'Only transcribe medicine names, strengths, timing, and duration when clearly visible. '
        'Do not guess unclear handwriting, missing values, or medicine names. '
        'Label every uncertain item as unreadable and advise checking with the prescriber or pharmacist. '
        'Do not create or modify doses. Explain medical abbreviations only when unambiguous. '
        'Include a short warning to follow the original prescription and seek professional clarification.'
    )
    messages = [{'role': 'user', 'content': [
        {'type': 'text', 'text': prompt},
        {'type': 'image_url', 'image_url': {'url': f'data:{mime};base64,{image}'}}
    ]}]
    return safe_ai(messages, VISION_MODEL, 'summary', lang, max_tokens=1000)


@app.route('/api/districts', methods=['POST'])
def api_districts():
    state = text_field(payload(), 'state', 100).casefold()
    for state_name, districts in HOSPITALS_INDEX.items():
        if state_name.casefold() == state:
            return jsonify({'districts': sorted(districts)})
    return jsonify({'districts': sorted(HOSPITALS_INDEX.get(state, {}))})


@app.route('/api/hospitals', methods=['POST'])
def api_hospitals():
    data = payload()
    state = text_field(data, 'state', 100)
    district = text_field(data, 'district', 100)
    results = hospital_search({**data, 'state': state, 'district': district})
    page_items, page, page_size, total = paginated_matches(results, data)
    return jsonify({'hospitals': page_items, 'total': total, 'page': page,
                    'page_size': page_size, 'pages': math.ceil(total / page_size),
                    'source': HOSPITAL_SOURCE, 'source_url': HOSPITAL_SOURCE_URL,
                    'snapshot_date': HOSPITAL_SNAPSHOT_DATE})


@app.route('/api/hospitals/search', methods=['POST'])
def api_hospitals_search():
    data = payload()
    results = hospital_search(data)
    page_items, page, page_size, total = paginated_matches(results, data)
    pin = ''.join(c for c in text_field(data, 'pin', 12) if c.isdigit())[:6]
    osm_error = False
    live_pin_lookup = bool(pin and not results and len(pin) == 6)
    if live_pin_lookup:
        # The bundled directory has no PIN-code field. Query OSM's postcode-tagged
        # facilities as a live, clearly labelled fallback.
        query = f'[out:json][timeout:8];area["ISO3166-1"="IN"][admin_level=2]->.in;(nwr["amenity"~"hospital|clinic|doctors"]["addr:postcode"="{pin}"](area.in););out center tags;'
        try:
            response = requests.post('https://overpass-api.de/api/interpreter', data={'data': query}, timeout=9,
                                     headers={'User-Agent': 'AarogyaBot/1.0 (public health facility finder)'})
            response.raise_for_status()
            for item in response.json().get('elements', []):
                tags = item.get('tags', {})
                point = item.get('center', item)
                results.append({'name': tags.get('name', 'Unnamed health facility'), 'state': tags.get('addr:state', ''),
                                'district': tags.get('addr:district', ''), 'address': tags.get('addr:street', ''),
                                'pin': pin, 'phone': tags.get('phone', ''), 'type': tags.get('operator', 'OpenStreetMap'),
                                'care_type': tags.get('healthcare', tags.get('amenity', 'Health facility')),
                                'facility_type': 'Hospital' if tags.get('amenity') == 'hospital' else 'Clinic',
                                'lat': point.get('lat'), 'lon': point.get('lon'), 'coordinate_status': 'community-mapped',
                                'source': 'OpenStreetMap'})
        except (requests.RequestException, ValueError, TypeError, KeyError):
            osm_error = True
            logger.info('PIN code OSM lookup unavailable', exc_info=True)
    if live_pin_lookup:
        results = results[:page_size]
        total = len(results)
        page_items = results
    return jsonify({'hospitals': page_items, 'total': total, 'page': page, 'page_size': page_size,
                    'pages': math.ceil(total / page_size),
                    'source': HOSPITAL_SOURCE,
                    'source_url': HOSPITAL_SOURCE_URL, 'snapshot_date': HOSPITAL_SNAPSHOT_DATE,
                    'last_verified': None,
                    'live_pin_lookup': live_pin_lookup, 'osm_unavailable': osm_error})


@app.route('/api/hospitals/suggestions', methods=['POST'])
def api_hospital_suggestions():
    data = payload()
    query = text_field(data, 'q', 120).casefold()
    state = text_field(data, 'state', 100).casefold()
    matches = []
    seen = set()
    for hospital in HOSPITALS_DATA:
        if state and state not in str(hospital.get('state', '')).casefold():
            continue
        name = str(hospital.get('name', '')).strip()
        if query and query not in name.casefold():
            continue
        if not name or name.casefold() in seen:
            continue
        seen.add(name.casefold())
        matches.append({'name': name, 'state': hospital.get('state', ''),
                        'district': hospital.get('district', ''),
                        'facility_id': hospital.get('facility_id')})
        if len(matches) >= 10:
            break
    return jsonify({'suggestions': matches})


@app.route('/api/hospitals/<facility_id>', methods=['GET'])
def api_hospital_profile(facility_id):
    if not re.fullmatch(r'[a-zA-Z0-9_-]{8,32}', facility_id):
        return error('Invalid facility identifier', 400)
    for hospital in hospital_records_for_search():
        if hospital.get('facility_id') == facility_id:
            profile = dict(hospital)
            profile['facility_type'] = classify_facility(hospital)
            profile['gps_status'] = normalize_hospital_status(hospital)
            profile['ownership'] = profile.get('ownership') or profile.get('type') or 'Unknown'
            profile['source'] = profile.get('source') or HOSPITAL_SOURCE
            profile['source_url'] = profile.get('source_url') or HOSPITAL_SOURCE_URL
            profile['last_verification_date'] = profile.get('gps_verification_date') or 'Information not available'
            profile['opening_hours'] = profile.get('opening_hours') or 'Information not available'
            profile['emergency_capability'] = profile.get('emergency_capability')
            if not profile['emergency_capability']:
                profile['emergency_capability'] = 'Information not available'
            return jsonify({'hospital': profile})
    return error('Hospital not found', 404)


def is_valid_india_coord(lat, lon):
    try:
        lat, lon = float(lat), float(lon)
        return math.isfinite(lat) and math.isfinite(lon) and 6.5 <= lat <= 37.5 and 68 <= lon <= 97.5
    except (TypeError, ValueError):
        return False


def haversine_km(lat1, lon1, lat2, lon2):
    radius = 6371
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi, dlambda = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = math.sin(dphi / 2)**2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2)**2
    return 2 * radius * math.atan2(math.sqrt(max(0, a)), math.sqrt(max(0, 1 - a)))


def deduplicate_hospital_records(records):
    unique = []
    by_name = {}
    for record in records:
        name = re.sub(r'[^\w]+', ' ', str(record.get('name', '')).casefold(),
                      flags=re.UNICODE).strip()
        if not name:
            unique.append(dict(record))
            continue
        duplicate = None
        for existing in by_name.get(name, []):
            same_id = bool(record.get('facility_id') and
                           record.get('facility_id') == existing.get('facility_id'))
            address = re.sub(r'\s+', ' ', str(record.get('address', '')).casefold()).strip()
            existing_address = re.sub(r'\s+', ' ', str(existing.get('address', '')).casefold()).strip()
            state = str(record.get('state', '')).casefold().strip()
            existing_state = str(existing.get('state', '')).casefold().strip()
            district = str(record.get('district', '')).casefold().strip()
            existing_district = str(existing.get('district', '')).casefold().strip()
            same_address = bool(address and existing_address and address == existing_address
                                and state and state == existing_state
                                and district == existing_district)
            same_location = False
            if is_valid_india_coord(record.get('lat'), record.get('lon')) and is_valid_india_coord(
                    existing.get('lat'), existing.get('lon')):
                same_location = haversine_km(
                    float(record['lat']), float(record['lon']),
                    float(existing['lat']), float(existing['lon'])
                ) <= 0.15
            if same_id or same_address or same_location:
                duplicate = existing
                break
        if duplicate is None:
            copy = dict(record)
            unique.append(copy)
            by_name.setdefault(name, []).append(copy)
            continue
        for key, value in record.items():
            if duplicate.get(key) in (None, '') and value not in (None, ''):
                duplicate[key] = value
        existing_owner = normalize_ownership(duplicate.get('ownership') or duplicate.get('type'))
        incoming_owner = normalize_ownership(record.get('ownership') or record.get('type'))
        if duplicate.get('ownership_conflict') or (
                existing_owner != 'Unknown' and incoming_owner != 'Unknown'
                and existing_owner != incoming_owner):
            duplicate['ownership'] = 'Unknown'
            duplicate['ownership_status'] = 'unknown'
            duplicate['ownership_source'] = ''
            duplicate['ownership_conflict'] = True
        elif existing_owner == 'Unknown' and incoming_owner != 'Unknown':
            duplicate['ownership'] = incoming_owner
            duplicate['ownership_status'] = incoming_owner.casefold()
        if normalize_hospital_status(record) == 'verified' and normalize_hospital_status(duplicate) != 'verified':
            for key in ('lat', 'lon', 'gps_status', 'location_verified', 'coordinate_status'):
                if key in record:
                    duplicate[key] = record[key]
    return unique


def hospital_records_for_search():
    if HOSPITALS_DATA is HOSPITALS_SOURCE_DATA:
        return HOSPITALS_UNIQUE_DATA
    return deduplicate_hospital_records(HOSPITALS_DATA)


HOSPITALS_UNIQUE_DATA = deduplicate_hospital_records(HOSPITALS_DATA)
HOSPITAL_OWNERSHIP_COUNTS = {
    ownership: sum(
        normalize_ownership(hospital.get('ownership') or hospital.get('type')) == ownership
        for hospital in HOSPITALS_UNIQUE_DATA
    )
    for ownership in ('Government', 'Private', 'Unknown')
}


@app.route('/api/hospitals/nearby', methods=['POST'])
def api_hospitals_nearby():
    data = payload()
    try:
        lat = float(data['lat'])
        lon = float(data['lon'])
        radius = float(data.get('radius', 20))
    except (KeyError, TypeError, ValueError):
        return error('Invalid location or radius')
    if not is_valid_india_coord(lat, lon):
        return error('Location must be within India')
    if not math.isfinite(radius) or not 0 < radius <= 100:
        return error('Radius must be between 0 and 100 km')
    results = []
    facility_type = text_field(data, 'type', 30).lower()
    ownership = text_field(data, 'ownership', 30).lower()
    if ownership not in ('', 'government', 'private', 'unknown'):
        return error('Ownership must be government, private, or unknown')
    query_text = text_field(data, 'q', 120).casefold()
    state_filter = text_field(data, 'state', 100).casefold()
    district_filter = text_field(data, 'district', 100).casefold()
    pin_filter = ''.join(c for c in text_field(data, 'pin', 12) if c.isdigit())[:6]
    gps_filter = text_field(data, 'gps_status', 30).lower()
    emergency_only = data.get('emergency') is True
    for hospital in hospital_records_for_search():
        if not hospital_matches_type(hospital, facility_type):
            continue
        if not hospital_matches_ownership(hospital, ownership):
            continue
        if state_filter and state_filter not in str(hospital.get('state', '')).casefold():
            continue
        if district_filter and district_filter not in str(hospital.get('district', '')).casefold():
            continue
        if query_text and query_text not in ' '.join(
                str(hospital.get(key, '')) for key in ('name', 'address', 'district', 'state')).casefold():
            continue
        hospital_pin = ''.join(c for c in str(
            hospital.get('pin', hospital.get('pincode', hospital.get('pin_code', '')))
        ) if c.isdigit())
        if pin_filter and pin_filter not in hospital_pin:
            continue
        if emergency_only:
            capability = str(hospital.get('emergency_capability', '')).casefold()
            if capability not in ('yes', 'true', 'confirmed') and not hospital.get('emergency_phone'):
                continue
        status = normalize_hospital_status(hospital)
        if gps_filter not in ('', 'any', 'all'):
            if gps_filter == 'available':
                if status not in ('verified', 'provisional'):
                    continue
            elif status != gps_filter:
                continue
        hlat, hlon = hospital.get('lat'), hospital.get('lon')
        if not hospital_coordinates_trusted(hospital):
            continue
        distance = haversine_km(lat, lon, float(hlat), float(hlon))
        if distance <= radius:
            item = dict(hospital)
            item['gps_status'] = status
            item['location_verified'] = hospital.get('location_verified') is True and status == 'verified'
            item['distance_km'] = round(distance, 1)
            item['distance_approximate'] = True
            item['coordinate_status'] = status
            item['map_coordinate_status'] = status
            item['ownership'] = normalize_ownership(hospital.get('ownership') or hospital.get('type'))
            item['facility_type'] = classify_facility(hospital)
            item['source'] = hospital.get('source') or HOSPITAL_SOURCE
            results.append(item)
    # Augment the stale national snapshot with nearby OSM facilities when available.
    osm_error = False
    amenity_filter = '["amenity"="hospital"]["emergency"="yes"]' if emergency_only else '["amenity"~"hospital|clinic"]'
    query = f'[out:json][timeout:8];(node{amenity_filter}(around:{int(radius * 1000)},{lat},{lon});way{amenity_filter}(around:{int(radius * 1000)},{lat},{lon});relation{amenity_filter}(around:{int(radius * 1000)},{lat},{lon}););out center tags;'
    try:
        response = requests.post('https://overpass-api.de/api/interpreter', data={'data': query}, timeout=9,
                                 headers={'User-Agent': 'AarogyaBot/1.0 (public health facility finder)'})
        response.raise_for_status()
        for item in response.json().get('elements', []):
            tags = item.get('tags', {})
            if not isinstance(tags, dict):
                continue
            point = item.get('center', item)
            if not isinstance(point, dict):
                continue
            hlat, hlon = point.get('lat'), point.get('lon')
            if not is_valid_india_coord(hlat, hlon):
                continue
            dist = haversine_km(lat, lon, float(hlat), float(hlon))
            if dist > radius:
                continue
            osm_ownership = normalize_ownership(
                tags.get('operator:type') or tags.get('ownership')
            )
            osm_facility_type = (
                'Hospital' if tags.get('amenity') == 'hospital'
                else str(tags.get('healthcare') or tags.get('amenity') or 'Health facility')
            )
            osm_result = {
                'name': tags.get('name', 'Unnamed health facility'),
                'state': tags.get('addr:state', ''),
                'district': tags.get('addr:district') or tags.get('addr:city', ''),
                'address': tags.get('addr:street', ''),
                'locality': tags.get('addr:suburb') or tags.get('addr:place') or tags.get('addr:city', ''),
                'pin': tags.get('addr:postcode', ''),
                'phone': tags.get('phone', ''),
                'operator': tags.get('operator', ''),
                'ownership': osm_ownership,
                'care_type': tags.get('healthcare', tags.get('amenity', 'Health facility')),
                'facility_type': osm_facility_type,
                'lat': float(hlat), 'lon': float(hlon),
                'gps_status': 'missing',
                'location_verified': False,
                'coordinate_status': 'community-mapped',
                'map_coordinate_status': 'community-mapped',
                'source': 'OpenStreetMap',
                'map_id': f"osm-{item.get('type', 'item')}-{item.get('id')}" if item.get('id') is not None else '',
                'emergency': str(tags.get('emergency', '')).lower() == 'yes',
                'distance_km': round(dist, 1),
                'distance_approximate': True,
            }
            if state_filter and state_filter not in str(osm_result['state']).casefold():
                continue
            if district_filter and district_filter not in str(osm_result['district']).casefold():
                continue
            if query_text and query_text not in ' '.join(
                    str(osm_result.get(key, '')) for key in ('name', 'address', 'district', 'state')).casefold():
                continue
            if pin_filter and pin_filter not in str(osm_result['pin']):
                continue
            if not hospital_matches_ownership(osm_result, ownership):
                continue
            if not hospital_matches_type(osm_result, facility_type):
                continue
            if gps_filter not in ('', 'any', 'all'):
                if gps_filter == 'available':
                    pass
                elif gps_filter != 'missing':
                    continue
            if emergency_only and not osm_result['emergency']:
                continue
            results.append(osm_result)
    except (requests.RequestException, ValueError, TypeError, KeyError):
        osm_error = True
        logger.info('Nearby OSM lookup unavailable', exc_info=True)

    unique_results = []
    seen_ids = set()
    named_results = {}
    for item in results:
        result_id = item.get('facility_id') or item.get('map_id')
        if result_id and result_id in seen_ids:
            continue
        name_key = re.sub(r'[^\w]+', ' ', str(item.get('name', '')).casefold(),
                          flags=re.UNICODE).strip()
        if name_key and name_key not in ('unnamed health facility', 'health facility'):
            duplicate = False
            for existing in named_results.get(name_key, []):
                if haversine_km(
                    float(item['lat']), float(item['lon']),
                    float(existing['lat']), float(existing['lon'])
                ) <= 0.15:
                    duplicate = True
                    break
            if duplicate:
                continue
            named_results.setdefault(name_key, []).append(item)
        if result_id:
            seen_ids.add(result_id)
        unique_results.append(item)
    unique_results.sort(key=lambda h: haversine_km(
        lat, lon, float(h['lat']), float(h['lon'])
    ))
    return jsonify({'source': 'OpenStreetMap + national directory',
                    'osm_unavailable': osm_error, 'snapshot_date': HOSPITAL_SNAPSHOT_DATE,
                    'last_verified': None,
                    'emergency_only': emergency_only,
                    'ownership_filter': ownership or 'all',
                    'hospitals': unique_results[:100]})


@app.route('/api/medicine', methods=['POST'])
def api_medicine():
    data = payload()
    med = text_field(data, 'medicine', 120)
    if not med:
        return error('no medicine provided')
    lang = language(data)
    prompt = (
        f'Explain general educational information about the medicine named {med!r} '
        f'in {LANG_NAMES[lang]}. Cover common uses, side effects, major warnings and when to consult a clinician. '
        'Do not provide personalized doses, prescriptions, or suggest switching brands. '
        'If the medicine identity is ambiguous, say so and ask the user to confirm with a pharmacist.'
    )
    return safe_ai([
        {'role': 'system', 'content': system_prompt(lang)},
        {'role': 'user', 'content': prompt}
    ], CHAT_MODEL, 'info')


@app.route('/api/tts', methods=['POST'])
def api_tts():
    data = payload()
    text = text_field(data, 'text', 500)
    if not text:
        return error('No text provided')
    lang = language(data)
    supported = {'hi', 'bn', 'ta', 'te', 'mr', 'gu', 'kn', 'ml', 'pa', 'ur', 'en', 'ne', 'sa'}
    if lang not in supported:
        return error('Text-to-speech is not supported for this language', 400)
    try:
        buffer = io.BytesIO()
        gTTS(text=text, lang=lang).write_to_fp(buffer)
        buffer.seek(0)
        return send_file(buffer, mimetype='audio/mpeg')
    except Exception:
        logger.exception('TTS failed')
        return error('Speech service is temporarily unavailable', 502)


@app.route('/api/weather', methods=['POST'])
def api_weather():
    if not WEATHER_KEY:
        return error('not configured', 503)
    data = payload()
    try:
        lat, lon = float(data['lat']), float(data['lon'])
    except (KeyError, TypeError, ValueError):
        return error('Invalid location')
    if not is_valid_india_coord(lat, lon):
        return error('Location must be within India')
    try:
        response = requests.get('https://api.openweathermap.org/data/2.5/weather', params={
            'lat': lat, 'lon': lon, 'appid': WEATHER_KEY, 'units': 'metric'
        }, timeout=6)
        response.raise_for_status()
        info = response.json()
        temp = float(info['main']['temp'])
        humidity = float(info['main']['humidity'])
        warning = ''
        if temp > 38:
            warning = 'Heat alert: stay hydrated and avoid prolonged sun exposure'
        elif temp < 10:
            warning = 'Cold alert: dress warmly'
        return jsonify({'city': info.get('name', ''), 'temp': round(temp),
                        'humidity': humidity, 'desc': info['weather'][0]['description'].title(),
                        'warning': warning})
    except (requests.RequestException, ValueError, KeyError, IndexError, TypeError):
        logger.exception('Weather request failed')
        return error('Weather service is temporarily unavailable', 502)


if __name__ == '__main__':
    app.run(debug=os.getenv('FLASK_DEBUG') == '1')
