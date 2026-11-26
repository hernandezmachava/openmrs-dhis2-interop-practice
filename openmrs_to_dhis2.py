#!/usr/bin/env python3
"""OpenMRS FHIR R4 + REST -> DHIS2 Tracker sync.

FHIR for clinical resources + Patient demographics.
REST v=full for person.attributes[] - FHIR does not reliably expose these.
Concept-valued attributes: display -> normal TEA, concept UUID -> *_UUID TEA.
Gender: FHIR M/F/other/unknown -> DHIS2 option-set code male/female/other/unknown.

ORG UNIT RULE - DO NOT CHANGE:
  DiszpKrYNg8 is the EXISTING DHIS2 org unit "Ngelehun CHC"
  (Sierra Leone > Bo > Badjia > Ngelehun CHC).
  This script NEVER creates, renames or updates organisationUnits.
  It only sends the UID as "orgUnit": "DiszpKrYNg8" in TEI / enrollment / event payloads.
  Never POST/PATCH/PUT to /organisationUnits or include "organisationUnits"
  in any metadata payload.

Verified against REST dumps for patient 47b87527-df30-4969-8030-388254ffc3a1:
  identifiers: OpenMRS ID=10001W3, ID Card=FADM-2026-001
  address: Sommerschield, KaMpfumo, Maputo City, Mozambique
  attribute: Telephone Number=841234567
  relationship: Maria Teresa Antonio - Niece/Nephew (Aunt/Uncle/Niece/Nephew)
"""
import argparse, hashlib, json, os, sys, time
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import urlparse, urljoin
import requests
from requests.auth import HTTPBasicAuth

OPENMRS_BASE = os.environ.get("OPENMRS_BASE")
DHIS2_BASE = os.environ.get("DHIS2_BASE")
OPENMRS_URL = os.environ.get("OPENMRS_URL", "http://localhost:8088/openmrs")
OPENMRS_USERNAME = os.environ.get("OPENMRS_USERNAME", "admin")
OPENMRS_PASSWORD = os.environ.get("OPENMRS_PASSWORD", "Admin123")
DHIS2_USERNAME = os.environ.get("DHIS2_USERNAME", "admin")
DHIS2_PASSWORD = os.environ.get("DHIS2_PASSWORD", "district")

if not OPENMRS_BASE or not DHIS2_BASE:
    print("ERROR: OPENMRS_BASE and DHIS2_BASE must be set"); sys.exit(2)

OPENMRS_BASE = OPENMRS_BASE.rstrip("/"); DHIS2_BASE = DHIS2_BASE.rstrip("/")
OPENMRS_URL = OPENMRS_URL.rstrip("/")
OPENMRS_REST = os.environ.get("OPENMRS_REST", f"{OPENMRS_URL}/ws/rest/v1")

DHIS2_PROGRAM_UID = "gN30TM4QgUc"
# Reference only - existing org unit "Ngelehun CHC". Never create/update it.
DHIS2_ORG_UNIT_UID = os.environ.get("DHIS2_ORG_UNIT_UID", "DiszpKrYNg8")
DHIS2_TEI_TYPE = "nEenWmSyUEp"

# --- Tracked Entity Attributes --- Must match tracker_metadata.json exactly
ATTR = {
    "openmrs_id": "gptgDoERmtI", "id_card": "kDOJXb4Mume",
    "given": "FZDeLQdeCtr", "middle": "C4N7xgaj8ZH", "family": "p1yNtdWjpfw",
    "family2": "iUymS8GI7jr", "full": "lorARN1YmFe", "gender": "e68c62zF7tT",
    "birthdate": "ti3xSmn6Dmi", "birth_est": "ElRFIy6NsHt",
    "deceased": "akCGQfeElBR", "death_date": "hUQCdpSb2cE",
    "marital": "yYfUIwKjKbD", "phone": "s7cSEkOUJ1n", "email": "WA4nJxJixrc",
    "addr1": "WVRbaat1pLI", "addr2": "pdBY1lLxw4j", "city": "gVTkIUUGErj",
    "state": "rUo4yS5tmTq", "country": "zkH2XPaPlXh", "postal": "o7oeWPvmSuy",
    "birthplace": "CK4OLnIjMJU", "citizenship": "DdW86iJhQsO",
    "health_center": "kQuWeYNsN1R", "health_district": "qQKhGdUefBv",
    "mother": "hA93Q5sG3x5", "race": "Gw4lDaFNnij", "language": "XTYczhmZcuT",
    "next_of_kin": "LIjoaJNN6g0", "legacy": "uN6ydopwUhi",
    "old_id": "MKgLKwzJR7t", "openmrs_ident_no": "M7qkVIYBQMe",
    "ssn": "Wu9LUDEMPly", "uuid": "z06Ll7yal5R", "unknown": "YYW1K76ONkg",
    "civil_uuid": "a1B2c3D4e5F", "birthplace_uuid": "b2C3d4E5f6G",
    "citizenship_uuid": "c3D4e5F6g7H", "health_center_uuid": "d4E5f6G7h8I",
    "race_uuid": "e5F6g7H8i9J",
}
ATTR_OPENMRS_ID = ATTR["openmrs_id"]; ATTR_ID_CARD = ATTR["id_card"]

