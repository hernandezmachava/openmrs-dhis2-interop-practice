#!/usr/bin/env python3
"""HL7v2 -> FHIR R4 transform + POST to OpenMRS.

Usage:
  python3 integration/hl7_to_fhir.py integration/hl7/01_adt_a04_new_patient.hl7
  python3 integration/hl7_to_fhir.py integration/hl7/01_adt_a04_new_patient.hl7 --live
  python3 integration/hl7_to_fhir.py integration/hl7/02_adt_a08_update_joao.hl7 --live
  python3 integration/hl7_to_fhir.py integration/hl7/03_oru_weight_joao.hl7 --live
"""
import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import requests
from requests.auth import HTTPBasicAuth

OPENMRS_URL = os.environ.get("OPENMRS_URL", "http://localhost:8088/openmrs")
OPENMRS_BASE = os.environ.get("OPENMRS_BASE", f"{OPENMRS_URL}/ws/fhir2/R4")
OPENMRS_REST = os.environ.get("OPENMRS_REST", f"{OPENMRS_URL}/ws/rest/v1")
AUTH = HTTPBasicAuth(
    os.environ.get("OPENMRS_USERNAME", "admin"),
    os.environ.get("OPENMRS_PASSWORD", "Admin123"),
)
FHIR_H = {"Content-Type": "application/fhir+json", "Accept": "application/fhir+json"}

def parse_hl7(raw):
    segs = {}
    for line in raw.replace("\r", "\n").split("\n"):
        line = line.strip()
        if not line:
            continue
        parts = line.split("|")
        segs.setdefault(parts[0], []).append(parts)
    return segs

def comp(field, idx):
    if not field:
        return ""
    c = field.split("^")
    return c[idx] if idx < len(c) else ""

def hl7_datetime_to_iso(raw):
    """20261124122000 -> 2026-11-24T12:20:00+00:00, fallback = now."""
    raw = (raw or "").strip()
    try:
        if len(raw) >= 14:
            dt = datetime.strptime(raw[:14], "%Y%m%d%H%M%S")
            return dt.replace(tzinfo=timezone.utc).isoformat()
        if len(raw) == 8:
            dt = datetime.strptime(raw, "%Y%m%d")
            return dt.replace(tzinfo=timezone.utc).isoformat()
    except Exception:
        pass
    return datetime.now(timezone.utc).isoformat()

def pid_fields(segs):
    pid = segs["PID"][0]
    ident_value = comp(pid[3] if len(pid) > 3 else "", 0)
    ident_type = comp(pid[3] if len(pid) > 3 else "", 3) or "ID Card"
    family = comp(pid[5] if len(pid) > 5 else "", 0)
    given = comp(pid[5] if len(pid) > 5 else "", 1)
    middle = comp(pid[5] if len(pid) > 5 else "", 2)
    dob_raw = pid[7] if len(pid) > 7 else ""
    dob = f"{dob_raw[0:4]}-{dob_raw[4:6]}-{dob_raw[6:8]}" if len(dob_raw) == 8 else ""
    gender_raw = (pid[8] if len(pid) > 8 else "").strip().upper()
    gender = {"M": "male", "F": "female"}.get(gender_raw, "unknown")
    addr_raw = pid[11] if len(pid) > 11 else ""
    address = {
        "line": [comp(addr_raw, 0)] if comp(addr_raw, 0) else [],
        "city": comp(addr_raw, 2),
        "state": comp(addr_raw, 3),
        "country": comp(addr_raw, 4),
    }
    phone = pid[13] if len(pid) > 13 else ""
    return {
        "ident_value": ident_value,
        "ident_type": ident_type,
        "family": family,
        "given": given,
        "middle": middle,
        "dob": dob,
        "gender": gender,
        "address": address,
        "phone": phone,
    }

def build_patient(segs):
    p = pid_fields(segs)
    fhir = {
        "resourceType": "Patient",
        "identifier": [
            {"use": "usual", "type": {"text": p["ident_type"]}, "value": p["ident_value"]}
        ],
        "name": [
            {"family": p["family"], "given": [x for x in [p["given"], p["middle"]] if x]}
        ],
        "gender": p["gender"],
        "birthDate": p["dob"],
        "address": [p["address"]],
    }
    if p["phone"]:
        fhir["telecom"] = [{"system": "phone", "value": p["phone"]}]
    return fhir, p

