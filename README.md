<div align="center">
  <img src="./docs/banner.svg" alt="Voice Receptionist AI — Inbound Phone Agent &amp; Live Call Control Plane" width="100%">

  <br><br>

  <img src="https://img.shields.io/badge/Python-3.12%2B-D97757?style=for-the-badge&logo=python&logoColor=191817" alt="Python 3.12+">
  <img src="https://img.shields.io/badge/FastAPI-ConversationRelay-5DA37E?style=for-the-badge" alt="FastAPI">
  <img src="https://img.shields.io/badge/Tests-96%2F96%20Passing-5DA37E?style=for-the-badge" alt="96/96 Tests Passing">
  <img src="https://img.shields.io/badge/shipcheck-100%2F100-8B9CD6?style=for-the-badge" alt="shipcheck 100/100">
</div>

---

# Voice Receptionist — AI Inbound Phone Agent

A production-grade, open-source demo of an AI inbound receptionist and lead qualifier.
Callers dial a real US phone number. The agent greets them, qualifies their project or
appointment need, supports barge-in (caller talks over the agent), runs real tool calls,
books appointments in SQLite, and streams every call event to a live Claude-dark minimalist web dashboard with an interactive horizontal workflow canvas.

For a quick local preview and setup walkthrough, see **[docs/how-to-use.md](./docs/how-to-use.md)**.

## Live Dashboard Screenshots

### 1. Active Call Workflow, Tool Latencies & SQLite Lead Booking (Sample Preview)
Displays the minimalist n8n-style horizontal workflow canvas (`Inbound Call` → `ConversationRelay` → `Voice Agent` + `Streaming LLM` → parallel `check_availability` / `book_appointment` / `lookup_faq` → `Live Hub`), live TTFT & turn metrics, grounded tool timing chips, rolling transcript, and atomic SQLite booking table.

![Voice Receptionist Active Call Workflow](./docs/screenshots/02-active-call-workflow.png)

### 2. Real-Time WebSocket Standby Mode
Zero-clutter Claude-dark standby view connected live over `WS /ws/dashboard` with clickable workflow node inspection.

![Voice Receptionist Live Standby View](./docs/screenshots/01-live-workflow-standby.png)

