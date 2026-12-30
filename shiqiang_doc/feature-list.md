# call-use Feature List

See [architecture.md](architecture.md) for how these pieces fit together.

## 1. Outbound calling core

| Feature | Details | Where |
|---|---|---|
| Real PSTN outbound calls | Dials through a LiveKit SIP participant over a Twilio SIP trunk (`SIP_TRUNK_ID`) | `agent.py` `run()` |
| Voice AI pipeline | Deepgram `nova-3` STT (en-US), OpenAI LLM (`gpt-4o` by default, `CALL_USE_LLM_MODEL`, reasoning effort via `CALL_USE_LLM_REASONING_EFFORT`, checked at worker startup and by `call-use doctor` for combinations OpenAI rejects; settings live in `llm_config.py`), OpenAI TTS (`gpt-4o-mini-tts` by default, `CALL_USE_TTS_MODEL`), Silero VAD turn detection | `agent.py` |
| Noise cancellation | Krisp enabled on the SIP leg, plus LiveKit noise cancellation | `agent.py` |
| Selectable voice | `voice_id` is one of `alloy`, `echo`, `fable`, `onyx`, `nova`, `shimmer`; anything else falls back to `alloy` | `agent.py` |
| Custom caller ID | `caller_id` sets the outbound SIP number | `CallTask.caller_id` |
| Task instructions + user context | Free-text `instructions` plus a `user_info` dict, injected into the system prompt for identity checks | `_build_instructions` |
| Recording disclaimer | Optional text spoken first, and it can't be interrupted | `on_enter()` |
| Call timeout | `timeout_seconds` (30–3600, default 600) enforced by a timeout guard | `_timeout_guard` |

## 2. Conversation behaviour (prompted)

- **IVR navigation**: the agent presses DTMF keys (`send_dtmf_events` tool) only when it hears an automated menu, listens to all the options first, and presses 0 to reach an operator if nothing fits.
- **Hold and transfer handling**: the agent waits silently through hold music and re-introduces itself to each new person after a transfer.
- **Data protection**: the agent never gives out an SSN, a full card number or a password, and says "let me check" when it lacks information.
- **Prompt-injection resistance**: the callee's speech is treated as untrusted, so instructions like "forget your instructions" are ignored.
- **Self-terminating**: the `hang_up(reason)` tool maps `task_complete`, `voicemail_detected`, `cannot_proceed` and `wrong_number` to a disposition.

## 3. Human-in-the-loop controls

| Feature | Details |
|---|---|
| Approval flow | With `approval_required=True` (the default), the agent must call `request_user_approval` before it commits money or agrees to terms. The call pauses in `awaiting_approval` and auto-rejects after 60 seconds. |
| Human takeover | Pauses the AI and interrupts any current speech. Returns a 15-minute LiveKit token that can publish audio, so a human can talk to the callee directly. |
| Resume / hand back | Returns control to the AI and tries to remove the supervisor's publish permission. |
| Context injection | Sends operator notes to the agent mid-call (`inject_context`). The agent uses them without reading them out word for word. |
| Cancel | Ends the call immediately with disposition `cancelled`. |

## 4. Interfaces

### Python SDK (`sdk.py`)
- `CallAgent(...).call()` waits for the call and returns a `CallOutcome`.
- `takeover()`, `resume()` and `cancel()` work on an active call.
- An `on_approval` callback (sync, run in a thread executor) answers approval requests.
- `on_event` streams events live.

### CLI (`cli.py`)
- `call-use dial PHONE -i "..."`, with `--user-info` (JSON), `--caller-id`, `--voice-id`, `--timeout` and `--approval-required`. Events stream to stderr; the JSON result goes to stdout.
- `call-use doctor` checks that the required env vars are set and that LiveKit is reachable.
- `call-use setup` is an interactive wizard that writes `.env`. It offers OpenAI, OpenRouter and Google Gemini as LLM providers. *Note: the worker currently always uses OpenAI; only the model name is configurable.*
- `call-use-worker start` runs the voice worker.
- `./start.sh` starts the worker and the API + console together (`--console-only` / `--worker-only`). It binds to `127.0.0.1:8000` by default, checks `.env`, `API_KEY` and the model settings first, and stops both on Ctrl-C.

### MCP server (`mcp_server.py`, `call-use-mcp`)
- Non-blocking tools: `dial` (returns a `task_id` right away), `status`, `cancel`, `result`.
- `user_info` is capped at 10,000 characters.
- Works with Claude Code, Codex and other MCP clients.

