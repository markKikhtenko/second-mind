from __future__ import annotations

import asyncio
import sys
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path

from . import __version__
from .agent_engine import AgentEngineStore
from .attachment_api import register_tools
from .attachments import AttachmentManager
from .automation_api import AutomationCommands
from .config import AppSettings, ConfigManager, SecretStore
from .db import Database
from .integrations import IntegrationManager
from .llm import LMStudioProvider
from .memory_engine import (
    EmbeddingEngine,
    EntityRepository,
    MemoryEngine,
    SQLiteVectorStore,
)
from .proactive import ProactiveEngine
from .repositories import (
    ConversationRepository,
    DocumentRepository,
    ExecutionLogRepository,
    InboxRepository,
    MemoryRepository,
    ProjectRepository,
    ReminderRepository,
    TaskRepository,
    TelegramOutboxRepository,
)
from .services import ChatService, DocumentService, SchedulerService, SpeechService
from .storage import StorageManager
from .system import windows_autostart_enabled
from .telegram_gateway import TelegramGateway
from .tools import SystemTools
from .updates import UpdateService
from .workspace import Workspace


class ModelGate(asyncio.Lock):
    """Background inference waits outside the FIFO while interactive callers queue."""
    @asynccontextmanager
    async def background(self):
        while self.locked():
            await asyncio.sleep(0.05)
        async with self:
            yield

class Container:
    def __init__(
        self,
        settings: AppSettings | None = None,
        config_manager: ConfigManager | None = None,
        secret_store: SecretStore | None = None,
    ) -> None:
        self.started_at = datetime.now(UTC)
        self.config_manager = config_manager or ConfigManager()
        self.settings = settings or self.config_manager.load()
        if sys.platform == "win32":
            self.settings.autostart_enabled = windows_autostart_enabled()
        self.secrets = secret_store or SecretStore()
        self.db = Database(self.settings.database_path)
        self.tasks = TaskRepository(self.db)
        self.memories = MemoryRepository(self.db)
        self.projects = ProjectRepository(self.db)
        self.conversations = ConversationRepository(self.db)
        self.reminders = ReminderRepository(self.db)
        self.inbox = InboxRepository(self.db)
        self.telegram_outbox = TelegramOutboxRepository(self.db)
        self.logs = ExecutionLogRepository(self.db)
        self.storage = StorageManager(
            self.settings, self.config_manager, self.db, self.logs
        )
        self.documents = DocumentRepository(self.db)
        self.agent_engine = AgentEngineStore(self.db, self.settings)
        self.integrations = IntegrationManager(self.db, self.settings, self.secrets)
        self.llm = LMStudioProvider(self.settings, self.secrets)
        self.model_lock = ModelGate()
        self.embedding_engine = EmbeddingEngine(self.settings, self.secrets, self.llm)
        self.vector_store = SQLiteVectorStore(self.db)
        self.entities = EntityRepository(self.db)
        self.memory_engine = MemoryEngine(
            self.db,
            self.settings,
            self.embedding_engine,
            self.vector_store,
            self.memories,
            self.documents,
            self.entities,
            model_lock=self.model_lock,
        )
        self.speech = SpeechService(self.settings)
        self.attachments=AttachmentManager(self)
        self.document_service = DocumentService(self.settings, self.documents,self.attachments)
        self.speech.model_lock=self.model_lock
        self.tools = SystemTools(
            self.tasks,
            self.memories,
            self.projects,
            self.reminders,
            self.documents,
            entities=self.entities,
            memory_engine=self.memory_engine,
            control=self.agent_engine,
            integrations=self.integrations,
        )
        register_tools(self)
        self.integrations.attach(self.tools, self.agent_engine)
        self.chat = ChatService(
            self.llm,
            self.conversations,
            self.memories,
            self.tasks,
            self.tools,
            self.logs,
            self.agent_engine,
            self.settings,
            memory_engine=self.memory_engine,
            model_lock=self.model_lock,
        )
        self.chat.attachments=self.attachments
        self.telegram = TelegramGateway(
            self.settings,
            self.secrets,
            self.inbox,
            self.telegram_outbox,
            self.chat,
            self.speech,
            self.document_service,
        )
        self.chat.telegram_status = self.telegram.status_snapshot
        self.tools.telegram_sender = self.telegram.send
        self.scheduler = SchedulerService(self.reminders, self.logs, self.storage)
        self.automations = ProactiveEngine(self)
        self.scheduler.automations = self.automations
        self.chat.automation_commands = AutomationCommands(self)
        self.workspace = Workspace(self)
        self.scheduler.telegram_sender = self.telegram.send
        self.updates = UpdateService(self.settings, __version__)
        self._llm_warmup_task: asyncio.Task[None] | None = None
        self.llm_warmup_status: dict[str, object] = {"status": "idle"}
        self.last_diagnostic_tests: dict[str, dict] = {}

    async def start(self) -> None:
        await self.db.initialize()
        await self.agent_engine.initialize()
        await self.integrations.start()
        self.settings.attachments_dir.mkdir(parents=True, exist_ok=True)
        self.attachments.recovery=asyncio.create_task(self.attachments.recover())
        self.memory_engine.start()
        await self.automations.recover()
        self.scheduler.start()
        if self.settings.llm_warmup_on_start:
            self.start_llm_warmup()
        if self.settings.telegram_enabled:
            try:
                await self.telegram.start()
            except Exception as exc:
                self.telegram.last_error = str(exc)
                await self.logs.errors.record("telegram", "connection")

    async def stop(self) -> None:
        if self._llm_warmup_task and not self._llm_warmup_task.done():
            self._llm_warmup_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._llm_warmup_task
        if self.attachments.recovery:
            self.attachments.recovery.cancel()
            with suppress(asyncio.CancelledError):
                await self.attachments.recovery
        pending=list(self.attachments.active.values())
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending,return_exceptions=True)
        await self.scheduler.stop()
        await self.automations.stop()
        await self.memory_engine.stop()
        await self.integrations.stop()
        await self.telegram.stop()

    def start_llm_warmup(self, model: str | None = None, *, restart: bool = False) -> None:
        if self._llm_warmup_task and not self._llm_warmup_task.done():
            if not restart:
                return
            self._llm_warmup_task.cancel()

        async def run() -> None:
            self.llm_warmup_status = {"status": "loading", "model": model or self.settings.llm_model}
            try:
                async with self.model_lock.background():
                    result = await self.llm.warmup(model)
                self.llm_warmup_status = {"status": "loaded", **result}
            except Exception as exc:
                self.llm_warmup_status = {"status": "failed", "error": str(exc)}
                await self.logs.errors.record("llm", "failed")

        self._llm_warmup_task = asyncio.create_task(run(), name="llm-warmup")

    def cancel_llm_warmup(self) -> None:
        if self._llm_warmup_task and not self._llm_warmup_task.done():
            self._llm_warmup_task.cancel()
        self.llm_warmup_status = {"status": "disabled"}

    def save_settings(self) -> None:
        self.config_manager.save(self.settings)

    @classmethod
    def for_data_dir(cls, data_dir: Path, secret_store: SecretStore) -> Container:
        manager = ConfigManager(data_dir / "config.json")
        settings = AppSettings(data_dir=data_dir)
        return cls(settings=settings, config_manager=manager, secret_store=secret_store)
