import asyncio
import json
from datetime import date

import pytest
from fastapi.testclient import TestClient

from second_mind import workspace_plan
from second_mind.api import create_app
from second_mind.automation_rules import RuleError
from second_mind.config import MemorySecretStore
from second_mind.container import Container
from second_mind.schemas import MemoryCreate, ProjectCreate, TaskCreate, TaskUpdate
from second_mind.tools import ToolContext
from second_mind.workspace_models import Settings


async def bike(c):
    await c.agent_engine.initialize()
    p = await c.projects.create(ProjectCreate(name="Веломастерская"))
    tasks = [
        await c.tasks.create(TaskCreate(title=t, project_id=p["id"], due_date=date(2020, 1, 1)))
        for t in ("Рама", "Колёса", "Сборка")
    ]
    await c.tasks.update(tasks[0]["id"], TaskUpdate(status="completed"))
    g = await c.workspace.owner(
        "create_goal",
        dict(
            title="Собрать велосипед",
            task=[t["id"] for t in tasks],
            project_id=p["id"],
            constraints="До 30 000 ₽",
            status="active",
        ),
    )
    return g, p


async def test_goal_progress_project_and_initiative(container):
    g, p = await bike(container)
    call = container.workspace.owner
    assert g["progress"] == "1 из 3 задач" and g["next"] == "Колёса"
    plan = await call("create_execution_plan", dict(request="Проверить сборку", goal_id=g["id"]))
    assert plan["steps"][-1]["depends"] == [0]
    for title, done in (("Замеры", True), ("Заказ", False)):
        await call("save_milestone", dict(title=title, kind="stage", done=done, project_id=p["id"]))
    project = await call("get_project_overview", dict(id=p["id"]))
    assert project["stage"] == "Заказ" and len(project["kanban"]["completed"]) == 1
    items = await call("scan_initiatives")
    assert len(items) == 2 and all("Просрочено" in r["reason"] for r in items)
    await call("dismiss_initiative", dict(id=items[0]["id"]))
    assert [r["id"] for r in await call("scan_initiatives")] == [items[1]["id"]]
    with pytest.raises(RuleError):
        await call("update_goal", dict(id=g["id"], title="Ошибка", dependency=[g["id"]]))
    assert (await call("get_goal_progress", dict(id=g["id"])))["title"] == g["title"]
    assert (await call("get_workspace"))["projects"]


async def test_goal_rename_preserves_unset_fields_and_allows_explicit_clear(container):
    goal, project = await bike(container)
    rename = dict(id=goal["id"], title="Собрать шоссейный велосипед")
    updated = await container.workspace.owner("update_goal", rename)
    assert updated["title"] == rename["title"]
    assert updated["project_id"] == project["id"]
    for field in ("status", "constraints", "task", "original", "progress"):
        assert updated[field] == goal[field]
    cleared = await container.workspace.owner(
        "update_goal", dict(**rename, task=[], constraints="", project_id=None)
    )
    assert not cleared["task"] and not cleared["constraints"] and cleared["project_id"] is None


async def test_reflection_revocation(container):
    c = container
    await c.agent_engine.initialize()
    facts = []
    for i, text in enumerate(("Арктур версия: 2", "Арктур версия: 3", "Арктур на Python?")):
        msg = await c.conversations.add_message(str(i), "user", text, "desktop")
        facts.append(await c.memories.create(MemoryCreate(content=text, source_ref=msg["id"])))
    data = await c.workspace.owner("run_memory_consolidation")
    s = data["summaries"][0]
    assert len(json.loads(s["sources"])) == 3 and "расхождение" in s["body"]
    assert (await c.db.fetch_one("SELECT count(*) n FROM memories"))["n"] == 3
    await c.memories.delete(facts[0]["id"])
    assert await c.workspace.owner("get_consolidation_results") == []


