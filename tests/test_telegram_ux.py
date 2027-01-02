"""Exercise the Gateway with real SQLite, agents and tools. Only Telegram is simulated."""

import asyncio
from datetime import UTC, date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, Chat, Message, User, Voice

from second_mind import __version__
from second_mind.container import Container
from second_mind.fast_commands import COMMANDS, DENIED, QUICK, STALE, UUID, intent
from second_mind.schemas import ProjectCreate, TaskCreate, TaskUpdate

NOW = datetime(2027, 1, 1, 12, tzinfo=UTC)


def message(number, user=42, **args):
    return Message(
        message_id=number,
        date=NOW,
        chat=Chat(id=user, type="private"),
        from_user=User(id=user, is_bot=False, first_name="Owner"),
        **args,
    )


class Bot:
    def __init__(self, core):
        self.attach(core)
        self.sent = 0
        self.incoming = 0
        self.answer_callback_query = AsyncMock()
        self.send_chat_action = AsyncMock()
        self.messages = []

    def attach(self, core):
        self.core = core
        core.telegram.bot = self
        core.chat.clock = lambda: NOW

    async def send_message(self, chat_id, text, **kwargs):
        self.sent += 1
        self.mid = 1000 + self.sent
        self.record(text, kwargs)
        return message(self.mid)

    def record(self, text, kwargs):
        assert not UUID.search(text)
        self.text = text
        self.messages.append(text)
        keyboard = kwargs.get("reply_markup")
        self.buttons = {
            b.text: b.callback_data
            for row in (keyboard.inline_keyboard if keyboard else [])
            for b in row
        }
        assert all(len(k) == 22 and not UUID.search(k) for k in self.buttons.values())

    async def edit_message_text(self, text, chat_id, message_id, **kwargs):
        self.mid = message_id
        self.record(text, kwargs)
        return message(message_id)

    async def deliver(self):
        item = await self.core.telegram_outbox.claim_due()
        assert item
        await self.core.telegram._send_item(item)
        return self.text

    async def ask(self, text, **kwargs):
        self.incoming += 1
        await self.core.telegram._handle_message(message(self.incoming, text=text, **kwargs))
        return await self.deliver()

    def query(self, label, user=42, mid=None):
        data = next(v for k, v in self.buttons.items() if label in k)
        return CallbackQuery(
            id=data,
            from_user=message(1, user).from_user,
            message=message(mid or self.mid, user),
            chat_instance="chat",
            data=data,
        )

    async def press(self, label):
        await self.core.telegram._handle_callback(self.query(label))
        return await self.deliver()


@pytest.fixture
async def bot(container):
    await container.agent_engine.initialize()
    container.settings.telegram_allowed_user_ids = [42, 43]
    await container.chat.profile.configure(False, "42")
    return Bot(container)


async def test_menu_and_quick_replies_without_llm(bot, monkeypatch):
    core = bot.core
    monkeypatch.setattr(core.llm, "complete", AsyncMock(side_effect=AssertionError))
    monkeypatch.setattr(core.llm, "health", AsyncMock(side_effect=OSError))
    assert list(COMMANDS) == [
        "start",
        "help",
        "new",
        "today",
        "tomorrow",
        "week",
        "tasks",
        "goals",
        "projects",
        "briefing",
        "automations",
        "notifications",
        "status",
        "cancel",
    ]
    for name in COMMANDS:
        reply = await bot.ask("/" + name + "@mybot")
        assert reply and not any(
            x in reply for x in ("Не удалось", "Проверьте", "Неизвестная", "недоступно")
        ), reply
        if name == "status":
            assert __version__ in reply and "недоступен" in reply and "поручений" in reply
    for question in QUICK:
        assert "Не удалось" not in await bot.ask(question.capitalize() + "?")
    core.llm.complete.assert_not_called()
    assert intent("Какие планы? Сравни с прошлой неделей.") is None


