from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient

from second_mind.api import create_app
from second_mind.container import Container


def test_api_crud_and_health(container: Container) -> None:
    app = create_app(container)
    with TestClient(app) as client:
        created = client.post("/api/tasks", json={"title": "API task"})
        assert created.status_code == 201
        task = created.json()

        listed = client.get("/api/tasks").json()
        assert [item["id"] for item in listed] == [task["id"]]

        memory = client.post(
            "/api/memories", json={"content": "A source-aware fact", "source": "test"}
        )
        assert memory.status_code == 201
        assert client.get("/api/memories", params={"q": "source"}).json()

        health = client.get("/api/health")
        assert health.status_code == 200
        payload = health.json()
        assert payload["core"]["available"] is True
        assert payload["open_tasks"] == 1
        ping = client.get("/api/ping").json()
        assert ping["version"] == payload["core"]["version"]
        assert ping["pid"] > 0


def test_document_upload_indexes_real_text(container: Container) -> None:
    with TestClient(create_app(container)) as client:
        response = client.post(
            "/api/documents",
            files={"file": ("notes.txt", b"local searchable knowledge", "text/plain")},
        )
        assert response.status_code == 201
        results = client.get("/api/documents/search", params={"q": "searchable"}).json()
        assert results[0]["filename"] == "notes.txt"


def test_task_search_api_returns_human_match(container: Container) -> None:
    with TestClient(create_app(container)) as client:
        created = client.post(
            "/api/tasks", json={"title": "Проверить домашнюю сеть"}
        ).json()
        response = client.get("/api/tasks/search", params={"q": "домашней сети"})

    assert response.status_code == 200
    assert [item["id"] for item in response.json()] == [created["id"]]


def test_task_api_preserves_date_only_deadline(container: Container) -> None:
    with TestClient(create_app(container)) as client:
        response = client.post(
            "/api/tasks",
            json={"title": "Без времени", "due_date": "2030-01-02"},
        )

    assert response.status_code == 201
    assert response.json()["due_date"] == "2030-01-02"
    assert response.json()["due_at"] is None


def test_storage_api_reports_and_backs_up_real_database(container: Container) -> None:
    with TestClient(create_app(container)) as client:
        client.post("/api/tasks", json={"title": "Stored task"})
        status = client.get("/api/storage")
        assert status.status_code == 200
        assert status.json()["counts"]["tasks"] == 1
        assert status.json()["integrity"]["ok"] is True

        backup = client.post("/api/storage/backup")
        assert backup.status_code == 200
        assert container.settings.backups_dir in Path(backup.json()["path"]).parents

        changed = client.patch(
            "/api/settings",
            json={
                "automatic_backups": False,
                "backup_interval_hours": 12,
                "backup_retention_days": 90,
            },
        )
        assert changed.status_code == 200
        assert changed.json()["backup_retention_days"] == 90


def test_llm_settings_apply_immediately_without_resetting_other_settings(
    container: Container,
) -> None:
    container.settings.automatic_backups = False
    container.settings.telegram_allowed_user_ids = [42]
    container.llm.list_models = AsyncMock(return_value=[])
    container.llm.connection_status = AsyncMock(
        return_value={
            "available": True,
            "base_url": "http://127.0.0.1:1235",
            "models": 0,
            "language_models": 0,
            "embedding_models": 0,
            "loaded_language_models": 0,
        }
    )

    with TestClient(create_app(container)) as client:
        changed = client.patch(
            "/api/settings",
            json={
                "llm_base_url": "http://127.0.0.1:1235/",
                "llm_model": "openai/gpt-oss-20b",
            },
        )
        models = client.get(
            "/api/models", params={"base_url": "http://127.0.0.1:1236"}
        )
        connection = client.get(
            "/api/llm/connection",
            params={"base_url": "http://127.0.0.1:1235"},
        )

    assert changed.status_code == 200
    assert changed.json()["llm_base_url"] == "http://127.0.0.1:1235"
    assert changed.json()["llm_model"] == "openai/gpt-oss-20b"
    assert changed.json()["automatic_backups"] is False
    assert changed.json()["telegram_allowed_user_ids"] == [42]
    assert container.llm.settings.llm_base_url == "http://127.0.0.1:1235"
    assert models.status_code == 200
    container.llm.list_models.assert_awaited_once_with(
        base_url="http://127.0.0.1:1236"
    )
    assert connection.status_code == 200
    container.llm.connection_status.assert_awaited_once_with(
        base_url="http://127.0.0.1:1235"
    )


