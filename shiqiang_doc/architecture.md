# call-use Architecture

call-use is built around a LiveKit room. Each phone call is its own room, and three kinds of participants share it: the AI worker, the phone callee (joined over SIP), and any clients that control or watch the call. Calls are started through the SDK, CLI, MCP server or REST API. All four only create a room and ask LiveKit to send a worker into it. From then on they steer the call with messages over room data channels and read its state from room metadata.

## Big picture

```mermaid
flowchart LR
    subgraph Control["Callers / control plane"]
        SDK["SDK (sdk.py)"]
        CLI["CLI (cli.py)"]
        MCP["MCP (mcp_server.py)"]
        REST["REST (server.py)"]
        Console["/console UI"]
        Console --> REST
    end

    subgraph LK["LiveKit Cloud"]
        Room["Room call-&lt;id&gt;<br/>participants:<br/>• call-use-agent-…<br/>• phone-callee<br/>• supervisor (opt)<br/>• monitor (opt)"]
        Meta[("room.metadata<br/>{state, agent_identity, approval_id, outcome}")]
    end

    subgraph Worker["Worker (call-use-worker)"]
        Entry["entrypoint → CallTask"]
        Agent["_LiveKitCallAgent.run()"]
        Session["AgentSession<br/>Deepgram STT nova-3<br/>OpenAI gpt-4o LLM<br/>OpenAI TTS · Silero VAD"]
        Evidence["EvidencePipeline"]
        Guard["timeout guard"]
        Entry --> Agent
        Agent --> Session
        Agent --> Evidence
        Agent --> Guard
    end

    Phone["Real phone"]
    Log[("~/.call-use/logs/&lt;task&gt;.json")]

    Control -- "create_room + create_dispatch" --> Room
    Control -- "data topic: backend-commands" --> Room
    Room -- "data topic: call-events" --> Control
    Control -. "poll" .-> Meta
    Room -- "job dispatch" --> Entry
    Room <-- "audio + data" --> Agent
    Agent -- "update metadata" --> Meta
    Agent -- "create_sip_participant" --> Twilio["Twilio SIP trunk"]
    Twilio <--> Phone
    Evidence --> Log
```

## Layers

### 1. Entry points

Four ways to start and steer a call. They share the same models and the same LiveKit protocol.

| Entry point | How it works | What it's for |
|---|---|---|
| `sdk.py` `CallAgent.call()` | Joins the room itself and listens on `call-events` until the call ends. Approvals go to your callback. | Python apps that want to wait for the outcome |
| `cli.py` | Wraps the SDK. Also has `doctor` (environment checks) and `setup` (setup wizard). | Use from a terminal |
| `mcp_server.py` | Four tools: `dial`, `status`, `cancel`, `result`. They return immediately, and the caller polls room metadata. | LLM agents such as Claude |
| `server.py` (FastAPI) | REST endpoints under `/calls/*`, an `X-API-Key` check, a rate limiter, and the `/console` web UI. | Remote callers and human operators |

### 2. LiveKit as the bus

The entry points never talk to the worker directly. They use three things the room provides:

- **Dispatch metadata** (once, at start): the serialized `CallTask` (phone number, instructions, `user_info`, approval settings, voice, timeout).
- **The `backend-commands` data topic** (control → agent): `takeover`, `resume`, `cancel`, `inject_context`, and approval responses.
- **The `call-events` data topic and room metadata** (agent → control): events and transcript lines stream on `call-events`. Room metadata holds the current `state`, `agent_identity` and `approval_id`, and the final `{disposition, outcome}` at the end. Metadata is what lets the polling clients (MCP and REST) work without staying connected.

### 3. The worker (`agent.py`)

This is a LiveKit Agents v1.4 process registered as `call-use-agent`.

- `entrypoint` turns the dispatch metadata into a `CallTask` and builds an `EvidencePipeline` and a `_LiveKitCallAgent`.
- `run()` calls `create_sip_participant` through `SIP_TRUNK_ID`; the trunk is Twilio, and the callee joins as `phone-callee`. It then starts an `AgentSession` (Deepgram STT → GPT-4o → OpenAI TTS, with Silero VAD deciding when a turn ends) and starts the timeout guard and the disconnect handler.
- **Tools the LLM can call:**
  - `send_dtmf_events` to press keys in phone menus
  - `hang_up(reason)`, where the reason determines the disposition (completed, voicemail or failed)
  - `request_user_approval`, only when approval is required; it blocks until a human answers or 60 seconds pass, then auto-rejects
- **State machine:** `created → connected ⇄ human_takeover`, `connected ⇄ awaiting_approval`, then `→ ended`. A takeover cancels any pending approval.
- **Concurrency:**
  - `_cmd_lock` keeps state transitions short and in order.
  - `_reply_lock` makes sure only one LLM reply is generated at a time.
  - Takeover calls `interrupt()` first, so a long reply can't block the handoff.
- **Teardown:** `finalize_and_publish` is the only exit path, and calling it twice is harmless. It is reached by hang-up, cancel, timeout or the callee disconnecting.

### 4. Evidence and outcome (`evidence.py`, `models.py`)

- `EvidencePipeline` timestamps every event and transcript line and fans them out to subscribers, which publish them on `call-events`.
- When the call ends it produces a `CallOutcome` (disposition, transcript, events, duration). It publishes the outcome, writes it to room metadata, and saves it to `~/.call-use/logs/<task_id>.json` with 0600 permissions.

### 5. Guardrails

- `phone.py` accepts only +1 numbers and blocks premium-rate and non-geographic ones.
- `rate_limit.py` keeps a sliding window per API key, in memory.
- With approval turned on, the prompt forbids the agent from committing money or agreeing to terms without asking first.

## Human in the loop (operator console)

```mermaid
flowchart LR
    Browser["Browser /console"] -- "REST" --> Server["server.py"]
    Server -- "backend-commands" --> Agent["agent"]
    Agent -- "call-events" --> Stream["operator_stream.py<br/>(listen-only room participant,<br/>keeps transcript and end events sent by the agent)"]
    Stream -- "NDJSON /events" --> Browser
```

- **Inject** sends an instruction mid-call; the agent adds it to the LLM's context.
- **Take over** pauses the AI and returns a 15-minute supervisor token that can publish audio, so the human talks to the callee directly. **Hand back** sends `resume` and tries to remove that publishing permission.
- **Monitor** tokens can only subscribe and last 2 hours.

## One call, start to finish

1. A client sends a `CallTask`. The phone number is validated and the rate limit checked.
2. The client creates the room and sends the dispatch request.
3. A worker picks up the job and dials over SIP.
4. The callee answers. The agent speaks the recording disclaimer, then the conversation loop runs. Events stream out, and commands come in.
5. The call ends through `hang_up`, cancel, timeout or the callee hanging up. `finalize_and_publish` writes the outcome to room metadata, the data channel and the log file.
6. The SDK returns the outcome. MCP and REST clients get it from `result` or `status`.

## Key design choice and trade-offs

The main design choice is that LiveKit is the only state store and message bus. The API servers hold almost no state, so any client that knows the room name can monitor or control a call.

The trade-offs:

- Nothing persists if a server restarts. The call registry and the rate limiter live only in memory.
- The agent doesn't check who sent a command. Any message on `backend-commands` is accepted; this is safe today only because the monitor and supervisor tokens can't publish data.
