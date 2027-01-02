from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from typing import Any

import pytest

from second_mind.container import Container
from second_mind.schemas import TaskCreate
from second_mind.tools import ToolContext


class MultiToolLLM:
    def __init__(self) -> None:
        self.calls = 0

    async def complete(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> dict[str, Any]:
        self.calls += 1
        if self.calls == 1:
            return {
                "content": None,
                "tool_calls": [
                    {
                        "id": "task-call",
                        "type": "function",
                        "function": {
                            "name": "create_task",
                            "arguments": json.dumps({"title": "Buy milk"}),
                        },
                    },
                    {
                        "id": "memory-call",
                        "type": "function",
                        "function": {
                            "name": "save_memory",
                            "arguments": json.dumps(
                                {"content": "User drinks oat milk", "kind": "preference"}
                            ),
                        },
                    },
                ],
            }
        return {"content": "Created the task and saved the preference.", "tool_calls": []}


@pytest.mark.asyncio
async def test_chat_executes_multiple_actions(container: Container) -> None:
    await container.db.initialize()
    fake = MultiToolLLM()
    container.chat.llm = fake  # type: ignore[assignment]
    response = await container.chat.reply("Buy milk and remember I drink oat milk")

    assert fake.calls == 2
    assert [event.name for event in response.tool_events] == ["create_task", "save_memory"]
    assert (await container.tasks.list())[0]["title"] == "Buy milk"
    assert (await container.memories.search("oat milk"))[0]["kind"] == "preference"


@pytest.mark.asyncio
async def test_chat_suppresses_duplicate_successful_mutation(container: Container) -> None:
    await container.db.initialize()
    repeated = {
        "content": None,
        "tool_calls": [
            {
                "id": "task-call",
                "type": "function",
                "function": {
                    "name": "create_task",
                    "arguments": json.dumps({"title": "Проверить сеть"}),
                },
            },
            {
                "id": "task-call-duplicate",
                "type": "function",
                "function": {
                    "name": "create_task",
                    "arguments": json.dumps({"title": "Проверить сеть"}),
                },
            },
        ],
    }

    class RepeatingLLM:
        def __init__(self) -> None:
            self.responses = [repeated, {"content": "Всё выполнено.", "tool_calls": []}]
            self.calls = 0

        async def complete(
            self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
        ) -> dict[str, Any]:
            result = self.responses[self.calls]
            self.calls += 1
            return result

    container.chat.llm = RepeatingLLM()  # type: ignore[assignment]
    response = await container.chat.reply("Создай задачу проверить сеть", agent_id="task")

    assert len(await container.tasks.list()) == 1
    assert len(response.tool_events) == 2
    assert response.tool_events[1].result["suppressed"] is True
    assert "Выполнено частично" in response.text
    assert "Duplicate successful tool call" in response.text


@pytest.mark.asyncio
async def test_chat_blocks_unnecessary_update_of_just_created_task(
    container: Container,
) -> None:
    await container.db.initialize()

    class ExtraUpdateLLM:
        def __init__(self) -> None:
            self.calls = 0

        async def complete(
            self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
        ) -> dict[str, Any]:
            self.calls += 1
            if self.calls == 1:
                return {
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "create",
                            "type": "function",
                            "function": {
                                "name": "create_task",
                                "arguments": json.dumps(
                                    {"title": "Проверить сеть", "due_date": "2030-01-02"}
                                ),
                            },
                        },
                        {
                            "id": "remember",
                            "type": "function",
                            "function": {
                                "name": "save_memory",
                                "arguments": json.dumps(
                                    {"content": "Роутер называется Порфирий"}
                                ),
                            },
                        },
                    ],
                }
            if self.calls == 2:
                created = next(
                    json.loads(str(message["content"]))["task"]
                    for message in messages
                    if message.get("role") == "tool" and message.get("name") == "create_task"
                )
                return {
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "extra-update",
                            "type": "function",
                            "function": {
                                "name": "update_task",
                                "arguments": json.dumps(
                                    {"task_id": created["id"], "description": "лишнее изменение"}
                                ),
                            },
                        }
                    ],
                }
            return {"content": "Все три операции успешны.", "tool_calls": []}

    container.chat.llm = ExtraUpdateLLM()  # type: ignore[assignment]
    response = await container.chat.reply(
        "Запомни имя роутера и создай задачу проверить сеть на 2 января 2030 года"
    )

    task = (await container.tasks.list())[0]
    assert task["description"] == ""
    assert response.tool_events[-1].result["suppressed"] is True
    assert "Выполнено частично" in response.text
    assert "Порфирий" in response.text
    assert "include all requested fields" in response.text


