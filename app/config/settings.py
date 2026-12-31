"""Environment-backed settings with a cached accessor."""

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Environment-backed runtime configuration.

    Secrets stay in SecretStr so accidental str() / logs do not leak keys.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    domain: Literal["dbpilot"] = "dbpilot"
    dbpilot_memory: bool = True
    dbpilot_memory_window: int = Field(default=4, ge=1, le=8)
    dbpilot_memory_ttl: int = Field(default=1800, ge=1, le=86400)
    dbpilot_observation_ttl: int = Field(default=120, ge=1, le=3600)
    dbpilot_agent: bool = False
    dbpilot_agent_max_rounds: int = Field(default=5, ge=1, le=5)
    dbpilot_agent_max_tools: int = Field(default=8, ge=1, le=8)
    dbpilot_agent_max_plans: int = Field(default=2, ge=0, le=5)
    dbpilot_agent_timeout: float = Field(default=60.0, gt=0, le=180)
    dbpilot_llm: bool = False
    dbpilot_llm_live: bool = False
    dbpilot_live: bool = False
    dbpilot_shoplab: bool = False
    dbpilot_shoplab_digest: bool = False
    dbpilot_live_token: SecretStr = SecretStr("")
    dbpilot_mysql_port: int = Field(default=13306, ge=1, le=65535)
    dbpilot_mysql_password: SecretStr = SecretStr("")
    dbpilot_redis_port: int = Field(default=16379, ge=1, le=65535)
    dbpilot_redis_user: str = "observer"
    dbpilot_redis_password: SecretStr = SecretStr("")
    dbpilot_pool_port: int = Field(default=18081, ge=1, le=65535)
    dbpilot_sample_ms: int = Field(default=1000, ge=100, le=5000)
    dbpilot_backend: Literal["offline", "bge"] = "offline"
    dbpilot_qdrant_url: str = ""
    dbpilot_index_dir: str = "data/local/dbpilot-index"
    dbpilot_corpus_dir: str = "corpus/dbpilot"
    app_env: Literal["development", "testing", "production"] = "development"
    app_name: str = "dbpilot"
    log_level: str = "INFO"
    api_v1_prefix: str = "/api/v1"

    deepseek_api_key: SecretStr = SecretStr("")
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_model: str = "deepseek-flash"
    llm_timeout_seconds: float = Field(default=30.0, gt=0)
    llm_max_retries: int = Field(default=3, ge=1, le=5)

    embedding_api_key: SecretStr = SecretStr("")
    embedding_base_url: str = ""
    embedding_model: str = "bge-small-zh-v1.5"
    embedding_dim: int = 512
    local_embedding_enabled: bool = True
    local_embedding_model: str = "BAAI/bge-small-zh-v1.5"
    local_embedding_device: str = ""
    local_embedding_force: bool = False

    cross_encoder_enabled: bool = True
    cross_encoder_model: str = "BAAI/bge-reranker-base"
    cross_encoder_device: str = ""
    cross_encoder_max_length: int = 512
    cross_encoder_force: bool = False

    database_url: str = "sqlite+aiosqlite:///./data/local/dbpilot.db"
    rrf_k: int = 60
    rate_limit_per_minute: int = 60
    db_pool_size: int = 5
    db_max_overflow: int = 10
    db_pool_timeout: int = 30

    @property
    def llm_configured(self) -> bool:
        return bool(self.deepseek_api_key.get_secret_value())

    @property
    def embedding_configured(self) -> bool:
        return bool(self.embedding_api_key.get_secret_value() and self.embedding_base_url)

    @property
    def local_embedding_configured(self) -> bool:
        """True when production will attempt to load the local dense model."""
        return self.local_embedding_enabled and (
            self.app_env != "testing" or self.local_embedding_force
        )

    @property
    def cross_encoder_configured(self) -> bool:
        """True when production path will attempt to load the Cross-Encoder.

        Tests stay on lexical fallback unless CROSS_ENCODER_FORCE is set.
        """
        return self.cross_encoder_enabled and (
            self.app_env != "testing" or self.cross_encoder_force
        )

    @property
    def use_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


def clear_settings_cache() -> None:
    """Used by tests after monkeypatching environment variables."""
    get_settings.cache_clear()
