"""Forward selected worker events to an authenticated operator console."""

import asyncio
import json
from collections.abc import AsyncIterator

from livekit import rtc
from pydantic import ValidationError

from call_use.models import CallEvent, CallEventType


async def stream_call_events(url: str, token: str) -> AsyncIterator[str]:
    """Listen for live events without subscribing to audio or publishing to the call."""
    room = rtc.Room()
    events: asyncio.Queue[dict] = asyncio.Queue(maxsize=128)

    def enqueue(event: dict) -> None:
        if events.full():
            events.get_nowait()
        events.put_nowait(event)

    @room.on("data_received")
    def on_data(packet):
        sender = packet.participant
        if (
            packet.topic != "call-events"
            or sender is None
            or sender.kind != rtc.ParticipantKind.PARTICIPANT_KIND_AGENT
        ):
            return
        try:
            event = CallEvent.model_validate_json(packet.data)
        except ValidationError:
            return
        if event.type == CallEventType.transcript:
            speaker, message = event.data.get("speaker"), event.data.get("text")
            if speaker in ("agent", "callee") and isinstance(message, str) and message:
                enqueue({"type": "transcript", "speaker": speaker, "text": message})
        elif event.type == CallEventType.call_complete:
            enqueue({"type": "ended"})

    @room.on("disconnected")
    def on_disconnect(_reason):
        enqueue({"type": "disconnected"})

    @room.on("participant_disconnected")
    def on_participant_disconnect(participant):
        if participant.kind == rtc.ParticipantKind.PARTICIPANT_KIND_AGENT:
            enqueue({"type": "ended"})

    try:
        try:
            await room.connect(
                url, token, rtc.RoomOptions(auto_subscribe=False, connect_timeout=10)
            )
        except (rtc.ConnectError, TimeoutError, ValueError):
            yield '{"type":"unavailable"}\n'
            return

        yield '{"type":"ready"}\n'
        while True:
            try:
                event = await asyncio.wait_for(events.get(), timeout=15)
            except TimeoutError:
                event = {"type": "heartbeat"}
            yield json.dumps(event) + "\n"
            if event["type"] in ("ended", "disconnected"):
                break
    finally:
        if room.isconnected():
            await room.disconnect()