Stack: **Python 3.12**, **FastAPI**, **Twilio ConversationRelay** (speech-to-text and
text-to-speech on Twilio's side), **OpenAI-compatible LLM streaming**, **SQLite**,
vanilla JavaScript dashboard, Docker.

```
Caller ──phone──▶ Twilio number ──TwiML POST /twilio/voice──▶ our server returns TwiML
                                     │
                     ConversationRelay WebSocket  ws /ws/relay
                     ◀── setup, prompt, interrupt, dtmf, error
                     ──▶ text tokens {token, last, preemptible}
                                     │
                     FastAPI agent ──▶ LLM stream (timeout, retries, max_tokens)
                              │
                              ├─ check_availability(date)         → SQLite slots
                              ├─ book_appointment(...)            → SQLite + optional webhook
                              └─ lookup_faq(query)                → local FAQ JSON (grounded)
                                     │
                     DashboardHub ──▶ ws /ws/dashboard + GET /api/state + GET /
```

## What it does

- **Greets and qualifies callers.** Static system prompt, caller speech only ever sent as a
  separate `user` message (no prompt interpolation). Concise 1–3 sentence phone replies.
- **Handles barge-in.** Twilio `interrupt` and a new `prompt` cancel the in-flight turn,
  stop token streaming, record the partial reply as interrupted, and repair the tool history.
- **Real tools during the call:**
  - `check_availability(date)` reads open weekday slots from SQLite (09:00, 13:00, 16:00 in
    `BUSINESS_TIMEZONE`; past slots filtered out).
  - `book_appointment(name, email, slot, summary)` books inside a `BEGIN IMMEDIATE` transaction,
    blocks double bookings with a `UNIQUE` slot constraint, and POSTs the lead to
    `BOOKING_WEBHOOK_URL` if set (2 attempts, 5 s timeout; a webhook failure never loses the lead).
  - `lookup_faq(query)` searches `data/faq.json` and returns only stored answers. Unknown
    questions come back `grounded: false` with a note that forbids guessing prices.
- **Live dashboard (`GET /`)** shows active calls, status, rolling transcript, tool calls with
  timing, first-token and per-turn latency in ms, and booked leads. Pushed over
  `WS /ws/dashboard`; late joiners get a snapshot from `GET /api/state`.
- **Safe fallback speech.** If the LLM stalls (turn deadline), fails after retries, returns an
  empty reply, or raises mid-stream, the caller hears a short apology line and the call continues.

## Project layout

```
voice-demo/
├── app/
│   ├── main.py        FastAPI routes, TwiML webhook, signature check, WebSockets
│   ├── config.py      Settings from env vars / .env
│   ├── relay.py       ConversationRelay session: streaming, tools, barge-in, fallback
│   ├── llm.py         OpenAI-compatible streaming client (timeout, retries, token cap)
│   ├── tools.py       Tool schemas + ToolRunner (calendar, booking, FAQ, webhook)
│   ├── db.py          SQLite slots and appointments
│   ├── faq.py         Local grounded FAQ search
│   ├── dashboard.py   In-memory call state + WebSocket fan-out
│   ├── prompts.py     Static system prompt and fallback lines
│   └── static/index.html   Live dashboard (no build step, no CDN)
├── data/faq.json      Sample knowledge base (replace with your own)
├── tests/             96 offline tests (pytest and unittest)
├── .env.example       Every config key, zero real secrets
├── Dockerfile         python:3.12-slim, non-root USER app, healthcheck
├── requirements.lock  Exact pinned dependencies (50 packages)
├── .github/workflows/ci.yml
├── HACKATHON_PITCH.md     3-minute Devpost demo script (Voice AI Agent track)
└── CLIENT_DEMO_SCRIPT.md  60-second pitch to dial the live number
```

## Quick start (Windows PowerShell 5.1)

```powershell
Set-Location E:\Bounty_Hunt\voice-demo
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.lock
Copy-Item .env.example .env
notepad .env
```

Fill these values in `.env`:

| Key | What to put |
|---|---|
| `LLM_API_KEY` | Your OpenAI key (or any OpenAI-compatible provider key + `LLM_BASE_URL`) |
| `TWILIO_AUTH_TOKEN` | Twilio Console → Account → Auth Token (not the Account SID) |
| `PUBLIC_BASE_URL` | ngrok HTTPS URL from step 2 below, no trailing slash |

Start the server:

```powershell
Set-Location E:\Bounty_Hunt\voice-demo
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000` for the dashboard. `http://127.0.0.1:8000/healthz` returns `{"status":"ok"}`.

Note: without `LLM_API_KEY`, the app still boots, answers with fallback speech, and shows the
warning in the log. That is intended, not an error.

## 5-minute ngrok + Twilio ConversationRelay setup

1. **Start the local server** (previous section) on port 8000.
2. **Start ngrok** in a second PowerShell window (install from ngrok.com and run
   `ngrok config add-authtoken <YOUR_TOKEN>` once):

   ```powershell
   ngrok http 8000
   ```

   Copy the `https://....ngrok-free.app` URL it prints.
3. **Set `.env`** so `PUBLIC_BASE_URL=https://YOUR-URL.ngrok-free.app` (no trailing slash, no
   `/twilio/voice`). Keep `VALIDATE_TWILIO_SIGNATURE=true` and make sure `TWILIO_AUTH_TOKEN`
   is filled. Restart uvicorn so it reloads `.env`.
4. **Point your Twilio number at the webhook.** In the Twilio Console open
   **Phone Numbers → Manage → Active numbers → your number → Voice Configuration**:
   - "A call comes in" → **Webhook** → `https://YOUR-URL.ngrok-free.app/twilio/voice`
   - Method: **HTTP POST** → Save.
   - You need a Twilio number that supports Voice (a trial account works; verify your own
     caller ID in the trial console, or upgrade to call from any phone).
5. **Call the number.** You hear the greeting, speak naturally, interrupt the agent mid-sentence,
   ask "how much does a project cost?", ask for a slot, then book it. Watch the dashboard on
   `http://127.0.0.1:8000`: status, transcript, tool calls and latency update live, and the lead
   appears under Booked leads.

Signature check: Twilio signs each `POST /twilio/voice` with `X-Twilio-Signature`. When
`VALIDATE_TWILIO_SIGNATURE=true`, the server checks the signature against
`PUBLIC_BASE_URL + /twilio/voice` and rejects bad or missing signatures with HTTP 403. If
`TWILIO_AUTH_TOKEN` is empty while validation is on, the webhook returns HTTP 503 with a clear
message instead of silently accepting unsigned calls. For local webhook experiments only, set
`VALIDATE_TWILIO_SIGNATURE=false`.

Checklist when a call does not reach the server:

- `PUBLIC_BASE_URL` matches the exact ngrok host Twilio calls (no trailing slash). A mismatch
  gives HTTP 403 "Invalid Twilio signature".
- Twilio Console → **Monitor → Logs → Errors** shows the request result and any Twilio error.
- Uvicorn logs show `call_started` only after Twilio opens `wss://.../ws/relay`. If TwiML fails,
  the log line shows why.

## Configuration reference

| Variable | Default | Notes |
|---|---|---|
| `PUBLIC_BASE_URL` | empty | Public HTTPS base URL for TwiML and signature checks |
| `BUSINESS_NAME` | `Northstar Studio` | Shown in prompt context |
| `BUSINESS_TIMEZONE` | `America/New_York` | Used for "now" checks when listing open slots |
| `DATABASE_PATH` | `data/agent.db` | SQLite file (created on first start) |
| `FAQ_PATH` | `data/faq.json` | Local FAQ list |
| `WELCOME_GREETING` | sample greeting | Spoken by Twilio ConversationRelay at answer |
| `LLM_API_KEY` | empty | LLM key (never hardcoded) |
| `LLM_BASE_URL` | empty | Optional OpenAI-compatible endpoint |
| `LLM_MODEL` | `gpt-4o-mini` | Model name |
| `LLM_TIMEOUT_SECONDS` | `8` | Per-request timeout passed on every LLM call |
| `LLM_MAX_TOKENS` | `220` | Hard output cap on every LLM call |
| `LLM_MAX_RETRIES` | `2` | Retries only before any token was spoken |
| `TURN_DEADLINE_SECONDS` | `14` | Whole-turn deadline; then fallback speech |
| `MAX_TOOL_ROUNDS` | `3` | Max tool rounds per caller turn |
| `RELAY_TTS_PROVIDER`, `RELAY_VOICE` | empty | Optional TwiML overrides (Twilio voices default) |
| `TWILIO_AUTH_TOKEN` | empty | Used only for webhook signature validation |
| `VALIDATE_TWILIO_SIGNATURE` | `true` | Reject unsigned or tampered Twilio webhooks |
| `BOOKING_WEBHOOK_URL` | empty | Optional JSON POST on each confirmed booking |
| `WEBHOOK_TIMEOUT_SECONDS` | `5` | Booking webhook timeout |

## Testing (offline, no keys, no network)

Tests mock Twilio WebSocket frames, the LLM stream, and HTTP webhooks with `httpx.MockTransport`.

```powershell
Set-Location E:\Bounty_Hunt\voice-demo
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\python.exe -m unittest discover -s tests -t . -v
```

Result on 2026-12-28: **96 tests pass** (and 8 subtests) in about 5 seconds, under both runners.

Coverage highlights:

- `test_config.py` — env parsing, `.env` precedence, config warnings.
- `test_db.py` — slot seeding, weekend skip, past-slot filtering, transactions, double booking.
- `test_tools.py` — all three tools, Pydantic argument checks, webhook delivered/failed/error.
- `test_llm.py` — streaming, tool-call deltas, timeout/5xx retries, 400 no-retry, barge-in,
  no retry after tokens spoken, cancel during backoff.
- `test_relay.py` — setup/prompt/tool rounds, booking event, barge-in cancels and repairs history,
  fallback on timeout/unavailable/mid-stream failure/empty reply, close and cleanup.
- `test_dashboard.py` — snapshots, caps, queue overflow, pruning, unsubscribe.
- `test_api.py` — dashboard page, health, TwiML escaping, signature 200/403/503 paths.
- `test_ws.py` — real TestClient WebSocket flow: setup → tool booking → answer → dashboard
  push → disconnect ends call; bad JSON frame; fallback speech.

## Production hardening

- Explicit `timeout` and `max_tokens` on every LLM call; client retries disabled so retry logic
  is visible and testable (retries only before tokens are spoken).
- Whole-turn deadline via `asyncio.timeout` with a spoken fallback line.
- Twilio request signature validation toggle (`VALIDATE_TWILIO_SIGNATURE`); fail-closed 503 when
  the token is missing.
- Parameterized SQL everywhere; atomic booking transaction; webhook failure cannot lose a lead.
- Non-root Docker user (`USER app`) and a container healthcheck.
- Prompt-injection guard: static prompt, caller text never interpolated into instructions,
  FAQ answers only from the local file, no prices invented.
- Secrets only from environment variables; `.env` is gitignored; `.env.example` holds placeholders.
- No wildcard CORS, no `eval`/`exec`, no `shell=True`.

## Latency notes

Streaming starts the moment the first LLM token arrives, so the caller hears speech before the
full reply is generated; tokens are marked `preemptible: true` so Twilio can drop queued speech
on barge-in. The dashboard shows measured **first-token ms** and **last-turn total ms** for every
turn. The <1 s first-token target depends on your LLM provider, network path, and Twilio
region, so measure it on your own line with the dashboard instead of trusting a claim from
this README.

## Run with Docker

```powershell
Set-Location E:\Bounty_Hunt\voice-demo
docker build -t voice-receptionist .
docker run --rm -p 8000:8000 --env-file .env voice-receptionist
```

The image runs as the unprivileged `app` user, installs only `requirements.lock`, and includes
the healthcheck on `/healthz`. The SQLite file lives inside the container at `data/agent.db`;
mount a volume (`-v voice-data:/app/data`) if you want bookings to survive container removal.

## Shipcheck self-audit

Command run from `E:\Bounty_Hunt\voice-demo`:

```powershell
python E:\Bounty_Hunt\revenue-sprint\audit-kit\shipcheck.py . --exclude tests
```

Result on 2026-12-28: **100/100, 0 findings** (Ship-ready), 22 scanned files, about 3,000 LOC.
`audit_report.html` and `audit_summary.md` are generated by shipcheck and gitignored.

Note: `--exclude tests` hides the deliberately fake keys and test doubles in the test suite from
the production-code checks. Never put real keys in tests.

## Honest limits (demo scope)

- The dashboard hub and active-call state live in one process. Run a single uvicorn worker, or
  move state to Redis for multi-worker deployment.
- SQLite is a single-node file database; use Postgres for concurrent production traffic.
- `GET /` and `WS /ws/dashboard` have no login. Do not expose the dashboard publicly without
  adding auth or a tunnel-only rule.
- `WS /ws/relay` does not authenticate Twilio; ConversationRelay WebSockets are not signed.
  Treat the URL as private, and add a shared secret query parameter before real production data.
- Twilio trial accounts can call only verified numbers. ConversationRelay availability and
  per-minute pricing depend on your Twilio account and region; check the Twilio Console.
- `data/faq.json` holds sample prices and policies for a fictional studio. Replace them before
  using this for a real business.
- The system prompt asks the model not to reveal instructions, but LLM guardrails are not a
  security boundary. Do not put secrets or sensitive data in prompts.
- Add a `LICENSE` file (for example MIT) before you publish this repo.