@pytest.mark.asyncio
async def test_final_answer_is_anchored_to_current_successful_tool_result(
    container: Container,
) -> None:
    await container.db.initialize()

    class StaleAnswerLLM:
        def __init__(self) -> None:
            self.calls = 0

        async def complete(
            self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
        ) -> dict[str, Any]:
            self.calls += 1
            if self.calls == 1:
                return {
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "memory",
                            "type": "function",
                            "function": {
                                "name": "save_memory",
                                "arguments": json.dumps(
                                    {"content": "После обновления NanoPi R3S сеть стабильна"}
                                ),
                            },
                        }
                    ],
                }
            return {
                "content": "Не удалось перенести предыдущую задачу без её ID.",
                "tool_calls": [],
            }

    container.chat.llm = StaleAnswerLLM()  # type: ignore[assignment]
    response = await container.chat.reply(
        "Сегодня обновил прошивку NanoPi R3S. После обновления сеть стабильна"
    )

    assert "NanoPi R3S" in response.text
    assert "предыдущую задачу" not in response.text


@pytest.mark.asyncio
async def test_tool_validation_and_external_permission(container: Container) -> None:
    await container.db.initialize()
    invalid = await container.tools.execute(
        "create_task", {"title": ""}, ToolContext(transport="test")
    )
    assert invalid["ok"] is False

    denied = await container.tools.execute(
        "send_telegram_message",
        {"user_id": "123", "text": "hello"},
        ToolContext(transport="test", allow_external=False),
    )
    assert denied == {"ok": False, "error": "External action requires explicit user confirmation"}


@pytest.mark.asyncio
async def test_search_tasks_finds_id_and_partial_update_preserves_other_fields(
    container: Container,
) -> None:
    await container.db.initialize()
    task = await container.tasks.create(
        TaskCreate(
            title="Проверить домашнюю сеть",
            description="Не сбрасывать настройки роутера",
            priority=3,
        )
    )

    found = await container.tools.execute(
        "search_tasks",
        {"query": "домашняя сеть"},
        ToolContext(transport="test", agent_id="task"),
    )
    updated = await container.tools.execute(
        "update_task",
        {"task_id": found["tasks"][0]["id"], "status": "in_progress"},
        ToolContext(transport="test", agent_id="task"),
    )

    assert found["count"] == 1
    assert updated["ok"] is True
    assert updated["task"]["id"] == task["id"]
    assert updated["task"]["title"] == task["title"]
    assert updated["task"]["description"] == task["description"]
    assert updated["task"]["priority"] == 3


@pytest.mark.asyncio
async def test_task_tool_uses_due_date_without_inventing_time(container: Container) -> None:
    await container.db.initialize()
    result = await container.tools.execute(
        "create_task",
        {"title": "Проверить сеть", "due_date": date(2030, 1, 2).isoformat()},
        ToolContext(transport="test", agent_id="task"),
    )

    assert result["ok"] is True
    assert result["task"]["due_date"] == "2030-01-02"
    assert result["task"]["due_at"] is None


@pytest.mark.asyncio
async def test_task_tool_resolves_nearest_monday_and_skips_identical_update(
    container: Container,
) -> None:
    await container.db.initialize()
    task = await container.tasks.create(TaskCreate(title="Проверить домашнюю сеть"))
    context = ToolContext(
        transport="test",
        agent_id="task",
        reference_datetime=datetime(
            2026, 12, 2, 12, tzinfo=timezone(timedelta(hours=3))
        ),
    )

    moved = await container.tools.execute(
        "update_task",
        {"task_id": task["id"], "due_expression": "ближайший понедельник"},
        context,
    )
    unchanged = await container.tools.execute(
        "update_task",
        {"task_id": task["id"], "due_expression": "ближайший понедельник"},
        context,
    )

    assert moved["task"]["due_date"] == "2026-12-07"
    assert moved["task"]["due_at"] is None
    assert unchanged["ok"] is True
    assert unchanged["executed"] is False
    assert unchanged["unchanged"] is True


