from __future__ import annotations

import asyncio
import json
import os
import sys
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any

import httpx
from fastapi import APIRouter, FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import JSONResponse

from . import __version__
from .attachment_api import register_media
from .automation_api import register_api, rejected
from .automation_rules import RuleError
from .config import AppSettings
from .container import Container
from .diagnostic_probes import failure_code
from .diagnostics import register_diagnostics
from .llm import LLMUnavailable
from .memory_engine import EmbeddingUnavailable
from .profile_api import register_profile
from .repositories import utcnow
from .schemas import (
    AgentConfigCreate,
    AgentConfigUpdate,
    ChatRequest,
    ChatResponse,
    EntityCreate,
    EntityLinkCreate,
    EntityUpdate,
    MemoryCreate,
    MemoryUpdate,
    PlaygroundRequest,
    ProjectCreate,
    ProjectUpdate,
    ReminderCreate,
    ReminderUpdate,
    SettingsPatch,
    SkillPathRequest,
    SkillPayload,
    SkillToggle,
    StorageCleanupRequest,
    StorageExportRequest,
    StoragePathRequest,
    TaskCreate,
    TaskUpdate,
    ToolPolicyUpdate,
)
from .storage import StorageError
from .system import diagnostics, set_windows_autostart
from .tools import ToolContext
from .updates import UpdateError
from .user_errors import explain

MAX_UPLOAD_BYTES = 50 * 1024 * 1024


def public_settings(container: Container) -> dict[str, Any]:
    data = container.settings.model_dump(mode="json")
    data.update(
        {
            "telegram_token_configured": bool(container.secrets.get("telegram_bot_token")),
            "telegram_proxy_username_configured": bool(
                container.secrets.get("telegram_proxy_username")
            ),
            "telegram_proxy_password_configured": bool(
                container.secrets.get("telegram_proxy_password")
            ),
            "llm_api_token_configured": bool(container.secrets.get("llm_api_token")),
        }
    )
    return data


