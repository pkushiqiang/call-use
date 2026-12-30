# Changelog

All notable changes to call-use will be documented in this file.

## [Unreleased]

### Added
- Call history: the per-call records in `CALL_USE_LOG_DIR` (default `~/.call-use/logs`) now also store start/end time, contact, instructions, model and reasoning effort; `GET/DELETE /history` endpoints and a console **Call history** page to browse, read and delete them
- `CALL_USE_LLM_MODEL` and `CALL_USE_TTS_MODEL` env vars make the worker's OpenAI LLM and TTS models configurable (defaults unchanged: `gpt-4o`, `gpt-4o-mini-tts`)
- Contact list: `GET/POST /contacts`, `DELETE /contacts/{id}` backed by a CSV file (`CALL_USE_CONTACTS_FILE`), shown in the operator console where you can pick a contact to call
- `CALL_USE_LLM_REASONING_EFFORT` sets reasoning effort for reasoning models (`none`–`xhigh`); unset keeps the LiveKit plugin default. `call-use-worker` exits with an explanation (and `call-use doctor` flags it) when the model and effort are a combination OpenAI rejects, e.g. any effort on `gpt-4o` or `none` on `gpt-5-mini`

- `start.sh` starts the voice worker and the REST API + operator console together on `127.0.0.1:8000`, checks `.env`/`API_KEY` and the model settings first, and stops both on Ctrl-C or if either exits

### Changed
- Tests no longer write call records into the real `~/.call-use` folder
- REST API guide now runs Uvicorn on `127.0.0.1` instead of `0.0.0.0`

## [0.1.1] — 2026-03-15

### Changed
- Rewrote README for clarity and impact
- Reduced external project references
- Fixed hardcoded version in tests

### Security
- 5 HIGH-severity security fixes (timing-safe API key comparison, cryptographic task IDs, input validation limits, MCP phone validation, voice_id allowlist)
- Added legal notice to README

## [0.1.0] — 2026-03-14

### Added
- **Python SDK** (`CallAgent`): async outbound call control with event streaming
- **REST API** (FastAPI): 8 endpoints for call lifecycle management with API key auth
- **CLI** (`call-use dial`): make calls from the terminal with real-time transcript streaming
- **MCP Server**: 4 tools (dial, status, cancel, result) for Claude Code / AI agent integration
- **IVR navigation**: DTMF tone generation, voicemail detection, hold/transfer handling
- **Human takeover**: pause the AI agent, join the call, hand back control
- **Approval flow**: agent pauses for human sign-off before sensitive actions
- **Evidence pipeline**: structured transcript + event logs to `~/.call-use/logs/`
- **Phone validation**: E.164 NANP format, premium-rate number blocking, Caribbean NPA blocking
- **Rate limiting**: sliding-window per-API-key rate limiter for the REST API

### Security
- Premium-rate (900/976) and Caribbean number blocking
- API key authentication for REST endpoints
- Caller ID format validation (ownership verification planned for v0.2)