STAGE_VITALS = "D1nQ7yOBrkv"; STAGE_MED = "A3i9VKdCEJD"; STAGE_CONDITION = "K7pQ2wXz9Lm"
STAGE_ALLERGY = "M3nB8vC1xZq"; STAGE_SERVICE = "P9oL4kJ6hGd"; STAGE_ENCOUNTER = "R2tY7uI0oPa"
STAGE_IMMUN = "S5dF8gH2jKl"; STAGE_OTHER_OBS = "T6vB9nM3qWe"

DE = {
    "diastolic": "dhOZCQspTdk", "weight": "m6n1XUf8yOA", "height": "CHOVRkiEYVM",
    "resp": "q2ZADsfX7N7", "systolic": "W1cB7Yl1QgO", "temp": "Y2Ue8mqOLmj",
    "pulse": "a48RvimXRcd", "spo2": "DedOFiD5mtf", "muac": "SmZLzdwdCy7", "bmi": "ygtHkguBjLf",
    "obs_code": "npYlgVSlI0S", "obs_display": "IIFSalBX96l", "obs_value": "CkLtWUTaXfC",
    "cond_code": "FRHJTFyLG4M", "cond_display": "ZB986BsHftD", "cond_status": "pazM5PyNmJj",
    "cond_onset": "yhWc7Pw55uq", "cond_recorded": "FTLXAcDmrRS",
    "allergy_code": "bnZgbfzjpDq", "allergy_display": "czk2z1NGLQh",
    "allergy_clinical": "ef9PfDMoRYi", "allergy_verif": "lD5b5Ph3MKz",
    "allergy_type": "H3Zt5cXscfC", "allergy_crit": "TimUnA34yMT",
    "allergy_sev": "sEW27LlcXeX", "allergy_manifest": "ay11WrzPwbw", "allergy_note": "uPXVmXaZ8Fy",
    "sr_code": "jmyJQArZpnp", "sr_display": "Hg057NcwIoc", "sr_status": "ETN4awCGvYf",
    "sr_order": "rUh9NirrCen", "sr_instr": "R1cfPHmhpXZ",
    "med_name": "nlVWm32X8z6", "med_dosage": "klnOeVwHl06", "med_freq": "QN7zi7eXNJi",
    "med_duration": "Ag1LoaRnJX4", "med_route": "WUBkwtPSvbx", "med_qty": "fIouiPW3tIK",
    "med_refills": "eydTym0lxYd", "med_status": "i9t6vz0RdIq",
    "med_order": "AzpA5QY5xiP", "med_instr": "EXnJ3bvu7gQ",
    "enc_status": "TnzHsWNrS8w", "enc_class": "U8iO1pA4sDf",
}

TIMEOUT = 30
OPENMRS_AUTH = HTTPBasicAuth(OPENMRS_USERNAME, OPENMRS_PASSWORD)
DHIS2_AUTH = HTTPBasicAuth(DHIS2_USERNAME, DHIS2_PASSWORD)
FHIR_H = {"Accept": "application/fhir+json"}
REST_H = {"Accept": "application/json"}
DHIS2_H = {"Accept": "application/json", "Content-Type": "application/json"}
STATE_FILE = Path("integration/state/sync_state.json"); OUT_DIR = Path("integration/output")

VITAL_CIEL = {"5085": "systolic", "5086": "diastolic", "5087": "pulse", "5088": "temp",
              "5089": "weight", "5090": "height", "5092": "spo2", "5242": "resp",
              "1342": "bmi", "1343": "muac"}
VITAL_DE = {"systolic": DE["systolic"], "diastolic": DE["diastolic"], "pulse": DE["pulse"],
            "temp": DE["temp"], "weight": DE["weight"], "height": DE["height"],
            "spo2": DE["spo2"], "resp": DE["resp"], "bmi": DE["bmi"], "muac": DE["muac"]}

FREQ_DISPLAY_TO_CODE = {"Once daily": "160862", "Twice daily": "160858", "Thrice daily": "160866",
    "Four times daily": "160870", "Once daily, at bedtime": "160863",
    "Once daily, in the morning": "160865", "Once daily, in the evening": "160864",
    "Twice daily before meals": "160859", "Twice daily with meals": "160861",
    "Twice daily after meals": "160860", "Thrice daily, before meals": "160868",
    "Thrice daily, after meals": "160867", "Thrice daily, with meals": "160869",
    "Four times daily, after meals and at bedtime": "160871",
    "Four times daily, before meals and at bedtime": "160872"}
ROUTE_DISPLAY_TO_CODE = {"Oral": "160240", "Intravenous": "160242", "Intramuscular": "160243",
    "Subcutaneous": "160245", "Inhalation": "160241", "Intranasal": "161253",
    "In left ear": "162385", "In right ear": "162386", "In both ears": "162387",
    "In left eye": "162388", "In right eye": "162389", "In both eyes": "162390",
    "Transdermal": "162391", "Vaginally": "162392", "Rectally": "162393",
    "Per NG tube": "162798", "Intraosseous": "162824"}
GENDER_FHIR_TO_DHIS2 = {"M": "male", "F": "female", "male": "male", "female": "female",
                        "other": "other", "unknown": "unknown", "": ""}
