from __future__ import annotations

import asyncio
import logging
import socket
import ssl
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import aiohttp
import pytest
from aiogram.types import Chat, File, Message, User

from second_mind.config import AppSettings, MemorySecretStore
from second_mind.db import Database
from second_mind.repositories import InboxRepository, TelegramOutboxRepository
from second_mind.telegram_gateway import TelegramGateway


@pytest.mark.asyncio
async def test_outbox_persists_processing_and_delivery_lifecycles(tmp_path) -> None:
    database = Database(tmp_path / "outbox.db")
    await database.initialize()
    inbox = InboxRepository(database)
    outbox = TelegramOutboxRepository(database)
    incoming, created = await inbox.enqueue(
        "telegram", "42:10", "42", {"text": "создай задачу"}
    )
    assert created is True
    await inbox.mark_processing(incoming["id"], "processing")
    await inbox.mark_processing(incoming["id"], "completed")
    queued = await outbox.enqueue("42", "42", "**Готово**", incoming["id"])

    claimed = await outbox.claim_due()
    assert claimed and claimed["id"] == queued["id"]
    assert claimed["attempts"] == 1
    await outbox.failed(
        claimed["id"],
        "temporary network timeout",
        next_attempt_at=datetime.now(UTC).isoformat(),
    )

    # A new repository instance models a Core restart over the same SQLite file.
    recovered = TelegramOutboxRepository(database)
    claimed_again = await recovered.claim_due()
    assert claimed_again and claimed_again["id"] == queued["id"]
    assert claimed_again["attempts"] == 2
    await recovered.record_chunk(queued["id"], 991)
    await recovered.delivered(queued["id"])

    final = await recovered.detail(queued["id"])
    inbox_row = await database.fetch_one("SELECT * FROM inbox WHERE id=?", (incoming["id"],))
    assert final and final["status"] == "delivered"
    assert final["telegram_message_ids"] == [991]
    assert [attempt["status"] for attempt in final["delivery_attempts"]] == [
        "delivered",
        "retry_wait",
    ]
    assert inbox_row and inbox_row["processing_status"] == "completed"
    assert inbox_row["delivery_status"] == "delivered"


@pytest.mark.asyncio
async def test_duplicate_incoming_update_does_not_create_a_second_outbox_item(tmp_path) -> None:
    database = Database(tmp_path / "dedupe.db")
    await database.initialize()
    inbox = InboxRepository(database)
    outbox = TelegramOutboxRepository(database)
    first, first_created = await inbox.enqueue("telegram", "7:9", "7", {"text": "x"})
    second, second_created = await inbox.enqueue("telegram", "7:9", "7", {"text": "x"})
    one = await outbox.enqueue("7", "7", "answer", first["id"])
    two = await outbox.enqueue("7", "7", "answer", second["id"])

    assert first_created is True
    assert second_created is False
    assert one["id"] == two["id"]
    assert len(await outbox.list()) == 1


def test_proxy_credentials_are_encoded_and_never_part_of_settings(container) -> None:
    secrets = MemorySecretStore()
    secrets.set("telegram_proxy_username", "user@example")
    secrets.set("telegram_proxy_password", "p:a/ss")
    settings = AppSettings(
        data_dir=container.settings.data_dir,
        telegram_proxy_mode="socks5",
        telegram_proxy_host="127.0.0.1",
        telegram_proxy_port=1080,
        llm_warmup_on_start=False,
    )
    gateway = TelegramGateway(
        settings,
        secrets,
        container.inbox,
        container.telegram_outbox,
        container.chat,
        container.speech,
        container.document_service,
    )

    assert gateway._proxy_url() == "socks5://user%40example:p%3Aa%2Fss@127.0.0.1:1080"
    assert "proxy_password" not in settings.model_dump()


def test_proxy_host_rejects_urls_and_embedded_credentials(tmp_path) -> None:
    with pytest.raises(ValueError):
        AppSettings(data_dir=tmp_path, telegram_proxy_host="http://user:pass@proxy")


def test_retry_policy_is_bounded_and_distinguishes_permanent_errors() -> None:
    assert TelegramGateway._retry_delay(OSError("timeout"), 1) is not None
    assert TelegramGateway._retry_delay(ValueError("bad payload"), 1) is None