def build_observation(segs, patient_uuid):
    """FIXED: now always sends effectiveDateTime."""
    p = pid_fields(segs)
    msh = segs["MSH"][0]
    # MSH-7 = msh[6], OBR-7 = obr[7] if present
    obs_time = ""
    if "OBR" in segs and len(segs["OBR"][0]) > 7 and segs["OBR"][0][7]:
        obs_time = hl7_datetime_to_iso(segs["OBR"][0][7])
    elif len(msh) > 6 and msh[6]:
        obs_time = hl7_datetime_to_iso(msh[6])
    else:
        obs_time = datetime.now(timezone.utc).isoformat()

    obx = segs["OBX"][0]
    code = comp(obx[3], 0)
    display = comp(obx[3], 1)
    value = float(obx[5])
    unit = obx[6] if len(obx) > 6 else ""

    fhir = {
        "resourceType": "Observation",
        "status": "final",
        "category": [
            {
                "coding": [
                    {
                        "system": "http://terminology.hl7.org/CodeSystem/observation-category",
                        "code": "vital-signs",
                    }
                ]
            }
        ],
        "code": {
            "coding": [
                {"system": "https://cielterminology.org", "code": code, "display": display}
            ],
            "text": display,
        },
        "subject": {"reference": f"Patient/{patient_uuid}"},
        "effectiveDateTime": obs_time,
        "valueQuantity": {
            "value": value,
            "unit": unit,
            "system": "http://unitsofmeasure.org",
            "code": unit,
        },
    }
    return fhir, p

def find_patient_by_identifier(ident):
    r = requests.get(
        f"{OPENMRS_REST}/patient", params={"q": ident, "v": "full"}, auth=AUTH, timeout=30
    )
    r.raise_for_status()
    res = r.json().get("results", [])
    return res[0]["uuid"] if res else None

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("file")
    ap.add_argument("--live", action="store_true")
    args = ap.parse_args()

    raw = Path(args.file).read_text()
    segs = parse_hl7(raw)
    msh = segs["MSH"][0]
    msh9 = msh[8]
    msh10 = msh[9]
    print(f"MSH-9: {msh9}  MSH-10: {msh10}")

    if msh9.startswith("ADT"):
        fhir, p = build_patient(segs)
        print(json.dumps(fhir, indent=2))
        if not args.live:
            print("\nDRY-RUN - add --live to POST")
            return
        if "A08" in msh9:
            existing = find_patient_by_identifier(p["ident_value"])
            if not existing:
                print(f"ERROR: no patient with ID {p['ident_value']}")
                sys.exit(1)
            cur = requests.get(f"{OPENMRS_BASE}/Patient/{existing}", auth=AUTH, timeout=30).json()
            cur["name"] = fhir["name"]
            cur["gender"] = fhir["gender"]
            cur["birthDate"] = fhir["birthDate"]
            cur["address"] = fhir["address"]
            if "telecom" in fhir:
                cur["telecom"] = fhir["telecom"]
            r = requests.put(f"{OPENMRS_BASE}/Patient/{existing}", json=cur, auth=AUTH, headers=FHIR_H, timeout=30)
            print(f"PUT {OPENMRS_BASE}/Patient/{existing} -> {r.status_code}")
        else:
            r = requests.post(f"{OPENMRS_BASE}/Patient", json=fhir, auth=AUTH, headers=FHIR_H, timeout=30)
            print(f"POST {OPENMRS_BASE}/Patient -> {r.status_code}")
        print(r.text[:2000])

    elif msh9.startswith("ORU"):
        p = pid_fields(segs)
        patient_uuid = find_patient_by_identifier(p["ident_value"])
        if not patient_uuid:
            print(f"ERROR: no patient with ID {p['ident_value']}")
            sys.exit(1)
        fhir, _ = build_observation(segs, patient_uuid)
        print(json.dumps(fhir, indent=2))
        if not args.live:
            print("\nDRY-RUN - add --live to POST")
            return
        r = requests.post(f"{OPENMRS_BASE}/Observation", json=fhir, auth=AUTH, headers=FHIR_H, timeout=30)
        print(f"POST {OPENMRS_BASE}/Observation -> {r.status_code}")
        print(r.text[:2000])
    else:
        print(f"Unsupported MSH-9 {msh9}")
        sys.exit(2)

if __name__ == "__main__":
    main()