async def test_research_restart_and_missing(container):
    c = container
    await c.agent_engine.initialize()
    docs = [
        await c.documents.create(
            filename=f"Рама{i}.txt",
            storage_path=str(i),
            media_type="text/plain",
            sha256=str(i),
            extracted_text=f"Вес: {i} кг",
        )
        for i in [3, 4]
    ]
    call = c.workspace.owner
    job = await call(
        "create_research",
        dict(request="Сравнить рамы", sources=["documents"], documents=[d["id"] for d in docs]),
    )
    ref = dict(id=job["id"])
    first = await call("advance_assignment", ref)
    assert first["status"] == "ready" and len(first["steps"][0]["result"]) == 2
    new = Container.for_data_dir(c.settings.data_dir, MemorySecretStore())
    await new.agent_engine.initialize()
    await new.automations.recover()
    call = new.workspace.owner
    result = await call("advance_assignment", ref)
    assert "расхождения" in result["result"] and "3 кг" in result["result"]
    assert result["steps"][0] == first["steps"][0]
    with pytest.raises(RuleError):
        await call("advance_assignment", ref)
    await c.documents.delete(docs[0]["id"])
    stale = await call("get_assignment_status", ref)
    assert stale["status"] == "stale" and all(not step["result"] for step in stale["steps"])
    job = await call("create_research", dict(request="Яхта", sources=["memory"]))
    ref = dict(id=job["id"])
    assert (await call("advance_assignment", ref))["status"] == "review"
    with pytest.raises(RuleError):
        await call("resume_assignment", ref)
    await call("review_step", {**ref, "action": "skip"})
    assert "Недостаточно данных" in (await call("advance_assignment", ref))["result"]


async def test_durable_review_and_permissions(container):
    c = container
    call = c.workspace.owner
    for extra in (
        dict(tool="send_telegram_message"),
        dict(sources=["shell"]),
        dict(background=True),
        dict(max_operations=1),
        dict(inputs="password=abc"),
    ):
        with pytest.raises(RuleError):
            await call("start_assignment", dict(request="Изучить", **extra))
    assert not await call("list_assignments")
    pending = await c.tools.execute(
        "create_goal", {"title": "Test"}, ToolContext(transport="mcp", agent_id="workspace")
    )
    assert pending["requires_confirmation"] and not await call("list_goals")
    assert (await c.tools.approve(pending["approval_id"]))["ok"]
    job = await call("start_assignment", dict(request="Изучить"))
    key = job["id"]
    await c.db.run(lambda conn: workspace_plan.claim(conn, key, False))
    await c.automations.recover()
    result = await call("get_assignment_status", dict(id=key))
    assert result["steps"][0]["status"] == "waiting_confirmation"
    with pytest.raises(RuleError):
        await call("review_step", dict(id=key, action="retry"))
    await call("review_step", dict(id=key, action="approve"))
    await call("pause_assignment", dict(id=key))
    await call("resume_assignment", dict(id=key))
    assert (await call("cancel_assignment", dict(id=key)))["status"] == "cancelled"


async def tick(c):
    await c.automations.tick()
    await asyncio.gather(*list(c.automations.running.values()))


async def test_opt_in_background_stop_and_restart(container):
    c = container
    g, _ = await bike(c)
    await tick(c)
    assert not await c.workspace.owner("list_initiatives")
    await c.workspace.configure(Settings(mode="executor", disabled=["initiatives"]))
    job = await c.workspace.owner(
        "start_assignment", dict(request="План", goal_id=g["id"], background=True)
    )
    await tick(c)
    ref = dict(id=job["id"])
    first = await c.workspace.owner("get_assignment_status", ref)
    assert first["steps"][0]["status"] == "completed"
    await c.workspace.owner("stop_background_activity")
    other = Container.for_data_dir(c.settings.data_dir, MemorySecretStore())
    await other.agent_engine.initialize()
    await other.automations.recover()
    await tick(other)
    assert await other.workspace.owner("get_assignment_status", ref) == first
    await other.workspace.configure(
        Settings(mode="executor", disabled=["initiatives"]), restart=True
    )
    await tick(other)
    assert (await other.workspace.owner("get_assignment_status", ref))["status"] == "completed"


async def test_telegram_and_decision(container):
    c = container
    await c.agent_engine.initialize()
    c.settings.telegram_allowed_user_ids = [42, 43]
    await c.chat.profile.configure(True, "42")
    args = dict(transport="telegram", user_id="42", conversation_id="owner")
    assert "Предложение" in (await c.chat.reply("Хочу когда-нибудь собрать велосипед", **args)).text
    assert "active" in (await c.chat.reply("Подтверди цель велосипед", **args)).text
    assert "велосипед" in (await c.chat.reply("Какие у меня сейчас цели?", **args)).text
    assert "остановлены" in (await c.chat.reply("Отключи фоновую активность", **args)).text
    denied = await c.tools.execute(
        "list_goals", {}, ToolContext(transport="telegram", user_id="43", agent_id="workspace")
    )
    assert not denied["ok"]
    data = dict(
        question="Какую раму выбрать?",
        weights={"вес": 2, "цена": 1},
        options=[
            dict(name="A", scores={"вес": 8, "цена": 5}),
            dict(name="B", scores={"вес": 4, "цена": 7}),
        ],
    )
    compare = await c.workspace.owner("compare_alternatives", data)
    assert compare["ranking"][0]["score"] == 7 and not compare["choice"]
    first = await c.workspace.owner(
        "record_decision", {**data, "choice": "B", "rationale": "Экономия"}
    )
    await c.workspace.owner("record_decision", {**data, "previous": first["id"]})
    assert len(await c.workspace.owner("get_decision_history")) == 2


