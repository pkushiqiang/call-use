"""Call history: record metadata, the HistoryStore, and the /history endpoints."""

import json
import os
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from call_use import evidence, history
from call_use.evidence import EvidencePipeline, history_dir
from call_use.history import HistoryStore, is_valid_call_id
from call_use.models import CallTask, DispositionEnum
from call_use.server import create_app

API_KEY = "history-test-key"
HEADERS = {"X-API-Key": API_KEY}


def _record(call_id, *, started_at=None, disposition="completed", transcript=None, **meta):
    metadata = {"phone_number": "+12025551234", "caller_id": None, **meta}
    if started_at is not None:
        metadata["started_at"] = started_at
    return {
        "task_id": call_id,
        "transcript": transcript
        if transcript is not None
        else [
            {"speaker": "agent", "text": "Hi", "timestamp": 1.0},
            {"speaker": "callee", "text": "Hello", "timestamp": 2.0},
        ],
        "events": [{"timestamp": 1.0, "type": "state_change", "data": {"to": "connected"}}],
        "duration_seconds": 42.0,
        "disposition": disposition,
        "recording_url": None,
        "metadata": metadata,
    }


def _write(directory: Path, call_id: str, data) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{call_id}.json"
    path.write_text(json.dumps(data) if not isinstance(data, str) else data)
    return path


@pytest.fixture
def hdir(tmp_path):
    return tmp_path / "logs"


@pytest.fixture
def store(hdir):
    return HistoryStore(hdir)


@pytest.fixture
def client(store):
    return TestClient(create_app(api_key=API_KEY, history=store))


# ---------------------------------------------------------------------------
# history_dir / evidence metadata
# ---------------------------------------------------------------------------


def test_history_dir_precedence(monkeypatch, tmp_path):
    monkeypatch.delenv("CALL_USE_LOG_DIR", raising=False)
    assert history_dir() == Path.home() / ".call-use" / "logs"
    monkeypatch.setenv("CALL_USE_LOG_DIR", str(tmp_path / "custom"))
    assert history_dir() == tmp_path / "custom"
    monkeypatch.setattr(evidence, "LOGS_DIR", tmp_path / "forced")
    assert history_dir() == tmp_path / "forced"


def test_conftest_keeps_tests_out_of_home():
    assert not str(history_dir()).startswith(str(Path.home() / ".call-use"))


async def test_finalize_records_history_metadata(monkeypatch, tmp_path):
    monkeypatch.setenv("CALL_USE_LOG_DIR", str(tmp_path))
    monkeypatch.setenv("CALL_USE_LLM_MODEL", "gpt-5-mini")
    monkeypatch.setenv("CALL_USE_LLM_REASONING_EFFORT", "none")  # incompatible -> not sent
    task = CallTask(
        phone_number="+12025551234",
        instructions="Confirm the appointment",
        user_info={"contact_name": "Dentist"},
    )
    pipe = EvidencePipeline(task)
    await pipe.emit_transcript("agent", "Hi")
    before = time.time()
    pipe.finalize(DispositionEnum.completed)
    data = json.loads((tmp_path / f"{task.task_id}.json").read_text())
    meta = data["metadata"]
    assert meta["contact_name"] == "Dentist"
    assert meta["instructions"] == "Confirm the appointment"
    assert meta["llm_model"] == "gpt-5-mini"
    assert meta["reasoning_effort"] == "default"
    assert meta["started_at"] <= before <= meta["ended_at"]
    assert oct(os.stat(tmp_path).st_mode & 0o777) == "0o700"


async def test_finalize_metadata_without_contact(monkeypatch, tmp_path):
    monkeypatch.setenv("CALL_USE_LOG_DIR", str(tmp_path))
    monkeypatch.delenv("CALL_USE_LLM_MODEL", raising=False)
    monkeypatch.delenv("CALL_USE_LLM_REASONING_EFFORT", raising=False)
    task = CallTask(phone_number="+12025551234", instructions="Hi")
    EvidencePipeline(task).finalize(DispositionEnum.no_answer)
    meta = json.loads((tmp_path / f"{task.task_id}.json").read_text())["metadata"]
    assert meta["contact_name"] is None
    assert (meta["llm_model"], meta["reasoning_effort"]) == ("gpt-4o", "default")


# ---------------------------------------------------------------------------
# HistoryStore
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "call_id,ok",
    [
        ("call-0d657c3578e2", True),
        ("task-acfb7fc3", True),
        ("../etc/passwd", False),
        ("call-../../x", False),
        ("call-ABCDEF12", False),
        ("call", False),
        ("call-", False),
        ("call-12", False),
        ("x" * 20 + "-1234", False),
        ("call-1234/..", False),
        ("call-1234\n", False),
    ],
)
def test_is_valid_call_id(call_id, ok):
    assert is_valid_call_id(call_id) is ok


def test_missing_directory_is_empty(store):
    assert store.list_calls() == []
    assert store.get_call("call-1234abcd") is None
    assert store.delete_call("call-1234abcd") is False


def test_default_directory_follows_env(monkeypatch, tmp_path):
    monkeypatch.setenv("CALL_USE_LOG_DIR", str(tmp_path))
    assert HistoryStore().directory == tmp_path


def test_list_is_newest_first_with_summaries(store, hdir):
    _write(hdir, "call-aaaa1111", _record("call-aaaa1111", started_at=100.0))
    _write(
        hdir,
        "call-bbbb2222",
        _record(
            "call-bbbb2222",
            started_at=200.0,
            disposition="voicemail",
            contact_name="Vet",
            instructions="x" * 500,
        ),
    )
    calls = store.list_calls()
    assert [c["id"] for c in calls] == ["call-bbbb2222", "call-aaaa1111"]
    newest = calls[0]
    assert newest["contact_name"] == "Vet"
    assert newest["disposition"] == "voicemail"
    assert newest["turns"] == 2
    assert len(newest["instructions_preview"]) == 160
    assert "transcript" not in newest
    assert calls[1]["contact_name"] is None and calls[1]["instructions_preview"] == ""