async def test_dates_and_pagination(bot):
    c = bot.core
    project = await c.projects.create(ProjectCreate(name="Старт"))
    for i in range(1, 7):
        await c.tasks.create(
            TaskCreate(title=f"Дело {i}", due_date=date(2027, 1, i), project_id=project["id"])
        )
    t = await c.tasks.create(TaskCreate(title="Срочное", due_at=NOW.replace(hour=8)))
    assert "Дело 1" in await bot.ask("Что сегодня?") and "Дело 2" not in bot.text
    assert "Старт" in bot.text
    assert "Дело 2" in await bot.ask("/tomorrow")
    assert "Срочное" in await bot.ask("Что просрочено?")
    await bot.press("Подробнее")
    await bot.press("Перенести")
    assert datetime.fromisoformat((await c.tasks.get(t["id"]))["due_at"]) == NOW.replace(
        day=2, hour=8
    )
    await bot.ask("/week")
    assert "Дело 6" in await bot.press("Далее")
    await bot.press("Обновить")
    assert "Дело 1" in await bot.press("Назад")
    assert bot.sent == 4


async def test_replay_owner_forwarding_and_core_restart(bot):
    c = bot.core
    t = await c.tasks.create(TaskCreate(title="Оплатить"))
    await bot.ask("/tasks")
    await bot.press("Подробнее")
    action = bot.query("Выполнить")
    for bad in (
        bot.query("Выполнить", 43),
        bot.query("Выполнить", 111),
        bot.query("Выполнить", mid=999),
        action.model_copy(update={"message": message(bot.mid, via_bot=message(1).from_user)}),
    ):
        await c.telegram._handle_callback(bad)
        assert bot.answer_callback_query.await_args.kwargs["text"] == STALE
        assert not await c.telegram_outbox.claim_due()
    assert (await c.tasks.get(t["id"]))["status"] == "open"
    c = Container(c.settings, c.config_manager, c.secrets)
    await c.agent_engine.initialize()
    bot.attach(c)
    await asyncio.gather(
        c.telegram._handle_callback(action),
        c.telegram._handle_callback(action.model_copy(update={"id": "again"})),
    )
    await bot.deliver()
    assert (await c.tasks.get(t["id"]))["status"] == "completed"
    await c.telegram._handle_callback(action)
    assert not await c.telegram_outbox.claim_due()
    assert (
        len([r for r in await c.agent_engine.tool_history() if r["tool_name"] == "complete_task"])
        == 1
    )


@pytest.mark.parametrize("change", ["delete", "completed", "rename", "expired", "unbind", "new"])
async def test_stale_button(bot, change):
    c = bot.core
    t = await c.tasks.create(TaskCreate(title="Заказ"))
    await bot.ask("/tasks")
    await bot.press("Подробнее")
    if change == "delete":
        await c.tasks.delete(t["id"])
    elif change == "completed":
        await c.tasks.update(t["id"], TaskUpdate(status="completed"))
    elif change == "rename":
        await c.tasks.update(t["id"], TaskUpdate(title="Замена"))
    elif change == "expired":
        await c.db.execute("UPDATE telegram_outbox SET created_at='2001'")
    elif change == "unbind":
        await c.chat.profile.configure(False, "43")
    else:
        await c.telegram_outbox.new_conversation("42")
    await c.telegram._handle_callback(bot.query("Выполнить"))
    if change in {"delete", "completed", "rename"}:
        assert STALE in await bot.deliver()
    else:
        assert bot.answer_callback_query.await_args.kwargs["text"] == STALE
    assert not any(r["tool_name"] == "complete_task" for r in await c.agent_engine.tool_history())