async def test_threshold_and_interactive(container, monkeypatch):
    c = container
    await c.agent_engine.initialize()
    await c.workspace.configure(Settings(mode="observer", reflection="threshold", threshold=2))
    await c.memories.create(MemoryCreate(content="Арктур работает"))
    await tick(c)
    assert not await c.workspace.owner("get_consolidation_results")
    await c.memories.create(MemoryCreate(content="Арктур на Python"))
    entered = asyncio.Event()
    release = asyncio.Event()
    original = c.memory_engine.consolidate

    async def hold(*args, **kwargs):
        entered.set()
        await release.wait()
        return await original(*args, **kwargs)

    async def answer(messages, tools):
        return {"content": "Радуга"}

    monkeypatch.setattr(c.memory_engine, "consolidate", hold)
    monkeypatch.setattr(c.llm, "complete", answer)
    c.settings.embedding_model = None
    task = asyncio.create_task(tick(c))
    await asyncio.wait_for(entered.wait(), 4)
    result = await c.chat.reply("Объясни радугу")
    assert result.text == "Радуга" and not task.done()
    release.set()
    await task
    assert await c.workspace.owner("get_consolidation_results")


def test_rest(container):
    container.settings.embedding_auto_index = False
    with TestClient(create_app(container)) as api:
        assert api.get("/api/workspace").json()["background"]["settings"]["mode"] == "reactive"
        assert (
            api.post("/api/workspace/create_goal", json={"title": "Оборудование"}).status_code
            == 200
        )
        assert (
            api.post(
                "/api/workspace/start_assignment", json={"request": "Код", "tool": "shell"}
            ).status_code
            == 422
        )
        assert api.put("/api/workspace/settings", json={"mode": "unlimited"}).status_code == 422


async def test_real_disabled_source_and_durable_no_replay(container):
    from second_mind.automation_rules import Automation

    c = container
    await c.agent_engine.initialize()
    a = Automation(
        name="Контроль", source="http", endpoint="https://example.org", schedule="manual"
    )
    await c.db.execute(
        """INSERT INTO automations(id,config,fingerprint,status,created_at,updated_at)
        VALUES('web',?,'web','active','2026','2026')""",
        (a.model_dump_json(),),
    )
    call = c.workspace.owner
    j = await call("create_research", dict(request="Доступность", providers=["web"]))
    await c.db.execute("UPDATE automations SET status='paused' WHERE id='web'")
    res = await call("advance_assignment", dict(id=j["id"]))
    assert res["status"] == "review" and res["steps"][0]["error"]
    assert res["result"] is None
    await c.automations.recover()
    assert await call("get_assignment_status", dict(id=j["id"])) == res


async def test_telegram_document_selection_and_comparison(container):
    c = container
    await c.agent_engine.initialize()
    c.settings.telegram_allowed_user_ids = [42, 43]
    await c.chat.profile.configure(False, "42")
    for number in [3, 5]:
        await c.documents.create(
            filename=f"Рама{number}.txt",
            storage_path=str(number),
            media_type="text/plain",
            sha256=str(number),
            extracted_text=f"Вес: {number} кг",
        )

    async def ask(text, who="42"):
        return (await c.chat.reply(text, transport="telegram", user_id=who)).text

    assert "не привязан" in await ask("Какие у меня сейчас цели?", "43")
    assert "выдержки" in await ask("Подготовь исследование Сравнить рамы | документы")
    await ask("Продолжи исследование")
    final = await ask("Продолжи исследование")
    assert "минимум 3 кг" in final and "максимум 5 кг" in final
    await ask("Создай цель Велосипед")
    await ask("Создай цель Велосипед для поездок")
    assert "Уточните" in await ask("Приостанови цель вело")
    assert "Велосипед" in await ask("Приостанови цель велосипед")


