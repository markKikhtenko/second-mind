from __future__ import annotations

import json
import os
import re
from contextlib import suppress
from pathlib import Path
from typing import Any, Literal

import keyring
from platformdirs import user_data_path
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

APP_NAME = "Second Mind"
KEYRING_SERVICE = "SecondMind"
DEFAULT_UPDATE_REPOSITORY = "markKikhtenko/second-mind"


def default_data_dir() -> Path:
    override = os.environ.get("SECOND_MIND_DATA_DIR")
    return Path(override).expanduser().resolve() if override else user_data_path(APP_NAME, APP_NAME)


class MultimodalSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    vision_model: str | None = Field(None, max_length=300)
    strategy: Literal["balanced", "economy", "manual"] = "balanced"
    language: Literal["rus+eng", "eng", "rus"] = "rus+eng"
    quality: Literal["normal", "clean", "binary"] = "normal"
    mode: Literal["auto", "ocr", "vision", "both", "save"] = "auto"
    retention: Literal["dialog", "original", "results", "knowledge"] = "dialog"
    ttl_days: int = Field(7, ge=1, le=3650)
    max_pages: int = Field(100, ge=1, le=500)
    max_images: int = Field(5, ge=1, le=8)
    vision_edge: int = Field(1600, ge=512, le=3072)
    timeout: int = Field(120, ge=10, le=600)
    pdf_dpi: int = Field(200, ge=96, le=300)
    min_ram_mb: int = Field(768, ge=256, le=32768)


