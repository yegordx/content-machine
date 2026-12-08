"""Secrets and addresses from .env. Definitions and numbers live in knowledge/ (core.knowledge), not here."""

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[1]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=ROOT / ".env", env_file_encoding="utf-8", extra="ignore", env_ignore_empty=True
    )

    database_url: str = ""
    test_database_url: str = ""
    telegram_bot_token: str = ""
    telegram_owner_chat_id: int | None = None
    gemini_api_key: str = ""  # brain, Producer, Studio
    gemini_api_key_researcher: str = ""  # optional separate key for the Researcher (its own quota)
    scrapecreators_api_key: str = ""
    runninghub_api_key: str = ""
    runninghub_krea_workflow_id: str = ""  # YOUR RunningHub workflow for the frame (see docs/runninghub.md)
    runninghub_wan_workflow_id: str = ""  # YOUR RunningHub workflow for the video
    character_id: str = "mila"  # the character the machine works for (Characters/<Name>/card.md)
    storage_dir: Path = ROOT / "storage"
    logs_dir: Path = ROOT / "logs"


@lru_cache
def settings() -> Settings:
    return Settings()


def gemini_key(module: str) -> str:
    """The module's Gemini key: the Researcher may have its own, the others share one."""
    s = settings()
    if module == "researcher" and s.gemini_api_key_researcher:
        return s.gemini_api_key_researcher
    return s.gemini_api_key
