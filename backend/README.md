# Service Secretary: backend

An AI secretary for service businesses. Each client has its own server.
The full design is in `../docs/technical-architecture.md`.

## Start it on your computer

1. Copy `.env.example` to `.env` and set the password in both lines.
2. `docker compose up -d --wait` starts PostgreSQL.
3. `uv run alembic upgrade head` creates the tables.
4. `uv run python -m backend.entrypoints.create_owner` creates the first owner.
5. `uv run fastapi dev` starts the API. Check http://localhost:8000/health
6. `uv run python -m backend.entrypoints.worker` starts the worker, in a second
   terminal. It delivers events between the parts of the app.

## Connect the teams' calendars

Visits are kept only in Google Calendar. Each team has its own calendar. Our app has its
own Google address, and the owner shares the calendars with it.

1. In [Google Cloud](https://console.cloud.google.com), create a project and turn on the
   Google Calendar API.
2. Create a service account. It needs no roles. Under Keys, create a JSON key.
3. Keep that file outside this project. It is as secret as a password. Put its full path in
   `.env` as `GOOGLE_CALENDAR_KEY`, and restart the API.
4. Share each calendar with the address of the service account, with the permission "Make
   changes to events".
5. `POST /teams` adds a team with its name and calendar ID. It says what is wrong if we
   cannot write in that calendar.
6. `PUT /booking-settings` sets how long a visit takes, including the drive.
7. `GET /free-times` shows the times that customers can book.
8. Give the receptionist the permissions `reserve_appointment`, `reschedule_appointment`
   and `cancel_appointment`. Without them, every booking or change waits for the owner's
   approval.

Restart the API and the voice process after a change in `.env`.

## Answer real phone calls

You need a Twilio account with a phone number.

1. `cloudflared tunnel --url http://localhost:8001` gives your computer a public
   address. It is a new address every time you start it.
2. Set `VOICE_URL` (that address), `TWILIO_ACCOUNT_SID` and `TWILIO_AUTH_TOKEN` in
   `.env`.
3. `uv run uvicorn backend.entrypoints.voice:app --port 8001` starts the voice process.
4. In Twilio, open your number. At "A call comes in", choose Webhook and HTTP POST, and
   fill in the public address followed by `/calls/incoming`.

An owner or administrator finds the calls at `GET /calls`, with a summary and what OpenAI
cost. If somebody must call back, it is also in `GET /owner-messages`. The worker writes the
summary, so it must be running. Calls through `tests/try_call.py` get no summary.

### Let the receptionist answer text messages

1. Set `TWILIO_PHONE_NUMBER` in `.env`, for example `+12505550100`. Restart the API, the
   worker and the voice process.
2. In Twilio, open your number. At "A message comes in", choose Webhook and HTTP POST, and
   fill in the public address followed by `/texts/incoming`.
3. Give the receptionist the permission `send_confirmation`. Without it, every confirmation
   waits for the owner's approval.

The voice process receives the texts, and the worker answers them. `GET /texts` shows the
customers. A text to a phone in the United States needs a registration (A2P 10DLC). In
Canada, a verified toll-free number is the safest way to get through the filters.

### Let the receptionist connect callers with a person

1. Publish a rulebook with a timezone and opening hours.
2. An owner allows it: `POST /permissions` with
   `{"action": "transfer_call", "agent": "receptionist"}`.
3. Choose who is called: `PUT /transfer-numbers` with
   `{"office": "+12505550101", "urgent": "+12505550102"}`. "office" is called during
   opening hours, "urgent" outside them and only if it is urgent.

Never use a number that is forwarded to the receptionist, because she would call herself.

### If our server does not answer

This part must be at Twilio, because it has to work without us. In Twilio, make a TwiML
Bin with the text below, and choose it at your number under "Primary handler fails".

```xml
<Response>
  <Say>One moment please, I will try to connect you with a person.</Say>
  <Dial timeout="20">+12505550101</Dial>
  <Say>If you could not talk with anybody, please call again in a few minutes. If you are in danger, hang up and call the emergency services.</Say>
</Response>
```

## Check your work

Run these before every commit. PostgreSQL must be running.

- `uv run pytest` runs all tests, in a separate test database. It also checks
  the architecture's import rules.
- `uv run pytest tests/test_examples.py --real-models` tries the agents' examples
  with OpenAI. It costs money. Do this after you change an agent or a model, and
  commit `passed.json`. Until then, the normal tests fail.
- `uv run python tests/try_call.py` lets you talk with the receptionist through your
  microphone. It costs about 7 cents a minute. Use headphones.
- `uv run ruff check` finds mistakes, and `uv run ruff format` tidies the code.

## Project structure

| Path                             | Purpose                                      |
| -------------------------------- | -------------------------------------------- |
| `src/backend/entrypoints/`       | Starts each process and connects its parts   |
| `src/backend/platform/`          | What every area needs: settings, database and logs |
| `src/backend/platform/identity/` | Users and login                              |
| `src/backend/platform/events/` | Events: how modules tell each other what happened |
| `src/backend/business_setup/` | The rulebook, the check that a document really proves its rules (`proof.py`, and `tables.py` for prices in tables), the voice of the receptionist (`characters.py`), who can take over a call (`transfer_numbers.py`), the client's documents (read with OCR if they are scans), and what the owner lets the agents do |
| `src/backend/control/` | The gateway: checks and records every action. `approvals/` lets a person decide about the ones that wait, `exceptions/` lists the problems that need a person, `runs/` records what every agent did and cost, `booking.py` tells the agents which times are free and what was booked, and `workflows/` runs the timers |
| `src/backend/operations/scheduling/` | Booking: the teams (`teams.py`), what the owner chose (`booking_settings.py`), the times that we can offer (`free_times.py`), booking a visit (`visits.py`), moving and cancelling one (`changes.py`), and what we need from any calendar (`ports.py`) |
| `src/backend/integrations/google_calendar/` | The only code that knows Google Calendar |
| `src/backend/channels/` | Conversations with customers, in writing and on the phone (`calls.py`, `after_call.py` for the summary, `voice/` for the sound, and `messaging/` for text messages), and the messages that the receptionist takes for the owner |
| `src/backend/assistant/` | The AI agents. `agents/` has the receptionist, which answers customers in writing and on the phone. `subagents/` has the agents that read documents and summarize calls, `harness/` is the code that every agent runs in, and with which agents ask each other for help. `evals/` has examples that every agent must pass |
| `migrations/`                    | Changes to the database structure, in order  |
| `tests/` | Tests. `conftest.py` prepares the test database, and `sample_draft.json` is an example company |

Code flows one way: `entrypoints` uses `channels`, which uses `assistant`, which
uses `control`, which uses `business_setup`, which uses `platform`, never the
other way round. An area may import only the
`contract.py` of another area.
