from __future__ import annotations

import asyncio
import html
import logging
import random
import re
import socket
import tempfile
from collections.abc import Awaitable, Callable
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, TypeVar
from urllib.parse import quote

import aiohttp
from aiogram import Bot, Dispatcher, Router
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.enums import ChatAction, ChatType
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramNetworkError,
    TelegramNotFound,
    TelegramRetryAfter,
    TelegramServerError,
)
from aiogram.types import BotCommand, Message

from .config import AppSettings, SecretStore
from .repositories import InboxRepository, TelegramOutboxRepository
from .services import ChatService, DocumentService, SpeechService
from .telegram_formatting import format_telegram_message

MAX_DELIVERY_ATTEMPTS = 8
NETWORK_RETRY_DELAYS = (2.0, 4.0, 8.0)
NETWORK_RECOVERY_DELAY = 30.0
T = TypeVar("T")
logger = logging.getLogger(__name__)


class TelegramGateway:
    def __init__(
        self,
        settings: AppSettings,
        secrets: SecretStore,
        inbox: InboxRepository,
        outbox: TelegramOutboxRepository,
        chat: ChatService,
        speech: SpeechService,
        documents: DocumentService,
    ) -> None:
        self.settings = settings
        self.secrets = secrets
        self.inbox = inbox
        self.outbox = outbox
        self.chat = chat
        self.speech = speech
        self.documents = documents
        self.bot: Bot | None = None
        self.dispatcher: Dispatcher | None = None
        self.task: asyncio.Task[Any] | None = None
        self.inbound_task: asyncio.Task[Any] | None = None
        self.delivery_task: asyncio.Task[Any] | None = None
        self.inbound_wakeup = asyncio.Event()
        self.delivery_wakeup = asyncio.Event()
        self.last_error: str | None = None
        self.last_successful_connection_at: str | None = None

    @staticmethod
    def _now() -> str:
        return datetime.now(UTC).isoformat()

    def _allowed(self, message: Message) -> bool:
        return bool(
            message.chat.type == ChatType.PRIVATE
            and message.from_user
            and message.chat.id == message.from_user.id
            and message.from_user.id in set(self.settings.telegram_allowed_user_ids)
        )

    def _proxy_url(self) -> str | None:
        if self.settings.telegram_proxy_mode == "direct":
            return None
        host = self.settings.telegram_proxy_host
        port = self.settings.telegram_proxy_port
        if not host or not port:
            raise RuntimeError("Telegram proxy address and port are required")
        username = self.secrets.get("telegram_proxy_username")
        password = self.secrets.get("telegram_proxy_password")
        credentials = ""
        if username:
            credentials = quote(username, safe="")
            if password:
                credentials += ":" + quote(password, safe="")
            credentials += "@"
        scheme = "http" if self.settings.telegram_proxy_mode == "http" else "socks5"
        return f"{scheme}://{credentials}{host}:{port}"

    def _create_bot(self, token: str) -> Bot:
        # AiohttpSession uses certifi and keeps TLS verification enabled. This
        # session is shared by polling, messages, file transfers and API checks.
        proxy = self._proxy_url()
        session = AiohttpSession(proxy=proxy, limit=20, timeout=60)
        if proxy is None:
            # aiogram defaults to a one-hour DNS cache. A shorter cache avoids
            # retaining an unreachable Telegram edge address after a route
            # change while preserving the system resolver and verified TLS.
            session._connector_init.update(
                {
                    "use_dns_cache": True,
                    "ttl_dns_cache": 300,
                    "family": socket.AF_UNSPEC,
                    "limit_per_host": 10,
                    "happy_eyeballs_delay": 0.25,
                    "enable_cleanup_closed": True,
                }
            )
        return Bot(token=token, session=session)

    async def start(self) -> None:
        if self.task and not self.task.done():
            return
        token = self.secrets.get("telegram_bot_token")
        if not token:
            raise RuntimeError("Telegram bot token is not configured")
        if not self.settings.telegram_allowed_user_ids:
            raise RuntimeError("At least one allowed Telegram User ID is required")
        self.last_error = None
        self.bot = self._create_bot(token)
        self.dispatcher = Dispatcher()
        router = Router(name="second-mind")
        router.message.register(self._handle_message)
        self.dispatcher.include_router(router)
        await self.inbox.recover_interrupted_downloads()
        await self.outbox.recover_interrupted()
        self.inbound_task = asyncio.create_task(
            self._inbound_loop(), name="telegram-inbound-recovery"
        )
        self.delivery_task = asyncio.create_task(
            self._delivery_loop(), name="telegram-outbox-delivery"
        )
        self.task = asyncio.create_task(
            self.dispatcher.start_polling(self.bot, handle_signals=False),
            name="telegram-long-polling",
        )
        self.task.add_done_callback(self._polling_done)
        self.inbound_wakeup.set()
        self.delivery_wakeup.set()
        try:
            async with asyncio.timeout(10):
                commands = [
                    BotCommand(command="start", description="Начать работу"),
                    BotCommand(command="help", description="Команды и примеры"),
                    BotCommand(command="status", description="Состояние Second Mind"),
                    BotCommand(command="cancel", description="Отменить активный запрос"),
                    BotCommand(command="new", description="Начать новый диалог"),
                ]
                await self._network_operation(
                    "commands.register", lambda: self.bot.set_my_commands(commands)
                )
            self.last_successful_connection_at = self._now()
        except Exception as exc:
            # Registration is retried on the next gateway restart; it must never
            # prevent polling or durable delivery from starting.
            self.last_error = self._safe_error(exc)

    def _polling_done(self, task: asyncio.Task[Any]) -> None:
        if task.cancelled():
            return
        try:
            task.result()
        except Exception as exc:
            self.last_error = self._safe_error(exc)

    async def stop(self) -> None:
        if self.dispatcher and self.task and not self.task.done():
            await self.dispatcher.stop_polling()
        if self.task:
            try:
                await asyncio.wait_for(self.task, timeout=10)
            except (TimeoutError, asyncio.CancelledError):
                self.task.cancel()
        if self.delivery_task:
            self.delivery_task.cancel()
            with suppress(asyncio.CancelledError):
                await self.delivery_task
        if self.inbound_task:
            self.inbound_task.cancel()
            with suppress(asyncio.CancelledError):
                await self.inbound_task
        if self.bot:
            await self.bot.session.close()
        self.task = None
        self.inbound_task = None
        self.delivery_task = None
        self.bot = None
        self.dispatcher = None

    async def restart(self) -> None:
        await self.stop()
        await self.start()

    async def test_connection(self) -> dict[str, Any]:
        token = self.secrets.get("telegram_bot_token")
        if not token:
            raise RuntimeError("Telegram bot token is not configured")
        if self.bot:
            profile = await self._network_operation("bot.get_me", self.bot.get_me)
        else:
            bot = self._create_bot(token)
            try:
                profile = await self._network_operation("bot.get_me", bot.get_me)
            finally:
                await bot.session.close()
        self.last_successful_connection_at = self._now()
        self.last_error = None
        return {
            "ok": True,
            "username": profile.username,
            "display_name": profile.full_name,
            "id": profile.id,
            "connection_mode": self.settings.telegram_proxy_mode,
        }

    async def send(self, user_id: str, text: str) -> None:
        numeric_id = int(user_id)
        if numeric_id not in set(self.settings.telegram_allowed_user_ids):
            raise PermissionError("Telegram recipient is not in the allowlist")
        await self.outbox.enqueue(str(numeric_id), str(numeric_id), text)
        self.delivery_wakeup.set()

    async def _queue_response(
        self, item_id: str, chat_id: int, user_id: int, text: str
    ) -> dict[str, Any]:
        item = await self.outbox.enqueue(str(chat_id), str(user_id), text, item_id)
        self.delivery_wakeup.set()
        return item

    async def _system_command(
        self, command_text: str, chat_id: int, user_id: int
    ) -> str | None:
        parts = command_text.strip().split(maxsplit=1)
        if not parts or not parts[0].startswith("/"):
            return None
        command = parts[0].split("@", 1)[0].casefold()
        if command in {"/automations","/briefing","/notifications","/confirm","/deny","/automation"}:
            return None
        if command == "/start":
            return (
                "**Second Mind готов к работе.**\n\n"
                "Я могу искать факты в общей памяти, создавать и менять задачи, "
                "работать с документами и отвечать через локальную модель. Используйте /help."
            )
        if command == "/help":
            return (
                "**Команды**\n"
                "- /automations — задания, /briefing — сводка, /notifications — уведомления\n"
                "- /status — состояние Core, модели и доставки\n"
                "- /cancel — отменить текущий запрос\n"
                "- /new — новый диалог без удаления долговременной памяти\n\n"
                "После привязки ID на компьютере можно сказать «Отвечай короче», "
                "«Что ты знаешь обо мне?» или «Забудь это».\n"
                "Примеры: `Запомни, что роутер называется Порфирий` или "
                "`Создай задачу позвонить завтра`."
            )
        conversation_id = await self.outbox.conversation_id(str(chat_id))
        if command == "/new":
            await self.outbox.new_conversation(str(chat_id))
            return "Начал новый диалог. Долговременная память и задачи сохранены."
        if command == "/cancel":
            cancelled = self.chat.cancel_conversation(conversation_id)
            return "Активный запрос отменён." if cancelled else "Активного запроса нет."
        if command == "/status":
            llm = await self.chat.llm.health()
            metrics = await self.status_snapshot()
            llm_status = "доступна" if llm.get("available") else "недоступна"
            return (
                "**Состояние Second Mind**\n"
                "- Core: работает\n"
                f"- Локальная модель: {llm_status}\n"
                f"- Telegram API: {'доступен' if metrics.get('api_available') else 'нет подтверждения'}\n"
                f"- Ответов в очереди: {metrics.get('queued', 0)}\n"
                f"- Режим сети: {metrics.get('connection_mode')}"
            )
        if command.startswith("/"):
            return "Неизвестная команда. Используйте /help."
        return None

    async def _typing(self, chat_id: int) -> None:
        started = asyncio.get_running_loop().time()
        notice_sent = False
        while self.bot:
            try:
                await self.bot.send_chat_action(chat_id, ChatAction.TYPING)
                if not notice_sent and asyncio.get_running_loop().time() - started >= 12:
                    status = self.chat.status()
                    message = (
                        "Запрос принят и ожидает локальную модель."
                        if status.get("llm_busy")
                        else "Запрос принят, обработка продолжается."
                    )
                    await self.bot.send_message(chat_id, message)
                    notice_sent = True
            except Exception:
                pass
            await asyncio.sleep(4)

    @staticmethod
    def _is_transient_network_error(exc: BaseException) -> bool:
        return isinstance(
            exc,
            (
                TelegramNetworkError,
                TelegramServerError,
                TelegramRetryAfter,
                aiohttp.ClientError,
                TimeoutError,
                OSError,
            ),
        )

    async def _network_operation(
        self, stage: str, operation: Callable[[], Awaitable[T]]
    ) -> T:
        for attempt in range(1, len(NETWORK_RETRY_DELAYS) + 2):
            started = asyncio.get_running_loop().time()
            logger.info("telegram_api stage=%s attempt=%d status=started", stage, attempt)
            try:
                result = await operation()
                elapsed_ms = int((asyncio.get_running_loop().time() - started) * 1000)
                logger.info(
                    "telegram_api stage=%s attempt=%d status=succeeded duration_ms=%d",
                    stage,
                    attempt,
                    elapsed_ms,
                )
                self.last_successful_connection_at = self._now()
                return result
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if not self._is_transient_network_error(exc):
                    logger.error(
                        "telegram_api stage=%s attempt=%d status=failed error_type=%s error=%s",
                        stage,
                        attempt,
                        type(exc).__name__,
                        self._safe_error(exc),
                    )
                    raise
                if attempt > len(NETWORK_RETRY_DELAYS):
                    logger.error(
                        "telegram_api stage=%s attempt=%d status=exhausted error_type=%s error=%s",
                        stage,
                        attempt,
                        type(exc).__name__,
                        self._safe_error(exc),
                    )
                    raise
                delay = NETWORK_RETRY_DELAYS[attempt - 1]
                if isinstance(exc, TelegramRetryAfter):
                    delay = max(delay, float(exc.retry_after))
                logger.warning(
                    "telegram_api stage=%s attempt=%d status=retry delay_seconds=%.1f "
                    "error_type=%s error=%s",
                    stage,
                    attempt,
                    delay,
                    type(exc).__name__,
                    self._safe_error(exc),
                )
                await asyncio.sleep(delay)
        raise RuntimeError("unreachable Telegram retry state")

    async def _download_attachment(
        self, file_id: str, destination: Path, kind: str
    ) -> None:
        if not self.bot:
            raise RuntimeError("Telegram bot is stopped")
        bot = self.bot
        remote = await self._network_operation(
            f"{kind}.metadata", lambda: bot.get_file(file_id, request_timeout=30)
        )
        if (remote.file_size or 0)>25*1024**2:
            raise ValueError("Файл больше 25 МиБ")
        if not remote.file_path:
            raise RuntimeError("Telegram returned no file path")
        logger.info(
            "telegram_attachment kind=%s stage=metadata status=succeeded size_bytes=%s",
            kind,
            remote.file_size,
        )
        await self._network_operation(
            f"{kind}.download",
            lambda: bot.download_file(remote.file_path, destination=destination, timeout=60),
        )
        if not destination.is_file() or destination.stat().st_size == 0:
            raise OSError("Telegram attachment download produced an empty file")
        logger.info(
            "telegram_attachment kind=%s stage=download status=succeeded size_bytes=%d",
            kind,
            destination.stat().st_size,
        )

    async def _handle_message(self, message: Message) -> None:
        if not self._allowed(message):
            return
        assert message.from_user is not None
        external_id = f"{message.chat.id}:{message.message_id}"
        if message.media_group_id:
            external_id=f"{message.chat.id}:album:{message.media_group_id}"
        item, created = await self.inbox.enqueue(
            "telegram",
            external_id,
            str(message.from_user.id),
            {
                "chat_id": message.chat.id,
                "message_id":message.message_id,"group":message.media_group_id,
                "text": message.text or message.caption,
                "forwarded": bool(message.forward_origin or message.via_bot),
                "has_voice": message.voice is not None,
                "has_photo": bool(message.photo),
                "has_document": message.document is not None,
                "voice_file_id": message.voice.file_id if message.voice else message.audio.file_id if message.audio else None,
                "photo_file_id": message.photo[-1].file_id if message.photo else None,
                "document_file_id": message.document.file_id if message.document else None,
                "document_file_name": message.document.file_name if message.document else None,
                "document_mime_type": message.document.mime_type if message.document else None,
            },
        )
        # Repeated Telegram updates never re-enter inference, including after a
        # processing failure. This prevents duplicate mutations.
        if not created:
            return
        if message.media_group_id:
            await asyncio.sleep(1.55)
        claimed = await self.inbox.claim_processing(item["id"])
        if claimed:
            await self._process_incoming(claimed)

    async def _process_incoming(self, item: dict[str, Any]) -> None:
        payload = dict(item.get("payload") or {})
        chat_id = int(payload["chat_id"])
        user_id = int(item["sender_id"])
        item_id = str(item["id"])
        if chat_id != user_id or user_id not in self.settings.telegram_allowed_user_ids:
            await self.inbox.mark_processing_stage(item_id, "failed", "authorization")
            return
        stage = "received"
        typing_task: asyncio.Task[Any] | None = None
        logger.info(
            "telegram_message inbox_id=%s stage=processing status=started attempt=%s",
            item_id,
            item.get("attempts"),
        )
        try:
            text = str(payload.get("text") or "")
            if payload.get("forwarded"):
                await self.inbox.mark_processing_stage(item_id, "completed", "completed")
                await self._queue_response(item_id,chat_id,user_id,
                    "Пересланное сообщение не выполняю. Укажите своё поручение отдельно.")
                return
            if text.strip().startswith("/"):
                await self.inbox.mark_processing_stage(item_id, "processing", "inference")
                stage = "inference"
                system_answer = await self._system_command(text, chat_id, user_id)
                if system_answer is not None:
                    await self.inbox.mark_processing_stage(
                        item_id, "completed", "completed"
                    )
                    await self._queue_response(item_id, chat_id, user_id, system_answer)
                    return
            typing_task = asyncio.create_task(self._typing(chat_id))
            attachment_ids=[]
            conversation_id = await self.outbox.conversation_id(str(chat_id))
            with tempfile.TemporaryDirectory(prefix="second-mind-") as temp_dir:
                temp_path = Path(temp_dir)
                if payload.get("voice_file_id"):
                    stage = "download"
                    await self.inbox.mark_processing_stage(item_id, "processing", stage)
                    voice_path = temp_path / "voice.ogg"
                    await self._download_attachment(
                        str(payload["voice_file_id"]), voice_path, "voice"
                    )
                    stage = "transcribe"
                    await self.inbox.mark_processing_stage(item_id, "processing", stage)
                    logger.info("telegram_message inbox_id=%s stage=transcribe status=started", item_id)
                    transcription = await self.speech.transcribe(voice_path)
                    text = transcription["text"]
                    logger.info(
                        "telegram_message inbox_id=%s stage=transcribe status=succeeded language=%s",
                        item_id,
                        transcription.get("language"),
                    )
                parts=payload.get("album") or [payload]
                if len(parts)>self.settings.multimodal.max_images:
                    raise ValueError("Превышено ограничение количества вложений")
                for i,part in enumerate(sorted(parts,key=lambda p:p.get("message_id",0))):
                    file_id=part.get("photo_file_id") or part.get("document_file_id")
                    if not file_id:
                        continue
                    stage="download"
                    await self.inbox.mark_processing_stage(item_id,"processing",stage)
                    path=temp_path/f"file-{i}"
                    await self._download_attachment(str(file_id),path,"photo" if part.get("photo_file_id") else "document")
                    name=part.get("document_file_name") or f"photo-{i+1}.jpg"
                    receipt=await self.chat.attachments.receive(name,path.read_bytes(),"telegram",
                         f"{chat_id}:{part.get('message_id',item['external_id'])}",conversation_id)
                    attachment_ids.append(receipt["id"])
                    text=text or "Проанализируй вложения. Укажи видимые данные и неопределённости."
            stage = "inference"
            await self.inbox.mark_processing_stage(item_id, "processing", stage)
            if not text:
                answer = "Поддерживаются текст, голос, изображения и документы."
            else:
                conversation_id = await self.outbox.conversation_id(str(chat_id))
                result = await self.chat.reply(
                    text,
                    conversation_id=conversation_id,
                    transport="telegram",
                    user_id=str(user_id),
                    attachment_ids=attachment_ids,
                    external_id=str(item["external_id"]),
                )
                answer = result.text
            # Processing is committed before delivery. A delivery failure cannot
            # make the incoming update eligible for inference again.
            await self.inbox.mark_processing_stage(item_id, "completed", "completed")
            await self._queue_response(item_id, chat_id, user_id, answer)
            logger.info("telegram_message inbox_id=%s stage=processing status=completed", item_id)
        except asyncio.CancelledError:
            if stage in {"received", "download", "transcribe"}:
                await self.inbox.mark_processing_stage(
                    item_id,
                    "network_failed",
                    stage,
                    "Core stopped before Telegram inference",
                    self._now(),
                )
            else:
                await self.inbox.mark_processing_stage(
                    item_id, "cancelled", stage, "cancelled"
                )
                await self._queue_response(item_id, chat_id, user_id, "Запрос отменён.")
            raise
        except Exception as exc:
            error = self._safe_error(exc)
            if stage == "download" and self._is_transient_network_error(exc):
                next_attempt = (
                    datetime.now(UTC) + timedelta(seconds=NETWORK_RECOVERY_DELAY)
                ).isoformat()
                await self.inbox.mark_processing_stage(
                    item_id, "network_failed", stage, error, next_attempt
                )
                self.last_error = error
                self.inbound_wakeup.set()
                logger.warning(
                    "telegram_message inbox_id=%s stage=download status=deferred "
                    "retry_at=%s error_type=%s error=%s",
                    item_id,
                    next_attempt,
                    type(exc).__name__,
                    error,
                )
                return
            await self.inbox.mark_processing_stage(item_id, "failed", stage, error)
            logger.error(
                "telegram_message inbox_id=%s stage=%s status=failed error_type=%s error=%s",
                item_id,
                stage,
                type(exc).__name__,
                error,
            )
            user_message = (
                "Локальная модель пока недоступна. Попробуйте позже."
                if exc.__class__.__name__ == "LLMUnavailable"
                else "Не удалось обработать запрос. Подробности сохранены в журнале диагностики."
            )
            await self._queue_response(item_id, chat_id, user_id, user_message)
        finally:
            if typing_task:
                typing_task.cancel()
                with suppress(asyncio.CancelledError):
                    await typing_task

    async def _inbound_loop(self) -> None:
        while True:
            item = await self.inbox.claim_recoverable()
            if item:
                await self._process_incoming(item)
                continue
            self.inbound_wakeup.clear()
            with suppress(TimeoutError):
                await asyncio.wait_for(self.inbound_wakeup.wait(), timeout=5)

    @staticmethod
    def _safe_error(exc: BaseException) -> str:
        text = str(exc)
        text = re.sub(
            r"\b(https?|socks5)://[^\s/@:]+:[^\s/@]+@",
            r"\1://***:***@",
            text,
            flags=re.IGNORECASE,
        )
        text = re.sub(r"bot\d+:[A-Za-z0-9_-]+", "bot***", text, flags=re.IGNORECASE)
        text = re.sub(r"\b\d{6,12}:[A-Za-z0-9_-]{20,}\b", "***", text)
        return text[:2000]

    @staticmethod
    def _plain_html(value: str) -> str:
        return html.unescape(re.sub(r"<[^>]+>", "", value))

    async def _send_item(self, item: dict[str, Any]) -> None:
        if int(item["chat_id"]) not in self.settings.telegram_allowed_user_ids:
            raise PermissionError("Получатель уведомлений больше не разрешён")
        if not self.bot:
            raise RuntimeError("Telegram bot is stopped")
        chunks = format_telegram_message(str(item["markdown_text"]))
        delivered_chunks = int(item.get("delivered_chunks") or 0)
        logger.info(
            "telegram_delivery outbox_id=%s attempt=%s status=started "
            "chunks_total=%d chunks_confirmed=%d",
            item["id"],
            item.get("attempts"),
            len(chunks),
            delivered_chunks,
        )
        for chunk in chunks[delivered_chunks:]:
            try:
                sent = await self.bot.send_message(
                    int(item["chat_id"]), chunk.text, parse_mode=chunk.parse_mode
                )
            except TelegramBadRequest as exc:
                if chunk.parse_mode and "pars" in str(exc).casefold():
                    sent = await self.bot.send_message(
                        int(item["chat_id"]), self._plain_html(chunk.text), parse_mode=None
                    )
                else:
                    raise
            await self.outbox.record_chunk(item["id"], sent.message_id)
            delivered_chunks += 1
            logger.info(
                "telegram_delivery outbox_id=%s status=chunk_confirmed chunk=%d/%d",
                item["id"],
                delivered_chunks,
                len(chunks),
            )
        await self.outbox.delivered(item["id"])
        self.last_successful_connection_at = self._now()
        self.last_error = None
        logger.info(
            "telegram_delivery outbox_id=%s status=delivered chunks=%d",
            item["id"],
            len(chunks),
        )

    @staticmethod
    def _retry_delay(exc: BaseException, attempts: int) -> float | None:
        if isinstance(exc, TelegramRetryAfter):
            return float(exc.retry_after) + random.uniform(0.25, 1.25)
        if isinstance(
            exc,
            (TelegramNetworkError, TelegramServerError, aiohttp.ClientError, TimeoutError, OSError),
        ):
            return min(300.0, 2 ** min(attempts, 8)) + random.uniform(0.0, 1.5)
        if isinstance(exc, (TelegramBadRequest, TelegramForbiddenError, TelegramNotFound)):
            return None
        # Unknown exceptions are not retried blindly.
        return None

    async def _delivery_loop(self) -> None:
        while True:
            item = await self.outbox.claim_due()
            if not item:
                self.delivery_wakeup.clear()
                with suppress(TimeoutError):
                    await asyncio.wait_for(self.delivery_wakeup.wait(), timeout=5)
                continue
            try:
                await self._send_item(item)
            except asyncio.CancelledError:
                await self.outbox.failed(
                    item["id"], "Gateway stopped during delivery", next_attempt_at=None if str(item["id"]).startswith("automation:") else self._now()
                )
                raise
            except Exception as exc:
                attempts = int(item.get("attempts") or 1)
                delay = self._retry_delay(exc, attempts)
                if str(item["id"]).startswith("automation:") and isinstance(exc,(TimeoutError,TelegramNetworkError)):
                    # The remote API may have accepted the message. Require an explicit retry.
                    await self.outbox.failed(item["id"], "Нет подтверждения Telegram. Перед повтором проверьте чат.",next_attempt_at=None)
                    continue
                if attempts >= MAX_DELIVERY_ATTEMPTS:
                    delay = None
                next_attempt = (
                    (datetime.now(UTC) + timedelta(seconds=delay)).isoformat()
                    if delay is not None
                    else None
                )
                safe_error = self._safe_error(exc)
                self.last_error = safe_error
                await self.outbox.failed(
                    item["id"], safe_error, next_attempt_at=next_attempt
                )
                log = logger.warning if next_attempt is not None else logger.error
                log(
                    "telegram_delivery outbox_id=%s attempt=%d status=%s "
                    "error_type=%s error=%s",
                    item["id"],
                    attempts,
                    "retry_scheduled" if next_attempt is not None else "failed",
                    type(exc).__name__,
                    safe_error,
                )

    async def retry_delivery(self, outbox_id: str) -> bool:
        retried = await self.outbox.retry(outbox_id)
        if retried:
            self.delivery_wakeup.set()
        return retried

    def status(self) -> dict[str, Any]:
        running = bool(self.task and not self.task.done())
        return {
            "configured": bool(self.secrets.get("telegram_bot_token")),
            "enabled": self.settings.telegram_enabled,
            "running": running,
            "long_polling": "running" if running else "stopped",
            "allowed_users": len(self.settings.telegram_allowed_user_ids),
            "connection_mode": self.settings.telegram_proxy_mode,
            "api_available": bool(self.last_successful_connection_at and not self.last_error),
            "last_successful_connection_at": self.last_successful_connection_at,
            "last_error": self.last_error,
        }

    async def status_snapshot(self) -> dict[str, Any]:
        state = self.status()
        inbox, outbox, counts = await asyncio.gather(
            self.inbox.metrics(), self.outbox.metrics(), self.outbox.counts()
        )
        state.update(
            {
                "last_received_at": inbox.get("last_received_at"),
                "received": int(inbox.get("received") or 0),
                "processed": int(inbox.get("processed") or 0),
                "delivered": int(outbox.get("delivered") or 0),
                "queued": int(outbox.get("queued") or 0),
                "failed_deliveries": int(outbox.get("failed") or 0),
                "retries": int(outbox.get("retries") or 0),
                "outbox": counts,
            }
        )
        return state
