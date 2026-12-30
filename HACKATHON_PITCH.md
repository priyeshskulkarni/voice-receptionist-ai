# HACKATHON PITCH — 3-minute Devpost demo script

**Track:** Twilio Voice AI Hackathon — Voice AI Agent
**Project:** Voice Receptionist — AI Inbound Phone Agent
**Format:** 3-minute screen recording with live phone audio (Loom, OBS, or QuickTime + speaker
audio). Keep the dashboard and the phone on screen together.

Before you record:

- [ ] Run the ngrok + Twilio setup from `README.md`. Dial the line once to warm it up.
- [ ] Open the dashboard at `http://127.0.0.1:8000` at full screen, window about 1280 px wide.
- [ ] Set `LLM_MODEL` to your fastest model. Run 2 test calls and note your real first-token ms
      from the dashboard. Use your measured value in the script; never invent a number.
- [ ] Check that your booking webhook (if used) is quiet, so you do not show a private URL.
- [ ] Record with a clean screen: close personal tabs, notifications off, no API keys on screen.
- [ ] Speak from the caller side on speakerphone, or record a second person dialing in.
- [ ] Start with a fresh dashboard (no old calls), then delete the `data/agent.db` file and
      restart the server if you want an empty Booked leads table for the recording.

---

## Script (target 2:50, hard stop 3:00)

### 0:00–0:20 — Hook (show the phone and the dashboard side by side)

**Voiceover:** "When a customer calls a small business after hours, they usually get voicemail.
Businesses lose that lead. I built a voice agent that answers a real US phone number, qualifies
the caller, and books a real appointment before they hang up. This is a live call on Twilio
ConversationRelay."

### 0:20–0:45 — What it is (quick cut to architecture diagram or README stack line)

**Voiceover:** "Twilio ConversationRelay handles the phone audio, speech-to-text, and
text-to-speech. My FastAPI server receives live transcription over a WebSocket, streams tokens
from an LLM, and runs three real tools during the call: check the calendar in SQLite, book an
appointment, and search a local FAQ so the agent never invents prices. Every call event is
pushed to this live dashboard."

### 0:45–2:15 — Live demo (dial the number on camera)

Dial your Twilio number with the phone on speaker. Follow this flow:

1. **Greeting + qualify (0:45–1:05)**
   - Agent: "Hi, thanks for calling Northstar Studio! ..."
   - You: "Hi, I need an AI phone agent for my dental clinic. What does something like that cost?"
   - Expected: the agent calls `lookup_faq` and answers with the stored FAQ answer (pricing
     from the knowledge base only). Point at the tool chip and the transcript updating on the
     dashboard.
2. **Barge-in (1:05–1:20)**
   - While the agent is still talking, interrupt: "Wait, do you have anything tomorrow morning?"
   - Expected: Twilio sends `interrupt`, the server cancels the in-flight turn, stops streaming,
     and answers the new question. The dashboard shows the interrupted tag and the next turn.
3. **Real calendar tool (1:20–1:40)**
   - Agent replies with real open slots from SQLite onClick `check_availability`.
   - Pick the first slot it offers. Give your name and email when asked.
4. **Booking (1:40–2:00)**
   - Confirm the read-back: name, email, slot. Agent calls `book_appointment`.
   - Expected: the agent reads the appointment ID; the lead appears under Booked leads on the
     dashboard; the `book_appointment` chip shows `ok` and ms; if your webhook is on, mention
     "the booking also fired a JSON webhook."
5. **Latency (2:00–2:15)**
   - Point at the First token metric: "This call measured [YOUR_MEASURED_MS] ms to first token
     on this line. The dashboard shows it live for every turn." Say your real number only.

### 2:15–2:40 — Production quality (cut to the repo README or editor)

**Voiceover:** "This is built like a product, not a prompt demo. Every LLM call has an explicit
timeout, a retry policy that only retries before any speech, a token cap, and safe fallback
speech if the model stalls. Twilio webhook signatures are validated and fail closed. SQLite
bookings run in a transaction and cannot double-book. The Docker container runs as a non-root
user. The test suite runs fully offline with mocked Twilio frames, LLM streams, and webhooks:
96 tests pass under pytest and unittest, and the repo scores 100 out of 100 on the shipcheck
production-readiness audit."

### 2:40–3:00 — Close

**Voiceover:** "Try it yourself. The repo link is in the submission, setup takes about five
minutes with ngrok and a Twilio number. Next I want to add SMS confirmations, a real calendar
sync, and call recording consent. Thanks for watching."

End on the dashboard with the new lead visible.

---

## Timing table

| Time | Beat | On screen |
|---|---|---|
| 0:00–0:20 | Hook + problem | Phone + dashboard |
| 0:20–0:45 | How it works | Diagram or README stack |
| 0:45–1:05 | Greet + grounded pricing answer | Tool chip `lookup_faq` |
| 1:05–1:20 | Barge-in mid-sentence | Interrupted line + new turn |
| 1:20–1:40 | Availability from SQLite | Tool chip `check_availability` |
| 1:40–2:00 | Booking + lead appears | Tool chip `book_appointment`, Booked leads |
| 2:00–2:15 | Measured latency | First token ms metric |
| 2:15–2:40 | Hardening + tests + audit | README / test output |
| 2:40–3:00 | Close + next steps | Dashboard with lead |

## Devpost submission fields (draft)

- **Inspiration:** Small service businesses miss calls after hours and lose booked work. Most
  "AI phone" demos stop at chatting and never touch a real calendar.
- **What it does:** Answers a real US number, qualifies callers, supports interruption, runs
  calendar, booking and FAQ tools, and shows every call live on a dashboard.
- **How we built it:** Python 3.12, FastAPI, Twilio ConversationRelay WebSocket, OpenAI-compatible
  streaming chat completions, SQLite, WebSockets, vanilla JS dashboard, Docker.
- **Challenges we ran into:** Clean barge-in (cancelling streams and repairing tool-call history),
  keeping first-token latency low, and making Twilio webhook signature checks fail closed
  without breaking local development. Mention any real issue you hit while recording.
- **Accomplishments we are proud of:** Real SQLite bookings with double-booking protection,
  grounded FAQ answers with no invented prices, offline test suite, 100/100 shipcheck audit.
- **What we learned:** Phone agents need explicit deadlines and fallbacks; streaming tokens and
  preemptible speech matter more than prompt wording for perceived latency.
- **What is next:** SMS confirmations, Google Calendar sync, multi-tenant FAQ, dashboard auth,
  Postgres + Redis for multi-worker deployment.
- **Built with:** python, fastapi, twilio, conversationrelay, websockets, sqlite, docker, openai

## Recording and honesty rules

- Show only what actually happens on camera. If a tool fails on a take, keep it and explain, or
  re-record; never fake dashboard events.
- Use your measured first-token latency. Do not claim "<1 second" unless the dashboard shows it.
- If you record the call audio, tell the other person the call is being recorded.
- Do not show `.env`, API keys, or Twilio tokens in the video or screenshots.
- Check the hackathon rules on existing code and on public repos before you submit, and link
  the repo only after you add a license.
