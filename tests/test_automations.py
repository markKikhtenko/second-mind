import asyncio
import json
import sqlite3
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from second_mind.automation_catalog import preset
from second_mind.automation_rules import (
    Automation,
    Condition,
    Options,
    RuleError,
    compare,
    due_slots,
    evaluate,
    next_time,
    should_notify,
)
from second_mind.db import MIGRATIONS, Database
from second_mind.mcp_client import namespaced_tool_id
from second_mind.proactive import ProactiveEngine
from second_mind.research import endpoint, extract, parse_feed, resolve
from second_mind.schemas import TaskCreate
from second_mind.tools import ToolContext

NOW = datetime(2026, 12, 31, 10, tzinfo=UTC)


def config(**kwargs):
    return Automation.model_validate({"name": "Проверка", "timezone": "UTC", **kwargs})


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        ({"schedule": "daily"}, "2027-01-01T09:00"),
        ({"schedule": "weekly", "days": [6]}, "2027-01-03T09:00"),
        ({"schedule": "monthly", "day": 31}, "2027-01-31T09:00"),
        ({"schedule": "once", "at": "2027-01-02T10:00"}, "2027-01-02T10:00"),
        ({"schedule": "cron", "cron": "0 9 * * mon"}, "2027-01-04T09:00"),
        ({"schedule": "interval", "minutes": 45}, "2026-12-31T10:45"),
        ({"timezone": "Europe/Moscow"}, "2027-01-01T06:00"),
        ({"schedule": "weekdays"}, "2027-01-01T09:00"),
    ],
)
def test_calendar(data, expected):
    assert next_time(config(**data), NOW) == datetime.fromisoformat(expected).replace(tzinfo=UTC)


def test_dst_and_weekend():
    c = config(timezone="America/New_York", time="02:30")
    assert next_time(c, datetime(2026, 3, 8, tzinfo=UTC)) == datetime(2026, 3, 9, 6, 30, tzinfo=UTC)
    c.time = "01:30"
    first = next_time(c, datetime(2026, 11, 1, tzinfo=UTC))
    assert first.hour == 5 and next_time(c, first) == datetime(2026, 11, 2, 6, 30, tzinfo=UTC)
    assert next_time(config(schedule="weekdays"), NOW + timedelta(days=1)).weekday() == 0


def test_cron_skips_missing_local_time_but_keeps_real_hour():
    before = datetime(2026, 3, 8, tzinfo=UTC)
    missing = config(timezone="America/New_York", schedule="cron", cron="30 2 * * *")
    valid = config(timezone="America/New_York", schedule="cron", cron="30 3 * * *")
    assert next_time(missing, before) == datetime(2026, 3, 9, 6, 30, tzinfo=UTC)
    assert next_time(valid, before) == datetime(2026, 3, 8, 7, 30, tzinfo=UTC)


@pytest.mark.parametrize(("policy", "size"), [("once", 1), ("skip", 0), ("limited", 3)])
def test_missed(policy, size):
    slots, upcoming = due_slots(
        config(schedule="interval", minutes=10, missed=policy), NOW - timedelta(days=60), NOW
    )
    assert len(slots) == size and upcoming == NOW + timedelta(minutes=10)


@pytest.mark.parametrize(
    ("op", "value", "target", "prev"),
    [
        ("gt", 5, 4, None),
        ("lt", 22900, 25000, None),
        ("eq", "ok", "ok", None),
        ("ne", True, False, None),
        ("le", 1, 1, None),
        ("ge", 3, 2, None),
        ("contains", "Релиз", "ли", None),
        ("excludes", "Да", "Нет", None),
        ("changed", True, None, False),
        ("added", [1, 2], None, [1]),
        ("removed", [1], None, [1, 2]),
        ("approaching", (NOW + timedelta(hours=1)).isoformat(), 2, None),
    ],
)
def test_rules(op, value, target, prev):
    assert compare(Condition(op=op, target=target), {"value": value}, {"value": prev}, NOW)


