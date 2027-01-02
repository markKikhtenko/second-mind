from __future__ import annotations

import asyncio
import base64
import gc
import inspect
import json
import logging
import re
import shutil
import sqlite3
import tempfile
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from apscheduler.schedulers.asyncio import AsyncIOScheduler

from .adaptive import MUTATION, Experience, intent
from .agent_engine import AgentEngineStore, ContextManager, RunTrace
from .attachments import clean
from .config import AppSettings
from .fast_commands import DENIED, FastCommands, parse
from .llm import LLMUnavailable, LMStudioProvider
from .memory_engine import MemoryEngine
from .personalization import SECRET, Personalization
from .repositories import (
    ConversationRepository,
    DocumentRepository,
    ExecutionLogRepository,
    MemoryRepository,
    ReminderRepository,
    TaskRepository,
)
from .runtime_info import audio_runtime_info
from .schemas import ChatResponse, MemoryCreate, TaskCreate, ToolEvent
from .storage import StorageManager
from .tools import SystemTools, ToolContext
from .user_errors import INTEGRATION, TIMEOUT
from .vision import check_ram

logger = logging.getLogger(__name__)


class ChatService:
    def __init__(
        self,
        llm: LMStudioProvider,
        conversations: ConversationRepository,
        memories: MemoryRepository,
        tasks: TaskRepository,
        tools: SystemTools,
        logs: ExecutionLogRepository,
        engine: AgentEngineStore,
        settings: AppSettings,
        memory_engine: MemoryEngine | None = None,
        model_lock: asyncio.Lock | None = None,
    ) -> None:
        self.llm = llm
        self.conversations = conversations
        self.memories = memories
        self.tasks = tasks
        self.tools = tools
        self.logs = logs
        self.engine = engine
        self.settings = settings
        self.memory_engine = memory_engine
        self.profile = Personalization(engine.db, settings)
        self.experience = Experience(engine, tools)
        self.context_manager = ContextManager(memories, conversations)
        self.clock = lambda: datetime.now().astimezone()
        self._llm_lock = model_lock or asyncio.Lock()
        self.automation_commands = None
        self._running: dict[str, asyncio.Task[Any]] = {}
        self._run_conversations: dict[str, str] = {}
        self._run_retrievals: dict[str, dict[str, Any]] = {}

    async def _command(
        self, text: str, transport: str, conversation_id: str
    ) -> ChatResponse | None:
        command, _, body = text.strip().partition(" ")
        command = command.casefold()
        if command in {"/confirm", "/подтвердить"} and body.strip():
            result = await self.tools.approve(body.strip())
            answer = (
                "Действие подтверждено и выполнено."
                if result.get("ok")
                else f"Не удалось выполнить действие: {result.get('error', 'неизвестная ошибка')}"
            )
        elif command in {"/deny", "/отклонить"} and body.strip():
            approval = await self.engine.get_approval(body.strip())
            if approval and approval["status"] == "pending":
                await self.engine.resolve_approval(body.strip(), "denied")
                answer = "Действие отклонено."
            else:
                answer = "Ожидающее подтверждения действие не найдено."
        elif command in {"/task", "/задача"} and body.strip():
            task = await self.tasks.create(TaskCreate(title=body.strip(), source=transport))
            answer = f"Задача создана: {task['title']}"
        elif command in {"/remember", "/запомни"} and body.strip():
            memory = await self.memories.create(
                MemoryCreate(content=body.strip(), source=transport)
            )
            answer = f"Сохранил в память: {memory['content']}"
        elif command in {"/tasks", "/задачи"}:
            tasks = await self.tasks.list("open", 20)
            answer = (
                "Открытых задач нет."
                if not tasks
                else "Открытые задачи:\n" + "\n".join(f"• {item['title']}" for item in tasks)
            )
        else:
            return None
        await self.conversations.add_message(conversation_id, "assistant", answer, transport)
        return ChatResponse(conversation_id=conversation_id, text=answer)

    async def reply(
        self, text: str, *, images=None, attachment_ids=None, analysis_mode=None, **kwargs
    ) -> ChatResponse:
        if not (images or attachment_ids):
            return await self._reply(text, **kwargs)
        started = time.perf_counter()
        manager = self.attachments
        keys = list(attachment_ids or [])
        if len(keys) + len(images or []) > manager.opt.max_images:
            raise ValueError("Превышено число вложений")
        conversation = kwargs["conversation_id"] = kwargs.get("conversation_id") or str(
            uuid.uuid4()
        )
        for image in images or []:
            if len(image) > 35000000 or not re.match(r"^data:image/\w+;base64,", image):
                raise ValueError("Ожидалось встроенное изображение")
            row = await manager.receive(
                "image",
                base64.b64decode(image.split(",", 1)[1], validate=True),
                kwargs.get("transport", "desktop"),
                kwargs.get("external_id"),
                conversation,
            )
            keys.append(row["id"])
        stages = []
        evidence = []
        previews = []
        mode = analysis_mode or manager.opt.mode
        for key in keys:
            row = await manager.get(key)
            if (
                row["retention"] == "dialog"
                and row["conversation_id"]
                and row["conversation_id"] != conversation
            ):
                raise ValueError("Вложение другого диалога")
            await manager.db.execute(
                "UPDATE attachments SET conversation_id=coalesce(conversation_id,?) WHERE id=?",
                (conversation, key),
            )
            if mode == "save":
                continue
            row = await manager.process(key, text, mode)
            stages.append(
                dict(
                    stage="attachment",
                    message=row["filename"],
                    details=dict(id=key, **row["timings"]),
                )
            )
            evidence.append(await manager.evidence(row, text))
            if row["kind"] == "image" and row["vision"]:
                previews.append(await manager.page(key, preview=True))
        if mode == "save":
            answer = "Вложения сохранены без анализа."
        else:
            if len(evidence) > 1:
                comparison = "Раздельный анализ. Сравнение по текстам и описаниям, пространственные различия не проверены."
                if len(previews) == len(evidence) and re.search("сравн|отлич|compare", text, re.I):
                    try:
                        joint, timing = await manager.vision.analyze(previews, text)
                        if joint:
                            comparison = "Совместная интерпретация Vision: " + clean(joint)
                            stages.append(
                                dict(stage="attachment", message="Сравнение", details=timing)
                            )
                    except ValueError:
                        pass
                evidence[0]["comparison"] = comparison
            budget = 12000 // len(evidence)
            for item in evidence:
                pages = item["pages"]
                for page in pages:
                    page["text"] = page["text"][: max(100, int(budget * 0.55 / max(1, len(pages))))]
                item["vision_hypothesis"] = item["vision_hypothesis"][: budget // 4]
                if "comparison" in item:
                    item["comparison"] = item["comparison"][: budget // 4]
            payload = "\n".join(json.dumps(item, ensure_ascii=False) for item in evidence)
            try:
                response = await self._reply(text, evidence=payload, stages=stages, **kwargs)
                response.duration_ms = int((time.perf_counter() - started) * 1000)
                response.timings["total_ms"] = response.duration_ms
                return response
            except (LLMUnavailable, MemoryError):
                answer = "Основная модель недоступна. Локальное распознавание завершено. Поручение не подтверждено.\n"
                for item in evidence:
                    answer += "\n" + item["filename"] + "\n" + (item.get("warning") or "") + "\n"
                    for page in item["pages"]:
                        warning = (
                            " · Проверьте сомнительные символы" if page.get("uncertain") else ""
                        )
                        answer += (
                            f"\nСтр. {page['number']} · {page['engine']}{warning}\n\n"
                            + "\n".join("    " + line for line in page["text"][:3000].splitlines())
                            + "\n\n"
                        )
                    if item["vision_hypothesis"]:
                        answer += "Гипотеза Vision: " + item["vision_hypothesis"]
        transport = kwargs.get("transport", "desktop")
        if mode == "save":
            await self.conversations.add_message(
                conversation, "user", text, transport, external_id=kwargs.get("external_id")
            )
        await self.conversations.add_message(conversation, "assistant", answer, transport)
        return ChatResponse(
            conversation_id=conversation,
            text=answer,
            trace=stages,
            duration_ms=int((time.perf_counter() - started) * 1000),
        )

    async def _reply(
        self,
        text: str,
        *,
        conversation_id: str | None = None,
        transport: str = "desktop",
        user_id: str | None = None,
        evidence: str = "",
        stages: list | None = None,
        external_id: str | None = None,
        dry_run: bool = False,
        agent_id: str | None = None,
        skill_ids: list[str] | None = None,
        progress=None,
    ) -> ChatResponse:
        started = time.perf_counter()
        reference_datetime = self.clock()
        conversation_id = conversation_id or str(uuid.uuid4())
        state = await self.profile.state()
        owner = self.profile.authorized(state, transport, user_id) and not dry_run
        direct = owner and not evidence and not agent_id
        parsed = None
        if not (dry_run or evidence or agent_id or skill_ids) and transport in ("desktop", "telegram"):
            parsed = parse(text)
        message = await self.conversations.add_message(
            conversation_id,
            "user",
            text,
            transport,
            external_id=external_id,
            metadata=({"private": True} if parsed else {}) if direct else {"untrusted": True},
        )
        if parsed:
            if not owner:
                return ChatResponse(conversation_id=conversation_id, text=DENIED)
            commands = FastCommands(self, transport, user_id, conversation_id)
            page = await commands.handle(parsed, message, state["generation"], started)
            return ChatResponse(conversation_id=conversation_id, text=page.text,
                                command_page=page, duration_ms=commands.duration)
        if direct:
            try:
                from .workspace_chat import handle
                local = await handle(self.workspace,text,conversation_id) if hasattr(self,"workspace") else None
                if local is None:
                    local = await self.profile.handle(text, message, state)
            except ValueError as exc:
                local = str(exc)
            if local is not None:
                await self.engine.db.execute(
                    "UPDATE messages SET metadata_json=? WHERE id=?",
                    (json.dumps({"private": True}), message["id"]),
                )
                await self.conversations.add_message(
                    conversation_id, "assistant", local, transport, metadata={"private": True}
                )
                return ChatResponse(conversation_id=conversation_id, text=local)
        elif (
            transport == "telegram"
            and not owner
            and re.match(
                r"^(какие у меня (сейчас )?цели|(?:покажи|создай|подтверди|останови|подготовь|продолжи|отмени) (?:это |мои |свои )?(?:цел|поручен|исследован|предложен|инициатив)|отключи фоновую активность|что ты (знаешь|помнишь) обо мне|мой профиль|почему ты так решил|исправь информацию|забудь это|запомни это|всегда делай|больше так не делай)",
                text.strip(),
                re.I,
            )
        ):
            return ChatResponse(
                conversation_id=conversation_id, text="Профиль не привязан к этому Telegram ID."
            )
        if self.automation_commands and not dry_run and not evidence:
            answer = await self.automation_commands.handle(
                text, transport, conversation_id, user_id
            )
            if answer is not None:
                preview, approval = answer if isinstance(answer, tuple) else (answer, None)
                await self.conversations.add_message(
                    conversation_id, "assistant", preview, transport
                )
                return ChatResponse(conversation_id=conversation_id, text=preview, automation_approval=approval)
        command_result = (
            await self._command(text, transport, conversation_id)
            if not dry_run and not evidence
            else None
        )
        if command_result:
            return command_result
        await self.engine.initialize()
        run_id = await self.engine.start_run(conversation_id, transport)
        trace = RunTrace(self.engine, run_id)
        trace.items.extend(stages or [])
        await trace.add("classifying", "Определение намерения и профиля агента")
        agent = (
            await self.engine.get_agent(agent_id)
            if agent_id
            else await self.engine.select_agent(text)
        )
        if not agent or not agent["enabled"]:
            agent = await self.engine.select_agent(text)
        task_type = intent(text)
        learning = direct and bool(state["learning"])
        handoff = None
        preferred = []
        avoided = set()
        if learning:
            agent, handoff, preferred, avoided = await self.experience.route(
                agent, text, conversation_id, task_type
            )
        if handoff:
            await trace.add("handoff", handoff, original="personal", destination=agent["id"])
        provenance = {
            "feedback": learning,
            "route": f"Агент {agent['id']} · {handoff or 'тема текущего запроса'}",
        }
        if skill_ids:
            available = {item["id"]: item for item in await self.engine.list_skills(enabled=True)}
            skills = [available[item] for item in skill_ids if item in available][:4]
        else:
            skills = await self.engine.select_skills(agent["id"], text)
        if evidence and not skill_ids:
            chosen = ["visual-grounding"]
            if len(stages or []) > 1:
                chosen.append("image-comparison")
            choices = {
                "ошиб": "screenshot-diagnostics",
                "схем": "technical-diagram-analysis",
                "распозна": "ocr-extraction",
                "таблиц": "table-extraction",
                "скан": "scanned-document-processing",
                "документ": "document-intelligence",
                "фото": "image-analysis",
                "сохран": "attachment-management",
                "уверен": "visual-uncertainty",
                "откуда": "source-attribution",
                "найди": "multimodal-retrieval",
                "какой режим": "multimodal-routing",
            }
            chosen.extend(skill for word, skill in choices.items() if word in text.casefold())
            enabled = {s["id"]: s for s in await self.engine.list_skills(enabled=True)}
            special = [enabled[k] for k in chosen[:3] if k in enabled]
            skills = (special + [s for s in skills if s["id"] not in chosen])[:4]
        selected_skill_ids = [item["id"] for item in skills]
        selected_tools = await self.engine.select_tools(agent, text)
        selected_tools = self._apply_auto_save_policy(selected_tools, text)
        if evidence:
            allowed = set()
            if re.search(r"(создай|добавь|поставь|create|add).{0,35}(задач|task)", text, re.I):
                allowed.add("create_task")
            if re.search(r"запомни|remember", text, re.I):
                allowed.add("save_memory")
            selected_tools = [n for n in selected_tools if n in allowed]
        if not MUTATION.search(text):
            selected_tools = [name for name in selected_tools if name not in avoided]
        if preferred:
            selected_tools.sort(
                key=lambda name: preferred.index(name) if name in preferred else len(preferred)
            )
        model = None if agent["inherit_global_model"] else agent.get("model")
        model = model or self.settings.llm_model
        await self.engine.update_run(
            run_id,
            agent_id=agent["id"],
            model=model,
            skills_json=json.dumps(selected_skill_ids, ensure_ascii=False),
        )
        await trace.add(
            "context",
            "Формирование ограниченного контекста",
            agent=agent["id"],
            skills=selected_skill_ids,
            tools=selected_tools,
        )
        retrieval: dict[str, Any] | None = None
        if (
            self.memory_engine
            and agent["memory_policy"] != "none"
            and (evidence or self.memory_engine.should_retrieve(text))
        ):
            if progress:
                progress("search")
            retrieval = await self.memory_engine.retrieve(
                text,
                transient=(
                    " ".join(
                        page["text"][:150]
                        for item in map(json.loads, evidence.split("\n"))
                        for page in item.get("pages", [])[:1]
                    )[:450]
                    if evidence
                    else ""
                ),
                conversation_id=conversation_id,
            )
            if progress:
                progress("processing")
            self._run_retrievals[run_id] = retrieval
            await trace.add(
                "retrieval",
                "Гибридный поиск в локальной базе знаний",
                retrieval_id=retrieval["id"],
                mode=retrieval["mode"],
                sources=len(retrieval["sources"]),
                **retrieval["metrics"],
            )
        context_start = time.perf_counter()
        messages = await self.context_manager.build(
            text=text,
            conversation_id=conversation_id,
            agent=agent,
            skills=skills,
            evidence=evidence,
            retrieval=retrieval,
            owner=owner,
            current=message["id"],
            after=state["history_after"],
            provenance=provenance,
        )
        if preferred:
            provenance["route"] += " · учтены успешные инструменты"
        if retrieval and retrieval["sources"]:
            provenance["route"] += f" · источников из памяти: {len(retrieval['sources'])}"
        untrusted = any(m["content"].startswith("UNTRUSTED ") for m in messages[1:-1])
        if untrusted and not MUTATION.search(text):
            selected_tools = [
                n
                for n in selected_tools
                if n in self.tools.specs and self.tools.specs[n].permission == "read"
            ]
        if evidence:
            await trace.add(
                "context_ready",
                "Контекст собран",
                duration_ms=int((time.perf_counter() - context_start) * 1000),
            )
        events: list[ToolEvent] = []
        context = ToolContext(
            transport=transport,
            user_id=user_id,
            allow_external=False,
            agent_id=agent["id"],
            conversation_id=conversation_id,
            run_id=run_id,
            dry_run=dry_run,
            reference_datetime=reference_datetime,
            source_ref=external_id or conversation_id,
            progress=progress,
        )
        attempts = [0]
        outcome = "success"
        llm_calls = 0
        prompt_tokens = 0
        completion_tokens = 0
        completed_mutations: set[str] = set()
        created_task_ids: set[str] = set()
        current_task = asyncio.current_task()
        if current_task:
            self._running[run_id] = current_task
            self._run_conversations[run_id] = conversation_id
        try:
            async with asyncio.timeout(float(agent["timeout_seconds"])):
                await trace.add("queued", "Ожидание последовательной очереди LM Studio")
                queue_started = time.perf_counter()
                async with self._llm_lock:
                    await trace.add(
                        "inference",
                        "Запрос к общей локальной модели",
                        queue_wait_ms=int((time.perf_counter() - queue_started) * 1000),
                    )
                    while len(events) <= int(agent["max_tool_calls"]):
                        if owner:
                            fresh = await self.profile.state()
                            if fresh["history_after"] != state[
                                "history_after"
                            ] or not self.profile.authorized(fresh, transport, user_id):
                                outcome = "limited"
                                return await self._finish(
                                    run_id,
                                    conversation_id,
                                    transport,
                                    "Контекст изменился. Проверьте уже выполненные действия.",
                                    agent["id"],
                                    selected_skill_ids,
                                    events,
                                    trace,
                                    started,
                                    llm_calls,
                                    prompt_tokens,
                                    completion_tokens,
                                    status="limited",
                                )
                        check_ram(self.settings)
                        result = await self._complete(
                            messages,
                            self.tools.schemas(tuple(selected_tools)),
                            agent,
                            counter=attempts,
                        )
                        llm_calls = attempts[0]
                        if not isinstance(result, dict):
                            raise ValueError("Model returned a non-object response")
                        usage = result.pop("_usage", {}) or {}
                        llm_timing = result.pop("_timing", {}) or {}
                        prompt_tokens += int(usage.get("prompt_tokens") or 0)
                        completion_tokens += int(usage.get("completion_tokens") or 0)
                        await trace.add(
                            "llm_completed",
                            "Ответ локальной модели получен",
                            call=llm_calls,
                            **llm_timing,
                        )
                        await self.engine.update_run(
                            run_id,
                            llm_calls=llm_calls,
                            prompt_tokens=prompt_tokens or None,
                            completion_tokens=completion_tokens or None,
                        )
                        tool_calls = result.get("tool_calls") or []
                        if not isinstance(tool_calls, list):
                            raise ValueError("Model returned malformed tool_calls")
                        if not tool_calls:
                            answer = str(result.get("content") or "").strip()
                            if not answer:
                                answer = "Модель не вернула текстовый ответ."
                            await trace.add("completed", "Итоговый ответ сформирован")
                            return await self._finish(
                                run_id,
                                conversation_id,
                                transport,
                                answer,
                                agent["id"],
                                selected_skill_ids,
                                events,
                                trace,
                                started,
                                llm_calls,
                                prompt_tokens,
                                completion_tokens,
                                provenance=provenance,
                            )
                        if len(events) + len(tool_calls) > int(agent["max_tool_calls"]):
                            break
                        messages.append(
                            {
                                "role": "assistant",
                                "content": result.get("content"),
                                "tool_calls": tool_calls,
                            }
                        )
                        await trace.add(
                            "tools",
                            "Проверка политик и выполнение инструментов",
                            count=len(tool_calls),
                        )
                        batch_start = len(events)
                        for call in tool_calls:
                            function = call.get("function", {})
                            name = str(function.get("name", ""))
                            raw_arguments = function.get("arguments") or {}
                            if isinstance(raw_arguments, str):
                                try:
                                    arguments = json.loads(raw_arguments)
                                except json.JSONDecodeError:
                                    arguments = {}
                            elif isinstance(raw_arguments, dict):
                                arguments = raw_arguments
                            else:
                                arguments = {}
                            signature = json.dumps(
                                {"name": name, "arguments": arguments},
                                ensure_ascii=False,
                                sort_keys=True,
                                default=str,
                            )
                            spec = self.tools.specs.get(name)
                            mutation = bool(spec and spec.permission != "read")
                            targets_new_task = (
                                name in {"update_task", "complete_task"}
                                and str(arguments.get("task_id") or "") in created_task_ids
                            )
                            from_evidence = untrusted or any(
                                e.name
                                in {
                                    "search_documents",
                                    "get_document_chunks",
                                    "search_memory",
                                    "hybrid_search",
                                    "semantic_search",
                                    "get_related_memory",
                                }
                                or (
                                    e.name in self.tools.specs
                                    and self.tools.specs[e.name].source != "builtin"
                                )
                                for e in events
                            )
                            if (
                                name not in selected_tools
                                or (mutation and from_evidence and not MUTATION.search(text))
                                or (
                                    mutation
                                    and from_evidence
                                    and name
                                    in {
                                        "save_memory",
                                        "update_memory",
                                        "archive_memory",
                                        "create_note",
                                    }
                                    and not re.search(
                                        "запомни|сохрани|запиши|заметк|памят|remember|note",
                                        text,
                                        re.I,
                                    )
                                )
                                or (
                                    name in {"save_memory", "update_memory"}
                                    and SECRET.search(str(arguments.get("content", "")))
                                )
                                or (
                                    evidence
                                    and (
                                        name not in selected_tools
                                        or clean(signature) != signature
                                        or completed_mutations
                                    )
                                )
                            ):
                                tool_result = {
                                    "ok": False,
                                    "executed": False,
                                    "suppressed": True,
                                    "error": "Действие не разрешено исходным поручением",
                                }
                            elif targets_new_task:
                                tool_result = {
                                    "ok": False,
                                    "executed": False,
                                    "suppressed": True,
                                    "error": (
                                        "A task created in this request must not be updated again; "
                                        "include all requested fields in create_task"
                                    ),
                                }
                            elif mutation and signature in completed_mutations:
                                tool_result = {
                                    "ok": False,
                                    "executed": False,
                                    "suppressed": True,
                                    "error": "Duplicate successful tool call was not executed again",
                                }
                            else:
                                tool_started = time.perf_counter()
                                tool_result = await self.tools.execute(name, arguments, context)
                                await trace.add(
                                    "tool_completed",
                                    "Инструмент выполнен",
                                    name=name,
                                    source=(
                                        self.tools.specs[name].source
                                        if name in self.tools.specs
                                        else "unknown"
                                    ),
                                    duration_ms=int((time.perf_counter() - tool_started) * 1000),
                                    ok=bool(tool_result.get("ok")),
                                    executed=bool(tool_result.get("executed", True)),
                                )
                            if (
                                mutation
                                and tool_result.get("ok")
                                and tool_result.get("executed", True)
                            ):
                                completed_mutations.add(signature)
                            if name == "create_task" and tool_result.get("ok"):
                                task_id = str((tool_result.get("task") or {}).get("id") or "")
                                if task_id:
                                    created_task_ids.add(task_id)
                            events.append(
                                ToolEvent(name=name, arguments=arguments, result=tool_result)
                            )
                            messages.append(
                                {
                                    "role": "tool",
                                    "tool_call_id": call.get("id", name),
                                    "name": name,
                                    "content": json.dumps(
                                        tool_result, ensure_ascii=False, default=str
                                    ),
                                }
                            )
                            await self.engine.update_run(run_id, tool_calls=len(events))
                        batch = events[batch_start:]
                        mixed_memory_task = any(
                            token in text.casefold()
                            for token in ("запомни", "сохрани", "факт", "remember")
                        ) and any(
                            token in text.casefold()
                            for token in ("задач", "напомни", "поруч", "task", "remind")
                        )
                        if (
                            len(batch) == 1
                            and not mixed_memory_task
                            and batch[0].name
                            in {
                                "create_task",
                                "update_task",
                                "complete_task",
                                "create_reminder",
                                "update_memory",
                                "archive_memory",
                            }
                        ):
                            await trace.add(
                                "completed",
                                "Итог сформирован из проверенных результатов инструментов",
                                deterministic=True,
                            )
                            answer = "Выполнено:\n" + "\n".join(
                                f"- {self._event_summary(event)}" for event in batch
                            )
                            return await self._finish(
                                run_id,
                                conversation_id,
                                transport,
                                answer,
                                agent["id"],
                                selected_skill_ids,
                                events,
                                trace,
                                started,
                                llm_calls,
                                prompt_tokens,
                                completion_tokens,
                                provenance=provenance,
                            )
            outcome = "limited"
            answer = "Остановил выполнение: превышен лимит действий или времени."
            await trace.add("limited", answer)
            response = await self._finish(
                run_id,
                conversation_id,
                transport,
                answer,
                agent["id"],
                selected_skill_ids,
                events,
                trace,
                started,
                llm_calls,
                prompt_tokens,
                completion_tokens,
                status="limited",
            )
            return response
        except TimeoutError:
            outcome = "timeout"
            answer = TIMEOUT
            await trace.add("timeout", answer)
            return await self._finish(
                run_id,
                conversation_id,
                transport,
                answer,
                agent["id"],
                selected_skill_ids,
                events,
                trace,
                started,
                attempts[0],
                prompt_tokens,
                completion_tokens,
                status="timeout",
                generated=bool(llm_calls),
            )
        except asyncio.CancelledError:
            outcome = "cancelled"
            duration = int((time.perf_counter() - started) * 1000)
            await self.engine.update_run(
                run_id,
                stage="cancelled",
                status="cancelled",
                trace_json=json.dumps(trace.items, ensure_ascii=False),
                finished_at=datetime.now(UTC).isoformat(),
                duration_ms=duration,
            )
            raise
        except Exception as exc:
            from .diagnostic_probes import failure_code

            outcome = "model_error" if isinstance(exc, LLMUnavailable) else "failed"
            duration = int((time.perf_counter() - started) * 1000)
            await self.logs.add(
                agent["id"],
                "chat",
                "failed",
                duration,
                {"error": type(exc).__name__ if evidence else str(exc)[:1000], "run_id": run_id,
                 "diagnostic_code": failure_code(exc, generation=True) if isinstance(exc, LLMUnavailable) else "failed",
                 "route": "agent", "llm_calls": attempts[0], "llm_generated": bool(llm_calls),
                 "tool_names": [event.name for event in events]},
            )
            await self.engine.update_run(
                run_id,
                stage="failed",
                status="failed",
                llm_calls=attempts[0],
                error=type(exc).__name__ if evidence else str(exc)[:2000],
                trace_json=json.dumps(trace.items, ensure_ascii=False),
                finished_at=datetime.now(UTC).isoformat(),
                duration_ms=duration,
            )
            raise
        finally:
            self._running.pop(run_id, None)
            self._run_conversations.pop(run_id, None)
            self._run_retrievals.pop(run_id, None)
            if learning:
                try:
                    await self.experience.record(
                        run_id,
                        conversation_id,
                        task_type,
                        agent["id"],
                        events,
                        outcome,
                        int((time.perf_counter() - started) * 1000),
                        attempts[0],
                        state["generation"],
                    )
                except sqlite3.Error:
                    logger.warning("Cannot record optional task metrics")

    async def _complete(
        self,
        messages: list[dict[str, Any]],
        schemas: list[dict[str, Any]],
        agent: dict[str, Any],
        attempts: int = 2,
        counter: list[int] | None = None,
    ) -> dict[str, Any]:
        method = self.llm.complete
        parameters = inspect.signature(method).parameters
        kwargs: dict[str, Any] = {}
        if "model" in parameters:
            kwargs = {
                "model": None if agent["inherit_global_model"] else agent.get("model"),
                "temperature": agent["temperature"],
                "max_tokens": agent["generation_limit"],
                "reasoning_effort": agent.get("reasoning_effort"),
                "timeout_seconds": agent["timeout_seconds"],
            }
            kwargs["reasoning_effort"] = (
                agent.get("reasoning_effort") or self.settings.llm_reasoning_effort
            )
        last_error: Exception | None = None
        for attempt in range(attempts):
            try:
                if counter is not None:
                    counter[0] += 1
                response = await method(messages, schemas, **kwargs)
                if not isinstance(response, dict):
                    raise ValueError("Model returned a non-object response")
                if "tool_calls" in response and not isinstance(response.get("tool_calls"), list):
                    raise ValueError("Model returned malformed tool_calls")
                return response
            except (LLMUnavailable, ValueError) as exc:
                last_error = exc
                if attempt + 1 < attempts:
                    await asyncio.sleep(0.2)
        if last_error:
            raise last_error
        raise RuntimeError("LLM request failed")

    def _apply_auto_save_policy(self, tools: list[str], text: str) -> list[str]:
        mode = self.settings.memory_auto_save_mode
        if "save_memory" not in tools or mode in {"balanced", "extended"}:
            return tools
        normalized = text.casefold()
        explicit = any(
            marker in normalized
            for marker in ("запомни", "сохрани в память", "remember", "не забудь, что")
        )
        durable_first_person = any(
            marker in normalized
            for marker in (
                "у меня ",
                "мой ",
                "моя ",
                "мои ",
                "я предпочитаю",
                "я решил",
                "теперь у меня",
            )
        )
        allowed = explicit or (mode == "conservative" and durable_first_person)
        return tools if allowed else [name for name in tools if name != "save_memory"]

    async def _finish(
        self,
        run_id: str,
        conversation_id: str,
        transport: str,
        answer: str,
        agent_id: str,
        skills: list[str],
        events: list[ToolEvent],
        trace: RunTrace,
        started: float,
        llm_calls: int,
        prompt_tokens: int,
        completion_tokens: int,
        status: str = "completed",
        provenance: dict | None = None,
        generated: bool | None = None,
    ) -> ChatResponse:
        answer = self._validated_answer(answer, events)
        await self.conversations.add_message(
            conversation_id, "assistant", answer, transport, metadata=provenance
        )
        duration = int((time.perf_counter() - started) * 1000)
        timings = self._timing_summary(trace.items, duration)
        await self.logs.add(
            agent_id,
            "chat",
            status,
            duration,
            {
                "route": "agent",
                "llm_generated": bool(llm_calls) if generated is None else generated,
                "tool_names": [event.name for event in events],
                "tools": len(events),
                "llm_calls": llm_calls,
                "run_id": run_id,
                "skills": skills,
                "timings": timings,
            },
        )
        await self.engine.update_run(
            run_id,
            stage=status,
            status=status,
            llm_calls=llm_calls,
            tool_calls=len(events),
            prompt_tokens=prompt_tokens or None,
            completion_tokens=completion_tokens or None,
            trace_json=json.dumps(trace.items, ensure_ascii=False),
            finished_at=datetime.now(UTC).isoformat(),
            duration_ms=duration,
        )
        return ChatResponse(
            conversation_id=conversation_id,
            text=answer,
            tool_events=events,
            feedback_available=bool(provenance and provenance.get("feedback")),
            run_id=run_id,
            agent_id=agent_id,
            skills=skills,
            trace=trace.items,
            duration_ms=duration,
            llm_calls=llm_calls,
            prompt_tokens=prompt_tokens or None,
            completion_tokens=completion_tokens or None,
            timings=timings,
            retrieval_id=(self._run_retrievals.get(run_id) or {}).get("id"),
            sources=(self._run_retrievals.get(run_id) or {}).get("sources", []),
        )

    @staticmethod
    def _event_summary(event: ToolEvent) -> str:
        result = event.result
        if result.get("unchanged"):
            task = result.get("task") or {}
            deadline = task.get("due_date") or task.get("due_at")
            suffix = f" ({deadline})" if deadline else ""
            return f"Задача уже имеет требуемый срок{suffix}; изменение не выполнялось."
        if result.get("dry_run"):
            return f"{event.name}: аргументы проверены в Dry Run, данные не изменены."
        values = {
            "create_task": ("task", "Создана задача"),
            "update_task": ("task", "Обновлена задача"),
            "complete_task": ("task", "Завершена задача"),
            "save_memory": ("memory", "Сохранено в память"),
            "update_memory": ("memory", "Обновлена запись памяти"),
            "create_note": ("note", "Создана заметка"),
            "create_reminder": ("reminder", "Создано напоминание"),
        }
        key, label = values.get(event.name, ("", event.name))
        entity = result.get(key) if key else None
        if isinstance(entity, dict):
            value = entity.get("title") or entity.get("content") or entity.get("text")
            if value:
                deadline = entity.get("due_date") or entity.get("due_at")
                suffix = f", срок {deadline}" if deadline else ""
                return f"{label}: «{value}»{suffix}."
        return f"{label}: выполнено."

    @staticmethod
    def _timing_summary(trace: list[dict[str, Any]], total_ms: int) -> dict[str, Any]:
        summary: dict[str, Any] = {
            "total_ms": total_ms,
            "queue_ms": 0,
            "model_resolution_ms": 0,
            "model_load_ms": 0,
            "runtime_load_ms": 0,
            "inference_ms": 0,
            "tools_ms": 0,
            "local_tools_ms": 0,
            "external_tools_ms": 0,
        }
        calls: list[dict[str, Any]] = []
        for item in trace:
            details = item.get("details") or {}
            if item.get("stage") == "inference":
                summary["queue_ms"] += int(details.get("queue_wait_ms") or 0)
            elif item.get("stage") == "llm_completed":
                timing = {
                    key: details.get(key)
                    for key in (
                        "call",
                        "model",
                        "model_resolution_ms",
                        "model_load_ms",
                        "runtime_load_ms",
                        "inference_ms",
                        "model_was_loaded",
                    )
                    if key in details
                }
                calls.append(timing)
                for key in (
                    "model_resolution_ms",
                    "model_load_ms",
                    "runtime_load_ms",
                    "inference_ms",
                ):
                    summary[key] += int(details.get(key) or 0)
            elif item.get("stage") == "tool_completed":
                duration = int(details.get("duration_ms") or 0)
                summary["tools_ms"] += duration
                if details.get("source") in {"integration", "mcp"}:
                    summary["external_tools_ms"] += duration
                else:
                    summary["local_tools_ms"] += duration
        summary["llm_calls"] = calls
        return summary

    def _validated_answer(self, answer: str, events: list[ToolEvent]) -> str:
        if not events:
            return answer
        successful: list[ToolEvent] = []
        notices: list[ToolEvent] = []
        failed: list[ToolEvent] = []
        for event in events:
            spec = self.tools.specs.get(event.name)
            if event.result.get("dry_run"):
                notices.append(event)
            elif event.result.get("ok"):
                if spec and spec.permission != "read":
                    successful.append(event)
            else:
                failed.append(event)

        if failed or notices:
            lines: list[str] = []
            if successful:
                lines.append("Выполнено частично:")
                lines.extend(f"- {self._event_summary(event)}" for event in successful)
            if notices:
                if lines:
                    lines.append("")
                lines.append("Проверено без изменения данных:")
                lines.extend(f"- {self._event_summary(event)}" for event in notices)
            if failed:
                if lines:
                    lines.append("")
                lines.append("Не выполнено:")
                for event in failed:
                    result = event.result
                    if result.get("requires_confirmation"):
                        detail = f"требуется подтверждение (код {result.get('approval_id')})"
                    else:
                        if result.get("timeout"):
                            lines.append(TIMEOUT)
                            continue
                        if event.name.startswith(("integration__", "mcp__")):
                            lines.append(INTEGRATION)
                            continue
                        detail = str(result.get("error") or "неизвестная ошибка")
                    lines.append(f"- {event.name}: {detail}.")
            return "\n".join(lines)

        if not successful:
            return answer
        salient: set[str] = set()
        for event in successful:
            serialized = json.dumps(event.result, ensure_ascii=False, default=str)
            salient.update(
                token
                for token in re.findall(r"[\w-]+", serialized.casefold(), flags=re.UNICODE)
                if len(token) >= 5 and not token.isdigit()
            )
        answer_tokens = set(re.findall(r"[\w-]+", answer.casefold(), flags=re.UNICODE))
        if salient and salient.isdisjoint(answer_tokens):
            return "Выполнено:\n" + "\n".join(
                f"- {self._event_summary(event)}" for event in successful
            )
        return answer

    def cancel(self, run_id: str) -> bool:
        task = self._running.get(run_id)
        if not task or task.done():
            return False
        task.cancel()
        return True

    def cancel_conversation(self, conversation_id: str) -> bool:
        cancelled = False
        for run_id, active_conversation in list(self._run_conversations.items()):
            if active_conversation == conversation_id:
                cancelled = self.cancel(run_id) or cancelled
        return cancelled

    def status(self) -> dict[str, Any]:
        return {
            "running": list(self._running),
            "queue_depth": max(0, len(self._running) - int(self._llm_lock.locked())),
            "llm_busy": self._llm_lock.locked(),
        }


class SpeechService:
    def __init__(self, settings: AppSettings) -> None:
        self.settings = settings
        self._load_lock = asyncio.Lock()
        self._model: Any = None
        self._loading = False
        self._error: str | None = None

    async def load(self) -> None:
        async with self._load_lock:
            await self._load_once()

    async def _load_once(self) -> None:
        if self._model is not None:
            return
        self._loading = True
        self._error = None
        logger.info(
            "speech_model stage=load status=started model=%s device=%s compute_type=%s runtime=%s",
            self.settings.whisper_model,
            self.settings.whisper_device,
            self.settings.whisper_compute_type,
            audio_runtime_info(),
        )
        try:
            from faster_whisper import WhisperModel

            self._model = await asyncio.to_thread(
                WhisperModel,
                self.settings.whisper_model,
                device=self.settings.whisper_device,
                compute_type=self.settings.whisper_compute_type,
            )
            logger.info(
                "speech_model stage=load status=succeeded model=%s device=%s",
                self.settings.whisper_model,
                self.settings.whisper_device,
            )
        except Exception as exc:
            self._error = str(exc)
            logger.error(
                "speech_model stage=load status=failed error_type=%s error=%s",
                type(exc).__name__,
                str(exc)[:2000],
            )
            raise
        finally:
            self._loading = False

    async def transcribe(self, path: Path) -> dict[str, Any]:
        async with getattr(self, "model_lock", asyncio.Lock()):
            check_ram(self.settings)
            return await self._transcribe(path)

    async def _transcribe(self, path):
        await self.load()
        logger.info(
            "speech_audio stage=transcribe status=started format=%s size_bytes=%d",
            path.suffix.casefold(),
            path.stat().st_size,
        )

        def run() -> dict[str, Any]:
            segments, info = self._model.transcribe(
                str(path),
                language=self.settings.whisper_language,
                vad_filter=True,
                beam_size=5,
            )
            text = " ".join(segment.text.strip() for segment in segments).strip()
            return {
                "text": text,
                "language": info.language,
                "language_probability": info.language_probability,
            }

        try:
            result = await asyncio.to_thread(run)
        except Exception as exc:
            self._error = str(exc)
            logger.error(
                "speech_audio stage=transcribe status=failed format=%s error_type=%s error=%s",
                path.suffix.casefold(),
                type(exc).__name__,
                str(exc)[:2000],
            )
            raise
        logger.info(
            "speech_audio stage=transcribe status=succeeded format=%s language=%s",
            path.suffix.casefold(),
            result.get("language"),
        )
        return result

    async def unload(self) -> None:
        self._model = None
        await asyncio.to_thread(gc.collect)

    def status(self) -> dict[str, Any]:
        return {
            "loaded": self._model is not None,
            "loading": self._loading,
            "model": self.settings.whisper_model,
            "device": self.settings.whisper_device,
            "language": self.settings.whisper_language or "auto",
            "error": self._error,
            "runtime": audio_runtime_info(),
        }


class DocumentService:
    def __init__(self, settings: AppSettings, documents: DocumentRepository, attachments) -> None:
        self.settings = settings
        self.documents = documents
        self.attachments = attachments

    def _chunks(self, text: str) -> list[dict[str, Any]]:
        target = self.settings.document_chunk_chars
        overlap = self.settings.document_chunk_overlap
        chunks: list[dict[str, Any]] = []
        pages = text.split("\f")
        for page_index, page in enumerate(pages, 1):
            normalized = page.replace("\x00", "").strip()
            if not normalized:
                continue
            start = 0
            section: str | None = None
            while start < len(normalized):
                end = min(len(normalized), start + target)
                if end < len(normalized):
                    boundary = max(
                        normalized.rfind("\n\n", start + target // 2, end),
                        normalized.rfind(". ", start + target // 2, end),
                        normalized.rfind(" ", start + target // 2, end),
                    )
                    if boundary > start:
                        end = boundary + 1
                content = normalized[start:end].strip()
                heading = next(
                    (
                        line.lstrip("# ").strip()
                        for line in content.splitlines()[:3]
                        if line.strip().startswith("#")
                    ),
                    None,
                )
                if heading:
                    section = heading[:500]
                if content:
                    chunks.append(
                        {
                            "content": content,
                            "page_number": page_index if len(pages) > 1 else None,
                            "section": section,
                        }
                    )
                if end >= len(normalized):
                    break
                start = max(start + 1, end - overlap)
        return chunks

    async def ingest_bytes(
        self, filename: str, data: bytes, media_type: str | None = None, source: str = "upload"
    ) -> dict[str, Any]:
        row = await self.attachments.receive(filename, data, source, retention="knowledge")
        result = await self.attachments.process(row["id"], mode="ocr")
        doc = await self.documents.get(result["document_id"])
        doc["chunks"] = len(await self.documents.chunks(doc["id"], 10000))
        return doc

    async def delete(self, document_id: str) -> bool:
        row = await self.documents.delete(document_id)
        if not row:
            return False
        path = Path(str(row["storage_path"]))
        other = await self.documents.db.fetch_one(
            "SELECT id FROM documents WHERE storage_path=?", (str(path),)
        )
        if (
            row["source"] != "attachment"
            and not other
            and path.exists()
            and path.parent == self.settings.attachments_dir
        ):
            path.unlink(missing_ok=True)
        return True


class SchedulerService:
    def __init__(
        self,
        reminders: ReminderRepository,
        logs: ExecutionLogRepository,
        storage: StorageManager,
    ) -> None:
        self.reminders = reminders
        self.logs = logs
        self.storage = storage
        self.telegram_sender: Any = None
        self.automations = None
        self.scheduler = AsyncIOScheduler(timezone="UTC")

    def start(self) -> None:
        if not self.scheduler.running:
            self.scheduler.add_job(
                self._deliver_due,
                "interval",
                seconds=20,
                id="deliver-reminders",
                max_instances=1,
                coalesce=True,
            )
            self.scheduler.add_job(
                self.storage.scheduled_backup,
                "interval",
                minutes=15,
                id="storage-backup",
                max_instances=1,
                coalesce=True,
            )
            if self.automations:
                self.scheduler.add_job(
                    self.automations.tick,
                    "interval",
                    seconds=10,
                    id="automation-queue",
                    max_instances=1,
                    coalesce=True,
                    misfire_grace_time=60,
                )
            self.scheduler.start()

    async def stop(self) -> None:
        if self.scheduler.running:
            self.scheduler.shutdown(wait=False)

    async def _deliver_due(self) -> None:
        for reminder in await self.reminders.due():
            try:
                if reminder["target_transport"] == "telegram":
                    if not self.telegram_sender or not reminder["target_user_id"]:
                        raise RuntimeError("Telegram target is unavailable")
                    await self.telegram_sender(reminder["target_user_id"], reminder["text"])
                await self.reminders.delivered(reminder["id"])
                await self.logs.add("scheduler", "deliver_reminder", "completed")
            except Exception as exc:
                await self.logs.add(
                    "scheduler",
                    "deliver_reminder",
                    "failed",
                    details={"error": str(exc), "reminder_id": reminder["id"]},
                )


def backup_data(settings: AppSettings, destination: Path) -> Path:
    destination.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    archive_base = destination / f"second-mind-backup-{stamp}"
    if not settings.database_path.exists():
        raise FileNotFoundError("Second Mind database does not exist")
    with tempfile.TemporaryDirectory(prefix="second-mind-backup-") as temp_dir:
        staging = Path(temp_dir)
        source = sqlite3.connect(settings.database_path)
        target = sqlite3.connect(staging / settings.database_path.name)
        try:
            source.backup(target)
        finally:
            target.close()
            source.close()
        config = settings.data_dir / "config.json"
        if config.exists():
            shutil.copy2(config, staging / config.name)
        if settings.attachments_dir.exists():
            shutil.copytree(settings.attachments_dir, staging / "attachments")
        return Path(shutil.make_archive(str(archive_base), "zip", staging))
