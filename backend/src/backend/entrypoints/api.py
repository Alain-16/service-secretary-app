from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response, status

from backend.platform.database import create_database_engine, is_database_reachable
from backend.platform.settings import Settings


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:

    settings = Settings()

    app.state.engine = create_database_engine(settings.database_url.get_secret_value())

    yield

    await app.state.engine.dispose()

app = FastAPI(title="service Secretary API", lifespan=lifespan)

@app.get("/health")
async def check_health(request: Request, response: Response) -> dict[str, str]:

    if await is_database_reachable(request.app.state.engine):
        return {"status": "ok"}

    response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return {"status":"unavailable"}