def test_telegram_proxy_settings_keep_credentials_out_of_config(container: Container) -> None:
    with TestClient(create_app(container)) as client:
        changed = client.patch(
            "/api/settings",
            json={
                "telegram_proxy_mode": "socks5",
                "telegram_proxy_host": "127.0.0.1",
                "telegram_proxy_port": 1080,
                "telegram_show_transcript": True,
                "telegram_proxy_username": "proxy-user",
                "telegram_proxy_password": "proxy-password",
            },
        )
        direct = client.patch(
            "/api/settings",
            json={
                "telegram_proxy_mode": "direct",
                "telegram_proxy_host": None,
                "telegram_proxy_port": None,
            },
        )

    assert changed.status_code == 200
    assert changed.json()["telegram_proxy_mode"] == "socks5"
    assert container.config_manager.load().telegram_show_transcript is True
    assert changed.json()["telegram_proxy_username_configured"] is True
    assert changed.json()["telegram_proxy_password_configured"] is True
    assert direct.status_code == 200
    assert direct.json()["telegram_proxy_mode"] == "direct"
    config = container.config_manager.path.read_text(encoding="utf-8")
    assert "proxy-user" not in config
    assert "proxy-password" not in config


def test_telegram_outbox_api_retries_without_chat_or_llm(container: Container) -> None:
    async def seed() -> str:
        await container.db.initialize()
        item = await container.telegram_outbox.enqueue("42", "42", "ready response")
        claimed = await container.telegram_outbox.claim_due()
        assert claimed
        await container.telegram_outbox.failed(
            item["id"], "permanent test error", next_attempt_at=None
        )
        return str(item["id"])

    outbox_id = asyncio.run(seed())
    with TestClient(create_app(container)) as client:
        listed = client.get("/api/telegram/outbox")
        detail = client.get(f"/api/telegram/outbox/{outbox_id}")
        retried = client.post(f"/api/telegram/outbox/{outbox_id}/retry")

    assert listed.status_code == 200
    assert listed.json()[0]["id"] == outbox_id
    assert detail.json()["delivery_attempts"][0]["status"] == "failed"
    assert retried.status_code == 200
    assert retried.json()["status"] == "pending"


def test_llm_warmup_and_gpt_oss_settings_are_controllable(container: Container) -> None:
    container.llm.warmup = AsyncMock(
        return_value={
            "ok": True,
            "model": "openai/gpt-oss-20b",
            "status": "loaded",
            "model_load_ms": 1200,
            "runtime_load_ms": 1100,
        }
    )

    with TestClient(create_app(container)) as client:
        settings = client.patch(
            "/api/settings",
            json={"llm_warmup_on_start": False, "llm_reasoning_effort": "medium"},
        )
        warmed = client.post("/api/llm/warmup")

    assert settings.status_code == 200
    assert settings.json()["llm_warmup_on_start"] is False
    assert settings.json()["llm_reasoning_effort"] == "medium"
    assert warmed.status_code == 200
    assert warmed.json()["status"] == "loaded"
    container.llm.warmup.assert_awaited_once_with()


def test_core_start_warms_model_when_enabled(container: Container) -> None:
    container.settings.llm_warmup_on_start = True
    container.llm.warmup = AsyncMock(
        return_value={"ok": True, "model": "gpt-oss", "status": "loaded"}
    )

    async def exercise() -> None:
        await container.start()
        await asyncio.sleep(0)
        await container.stop()

    asyncio.run(exercise())

    container.llm.warmup.assert_awaited_once_with(None)
    assert container.llm_warmup_status["status"] == "loaded"


def test_core_start_starts_telegram_when_enabled(container: Container) -> None:
    container.settings.telegram_enabled = True
    container.telegram.start = AsyncMock()
    container.telegram.stop = AsyncMock()

    async def exercise() -> None:
        await container.start()
        await container.stop()

    asyncio.run(exercise())

    container.telegram.start.assert_awaited_once_with()
    container.telegram.stop.assert_awaited_once_with()
