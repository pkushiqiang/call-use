"""OpenAI model settings for the worker, read from environment variables.

Kept free of LiveKit imports so ``call-use doctor`` can validate the same
settings the worker uses without loading the voice pipeline.

- ``CALL_USE_LLM_MODEL``            chat model (default ``gpt-4o``)
- ``CALL_USE_TTS_MODEL``            text-to-speech model (default ``gpt-4o-mini-tts``)
- ``CALL_USE_LLM_REASONING_EFFORT`` reasoning effort for reasoning models
"""

from __future__ import annotations

import logging
import os
import re

logger = logging.getLogger(__name__)

DEFAULT_LLM_MODEL = "gpt-4o"
DEFAULT_TTS_MODEL = "gpt-4o-mini-tts"

VALID_REASONING_EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh")

# Known model families that take no reasoning_effort at all.
_NON_REASONING_PREFIXES = ("gpt-4", "gpt-3.5", "chatgpt-")
# Reasoning models from before gpt-5.1: lowest effort is "minimal", not "none".
# Matches gpt-5, gpt-5-mini, gpt-5-nano (optionally with a date snapshot) and o-series.
_NO_NONE_EFFORT = re.compile(r"^(gpt-5(-mini|-nano)?(-\d{4}-\d{2}-\d{2})?$|o\d)")


def _openai_models() -> tuple[str, str]:
    """Return (llm_model, tts_model) from CALL_USE_LLM_MODEL / CALL_USE_TTS_MODEL.

    Unset or blank values fall back to the defaults.
    """
    llm_model = os.environ.get("CALL_USE_LLM_MODEL", "").strip() or DEFAULT_LLM_MODEL
    tts_model = os.environ.get("CALL_USE_TTS_MODEL", "").strip() or DEFAULT_TTS_MODEL
    return llm_model, tts_model


def _raw_reasoning_effort() -> str:
    return os.environ.get("CALL_USE_LLM_REASONING_EFFORT", "").strip().lower()


def _reasoning_effort() -> str | None:
    """Return CALL_USE_LLM_REASONING_EFFORT if set and valid, else None.

    None means "don't send it": the LiveKit plugin then picks its own
    low-latency default for reasoning models and omits it for others (gpt-4o).
    Invalid values are logged and ignored rather than failing the call.
    """
    raw = _raw_reasoning_effort()
    if not raw:
        return None
    if raw not in VALID_REASONING_EFFORTS:
        logger.warning(
            "Ignoring invalid CALL_USE_LLM_REASONING_EFFORT=%r (expected one of %s)",
            raw,
            ", ".join(VALID_REASONING_EFFORTS),
        )
        return None
    return raw


def _reasoning_config_error(model: str, effort: str | None) -> str | None:
    """Explain a known-incompatible model/effort pair, or return None.

    Only rejects combinations OpenAI is known to refuse; unrecognised (e.g.
    newer) model names are passed through unchecked.
    """
    if effort is None:
        return None
    name = model.strip().lower()
    if name.startswith(_NON_REASONING_PREFIXES) or "-chat" in name:
        return (
            f"{model} is not a reasoning model and does not accept a reasoning effort. "
            "Unset CALL_USE_LLM_REASONING_EFFORT, or switch to a reasoning model such as gpt-5.4."
        )
    if effort == "none" and _NO_NONE_EFFORT.match(name):
        return (
            f"{model} does not support reasoning effort 'none' (gpt-5.1 and newer do). "
            "Use CALL_USE_LLM_REASONING_EFFORT=minimal, or a newer model such as gpt-5.4."
        )
    return None


def validate_llm_config() -> list[str]:
    """Return human-readable problems with the LLM env settings (empty if OK)."""
    errors: list[str] = []
    raw = _raw_reasoning_effort()
    effort: str | None = None
    if raw:
        if raw in VALID_REASONING_EFFORTS:
            effort = raw
        else:
            errors.append(
                f"CALL_USE_LLM_REASONING_EFFORT={raw!r} is not valid "
                f"(expected one of: {', '.join(VALID_REASONING_EFFORTS)})."
            )
    llm_model, _ = _openai_models()
    combo = _reasoning_config_error(llm_model, effort)
    if combo:
        errors.append(combo)
    return errors