REST_ATTR_MAP = {
    "Birthplace": ("birthplace", "birthplace_uuid"),
    "Citizenship": ("citizenship", "citizenship_uuid"),
    "Civil Status": ("marital", "civil_uuid"),
    "Health Center": ("health_center", "health_center_uuid"),
    "Health District": ("health_district", None),
    "Mother's Name": ("mother", None),
    "Race": ("race", "race_uuid"),
    "Telephone Number": ("phone", None),
    "email": ("email", None),
    "Email Address": ("email", None),
    "Unknown patient": ("unknown", None),
    "Preferred Language": ("language", None),
}
VALID_COND_STATUS = {"active", "inactive", "recurrence", "relapse", "remission", "resolved", "unknown"}
VALID_ALLERGY_CLINICAL = {"active", "inactive", "resolved"}
VALID_ALLERGY_VERIF = {"unconfirmed", "presumed", "confirmed", "refuted", "entered-in-error"}
VALID_ALLERGY_TYPE = {"allergy", "intolerance"}
VALID_ALLERGY_CRIT = {"low", "high", "unable-to-assess"}
VALID_ALLERGY_SEV = {"mild", "moderate", "severe"}
VALID_SR_STATUS = {"draft", "active", "on-hold", "revoked", "completed", "entered-in-error", "unknown"}
VALID_MED_STATUS = {"active", "on-hold", "cancelled", "completed", "entered-in-error", "stopped", "draft", "unknown"}
VALID_ENC_STATUS = {"planned", "arrived", "triaged", "in-progress", "onleave", "finished", "cancelled", "entered-in-error", "unknown"}
VALID_ENC_CLASS = {"AMB", "EMER", "FLD", "HH", "IMP", "ACUTE", "NONAC", "OBSENC", "PRENC", "SS", "VR", "UNKNOWN"}
VALID_MED_FREQ = set(FREQ_DISPLAY_TO_CODE.values()); VALID_MED_ROUTE = set(ROUTE_DISPLAY_TO_CODE.values())
VALID_GENDER = {"male", "female", "other", "unknown"}

def clean_option(value, valid_set, label=""):
    v = (value or "").strip()
    if v and v not in valid_set:
        print(f"  warn: dropping invalid option {label}={v!r}"); return ""
    return v

_DHIS2_ALPHABET = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
_DHIS2_LETTERS = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
def dhis2_uid_from_key(key: str) -> str:
    digest = hashlib.sha1(key.encode("utf-8")).digest()
    uid_chars = [_DHIS2_LETTERS[digest[0] % len(_DHIS2_LETTERS)]]
    for i in range(1, 11):
        uid_chars.append(_DHIS2_ALPHABET[digest[i] % len(_DHIS2_ALPHABET)])
    return "".join(uid_chars)

def _normalize_fhir_url(url: str) -> str:
    if not url: return url
    base = urlparse(OPENMRS_BASE); nxt = urlparse(url)
    if not nxt.netloc: return urljoin(OPENMRS_BASE + "/", url.lstrip("/"))
    path = nxt.path
    if nxt.query: path += "?" + nxt.query
    return f"{base.scheme}://{base.netloc}{path}"

def get_json(url, auth, headers=None, params=None, retries=5):
    last = None
    for attempt in range(retries):
        try:
            r = requests.get(url, auth=auth, headers=headers, params=params, timeout=TIMEOUT)
            r.raise_for_status(); return r.json()
        except Exception as e:
            last = e
            status = getattr(getattr(e, "response", None), "status_code", None)
            if status in (400, 404): raise e
            print(f"  retry {attempt+1}/{retries} GET {url}: {e}")
            if attempt < retries - 1: time.sleep(2 * (attempt + 1))
    raise last

def fetch_all_pages(first_url, auth, headers, params=None):
    out, url, params = [], first_url, params; seen = set()
    while url:
        url = _normalize_fhir_url(url)
        if url in seen: print(f"  warn: pagination loop at {url}"); break
        seen.add(url); bundle = get_json(url, auth, headers, params=params); params = None
        for e in bundle.get("entry", []):
            if e.get("resource"): out.append(e["resource"])
        nxt = next((l.get("url") for l in bundle.get("link", []) if l.get("relation") == "next"), None)
        url = nxt
    return out

def load_state():
    if STATE_FILE.exists():
        try: return json.loads(STATE_FILE.read_text())
        except Exception: pass
    return {"lastSync": None, "synced": {}}
def save_state(state):
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=2))

def first_coding_text(code_obj):
    if not code_obj: return "", ""
    if isinstance(code_obj, str): return "", code_obj
    codings = code_obj.get("coding", []) or []
    ciel, display, fallback = "", code_obj.get("text", "") or "", ""
    for c in codings:
        if not isinstance(c, dict): continue
        if c.get("system") == "https://cielterminology.org": ciel = c.get("code", "")
        if not display and c.get("display"): display = c["display"]
        code = c.get("code", "") or ""
        if code and len(code) < 20 and not fallback: fallback = code
    return (ciel or fallback), display

def code_from_codeable(cc):
    if not cc: return ""
    if isinstance(cc, str): return cc
    for c in cc.get("coding", []) or []:
        code = c.get("code", "") or ""
        if code and len(code) < 20: return code
    return cc.get("text", "") or ""

def allergy_type_value(a):
    t = a.get("type")
    if isinstance(t, dict):
        v = code_from_codeable(t)
        return v if v in VALID_ALLERGY_TYPE else ""
    if isinstance(t, str) and t in VALID_ALLERGY_TYPE: return t
    return ""

