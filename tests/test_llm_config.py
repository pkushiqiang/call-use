"""Model / reasoning-effort compatibility checks (worker startup, per call, doctor)."""

import logging
import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from click.testing import CliRunner

from call_use.llm_config import _reasoning_config_error, validate_llm_config

_ENV_KEYS = ("CALL_USE_LLM_MODEL", "CALL_USE_TTS_MODEL", "CALL_USE_LLM_REASONING_EFFORT")


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


# ---------------------------------------------------------------------------
# _reasoning_config_error
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "model",
    [
        "gpt-4o",
        "gpt-4o-mini",
        "gpt-4.1",
        "gpt-4.1-nano",
        "GPT-4o",
        "gpt-3.5-turbo",
        "chatgpt-4o-latest",
        "gpt-5-chat-latest",
        "gpt-5.2-chat-latest",
    ],
)
@pytest.mark.parametrize("effort", ["none", "minimal", "low", "high"])
def test_non_reasoning_models_reject_any_effort(model, effort):
    err = _reasoning_config_error(model, effort)
    assert err is not None and "not a reasoning model" in err and model in err


@pytest.mark.parametrize(
    "model", ["gpt-5", "gpt-5-mini", "gpt-5-nano", "gpt-5-mini-2025-08-07", "o3", "o4-mini"]
)
def test_older_reasoning_models_reject_none(model):
    err = _reasoning_config_error(model, "none")
    assert err is not None and "does not support reasoning effort 'none'" in err
    assert "minimal" in err


@pytest.mark.parametrize("model", ["gpt-5", "gpt-5-mini", "gpt-5-nano", "o3", "o4-mini"])
@pytest.mark.parametrize("effort", ["minimal", "low", "medium", "high"])
def test_older_reasoning_models_accept_other_efforts(model, effort):
    assert _reasoning_config_error(model, effort) is None


@pytest.mark.parametrize("model", ["gpt-5.1", "gpt-5.2", "gpt-5.4", "gpt-5.1-2025-11-13"])
@pytest.mark.parametrize("effort", ["none", "minimal", "low", "medium", "high", "xhigh"])
def test_newer_gpt5_accepts_none_and_others(model, effort):
    assert _reasoning_config_error(model, effort) is None


@pytest.mark.parametrize("model", ["gpt-6", "some-future-model", "gpt-5-pro"])
def test_unknown_models_pass_through(model):
    assert _reasoning_config_error(model, "none") is None


def test_no_effort_is_always_fine():
    assert _reasoning_config_error("gpt-4o", None) is None
    assert _reasoning_config_error("gpt-5-mini", None) is None


# ---------------------------------------------------------------------------
# validate_llm_config
# ---------------------------------------------------------------------------


def test_validate_defaults_ok():
    assert validate_llm_config() == []


def test_validate_good_combo(monkeypatch):
    monkeypatch.setenv("CALL_USE_LLM_MODEL", "gpt-5.4")
    monkeypatch.setenv("CALL_USE_LLM_REASONING_EFFORT", "None")
    assert validate_llm_config() == []


def test_validate_invalid_value(monkeypatch):
    monkeypatch.setenv("CALL_USE_LLM_MODEL", "gpt-5.4")
    monkeypatch.setenv("CALL_USE_LLM_REASONING_EFFORT", "turbo")
    errors = validate_llm_config()
    assert len(errors) == 1 and "'turbo' is not valid" in errors[0]


def test_validate_effort_on_default_gpt4o(monkeypatch):
    monkeypatch.setenv("CALL_USE_LLM_REASONING_EFFORT", "low")
    errors = validate_llm_config()
    assert len(errors) == 1 and "gpt-4o is not a reasoning model" in errors[0]


def test_validate_none_on_gpt5_mini(monkeypatch):
    monkeypatch.setenv("CALL_USE_LLM_MODEL", "gpt-5-mini")
    monkeypatch.setenv("CALL_USE_LLM_REASONING_EFFORT", "none")
    errors = validate_llm_config()
    assert len(errors) == 1 and "gpt-5-mini does not support" in errors[0]


