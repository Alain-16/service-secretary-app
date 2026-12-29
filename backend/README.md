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

## Check your work

Run these before every commit. PostgreSQL must be running.

- `uv run pytest` runs all tests, in a separate test database. It also checks
  the architecture's import rules.
- `uv run pytest tests/test_examples.py --real-models` tries the agents' examples
  with OpenAI. It costs money. Do this after you change an agent or a model, and
  commit `passed.json`. Until then, the normal tests fail.
- `uv run ruff check` finds mistakes, and `uv run ruff format` tidies the code.

## Project structure

| Path                             | Purpose                                      |
| -------------------------------- | -------------------------------------------- |
| `src/backend/entrypoints/`       | Starts each process and connects its parts   |
| `src/backend/platform/`          | What every area needs: settings, database and logs |
| `src/backend/platform/identity/` | Users and login                              |
| `src/backend/platform/events/` | Events: how modules tell each other what happened |
| `src/backend/business_setup/` | The rulebook, the client's documents (read with OCR if they are scans), and what the owner lets the agents do |
| `src/backend/control/` | The gateway: checks and records every action. `approvals/` lets a person decide about the ones that wait, `exceptions/` lists the problems that need a person, `runs/` records what every agent did and cost, and `workflows/` runs the timers |
| `src/backend/channels/` | Conversations with customers, and the messages that the receptionist takes for the owner |
| `src/backend/assistant/` | The AI agents. `agents/` has the receptionist, which answers customers. `subagents/` has the agents that read documents, `harness/` is the code that every agent runs in, and with which agents ask each other for help. `evals/` has examples that every agent must pass |
| `migrations/`                    | Changes to the database structure, in order  |
| `tests/` | Tests. `conftest.py` prepares the test database, and `sample_draft.json` is an example company |

Code flows one way: `entrypoints` uses `channels`, which uses `assistant`, which
uses `control`, which uses `business_setup`, which uses `platform`, never the
other way round. An area may import only the
`contract.py` of another area.