def test_tri_state():
    c = config(conditions=[{"op": "lt", "target": 20}, {"op": "gt", "target": 2}])
    for v in (None, False, "1", "", float("nan")):
        with pytest.raises(RuleError):
            evaluate(c, {"value": v}, None, NOW)
    assert not evaluate(c, {"value": 1}, None, NOW)
    c.logic = "or"
    assert evaluate(c, {"value": 1}, None, NOW)
    with pytest.raises(ValidationError):
        config(action="create_task", autonomy=1)
    with pytest.raises(ValidationError):
        config(script="print(1)")


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        ("change", False),
        ("first", False),
        ("rising", False),
        ("again", False),
        ("delta", False),
        ("always", True),
        ("silent", False),
    ],
)
def test_baseline(mode, expected):
    c = config(mode=mode, baseline=True)
    data = {"value": 2}
    state = {
        "current": json.dumps(data),
        "ever_matched": True,
        "matched": True,
        "notified_at": None,
    }
    assert not should_notify(c, None, data, True, NOW)
    assert bool(should_notify(c, state, data, True, NOW)) == expected
    state["matched"] = False
    if mode in ("rising", "again"):
        assert should_notify(c, state, data, True, NOW)
    state["notified_at"] = NOW.isoformat()
    c.cooldown = 10
    assert not should_notify(c, state, {"value": 7}, True, NOW)


@pytest.fixture
async def engine(container, monkeypatch):
    await container.agent_engine.initialize()
    e = container.automations
    e.clock = lambda: NOW
    await e.configure(Options(cpu_limit=100, ram_limit=100))
    return e


async def run(e, aid):
    await e.control(aid, "run")
    await asyncio.gather(*list(e.running.values()))
    return (await e.history(aid))[0]


async def test_restart_once_and_manual(engine):
    e = engine
    r = await e.save(config(schedule="once", at=NOW + timedelta(hours=1)), confirmed=True)
    assert (await run(e, r["id"]))["status"] == "completed"
    assert (await e.get(r["id"]))["next_at"] == r["next_at"]
    other = ProactiveEngine(e.core)
    other.clock = lambda: NOW + timedelta(days=1)
    await other.recover()
    await asyncio.gather(other.tick(), other.tick())
    await asyncio.gather(*other.running.values())
    assert len(await other.history()) == 2
    assert (await other.get(r["id"]))["status"] == "completed"


async def test_lifecycle_and_events(engine):
    e = engine
    c = config(schedule="event", event="task_created")
    with pytest.raises(RuleError):
        await e.save(c)
    aid = (await e.save(c, confirmed=True))["id"]
    with pytest.raises(RuleError):
        await e.save(c, confirmed=True)
    await e.core.tasks.create(TaskCreate(title="Заказ"))
    await e.tick()
    await asyncio.gather(*e.running.values())
    assert (await e.history())[0]["trigger"] == "task_created"
    assert (await e.control(aid, "clone"))["status"] == "draft"
    await e.control(aid, "pause")
    assert (await e.control(aid, "resume"))["status"] == "active"
    await e.control(aid, "archive")
    await e.control(aid, "delete")
    assert not await e.history()


async def test_approval_and_telegram_update(engine):
    e = engine
    e.core.secrets.set("telegram_bot_token", "test-only")
    e.core.settings.telegram_allowed_user_ids = [42]
    e.core.settings.telegram_enabled = True

    async def chat(text, user="42"):
        return (
            await e.core.chat.reply(
                text, conversation_id="test", transport="telegram", user_id=user
            )
        ).text

    response = await chat("Каждый будний день в 9 утра присылай список задач")
    assert not await e.listing()
    confirm = "/confirm " + response.split("/confirm ")[1].split()[0]
    assert "другому" in await chat(confirm, "43")
    assert "выполнено" in await chat(confirm)
    assert "привязку" in await chat("/automations")
    await e.core.chat.profile.configure(False, "42")
    assert "Открытые задачи" in await chat("/automations")
    response = await chat("Измени время открытых задач на 8 утра")
    assert "выполнено" in await chat("/confirm " + response.split("/confirm ")[1].split()[0])
    c = (await e.listing())[0]["config"]
    assert c["time"] == "08:00" and c["schedule"] == "weekdays"


