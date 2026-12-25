# Service Secretary: backend

An AI secretary for service businesses. Each client has its own server.
The full design is in `../docs/technical-architecture.md`.

## Start it on your computer

1. Copy `.env.example` to `.env` and set the password in both lines.
2. `docker compose up -d --wait` starts PostgreSQL.
3. `uv run alembic upgrade head` creates the tables.
4. `uv run fastapi dev` starts the API. Check http://localhost:8000/health

## Project structure

| Path                             | Purpose                                      |
| -------------------------------- | -------------------------------------------- |
| `src/backend/entrypoints/`       | Starts each process and connects its parts   |
| `src/backend/platform/`          | What every area needs: settings and database |
| `src/backend/platform/identity/` | Users and login                              |
| `migrations/`                    | Changes to the database structure, in order  |

Code flows one way: `entrypoints` uses `platform`, never the other way round.