def option_code(ciel_code, display, fallback_map):
    if ciel_code: return ciel_code
    return fallback_map.get(display, "") if display else ""

def dv(de_uid, value):
    if value is None or value == "": return None
    return {"dataElement": de_uid, "value": str(value)}
def add_dvs(lst, pairs):
    for de_uid, v in pairs:
        d = dv(de_uid, v)
        if d: lst.append(d)

def event(stage, occurred, dvs, uid_key=None, status="COMPLETED", enrollment=None):
    if not dvs: return None
    d = (occurred or date.today().isoformat())[:10]
    e = {"program": DHIS2_PROGRAM_UID, "programStage": stage, "orgUnit": DHIS2_ORG_UNIT_UID,
         "occurredAt": d, "scheduledAt": d, "status": status, "dataValues": dvs}
    if enrollment: e["enrollment"] = enrollment
    if uid_key: e["event"] = dhis2_uid_from_key(uid_key)
    return e

def fetch_existing_tei_map():
    mapping = {}; url = f"{DHIS2_BASE}/tracker/trackedEntities"
    params = {"program": DHIS2_PROGRAM_UID, "orgUnit": DHIS2_ORG_UNIT_UID,
              "fields": "trackedEntity,attributes[attribute,value],enrollments[enrollment,program]", "paging": "false"}
    try: data = get_json(url, DHIS2_AUTH, DHIS2_H, params=params)
    except Exception as e: print(f"  warn: could not fetch existing TEIs: {e}"); return mapping
    for te in data.get("trackedEntities", []) or data.get("instances", []):
        openmrs_id = None
        for a in te.get("attributes", []) or []:
            if a.get("attribute") == ATTR_OPENMRS_ID: openmrs_id = a.get("value")
        if not openmrs_id: continue
        enr_uid = None
        for enr in te.get("enrollments", []) or []:
            if enr.get("program") == DHIS2_PROGRAM_UID: enr_uid = enr.get("enrollment")
        if enr_uid: mapping[openmrs_id] = (te.get("trackedEntity"), enr_uid)
    print(f"  Found {len(mapping)} existing TEIs in DHIS2 to reuse"); return mapping

def fetch_existing_event_map():
    mapping = {}; url = f"{DHIS2_BASE}/tracker/events"
    params = {"program": DHIS2_PROGRAM_UID, "orgUnit": DHIS2_ORG_UNIT_UID,
              "fields": "event,enrollment", "paging": "false"}
    try: data = get_json(url, DHIS2_AUTH, DHIS2_H, params=params)
    except Exception as e: print(f"  warn: could not fetch existing events: {e}"); return mapping
    for ev in data.get("events", []) or data.get("instances", []):
        if ev.get("event") and ev.get("enrollment"): mapping[ev["event"]] = ev["enrollment"]
    print(f"  Found {len(mapping)} existing events in DHIS2"); return mapping

def fetch_patients(limit=None, only_patient=None, since=None, exclude=None):
    exclude = set(exclude or [])
    if only_patient:
        if only_patient in exclude: return []
        return [get_json(f"{OPENMRS_BASE}/Patient/{only_patient}", OPENMRS_AUTH, FHIR_H)]
    params = {"_count": 100}
    if since: params["_lastUpdated"] = f"gt{since}"
    patients = fetch_all_pages(f"{OPENMRS_BASE}/Patient", OPENMRS_AUTH, FHIR_H, params=params)
    patients = [p for p in patients if p.get("id") not in exclude]
    return patients[:limit] if limit else patients

def fetch_resource(resource, patient_uuid):
    return fetch_all_pages(f"{OPENMRS_BASE}/{resource}", OPENMRS_AUTH, FHIR_H,
                           params={"patient": patient_uuid, "_count": 100})

def fetch_rest_person(patient_uuid):
    try:
        data = get_json(f"{OPENMRS_REST}/patient/{patient_uuid}?v=full", OPENMRS_AUTH, REST_H)
    except Exception as e:
        print(f"  warn: REST patient {patient_uuid} failed: {e}"); return {}, {}, {}
    display, uuids = {}, {}
    person = data.get("person", {}) or {}
    for a in person.get("attributes", []) or []:
        if a.get("voided"): continue
        at = a.get("attributeType", {}) or {}
        name = at.get("display") or ""
        if name not in REST_ATTR_MAP: continue
        v = a.get("value")
        if isinstance(v, dict):
            if v.get("display"): display[name] = v["display"]
            if v.get("uuid"): uuids[name] = v["uuid"]
        elif v is not None and str(v) != "":
            display[name] = str(v)
    return display, uuids, person

def _bool_str(v):
    if isinstance(v, bool): return "true" if v else "false"
    if isinstance(v, str): return "true" if v.strip().lower() in ("true", "yes", "1", "t") else "false" if v.strip().lower() in ("false", "no", "0", "f") else ""
    return ""