async def test_voice_gateway(engine, monkeypatch):
    core = engine.core
    core.secrets.set("telegram_bot_token", "test-only")
    core.settings.telegram_allowed_user_ids = [42]
    core.settings.telegram_enabled = True
    item, _ = await core.inbox.enqueue(
        "telegram", "42:1", "42", {"chat_id": 42, "voice_file_id": "voice"}
    )
    monkeypatch.setattr(core.telegram, "_download_attachment", AsyncMock())
    monkeypatch.setattr(
        core.speech,
        "transcribe",
        AsyncMock(return_value={"text": "Каждое утро в 9 присылай сводку"}),
    )
    await core.telegram._process_incoming(item)
    approval = (await core.agent_engine.list_approvals("pending"))[0]
    assert approval["tool_name"] == "create_automation"
    assert (await core.tools.approve(approval["id"]))["ok"]
    assert (await engine.listing())[0]["config"]["source"] == "morning"


async def test_outbox_quiet_rate_and_restart(engine):
    e = engine
    e.core.secrets.set("telegram_bot_token", "test-only")
    e.core.settings.telegram_allowed_user_ids = [42]
    e.core.settings.telegram_enabled = True
    opts = Options(
        timezone="UTC",
        quiet_start="09:00",
        quiet_end="11:00",
        hourly=1,
        cpu_limit=100,
        ram_limit=100,
    )
    await e.configure(opts)
    for title in ("Один", "Один", "Два"):
        if title == "Два" or not await e.listing():
            aid = (
                await e.save(
                    config(instruction=title, channels=["telegram"], recipient="42"), confirmed=True
                )
            )["id"]
        await run(e, aid)
    assert not await e.notifications.recent()
    new = ProactiveEngine(e.core)
    later = NOW + timedelta(hours=1)
    await new.notifications.dispatch(later, opts)
    await new.notifications.dispatch(later, opts)
    rows = await e.db.fetch_all("SELECT * FROM telegram_outbox")
    assert len(rows) == 1
    await e.core.telegram_outbox.failed(rows[0]["id"], "retry", next_attempt_at="2000")
    assert (await e.core.telegram_outbox.claim_due())["attempts"] == 1
    await e.core.telegram_outbox.recover_interrupted()
    assert (await e.core.telegram_outbox.get(rows[0]["id"]))["status"] == "failed"
    await new.notifications.dispatch(later + timedelta(hours=2), opts)
    assert len(await e.db.fetch_all("SELECT * FROM telegram_outbox")) == 2


async def test_error_no_false_notification(engine, monkeypatch):
    e = engine
    aid = (await e.save(config(source="disk", retries=0), confirmed=True))["id"]
    first = await run(e, aid)
    assert first["calls"] == 0 and "ГиБ" in first["result"]
    monkeypatch.setattr(e.sources, "read", AsyncMock(side_effect=RuntimeError("secret")))
    failure = await run(e, aid)
    assert failure["status"] == "failed" and "secret" not in str(failure)
    assert len(await e.notifications.recent()) == 1
    assert (await e.db.fetch_one("SELECT current FROM automation_state"))["current"]


async def test_cancel_timeout_recovery(engine, monkeypatch):
    e = engine
    aid = (await e.save(config(timeout=1), confirmed=True))["id"]
    started = asyncio.Event()

    async def wait(*args):
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(e.sources, "read", wait)
    await e.control(aid, "run")
    await asyncio.wait_for(started.wait(), 3)
    with pytest.raises(RuleError):
        await e.control(aid, "run")
    await e.control(aid, "cancel")
    assert (await e.history())[0]["status"] == "cancelled"
    assert "время" in (await run(e, aid))["result"]
    await e.db.execute("UPDATE automation_runs SET status='running' WHERE status='failed'")
    await e.recover()
    assert (await e.get(aid))["status"] == "attention"
    assert (await e.history())[0]["status"] == "interrupted"


