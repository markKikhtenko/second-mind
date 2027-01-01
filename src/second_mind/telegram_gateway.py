from __future__ import annotations

import asyncio
import html
import json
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
from aiogram.types import BotCommand, CallbackQuery, Message

from . import __version__
from .config import AppSettings, SecretStore
from .repositories import InboxRepository, TelegramOutboxRepository
from .services import ChatService, DocumentService, SpeechService
from .telegram_formatting import format_telegram_message
from .telegram_ui import COMMANDS, DENIED, LIFETIME, STALE, Page, TelegramUI, intent, public, short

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
        router.callback_query.register(self._handle_callback)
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
                commands = [BotCommand(command=k, description=v) for k, v in COMMANDS.items()]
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

    async def _system_command(self, command_text: str, chat_id: int, user_id: int) -> str | None:
        parts = command_text.strip().split(maxsplit=1)
        if not parts or not parts[0].startswith("/"):
            return None
        command = parts[0].split("@", 1)[0].casefold()
        if command in {"/automation", "/confirm", "/deny", "/подтвердить", "/отклонить"} or intent(
            command
        ):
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
                + "\n".join(f"/{k} — {v}" for k, v in COMMANDS.items())
                + (
                    "\n\nПривяжите свой ID в профиле Desktop. Спросите «Что просрочено?» "
                    "или откройте /briefing для поручений и инициатив. "
                    "Для автоматизаций доступна /automation. Подтверждения — кнопками или /confirm и /deny с прежним кодом."
                )
            )
        conversation_id = await self.outbox.conversation_id(str(chat_id))
        if command == "/new":
            await self.outbox.new_conversation(str(chat_id))
            return "Начал новый диалог. Долговременная память и задачи сохранены."
        if command == "/cancel":
            cancelled = self.chat.cancel_conversation(conversation_id)
            return "Активный запрос отменён." if cancelled else "Активного запроса нет."
        if command == "/status":
            llm = {}
            with suppress(Exception):
                async with asyncio.timeout(4):
                    llm = await self.chat.llm.health()
            metrics = await self.status_snapshot()
            ui = TelegramUI(self.chat, user_id, conversation_id)
            active = "нет доступа"
            if await ui.owner() is not None:
                with suppress(PermissionError):
                    await ui.read("list_assignments")
                    count = await ui.db.fetch_one(
                        "SELECT count(*) AS n FROM assignments WHERE status NOT IN ('completed','cancelled','stale')"
                    )
                    active = str(count["n"])
            model = llm.get("current_model") or self.settings.llm_model or "не выбрана"
            return (
                f"**Second Mind v{__version__}**\nCore · работает\n"
                f"Runtime · {'доступен' if llm.get('available') else 'недоступен'}\n"
                f"Модель · {short(model)}\n"
                f"Telegram · {'на связи' if metrics['api_available'] else 'нет подтверждения'}\n"
                f"Активных поручений · {active}\n"
                f"Доставка · в очереди {metrics['queued']}, ошибок {metrics['failed_deliveries']}"
            )
        if command.startswith("/"):
            return "Неизвестная команда. Используйте /help."
        return None

    async def _typing(self, chat_id, progress):
        started = asyncio.get_running_loop().time()
        shown = None
        labels = {
            "voice": "Распознаю голос…",
            "processing": "Обрабатываю запрос…",
            "search": "Ищу информацию…",
            "action": "Выполняю действие…",
        }
        while self.bot:
            with suppress(Exception):
                await self.bot.send_chat_action(chat_id, ChatAction.TYPING)
            stage = progress.get("stage")
            if stage and stage != shown and asyncio.get_running_loop().time() - started >= 4:
                text = labels[stage]
                if progress.get("transcript"):
                    text = "Распознано · " + short(progress["transcript"], 600) + "\n\n" + text
                with suppress(Exception):
                    if "edit" in progress:
                        await self.bot.edit_message_text(
                            text, chat_id=chat_id, message_id=progress["edit"]
                        )
                    else:
                        sent = await self.bot.send_message(chat_id, text)
                        progress["edit"] = sent.message_id
                    shown = stage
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

    async def _network_operation(self, stage: str, operation: Callable[[], Awaitable[T]]) -> T:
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

    async def _download_attachment(self, file_id: str, destination: Path, kind: str) -> None:
        if not self.bot:
            raise RuntimeError("Telegram bot is stopped")
        bot = self.bot
        remote = await self._network_operation(
            f"{kind}.metadata", lambda: bot.get_file(file_id, request_timeout=30)
        )
        if (remote.file_size or 0) > 25 * 1024**2:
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

    async def _handle_callback(self, query: CallbackQuery) -> None:
        message = query.message
        user = query.from_user.id
        claimed = None
        if (
            isinstance(message, Message)
            and message.chat.type == ChatType.PRIVATE
            and user == message.chat.id
            and user in self.settings.telegram_allowed_user_ids
            and not (message.forward_origin or message.via_bot or query.inline_message_id)
            and re.fullmatch(r"[\w-]{22}", query.data or "", re.ASCII)
        ):
            ui = TelegramUI(self.chat, user, await self.outbox.conversation_id(str(user)))
            generation = await ui.owner()
            if generation is not None:
                # The last delivered chunk carries the keyboard. Bind the entire
                # screen to one Inbox key, even if different buttons race.
                row = await self.inbox.db.fetch_one(
                    """
                    SELECT i.id,json_extract(i.payload_json,'$.ui') AS ui
                    FROM telegram_outbox o JOIN inbox i ON i.id=o.inbox_id
                    WHERE o.status='delivered' AND o.chat_id=? AND o.recipient_id=?
                    AND i.sender_id=? AND i.transport='telegram' AND o.created_at>=?
                    AND json_extract(o.telegram_message_ids_json,'$[#-1]')=?
                    ORDER BY o.rowid DESC LIMIT 1""",
                    (
                        str(user),
                        str(user),
                        str(user),
                        (datetime.now(UTC) - LIFETIME).isoformat(),
                        message.message_id,
                    ),
                )
                screen = json.loads(row["ui"]) if row and row["ui"] else {}
                if (
                    screen.get("generation") == generation
                    and screen.get("conversation") == ui.conversation
                    and screen.get("expires", "") > self._now()
                    and query.data in screen.get("actions", {})
                ):
                    item, created = await self.inbox.enqueue(
                        "telegram",
                        "button:" + row["id"],
                        str(user),
                        dict(
                            chat_id=user,
                            edit=message.message_id,
                            callback=screen["actions"][query.data],
                            generation=generation,
                            conversation=ui.conversation,
                            expires=screen["expires"],
                        ),
                    )
                    if created:
                        claimed = await self.inbox.claim_processing(item["id"])
        with suppress(Exception):
            async with asyncio.timeout(2):
                await self.bot.answer_callback_query(query.id, text=None if claimed else STALE)
        if claimed:
            await self._process_incoming(claimed)

    async def _respond(self, item, ui, text, attachment_ids, progress):
        payload = item["payload"]
        action = payload.get("callback")
        view = None if attachment_ids else intent(text)
        command, _, key = text.strip().partition(" ")
        command = command.split("@")[0].casefold()
        if command in ("/confirm", "/deny", "/подтвердить", "/отклонить") and not attachment_ids:
            action = dict(approval=key.strip(), confirm=command in ("/confirm", "/подтвердить"))
        if view or action:
            if await ui.owner() is None:
                return Page(DENIED)
            if action:
                if "approval" in action:
                    return await ui.resolve(action)
                return await ui.render(action)
            return await ui.render(dict(view=view))
        if not text:
            return Page("Поддерживаются текст, голос, изображения и документы.")
        result = await self.chat.reply(
            text,
            conversation_id=ui.conversation,
            transport="telegram",
            user_id=ui.user,
            attachment_ids=attachment_ids,
            external_id=str(item["external_id"]),
            progress=lambda stage: progress.update(stage=stage),
        )
        return await ui.reply(result)

    async def _finish(self, item, ui, page, generation, edit):
        item_id = item["id"]
        if page.rows and generation is None:
            page = Page(DENIED)
        if page.rows or edit or generation is not None:
            screen = dict(
                rows=page.rows,
                actions=page.actions,
                edit=edit,
                conversation=ui.conversation,
                generation=generation,
                expires=(datetime.now(UTC) + LIFETIME).isoformat(),
            )
            await self.inbox.db.execute(
                "UPDATE inbox SET payload_json=json_set(payload_json,'$.ui',json(?)) WHERE id=?",
                (json.dumps(screen, ensure_ascii=False), item_id),
            )
        await self.inbox.mark_processing_stage(item_id, "completed", "completed")
        await self._queue_response(item_id, int(ui.user), int(ui.user), public(page.text))

    async def _handle_message(self, message: Message) -> None:
        if not self._allowed(message):
            return
        assert message.from_user is not None
        external_id = f"{message.chat.id}:{message.message_id}"
        if message.media_group_id:
            external_id = f"{message.chat.id}:album:{message.media_group_id}"
        item, created = await self.inbox.enqueue(
            "telegram",
            external_id,
            str(message.from_user.id),
            {
                "chat_id": message.chat.id,
                "message_id": message.message_id,
                "group": message.media_group_id,
                "text": message.text or message.caption,
                "forwarded": bool(message.forward_origin or message.via_bot),
                "has_voice": message.voice is not None,
                "has_photo": bool(message.photo),
                "has_document": message.document is not None,
                "voice_file_id": message.voice.file_id
                if message.voice
                else message.audio.file_id
                if message.audio
                else None,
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
        progress = {}
        generation = None
        transcript = ""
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
                await self._queue_response(
                    item_id,
                    chat_id,
                    user_id,
                    "Пересланное сообщение не выполняю. Укажите своё поручение отдельно.",
                )
                return
            if text.strip().startswith("/"):
                await self.inbox.mark_processing_stage(item_id, "processing", "inference")
                stage = "inference"
                system_answer = await self._system_command(text, chat_id, user_id)
                if system_answer is not None:
                    await self.inbox.mark_processing_stage(item_id, "completed", "completed")
                    await self._queue_response(item_id, chat_id, user_id, system_answer)
                    return
            if "callback" not in payload:
                progress["stage"] = "processing"
                typing_task = asyncio.create_task(self._typing(chat_id, progress))
            attachment_ids = []
            conversation_id = await self.outbox.conversation_id(str(chat_id))
            ui = TelegramUI(self.chat, user_id, conversation_id)
            generation = await ui.owner()
            if "callback" in payload and (
                generation is None
                or generation != payload["generation"]
                or conversation_id != payload["conversation"]
                or payload["expires"] <= self._now()
            ):
                await self.inbox.mark_processing_stage(item_id, "failed", "authorization")
                return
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
                    logger.info(
                        "telegram_message inbox_id=%s stage=transcribe status=started", item_id
                    )
                    progress["stage"] = "voice"
                    transcription = await self.speech.transcribe(voice_path)
                    progress["stage"] = "processing"
                    if self.settings.telegram_show_transcript:
                        transcript = transcription["text"]
                        progress["transcript"] = transcript
                    text = transcription["text"]
                    logger.info(
                        "telegram_message inbox_id=%s stage=transcribe status=succeeded language=%s",
                        item_id,
                        transcription.get("language"),
                    )
                parts = payload.get("album") or [payload]
                if len(parts) > self.settings.multimodal.max_images:
                    raise ValueError("Превышено ограничение количества вложений")
                for i, part in enumerate(sorted(parts, key=lambda p: p.get("message_id", 0))):
                    file_id = part.get("photo_file_id") or part.get("document_file_id")
                    if not file_id:
                        continue
                    stage = "download"
                    await self.inbox.mark_processing_stage(item_id, "processing", stage)
                    path = temp_path / f"file-{i}"
                    await self._download_attachment(
                        str(file_id), path, "photo" if part.get("photo_file_id") else "document"
                    )
                    name = part.get("document_file_name") or f"photo-{i + 1}.jpg"
                    receipt = await self.chat.attachments.receive(
                        name,
                        path.read_bytes(),
                        "telegram",
                        f"{chat_id}:{part.get('message_id', item['external_id'])}",
                        conversation_id,
                    )
                    attachment_ids.append(receipt["id"])
                    text = (
                        text or "Проанализируй вложения. Укажи видимые данные и неопределённости."
                    )
            stage = "inference"
            await self.inbox.mark_processing_stage(item_id, "processing", stage)
            try:
                page = await self._respond(item, ui, text, attachment_ids, progress)
            except PermissionError:
                page = Page(DENIED)
            except ValueError:
                page = Page(
                    STALE if "callback" in payload else "Проверьте запрос или откройте /help."
                )
            if transcript:
                page.text = "**Распознано**\n" + transcript + "\n\n" + page.text
            if typing_task:
                typing_task.cancel()
                with suppress(asyncio.CancelledError):
                    await typing_task
            await self._finish(
                item, ui, page, generation, payload.get("edit") or progress.get("edit")
            )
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
                await self.inbox.mark_processing_stage(item_id, "cancelled", stage, "cancelled")
                await self._failure_response(item, progress, generation, "Запрос отменён.")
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
            await self._failure_response(item, progress, generation, user_message)
        finally:
            if typing_task:
                typing_task.cancel()
                with suppress(asyncio.CancelledError):
                    await typing_task

    async def _failure_response(self, item, progress, generation, text):
        payload = item["payload"]
        edit = payload.get("edit") or progress.get("edit")
        if edit:
            await self.inbox.db.execute(
                "UPDATE inbox SET payload_json=json_set(payload_json,'$.ui',json(?)) WHERE id=?",
                (
                    json.dumps(
                        dict(
                            edit=edit,
                            generation=generation,
                            conversation=payload.get("conversation"),
                        )
                    ),
                    item["id"],
                ),
            )
        if progress.get("transcript"):
            text = "**Распознано**\n" + progress["transcript"] + "\n\n" + text
        await self._queue_response(
            item["id"], payload["chat_id"], int(item["sender_id"]), public(text)
        )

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

    async def _deliver_chunk(self, chat_id, text, parse_mode, markup, edit):
        if edit:
            try:
                await self.bot.edit_message_text(
                    text,
                    chat_id=chat_id,
                    message_id=edit,
                    parse_mode=parse_mode,
                    reply_markup=markup,
                )
                return edit
            except (TelegramBadRequest, TelegramNotFound) as exc:
                error = str(exc).casefold()
                if "message is not modified" in error:
                    return edit
                if parse_mode and "pars" in error:
                    return await self._deliver_chunk(
                        chat_id, self._plain_html(text), None, markup, edit
                    )
                if (
                    not isinstance(exc, TelegramNotFound)
                    and "not found" not in error
                    and "can't be edited" not in error
                ):
                    raise
        try:
            sent = await self.bot.send_message(
                chat_id, text, parse_mode=parse_mode, reply_markup=markup
            )
        except TelegramBadRequest as exc:
            if not parse_mode or "pars" not in str(exc).casefold():
                raise
            sent = await self.bot.send_message(
                chat_id, self._plain_html(text), parse_mode=None, reply_markup=markup
            )
        return sent.message_id

    async def _send_item(self, item: dict[str, Any]) -> None:
        if int(item["chat_id"]) not in self.settings.telegram_allowed_user_ids or str(
            item["chat_id"]
        ) != str(item["recipient_id"]):
            raise PermissionError("Получатель уведомлений больше не разрешён")
        if not self.bot:
            raise RuntimeError("Telegram bot is stopped")
        chat_id = int(item["chat_id"])
        screen = {}
        if item.get("inbox_id"):
            row = await self.inbox.db.fetch_one(
                "SELECT json_extract(payload_json,'$.ui') AS ui FROM inbox WHERE id=?",
                (item["inbox_id"],),
            )
            if row and row["ui"]:
                screen = json.loads(row["ui"])
        if str(item["id"]).startswith("automation:workspace:"):
            owner = await self.chat.profile.state()
            if not self.chat.profile.authorized(owner, "telegram", str(chat_id)):
                raise PermissionError("Привязка Telegram изменилась")
        if screen.get("generation") is not None:
            ui = TelegramUI(self.chat, chat_id, screen["conversation"])
            if await ui.owner() != screen["generation"]:
                raise PermissionError("Привязка Telegram изменилась")
        keyboard = (
            Page.keyboard(screen.get("rows")) if screen.get("expires", "") > self._now() else None
        )
        chunks = format_telegram_message(public(str(item["markdown_text"])))
        delivered_chunks = int(item.get("delivered_chunks") or 0)
        for index, chunk in enumerate(chunks[delivered_chunks:], delivered_chunks):
            markup = keyboard if index == len(chunks) - 1 else None
            edit = screen.get("edit") if not index else None
            message_id = await self._deliver_chunk(
                chat_id, chunk.text, chunk.parse_mode, markup, edit
            )
            await self.outbox.record_chunk(item["id"], message_id)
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
                    item["id"],
                    "Gateway stopped during delivery",
                    next_attempt_at=None
                    if str(item["id"]).startswith("automation:")
                    else self._now(),
                )
                raise
            except Exception as exc:
                attempts = int(item.get("attempts") or 1)
                delay = self._retry_delay(exc, attempts)
                if str(item["id"]).startswith("automation:") and isinstance(
                    exc, (TimeoutError, TelegramNetworkError)
                ):
                    # The remote API may have accepted the message. Require an explicit retry.
                    await self.outbox.failed(
                        item["id"],
                        "Нет подтверждения Telegram. Перед повтором проверьте чат.",
                        next_attempt_at=None,
                    )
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
                await self.outbox.failed(item["id"], safe_error, next_attempt_at=next_attempt)
                log = logger.warning if next_attempt is not None else logger.error
                log(
                    "telegram_delivery outbox_id=%s attempt=%d status=%s error_type=%s error=%s",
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
