"""Read and delete finished-call records written by EvidencePipeline.finalize.

One JSON file per call lives in ``history_dir()`` (default
``~/.call-use/logs``). Call ids come from the URL, so every lookup goes
through ``_record_path``, which accepts only the id shapes call-use generates
and never follows symlinks out of the directory.
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

from call_use import evidence

logger = logging.getLogger(__name__)

# Ids look like "call-1a2b3c4d5e6f" (REST/console) or "task-1a2b3c4d" (SDK/CLI).
_ID_RE = re.compile(r"^[a-z]{1,16}-[0-9a-f]{4,32}$")
MAX_LISTED = 1000
_PREVIEW_CHARS = 160


def is_valid_call_id(call_id: str) -> bool:
    return bool(_ID_RE.fullmatch(call_id))


class HistoryStore:
    def __init__(self, directory: Path | None = None):
        self._directory = directory

    @property
    def directory(self) -> Path:
        return self._directory or evidence.history_dir()

    # ---- helpers ----

    def _record_path(self, call_id: str) -> Path | None:
        if not is_valid_call_id(call_id):
            return None
        path = self.directory / f"{call_id}.json"
        if path.is_symlink() or not path.is_file():
            return None
        return path

    @staticmethod
    def _load(path: Path) -> dict[str, Any] | None:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            logger.warning("Skipping unreadable call record %s", path.name)
            return None
        if not isinstance(data, dict) or not isinstance(data.get("task_id"), str):
            logger.warning("Skipping malformed call record %s", path.name)
            return None
        return data

    @staticmethod
    def _started_at(data: dict[str, Any], path: Path) -> float:
        meta = data.get("metadata") or {}
        started = meta.get("started_at")
        if isinstance(started, (int, float)):
            return float(started)
        # Records written before started_at existed: estimate from file time.
        duration = data.get("duration_seconds")
        mtime = path.stat().st_mtime
        return mtime - float(duration) if isinstance(duration, (int, float)) else mtime

    # ---- public API ----

    def list_calls(self) -> list[dict[str, Any]]:
        """Newest-first summaries (no transcript bodies)."""
        directory = self.directory
        if not directory.is_dir():
            return []
        summaries: list[dict[str, Any]] = []
        for path in directory.glob("*.json"):
            if path.is_symlink() or not is_valid_call_id(path.stem):
                continue
            data = self._load(path)
            if data is None:
                continue
            meta = data.get("metadata") or {}
            instructions = meta.get("instructions") or ""
            transcript = data.get("transcript") or []
            summaries.append(
                {
                    "id": path.stem,
                    "started_at": self._started_at(data, path),
                    "duration_seconds": data.get("duration_seconds"),
                    "disposition": data.get("disposition"),
                    "phone_number": meta.get("phone_number"),
                    "contact_name": meta.get("contact_name"),
                    "instructions_preview": instructions[:_PREVIEW_CHARS],
                    "turns": len(transcript) if isinstance(transcript, list) else 0,
                }
            )
        summaries.sort(key=lambda s: float(s["started_at"]), reverse=True)
        return summaries[:MAX_LISTED]

    def get_call(self, call_id: str) -> dict[str, Any] | None:
        path = self._record_path(call_id)
        if path is None:
            return None
        data = self._load(path)
        if data is None:
            return None
        data.setdefault("metadata", {})
        data["metadata"].setdefault("started_at", self._started_at(data, path))
        data["id"] = call_id
        return data

    def delete_call(self, call_id: str) -> bool:
        path = self._record_path(call_id)
        if path is None:
            return False
        path.unlink()
        return True
