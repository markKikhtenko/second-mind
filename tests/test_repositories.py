from __future__ import annotations

from datetime import UTC, date, datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from second_mind.container import Container
from second_mind.schemas import (
    MemoryCreate,
    MemoryUpdate,
    ProjectCreate,
    ReminderCreate,
    TaskCreate,
    TaskUpdate,
)


def test_task_exact_time_requires_timezone_and_cannot_mix_with_date() -> None:
    with pytest.raises(ValidationError, match="timezone offset"):
        TaskCreate(title="Неверный срок", due_at=datetime(2030, 1, 2, 9))
    with pytest.raises(ValidationError, match="either due_at or due_date"):
        TaskCreate(
            title="Два срока",
            due_at=datetime(2030, 1, 2, 9, tzinfo=UTC),
            due_date=date(2030, 1, 2),
        )


@pytest.mark.asyncio
async def test_task_lifecycle(container: Container) -> None:
    await container.db.initialize()
    task = await container.tasks.create(TaskCreate(title="Prepare release", priority=2))
    assert task["status"] == "open"

    updated = await container.tasks.update(task["id"], TaskUpdate(status="completed"))
    assert updated is not None
    assert updated["status"] == "completed"
    assert len(await container.tasks.list("completed")) == 1


@pytest.mark.asyncio
async def test_task_search_matches_title_and_description_without_internal_id(
    container: Container,
) -> None:
    await container.db.initialize()
    target = await container.tasks.create(
        TaskCreate(
            title="Проверить домашнюю сеть",
            description="Проверка роутера после обновления прошивки",
        )
    )
    await container.tasks.create(TaskCreate(title="Купить продукты"))
    completed = await container.tasks.create(TaskCreate(title="Старая проверка сети"))
    await container.tasks.update(completed["id"], TaskUpdate(status="completed"))

    found = await container.tasks.search("проверке домашней сети")

    assert [item["id"] for item in found] == [target["id"]]
    assert await container.tasks.search("прошивки роутера")
    assert completed["id"] not in {item["id"] for item in found}
    assert completed["id"] in {
        item["id"]
        for item in await container.tasks.search("старая сеть", include_completed=True)
    }


@pytest.mark.asyncio
async def test_task_date_without_time_is_distinct_from_exact_utc_deadline(
    container: Container,
) -> None:
    await container.db.initialize()
    date_only = await container.tasks.create(
        TaskCreate(title="Без времени", due_date=date(2030, 1, 2))
    )
    exact = await container.tasks.create(
        TaskCreate(
            title="С точным временем",
            due_at=datetime(2030, 1, 2, 12, 30, tzinfo=timezone(timedelta(hours=3))),
        )
    )

    assert date_only["due_date"] == "2030-01-02"
    assert date_only["due_at"] is None
    assert exact["due_date"] is None
    assert exact["due_at"] == "2030-01-02T09:30:00+00:00"

    moved = await container.tasks.update(
        exact["id"], TaskUpdate(due_date=date(2030, 1, 7))
    )
    assert moved and moved["due_date"] == "2030-01-07"
    assert moved["due_at"] is None


@pytest.mark.asyncio
async def test_memory_deduplicates_and_searches(container: Container) -> None:
    await container.db.initialize()
    first = await container.memories.create(
        MemoryCreate(content="User prefers dark mode", source="test")
    )
    duplicate = await container.memories.create(
        MemoryCreate(content="  user PREFERS   dark mode ", source="test-2")
    )
    assert first["id"] == duplicate["id"]

    found = await container.memories.search("dark mode")
    assert [item["id"] for item in found] == [first["id"]]
    changed = await container.memories.update(
        first["id"], MemoryUpdate(content="User prefers the light theme")
    )
    assert changed is not None
    assert "light" in changed["content"]


@pytest.mark.asyncio
async def test_memory_deduplicates_rephrasing_but_keeps_contradiction(
    container: Container,
) -> None:
    await container.db.initialize()
    original = await container.memories.create(
        MemoryCreate(
            content="Я предпочитаю тёмную тему",
            kind="preference",
            source="desktop",
        )
    )
    paraphrase = await container.memories.create(
        MemoryCreate(
            content="Мне нравится темная тема",
            kind="preference",
            source="desktop",
        )
    )
    contradiction = await container.memories.create(
        MemoryCreate(
            content="Мне нравится светлая тема",
            kind="preference",
            source="desktop",
        )
    )

    assert paraphrase["id"] == original["id"]
    assert contradiction["id"] != original["id"]


@pytest.mark.asyncio
async def test_projects_are_real_persistent_records(container: Container) -> None:
    await container.db.initialize()
    project = await container.projects.create(ProjectCreate(name="Second Mind"))
    assert project["name"] == "Second Mind"
    assert (await container.projects.list())[0]["id"] == project["id"]


@pytest.mark.asyncio
async def test_reminder_is_normalized_to_utc(container: Container) -> None:
    await container.db.initialize()
    reminder = await container.reminders.create(
        ReminderCreate(text="Review", due_at=datetime(2030, 1, 1, 10, tzinfo=UTC))
    )
    assert reminder["due_at"].endswith("+00:00")
