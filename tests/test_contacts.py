"""Tests for the CSV contact store and the /contacts endpoints."""

import csv
import logging
import os
import stat
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from call_use import contacts as contacts_mod
from call_use.contacts import (
    MAX_CONTACTS,
    ContactListFull,
    ContactStore,
    default_contacts_path,
)
from call_use.server import create_app

API_KEY = "contacts-test-key"
HEADERS = {"X-API-Key": API_KEY}


@pytest.fixture
def store(tmp_path):
    return ContactStore(tmp_path / "nested" / "contacts.csv")


@pytest.fixture
def client(store):
    return TestClient(create_app(api_key=API_KEY, contacts=store))


def _rows(path: Path) -> list[dict]:
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


# ---------------------------------------------------------------------------
# default path
# ---------------------------------------------------------------------------


def test_default_path_uses_home(monkeypatch):
    monkeypatch.delenv("CALL_USE_CONTACTS_FILE", raising=False)
    assert default_contacts_path() == Path.home() / ".call-use" / "contacts.csv"


def test_default_path_env_override(monkeypatch, tmp_path):
    monkeypatch.setenv("CALL_USE_CONTACTS_FILE", str(tmp_path / "c.csv"))
    assert default_contacts_path() == tmp_path / "c.csv"
    assert ContactStore().path == tmp_path / "c.csv"


# ---------------------------------------------------------------------------
# store
# ---------------------------------------------------------------------------


def test_missing_file_is_empty(store):
    assert store.list_all() == []


def test_add_persists_csv_with_owner_only_permissions(store):
    c = store.add("  Dr. Smith ", " +12025551234 ", " front desk ")
    assert (c.name, c.phone, c.notes) == ("Dr. Smith", "+12025551234", "front desk")
    assert len(c.id) == 8
    assert store.list_all() == [c]
    rows = _rows(store.path)
    assert rows == [
        {"name": "Dr. Smith", "phone": "+12025551234", "notes": "front desk", "id": c.id}
    ]
    assert stat.S_IMODE(os.stat(store.path).st_mode) == 0o600
    # no temp files left behind
    assert [p.name for p in store.path.parent.iterdir()] == ["contacts.csv"]


@pytest.mark.parametrize(
    "name,phone",
    [("", "+12025551234"), ("   ", "+12025551234"), ("Bob", "12345"), ("Bob", "+19005551234")],
)
def test_add_rejects_invalid(store, name, phone):
    with pytest.raises(ValueError):
        store.add(name, phone)
    assert not store.path.exists()


def test_delete(store):
    a = store.add("A", "+12025551234")
    b = store.add("B", "+12025551235")
    assert store.delete(a.id) is True
    assert store.list_all() == [b]
    assert store.delete(a.id) is False


def test_formula_cells_escaped_on_disk_and_restored_on_read(store):
    c = store.add("=HYPERLINK(evil)", "+12025551234", "@SUM(1)")
    rows = _rows(store.path)
    assert rows[0]["name"] == "'=HYPERLINK(evil)"
    assert rows[0]["notes"] == "'@SUM(1)"
    assert rows[0]["phone"] == "+12025551234"  # validated, never escaped
    assert store.list_all() == [c]


def test_plain_apostrophe_is_kept(store):
    c = store.add("'Tis Bakery", "+12025551234")
    assert store.list_all()[0].name == "'Tis Bakery" == c.name


def test_hand_edited_rows(store, caplog):
    store.path.parent.mkdir(parents=True)
    store.path.write_text(
        "name,phone,notes,id\n"
        "Alice,+12025551234,,\n"
        "Bad Phone,555-1234,,x1\n"
        ",+12025551235,,x2\n"
        "Bob,+12025551236,call after 5,b1\n",
        encoding="utf-8",
    )
    with caplog.at_level(logging.WARNING, logger="call_use.contacts"):
        listed = store.list_all()
    assert [(c.id, c.name) for c in listed] == [("row-1", "Alice"), ("b1", "Bob")]
    assert "row 2: invalid phone" in caplog.text
    assert "row 3: missing name" in caplog.text

    # Next write assigns a real id to the row without one, keeps existing ids.
    store.delete("b1")
    rows = _rows(store.path)
    assert len(rows) == 1 and rows[0]["name"] == "Alice"
    assert rows[0]["id"] and not rows[0]["id"].startswith("row-")