class AppSettings(BaseModel):
    """Non-secret settings persisted as JSON in the local application directory."""

    model_config = ConfigDict(extra="ignore", validate_assignment=True)

    data_dir: Path = Field(default_factory=default_data_dir)
    multimodal: MultimodalSettings = Field(default_factory=MultimodalSettings)
    api_host: str = "127.0.0.1"
    api_port: int = Field(default=8765, ge=1024, le=65535)
    llm_base_url: str = "http://127.0.0.1:1234"
    llm_model: str | None = None
    llm_timeout_seconds: float = Field(default=180.0, ge=5, le=900)
    llm_warmup_on_start: bool = True
    llm_reasoning_effort: Literal["none", "low", "medium", "high"] | None = None
    embedding_model: str | None = "text-embedding-nomic-embed-text-v1.5"
    embedding_base_url: str | None = None
    embedding_batch_size: int = Field(default=8, ge=1, le=128)
    embedding_auto_index: bool = True
    embedding_index_paused: bool = False
    embedding_preprocessing_version: str = Field(default="nomic-v1", min_length=1, max_length=100)
    rag_top_k: int = Field(default=8, ge=1, le=50)
    rag_context_chars: int = Field(default=8_000, ge=1_000, le=100_000)
    document_chunk_chars: int = Field(default=1_600, ge=400, le=20_000)
    document_chunk_overlap: int = Field(default=240, ge=0, le=5_000)
    memory_auto_save_mode: Literal["explicit", "conservative", "balanced", "extended"] = "balanced"
    memory_consolidation_enabled: bool = True
    memory_consolidation_batch_size: int = Field(default=100, ge=10, le=5_000)
    telegram_allowed_user_ids: list[int] = Field(default_factory=list)
    telegram_show_transcript: bool = False
    telegram_enabled: bool = False
    telegram_proxy_mode: Literal["direct", "http", "socks5"] = "direct"
    telegram_proxy_host: str | None = Field(default=None, max_length=253)
    telegram_proxy_port: int | None = Field(default=None, ge=1, le=65535)
    whisper_model: str = "small"
    whisper_device: str = "cpu"
    whisper_compute_type: str = "int8"
    whisper_language: str | None = None
    setup_completed: bool = False
    autostart_enabled: bool = False
    update_repository: str | None = DEFAULT_UPDATE_REPOSITORY
    automatic_update_checks: bool = True
    update_check_interval_hours: int = Field(default=24, ge=1, le=168)
    automatic_backups: bool = True
    backup_interval_hours: int = Field(default=24, ge=1, le=720)
    backup_retention_days: int = Field(default=30, ge=1, le=3650)
    log_level: str = "INFO"

    @field_validator("api_host")
    @classmethod
    def loopback_only(cls, value: str) -> str:
        if value not in {"127.0.0.1", "localhost", "::1"}:
            raise ValueError("Second Mind API must bind to a loopback address")
        return value

    @field_validator("llm_base_url")
    @classmethod
    def normalize_llm_url(cls, value: str) -> str:
        value = value.rstrip("/")
        if not re.fullmatch(r"http://(?:127\.0\.0\.1|localhost|\[::1\])(?::\d{1,5})?", value):
            raise ValueError(
                "External LLM endpoints require an explicit provider adapter and consent"
            )
        return value

    @field_validator("embedding_base_url")
    @classmethod
    def normalize_embedding_url(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        normalized = value.rstrip("/")
        if not re.fullmatch(r"http://(?:127\.0\.0\.1|localhost|\[::1\])(?::\d{1,5})?", normalized):
            raise ValueError("External embedding endpoints are disabled; use a local Runtime")
        return normalized

    @field_validator("telegram_proxy_host")
    @classmethod
    def normalize_proxy_host(cls, value: str | None) -> str | None:
        value = (value or "").strip()
        if not value:
            return None
        if "://" in value or any(character in value for character in "/?#@"):
            raise ValueError("Telegram proxy host must not contain a URL or credentials")
        return value

    @model_validator(mode="after")
    def validate_telegram_proxy(self) -> AppSettings:
        if self.telegram_proxy_mode != "direct" and (
            not self.telegram_proxy_host or not self.telegram_proxy_port
        ):
            raise ValueError("Telegram proxy address and port are required")
        if self.document_chunk_overlap >= self.document_chunk_chars:
            raise ValueError("Document chunk overlap must be smaller than the chunk size")
        return self

    @property
    def effective_embedding_base_url(self) -> str:
        return self.embedding_base_url or self.llm_base_url

    @property
    def database_path(self) -> Path:
        return self.data_dir / "second-mind.db"

    @property
    def attachments_dir(self) -> Path:
        return self.data_dir / "attachments"

    @property
    def backups_dir(self) -> Path:
        return self.data_dir / "backups"

    @property
    def skills_dir(self) -> Path:
        return self.data_dir / "skills"

    @property
    def api_url(self) -> str:
        host = "127.0.0.1" if self.api_host in {"localhost", "::1"} else self.api_host
        return f"http://{host}:{self.api_port}"


class ConfigManager:
    def __init__(self, path: Path | None = None) -> None:
        default_dir = default_data_dir()
        self.path = path or default_dir / "config.json"

    def load(self) -> AppSettings:
        if not self.path.exists():
            settings = AppSettings(data_dir=self.path.parent)
            self.save(settings)
            return settings
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        raw.setdefault("data_dir", str(self.path.parent))
        if "automatic_update_checks" not in raw and not raw.get("update_repository"):
            # v0.1.0 stored an explicit null, which would otherwise suppress the
            # new default release channel after an in-place upgrade.
            raw["update_repository"] = DEFAULT_UPDATE_REPOSITORY
        return AppSettings.model_validate(raw)

    def save(self, settings: AppSettings) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = settings.model_dump(mode="json")
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temp, self.path)

    def update(self, **changes: Any) -> AppSettings:
        settings = self.load()
        updated = settings.model_copy(update=changes)
        updated = AppSettings.model_validate(updated.model_dump())
        self.save(updated)
        return updated


class SecretStore:
    """Secrets live in Windows Credential Manager through keyring, never in config.json."""

    def get(self, name: str) -> str | None:
        try:
            return keyring.get_password(KEYRING_SERVICE, name)
        except keyring.errors.KeyringError:
            return None

    def set(self, name: str, value: str) -> None:
        if not value:
            self.delete(name)
            return
        keyring.set_password(KEYRING_SERVICE, name, value)

    def delete(self, name: str) -> None:
        with suppress(keyring.errors.PasswordDeleteError):
            keyring.delete_password(KEYRING_SERVICE, name)


class MemorySecretStore(SecretStore):
    """Test-only secret storage."""

    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    def get(self, name: str) -> str | None:
        return self.values.get(name)

    def set(self, name: str, value: str) -> None:
        if value:
            self.values[name] = value
        else:
            self.values.pop(name, None)

    def delete(self, name: str) -> None:
        self.values.pop(name, None)
