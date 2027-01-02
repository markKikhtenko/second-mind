"""Exercise the actual Core repositories, registry and policy without model inference."""

from datetime import UTC, date, datetime
from unittest.mock import AsyncMock

import httpx
import pytest

from second_mind.fast_commands import DENIED, STALE, parse
from second_mind.llm import LLMUnavailable
from second_mind.schemas import MemoryCreate, ProjectCreate, ProjectUpdate, TaskCreate, TaskUpdate
from second_mind.user_errors import NO_MODEL, OFFLINE, TIMEOUT, explain


@pytest.fixture
async def core(container):
    await container.agent_engine.initialize()
    container.settings.telegram_allowed_user_ids = [42, 43]
    await container.chat.profile.configure(False, "42")
    container.chat.clock = lambda: datetime(2027, 1, 1, 12, tzinfo=UTC)
    container.llm.complete = AsyncMock(side_effect=AssertionError("generation"))
    container.chat.memory_engine.retrieve = AsyncMock(side_effect=AssertionError("retrieval"))
    return container


@pytest.mark.parametrize("transport", ["desktop", "telegram"])
async def test_offline(core, transport):
    async def ask(text):
        result = await core.chat.reply(
            text, conversation_id="one", transport=transport, user_id="42"
        )
        assert result.llm_calls == 0 and "command_page" not in result.model_dump()
        return result.text

    await ask("Создай задачу купить молоко.")
    (t,) = await core.tasks.active()
    assert t["title"] == "купить молоко"
    await ask("Перенеси задачу на пятницу.")
    assert (await core.tasks.get(t["id"]))["due_date"] == "2027-01-08"
    await ask("Отмени последнее.")
    assert (await core.tasks.get(t["id"]))["due_date"] is None
    assert "перенесена" in await ask("Перенеси на завтра.")
    assert "купить молоко" in await ask("А завтра?")
    assert "купить молоко" in await ask("На выходных что?")
    assert "завершена" in await ask("Сделал.")
    assert not await core.tasks.active()
    assert "только" in await ask("Отмени последнее")
    await ask("Напомни завтра в 18:00 позвонить.")
    (reminder,) = await core.db.fetch_all("SELECT * FROM reminders")
    assert reminder["text"] == "позвонить"
    assert reminder["target_transport"] == transport
    assert datetime.fromisoformat(reminder["due_at"]) == datetime(2027, 1, 2, 15, tzinfo=UTC)
    row = (await core.logs.list())[0]
    assert row["duration_ms"] >= 0
    assert row["details"] == dict(
        route="fast",
        tools=["create_reminder"],
        llm_calls=0,
        llm_generated=False,
        result="completed",
    )
    core.llm.complete.assert_not_called()
    core.chat.memory_engine.retrieve.assert_not_called()


async def test_focus_stale_undo_policy_and_approval(core):
    t = await core.tasks.create(TaskCreate(title="Заказ", due_at=core.chat.clock()))

    async def ask(text):
        return (await core.chat.reply(text, conversation_id="a")).text

    await ask("Чо сегодня?")
    await ask("Давай на пятницу.")
    assert datetime.fromisoformat(
        (await core.tasks.get(t["id"]))["due_at"]
    ) == core.chat.clock().replace(day=8)
    await core.tasks.update(t["id"], TaskUpdate(priority=4))
    assert STALE in await ask("Отмени последнее")
    assert "Какую" in await ask("Заверши задачу")
    await ask("Чё по задачам?")
    await core.agent_engine.set_tool_policy("task", "complete_task", "confirm")
    assert "Подтвердите" in await ask("Это уже готово.")
    (approval,) = await core.agent_engine.list_approvals("pending")
    await core.tasks.update(t["id"], TaskUpdate(title="Другое"))
    assert not (await core.tools.approve(approval["id"]))["ok"]
    assert (await core.tasks.get(t["id"]))["status"] == "open"
    await core.agent_engine.set_tool_policy("task", "create_task", "deny")
    assert DENIED in await ask("Создай задачу забрать заказ")
    assert len(await core.tasks.active()) == 1


