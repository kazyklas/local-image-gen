"""Application settings (environment variables / `.env`). No secret has a default."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    """Every field maps to an upper-case environment variable of the same name."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_ignore_empty=True,
        extra="ignore",
        case_sensitive=False,
    )

    # --- server -----------------------------------------------------------
    app_host: str = "127.0.0.1"
    # Address the container port is published on by compose (the app itself listens on
    # 0.0.0.0 inside a container). Only used to decide whether the UI warns about no auth.
    app_publish_host: str | None = None
    app_port: int = Field(default=8765, ge=1, le=65535)
    data_dir: Path = Path("/data")
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    log_format: Literal["json", "text"] = "json"

    # --- backend ----------------------------------------------------------
    backend: Literal["comfyui", "mock"] = "comfyui"
    comfy_url: str = "http://comfyui:8188"
    ollama_url: str | None = None
    isolation: Literal["none", "restart"] = "none"
    comfy_container_name: str = "image-gen-comfyui"
    container_socket: str | None = None
    attempt_timeout_s: int = Field(default=600, ge=1)
    queue_wait_s: float = Field(default=120.0, ge=0)
    free_verify_timeout_s: float = Field(default=30.0, ge=0)
    free_verify_mode: Literal["strict", "warn"] = "strict"
    vram_released_max_mb: int = Field(default=1536, ge=0)

    # --- limits -----------------------------------------------------------
    max_upload_mb: int = Field(default=20, ge=1)
    max_pixels: int = Field(default=40_000_000, ge=1)
    max_megapixels: float = Field(default=2.0, gt=0)
    max_queue: int = Field(default=20, ge=1)
    min_free_disk_gb: float = Field(default=10.0, ge=0)
    rate_limit_submit_per_min: int = Field(default=10, ge=1)
    retention_days: int | None = Field(default=None, ge=1)

    # --- security ---------------------------------------------------------
    auth_token: SecretStr | None = None
    auth_token_file: Path | None = None
    trusted_proxies: str | None = None
    metrics_enabled: bool = False
    hf_token: SecretStr | None = None

    # --- data files (shipped with the app) -------------------------------
    presets_path: Path = PROJECT_ROOT / "presets.yaml"
    workflow_path: Path = PROJECT_ROOT / "workflows" / "image-edit.json"
    t2i_workflow_path: Path = PROJECT_ROOT / "workflows" / "t2i.json"
    models_manifest_path: Path = PROJECT_ROOT / "models.json"

    @model_validator(mode="after")
    def _check_isolation(self) -> Settings:
        if self.isolation == "restart" and not self.container_socket:
            raise ValueError(
                "ISOLATION=restart requires CONTAINER_SOCKET (and COMFY_CONTAINER_NAME)"
            )
        return self

    # ------------------------------------------------------------------
    def effective_auth_token(self) -> str | None:
        """The shared token from `AUTH_TOKEN_FILE` (preferred) or `AUTH_TOKEN`; None = no auth."""
        if self.auth_token_file is not None:
            value = self.auth_token_file.read_text(encoding="utf-8").strip()
            return value or None
        if self.auth_token is not None:
            return self.auth_token.get_secret_value() or None
        return None

    def secrets(self) -> list[str]:
        """Every configured secret value (used to redact logs)."""
        values: list[str] = []
        token = self.effective_auth_token()
        if token:
            values.append(token)
        if self.hf_token is not None and self.hf_token.get_secret_value():
            values.append(self.hf_token.get_secret_value())
        return values

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    @property
    def jobs_dir(self) -> Path:
        return self.data_dir / "jobs"

    @property
    def is_loopback_bind(self) -> bool:
        exposed_on = self.app_publish_host or self.app_host
        return exposed_on in {"127.0.0.1", "localhost", "::1"}