# ---------------------------------------------------------------------------
# worker startup (call-use-worker -> agent.main)
# ---------------------------------------------------------------------------


def test_worker_refuses_to_start_on_bad_combo(monkeypatch, capsys):
    from call_use import agent

    monkeypatch.setenv("CALL_USE_LLM_MODEL", "gpt-5-mini")
    monkeypatch.setenv("CALL_USE_LLM_REASONING_EFFORT", "none")
    with patch.object(agent.cli, "run_app") as run_app:
        with pytest.raises(SystemExit) as exc:
            agent.main()
    assert exc.value.code == 2
    run_app.assert_not_called()
    assert "configuration error: gpt-5-mini does not support" in capsys.readouterr().err


def test_worker_starts_on_good_config(monkeypatch):
    from call_use import agent

    monkeypatch.setenv("CALL_USE_LLM_MODEL", "gpt-5.4")
    monkeypatch.setenv("CALL_USE_LLM_REASONING_EFFORT", "none")
    with patch.object(agent.cli, "run_app") as run_app:
        agent.main()
    run_app.assert_called_once_with(agent.server)


# ---------------------------------------------------------------------------
# per call: a bad combo is dropped instead of breaking every turn
# ---------------------------------------------------------------------------


async def test_run_drops_incompatible_effort(monkeypatch, caplog):
    from call_use.agent import _LiveKitCallAgent
    from call_use.models import CallTask

    monkeypatch.setenv("CALL_USE_LLM_MODEL", "gpt-4o")
    monkeypatch.setenv("CALL_USE_LLM_REASONING_EFFORT", "low")
    agent = _LiveKitCallAgent(
        task=CallTask(phone_number="+12025551234", instructions="hi", approval_required=False)
    )
    ctx = MagicMock()
    ctx.room.name = "call-test"
    ctx.room.local_participant.identity = "agent-test"
    ctx.api.sip.create_sip_participant = AsyncMock(side_effect=Exception("stop"))

    with (
        patch("call_use.agent.openai.TTS", return_value=MagicMock()),
        patch("call_use.agent.deepgram.STT", return_value=MagicMock()),
        patch("call_use.agent.openai.LLM", return_value=MagicMock()) as mock_llm,
        patch("call_use.agent.silero.VAD"),
        patch("call_use.agent.AgentSession"),
        caplog.at_level(logging.ERROR, logger="call_use.agent"),
    ):
        await agent.run(ctx)

    mock_llm.assert_called_once_with(model="gpt-4o")
    assert "Not sending reasoning_effort" in caplog.text


# ---------------------------------------------------------------------------
# call-use doctor
# ---------------------------------------------------------------------------

_DOCTOR_ENV = {
    "LIVEKIT_URL": "wss://test",
    "LIVEKIT_API_KEY": "key",
    "LIVEKIT_API_SECRET": "secret",
    "SIP_TRUNK_ID": "trunk",
    "OPENAI_API_KEY": "sk-test",
    "DEEPGRAM_API_KEY": "dg-test",
}


def _doctor(extra_env):
    from call_use.cli import main

    with (
        patch.dict(os.environ, {**_DOCTOR_ENV, **extra_env}, clear=True),
        patch("call_use.cli._check_livekit_connectivity", return_value=(True, "LiveKit OK")),
        patch("dotenv.load_dotenv"),
    ):
        return CliRunner().invoke(main, ["doctor"])


def test_doctor_reports_bad_combo():
    result = _doctor({"CALL_USE_LLM_MODEL": "gpt-5-mini", "CALL_USE_LLM_REASONING_EFFORT": "none"})
    assert result.exit_code == 1
    assert "gpt-5-mini does not support reasoning effort 'none'" in result.output
    assert "7 passed, 1 failed" in result.output


def test_doctor_shows_configured_model():
    result = _doctor({"CALL_USE_LLM_MODEL": "gpt-5.4", "CALL_USE_LLM_REASONING_EFFORT": "none"})
    assert result.exit_code == 0
    assert "LLM gpt-5.4 (reasoning effort: none)" in result.output