def test_direct_session_keeps_verified_tls_and_bounded_dns_cache(container) -> None:
    bot = container.telegram._create_bot("123456789:abcdefghijklmnopqrstuvwxyzABCDE")
    connector = bot.session._connector_init  # type: ignore[attr-defined]

    assert connector["ssl"].verify_mode == ssl.CERT_REQUIRED
    assert connector["ssl"].check_hostname is True
    assert connector["use_dns_cache"] is True
    assert connector["ttl_dns_cache"] == 300
    assert connector["family"] == socket.AF_UNSPEC
    assert connector["limit_per_host"] == 10


@pytest.mark.asyncio
async def test_network_operation_retries_after_exact_delays_and_redacts_token(
    container, monkeypatch, caplog
) -> None:
    token = "123456789:abcdefghijklmnopqrstuvwxyzABCDE"
    attempts = 0
    delays: list[float] = []

    async def failing_then_successful() -> str:
        nonlocal attempts
        attempts += 1
        if attempts < 4:
            raise aiohttp.ClientConnectionError(
                f"Cannot connect through socks5://proxy-user:proxy-password@127.0.0.1 "
                f"to https://api.telegram.org/bot{token}/getFile"
            )
        return "ok"

    async def no_wait(delay: float) -> None:
        delays.append(delay)

    monkeypatch.setattr(asyncio, "sleep", no_wait)
    with caplog.at_level(logging.INFO, logger="second_mind.telegram_gateway"):
        result = await container.telegram._network_operation(
            "voice.metadata", failing_then_successful
        )

    assert result == "ok"
    assert attempts == 4
    assert delays == [2.0, 4.0, 8.0]
    assert token not in caplog.text
    assert "proxy-user" not in caplog.text
    assert "proxy-password" not in caplog.text
    assert "bot***" in caplog.text


@pytest.mark.asyncio
async def test_attachment_metadata_and_download_are_independently_retried(
    container, tmp_path: Path, monkeypatch
) -> None:
    class FakeBot:
        def __init__(self) -> None:
            self.metadata_attempts = 0
            self.download_attempts = 0

        async def get_file(self, file_id: str, request_timeout: int):
            assert file_id == "voice-file-id"
            assert request_timeout == 30
            self.metadata_attempts += 1
            if self.metadata_attempts == 1:
                raise aiohttp.ClientConnectionError("temporary metadata failure")
            return File(
                file_id=file_id,
                file_unique_id="voice-unique-id",
                file_size=4,
                file_path="voice/file.oga",
            )

        async def download_file(self, file_path: str, destination: Path, timeout: int):
            assert file_path == "voice/file.oga"
            assert timeout == 60
            self.download_attempts += 1
            if self.download_attempts == 1:
                raise aiohttp.ClientConnectionError("temporary download failure")
            destination.write_bytes(b"OggS")

    async def no_wait(_delay: float) -> None:
        return None

    fake = FakeBot()
    container.telegram.bot = fake  # type: ignore[assignment]
    monkeypatch.setattr(asyncio, "sleep", no_wait)
    destination = tmp_path / "voice.ogg"

    await container.telegram._download_attachment(
        "voice-file-id", destination, "voice"
    )

    assert destination.read_bytes() == b"OggS"
    assert fake.metadata_attempts == 2
    assert fake.download_attempts == 2


@pytest.mark.asyncio
async def test_network_failed_inbound_attachment_is_durable_across_restart(tmp_path) -> None:
    database = Database(tmp_path / "inbound.db")
    await database.initialize()
    first = InboxRepository(database)
    item, _ = await first.enqueue(
        "telegram",
        "42:101",
        "42",
        {"chat_id": 42, "voice_file_id": "durable-file-id", "text": None},
    )
    claimed = await first.claim_processing(item["id"])
    assert claimed
    await first.mark_processing_stage(
        item["id"],
        "network_failed",
        "download",
        "temporary connection failure",
        datetime.now(UTC).isoformat(),
    )

    restarted = InboxRepository(database)
    recovered = await restarted.claim_recoverable()

    assert recovered and recovered["id"] == item["id"]
    assert recovered["payload"]["voice_file_id"] == "durable-file-id"
    assert recovered["processing_status"] == "processing"
    assert recovered["processing_stage"] == "download"


