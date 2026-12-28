"""Import contacts from data/contacts.csv into data/contacts.json for EchoDriver.

Supports standard CSVs (name, phone) as well as Google Contacts CSV exports
(First Name / Last Name, Phone 1 - Value). Normalizes Indian phone numbers to
`91XXXXXXXXXX` format and stores lowercase keys.

Usage:
    python import_contacts.py
"""

import csv
import json
from pathlib import Path
import re

BASE_DIR = Path(__file__).resolve().parent
CSV_PATH = BASE_DIR / "data" / "contacts.csv"
JSON_PATH = BASE_DIR / "data" / "contacts.json"


def normalize_phone(raw: str) -> str | None:
    """Normalize Indian/international phone numbers to digits-only format (91XXXXXXXXXX)."""
    if not raw:
        return None
    # Google Contacts sometimes stores multiple numbers separated by " ::: "
    first_num = raw.split(":::")[0].strip()
    digits = re.sub(r"\D+", "", first_num)
    if not digits:
        return None

    # Remove leading trunk '0' on 11-digit Indian numbers (09876543210 -> 9876543210)
    if len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]

    # 10-digit Indian mobile number -> prepend 91
    if len(digits) == 10:
        return f"91{digits}"

    # Already has country code 91 + 10 digits
    if len(digits) == 12 and digits.startswith("91"):
        return digits

    # Keep other valid international numbers (11-15 digits)
    if 11 <= len(digits) <= 15:
        return digits

    return None


def _pick_name(row: dict[str, str]) -> str:
    lower_row = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}
    for key in ("name", "full name", "fullname", "display name", "contact"):
        if lower_row.get(key):
            return lower_row[key]

    parts = [
        lower_row.get("first name", ""),
        lower_row.get("middle name", ""),
        lower_row.get("last name", ""),
    ]
    combined = " ".join(p for p in parts if p).strip()
    return combined


def _pick_phone(row: dict[str, str]) -> str:
    lower_row = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}
    for key in (
        "phone",
        "phone number",
        "mobile",
        "number",
        "whatsapp",
        "phone 1 - value",
        "phone 2 - value",
    ):
        if lower_row.get(key):
            return lower_row[key]

    # Fallback: first column containing "phone" or "mobile"
    for k, v in lower_row.items():
        if ("phone" in k or "mobile" in k) and v:
            return v
    return ""


def import_contacts(csv_path: Path = CSV_PATH, json_path: Path = JSON_PATH) -> None:
    if not csv_path.exists():
        print(f"[INFO] {csv_path} not found. Place your exported contacts.csv there and re-run.")
        return

    existing: dict[str, str] = {}
    if json_path.exists():
        try:
            loaded = json.loads(json_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing = {str(k).strip().lower(): str(v).strip() for k, v in loaded.items()}
        except Exception:
            pass

    imported = 0
    skipped = 0

    with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            name = _pick_name(row).lower()
            phone = normalize_phone(_pick_phone(row))
            if not name or not phone:
                skipped += 1
                continue
            existing[name] = phone
            imported += 1

    json_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = json_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(existing, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(json_path)

    print(f"[DONE] Imported/updated {imported} contact(s) into {json_path} (skipped {skipped}).")
    print(f"[TOTAL] {len(existing)} contact(s) saved.")


if __name__ == "__main__":
    import_contacts()