def build_tracked_entity(patient):
    pid = patient.get("id", "")
    ids = {}
    for ident in patient.get("identifier", []) or []:
        t = (ident.get("type", {}) or {}).get("text", "") or ""
        if t and ident.get("value"): ids[t] = ident.get("value")
    openmrs_id = ids.get("OpenMRS ID") or (patient.get("identifier", [{}])[0].get("value", pid) if patient.get("identifier") else pid)
    name0 = (patient.get("name", []) or [{}])[0]
    given_list = name0.get("given", []) or []
    given = given_list[0] if len(given_list) > 0 else ""
    middle = given_list[1] if len(given_list) > 1 else ""
    family = name0.get("family", "") or ""
    family2 = ""
    full = name0.get("text") or " ".join([x for x in [given, middle, family] if x])
    gender = clean_option(GENDER_FHIR_TO_DHIS2.get((patient.get("gender") or "").strip(), ""), VALID_GENDER, "gender")
    birthdate = (patient.get("birthDate") or "")[:10]
    birth_est = ""; deceased = ""; death_date = ""
    if patient.get("deceasedBoolean") is not None: deceased = "true" if patient.get("deceasedBoolean") else "false"
    if patient.get("deceasedDateTime"): death_date = patient.get("deceasedDateTime")[:10]; deceased = "true"
    marital = ""
    mc = patient.get("maritalStatus")
    if isinstance(mc, dict): marital = mc.get("text") or code_from_codeable(mc)
    elif isinstance(mc, str): marital = mc
    phone = ""; email = ""
    for t in patient.get("telecom", []) or []:
        if t.get("system") == "phone" and not phone: phone = t.get("value", "")
        if t.get("system") == "email" and not email: email = t.get("value", "")
    addr0 = (patient.get("address", []) or [{}])[0]
    lines = addr0.get("line", []) or []
    addr1 = lines[0] if len(lines) > 0 else ""
    addr2 = lines[1] if len(lines) > 1 else ""
    city = addr0.get("city", "") or ""; state = addr0.get("state", "") or ""
    country = addr0.get("country", "") or ""; postal = addr0.get("postalCode", "") or ""
    next_of_kin = ""
    for c in patient.get("contact", []) or []:
        nm = (c.get("name") or {}).get("text") or ""
        if nm: next_of_kin = nm; break
    language = ""
    comm = patient.get("communication", []) or []
    if comm:
        lang = (comm[0].get("language") or {})
        language = lang.get("text") or code_from_codeable(lang)
    rest_display, rest_uuid, rest_person = fetch_rest_person(pid)
    if rest_display.get("Telephone Number") and not phone: phone = rest_display["Telephone Number"]
    if rest_display.get("email") and not email: email = rest_display["email"]
    if rest_display.get("Email Address") and not email: email = rest_display["Email Address"]
    if rest_display.get("Civil Status") and not marital: marital = rest_display["Civil Status"]
    vals = {
        "openmrs_id": openmrs_id, "id_card": ids.get("ID Card", ""),
        "legacy": ids.get("Legacy ID", ""), "old_id": ids.get("Old Identification Number", ""),
        "openmrs_ident_no": ids.get("OpenMRS Identification Number", ""), "ssn": ids.get("SSN", ""),
        "given": given, "middle": middle, "family": family, "family2": family2, "full": full,
        "gender": gender, "birthdate": birthdate, "birth_est": birth_est,
        "deceased": deceased, "death_date": death_date, "marital": marital,
        "phone": phone, "email": email, "addr1": addr1, "addr2": addr2,
        "city": city, "state": state, "country": country, "postal": postal,
        "uuid": pid, "next_of_kin": next_of_kin, "language": language,
        "birthplace": rest_display.get("Birthplace", ""),
        "citizenship": rest_display.get("Citizenship", ""),
        "health_center": rest_display.get("Health Center", ""),
        "health_district": rest_display.get("Health District", ""),
        "mother": rest_display.get("Mother's Name", ""),
        "race": rest_display.get("Race", ""),
        "unknown": _bool_str(rest_display.get("Unknown patient", "")),
        "civil_uuid": rest_uuid.get("Civil Status", ""),
        "birthplace_uuid": rest_uuid.get("Birthplace", ""),
        "citizenship_uuid": rest_uuid.get("Citizenship", ""),
        "health_center_uuid": rest_uuid.get("Health Center", ""),
        "race_uuid": rest_uuid.get("Race", ""),
    }
    if rest_person:
        if rest_person.get("birthdateEstimated") is not None: vals["birth_est"] = "true" if rest_person["birthdateEstimated"] else "false"
        if rest_person.get("dead") is not None: vals["deceased"] = "true" if rest_person["dead"] else "false"
        if rest_person.get("deathDate"): vals["death_date"] = str(rest_person["deathDate"])[:10]
        names = rest_person.get("names", []) or []
        if names:
            n0 = names[0]
            if n0.get("givenName"): vals["given"] = n0["givenName"]
            if n0.get("middleName"): vals["middle"] = n0["middleName"]
            if n0.get("familyName"): vals["family"] = n0["familyName"]
            if n0.get("familyName2"): vals["family2"] = n0["familyName2"]
            vals["full"] = " ".join([x for x in [vals["given"], vals["middle"], vals["family"], vals["family2"]] if x])
    if not next_of_kin:
        try:
            rels = get_json(f"{OPENMRS_REST}/relationship?person={pid}&v=full", OPENMRS_AUTH, REST_H)
            for rel in (rels.get("results", []) or []):
                if rel.get("voided"): continue
                rt = rel.get("relationshipType") or {}
                pa = rel.get("personA") or {}; pb = rel.get("personB") or {}
                if pa.get("uuid") == pid:
                    other, rel_label = pb.get("display", ""), rt.get("bIsToA", "")
                elif pb.get("uuid") == pid:
                    other, rel_label = pa.get("display", ""), rt.get("aIsToB", "")
                else:
                    other, rel_label = pa.get("display", "") or pb.get("display", ""), ""
                if other:
                    vals["next_of_kin"] = f"{other} ({rel_label})" if rel_label else other
                    break
        except Exception:
            pass
    attrs = []
    for k, v in vals.items():
        if v is None or v == "": continue
        attrs.append({"attribute": ATTR[k], "value": str(v)})
    if not any(a["attribute"] == ATTR["openmrs_id"] for a in attrs):
        attrs.insert(0, {"attribute": ATTR["openmrs_id"], "value": openmrs_id})
    return pid, attrs, openmrs_id

