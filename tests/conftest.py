from __future__ import annotations

from pathlib import Path

import pytest

from second_mind.config import AppSettings, ConfigManager, MemorySecretStore
from second_mind.container import Container


@pytest.fixture(autouse=True)
def isolate_default_data_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Never let an automated test resolve the real Second Mind user profile."""
    monkeypatch.setenv("SECOND_MIND_DATA_DIR", str(tmp_path / "isolated-user-data"))


@pytest.fixture
def container(tmp_path: Path) -> Container:
    settings = AppSettings(data_dir=tmp_path, llm_warmup_on_start=False)
    manager = ConfigManager(tmp_path / "config.json")
    return Container(
        settings=settings,
        config_manager=manager,
        secret_store=MemorySecretStore(),
    )
