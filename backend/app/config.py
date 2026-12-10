from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: Literal["local", "staging", "production"] = "local"
    provider_mode: Literal["fixture", "live"] = "fixture"
    llm_mode: Literal["mock", "gemini"] = "mock"

    forge_app_id: str = "00000000-0000-0000-0000-000000000000"
    forge_jwks_url: str = "https://forge.cdn.prod.atlassian-dev.net/.well-known/jwks.json"
    fit_clock_skew_seconds: int = Field(default=5, ge=0, le=60)
    jwks_cache_ttl_seconds: int = Field(default=300, ge=10)

    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.5-flash"
    llm_timeout_seconds: float = Field(default=12.0, gt=0.5)

    sqlite_db_path: str = "./release_gate.db"
    fixtures_path: str = "./fixtures/demo_scenarios.json"
    kill_switch: bool = False
    daily_spend_cap_usd: float = Field(default=5.0, ge=0.0)
    estimated_cost_per_eval_usd: float = Field(default=0.015, ge=0.0)
    per_site_rate_limit_per_minute: int = Field(default=60, ge=1)
    data_retention_days: int = Field(default=7, ge=1)

    # Comment-only non-mutating recommendation by default ("people decide"); subtasks opt-in.
    auto_create_followups: bool = False
    rules_version: str = "rules v1.0"
    max_reasons: int = Field(default=5, ge=1, le=5)

    # Verdict Rules v1 configurable thresholds
    high_bug_risky_threshold: int = Field(default=2, ge=1)
    incident_window_hours: int = Field(default=72, ge=1)
    max_issues_in_context: int = Field(default=25, ge=5, le=100)
    max_description_chars: int = Field(default=1500, ge=200, le=10000)
    runbook_stale_days: int = Field(default=90, ge=1)
    eval_stale_days: int = Field(default=14, ge=1)
    min_eval_pass_rate: float = Field(default=85.0, ge=0.0, le=100.0)
    min_safety_pass_rate: float = Field(default=100.0, ge=0.0, le=100.0)
    atlassian_timeout_seconds: float = Field(default=10.0, gt=0.5)

    @property
    def forge_app_ari(self) -> str:
        if self.forge_app_id.startswith("ari:"):
            return self.forge_app_id
        return f"ari:cloud:ecosystem::app/{self.forge_app_id}"

    def validate_startup(self) -> None:
        """Fail fast on invalid production startup combinations."""
        if self.app_env == "production":
            if self.forge_app_id == "00000000-0000-0000-0000-000000000000":
                raise ValueError("FORGE_APP_ID must be configured in production.")
            if self.llm_mode == "gemini" and not self.gemini_api_key:
                raise ValueError("GEMINI_API_KEY must be set when LLM_MODE=gemini in production.")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