def build_events_for_patient(patient, existing_map=None, existing_event_map=None):
    existing_map = existing_map or {}; existing_event_map = existing_event_map or {}
    pid, attrs, openmrs_id = build_tracked_entity(patient)
    if openmrs_id in existing_map:
        tei_uid, enr_uid = existing_map[openmrs_id]
        print(f"  reuse existing TEI {tei_uid} / Enrollment {enr_uid} for OpenMRS ID {openmrs_id}")
    else:
        tei_uid = dhis2_uid_from_key(f"TrackedEntity:{pid}")
        enr_uid = dhis2_uid_from_key(f"Enrollment:{pid}:{DHIS2_PROGRAM_UID}")
    def _ev(stage, occurred, dvs, uid_key=None, status="COMPLETED"):
        ev_uid = dhis2_uid_from_key(uid_key) if uid_key else None
        enr_for_event = existing_event_map.get(ev_uid, enr_uid) if ev_uid else enr_uid
        return event(stage, occurred, dvs, uid_key=uid_key, status=status, enrollment=enr_for_event)
    events = []
    for enc in fetch_resource("Encounter", pid):
        dvs = []; enc_type_display = ""
        if enc.get("type"):
            codings = enc["type"][0].get("coding") or [{}]
            enc_type_display = codings[0].get("display", "") if codings else ""
        add_dvs(dvs, [(DE["enc_status"], clean_option(enc.get("status"), VALID_ENC_STATUS, "enc_status")),
                      (DE["enc_class"], clean_option((enc.get("class") or {}).get("code"), VALID_ENC_CLASS, "enc_class")),
                      (DE["obs_display"], enc_type_display)])
        e = _ev(STAGE_ENCOUNTER, (enc.get("period") or {}).get("start"), dvs, uid_key=f"Encounter:{enc.get('id')}")
        if e: events.append(e)
    for c in fetch_resource("Condition", pid):
        ciel, disp = first_coding_text(c.get("code")); dvs = []
        add_dvs(dvs, [(DE["cond_code"], ciel), (DE["cond_display"], disp),
                      (DE["cond_status"], clean_option(code_from_codeable(c.get("clinicalStatus")), VALID_COND_STATUS, "cond_status")),
                      (DE["cond_onset"], (c.get("onsetDateTime") or "")[:10]),
                      (DE["cond_recorded"], (c.get("recordedDate") or "")[:10])])
        e = _ev(STAGE_CONDITION, c.get("onsetDateTime") or c.get("recordedDate"), dvs, uid_key=f"Condition:{c.get('id')}")
        if e: events.append(e)
    for a in fetch_resource("AllergyIntolerance", pid):
        ciel, disp = first_coding_text(a.get("code")); manifests, severities = [], []
        for r in a.get("reaction", []) or []:
            for m in r.get("manifestation", []) or []:
                _, md = first_coding_text(m)
                if md: manifests.append(md)
            if r.get("severity"): severities.append(r["severity"])
        dvs = []
        add_dvs(dvs, [(DE["allergy_code"], ciel), (DE["allergy_display"], disp),
                      (DE["allergy_clinical"], clean_option(code_from_codeable(a.get("clinicalStatus")), VALID_ALLERGY_CLINICAL, "allergy_clinical")),
                      (DE["allergy_verif"], clean_option(code_from_codeable(a.get("verificationStatus")), VALID_ALLERGY_VERIF, "allergy_verif")),
                      (DE["allergy_type"], clean_option(allergy_type_value(a), VALID_ALLERGY_TYPE, "allergy_type")),
                      (DE["allergy_crit"], clean_option(a.get("criticality"), VALID_ALLERGY_CRIT, "allergy_crit")),
                      (DE["allergy_sev"], clean_option(severities[0] if severities else "", VALID_ALLERGY_SEV, "allergy_sev")),
                      (DE["allergy_manifest"], "; ".join(manifests)),
                      (DE["allergy_note"], "; ".join(n.get("text", "") for n in a.get("note", []) or []))])
        e = _ev(STAGE_ALLERGY, a.get("recordedDate"), dvs, uid_key=f"AllergyIntolerance:{a.get('id')}")
        if e: events.append(e)
    for s in fetch_resource("ServiceRequest", pid):
        ciel, disp = first_coding_text(s.get("code"))
        order_no = next((i.get("value", "") for i in s.get("identifier", []) or [] if i.get("value")), "")
        dvs = []
        add_dvs(dvs, [(DE["sr_code"], ciel), (DE["sr_display"], disp),
                      (DE["sr_status"], clean_option(s.get("status"), VALID_SR_STATUS, "sr_status")), (DE["sr_order"], order_no),
                      (DE["sr_instr"], s.get("patientInstruction"))])
        occ = (s.get("occurrencePeriod") or {}).get("start") or s.get("occurrenceDateTime") or ""
        e = _ev(STAGE_SERVICE, occ, dvs, uid_key=f"ServiceRequest:{s.get('id')}")
        if e: events.append(e)
    for m in fetch_resource("MedicationRequest", pid):
        med_name = ""; ref = (m.get("medicationReference") or {}).get("reference", "")
        if ref.startswith("Medication/"):
            try:
                med = get_json(f"{OPENMRS_BASE}/{ref}", OPENMRS_AUTH, FHIR_H)
                _, med_name = first_coding_text(med.get("code"))
            except Exception as ex: print(f"  warn: could not resolve {ref}: {ex}")
        if not med_name: med_name = (m.get("medicationReference") or {}).get("display", "") or (m.get("medicationCodeableConcept") or {}).get("text", "")
        dosage, freq, route, duration = "", "", "", ""
        for d in m.get("dosageInstruction", []) or []:
            dosage = d.get("text", "") or dosage
            timing = d.get("timing", {}) or {}
            if timing.get("code"):
                fc, fd = first_coding_text(timing.get("code"))
                freq = clean_option(option_code(fc, fd, FREQ_DISPLAY_TO_CODE), VALID_MED_FREQ, "med_freq")
            if d.get("route"):
                rc, rd = first_coding_text(d.get("route"))
                route = clean_option(option_code(rc, rd, ROUTE_DISPLAY_TO_CODE), VALID_MED_ROUTE, "med_route")
            rep = timing.get("repeat", {}) or {}
            if rep.get("duration"):
                dur, unit = rep["duration"], rep.get("durationUnit", "")
                duration = str(int(dur * 30)) if unit == "mo" else str(int(dur * 7)) if unit == "wk" else str(int(dur)) if unit == "d" else str(dur)
            for dr in d.get("doseAndRate", []) or []:
                q = dr.get("doseQuantity") or {}
                if q.get("value") is not None: dosage = f"{q.get('value')} {q.get('unit', '')}".strip()
        disp_req = m.get("dispenseRequest") or {}; qty = disp_req.get("quantity") or {}
        qty_s = f"{qty.get('value')} {qty.get('unit', '')}".strip() if qty.get("value") is not None else ""
        order_no = next((i.get("value", "") for i in m.get("identifier", []) or [] if i.get("value")), "")
        dvs = []
        add_dvs(dvs, [(DE["med_name"], med_name), (DE["med_dosage"], dosage),
                      (DE["med_freq"], freq), (DE["med_duration"], duration),
                      (DE["med_route"], route), (DE["med_qty"], qty_s),
                      (DE["med_refills"], disp_req.get("numberOfRepeatsAllowed")),
                      (DE["med_status"], clean_option(m.get("status"), VALID_MED_STATUS, "med_status")), (DE["med_order"], order_no),
                      (DE["med_instr"], (m.get("dosageInstruction") or [{}])[0].get("text", ""))])
        e = _ev(STAGE_MED, m.get("authoredOn"), dvs, uid_key=f"MedicationRequest:{m.get('id')}")
        if e: events.append(e)
    for im in fetch_resource("Immunization", pid):
        _, disp = first_coding_text(im.get("vaccineCode")); dvs = []
        add_dvs(dvs, [(DE["obs_display"], disp), (DE["obs_value"], f"lot={im.get('lotNumber', '')} exp={im.get('expirationDate', '')}")])
        e = _ev(STAGE_IMMUN, im.get("occurrenceDateTime"), dvs, uid_key=f"Immunization:{im.get('id')}")
        if e: events.append(e)
    obs_by_enc = {}
    for o in fetch_resource("Observation", pid):
        if o.get("status") == "entered-in-error": continue
        enc_ref = (o.get("encounter") or {}).get("reference", "no-encounter")
        obs_by_enc.setdefault(enc_ref, []).append(o)
    for enc_ref, obs_list in obs_by_enc.items():
        vital_dvs, occurred = [], None; enc_id = enc_ref.split("/")[-1] if "/" in enc_ref else enc_ref
        for o in obs_list:
            occurred = occurred or o.get("effectiveDateTime") or o.get("issued")
            ciel, disp = first_coding_text(o.get("code")); vq = o.get("valueQuantity") or {}
            val = vq.get("value")
            if val is None: val = o.get("valueString") or o.get("valueCodeableConcept", {}).get("text", "") or ""
            key = VITAL_CIEL.get(ciel)
            if key and isinstance(val, (int, float)):
                d = dv(VITAL_DE[key], val)
                if d: vital_dvs.append(d)
            else:
                gdvs = []
                add_dvs(gdvs, [(DE["obs_code"], ciel), (DE["obs_display"], disp), (DE["obs_value"], val)])
                e = _ev(STAGE_OTHER_OBS, o.get("effectiveDateTime") or o.get("issued"), gdvs, uid_key=f"Observation:{o.get('id')}")
                if e: events.append(e)
        if vital_dvs:
            e = _ev(STAGE_VITALS, occurred, vital_dvs, uid_key=f"Vitals:{enc_id}:{pid}")
            if e: events.append(e)
    enrolled = events[0]["occurredAt"] if events else date.today().isoformat()
    te = {"trackedEntity": tei_uid, "trackedEntityType": DHIS2_TEI_TYPE, "orgUnit": DHIS2_ORG_UNIT_UID,
          "attributes": attrs,
          "enrollments": [{"enrollment": enr_uid, "program": DHIS2_PROGRAM_UID, "orgUnit": DHIS2_ORG_UNIT_UID,
                           "enrolledAt": enrolled, "occurredAt": enrolled, "status": "ACTIVE", "events": events}]}
    return te, len(events), openmrs_id

