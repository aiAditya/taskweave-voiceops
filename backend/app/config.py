import os
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "TaskWeave VoiceOps"
    environment: Literal["local", "production"] = "local"

    # Vertex AI / Gemini
    google_genai_use_vertexai: bool = True
    google_cloud_project: str = ""
    google_cloud_location: str = "global"
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_thinking_level: str | None = None
    gemini_max_output_tokens: int = 2048
    gemini_temperature: float = 0.1
    agent_timeout_seconds: int = 55

    # Storage: "firestore" for GCP Cloud Firestore Native, "memory" for local offline dev/tests
    storage_backend: Literal["firestore", "memory"] = "firestore"
    firestore_database: str = "(default)"

    # Slack live delivery is restricted to the IAM-protected smoke service.
    slack_mode: Literal["simulated", "live"] = "simulated"
    slack_webhook_url: SecretStr | None = None
    slack_operator_token: SecretStr | None = None

    @property
    def slack_live_enabled(self) -> bool:
        return self.slack_mode == "live" and os.getenv("K_SERVICE") == "taskweave-voiceops-smoke"

    # Limits & Guardrails
    max_audio_bytes: int = 5 * 1024 * 1024  # 5 MB
    max_workflows_per_session: int = 25
    session_ttl_hours: int = 24
    rate_limit_sessions_per_minute: int = 10
    rate_limit_plans_per_minute: int = 30
    rate_limit_validations_per_minute: int = 120
    cors_origins: list[str] = ["http://localhost:5173", "http://127.0.0.1:5173"]


settings = Settings()