def test_list_skips_bad_files(store, hdir, tmp_path, caplog):
    _write(hdir, "call-aaaa1111", _record("call-aaaa1111", started_at=1.0))
    _write(hdir, "call-bbbb2222", "{not json")
    _write(hdir, "call-cccc3333", json.dumps(["a list"]))
    _write(hdir, "notes", _record("notes"))  # id that call-use never generates
    outside = _write(tmp_path / "elsewhere", "call-dddd4444", _record("call-dddd4444"))
    (hdir / "call-dddd4444.json").symlink_to(outside)
    calls = store.list_calls()
    assert [c["id"] for c in calls] == ["call-aaaa1111"]
    assert "unreadable" in caplog.text and "malformed" in caplog.text


def test_list_handles_odd_transcript_and_legacy_records(store, hdir):
    legacy = _record("call-eeee5555", transcript="oops")  # no started_at
    path = _write(hdir, "call-eeee5555", legacy)
    os.utime(path, (1000.0, 1000.0))
    no_duration = _record("call-ffff6666")
    no_duration["duration_seconds"] = None
    path2 = _write(hdir, "call-ffff6666", no_duration)
    os.utime(path2, (500.0, 500.0))
    calls = {c["id"]: c for c in store.list_calls()}
    assert calls["call-eeee5555"]["turns"] == 0
    assert calls["call-eeee5555"]["started_at"] == pytest.approx(1000.0 - 42.0)
    assert calls["call-ffff6666"]["started_at"] == pytest.approx(500.0)


def test_list_is_capped(store, hdir, monkeypatch):
    monkeypatch.setattr(history, "MAX_LISTED", 2)
    for i in range(3):
        _write(hdir, f"call-{i:08x}", _record(f"call-{i:08x}", started_at=float(i)))
    assert [c["id"] for c in store.list_calls()] == ["call-00000002", "call-00000001"]


def test_get_call(store, hdir):
    _write(hdir, "call-aaaa1111", _record("call-aaaa1111", started_at=5.0))
    record = store.get_call("call-aaaa1111")
    assert record["id"] == "call-aaaa1111"
    assert record["transcript"][1]["text"] == "Hello"
    assert record["metadata"]["started_at"] == 5.0

    bare = _record("call-bbbb2222")
    del bare["metadata"]
    _write(hdir, "call-bbbb2222", bare)
    assert "started_at" in store.get_call("call-bbbb2222")["metadata"]

    _write(hdir, "call-cccc3333", "{broken")
    assert store.get_call("call-cccc3333") is None
    assert store.get_call("../call-aaaa1111") is None


def test_delete_call(store, hdir, tmp_path):
    path = _write(hdir, "call-aaaa1111", _record("call-aaaa1111"))
    assert store.delete_call("call-aaaa1111") is True
    assert not path.exists()
    assert store.delete_call("call-aaaa1111") is False

    # A symlinked record is never followed, so its target survives.
    target = _write(tmp_path / "elsewhere", "keep", _record("keep"))
    (hdir / "call-bbbb2222.json").symlink_to(target)
    assert store.delete_call("call-bbbb2222") is False
    assert store.get_call("call-bbbb2222") is None
    assert target.exists()


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "method,path",
    [("get", "/history"), ("get", "/history/call-aaaa1111"), ("delete", "/history/call-aaaa1111")],
)
def test_history_endpoints_require_api_key(client, method, path):
    assert getattr(client, method)(path).status_code == 422
    assert getattr(client, method)(path, headers={"X-API-Key": "nope"}).status_code == 401


def test_history_endpoints_flow(client, hdir):
    _write(hdir, "call-aaaa1111", _record("call-aaaa1111", started_at=1.0, contact_name="Vet"))
    listed = client.get("/history", headers=HEADERS).json()["calls"]
    assert [c["id"] for c in listed] == ["call-aaaa1111"]

    detail = client.get("/history/call-aaaa1111", headers=HEADERS)
    assert detail.status_code == 200 and detail.json()["metadata"]["contact_name"] == "Vet"
    assert client.get("/history/call-ffff0000", headers=HEADERS).status_code == 404
    assert client.get("/history/..%2F..%2Fetc", headers=HEADERS).status_code == 404

    assert client.delete("/history/call-aaaa1111", headers=HEADERS).json() == {
        "status": "deleted",
        "id": "call-aaaa1111",
    }
    assert client.delete("/history/call-aaaa1111", headers=HEADERS).status_code == 404
    assert client.get("/history", headers=HEADERS).json() == {"calls": []}


def test_create_app_default_history_store(monkeypatch, tmp_path):
    monkeypatch.setenv("CALL_USE_LOG_DIR", str(tmp_path))
    _write(tmp_path, "call-aaaa1111", _record("call-aaaa1111", started_at=1.0))
    c = TestClient(create_app(api_key=API_KEY))
    assert len(c.get("/history", headers=HEADERS).json()["calls"]) == 1


def test_console_pages_link_to_each_other(client):
    console = client.get("/console/").text
    assert 'class="top-nav"' in console and 'href="./history.html"' in console
    page = client.get("/console/history.html")
    assert page.status_code == 200
    assert 'id="call-list"' in page.text and 'id="transcript"' in page.text
    assert 'href="./"' in page.text
    assert client.get("/console/history.js").status_code == 200