def post_to_dhis2(tes):
    payload = {"trackedEntities": tes}
    for attempt in range(3):
        try:
            r = requests.post(f"{DHIS2_BASE}/tracker", json=payload, auth=DHIS2_AUTH, headers=DHIS2_H,
                              params={"importStrategy": "CREATE_AND_UPDATE", "async": "false"}, timeout=120)
            print("  DHIS2 status:", r.status_code); print(" ", r.text[:2000]); return r.status_code < 400
        except Exception as e:
            print(f"  DHIS2 POST retry {attempt+1}/3: {e}")
            if attempt < 2: time.sleep(3 * (attempt + 1))
    return False

def sync_once(args, state):
    since = state.get("lastSync") if args.since == "last" else args.since
    if args.force: since = None
    patients = fetch_patients(limit=args.limit, only_patient=args.patient, since=since, exclude=args.exclude)
    print(f"Found {len(patients)} patient(s) | since={since or 'ALL'} | exclude={args.exclude or []} | OpenMRS={OPENMRS_BASE} | DHIS2={DHIS2_BASE}")
    existing_map = {}; existing_event_map = {}
    if not args.dry_run:
        existing_map = fetch_existing_tei_map(); existing_event_map = fetch_existing_event_map()
    run_start = datetime.now(timezone.utc).isoformat()
    total_events, sent, failed_batches = 0, 0, 0; seen_openmrs_ids = set()
    for i in range(0, len(patients), args.batch_size):
        batch = patients[i:i + args.batch_size]; tes = []
        for p in batch:
            name = ""
            if p.get("name"): name = " ".join((p["name"][0].get("given") or []) + [p["name"][0].get("family", "")])
            try: te, n, openmrs_id = build_events_for_patient(p, existing_map, existing_event_map)
            except Exception as ex: print(f"  SKIP {p.get('id')} {name}: {ex}"); continue
            if openmrs_id in seen_openmrs_ids: print(f"  SKIP {p.get('id')} {name}: duplicate OpenMRS ID {openmrs_id} already in this run"); continue
            seen_openmrs_ids.add(openmrs_id)
            if n == 0: print(f"  SKIP {p.get('id')} {name}: 0 events - nothing to sync"); continue
            print(f"  {p.get('id')} {name} -> {n} events"); tes.append(te); total_events += n
        if not tes: continue
        if args.dry_run:
            OUT_DIR.mkdir(parents=True, exist_ok=True)
            out = OUT_DIR / f"dhis2_tracker_payload_batch_{i // args.batch_size + 1}.json"
            out.write_text(json.dumps({"trackedEntities": tes}, indent=2)); print(f"  DRY-RUN wrote {out}")
        else:
            if post_to_dhis2(tes):
                sent += len(tes)
                for p in batch: state["synced"][p.get("id")] = run_start
                save_state(state)
            else: failed_batches += 1; print(f"  Batch {i // args.batch_size + 1} FAILED - checkpoint NOT advanced.")
    if not args.dry_run:
        if failed_batches == 0:
            state["lastSync"] = run_start; save_state(state)
            print(f"Done: sent {sent} trackedEntities, {total_events} events. Watermark={run_start}")
        else:
            save_state(state); print(f"Done with {failed_batches} FAILED batch(es)"); sys.exit(1)
    else: print(f"DRY-RUN done: {total_events} events. Nothing sent.")

def main():
    ap = argparse.ArgumentParser(); g = ap.add_mutually_exclusive_group()
    g.add_argument("--all", action="store_true"); g.add_argument("--since", default=None)
    g.add_argument("--patient", default=None)
    ap.add_argument("--limit", type=int, default=None); ap.add_argument("--batch-size", type=int, default=10)
    ap.add_argument("--dry-run", action="store_true"); ap.add_argument("--live", action="store_true")
    ap.add_argument("--force", action="store_true"); ap.add_argument("--exclude", nargs="*", default=[])
    ap.add_argument("--watch", action="store_true"); ap.add_argument("--interval", type=int, default=60)
    args = ap.parse_args()
    if not args.dry_run and not args.live: args.dry_run = True
    if not (args.all or args.since or args.patient): args.all = True
    state = load_state()
    if args.watch:
        print(f"Watching OpenMRS every {args.interval}s (Ctrl+C to stop)...")
        while True:
            try: args.since = "last"; sync_once(args, state)
            except KeyboardInterrupt: print("\nStopped."); break
            except Exception as ex: print(f"Watch error: {ex}")
            time.sleep(args.interval)
    else: sync_once(args, state)
if __name__ == "__main__": main()
