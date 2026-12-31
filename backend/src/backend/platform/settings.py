from pydantic import FilePath, SecretStr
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

    # The key file of our own Google address, to read and write the teams' calendars.
    google_calendar_key: FilePath | None = None

    # The agents need a key from platform.openai.com. The rest works without it.
    openai_api_key: SecretStr | None = None
    # A cheaper or better model is one line in .env: TEXT_MODEL=...
    text_model: str = "gpt-6.2-sol"
    backup_model: str = "gpt-6.1-terra"
    voice_model: str = "gpt-realtime-2.1"

    # Only the voice process needs these three. VOICE_URL is where Twilio finds it.
    voice_url: str | None = None
    twilio_account_sid: str | None = None
    twilio_auth_token: SecretStr | None = None
    # The number that customers call and text, such as +12505550177. Without it, we send
    # no text messages.
    twilio_phone_number: str | None = None
