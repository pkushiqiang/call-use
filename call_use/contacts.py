"""CSV-backed contact list for the operator console.

The file is plain CSV with a ``name,phone,notes,id`` header so it can be edited
by hand. Rows with a missing ``id`` get a stable ``row-<n>`` id when read and a
random id the next time the file is written. Rows whose phone number fails
validation are skipped (and logged) so one bad hand edit doesn't break the list.
"""

from __future__ import annotations

import csv
import logging
import os
import secrets
import tempfile
import threading
from pathlib import Path

from pydantic import BaseModel

from call_use.phone import validate_phone_number

logger = logging.getLogger(__name__)

FIELDS = ("name", "phone", "notes", "id")
MAX_CONTACTS = 1000

# Cells starting with these are treated as formulas by spreadsheet apps.
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


class Contact(BaseModel):
    id: str
    name: str
    phone: str
    notes: str = ""


class ContactListFull(Exception):
    """Raised when adding would exceed MAX_CONTACTS."""


def default_contacts_path() -> Path:
    """``CALL_USE_CONTACTS_FILE`` if set, else ``~/.call-use/contacts.csv``."""
    env = os.environ.get("CALL_USE_CONTACTS_FILE", "").strip()
    return Path(env).expanduser() if env else Path.home() / ".call-use" / "contacts.csv"


def _escape_cell(value: str) -> str:
    """Neutralise spreadsheet formula injection in free-text cells."""
    return "'" + value if value.startswith(_FORMULA_PREFIXES) else value


def _unescape_cell(value: str) -> str:
    if value.startswith("'") and value[1:].startswith(_FORMULA_PREFIXES):
        return value[1:]
    return value


class ContactStore:
    """Thread-safe read/modify/write access to the contacts CSV."""

    def __init__(self, path: Path | None = None):
        self.path = path or default_contacts_path()
        self._lock = threading.Lock()

    def list_all(self) -> list[Contact]:
        with self._lock:
            return self._read()

    def add(self, name: str, phone: str, notes: str = "") -> Contact:
        """Validate and append a contact. Raises ValueError or ContactListFull."""
        name = name.strip()
        notes = notes.strip()
        if not name:
            raise ValueError("Name is required")
        phone = validate_phone_number(phone.strip())
        with self._lock:
            contacts = self._read()
            if len(contacts) >= MAX_CONTACTS:
                raise ContactListFull(f"Contact list is limited to {MAX_CONTACTS} entries")
            contact = Contact(id=secrets.token_hex(4), name=name, phone=phone, notes=notes)
            contacts.append(contact)
            self._write(contacts)
            return contact

    def delete(self, contact_id: str) -> bool:
        with self._lock:
            contacts = self._read()
            remaining = [c for c in contacts if c.id != contact_id]
            if len(remaining) == len(contacts):
                return False
            self._write(remaining)
            return True

    # ---- file I/O (caller holds the lock) ----

    def _read(self) -> list[Contact]:
        if not self.path.exists():
            return []
        contacts: list[Contact] = []
        with self.path.open(newline="", encoding="utf-8") as f:
            for n, row in enumerate(csv.DictReader(f), start=1):
                name = _unescape_cell((row.get("name") or "").strip())
                raw_phone = (row.get("phone") or "").strip()
                try:
                    phone = validate_phone_number(raw_phone)
                except ValueError:
                    logger.warning("Skipping contacts row %d: invalid phone number", n)
                    continue
                if not name:
                    logger.warning("Skipping contacts row %d: missing name", n)
                    continue
                contacts.append(
                    Contact(
                        id=(row.get("id") or "").strip() or f"row-{n}",
                        name=name,
                        phone=phone,
                        notes=_unescape_cell((row.get("notes") or "").strip()),
                    )
                )
        return contacts

    def _write(self, contacts: list[Contact]) -> None:
        """Atomically replace the CSV, owner-only permissions."""
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".contacts-", suffix=".tmp")
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", newline="", encoding="utf-8") as f:
                writer = csv.DictWriter(f, fieldnames=FIELDS)
                writer.writeheader()
                for c in contacts:
                    cid = secrets.token_hex(4) if c.id.startswith("row-") else c.id
                    writer.writerow(
                        {
                            "name": _escape_cell(c.name),
                            "phone": c.phone,
                            "notes": _escape_cell(c.notes),
                            "id": cid,
                        }
                    )
            os.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