def create_app(container: Container | None = None) -> FastAPI:
    target = container or Container()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await target.start()
        yield
        await target.stop()

    app = FastAPI(
        title="Second Mind Core",
        version=__version__,
        description="Loopback-only API for the Second Mind desktop and gateways.",
        lifespan=lifespan,
    )
    app.state.container = target
    app.add_exception_handler(RuleError,rejected)

    @app.exception_handler(ValueError)
    async def invalid_input(_:Request,exc:ValueError)->JSONResponse:
        return JSONResponse(status_code=422,content={"detail":str(exc)[:250] if type(exc) is ValueError else "Недопустимые данные"})

    @app.exception_handler(LLMUnavailable)
    async def llm_unavailable(request: Request, exc: LLMUnavailable) -> JSONResponse:
        if request.url.path not in {"/api/chat", "/api/playground"}:
            await target.logs.errors.record("llm", failure_code(exc))
        return JSONResponse(status_code=503, content={"detail": explain(exc, "llm"), "component": "llm"})

    @app.exception_handler(EmbeddingUnavailable)
    async def embedding_unavailable(_: Request, exc: EmbeddingUnavailable) -> JSONResponse:
        await target.logs.errors.record("embedding", failure_code(exc))
        return JSONResponse(
            status_code=503, content={"detail": explain(exc, "embeddings"), "component": "embeddings"}
        )

    @app.exception_handler(UpdateError)
    async def update_error(_: Request, exc: UpdateError) -> JSONResponse:
        await target.logs.errors.record("updates", "failed")
        return JSONResponse(status_code=409, content={"detail": str(exc), "component": "updates"})

    @app.exception_handler(StorageError)
    async def storage_error(_: Request, exc: StorageError) -> JSONResponse:
        await target.logs.errors.record("backup", "failed")
        return JSONResponse(status_code=409, content={"detail": str(exc), "component": "storage"})

    router = APIRouter(prefix="/api")

    register_diagnostics(router, target)
    register_api(router,target)
    register_media(router,target)
    register_profile(router,target.chat.profile)
    from .workspace import summary
    from .workspace_models import Settings as WorkspaceSettings

    @router.get("/workspace")
    async def workspace():
        return await target.workspace.owner("get_workspace")

    @router.put("/workspace/settings")
    async def configure_workspace(payload:dict[str,Any],restart:bool=False):
        return await target.workspace.configure(WorkspaceSettings.model_validate(payload),restart=restart)

    @router.post("/workspace/{operation}")
    async def run_workspace(operation:str,payload:dict[str,Any]):
        return await target.workspace.owner(operation,payload)

    @router.get("/ping")
    async def ping() -> dict[str, Any]:
        return {"status": "ok", "version": __version__, "pid": os.getpid()}

    @router.get("/health")
    async def health() -> dict[str, Any]:
        llm, inbox, telegram, integrations_status = await asyncio.gather(
            target.llm.health(),
            target.inbox.counts(),
            target.telegram.status_snapshot(),
            target.integrations.list_integrations(),
        )
        llm["warmup"] = target.llm_warmup_status
        task_count = await target.db.fetch_one(
            "SELECT COUNT(*) AS count FROM tasks WHERE status IN ('open','in_progress')"
        )
        memory_count = await target.db.fetch_one("SELECT COUNT(*) AS count FROM memories")
        request_stats = await target.db.fetch_one(
            """SELECT COUNT(*) AS count, COALESCE(AVG(duration_ms),0) AS avg_ms
            FROM execution_log WHERE action='chat'"""
        )
        last_error = await target.db.fetch_one(
            "SELECT action,details_json,created_at FROM execution_log WHERE status='failed' ORDER BY created_at DESC LIMIT 1"
        )
        recent_activity = await target.logs.list(8)
        orchestrator = target.chat.status()
        current_run = (
            await target.agent_engine.run_detail(orchestrator["running"][0])
            if orchestrator["running"]
            else None
        )
        orchestrator["current"] = current_run
        return {
            "status": "ok",
            "time": utcnow(),
            "automations": await target.automations.metrics(),
            "workspace": await target.db.run(summary),
            "uptime_seconds": max(
                0, int((datetime.now(UTC) - target.started_at).total_seconds())
            ),
            "core": {"available": True, "version": app.version},
            "llm": llm,
            "telegram": telegram,
            "mcp": {"available": True, "tools": len(target.tools.specs)},
            "integrations": {
                "total": len(integrations_status),
                "connected": sum(
                    item.get("state") == "connected" for item in integrations_status
                ),
                "errors": sum(
                    item.get("state") in {"error", "unavailable"}
                    for item in integrations_status
                ),
                "external_tools": sum(
                    int(item.get("available_tools") or 0) for item in integrations_status
                ),
            },
            "speech": target.speech.status(),
            "queue": inbox,
            "orchestrator": orchestrator,
            "open_tasks": int((task_count or {}).get("count", 0)),
            "memories": int((memory_count or {}).get("count", 0)),
            "requests": int((request_stats or {}).get("count", 0)),
            "average_request_ms": float((request_stats or {}).get("avg_ms", 0)),
            "last_error": last_error,
            "recent_activity": recent_activity,
            "updates": target.updates.status(),
            "system": diagnostics(),
        }

    @router.get("/settings")
    async def get_settings() -> dict[str, Any]:
        return public_settings(target)

    @router.patch("/settings")
    async def patch_settings(patch: SettingsPatch) -> dict[str, Any]:
        changes = patch.model_dump(exclude_unset=True)
        telegram_token = changes.pop("telegram_token", None)
        telegram_proxy_username = changes.pop("telegram_proxy_username", None)
        telegram_proxy_password = changes.pop("telegram_proxy_password", None)
        llm_api_token = changes.pop("llm_api_token", None)
        old_autostart = target.settings.autostart_enabled
        old_embedding = (
            target.settings.embedding_model,
            target.settings.embedding_preprocessing_version,
        )
        telegram_keys = {
            "telegram_enabled",
            "telegram_allowed_user_ids",
            "telegram_proxy_mode",
            "telegram_proxy_host",
            "telegram_proxy_port",
        }
        telegram_changed = any(
            getattr(target.settings, key) != changes[key] for key in telegram_keys & changes.keys()
        ) or any(
            value is not None
            for value in (telegram_token, telegram_proxy_username, telegram_proxy_password)
        )
        try:
            candidate = AppSettings.model_validate(
                target.settings.model_copy(update=changes).model_dump()
            )
            whisper_changed = any(
                key in changes
                and getattr(target.settings, key) != getattr(candidate, key)
                for key in (
                    "whisper_model",
                    "whisper_device",
                    "whisper_compute_type",
                    "whisper_language",
                )
            )
            if whisper_changed:
                await target.speech.unload()
            if candidate.autostart_enabled != old_autostart:
                set_windows_autostart(candidate.autostart_enabled)
            # Proxy fields form one validated unit. Apply address/port before the
            # non-direct mode because settings use assignment validation.
            proxy_fields = (
                ["telegram_proxy_mode", "telegram_proxy_host", "telegram_proxy_port"]
                if candidate.telegram_proxy_mode == "direct"
                else ["telegram_proxy_host", "telegram_proxy_port", "telegram_proxy_mode"]
            )
            ordered_fields = proxy_fields + [
                key
                for key in target.settings.__class__.model_fields
                if key not in {"telegram_proxy_host", "telegram_proxy_port", "telegram_proxy_mode"}
            ]
            for key in ordered_fields:
                setattr(target.settings, key, getattr(candidate, key))
            if telegram_token is not None:
                target.secrets.set("telegram_bot_token", telegram_token)
            if telegram_proxy_username is not None:
                target.secrets.set("telegram_proxy_username", telegram_proxy_username)
            if telegram_proxy_password is not None:
                target.secrets.set("telegram_proxy_password", telegram_proxy_password)
            if llm_api_token is not None:
                target.secrets.set("llm_api_token", llm_api_token)
            if "telegram_allowed_user_ids" in changes:
                state=await target.chat.profile.state()
                if state["telegram_id"] and state["telegram_id"] not in map(str,candidate.telegram_allowed_user_ids):
                    await target.chat.profile.configure(state["learning"],None)
            target.save_settings()
            new_embedding = (
                target.settings.embedding_model,
                target.settings.embedding_preprocessing_version,
            )
            if old_embedding != new_embedding:
                await target.memory_engine.reindex()
            if "embedding_index_paused" in changes and not candidate.embedding_index_paused:
                target.memory_engine._wake.set()
            if {"llm_warmup_on_start", "llm_base_url", "llm_model"} & changes.keys():
                if candidate.llm_warmup_on_start:
                    target.start_llm_warmup(
                        restart=bool({"llm_base_url", "llm_model"} & changes.keys())
                    )
                else:
                    target.cancel_llm_warmup()
            if telegram_changed:
                if candidate.telegram_enabled:
                    try:
                        await target.telegram.restart()
                    except Exception as exc:
                        target.telegram.last_error = target.telegram._safe_error(exc)
                        raise HTTPException(status_code=503, detail=explain(exc, "telegram")) from exc
                else:
                    await target.telegram.stop()
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return public_settings(target)

    @router.get("/models")
    async def models(
        base_url: str | None = Query(default=None, min_length=1, max_length=2_000),
    ) -> list[dict[str, Any]]:
        # The settings screen deliberately passes its current edit value here so
        # users can discover models before committing a new Runtime address.
        return await target.llm.list_models(base_url=base_url)

    @router.get("/llm/connection")
    async def llm_connection(
        base_url: str | None = Query(default=None, min_length=1, max_length=2_000),
    ) -> dict[str, Any]:
        return await target.llm.connection_status(base_url=base_url)

    @router.post("/llm/warmup")
    async def llm_warmup() -> dict[str, Any]:
        target.llm_warmup_status = {
            "status": "loading",
            "model": target.settings.llm_model,
        }
        try:
            async with target.model_lock:
                result = await target.llm.warmup()
        except Exception as exc:
            target.llm_warmup_status = {"status": "failed", "error": str(exc)}
            raise
        target.llm_warmup_status = {"status": "loaded", **result}
        return target.llm_warmup_status

    @router.get("/embeddings/connection")
    async def embedding_connection() -> dict[str, Any]:
        async with target.model_lock:
            return await target.embedding_engine.check()

    @router.post("/chat", response_model=ChatResponse)
    async def chat(request: ChatRequest) -> ChatResponse:
        return await target.chat.reply(
            request.text,
            conversation_id=request.conversation_id,
            transport=request.transport,
            user_id=request.user_id,
            images=request.images,
            attachment_ids=request.attachment_ids, analysis_mode=request.analysis_mode,
            dry_run=request.dry_run,
        )

    @router.get("/conversations")
    async def conversations(limit: int = Query(100, ge=1, le=500)) -> list[dict[str, Any]]:
        return await target.conversations.list(limit)

    @router.get("/conversations/{conversation_id}/messages")
    async def conversation_messages(
        conversation_id: str, limit: int = Query(200, ge=1, le=1000)
    ) -> list[dict[str, Any]]:
        return await target.conversations.history(conversation_id, limit)

    @router.delete("/conversations/{conversation_id}", status_code=204)
    async def delete_conversation(conversation_id: str) -> None:
        if not await target.conversations.delete(conversation_id):
            raise HTTPException(status_code=404, detail="Conversation not found")

    @router.post("/tasks", status_code=201)
    async def create_task(value: TaskCreate) -> dict[str, Any]:
        return await target.tasks.create(value)

    @router.get("/tasks")
    async def list_tasks(status: str | None = None, limit: int = Query(100, ge=1, le=500)) -> list[dict[str, Any]]:
        return await target.tasks.list(status, limit)

    @router.get("/tasks/search")
    async def search_tasks(
        q: str = Query(min_length=1, max_length=1_000),
        status: str | None = None,
        include_completed: bool = False,
        limit: int = Query(20, ge=1, le=100),
    ) -> list[dict[str, Any]]:
        return await target.tasks.search(q, status, include_completed, limit)

    @router.patch("/tasks/{task_id}")
    async def update_task(task_id: str, value: TaskUpdate) -> dict[str, Any]:
        task = await target.tasks.update(task_id, value)
        if not task:
            raise HTTPException(status_code=404, detail="Task not found")
        return task

    @router.delete("/tasks/{task_id}", status_code=204)
    async def delete_task(task_id: str) -> None:
        if not await target.tasks.delete(task_id):
            raise HTTPException(status_code=404, detail="Task not found")

    @router.post("/memories", status_code=201)
    async def create_memory(value: MemoryCreate) -> dict[str, Any]:
        return await target.memories.create(value)

    @router.get("/memories")
    async def search_memories(
        q: str = "",
        kind: str | None = None,
        status: str | None = None,
        category: str | None = None,
        entity_id: str | None = None,
        source: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        include_archived: bool = False,
        limit: int = Query(50, ge=1, le=500),
    ) -> list[dict[str, Any]]:
        return await target.memories.search(
            q,
            kind,
            limit,
            status=status,
            category=category,
            entity_id=entity_id,
            source=source,
            date_from=date_from,
            date_to=date_to,
            include_archived=include_archived,
        )

    @router.get("/memory/overview")
    async def memory_overview() -> dict[str, Any]:
        return await target.memory_engine.overview()

    @router.get("/memory/search")
    async def hybrid_memory_search(
        q: str = Query(min_length=1, max_length=5_000),
        limit: int = Query(20, ge=1, le=100),
        kind: str | None = None,
        category: str | None = None,
        entity_id: str | None = None,
        source: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        include_documents: bool = True,
    ) -> dict[str, Any]:
        return await target.memory_engine.hybrid_search(
            q,
            limit=limit,
            kinds=[kind] if kind else None,
            category=category,
            entity_id=entity_id,
            source=source,
            date_from=date_from,
            date_to=date_to,
            include_documents=include_documents,
        )

    @router.get("/memories/{memory_id}/history")
    async def memory_history(memory_id: str) -> list[dict[str, Any]]:
        if not await target.memories.get(memory_id):
            raise HTTPException(status_code=404, detail="Memory not found")
        return await target.memories.history(memory_id)

    @router.post("/memories/{memory_id}/archive")
    async def archive_memory(memory_id: str) -> dict[str, Any]:
        memory = await target.memories.archive(memory_id, "desktop")
        if not memory:
            raise HTTPException(status_code=404, detail="Memory not found")
        return memory

    @router.post("/memories/{memory_id}/restore/{version}")
    async def restore_memory(memory_id: str, version: int) -> dict[str, Any]:
        memory = await target.memories.restore(memory_id, version)
        if not memory:
            raise HTTPException(status_code=404, detail="Memory version not found")
        return memory

    @router.patch("/memories/{memory_id}")
    async def update_memory(memory_id: str, value: MemoryUpdate) -> dict[str, Any]:
        memory = await target.memories.update(memory_id, value)
        if not memory:
            raise HTTPException(status_code=404, detail="Memory not found")
        return memory

    @router.delete("/memories/{memory_id}", status_code=204)
    async def delete_memory(memory_id: str) -> None:
        if not await target.memories.delete(memory_id):
            raise HTTPException(status_code=404, detail="Memory not found")

    @router.get("/entities")
    async def search_entities(
        q: str = "", entity_type: str | None = None, limit: int = Query(100, ge=1, le=500)
    ) -> list[dict[str, Any]]:
        return await target.entities.search(q, entity_type, limit)

    @router.get("/entities/graph")
    async def entity_graph(
        entity_id: str | None = None,
        depth: int = Query(1, ge=1, le=3),
        limit: int = Query(200, ge=1, le=500),
        entity_type: str | None = None,
        relationship_type: str | None = None,
    ) -> dict[str, Any]:
        return await target.entities.graph(
            entity_id, depth, limit, entity_type, relationship_type
        )

    @router.get("/entities/{entity_id}")
    async def entity_detail(entity_id: str) -> dict[str, Any]:
        entity = await target.entities.get(entity_id)
        if not entity:
            raise HTTPException(status_code=404, detail="Entity not found")
        return entity

    @router.post("/entities", status_code=201)
    async def create_entity(value: EntityCreate) -> dict[str, Any]:
        return await target.entities.create(value)

    @router.patch("/entities/{entity_id}")
    async def update_entity(entity_id: str, value: EntityUpdate) -> dict[str, Any]:
        entity = await target.entities.update(entity_id, value)
        if not entity:
            raise HTTPException(status_code=404, detail="Entity not found")
        return entity

    @router.post("/entities/link", status_code=201)
    async def link_entities(value: EntityLinkCreate) -> dict[str, Any]:
        try:
            return await target.entities.link(value)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/entities/{source_id}/merge/{target_id}")
    async def merge_entities(source_id: str, target_id: str) -> dict[str, Any]:
        entity = await target.entities.merge(source_id, target_id)
        if not entity:
            raise HTTPException(status_code=404, detail="Entity not found")
        return entity

    @router.post("/entities/{entity_id}/split")
    async def split_entity_alias(
        entity_id: str,
        alias: str = Query(min_length=1, max_length=500),
        new_name: str | None = Query(default=None, max_length=500),
        entity_type: str | None = Query(default=None, max_length=100),
    ) -> dict[str, Any]:
        entity = await target.entities.split_alias(
            entity_id, alias, new_name=new_name, entity_type=entity_type
        )
        if not entity:
            raise HTTPException(status_code=404, detail="Entity alias not found")
        return entity

    @router.get("/memory/index")
    async def memory_index_status() -> dict[str, Any]:
        return await target.memory_engine.index_status()

    @router.post("/memory/index/reindex", status_code=202)
    async def memory_reindex() -> dict[str, Any]:
        return await target.memory_engine.reindex()

    @router.post("/memory/index/process")
    async def memory_process_index() -> dict[str, Any]:
        return await target.memory_engine.process_pending()

    @router.post("/memory/index/cancel")
    async def memory_cancel_index() -> dict[str, Any]:
        return await target.memory_engine.cancel_pending()

    @router.get("/memory/index/integrity")
    async def memory_index_integrity() -> dict[str, Any]:
        return await target.vector_store.integrity(target.settings.embedding_model)

    @router.post("/memory/consolidate", status_code=202)
    async def consolidate_memory() -> dict[str, Any]:
        return await target.memory_engine.consolidate()

    @router.get("/rag/retrievals/{conversation_id}")
    async def latest_retrieval(conversation_id: str) -> dict[str, Any]:
        retrieval = await target.memory_engine.latest_retrieval(conversation_id)
        if not retrieval:
            raise HTTPException(status_code=404, detail="Retrieval context not found")
        return retrieval

    @router.post("/projects", status_code=201)
    async def create_project(value: ProjectCreate) -> dict[str, Any]:
        return await target.projects.create(value)

    @router.get("/projects")
    async def list_projects() -> list[dict[str, Any]]:
        return await target.projects.list()

    @router.patch("/projects/{project_id}")
    async def update_project(project_id: str, value: ProjectUpdate) -> dict[str, Any]:
        project = await target.projects.update(project_id, value)
        if not project:
            raise HTTPException(status_code=404, detail="Project not found")
        return project

    @router.delete("/projects/{project_id}", status_code=204)
    async def delete_project(project_id: str) -> None:
        if not await target.projects.delete(project_id):
            raise HTTPException(status_code=404, detail="Project not found")

    @router.post("/reminders", status_code=201)
    async def create_reminder(value: ReminderCreate) -> dict[str, Any]:
        return await target.reminders.create(value)

    @router.get("/reminders")
    async def list_reminders(limit: int = Query(100, ge=1, le=500)) -> list[dict[str, Any]]:
        return await target.db.fetch_all(
            "SELECT * FROM reminders ORDER BY status='delivered', due_at LIMIT ?", (limit,)
        )

    @router.patch("/reminders/{reminder_id}")
    async def update_reminder(
        reminder_id: str, value: ReminderUpdate
    ) -> dict[str, Any]:
        reminder = await target.reminders.update(reminder_id, value)
        if not reminder:
            raise HTTPException(status_code=404, detail="Reminder not found")
        return reminder

    @router.delete("/reminders/{reminder_id}", status_code=204)
    async def delete_reminder(reminder_id: str) -> None:
        if not await target.reminders.delete(reminder_id):
            raise HTTPException(status_code=404, detail="Reminder not found")

    @router.get("/documents")
    async def list_documents() -> list[dict[str, Any]]:
        return await target.documents.list()

    @router.get("/documents/search")
    async def search_documents(q: str, limit: int = Query(20, ge=1, le=100)) -> list[dict[str, Any]]:
        return await target.documents.search(q, limit)

    @router.get("/documents/{document_id}")
    async def document_detail(document_id: str) -> dict[str, Any]:
        document = await target.documents.get(document_id)
        if not document:
            raise HTTPException(status_code=404, detail="Document not found")
        return {
            key: value
            for key, value in document.items()
            if key not in {"storage_path", "sha256", "extracted_text"}
        } | {"text_length": len(str(document.get("extracted_text") or ""))}

    @router.get("/documents/{document_id}/chunks")
    async def document_chunks(
        document_id: str, limit: int = Query(500, ge=1, le=5_000)
    ) -> list[dict[str, Any]]:
        if not await target.documents.get(document_id):
            raise HTTPException(status_code=404, detail="Document not found")
        return await target.documents.chunks(document_id, limit)

    @router.post("/documents", status_code=201)
    async def upload_document(file: Annotated[UploadFile, File()]) -> dict[str, Any]:
        data = await file.read(MAX_UPLOAD_BYTES + 1)
        if len(data) > MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail="Document is larger than 50 MB")
        try:
            return await target.document_service.ingest_bytes(
                file.filename or "document", data, file.content_type
            )
        except ValueError as exc:
            raise HTTPException(status_code=415, detail=str(exc)) from exc

    @router.delete("/documents/{document_id}", status_code=204)
    async def delete_document(document_id: str) -> None:
        if not await target.document_service.delete(document_id):
            raise HTTPException(status_code=404, detail="Document not found")

    @router.get("/speech/status")
    async def speech_status() -> dict[str, Any]:
        return target.speech.status()

    @router.post("/speech/load", status_code=202)
    async def speech_load() -> dict[str, Any]:
        try:
            async with target.model_lock:
                await target.speech.load()
        except Exception as exc:
            raise HTTPException(status_code=503, detail=explain(exc, "speech")) from exc
        return target.speech.status()

    @router.post("/speech/unload")
    async def speech_unload() -> dict[str, Any]:
        await target.speech.unload()
        return target.speech.status()

    @router.post("/speech/transcribe")
    async def speech_transcribe(file: Annotated[UploadFile, File()]) -> dict[str, Any]:
        data = await file.read(MAX_UPLOAD_BYTES + 1)
        if len(data) > MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail="Audio is larger than 50 MB")
        suffix = Path(file.filename or "audio.ogg").suffix or ".ogg"
        path = target.settings.attachments_dir / f"speech-{utcnow().replace(':','-')}{suffix}"
        path.write_bytes(data)
        try:
            return await target.speech.transcribe(path)
        except Exception as exc:
            raise HTTPException(status_code=503, detail=explain(exc, "speech")) from exc
        finally:
            path.unlink(missing_ok=True)

    @router.get("/telegram/status")
    async def telegram_status() -> dict[str, Any]:
        return await target.telegram.status_snapshot()

    @router.post("/telegram/start")
    async def telegram_start() -> dict[str, Any]:
        try:
            await target.telegram.start()
        except Exception as exc:
            target.telegram.last_error = target.telegram._safe_error(exc)
            raise HTTPException(status_code=503, detail=explain(exc, "telegram")) from exc
        return await target.telegram.status_snapshot()

    @router.post("/telegram/stop")
    async def telegram_stop() -> dict[str, Any]:
        await target.telegram.stop()
        return await target.telegram.status_snapshot()

    @router.post("/telegram/restart")
    async def telegram_restart() -> dict[str, Any]:
        try:
            await target.telegram.restart()
        except Exception as exc:
            target.telegram.last_error = target.telegram._safe_error(exc)
            raise HTTPException(status_code=503, detail=explain(exc, "telegram")) from exc
        return await target.telegram.status_snapshot()

    @router.post("/telegram/test")
    async def telegram_test() -> dict[str, Any]:
        try:
            profile = await target.telegram.test_connection()
            target.last_diagnostic_tests["get_me"] = {"time": utcnow(), "state": "ok"}
            return profile
        except Exception as exc:
            target.last_diagnostic_tests["get_me"] = {"time": utcnow(), "state": "error"}
            await target.logs.errors.record("telegram", "connection")
            raise HTTPException(status_code=503, detail=explain(exc, "telegram")) from exc

    @router.get("/telegram/outbox")
    async def telegram_outbox(
        limit: int = Query(default=100, ge=1, le=1000),
    ) -> list[dict[str, Any]]:
        return await target.telegram_outbox.list(limit)

    @router.get("/telegram/outbox/{outbox_id}")
    async def telegram_outbox_detail(outbox_id: str) -> dict[str, Any]:
        item = await target.telegram_outbox.detail(outbox_id)
        if not item:
            raise HTTPException(status_code=404, detail="Outbox message not found")
        return item

    @router.post("/telegram/outbox/{outbox_id}/retry")
    async def telegram_outbox_retry(outbox_id: str) -> dict[str, Any]:
        if not await target.telegram.retry_delivery(outbox_id):
            raise HTTPException(status_code=409, detail="Message is not retryable")
        return await target.telegram_outbox.get(outbox_id) or {"id": outbox_id}

    @router.post("/telegram/outbox/{outbox_id}/cancel")
    async def telegram_outbox_cancel(outbox_id: str) -> dict[str, Any]:
        if not await target.telegram_outbox.cancel(outbox_id):
            raise HTTPException(status_code=409, detail="Message cannot be cancelled")
        return await target.telegram_outbox.get(outbox_id) or {"id": outbox_id}

    @router.get("/agents")
    async def agents() -> list[dict[str, Any]]:
        return await target.agent_engine.list_agents()

    @router.post("/agents")
    async def create_agent(value: AgentConfigCreate) -> dict[str, Any]:
        try:
            return await target.agent_engine.save_agent(value.model_dump(exclude_none=True))
        except (ValueError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/agents/import")
    async def import_agent(value: SkillPathRequest) -> dict[str, Any]:
        try:
            payload = json.loads(Path(value.path).expanduser().read_text(encoding="utf-8"))
            validated = AgentConfigCreate.model_validate(payload)
            return await target.agent_engine.save_agent(validated.model_dump(exclude_none=True))
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/agents/{agent_id}")
    async def get_agent(agent_id: str) -> dict[str, Any]:
        result = await target.agent_engine.get_agent(agent_id)
        if not result:
            raise HTTPException(status_code=404, detail="Agent not found")
        return result

    @router.patch("/agents/{agent_id}")
    async def update_agent(agent_id: str, value: AgentConfigUpdate) -> dict[str, Any]:
        if not await target.agent_engine.get_agent(agent_id):
            raise HTTPException(status_code=404, detail="Agent not found")
        try:
            return await target.agent_engine.save_agent(
                value.model_dump(exclude_unset=True), agent_id
            )
        except (ValueError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.delete("/agents/{agent_id}", status_code=204)
    async def delete_agent(agent_id: str) -> None:
        try:
            if not await target.agent_engine.delete_agent(agent_id):
                raise HTTPException(status_code=404, detail="Agent not found")
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.post("/agents/{agent_id}/clone")
    async def clone_agent(agent_id: str) -> dict[str, Any]:
        try:
            return await target.agent_engine.clone_agent(agent_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.post("/agents/{agent_id}/reset")
    async def reset_agent(agent_id: str) -> dict[str, Any]:
        try:
            return await target.agent_engine.reset_agent(agent_id)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.post("/agents/{agent_id}/export")
    async def export_agent(agent_id: str, value: SkillPathRequest) -> dict[str, Any]:
        agent = await target.agent_engine.get_agent(agent_id)
        if not agent:
            raise HTTPException(status_code=404, detail="Agent not found")
        destination = Path(value.path).expanduser().resolve()
        if destination.is_dir():
            destination = destination / f"{agent_id}.json"
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(json.dumps(agent, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"path": str(destination)}

    @router.get("/skills")
    async def skills(
        q: str = "", enabled: bool | None = None
    ) -> list[dict[str, Any]]:
        return await target.agent_engine.list_skills(q, enabled)

    @router.post("/skills")
    async def create_skill(value: SkillPayload) -> dict[str, Any]:
        try:
            return await target.agent_engine.save_skill(value.content, enabled=value.enabled)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/skills/import")
    async def import_skill(value: SkillPathRequest) -> list[dict[str, Any]]:
        try:
            return await target.agent_engine.import_skill(Path(value.path))
        except (OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/skills/{skill_id}")
    async def get_skill(skill_id: str) -> dict[str, Any]:
        result = await target.agent_engine.get_skill(skill_id)
        if not result:
            raise HTTPException(status_code=404, detail="Skill not found")
        return result

    @router.put("/skills/{skill_id}")
    async def update_skill(skill_id: str, value: SkillPayload) -> dict[str, Any]:
        if not await target.agent_engine.get_skill(skill_id):
            raise HTTPException(status_code=404, detail="Skill not found")
        try:
            return await target.agent_engine.save_skill(value.content, skill_id, value.enabled)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.patch("/skills/{skill_id}/enabled")
    async def toggle_skill(skill_id: str, value: SkillToggle) -> dict[str, Any]:
        try:
            return await target.agent_engine.set_skill_enabled(skill_id, value.enabled)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.delete("/skills/{skill_id}", status_code=204)
    async def delete_skill(skill_id: str) -> None:
        try:
            if not await target.agent_engine.delete_skill(skill_id):
                raise HTTPException(status_code=404, detail="Skill not found")
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.post("/skills/{skill_id}/reset")
    async def reset_skill(skill_id: str) -> dict[str, Any]:
        try:
            return await target.agent_engine.reset_skill(skill_id)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.post("/skills/{skill_id}/export")
    async def export_skill(skill_id: str, value: SkillPathRequest) -> dict[str, Any]:
        try:
            return {"path": str(await target.agent_engine.export_skill(skill_id, Path(value.path)))}
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.post("/playground", response_model=ChatResponse)
    async def playground(value: PlaygroundRequest) -> ChatResponse:
        return await target.chat.reply(
            value.text,
            transport="api",
            dry_run=value.mode == "dry_run",
            agent_id=value.agent_id,
            skill_ids=value.skill_ids,
        )

    @router.get("/orchestrator/status")
    async def orchestrator_status() -> dict[str, Any]:
        status = target.chat.status()
        status["current_runs"] = [
            run
            for run_id in status["running"]
            if (run := await target.agent_engine.run_detail(run_id)) is not None
        ]
        for key in list(target.attachments.active):
            row=await target.attachments.get(key)
            status["current_runs"].append({"conversation_id":row["conversation_id"],"id":"media-"+key,
             "stage":f"Обработка · {row['done'] or 0} из {row['total'] or '…'}"})
        status["recent_runs"] = await target.agent_engine.list_runs(20)
        return status

    @router.get("/agent-runs")
    async def agent_runs(limit: int = Query(100, ge=1, le=1000)) -> list[dict[str, Any]]:
        return await target.agent_engine.list_runs(limit)

    @router.get("/agent-runs/{run_id}")
    async def agent_run(run_id: str) -> dict[str, Any]:
        result = await target.agent_engine.run_detail(run_id)
        if not result:
            raise HTTPException(status_code=404, detail="Agent run not found")
        return result

    @router.post("/agent-runs/{run_id}/cancel")
    async def cancel_agent_run(run_id: str) -> dict[str, Any]:
        if run_id.startswith("media-") and (task:=target.attachments.active.get(run_id[6:])):
            task.cancel()
            return {"cancelled":True}
        if not target.chat.cancel(run_id):
            raise HTTPException(status_code=409, detail="Run is not active")
        return {"ok": True, "run_id": run_id}

    @router.get("/tools")
    async def tools() -> list[dict[str, Any]]:
        agents = await target.agent_engine.list_agents()
        policies = await target.agent_engine.list_tool_policies()
        history = await target.agent_engine.tool_history(200)
        return [
            {
                "name": spec.name,
                "description": spec.description,
                "permission": spec.permission,
                "source": spec.source,
                "source_id": spec.source_id,
                "status": "available",
                "input_schema": spec.input_schema or spec.schema.model_json_schema(),
                "output_schema": {"type": "object"},
                "available_agents": [
                    agent["id"] for agent in agents if spec.name in agent["tools"]
                ],
                "policies": [item for item in policies if item["tool_name"] == spec.name],
                "last_test": next(
                    (item for item in history if item["tool_name"] == spec.name), None
                ),
            }
            for spec in target.tools.specs.values()
        ]

    @router.post("/tools/{tool_name}/test")
    async def test_tool(
        tool_name: str, arguments: dict[str, Any], agent_id: str = "personal"
    ) -> dict[str, Any]:
        if tool_name not in target.tools.specs:
            raise HTTPException(status_code=404, detail="Tool not found")
        return await target.tools.execute(
            tool_name,
            arguments,
            ToolContext(transport="api", agent_id=agent_id, dry_run=True),
        )

    @router.get("/tool-policies")
    async def tool_policies() -> list[dict[str, Any]]:
        return await target.agent_engine.list_tool_policies()

    @router.put("/tools/{tool_name}/policy")
    async def set_tool_policy(tool_name: str, value: ToolPolicyUpdate) -> dict[str, Any]:
        if tool_name not in target.tools.specs:
            raise HTTPException(status_code=404, detail="Tool not found")
        try:
            return await target.agent_engine.set_tool_policy(
                value.agent_id, tool_name, value.policy, value.timeout_seconds
            )
        except (ValueError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/tool-history")
    async def tool_history(limit: int = Query(100, ge=1, le=1000)) -> list[dict[str, Any]]:
        return await target.agent_engine.tool_history(limit)

    @router.get("/tool-approvals")
    async def tool_approvals(status: str | None = None) -> list[dict[str, Any]]:
        return await target.agent_engine.list_approvals(status)

    @router.post("/tool-approvals/{approval_id}/approve")
    async def approve_tool(approval_id: str) -> dict[str, Any]:
        result = await target.tools.approve(approval_id)
        if not result.get("ok"):
            raise HTTPException(status_code=409, detail=result.get("error"))
        return result

    @router.post("/tool-approvals/{approval_id}/deny")
    async def deny_tool(approval_id: str) -> dict[str, Any]:
        approval = await target.agent_engine.get_approval(approval_id)
        if not approval or approval["status"] != "pending":
            raise HTTPException(status_code=404, detail="Pending approval not found")
        await target.agent_engine.resolve_approval(approval_id, "denied")
        return {"ok": True}

    @router.get("/integrations")
    async def integrations() -> list[dict[str, Any]]:
        return await target.integrations.list_integrations()

    @router.get("/integrations/tools")
    async def integration_tools() -> list[dict[str, Any]]:
        return await target.integrations.tools()

    @router.patch("/integrations/tools/{tool_id}/enabled")
    async def set_integration_tool_enabled(
        tool_id: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        try:
            return await target.integrations.set_tool_enabled(
                tool_id, bool(payload.get("enabled"))
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.put("/integrations/tools/{tool_id}/agents/{agent_id}")
    async def assign_integration_tool(
        tool_id: str, agent_id: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        try:
            return await target.integrations.assign_tool(
                tool_id, agent_id, bool(payload.get("assigned"))
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.get("/integrations/history")
    async def integration_history(
        limit: int = Query(200, ge=1, le=2000),
    ) -> list[dict[str, Any]]:
        return await target.integrations.operation_history(limit)

    @router.put("/integrations/google-calendar")
    async def configure_google_calendar(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return await target.integrations.configure_google(payload)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/integrations/google-calendar/oauth/start")
    async def start_google_oauth() -> dict[str, Any]:
        try:
            return await target.integrations.begin_google_oauth()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/integrations/oauth/sessions/{session_id}")
    async def oauth_session(session_id: str) -> dict[str, Any]:
        try:
            return await target.integrations.oauth_session_status(session_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.post("/integrations/google-calendar/oauth/revoke")
    async def revoke_google_oauth() -> dict[str, Any]:
        return await target.integrations.revoke_google()

    @router.patch("/integrations/google-calendar/enabled")
    async def enable_google_calendar(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return await target.integrations.set_google_enabled(
                bool(payload.get("enabled"))
            )
        except PermissionError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.post("/integrations/google-calendar/test")
    async def test_google_calendar() -> dict[str, Any]:
        try:
            return await target.integrations.test_google()
        except (PermissionError, RuntimeError, httpx.HTTPError) as exc:
            raise HTTPException(status_code=503, detail=explain(exc, "integration")) from exc

    @router.get("/calendar/calendars")
    async def calendar_list() -> dict[str, Any]:
        result = await target.integrations.execute_google_tool("list_calendars", {})
        if not result.get("ok"):
            raise HTTPException(status_code=503, detail=result.get("error"))
        return result

    @router.get("/calendar/events")
    async def calendar_events(
        calendar_id: str = "primary",
        time_min: str | None = None,
        time_max: str | None = None,
        range_expression: str | None = None,
        q: str | None = None,
        limit: int = Query(250, ge=1, le=2500),
    ) -> dict[str, Any]:
        arguments: dict[str, Any] = {
            "calendar_id": calendar_id,
            "time_min": time_min,
            "time_max": time_max,
            "range_expression": range_expression,
            "limit": limit,
        }
        arguments = {key: value for key, value in arguments.items() if value is not None}
        operation = "search_calendar_events" if q else "list_calendar_events"
        if q:
            arguments["query"] = q
        result = await target.integrations.execute_google_tool(operation, arguments)
        if not result.get("ok"):
            raise HTTPException(status_code=503, detail=result.get("error"))
        return result

    @router.get("/calendar/events/{event_id}")
    async def calendar_event(event_id: str, calendar_id: str = "primary") -> dict[str, Any]:
        result = await target.integrations.execute_google_tool(
            "get_calendar_event", {"calendar_id": calendar_id, "event_id": event_id}
        )
        if not result.get("ok"):
            raise HTTPException(status_code=404, detail=result.get("error"))
        return result

    @router.post("/calendar/events")
    async def create_calendar_event(payload: dict[str, Any]) -> dict[str, Any]:
        result = await target.integrations.execute_google_tool(
            "create_calendar_event", payload
        )
        if not result.get("ok"):
            raise HTTPException(status_code=409, detail=result.get("error"))
        return result

    @router.patch("/calendar/events/{event_id}")
    async def update_calendar_event(
        event_id: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        result = await target.integrations.execute_google_tool(
            "update_calendar_event", {**payload, "event_id": event_id}
        )
        if not result.get("ok"):
            raise HTTPException(status_code=409, detail=result.get("error"))
        return result

    @router.delete("/calendar/events/{event_id}")
    async def delete_calendar_event(
        event_id: str,
        calendar_id: str = "primary",
        etag: str | None = None,
        send_updates: str = "none",
    ) -> dict[str, Any]:
        result = await target.integrations.execute_google_tool(
            "delete_calendar_event",
            {
                "calendar_id": calendar_id,
                "event_id": event_id,
                "etag": etag,
                "send_updates": send_updates,
            },
        )
        if not result.get("ok"):
            raise HTTPException(status_code=409, detail=result.get("error"))
        return result

    @router.post("/calendar/free-busy")
    async def calendar_free_busy(payload: dict[str, Any]) -> dict[str, Any]:
        result = await target.integrations.execute_google_tool("get_free_busy", payload)
        if not result.get("ok"):
            raise HTTPException(status_code=503, detail=result.get("error"))
        return result

    @router.post("/calendar/available-slots")
    async def calendar_available_slots(payload: dict[str, Any]) -> dict[str, Any]:
        result = await target.integrations.execute_google_tool(
            "find_available_slots", payload
        )
        if not result.get("ok"):
            raise HTTPException(status_code=503, detail=result.get("error"))
        return result

    @router.post("/calendar/sync")
    async def sync_calendar(payload: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            values = (payload or {}).get("calendar_ids")
            return {"results": await target.integrations.sync_google(values)}
        except PermissionError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.get("/calendar/sync")
    async def calendar_sync_status() -> list[dict[str, Any]]:
        return await target.integrations.google.sync_status()

    @router.get("/mcp/servers")
    async def mcp_servers() -> list[dict[str, Any]]:
        return await target.integrations.mcp.list_servers()

    @router.post("/mcp/servers")
    async def add_mcp_server(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return await target.integrations.mcp.add_server(payload)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.patch("/mcp/servers/{server_id}")
    async def update_mcp_server(server_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return await target.integrations.mcp.update_server(server_id, payload)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.delete("/mcp/servers/{server_id}", status_code=204)
    async def delete_mcp_server(server_id: str) -> None:
        if not await target.integrations.mcp.remove_server(server_id):
            raise HTTPException(status_code=404, detail="MCP server not found")

    @router.post("/mcp/servers/{server_id}/approve")
    async def approve_mcp_server(server_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return await target.integrations.mcp.approve_executable(
                server_id, bool(payload.get("approved"))
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.patch("/mcp/servers/{server_id}/enabled")
    async def enable_mcp_server(server_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return await target.integrations.mcp.set_enabled(
                server_id, bool(payload.get("enabled"))
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.post("/mcp/servers/{server_id}/test")
    async def test_mcp_server(server_id: str) -> dict[str, Any]:
        try:
            return await target.integrations.mcp.test_server(server_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.post("/mcp/servers/{server_id}/restart")
    async def restart_mcp_server(server_id: str) -> dict[str, Any]:
        try:
            return await target.integrations.mcp.restart(server_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.post("/mcp/import")
    async def import_mcp_config(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return {"servers": await target.integrations.mcp.import_config(payload)}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/mcp/export")
    async def export_mcp_config() -> dict[str, Any]:
        return await target.integrations.mcp.export_config()

    @router.get("/mcp/resources")
    async def mcp_resources(integration_id: str | None = None) -> list[dict[str, Any]]:
        return await target.integrations.mcp.resources(integration_id)

    @router.get("/mcp/config")
    async def mcp_config() -> dict[str, Any]:
        if getattr(sys, "frozen", False):
            executable = (
                Path(sys.executable).parent.parent
                / "second-mind-mcp"
                / "second-mind-mcp.exe"
            )
            command = str(executable)
            args: list[str] = []
        else:
            command = sys.executable
            args = ["-m", "second_mind.mcp_server"]
        return {
            "mcpServers": {
                "second-mind": {
                    "command": command,
                    "args": args,
                }
            }
        }

    @router.get("/logs")
    async def logs(limit: int = Query(100, ge=1, le=1000)) -> list[dict[str, Any]]:
        return await target.logs.list(limit)

    @router.get("/inbox")
    async def inbox(limit: int = Query(100, ge=1, le=500)) -> list[dict[str, Any]]:
        return await target.db.fetch_all(
            """SELECT id,transport,external_id,sender_id,status,attempts,last_error,created_at,updated_at
            FROM inbox ORDER BY created_at DESC LIMIT ?""",
            (limit,),
        )

    @router.delete("/inbox/{item_id}", status_code=204)
    async def delete_inbox_item(item_id: str) -> None:
        if not await target.db.execute("DELETE FROM inbox WHERE id=?", (item_id,)):
            raise HTTPException(status_code=404, detail="Inbox item not found")

    @router.post("/backup")
    async def backup(destination: str) -> dict[str, Any]:
        path = Path(destination).expanduser().resolve()
        return {"path": str(await target.storage.create_backup(path))}

    @router.get("/storage")
    async def storage_status() -> dict[str, Any]:
        return await target.storage.status()

    @router.post("/storage/backup")
    async def storage_backup(destination: str | None = None) -> dict[str, Any]:
        path = Path(destination).expanduser().resolve() if destination else None
        return {"path": str(await target.storage.create_backup(path))}

    @router.post("/storage/restore")
    async def storage_restore(value: StoragePathRequest) -> dict[str, Any]:
        if target.attachments.active:
            raise HTTPException(409,"Завершите обработку вложений перед восстановлением")
        await target.automations.stop()
        try:
            safety = await target.storage.restore(Path(value.path), confirmed=value.confirmed)
            await target.db.initialize()
            await target.db.execute("UPDATE autonomy_settings SET stopped=1")
            await target.db.execute("UPDATE assignments SET status='paused' WHERE status='ready' AND background=1")
            target.agent_engine._initialized=False
            await target.agent_engine.initialize()
            # A snapshot can predate a completed action or a Telegram acknowledgement.
            await target.db.execute("UPDATE automations SET status='attention',resume_at=NULL WHERE status IN ('active','paused')")
            await target.db.execute("UPDATE automation_runs SET status='interrupted' WHERE status='queued'")
            await target.db.execute("UPDATE telegram_outbox SET status='failed',last_error='Проверьте доставку после восстановления' WHERE id LIKE 'automation:%' AND status IN ('sending','retry_wait','pending')")
            await target.db.execute("UPDATE notifications SET archived=1 WHERE sent_at IS NULL")
        finally:
            await target.automations.recover()
        return {"ok": True, "safety_backup": str(safety)}

    @router.post("/storage/export")
    async def storage_export(value: StorageExportRequest) -> dict[str, Any]:
        exporter = (
            target.storage.export_markdown
            if value.format == "markdown"
            else target.storage.export_json
        )
        return {"path": str(await exporter(Path(value.path)))}

    @router.post("/storage/integrity")
    async def storage_integrity() -> dict[str, Any]:
        return await target.storage.integrity()

    @router.post("/storage/optimize")
    async def storage_optimize() -> dict[str, Any]:
        return await target.storage.optimize()

    @router.post("/storage/cleanup")
    async def storage_cleanup(value: StorageCleanupRequest) -> dict[str, Any]:
        return await target.storage.cleanup(confirmed=value.confirmed)

    @router.post("/storage/move")
    async def storage_move(value: StoragePathRequest) -> dict[str, Any]:
        await target.automations.stop()
        try:
            old, new = await target.storage.move(Path(value.path), confirmed=value.confirmed)
        finally:
            await target.automations.recover()
        return {"from": str(old), "to": str(new)}

    @router.get("/updates/check")
    async def check_updates() -> dict[str, Any]:
        return await target.updates.check()

    @router.get("/updates/status")
    async def update_status() -> dict[str, Any]:
        return target.updates.status()

    @router.post("/updates/download", status_code=202)
    async def download_update() -> dict[str, Any]:
        return target.updates.start_download()

    @router.post("/updates/cancel")
    async def cancel_update() -> dict[str, Any]:
        return await target.updates.cancel_download()

    @router.post("/updates/install", status_code=202)
    async def install_update(path: str) -> dict[str, Any]:
        prepared = await target.updates.prepare_install(Path(path))
        return {
            **prepared,
            "data_dir": str(target.settings.data_dir),
            "api_url": target.settings.api_url,
            "current_version": __version__,
        }

    @router.post("/system/shutdown", status_code=202)
    async def shutdown(request: Request) -> dict[str, Any]:
        server = getattr(request.app.state, "server", None)
        if server is None:
            raise HTTPException(status_code=409, detail="Managed server handle is unavailable")
        server.should_exit = True
        return {"status": "stopping"}

    app.include_router(router)
    return app
