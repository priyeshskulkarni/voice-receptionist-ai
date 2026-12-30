# How to Use Voice Receptionist AI (Complete Setup & Demo Guide)

## 1. Local Quick Start (Zero Twilio Account Needed for Dashboard Preview)

```powershell
git clone https://github.com/priyeshskulkarni/voice-receptionist-ai.git
cd voice-receptionist-ai
uv sync --extra dev
copy .env.example .env
uv run uvicorn app.main:app --reload --port 8005
```

Open **`http://127.0.0.1:8005`** in your browser:
1. Inspect the **Voice Agent Workflow Canvas** (`Inbound Call` -> `ConversationRelay` -> `Voice Agent` + `Streaming LLM` -> parallel `check_availability`, `book_appointment`, `lookup_faq` -> `Live Hub`).
2. Click any node on the canvas to read its architectural contract.
3. Click **Preview Sample Call** to inspect a simulated live transcript, tool latency chips, TTFT metrics, and booked lead in the SQLite table without dialing Twilio.

## 2. Connecting Live Twilio Phone Calls

Set the following values in `.env`:

```env
LLM_API_KEY=<your-openai-compatible-api-key>
LLM_MODEL=gpt-4o-mini
PUBLIC_BASE_URL=https://<your-public-https-domain>
TWILIO_AUTH_TOKEN=<your-twilio-auth-token>
VALIDATE_TWILIO_SIGNATURE=true
```

Point your Twilio phone number's **Voice Webhook (`A Call Comes In`)** to `POST https://<your-public-https-domain>/twilio/voice`.

## 3. Running Tests & Docker

```powershell
# Run full 96-test suite
uv run pytest -v

# Build & run container
docker build -t voice-receptionist-ai .
docker run -p 8000:8000 --env-file .env voice-receptionist-ai
```
