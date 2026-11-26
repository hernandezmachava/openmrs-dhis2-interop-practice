#!/usr/bin/env python3
"""Queue an HL7 v2 message in OpenMRS hl7_in_queue. For UI practice only.
In OpenMRS 3.x nothing consumes this queue - use hl7_to_fhir.py for real creation.
Usage: python3 integration/hl7_practice.py integration/hl7/01_adt_a04_new_patient.hl7
"""
import subprocess
import sys
import uuid
from pathlib import Path

DB_CONTAINER = "openmrs-distro-referenceapplication-db-1"
DB_USER = "openmrs"
DB_PASS = "openmrs"
DB_NAME = "openmrs"
HL7_SOURCE_ID = 1
MESSAGE_STATE_QUEUED = 0

def extract_control_id(hl7_text):
    for line in hl7_text.replace("\r", "\n").split("\n"):
        if line.startswith("MSH"):
            parts = line.split("|")
            if len(parts) > 9 and parts[9].strip():
                return parts[9].strip()
    raise SystemExit("ERROR: could not find MSH-10")

def sql_escape(v):
    return v.replace("\\", "\\\\").replace("'", "\\'").replace("\r", "\\r")

def main():
    if len(sys.argv) != 2:
        print("Usage: python3 integration/hl7_practice.py <file.hl7>")
        sys.exit(2)
    hl7_file = Path(sys.argv[1])
    if not hl7_file.exists():
        print(f"ERROR: file not found: {hl7_file}")
        sys.exit(2)
    raw = hl7_file.read_text(encoding="utf-8")
    lines = [l.strip() for l in raw.replace("\r", "\n").split("\n") if l.strip()]
    if not lines or not lines[0].startswith("MSH"):
        print("ERROR: file must start with MSH")
        sys.exit(2)
    hl7_cr = "\r".join(lines) + "\r"
    control_id = extract_control_id(hl7_cr)
    print(f"File: {hl7_file}")
    print(f"Message Control ID (MSH-10): {control_id}")
    msg_uuid = str(uuid.uuid4())
    sql = (
        "INSERT INTO hl7_in_queue "
        "(hl7_source, hl7_source_key, hl7_data, message_state, date_created, uuid) "
        f"VALUES ({HL7_SOURCE_ID}, '{sql_escape(control_id)}', '{sql_escape(hl7_cr)}', "
        f"{MESSAGE_STATE_QUEUED}, NOW(), '{msg_uuid}');"
    )
    cmd = ["docker", "exec", "-i", DB_CONTAINER, "mysql", f"-u{DB_USER}", f"-p{DB_PASS}", DB_NAME, "-e", sql]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        print("ERROR inserting:")
        print(result.stderr or result.stdout)
        sys.exit(1)
    print(f"Queued message: {control_id}")

if __name__ == "__main__":
    main()