def test_list_full(store, monkeypatch):
    monkeypatch.setattr(contacts_mod, "MAX_CONTACTS", 1)
    store.add("A", "+12025551234")
    with pytest.raises(ContactListFull):
        store.add("B", "+12025551235")
    assert MAX_CONTACTS == 1000


def test_failed_write_keeps_old_file_and_cleans_temp(store):
    store.add("A", "+12025551234")
    before = store.path.read_text()
    with patch("call_use.contacts.os.replace", side_effect=OSError("disk full")):
        with pytest.raises(OSError):
            store.add("B", "+12025551235")
    assert store.path.read_text() == before
    assert [p.name for p in store.path.parent.iterdir()] == ["contacts.csv"]


# ---------------------------------------------------------------------------
# endpoints
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "method,path",
    [("get", "/contacts"), ("post", "/contacts"), ("delete", "/contacts/abc")],
)
def test_endpoints_require_api_key(client, method, path):
    kwargs = {"json": {"name": "A", "phone": "+12025551234"}} if method == "post" else {}
    assert getattr(client, method)(path, **kwargs).status_code == 422  # header missing
    bad = getattr(client, method)(path, headers={"X-API-Key": "wrong"}, **kwargs)
    assert bad.status_code == 401


def test_create_list_delete_flow(client, store):
    assert client.get("/contacts", headers=HEADERS).json() == {"contacts": []}

    resp = client.post(
        "/contacts",
        json={"name": "Dentist", "phone": "+12025551234", "notes": "Ask for Dr. Lee"},
        headers=HEADERS,
    )
    assert resp.status_code == 201
    created = resp.json()
    assert created["name"] == "Dentist" and created["phone"] == "+12025551234"

    listed = client.get("/contacts", headers=HEADERS).json()["contacts"]
    assert listed == [created]
    assert store.path.exists()

    resp = client.delete(f"/contacts/{created['id']}", headers=HEADERS)
    assert resp.json() == {"status": "deleted", "id": created["id"]}
    assert client.get("/contacts", headers=HEADERS).json() == {"contacts": []}
    assert client.delete(f"/contacts/{created['id']}", headers=HEADERS).status_code == 404


def test_create_invalid_phone_is_400(client):
    resp = client.post("/contacts", json={"name": "X", "phone": "+447911123456"}, headers=HEADERS)
    assert resp.status_code == 400


def test_create_blank_name_is_400(client):
    resp = client.post("/contacts", json={"name": "  ", "phone": "+12025551234"}, headers=HEADERS)
    assert resp.status_code == 400


def test_create_field_limits_are_422(client):
    resp = client.post(
        "/contacts", json={"name": "x" * 101, "phone": "+12025551234"}, headers=HEADERS
    )
    assert resp.status_code == 422
    resp = client.post(
        "/contacts",
        json={"name": "x", "phone": "+12025551234", "notes": "n" * 501},
        headers=HEADERS,
    )
    assert resp.status_code == 422


def test_create_when_full_is_409(client, monkeypatch):
    monkeypatch.setattr(contacts_mod, "MAX_CONTACTS", 0)
    resp = client.post("/contacts", json={"name": "A", "phone": "+12025551234"}, headers=HEADERS)
    assert resp.status_code == 409


def test_console_has_contacts_panel(client):
    page = client.get("/console/").text
    assert 'id="contact-list"' in page and 'id="add-contact"' in page


def test_console_layout_key_above_contacts_and_toggle(client):
    page = client.get("/console/").text
    # API key sits above the Contacts pane and still belongs to the dial form.
    assert page.index('id="key"') < page.index('id="contacts-title"') < page.index('id="dial"')
    assert '<input id="key" form="dial"' in page
    # Collapse arrow in the Contacts header controls the pane body.
    assert 'id="toggle-contacts"' in page and 'aria-controls="contacts-body"' in page
    assert 'id="contacts-body"' in page


def test_create_app_default_store_uses_env_path(monkeypatch, tmp_path):
    monkeypatch.setenv("CALL_USE_CONTACTS_FILE", str(tmp_path / "env.csv"))
    c = TestClient(create_app(api_key=API_KEY))
    c.post("/contacts", json={"name": "A", "phone": "+12025551234"}, headers=HEADERS)
    assert (tmp_path / "env.csv").exists()
