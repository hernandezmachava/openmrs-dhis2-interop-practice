#!/usr/bin/env python3
"""OpenMRS FHIR -> DHIS2 ADX aggregate.
Usage:
  python3 integration/openmrs_to_adx.py --period 202611
  python3 integration/openmrs_to_adx.py --period 202611 --live

ADX = Aggregate Data Exchange (IHE QRPH).
No patient identifiers are sent. Only:
  orgUnit + period + dataSet + dataElement = aggregated value

Correct endpoint:
  POST {DHIS2_BASE}/dataValueSets?dataElementIdScheme=UID&orgUnitIdScheme=UID&dataSetIdScheme=UID
  Content-Type: application/adx+xml
Do NOT use ?format=adx - that forces DXF2 parser and gives 409.
"""
import argparse, os, sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse, urljoin
import requests
from requests.auth import HTTPBasicAuth

OPENMRS_BASE = os.environ.get("OPENMRS_BASE", "http://localhost:8088/openmrs/ws/fhir2/R4").rstrip("/")
DHIS2_BASE = os.environ.get("DHIS2_BASE", "").rstrip("/")
AUTH_OMRS = HTTPBasicAuth(os.environ.get("OPENMRS_USERNAME", "admin"), os.environ.get("OPENMRS_PASSWORD", "Admin123"))
AUTH_DHIS2 = HTTPBasicAuth(os.environ.get("DHIS2_USERNAME", "admin"), os.environ.get("DHIS2_PASSWORD", "district"))

ORG_UNIT = "DiszpKrYNg8"  # EXISTING Ngelehun CHC - never create/update it
DATASET = "nejMHRvgNJC"   # MH - ADX Aggregate Monthly

DE = {
    "weighed": "dzTyh1O6WrW",
    "started_tb": "Q4Xl1W37XOA",
    "on_tb": "n8qpzdStVcF",
    "allergy": "HlgzJ96pcdk",
    "observations": "vu3OXIXyyzq",
}

def _normalize(url):
    if not url:
        return url
    base = urlparse(OPENMRS_BASE)
    nxt = urlparse(url)
    if not nxt.netloc:
        return urljoin(OPENMRS_BASE + "/", url.lstrip("/"))
    path = nxt.path
    if nxt.query:
        path += "?" + nxt.query
    return f"{base.scheme}://{base.netloc}{path}"

def fetch_all(resource, params_list):
    print(f"  Fetching {resource} {params_list} ...", flush=True)
    out, url, p = [], f"{OPENMRS_BASE}/{resource}", params_list
    seen = set()
    pages = 0
    while url and pages < 100:
        pages += 1
        url = _normalize(url)
        if url in seen:
            print(f"  warn: pagination loop at {url}")
            break
        seen.add(url)
        r = requests.get(url, auth=AUTH_OMRS, headers={"Accept": "application/fhir+json"}, params=p, timeout=30)
        r.raise_for_status()
        b = r.json()
        p = None
        for e in b.get("entry", []):
            if e.get("resource"):
                out.append(e["resource"])
        nxt = next((l["url"] for l in b.get("link", []) if l.get("relation") == "next"), None)
        url = nxt
    print(f"  -> {len(out)} {resource} (pages={pages})", flush=True)
    return out

def distinct_patients(resources):
    s = set()
    for r in resources:
        ref = (r.get("subject") or {}).get("reference", "") or (r.get("patient") or {}).get("reference", "")
        if ref:
            s.add(ref)
    return len(s)

def in_period(date_str, start, end):
    if not date_str:
        return False
    d = str(date_str)[:10]
    return start <= d < end

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--period", default="202611")
    ap.add_argument("--live", action="store_true")
    a = ap.parse_args()

    if len(a.period) != 6 or not a.period.isdigit():
        print("ERROR: --period must be YYYYMM, e.g. 202611")
        sys.exit(2)

    year, month = a.period[:4], a.period[4:6]
    start = f"{year}-{month}-01"
    y, m = int(year), int(month)
    m2 = m + 1
    if m2 > 12:
        y, m2 = y + 1, 1
    end = f"{y:04d}-{m2:02d}-01"
    adx_period = f"{start}/P1M"
    exported = datetime.now(timezone.utc).isoformat()

    print(f"Period {a.period} (ADX: {adx_period}) {start} to {end} OrgUnit {ORG_UNIT}")
    print(f"OpenMRS={OPENMRS_BASE} DHIS2={DHIS2_BASE}", flush=True)

    obs = fetch_all("Observation", [("_count", 100), ("date", f"ge{start}"), ("date", f"lt{end}")])
    weighed = fetch_all("Observation", [("code", "https://cielterminology.org|5089"), ("_count", 100), ("date", f"ge{start}"), ("date", f"lt{end}")])

    meds_all = fetch_all("MedicationRequest", [("_count", 100)])
    meds = [m for m in meds_all if in_period(m.get("authoredOn"), start, end)]
    print(f"  -> {len(meds)} MedicationRequest in period (from {len(meds_all)} total)")

    allergy_all = fetch_all("AllergyIntolerance", [("_count", 100)])
    allergy = [x for x in allergy_all if in_period(x.get("recordedDate"), start, end)]
    print(f"  -> {len(allergy)} AllergyIntolerance in period (from {len(allergy_all)} total)")

    counts = {
        "weighed": distinct_patients(weighed),
        "started_tb": distinct_patients(meds),
        "on_tb": distinct_patients(meds),
        "allergy": distinct_patients(allergy),
        "observations": len(obs),
    }
    for k, v in counts.items():
        print(f"  {k}: {v}")

    dvs = "".join(f'    <dataValue dataElement="{uid}" value="{counts[k]}"/>\n' for k, uid in DE.items())
    adx = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<adx xmlns="urn:ihe:qrph:adx:2015" exported="{exported}">\n'
        f'  <group orgUnit="{ORG_UNIT}" period="{adx_period}" dataSet="{DATASET}" completeDate="{start}">\n'
        f'{dvs}'
        '  </group>\n'
        '</adx>\n'
    )
    print("\n--- ADX ---")
    print(adx)
    out_path = Path(f"integration/output/adx_{a.period}.xml")
    if not a.live:
        print(f"DRY-RUN - add --live to POST. Would save to {out_path}")
        return
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(adx, encoding="utf-8")
    if not DHIS2_BASE:
        print("ERROR: DHIS2_BASE not set")
        sys.exit(2)
    r = requests.post(
        f"{DHIS2_BASE}/dataValueSets?dataElementIdScheme=UID&orgUnitIdScheme=UID&dataSetIdScheme=UID",
        data=adx.encode("utf-8"),
        auth=AUTH_DHIS2,
        headers={"Content-Type": "application/adx+xml"},
        timeout=60,
    )
    print(f"POST ADX -> {r.status_code}")
    print(r.text[:3000])
    if r.status_code >= 400:
        if "E7641" in r.text:
            print("\nFIX: DataSet openFuturePeriods is too low. Re-COMMIT adx_metadata.json with openFuturePeriods=12, then re-run this script.")
        print(f"\nFallback file: {out_path}")

if __name__ == "__main__":
    main()