async def test_migration_from_v9_restore_and_stop(container, tmp_path):
    import sqlite3
    from contextlib import closing

    from second_mind.db import MIGRATIONS

    c = container
    with closing(sqlite3.connect(c.db.path)) as conn:
        for i, script in MIGRATIONS[:9]:
            conn.executescript(script)
            conn.execute("INSERT INTO schema_migrations(version) VALUES(?)", (i,))
        conn.execute("INSERT INTO projects VALUES('p','Проект','Описание','active','2026','2026')")
        conn.execute("UPDATE profile_settings SET learning=1,telegram_id='123'")
        conn.execute(
            "INSERT INTO automation_settings VALUES(1,?)", (json.dumps({"enabled": False}),)
        )
        conn.commit()
    await c.agent_engine.initialize()
    data = await c.workspace.owner("get_workspace")
    assert data["projects"][0]["id"] == "p"
    assert not (await c.automations.options()).enabled
    assert data["background"]["settings"]["mode"] == "reactive"
    assert (await c.chat.profile.state())["telegram_id"] == "123"
    assert not await c.db.fetch_all("PRAGMA foreign_key_check")
    key = (await c.workspace.owner("create_goal", dict(title="Стенд", project_id="p")))["id"]
    await c.workspace.owner("stop_background_activity")
    path = await c.storage.create_backup()
    await c.workspace.owner("remove_workspace_item", dict(table="goals", id=key))
    await c.storage.restore(path, confirmed=True)
    data = await c.workspace.owner("get_workspace")
    assert data["goals"][0]["id"] == key and data["background"]["stopped"]


async def test_model_gate_queues_interactive_first(container):
    gate = container.model_lock
    order = []

    async def record(lock, name):
        async with lock:
            order.append(name)

    async with gate:
        bg = asyncio.create_task(record(gate.background(), "background"))
        await asyncio.sleep(0)
        direct = asyncio.create_task(record(gate, "owner"))
        await asyncio.sleep(0)
    await asyncio.gather(bg, direct)
    assert order == ["owner", "background"]


async def test_mcp_one_use_owner_read(container, monkeypatch):
    import time

    from second_mind import mcp_server

    c = container
    monkeypatch.setattr(mcp_server, "_container", c)
    await c.workspace.owner("create_goal", dict(title="Велосипед"))
    request = await mcp_server.execute("list_goals", {})
    key = request["approval_id"]
    monkeypatch.setitem(mcp_server._pending_reads, key, time.monotonic() + 300)
    assert not (await mcp_server.workspace_result(key))["ok"]
    assert (await c.tools.approve(key))["ok"]
    assert (await mcp_server.workspace_result(key))["result"][0]["title"] == "Велосипед"
    assert not (await mcp_server.workspace_result(key))["ok"]
    assert "Велосипед" not in str(await c.agent_engine.get_approval(key))


def test_desktop_workspace_to_sqlite(container, monkeypatch):
    from PySide6.QtWidgets import QApplication, QDialog, QLineEdit, QMessageBox

    from second_mind.desktop import ThemeManager
    from second_mind.workspace_ui import Form, WorkspacePage

    app = QApplication.instance() or QApplication([])
    theme = ThemeManager(app)
    with TestClient(create_app(container)) as api:

        class Client:
            def request(self, method, path, **kwargs):
                kwargs.pop("timeout", None)
                res = api.request(method, "/api" + path, **kwargs)
                res.raise_for_status()
                return res.json()

        page = WorkspacePage(Client(), theme)
        page.work = lambda operation, success, error=None: success(operation())
        page.refresh()

        def accept(dialog):
            if fields := dialog.findChildren(QLineEdit):
                for field in fields:
                    if not field.isReadOnly() and field.parent() == dialog.form.parentWidget():
                        field.setText("Проверка")
                        break
            return QDialog.DialogCode.Accepted

        monkeypatch.setattr(Form, "exec", accept)
        monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes)
        page.edit("goal", {})
        assert page.full["title"] == "Проверка"
        page.tabs.setCurrentIndex(2)
        page.edit("job", {})
        assert page.full["status"] == "ready"
        page.tabs.setCurrentIndex(7)
        page.edit("settings", page.data["background"]["settings"])
        assert page.data["background"]["settings"]["mode"] == "reactive"
        page.close()
        page.deleteLater()
    app.removeEventFilter(theme)
