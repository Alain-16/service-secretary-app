from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_ignore_empty=True,
        extra="ignore",
    )

    database_url: SecretStr

    public_url: str = "http://localhost:8000"

    # Google login is optional. Without these two values it stays switched off.
    google_client_id: str | None = None
    google_client_secret: SecretStr | None = None

    text_model: str = "gpt-6.2-sol"
