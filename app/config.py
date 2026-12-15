from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    redis_url: str = "redis://redis:6379/0"
    worker_concurrency: int = 1
    mock_step_min_ms: int = 100
    mock_step_max_ms: int = 400

    plan_short_ms: int = 20
    plan_long_ms: int = 300
    plan_long_ratio: float = 0.2
    plan_seed: int = 42

    app_name: str = "agentic-task-platform"


settings = Settings()
