"""Offline checks for the local operator console."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi.testclient import TestClient

from call_use import operator_stream, server


def test_console_requires_server_api_key(monkeypatch):
    monkeypatch.delenv("API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="API_KEY required"):
        server.create_app()


def test_console_files_are_served_without_exposing_credentials(monkeypatch):
    monkeypatch.setenv("LIVEKIT_URL", "wss://example.test")
    for name in ("CALL_USE_LLM_MODEL", "CALL_USE_TTS_MODEL", "CALL_USE_LLM_REASONING_EFFORT"):
        monkeypatch.delenv(name, raising=False)
    client = TestClient(server.create_app(api_key="local-test-key"))
    page = client.get("/console/")
    assert page.status_code == 200
    assert 'id="chat"' in page.text and 'id="messages"' in page.text
    assert "local-test-key" not in page.text
    assert client.get("/console/console.js").status_code == 200
    assert client.get("/console/console.css").status_code == 200
    assert client.get("/console-config").status_code == 422
    headers = {"X-API-Key": "local-test-key"}
    assert client.get("/console-config", headers=headers).json() == {
        "livekit_url": "wss://example.test",
        "llm_model": "gpt-4o",
        "reasoning_effort": "default",
        "tts_model": "gpt-4o-mini-tts",
    }


@pytest.mark.parametrize(
    "model,effort,shown",
    [
        ("gpt-5.4", "none", "none"),
        ("gpt-5-mini", "low", "low"),
        ("gpt-5-mini", "none", "default"),  # incompatible: the worker won't send it
        ("gpt-4o", "high", "default"),  # not a reasoning model
        ("gpt-5.4", "turbo", "default"),  # invalid value
    ],
)
def test_console_config_reports_effective_model_settings(monkeypatch, model, effort, shown):
    monkeypatch.setenv("CALL_USE_LLM_MODEL", model)
    monkeypatch.setenv("CALL_USE_LLM_REASONING_EFFORT", effort)
    client = TestClient(server.create_app(api_key="k"))
    body = client.get("/console-config", headers={"X-API-Key": "k"}).json()
    assert body["llm_model"] == model
    assert body["reasoning_effort"] == shown


def test_events_require_auth_and_are_scoped_to_a_dispatched_call(monkeypatch):
    async def fake_stream(url, token):
        assert url == "wss://example.test"
        assert token == "monitor-token"
        yield '{"type":"ready"}\n'
        yield '{"type":"transcript","speaker":"agent","text":"Hello"}\n'

    monkeypatch.setenv("LIVEKIT_URL", "wss://example.test")
    monkeypatch.setattr(server, "stream_call_events", fake_stream)
    token = Mock()
    token.to_jwt.return_value = "monitor-token"
    monkeypatch.setattr(server.api, "AccessToken", Mock(return_value=token))
    client = TestClient(server.create_app(api_key="local-test-key"))
    headers = {"X-API-Key": "local-test-key"}
    created = client.post("/calls", headers=headers, json={"phone_number": "+12025551234"})
    assert created.status_code == 200
    path = f"/calls/{created.json()['task_id']}/events"
    assert client.get(path, headers={"X-API-Key": "wrong"}).status_code == 401
    assert client.get("/calls/unknown/events", headers=headers).status_code == 404
    response = client.get(path, headers=headers)
    assert response.headers["cache-control"] == "no-store"
    assert [json.loads(line) for line in response.text.splitlines()] == [
        {"type": "ready"},
        {"type": "transcript", "speaker": "agent", "text": "Hello"},
    ]


@pytest.fixture
def monitor_room(monkeypatch):
    callbacks = {}

    def register(event):
        def decorator(handler):
            callbacks[event] = handler
            return handler

        return decorator

    room = SimpleNamespace(
        on=register,
        connect=AsyncMock(),
        disconnect=AsyncMock(),
        isconnected=Mock(return_value=True),
    )
    monkeypatch.setattr(operator_stream.rtc, "Room", lambda: room)
    monkeypatch.setattr(operator_stream.rtc, "ConnectError", ConnectionError)
    return room, callbacks


async def test_passes_only_agent_transcripts_and_ends(monitor_room):
    room, callbacks = monitor_room
    stream = operator_stream.stream_call_events("wss://example.test", "monitor-token")
    assert json.loads(await anext(stream)) == {"type": "ready"}
    agent = SimpleNamespace(kind=operator_stream.rtc.ParticipantKind.PARTICIPANT_KIND_AGENT)
    other = SimpleNamespace(kind=None)
    transcript = b'{"type":"transcript","data":{"speaker":"agent","text":"Hello"}}'
    for topic, sender, data in [
        ("other", agent, transcript),
        ("call-events", None, transcript),
        ("call-events", other, transcript),
        ("call-events", agent, b"not json"),
        ("call-events", agent, b'{"type":"transcript","data":{}}'),
        ("call-events", agent, b'{"type":"dtmf"}'),
        ("call-events", agent, transcript),
        ("call-events", agent, b'{"type":"call_complete","data":{"private":"not forwarded"}}'),
    ]:
        callbacks["data_received"](SimpleNamespace(topic=topic, participant=sender, data=data))
    assert json.loads(await anext(stream)) == {
        "type": "transcript",
        "speaker": "agent",
        "text": "Hello",
    }
    assert json.loads(await anext(stream)) == {"type": "ended"}
    with pytest.raises(StopAsyncIteration):
        await anext(stream)
    room.disconnect.assert_awaited_once()


async def test_livekit_failure_and_disconnect(monitor_room):
    room, callbacks = monitor_room
    room.connect.side_effect = ValueError("bad URL")
    room.isconnected.return_value = False
    failed = operator_stream.stream_call_events("", "monitor-token")
    assert json.loads(await anext(failed)) == {"type": "unavailable"}
    with pytest.raises(StopAsyncIteration):
        await anext(failed)
    room.disconnect.assert_not_awaited()

    room.connect.side_effect = None
    room.isconnected.return_value = True
    stream = operator_stream.stream_call_events("wss://example.test", "monitor-token")
    assert json.loads(await anext(stream)) == {"type": "ready"}
    callbacks["participant_disconnected"](SimpleNamespace(kind=None))
    callbacks["disconnected"](None)
    assert json.loads(await anext(stream)) == {"type": "disconnected"}
    await stream.aclose()
    room.disconnect.assert_awaited_once()


async def test_queue_is_bounded_and_heartbeats_do_not_end_stream(monitor_room, monkeypatch):
    room, callbacks = monitor_room
    stream = operator_stream.stream_call_events("wss://example.test", "monitor-token")
    await anext(stream)
    agent = SimpleNamespace(kind=operator_stream.rtc.ParticipantKind.PARTICIPANT_KIND_AGENT)
    for index in range(129):
        packet = {
            "type": "transcript",
            "data": {"speaker": "callee", "text": str(index)},
        }
        callbacks["data_received"](
            SimpleNamespace(topic="call-events", participant=agent, data=json.dumps(packet))
        )
    assert json.loads(await anext(stream))["text"] == "1"

    async def force_heartbeat(awaitable, timeout):
        assert timeout == 15
        awaitable.close()
        raise TimeoutError

    with monkeypatch.context() as patch:
        patch.setattr(operator_stream.asyncio, "wait_for", force_heartbeat)
        assert json.loads(await anext(stream)) == {"type": "heartbeat"}
    await stream.aclose()
    room.disconnect.assert_awaited_once()


async def test_agent_leaves_and_browser_closes_stream(monitor_room):
    room, callbacks = monitor_room
    stream = operator_stream.stream_call_events("wss://example.test", "monitor-token")
    await anext(stream)
    callbacks["participant_disconnected"](
        SimpleNamespace(kind=operator_stream.rtc.ParticipantKind.PARTICIPANT_KIND_AGENT)
    )
    assert json.loads(await anext(stream)) == {"type": "ended"}
    await stream.aclose()
    room.disconnect.assert_awaited_once()