async def test_briefings_and_suggestions(engine):
    e = engine
    core = e.core
    await core.tasks.create(TaskCreate(title="Договор", due_at=NOW - timedelta(days=1)))
    await core.tasks.create(TaskCreate(title="Встреча", due_at=NOW + timedelta(hours=2)))
    await core.tasks.create(TaskCreate(title="Переговоры", due_at=NOW + timedelta(days=1)))
    before = await core.tasks.list()
    await e.configure(Options(suggestions=True, cpu_limit=100))
    for key, expected in [
        ("morning", "Договор"),
        ("evening", "Завтра"),
        ("deadlines", "Встреча"),
        ("suggestions", "Предложение"),
    ]:
        r = await e.save(Automation(**preset(key)), confirmed=True)
        assert expected in (await run(e, r["id"]))["result"]
    assert before == await core.tasks.list()


async def test_background_budget_and_isolation(engine, monkeypatch):
    e = engine
    model = AsyncMock(return_value={"content": "Проверено", "_usage": {"total_tokens": 12}})
    monkeypatch.setattr(e.core.llm, "complete", model)
    aid = (await e.save(config(action="agent", skills=["daily-briefing"]), confirmed=True))["id"]
    r = await run(e, aid)
    assert r["tokens"] == 12 and r["calls"] == 1 and r["result"] == "Проверено"
    assert not await e.db.fetch_one("SELECT * FROM messages")
    assert model.call_args.args[1] == []
    await e.configure(Options(llm_hourly=1, cpu_limit=100))
    assert "лимит" in (await run(e, aid))["result"]


async def test_interactive_priority(container):
    lock = container.model_lock
    order = []

    async def request(background):
        async with lock.background() if background else lock:
            order.append(background)

    async with lock:
        a = asyncio.create_task(request(True))
        await asyncio.sleep(0)
        b = asyncio.create_task(request(False))
        await asyncio.sleep(0)
    await asyncio.gather(a, b)
    assert order == [False, True]


async def test_mcp_background(engine):
    e = engine
    integrations = e.core.integrations
    await integrations.initialize()
    mcp = integrations.mcp
    server = await mcp.add_server(
        {
            "name": "automation-test",
            "transport": "stdio",
            "command": sys.executable,
            "args": [str(Path(__file__).parent / "fixtures" / "mcp_echo_server.py")],
            "executable_approved": True,
        }
    )
    await mcp.set_enabled(server["id"], True)
    try:
        tool = namespaced_tool_id(server["id"], "echo")
        await integrations.set_tool_enabled(tool, True)
        c = config(source="mcp", tool=tool, field="echo", arguments={"text": "Привет"})
        with pytest.raises(RuleError):
            await e.save(c, confirmed=True)
        await integrations.assign_tool(tool, "automation", True)
        aid = (await e.save(c, confirmed=True))["id"]
        assert (await run(e, aid))["result"] == "Привет"
        await integrations.set_tool_enabled(tool, False)
        with pytest.raises(RuleError):
            await e.control(aid, "run")
    finally:
        await mcp.set_enabled(server["id"], False)


async def test_restricted_sources():
    c = config(source="price", field="price", identity={"sku": "abc", "currency": "RUB"})
    obj = {"sku": "abc", "currency": "RUB", "price": 22900}
    assert extract(c, obj)["value"] == 22900
    for changes in ({"sku": "def"}, {"price": None}, {"price": True}, {"currency": "EUR"}):
        with pytest.raises(RuleError):
            extract(c, obj | changes)
    for url in ("http://127.0.0.1", "http://[::1]", "http://169.254.169.254", "http://192.168.0.1"):
        with pytest.raises(RuleError):
            await resolve(endpoint(config(source="json", endpoint=url)), False)
    assert parse_feed(b"<rss><channel><item><title>A</title></item></channel></rss>") == ["A"]


async def test_release_and_price_changes(engine, monkeypatch):
    e = engine

    async def fake_dns(*args):
        return None

    monkeypatch.setattr("second_mind.proactive.resolve", fake_dns)
    for source, values in (("github", ["v1", "v1", "v2"]), ("price", [32000, 22900, 22900])):
        c = Automation(
            **(
                preset(source)
                | (
                    {
                        "endpoint": "https://example.org/item",
                        "identity": {"sku": "1", "currency": "RUB"},
                    }
                    if source == "price"
                    else {}
                )
            )
        )
        data = (
            [extract(c, {"price": v, **c.identity}) for v in values]
            if source == "price"
            else values
        )
        monkeypatch.setattr(e.sources, "remote", AsyncMock(side_effect=[data[0], *data]))
        aid = (await e.save(c, confirmed=True))["id"]
        for _ in values:
            await run(e, aid)
        assert (
            len(await e.db.fetch_all("SELECT * FROM notifications WHERE automation_id=?", (aid,)))
            == 1
        )


