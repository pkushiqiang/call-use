import json
import logging
import os
import time
from collections.abc import Awaitable, Callable
from pathlib import Path

from call_use.models import (
    CallEvent,
    CallEventType,
    CallOutcome,
    CallStateEnum,
    CallTask,
    DispositionEnum,
)

logger = logging.getLogger(__name__)

# Tests (or embedders) may set this to force a directory; otherwise history_dir()
# resolves it from the environment at write time, so a .env loaded after import
# is still honoured.
LOGS_DIR: Path | None = None


def history_dir() -> Path:
    """Directory holding one JSON record per finished call (the call history).

    ``CALL_USE_LOG_DIR`` if set, else ``~/.call-use/logs``.
    """
    if LOGS_DIR is not None:
        return Path(LOGS_DIR)
    value = os.environ.get("CALL_USE_LOG_DIR", "").strip()
    return Path(value).expanduser() if value else Path.home() / ".call-use" / "logs"


def _effective_llm_settings() -> tuple[str, str]:
    """(llm_model, reasoning_effort) as the worker actually uses them."""
    from call_use.llm_config import _openai_models, _reasoning_config_error, _reasoning_effort

    model, _ = _openai_models()
    effort = _reasoning_effort()
    if _reasoning_config_error(model, effort):
        effort = None
    return model, effort or "default"


class EvidencePipeline:
    def __init__(
        self, task: CallTask, room_name: str | None = None, agent_identity: str | None = None
    ):
        """Initialize the evidence pipeline for recording call events.

        Args:
            task: The call task configuration this pipeline records evidence for.
            room_name: Optional LiveKit room name for metadata writes.
            agent_identity: Optional agent participant identity.
        """
        self.task = task
        self._room_name = room_name  # For room metadata writes; None in tests
        self._agent_identity = agent_identity
        self._events: list[CallEvent] = []
        self._transcript: list[dict] = []  # [{speaker, text, timestamp}]
        self._started_at: float = time.time()
        self._subscribers: list[Callable[[CallEvent], Awaitable[None]]] = []

    def subscribe(self, callback: Callable[[CallEvent], Awaitable[None]]):
        """Register async event subscriber."""
        self._subscribers.append(callback)

    async def emit(self, event: CallEvent):
        """Record event internally AND notify all subscribers.
        Subscriber errors are caught and logged -- never break the pipeline."""
        self._events.append(event)
        for sub in self._subscribers:
            try:
                await sub(event)
            except Exception:
                logger.warning("Subscriber error", exc_info=True)

    async def emit_state_change(self, old: CallStateEnum, new: CallStateEnum):
        """Emit a state_change event. Does NOT write room metadata (that's the agent's job)."""
        await self.emit(
            CallEvent(
                type=CallEventType.state_change,
                data={"from": old.value, "to": new.value},
            )
        )

    async def emit_transcript(self, speaker: str, text: str):
        """Emit transcript event and also append to _transcript list."""
        entry = {"speaker": speaker, "text": text, "timestamp": time.time()}
        self._transcript.append(entry)
        await self.emit(
            CallEvent(
                type=CallEventType.transcript,
                data=entry,
            )
        )

    async def emit_dtmf(self, keys: str):
        """Emit a DTMF tone event with the pressed digits."""
        await self.emit(CallEvent(type=CallEventType.dtmf, data={"keys": keys}))

    async def emit_approval_request(self, approval_id: str, details: str, agent_identity: str):
        """Emit an event when the agent requests human approval."""
        await self.emit(
            CallEvent(
                type=CallEventType.approval_request,
                data={
                    "approval_id": approval_id,
                    "details": details,
                    "agent_identity": agent_identity,
                },
            )
        )

    async def emit_approval_response(self, approval_id: str, result: str):
        """Emit an event recording the approval decision."""
        await self.emit(
            CallEvent(
                type=CallEventType.approval_response,
                data={"approval_id": approval_id, "result": result},
            )
        )

    async def emit_takeover(self):
        """Emit an event when a human takes over the call."""
        await self.emit(CallEvent(type=CallEventType.takeover, data={}))

    async def emit_resume(self):
        """Emit an event when the agent resumes control after takeover."""
        await self.emit(CallEvent(type=CallEventType.resume, data={}))

    async def emit_error(self, code: str, message: str):
        """Emit an error event for non-fatal issues during the call."""
        await self.emit(
            CallEvent(
                type=CallEventType.error,
                data={"code": code, "message": message},
            )
        )

    def finalize(self, disposition: DispositionEnum) -> CallOutcome:
        """Build CallOutcome and write it to the call history directory."""
        ended_at = time.time()
        llm_model, reasoning_effort = _effective_llm_settings()
        user_info = self.task.user_info or {}
        outcome = CallOutcome(
            task_id=self.task.task_id,
            transcript=list(self._transcript),
            events=list(self._events),
            duration_seconds=ended_at - self._started_at,
            disposition=disposition,
            metadata={
                "phone_number": self.task.phone_number,
                "caller_id": self.task.caller_id,
                "contact_name": user_info.get("contact_name"),
                "instructions": self.task.instructions,
                "started_at": self._started_at,
                "ended_at": ended_at,
                "llm_model": llm_model,
                "reasoning_effort": reasoning_effort,
            },
        )
        # Write the history record
        try:
            log_dir = history_dir()
            log_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            os.chmod(log_dir, 0o700)
            log_path = log_dir / f"{self.task.task_id}.json"
            fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with open(fd, "w") as f:
                json.dump(outcome.model_dump(mode="json"), f, indent=2)
        except Exception:
            logger.warning("Failed to write log file", exc_info=True)
        return outcome
