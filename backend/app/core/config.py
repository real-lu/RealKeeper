"""Core application configuration for RealKeeper."""

from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Environment-driven settings with local demo defaults."""

    app_name: str = "RealKeeper"
    app_description: str = "Open-source multi-store AI business intelligence agent platform"
    api_prefix: str = "/api"

    deepseek_api_key: str = "sk-placeholder"
    deepseek_base_url: str = "https://api.deepseek.com"
    openai_api_base: str = "https://api.deepseek.com"

    database_url: str = "mysql+pymysql://realkeeper:realkeeper123@localhost:3306/realkeeper?charset=utf8mb4"
    redis_url: str = ""  # e.g. "redis://localhost:6379/0" — empty disables Redis (falls back to in-memory)
    qdrant_url: str = "http://localhost:6333"
    # Disable vector RAG (e.g. in tests/CI) to keep torch and the vector client out of the process
    rag_vector_enabled: bool = True
    # Cross-encoder rerank on top of RRF-fused dual-channel recall.
    # Disabled automatically in tests/CI (see conftest) to keep torch out of the process.
    rag_rerank_enabled: bool = True
    rag_rerank_model: str = "BAAI/bge-reranker-base"
    rag_recall_per_channel: int = 8  # per-channel recall size before RRF fusion
    code_embedding_model: str = "paraphrase-multilingual-MiniLM-L12-v2"
    code_embedding_cache_dir: str = "./data/huggingface"
    jwt_secret: str = "change-me-in-production"
    environment: str = "local"
    seed_demo_on_startup: bool = True
    force_reseed_demo: bool = False
    cors_origins: str = "http://localhost:3000,http://127.0.0.1:3000"
    text_encoding: str = "utf-8"

    llm_timeout_seconds: int = 90
    llm_max_retries: int = 2

    # MCP: JSON list of server configs, e.g. [{"name":"filesystem","command":["npx","-y","..."]}]
    mcp_servers: str = ""

    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )


@lru_cache
def get_settings() -> Settings:
    """Return cached settings instance."""

    return Settings()