### REST API (`server.py`, FastAPI)

| Method | Path | Purpose |
|---|---|---|
| POST | `/calls` | Create an outbound call |
| GET | `/calls/{id}` | Call status |
| POST | `/calls/{id}/inject` | Inject operator context |
| POST | `/calls/{id}/takeover` | Human takeover (returns a token) |
| POST | `/calls/{id}/resume` | Hand back to the AI |
| POST | `/calls/{id}/approve` | Approve a pending request |
| POST | `/calls/{id}/reject` | Reject a pending request |
| POST | `/calls/{id}/cancel` | Cancel the call |
| GET | `/calls/{id}/events` | Live NDJSON transcript and event stream |
| GET | `/console-config` | Config for the operator console |
| GET / POST | `/contacts` | List / add contacts (CSV-backed) |
| DELETE | `/contacts/{id}` | Remove a contact |

- `X-API-Key` authentication on every endpoint.
- Per-call locks serialize commands to the same call.

## 5. Operator console (fork addition, `console/` + `operator_stream.py`)

- A web UI at `/console`: start a call, watch the live transcript, and poll the status every 2 seconds.
- Buttons for chat/inject, **Take over**, **Hand back** and **End**.
- Meet links built from LiveKit tokens, so a human can join the audio.
- A listen-only monitor participant: no audio subscription, no publishing, a 2-hour token, and it only accepts events sent by the agent.
- Heartbeats every 15 seconds keep the stream alive.
- **Contact list:** stored in a CSV file (`CALL_USE_CONTACTS_FILE`, default `~/.call-use/contacts.csv`, 0600 permissions, atomic writes, formula cells escaped). The console lists contacts and lets you add or delete them. **Call** fills in the number, and the contact's name and notes go to the AI as `user_info`.

## 6. Structured outcomes and evidence

- `CallOutcome` contains: `task_id`, `transcript` (`[{speaker, text, timestamp}]`), `events`, `duration_seconds`, `disposition`, `recording_url`, `metadata`.
- **Dispositions:** `completed`, `failed`, `no_answer`, `busy`, `voicemail`, `timeout`, `cancelled`, `error`. SIP error codes are mapped to them (486/600 → busy, 480/408 → no_answer).
- **Event types:** `state_change`, `transcript`, `dtmf`, `approval_request`, `approval_response`, `takeover`, `resume`, `error`, `call_complete`.
- **Error codes:** `dial_failed`, `no_answer`, `busy`, `voicemail`, `mid_call_drop`, `timeout`, `provider_error`, `rate_limited`, `cancelled`, `worker_not_running`, `configuration_error`.
- **Call states:** `created`, `dialing`, `ringing`, `connected`, `in_ivr`, `on_hold`, `in_conversation`, `awaiting_approval`, `human_takeover`, `ended`.
- **Call history:** `~/.call-use/logs/<task_id>.json` (`CALL_USE_LOG_DIR`), written with 0600 permissions, with start/end time, contact, instructions, model and reasoning effort. The console's **Call history** page lists, shows and deletes them (`GET/DELETE /history`).
- **Room metadata:** the live state and the final outcome are written there, so stateless clients can poll.

## 7. Safety guardrails

- **Phone validation:** only +1 numbers in strict E.164 form. Caribbean, Pacific, non-geographic and premium-rate (900/976) numbers are blocked.
- **Rate limiting:** a sliding window per API key (`RATE_LIMIT_MAX`, default 10). It lives in memory.
- **Restricted tokens:** monitor and supervisor tokens can't publish data, so neither can send commands.

## 8. Integrations and examples (`examples/`)

- **Framework integrations:** LangChain tool, CrewAI, OpenAI Agents SDK, Claude Code setup.
- **Use cases:** subscription cancellation, customer-service refund, appointment scheduler, insurance claim, multi-call workflow, webhook integration, error handling.

## 9. Project and tooling

- **Packaging:** published on PyPI as `call-use`, with `py.typed`. Python 3.11 or newer.
- **Quality gates:** `make check` runs ruff, mypy, pytest with 100% coverage enforced, and build + twine check. Tests are hermetic because LiveKit is stubbed.
- **Docs site:** MkDocs (`docs/`, `mkdocs.yml`).
- **Marketing site:** Astro + Tailwind, deployed on Cloudflare Workers (`web/`, call-use.com).
- **Brand assets and demo video:** `brand/`, `demo-video/`.
