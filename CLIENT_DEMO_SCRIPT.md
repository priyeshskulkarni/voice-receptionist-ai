# CLIENT DEMO SCRIPT — 60-second pitch to dial the live number

Use this with prospects who own a service business, clinic, studio, or agency. Replace every
`[BRACKET]` before you send. Keep claims limited to what you can show.

## Before you send

- [ ] Deploy the demo on a public URL (Fly.io, Render, Railway, a VPS, or your own PC with a
      stable tunnel) and connect a Twilio US number with ConversationRelay.
- [ ] Set `BUSINESS_NAME`, `WELCOME_GREETING`, and `data/faq.json` to the prospect's industry or
      to your own studio. Use real, honest sample answers.
- [ ] Keep `VALIDATE_TWILIO_SIGNATURE=true` and set `TWILIO_AUTH_TOKEN`, `LLM_API_KEY`,
      `PUBLIC_BASE_URL`.
- [ ] Check that the number answers, books a slot, and shows the lead on the dashboard.
- [ ] Add a recording disclosure if calls are recorded, and write a one-line privacy note:
      what you store (name, email, slot, summary) and how long you keep it.
- [ ] Set up a booking webhook (`BOOKING_WEBHOOK_URL`) if you want leads emailed to you.
- [ ] Know your costs: Twilio phone number + ConversationRelay minutes + LLM tokens. Never say
      "free to run".

## The 60-second script (say this on a Loom, a call, or a voicemail)

> "Hi [NAME], this is Priyesh. I build AI phone agents, and I want you to call one right now:
> **[YOUR_TWILIO_NUMBER]**.
>
> It answers in one ring, talks like a receptionist, and you can interrupt it mid-sentence.
> Ask it your prices, ask what times are open this week, then book a slot. It checks a real
> calendar, writes the booking to a database, and shows the lead on a live dashboard.
>
> Everything you hear is a real phone call on Twilio ConversationRelay. No hold music, no
> script tree.
>
> If you want that for [COMPANY], answering after hours and booking jobs while you sleep, I can
> set it up for your calendar and your FAQs. I have one setup slot this week. Call the number,
> then reply with the time you booked and I will show you the dashboard."

Word count is about 140, which is 55–60 seconds at a calm phone pace.

## 60-second variant for DM / email (short text + link)

> Subject: Call this number and try to break my AI receptionist
>
> Hi [NAME],
>
> I built an AI phone agent for service businesses. Dial **[YOUR_TWILIO_NUMBER]** and try it:
> interrupt it, ask your pricing questions, ask for open times this week, and book a 30-minute
> intro slot.
>
> It checks a real calendar, saves the booking, and streams the call to a live dashboard. If
> you like it, I can set it up for [COMPANY] with your FAQs and calendar this week.
>
> 60-second demo video: [LOOM_LINK]
> Dashboard screenshot: [SCREENSHOT_LINK]
>
> Priyesh

## What a good demo call looks like (test this path before sending)

1. Prospect dials. Agent greets with the business name and offers help.
2. Prospect asks a pricing or service question. Agent answers from the FAQ file only. If the
   question is outside the FAQ, agent says a team member will confirm; no invented price.
3. Prospect interrupts mid-answer. Agent stops and listens.
4. Prospect asks for a slot. Agent calls `check_availability` and offers real open times.
5. Prospect gives name, email, and confirms a slot. Agent calls `book_appointment`, reads back
   the appointment ID, and says a calendar invite will arrive by email.
6. You show the dashboard: lead row, tool calls with timing, first-token latency in ms.

## Follow-up after they call

```text
Subject: Your [COMPANY] demo call

Hi [NAME],

Thanks for calling the demo line. You booked [SLOT] in the live calendar. I saw the lead land
in the dashboard, tool call and all.

If you want this on your number, I need three things:
1. Your open hours and slot length (for example 30 minutes, 9 to 5).
2. Your top 10 caller questions and your real answers (prices included, or say "quote later").
3. Where a booking should go: email, Google Calendar, or your CRM webhook.

Setup takes 3 to 5 working days. The build is $[PRICE] with 50% upfront.

Priyesh
```

## Rules that keep you out of trouble

- Only dial in a prospect's presence if they agreed to a demo call.
- Do not publish a prospect's call, transcript, or lead data. Keep the dashboard private.
- Do not claim live booking with a real calendar you have not connected. The demo books into
  its own SQLite calendar; for a client, connect their real calendar first or say clearly
  that the demo calendar is separate.
- If the demo line is down, say so and reschedule; do not fake a recording as a live call.
- Check Twilio's rules and local law for call recording and consent before you record anything.