async def test_policy_rechecked_on_confirmation(bot):
    c = bot.core
    t = await c.tasks.create(TaskCreate(title="Отправить заказ"))

    async def request():
        await c.agent_engine.set_tool_policy("task", "complete_task", "confirm")
        await bot.ask("/tasks")
        await bot.press("Подробнее")
        assert "Подтвердите" in await bot.press("Выполнить")
        assert (await c.tasks.get(t["id"]))["status"] == "open"

    await request()
    await bot.press("Отклонить")
    assert not await c.agent_engine.list_approvals("pending")
    await request()
    await c.agent_engine.set_tool_policy("task", "complete_task", "deny")
    await bot.press("Подтвердить")
    await request()
    await c.tasks.update(t["id"], TaskUpdate(title="Новый заказ"))
    assert STALE in await bot.press("Подтвердить")
    await request()
    await bot.press("Подтвердить")
    assert (await c.tasks.get(t["id"]))["status"] == "completed"
    await c.agent_engine.set_tool_policy("task", "get_tasks", "deny")
    assert DENIED in await bot.ask("/tasks")


async def test_goal_initiative_and_assignment(bot):
    c = bot.core
    t = await c.tasks.create(TaskCreate(title="Прототип", due_date=date(2020, 1, 1)))
    call = c.workspace.owner
    await call("create_goal", dict(title="Большая цель", status="active", task=[t["id"]]))
    assert "0 из 1" in await bot.ask("/goals")
    await bot.press("Подробнее")
    assert "Прототип" in await bot.press("Следующий шаг")
    assert "Прототип" in await bot.press("Связанные задачи")
    await bot.press("К цели")
    await call("scan_initiatives")
    await bot.ask("/briefing")
    await bot.press("Инициативы")
    await bot.press("Подробнее")
    await bot.press("Отложить")
    await bot.press("Подтвердить")
    assert not await call("list_initiatives")
    job = await call("start_assignment", dict(request="Подготовить отчёт"))
    for label, state in [
        ("Приостановить", "paused"),
        ("Продолжить", "ready"),
        ("Отменить", "cancelled"),
    ]:
        await bot.ask("Что у тебя в работе?")
        await bot.press("Подробнее")
        await bot.press("Статус")
        assert "не готов" in await bot.press("Посмотреть результат")
        await bot.press(label)
        await bot.press("Подтвердить")
        assert (await call("get_assignment_status", dict(id=job["id"])))["status"] == state


async def test_voice_preview_and_automation_confirmation(bot, monkeypatch):
    c = bot.core
    c.settings.telegram_enabled = True
    c.secrets.set("telegram_bot_token", "test-only")
    monkeypatch.setattr(c.telegram, "_download_attachment", AsyncMock())
    speech = AsyncMock(return_value={"text": "Что сегодня?"})
    monkeypatch.setattr(c.speech, "transcribe", speech)
    voice = Voice(file_id="file", file_unique_id="voice", duration=3)
    assert "Распознано" not in await bot.ask(None, voice=voice)
    c.settings.telegram_show_transcript = True
    speech.return_value = {"text": "Каждое утро в 9 присылай сводку"}
    assert "Распознано" in await bot.ask(None, voice=voice)
    assert "/confirm" not in bot.text
    await bot.press("Подтвердить")
    assert len(await c.automations.listing()) == 1


async def test_whisper_cached_on_concurrent_load(container, monkeypatch):
    model = Mock()
    monkeypatch.setattr("faster_whisper.WhisperModel", model)
    await asyncio.gather(container.speech.load(), container.speech.load())
    await container.speech.load()
    model.assert_called_once()


async def test_edit_deleted_and_retry_delivery_without_reexecution(bot, monkeypatch):
    c = bot.core
    task = await c.tasks.create(TaskCreate(title="Работа"))
    await bot.ask("/tasks")
    original = bot.edit_message_text
    monkeypatch.setattr(
        bot,
        "edit_message_text",
        AsyncMock(
            side_effect=TelegramBadRequest(
                method=SimpleNamespace(), message="message to edit not found"
            )
        ),
    )
    await bot.press("Подробнее")
    assert bot.sent == 2
    await c.telegram._handle_callback(bot.query("Выполнить"))
    monkeypatch.setattr(bot, "edit_message_text", AsyncMock(side_effect=OSError("offline")))
    item = await c.telegram_outbox.claim_due()
    with pytest.raises(OSError):
        await c.telegram._send_item(item)
    await c.telegram_outbox.failed(item["id"], "offline", next_attempt_at="2000")
    monkeypatch.setattr(bot, "edit_message_text", original)
    await bot.deliver()
    assert (await c.tasks.get(task["id"]))["status"] == "completed"
    assert (
        len([r for r in await c.agent_engine.tool_history() if r["tool_name"] == "complete_task"])
        == 1
    )