@pytest.mark.asyncio
async def test_restart_recovers_only_pre_inference_inbound_work(tmp_path) -> None:
    database = Database(tmp_path / "interrupted-inbound.db")
    await database.initialize()
    inbox = InboxRepository(database)
    safe, _ = await inbox.enqueue(
        "telegram", "42:201", "42", {"chat_id": 42, "voice_file_id": "voice"}
    )
    unsafe, _ = await inbox.enqueue(
        "telegram", "42:202", "42", {"chat_id": 42, "text": "create a task"}
    )
    assert await inbox.claim_processing(safe["id"])
    assert await inbox.claim_processing(unsafe["id"])
    await inbox.mark_processing_stage(safe["id"], "processing", "transcribe")
    await inbox.mark_processing_stage(unsafe["id"], "processing", "inference")

    recovered_count = await inbox.recover_interrupted_downloads()
    safe_row = await database.fetch_one("SELECT * FROM inbox WHERE id=?", (safe["id"],))
    unsafe_row = await database.fetch_one(
        "SELECT * FROM inbox WHERE id=?", (unsafe["id"],)
    )

    assert recovered_count == 1
    assert safe_row and safe_row["processing_status"] == "network_failed"
    assert await inbox.claim_recoverable()
    assert unsafe_row and unsafe_row["processing_status"] == "failed"
    assert "replay was suppressed" in unsafe_row["last_error"]


@pytest.mark.asyncio
async def test_system_commands_do_not_call_llm_and_new_changes_dialog(container) -> None:
    await container.db.initialize()
    gateway = container.telegram
    original = await container.telegram_outbox.conversation_id("42")

    start = await gateway._system_command("/start", 42, 42)
    new = await gateway._system_command("/new", 42, 42)
    changed = await container.telegram_outbox.conversation_id("42")

    assert "Second Mind" in str(start)
    assert "новый диалог" in str(new).casefold()
    assert changed != original


def test_allowlist_also_requires_a_private_chat(container) -> None:
    container.settings.telegram_allowed_user_ids = [42]
    user = User(id=42, is_bot=False, first_name="Allowed")
    private = Message(
        message_id=1,
        date=datetime.now(UTC),
        chat=Chat(id=42, type="private"),
        from_user=user,
        text="hello",
    )
    group = Message(
        message_id=2,
        date=datetime.now(UTC),
        chat=Chat(id=-100, type="group"),
        from_user=user,
        text="hello",
    )

    assert container.telegram._allowed(private) is True
    assert container.telegram._allowed(group) is False


@pytest.mark.asyncio
async def test_delivery_uses_persisted_chunks_without_reprocessing(container) -> None:
    container.settings.telegram_allowed_user_ids = [42]
    await container.db.initialize()
    incoming, _ = await container.inbox.enqueue(
        "telegram", "42:99", "42", {"text": "request"}
    )
    await container.inbox.mark_processing(incoming["id"], "completed")
    queued = await container.telegram_outbox.enqueue(
        "42", "42", "**Ответ**\n" + ("длинный текст " * 500), incoming["id"]
    )

    class FakeBot:
        def __init__(self) -> None:
            self.calls: list[dict[str, object]] = []

        async def send_message(self, chat_id: int, text: str, **kwargs):
            self.calls.append({"chat_id": chat_id, "text": text, **kwargs})
            return SimpleNamespace(message_id=len(self.calls))

    fake = FakeBot()
    container.telegram.bot = fake  # type: ignore[assignment]
    claimed = await container.telegram_outbox.claim_due()
    assert claimed
    await container.telegram._send_item(claimed)

    final = await container.telegram_outbox.get(queued["id"])
    assert len(fake.calls) >= 2
    assert all(len(str(call["text"])) <= 4096 for call in fake.calls)
    assert final and final["status"] == "delivered"
    assert final["delivered_chunks"] == len(fake.calls)