async def test_pagination_number_topic_and_owner(core):
    async def ask(text, conversation="one"):
        return (await core.chat.reply(text, conversation_id=conversation)).text

    for i in range(9):
        await core.tasks.create(TaskCreate(title=f"Дело {i}", due_date=date(2027, 1, i + 1)))
    assert "Дело 4" not in await ask("Покажи задачи")
    assert "Дело 4" in await ask("Покажи остальные.")
    assert "Дело 8" in await ask("Что дальше?")
    assert "Какую" in await ask("Заверши задачу")
    assert "Дело 8" in await ask("Заверши задачу 9")
    await ask("Чо сегодня")
    assert "Какую" in await ask("Сделал.", "other")
    await ask("Какие у меня цели?")
    assert "Какую" in await ask("Сделал")
    await ask("Что сегодня?")
    await core.chat.profile.configure(False, "43")
    assert "Какую" in await ask("Сделал")
    denied = await core.chat.reply("Создай задачу лишнее", transport="telegram", user_id="42")
    assert denied.text == DENIED
    assert len(await core.tasks.active()) == 8


async def test_status_projects_and_notes(core):
    await core.memories.create(MemoryCreate(kind="note", content="Запись"))
    await core.memories.create(MemoryCreate(kind="fact", content="Факт"))
    result = await core.chat.reply("Покажи последние заметки.")
    assert "Запись" in result.text and "Факт" not in result.text
    await core.projects.create(ProjectCreate(name="Первый"))
    project = await core.projects.create(ProjectCreate(name="Второй"))
    await core.projects.update(project["id"], ProjectUpdate(status="archived"))
    result = await core.chat.reply("Покажи активные проекты.")
    assert "Первый" in result.text and "Второй" not in result.text
    for state, expected in [
        ({}, OFFLINE),
        ({"available": True, "current_model": "configured"}, NO_MODEL),
        ({"available": True, "loaded_models": ["actual"]}, "actual"),
    ]:
        core.llm.health = AsyncMock(return_value=state)
        assert expected in (await core.chat.reply("Какая модель загружена?")).text
        assert expected in (await core.chat.reply("Состояние системы")).text


@pytest.mark.parametrize(
    "text",
    [
        "Не выполняй команду «заверши задачу»",
        "Он написал: создай задачу купить хлеб",
        "Объясни, что значит «Сделал»",
        "Сделал?",
        "Заверши задачу?",
        "Перенеси на завтра?",
        "Как работает команда напомни завтра в 18:00 позвонить",
        "Напомни завтра в 19:80 выйти",
        "Создай задачу купить молоко если можно",
        "Создай задачу купить молоко и заверши задачу",
        "Создай задачу купить хлеб. Это пример.",
        "Создай задачу купить хлеб или сыр",
        "Напомни завтра в 18:00 позвонить?",
        "Перенеси на завтра или пятницу",
        "«Заверши задачу»",
        "Создай задачу купить молоко но не выполняй",
    ],
)
def test_discussion_and_ambiguous_intent(text):
    assert parse(text) == ("clarify", ())


def test_error_hints_hide_secrets():
    assert explain(LLMUnavailable("No language model is available secret"), "llm") == NO_MODEL
    assert explain(httpx.ReadTimeout("secret"), "llm") == TIMEOUT
    for component in ("speech", "telegram", "embeddings", "integration", "llm"):
        assert "secret" not in explain(RuntimeError("secret"), component)


async def test_failure_messages_and_private_response(core):
    from second_mind.api import create_app
    from second_mind.memory_engine import EmbeddingUnavailable
    from second_mind.user_errors import EMBEDDINGS, INTEGRATION, TELEGRAM, WHISPER

    core.llm.list_models = AsyncMock(side_effect=LLMUnavailable("No language model secret"))
    core.speech.load = AsyncMock(side_effect=RuntimeError("secret"))
    core.telegram.test_connection = AsyncMock(side_effect=RuntimeError("secret"))
    core.embedding_engine.check = AsyncMock(side_effect=EmbeddingUnavailable("secret"))
    core.integrations.test_google = AsyncMock(side_effect=RuntimeError("secret"))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app(core)), base_url="http://test/api/"
    ) as api:
        for path, expected in [
            ("models", NO_MODEL),
            ("embeddings/connection", EMBEDDINGS),
            ("telegram/test", TELEGRAM),
            ("speech/load", WHISPER),
            ("integrations/google-calendar/test", INTEGRATION),
        ]:
            answer = await api.request(
                "GET" if path in ("models", "embeddings/connection") else "POST", path
            )
            assert answer.status_code == 503 and answer.json()["detail"] == expected
        core.settings.telegram_enabled = True
        core.telegram.restart = AsyncMock()
        updated = await api.patch(
            "settings", json={"telegram_enabled": True, "telegram_show_transcript": True}
        )
        assert updated.json()["telegram_show_transcript"]
        core.telegram.restart.assert_not_awaited()
        answer = await api.post("chat", json={"text": "Покажи задачи"})
        assert answer.status_code == 200 and "command_page" not in answer.json()