async def test_upgrade_v6(tmp_path):
    path = tmp_path / "v6.db"
    db = sqlite3.connect(path)
    for version, sql in MIGRATIONS[:6]:
        db.executescript(sql)
        db.execute("INSERT INTO schema_migrations(version) VALUES(?)", (version,))
    db.execute(
        "INSERT INTO tasks(id,title,created_at,updated_at) VALUES('keep','Сохранить','2026','2026')"
    )
    db.commit()
    db.close()
    store = Database(path)
    await store.initialize()
    await store.initialize()
    assert (await store.fetch_one("SELECT title FROM tasks"))["title"] == "Сохранить"
    assert not await store.fetch_all("PRAGMA foreign_key_check")
    assert not await store.fetch_all("SELECT * FROM automations")


async def test_reject_recursive_writes(engine):
    c = config(action="create_task", autonomy=3, instruction="Проверить")
    aid = (await engine.save(c, confirmed=True))["id"]
    await run(engine, aid)
    assert len(await engine.core.tasks.list()) == 1
    result = await engine.core.tools.execute(
        "create_automation",
        {"config": c.model_dump(mode="json")},
        ToolContext(transport="automation", agent_id="automation"),
    )
    assert not result["ok"]


async def test_memory_scope_and_no_replay_after_backup(engine, monkeypatch):
    from second_mind.schemas import MemoryCreate

    e = engine
    e.core.save_settings()
    await e.core.memories.create(MemoryCreate(content="Атлас согласован"))
    await e.core.memories.create(MemoryCreate(content="Посторонняя запись"))
    model = AsyncMock(return_value={"content": "Проверено"})
    monkeypatch.setattr(e.core.llm, "complete", model)
    aid = (await e.save(config(action="agent", memory_query="Атлас"), confirmed=True))["id"]
    await run(e, aid)
    prompt = model.call_args.args[0][-1]["content"]
    assert "Атлас согласован" in prompt and "Посторонняя" not in prompt
    archive = await e.core.storage.create_backup()
    await e.control(aid, "delete")
    await e.core.storage.restore(archive, confirmed=True)
    assert (await e.get(aid))["successes"] == 1
    assert len(await e.history(aid)) == 1


async def test_service_no_console(monkeypatch, container):
    from second_mind import server

    monkeypatch.setattr(server, "Container", lambda: container)
    monkeypatch.setattr(server.uvicorn.Server, "serve", AsyncMock())
    with monkeypatch.context() as patch:
        patch.setattr(sys, "stdout", None)
        patch.setattr(sys, "stderr", None)
        await server.serve()
    server.uvicorn.Server.serve.assert_awaited_once()


async def test_event_loop_guard_and_due(engine):
    e = engine
    await e.save(config(schedule="event", event="task_due"), confirmed=True)
    await e.save(config(schedule="event", event="automation_done"), confirmed=True)
    await e.core.tasks.create(TaskCreate(title="Срок", due_at=NOW + timedelta(hours=1)))
    for _ in range(4):
        await e.tick()
        await asyncio.gather(*e.running.values())
    assert sorted(x["trigger"] for x in await e.history()) == ["automation_done", "task_due"]


async def test_model_proposal_needs_human_approval(engine, monkeypatch):
    llm = AsyncMock(
        return_value={
            "tool_calls": [
                {
                    "function": {
                        "name": "propose",
                        "arguments": json.dumps(
                            {"name": "Пульс", "source": "cpu", "time": "17:00"}
                        ),
                    }
                }
            ]
        }
    )
    monkeypatch.setattr(engine.core.llm, "complete", llm)
    draft = await engine.core.chat.automation_commands.parse(
        "Показывай нагрузку к концу рабочего дня"
    )
    assert draft.source == "cpu" and draft.time == "17:00"
    assert not await engine.listing()