@pytest.mark.asyncio
async def test_reminder_uses_backend_date_resolver(container: Container) -> None:
    await container.db.initialize()
    result = await container.tools.execute(
        "create_reminder",
        {"text": "Позвонить врачу", "due_expression": "завтра в 9"},
        ToolContext(
            transport="test",
            agent_id="calendar",
            reference_datetime=datetime(
                2026, 12, 2, 12, tzinfo=timezone(timedelta(hours=3))
            ),
        ),
    )

    assert result["ok"] is True
    assert result["reminder"]["due_at"] == "2026-12-03T06:00:00+00:00"


@pytest.mark.asyncio
async def test_task_move_finishes_from_verified_tool_result_without_final_llm(
    container: Container,
) -> None:
    await container.db.initialize()
    task = await container.tasks.create(TaskCreate(title="Проверить домашнюю сеть"))

    class MoveTaskLLM:
        def __init__(self) -> None:
            self.calls = 0
            self.tool_names: list[list[str]] = []

        async def complete(
            self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
        ) -> dict[str, Any]:
            self.tool_names.append([item["function"]["name"] for item in tools])
            self.calls += 1
            if self.calls == 1:
                return {
                    "content": None,
                    "_timing": {
                        "model_resolution_ms": 4,
                        "model_load_ms": 1200,
                        "runtime_load_ms": 1100,
                        "inference_ms": 80,
                        "model_was_loaded": False,
                    },
                    "tool_calls": [
                        {
                            "id": "search",
                            "type": "function",
                            "function": {
                                "name": "search_tasks",
                                "arguments": json.dumps({"query": "домашняя сеть"}),
                            },
                        }
                    ],
                }
            return {
                "content": None,
                "_timing": {
                    "model_resolution_ms": 1,
                    "model_load_ms": 0,
                    "runtime_load_ms": 0,
                    "inference_ms": 70,
                    "model_was_loaded": True,
                },
                "tool_calls": [
                    {
                        "id": "update",
                        "type": "function",
                        "function": {
                            "name": "update_task",
                            "arguments": json.dumps(
                                {
                                    "task_id": task["id"],
                                    "due_expression": "ближайший понедельник",
                                }
                            ),
                        },
                    }
                ],
            }

    fake = MoveTaskLLM()
    container.chat.llm = fake  # type: ignore[assignment]
    container.chat.clock = lambda: datetime(
        2026, 12, 2, 12, tzinfo=timezone(timedelta(hours=3))
    )
    response = await container.chat.reply(
        "Перенеси задачу по проверке домашней сети на ближайший понедельник, время пока не назначай"
    )

    assert fake.calls == 2
    assert fake.tool_names == [
        ["update_task", "search_tasks"],
        ["update_task", "search_tasks"],
    ]
    assert response.llm_calls == 2
    assert "deadline-parsing" in response.skills
    assert "project-classification" not in response.skills
    assert response.tool_events[-1].result["task"]["due_date"] == "2026-12-07"
    assert response.timings["model_load_ms"] == 1200
    assert response.timings["runtime_load_ms"] == 1100
    assert response.timings["inference_ms"] == 150
    assert response.timings["tools_ms"] >= 0
    assert "проверенных результатов" in response.trace[-1]["message"]


@pytest.mark.asyncio
async def test_inbox_is_idempotent(container: Container) -> None:
    await container.db.initialize()
    first, created = await container.inbox.enqueue("telegram", "42", "7", {"text": "hi"})
    second, created_again = await container.inbox.enqueue("telegram", "42", "7", {"text": "hi"})
    assert created is True
    assert created_again is False
    assert first["id"] == second["id"]
