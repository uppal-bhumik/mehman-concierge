"""Reads API keys and settings from .env.

pydantic-settings matches each field to an environment variable of the same name
(case-insensitive), e.g. `openai_model` <- OPENAI_MODEL. Missing required values
fail loudly at startup instead of halfway through a conversation.
"""

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

# Project root, so .env is found no matter which folder you run from
ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore")

    # LLM: any OpenAI-compatible provider (currently Gemini's free tier)
    openai_api_key: str
    openai_base_url: str | None = None  # None means OpenAI itself
    openai_model: str = "gemini-3.5-flash-lite"
    reviewer_model: str | None = None  # second opinion on plans; None = same model as above
    vision_model: str | None = None  # reads tickets and photos; must accept images. None = same
    voice_model: str | None = None  # writes down voice notes; must accept audio. None = same

    database_path: Path = ROOT / "data" / "mehman.db"  # everything we remember

    # WhatsApp Cloud API. Optional, so cli.py works without them.
    whatsapp_token: str | None = None  # access token from Meta's API Setup page
    whatsapp_phone_number_id: str | None = None  # the test number's ID (not the number)
    whatsapp_verify_token: str | None = None  # any secret string you choose
    whatsapp_app_secret: str | None = None  # App settings -> Basic; used to check signatures
    whatsapp_api_version: str = "v27.0"

    # Vonage's free WhatsApp sandbox, used when there is no Meta token above
    vonage_api_key: str | None = None
    vonage_api_secret: str | None = None
    vonage_signature_secret: str | None = None  # checks that incoming messages are really theirs
    vonage_sandbox_number: str = "14157386102"  # shown on their Sandbox page
    vonage_messages_url: str = "https://messages-sandbox.nexmo.com/v1/messages"


@lru_cache  # read .env once, then reuse the same object
def get_settings() -> Settings:
    return Settings()