async def test_actual_registration_with_simulated_polling(bot, monkeypatch):
    core = bot.core
    core.secrets.set("telegram_bot_token", "test-only")
    bot.set_my_commands = AsyncMock()
    bot.session = SimpleNamespace(close=AsyncMock())
    monkeypatch.setattr(core.telegram, "_create_bot", lambda token: bot)
    monkeypatch.setattr("aiogram.Dispatcher.start_polling", AsyncMock())
    await core.telegram.start()
    try:
        await core.telegram.task
        assert {
            cmd.command: cmd.description for cmd in bot.set_my_commands.await_args.args[0]
        } == COMMANDS
        assert "callback_query" in core.telegram.dispatcher.resolve_used_update_types()
    finally:
        await core.telegram.stop()


async def test_one_live_progress_message(bot, monkeypatch):
    loop = asyncio.get_running_loop()
    tick = loop.time()
    progress = {"stage": "voice"}
    stages = iter(["processing", "search", "action", None])

    async def advance(_):
        nonlocal tick
        tick += 4
        if bot.sent:
            progress["stage"] = next(stages)
            if not progress["stage"]:
                bot.core.telegram.bot = None

    with monkeypatch.context() as m:
        m.setattr(loop, "time", lambda: tick)
        m.setattr(asyncio, "sleep", advance)
        await bot.core.telegram._typing(42, progress)
    assert bot.sent == 1
    assert bot.messages == [
        "Распознаю голос…",
        "Обрабатываю запрос…",
        "Ищу информацию…",
        "Выполняю действие…",
    ]


async def test_owner_required_again_before_outbox_delivery(bot):
    c = bot.core
    await c.telegram._handle_message(message(12, text="/tasks"))
    await c.chat.profile.configure(False, "43")
    with pytest.raises(PermissionError):
        await bot.deliver()
    assert bot.sent == 0


async def test_legacy_approval_is_bound_to_sender_and_conversation(bot):
    c = bot.core
    conversation = await c.telegram_outbox.conversation_id("42")

    async def approval(user, dialog):
        return await c.agent_engine.create_approval(
            run_id=None,
            conversation_id=dialog,
            transport="telegram",
            user_id=user,
            agent_id="task",
            tool_name="create_task",
            arguments={"title": "Один раз"},
        )

    for user, dialog in [("43", conversation), ("42", "other")]:
        row = await approval(user, dialog)
        await bot.ask("/confirm " + row["id"])
        assert (await c.agent_engine.get_approval(row["id"]))["status"] == "pending"
    row = await approval("42", conversation)
    assert "выполнено" in await bot.ask("/confirm " + row["id"])
    await bot.ask("/confirm " + row["id"])
    assert len(await c.tasks.list()) == 1


async def test_fast_text_and_inline_context(bot):
    c = bot.core
    await c.agent_engine.set_tool_policy("task", "create_task", "confirm")
    assert "Подтвердите" in await bot.ask("Создай задачу купить молоко")
    assert not await c.tasks.active()
    await bot.press("Подтвердить")
    await bot.ask("Покажи задачи")
    await bot.press("Подробнее")
    assert "перенесена" in await bot.ask("Давай на пятницу")
    assert "восстановлен" in await bot.ask("Отмени последнее")
    await bot.ask("/help")
    assert "Какую" in await bot.ask("Сделал")
    assert len(await c.tasks.active()) == 1
