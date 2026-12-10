from functools import lru_cache
from zoneinfo import ZoneInfo
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    APP_NAME: str = "Hokimlik Monitoring API"
    API_V1_PREFIX: str = "/api/v1"
    TIMEZONE_NAME: str = "Asia/Tashkent"

    DATABASE_URL: str = "postgresql+asyncpg://hokimlik:hokimlik_pass@localhost:5432/hokimlik_db"
    REDIS_URL: str = "redis://localhost:6379/0"

    BOT_TOKEN: str = ""
    BOT_USERNAME: str = ""

    MINIO_ENDPOINT: str = "localhost:9000"
    MINIO_ACCESS_KEY: str = "minioadmin"
    MINIO_SECRET_KEY: str = "minioadmin"
    MINIO_BUCKET: str = "hokimlik-docs"
    MINIO_SECURE: bool = False

    FILE_ENCRYPTION_KEY: str = ""

    NEW_TASK_ACCEPT_SLA_HOURS: int = 24
    SIGNER_SLA_BUSINESS_DAYS: int = 1
    CRITICAL_DELAY_THRESHOLD: int = 3

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.TIMEZONE_NAME)


@lru_cache
def get_settings() -> Settings:
    return Settings()