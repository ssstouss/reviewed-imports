from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="RI_", env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://postgres:postgres@localhost:5432/reviewed_imports"
    broker_url: str = "amqp://guest:guest@localhost:5672//"
    redis_url: str = "redis://localhost:6379/0"

    # One shared budget across every API process, enforced in Redis.
    import_limit: int = 10
    import_window_seconds: int = 60

    max_attempts: int = 3
    retry_base_seconds: float = 5.0
    # A job stuck in "dispatched" longer than this is handed to the broker again.
    redispatch_after_seconds: int = 300

    # Drafts below this confidence are flagged for closer review in the UI.
    low_confidence: float = 0.6


@lru_cache
def get_settings() -> Settings:
    return Settings()
