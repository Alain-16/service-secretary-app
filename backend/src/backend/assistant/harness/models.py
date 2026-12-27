from openai import AsyncOpenAI
from pydantic_ai.models import Model
from pydantic_ai.models.fallback import FallbackModel
from pydantic_ai.models.openai import OpenAIResponsesModel, OpenAIResponsesModelSettings
from pydantic_ai.providers.openai import OpenAIProvider

from backend.platform.settings import Settings


def create_text_model(settings: Settings) -> Model:
    """Return the model for text, with a backup. It connects when an agent runs."""
    if settings.openai_api_key is None:
        raise RuntimeError("Set OPENAI_API_KEY in .env to use the agents")

    client = AsyncOpenAI(
        api_key=settings.openai_api_key.get_secret_value(),
        # Do not try the same model again. The backup is our second attempt, and a
        # customer is waiting.
        max_retries=0,
    )
    normal, backup = (
        OpenAIResponsesModel(
            name,
            provider=OpenAIProvider(openai_client=client),
            # By default, OpenAI keeps every request, so that you can look it up in
            # their website. Ours contain customers' details, so we say no.
            settings=OpenAIResponsesModelSettings(openai_store=False),
        )
        for name in (settings.text_model, settings.backup_model)
    )
    return FallbackModel(normal, backup)
