"""Application settings, loaded from environment variables (and an optional .env file)."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

# Comma-separated in env/.env (e.g. "a,b"), not JSON
CsvList = Annotated[list[str], NoDecode]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # --- General -------------------------------------------------------------
    env: Literal["dev", "test", "prod"] = "dev"
    app_name: str = "CodeVerify Agent"
    log_level: str = "INFO"
    data_dir: Path = Path("./data")  # clones, workspaces, caches
    cors_origins: CsvList = Field(default_factory=lambda: ["http://localhost:3000"])
    admin_token: str = ""  # required for approve-PR and eval endpoints in prod

    # --- Storage -------------------------------------------------------------
    database_url: str = "sqlite:///./data/codeverify.db"
    redis_url: str = "redis://localhost:6379/0"
    queue_mode: Literal["arq", "inline"] = "inline"  # inline = background thread (dev only)

    # --- Sandbox -------------------------------------------------------------
    sandbox_backend: Literal["docker", "local"] = "local"
    sandbox_image: str = "codeverify-sandbox:latest"
    sandbox_memory: str = "2g"
    sandbox_cpus: float = 1.0
    sandbox_pids_limit: int = 512
    setup_timeout_s: int = 900  # dependency install
    test_timeout_s: int = 300  # one full test-suite run
    proof_test_timeout_s: int = 60  # one proof test run

    # --- Scan limits ---------------------------------------------------------
    max_repo_files: int = 20_000
    max_file_bytes: int = 300_000
    default_max_functions: int = 40
    default_budget_usd: float = 0.0  # 0 = free models only, token budget applies
    default_token_budget: int = 2_000_000
    max_issues_per_function: int = 2
    max_fix_attempts: int = 3
    max_proof_attempts: int = 2
    proof_review_retries: int = 1  # rewrite the proof once when the skeptic says the test itself is broken
    flaky_reruns: int = 3
    public_scans_per_day: int = 20

    # --- LLM -----------------------------------------------------------------
    # Ordered fallback lists of LiteLLM model ids. Copy exact ids from each provider console.
    llm_fast_models: CsvList = Field(
        default_factory=lambda: [
            "gemini/gemini-flash-latest",
            "groq/llama-3.3-70b-versatile",
            "cerebras/llama-3.3-70b",
        ]
    )
    llm_strong_models: CsvList = Field(
        default_factory=lambda: [
            "gemini/gemini-flash-latest",
            "xai/grok-code-fast-1",
            "openrouter/deepseek/deepseek-chat:free",
        ]
    )
    llm_temperature: float = 0.2
    llm_max_output_tokens: int = 4096
    llm_request_timeout_s: int = 120
    llm_max_retries: int = 5
    llm_cache: bool = True
    llm_fake: bool = False  # use the scripted fake LLM (tests / offline demo)

    # --- GitHub --------------------------------------------------------------
    github_app_id: str = ""
    github_app_private_key_path: str = ""
    github_token: str = ""  # optional, raises GitHub API rate limits for cloning metadata

    @field_validator("llm_fast_models", "llm_strong_models", "cors_origins", mode="before")
    @classmethod
    def _split_csv(cls, v: object) -> object:
        if isinstance(v, str):
            return [s.strip() for s in v.split(",") if s.strip()]
        return v

    @property
    def clones_dir(self) -> Path:
        return self.data_dir / "clones"

    @property
    def workspaces_dir(self) -> Path:
        return self.data_dir / "workspaces"

    @property
    def cache_dir(self) -> Path:
        return self.data_dir / "cache"

    def ensure_dirs(self) -> None:
        for p in (self.data_dir, self.clones_dir, self.workspaces_dir, self.cache_dir):
            p.mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    # Provider keys (GROQ_API_KEY, GEMINI_API_KEY, ...) are read by LiteLLM from the process
    # environment, so .env must be loaded into os.environ, not only into Settings.
    from dotenv import load_dotenv

    load_dotenv(".env", override=False)
    s = Settings()
    s.ensure_dirs()
    return s