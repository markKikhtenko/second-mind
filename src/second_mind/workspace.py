"""Workspace facade. ProactiveEngine owns all timers, workers and delivery."""

import asyncio
import sqlite3
from datetime import timedelta

from . import reflection
from . import workspace_models as m
from . import workspace_plan as plans
from . import workspace_records as rec
from .automation_rules import RuleError, zone
from .tools import ToolContext
from .workspace_records import dump, now, one, rows, safe


def state(c):
    data = one(c, "SELECT * FROM autonomy_settings")
    data["settings"] = m.Settings.model_validate_json(data["settings"]).model_dump()
    return data


def assignments(c, q=""):
    return rows(
        c,
        """SELECT id,request,status,kind,background,project_id,updated_at,
    (SELECT count(*) FROM execution_steps WHERE assignment_id=a.id AND status='completed') AS done,
    (SELECT count(*) FROM execution_steps WHERE assignment_id=a.id) AS total,
    (SELECT result FROM execution_steps WHERE assignment_id=a.id ORDER BY position DESC LIMIT 1) AS output
    FROM assignments a WHERE instr(unicode_fold(request),unicode_fold(?))>0 ORDER BY updated_at DESC LIMIT 100""",
        q,
    )


def summary(c, sections=None, brief=True):
    queries = {
        "goals": (
            "Цель",
            "SELECT title AS name,id FROM goals WHERE status='active' ORDER BY updated_at DESC",
        ),
        "projects": (
            "Проект",
            "SELECT name FROM projects WHERE status='active' ORDER BY updated_at DESC",
        ),
        "milestones": (
            "Контроль",
            "SELECT title||coalesce(' · '||due,'') AS name FROM project_milestones WHERE done=0 ORDER BY coalesce(due,'9999')",
        ),
        "assignments": (
            "Поручение",
            "SELECT request||' · '||status AS name FROM assignments WHERE status IN ('review','ready','running','limited') ORDER BY updated_at DESC",
        ),
        "decisions": (
            "Ожидает решения",
            "SELECT question AS name FROM decisions d WHERE json_extract(data,'$.choice')='' AND NOT EXISTS(SELECT 1 FROM decisions WHERE previous=d.id)",
        ),
        "research": (
            "Отчёт",
            "SELECT request AS name FROM assignments WHERE kind='research' AND status='completed' ORDER BY updated_at DESC",
        ),
        "reflection": (
            "Сводка",
            "SELECT topic AS name FROM derived_summaries ORDER BY updated_at DESC",
        ),
        "initiatives": ("Предложение", None),
    }
    output = []
    if c.execute(
        "SELECT 1 FROM profile_entries WHERE status='confirmed' AND (instr(unicode_fold(value),'кратк') OR instr(unicode_fold(value),'короче')) LIMIT 1"
    ).fetchone():
        brief = True
    limit = 1 if brief else 3
    for kind, (label, sql) in queries.items():
        if sections is not None and kind not in sections:
            continue
        found = (
            rows(c, sql + " LIMIT ?", limit)
            if sql
            else [{"name": r["reason"]} for r in reflection.active(c)[:limit]]
        )
        for r in found:
            line = label + " · " + safe(r["name"])[:95]
            if kind == "goals":
                g = rec.goal(c, r["id"], False)
                line += f" · {g['progress']} → {safe(g['next'])[:90]}" + (
                    " · " + g["due"] if g["due"] else ""
                )
            output.append(line)
    return "\n".join(output)


def overview(c):
    result = {
        "goals": rec.goals(c),
        "projects": rows(c, "SELECT * FROM projects ORDER BY updated_at DESC LIMIT 100"),
        "assignments": assignments(c),
        "decisions": rec.decisions(c),
        "initiatives": reflection.active(c),
        "summaries": rows(c, "SELECT * FROM derived_summaries ORDER BY updated_at DESC LIMIT 100"),
        "background": state(c),
        "briefing": summary(c, brief=state(c)["settings"]["brief"]),
    }
    if "briefing" in result["background"]["settings"]["disabled"]:
        result["briefing"] = ""
    result["feedback"] = rows(
        c, "SELECT * FROM initiatives WHERE status!='new' ORDER BY created_at DESC LIMIT 100"
    )
    result["selectors"] = {
        kind: rows(
            c, f"SELECT id,substr({label},1,120) AS name FROM {table} ORDER BY rowid DESC LIMIT 300"
        )
        for kind, (table, label) in rec.LINKS.items()
    }
    result["selectors"]["providers"] = rows(
        c,
        """SELECT id,json_extract(config,'$.name') AS name FROM automations
        WHERE status='active' AND json_extract(config,'$.action')='report' AND json_extract(config,'$.source') IN ('github','rss','http','json','price','mcp')""",
    )
    return result


def features(name):
    for word, feature in [
        ("goal", "goals"),
        ("project", "projects"),
        ("milestone", "projects"),
        ("assignment", "assignments"),
        ("initiative", "initiatives"),
        ("summary", "reflection"),
        ("consolidation", "reflection"),
        ("research", "research"),
        ("decision", "decisions"),
        ("alternatives", "decisions"),
        ("briefing", "briefing"),
        ("plan", "planning"),
    ]:
        if word in name:
            yield feature
    if name in ("start_assignment", "create_research", "recheck_research", "revise_assignment"):
        yield from ("planning", "assignments")


class Workspace:
    def __init__(self, core):
        self.core = core
        self.db = core.db
        self.lock = asyncio.Lock()
        self.engine = core.automations
        self.engine.workspace = self
        core.chat.workspace = self
        core.tools.workspace_names = set(m.READ) | set(m.WRITE)
        for name, schema in (m.READ | m.WRITE).items():

            async def handle(args, ctx, op=name):
                if ctx.transport == "telegram" and not core.chat.profile.authorized(
                    await core.chat.profile.state(), "telegram", ctx.user_id
                ):
                    raise RuleError("Telegram не привязан к профилю владельца")
                if op=="get_workspace" and not ctx.owner_action:
                    raise RuleError("Откройте рабочее пространство в Desktop")
                if not ctx.owner_action and ctx.agent_id:
                    agent = await core.agent_engine.get_agent(ctx.agent_id)
                    if agent["memory_policy"] == "none" and op in (
                        "get_workspace",
                        "get_consolidation_results",
                        "get_project_overview",
                        "get_goal_progress",
                        "run_memory_consolidation",
                        "advance_assignment",
                        "get_assignment_results",
                        "get_assignment_status",
                        "get_research_results",
                        "list_assignments",
                        "list_goals",
                        "search_goals",
                    ):
                        raise RuleError("Нет доступа к памяти")
                if op in m.WRITE and not ctx.confirmed_action_id and not ctx.owner_action:
                    raise RuleError("Нужно подтверждение владельца")
                return {"ok": True, "result": await self.invoke(op, args, expected_version=ctx.expected_version)}

            core.tools._add(
                name, name.replace("_", " "), schema, handle, "write" if name in m.WRITE else "read"
            )

    async def owner(self, name, payload=None):
        if name not in self.core.tools.workspace_names:
            raise RuleError("Неизвестная операция")
        if name == "stop_background_activity":
            m.Input.model_validate(payload or {})
            return await self.halt()
        await self.core.agent_engine.initialize()
        result = await self.core.tools.execute(
            name,
            payload or {},
            ToolContext(transport="desktop", agent_id="workspace", owner_action=True),
        )
        if not result.get("ok"):
            if result.get("requires_confirmation"):
                raise RuleError("Требуется подтверждение в разделе инструментов")
            raise RuleError(result.get("error", "Проверьте параметры"))
        return result["result"]

    async def configure(self, settings, *, restart=False):
        async with self.engine.lock:
            await self.db.execute(
                """UPDATE autonomy_settings SET settings=?, stopped=CASE WHEN ? THEN 0 ELSE stopped END,last_error=''""",
                (settings.model_dump_json(), restart),
            )
            worker = self.engine.running.get("workspace")
            if worker:
                worker.cancel()
                await asyncio.gather(worker, return_exceptions=True)
        return await self.db.run(state)

    async def halt(self):
        await self.db.execute("UPDATE autonomy_settings SET stopped=1")
        await self.engine.cancel_all()
        await self.db.run(plans.recover)
        return await self.db.run(state)

    def notice(self, c, body, key):
        config = state(c)
        if config["stopped"]:
            return
        owner = one(c, "SELECT telegram_id FROM profile_settings")["telegram_id"]
        channels = ["center", "desktop"]
        if (
            config["settings"]["telegram"]
            and owner
            and owner in map(str, self.core.settings.telegram_allowed_user_ids)
        ):
            channels.append("telegram")
        c.execute(
            """INSERT OR IGNORE INTO notifications(id,category,importance,body,created_at,channels,recipient)
        VALUES(?,'workspace',2,?,?,?,?)""",
            ("workspace:" + key + ":" + body, body, now(), dump(channels), owner or ""),
        )

    async def permit(self, job):
        st = await self.db.run(state)
        settings = st["settings"]
        if (
            st["stopped"]
            or settings["mode"] != "executor"
            or not job["background"]
            or not (await self.engine.options()).enabled
        ):
            raise RuleError("Фоновое исполнение не разрешено")
        if job["kind"] == "research" and "research" in settings["disabled"]:
            raise RuleError("Исследования отключены")
        await self.auto_policy("advance_assignment")

    async def auto_policy(self, name):
        policy = self.core.agent_engine
        if (
            not await policy.agent_allows_tool("workspace", name)
            or await policy.tool_policy("workspace", name, "write") != "auto"
            or await policy.agent_requires_confirmation("workspace", "write")
        ):
            raise RuleError("Политика агента запрещает автоматический запуск")
        agent = await policy.get_agent("workspace")
        if agent["memory_policy"] == "none" or set(features(name)) & set(
            (await self.db.run(state))["settings"]["disabled"]
        ):
            raise RuleError("Механизм отключён")

    async def schedule(self):
        if (
            "workspace" in self.engine.running
            or len(self.engine.running) >= 6
            or self.lock.locked()
        ):
            return
        st = await self.db.run(state)
        opts = st["settings"]
        if st["stopped"] or st["last_error"] or opts["mode"] == "reactive":
            return
        disabled = opts["disabled"]
        due = (self.engine.clock() - timedelta(minutes=opts["minutes"])).isoformat()
        op = key = None
        if (
            "reflection" not in disabled
            and opts["reflection"] != "manual"
            and st["last_reflection"] < due
        ):
            delta = await self.db.fetch_one(
                "SELECT count(*) AS n FROM (SELECT id FROM memories WHERE status='current' AND updated_at||id>? LIMIT 100)",
                (st["cursor"],),
            )
            idle = (
                not self.core.chat.status()["running"]
                and not self.core.model_lock.locked()
                and not await self.db.fetch_one(
                    "SELECT 1 FROM messages WHERE created_at>? LIMIT 1",
                    ((self.engine.clock() - timedelta(minutes=5)).isoformat(),),
                )
            )
            if delta["n"] and (
                opts["reflection"] == "scheduled"
                or opts["reflection"] == "idle"
                and idle
                or opts["reflection"] == "threshold"
                and delta["n"] >= opts["threshold"]
            ):
                op = "run_memory_consolidation"
        if (
            not op
            and opts["mode"] in ("advisor", "executor")
            and "initiatives" not in disabled
            and st["last_scan"] < due
        ):
            op = "scan_initiatives"
        if not op and opts["mode"] == "executor" and "assignments" not in disabled:
            row = await self.db.fetch_one(
                """SELECT id FROM assignments WHERE status='ready' AND background=1 AND (kind!='research' OR ?) ORDER BY updated_at LIMIT 1""",
                ("research" not in disabled,),
            )
            if row:
                op, key = "advance_assignment", row["id"]
        if not op:
            return

        async def run():
            try:
                await self.auto_policy(op)
                limit = await self.core.agent_engine.tool_timeout("workspace", op)
                async with asyncio.timeout(limit):
                    await self.invoke(op, m.ById(id=key) if key else m.Input(), automatic=True)
                await self.db.execute("UPDATE autonomy_settings SET last_error=''")
            except Exception:
                await self.db.execute(
                    "UPDATE autonomy_settings SET last_error='Проверьте разрешения и лимиты. Фон рабочего пространства приостановлен'"
                )

        task = asyncio.create_task(run(), name="network" if key else "local")
        self.engine.running["workspace"] = task
        task.add_done_callback(lambda _: self.engine.running.pop("workspace", None))

    async def invoke(self, name, a, automatic=False, *, expected_version=None):
        if name == "stop_background_activity":
            return await self.halt()
        st = await self.db.run(state)
        opt = st["settings"]
        key = getattr(a, "id", None)
        if name in (
            "create_execution_plan",
            "compare_alternatives",
            "get_personal_briefing",
        ) and set(features(name)) & set(opt["disabled"]):
            raise RuleError("Механизм отключён в настройках")
        if (
            name in m.WRITE
            and name not in ("remove_workspace_item", "pause_assignment", "cancel_assignment")
            and set(features(name)) & set(opt["disabled"])
        ):
            raise RuleError("Механизм отключён в настройках")
        if isinstance(a, m.Plan) and a.background and (st["stopped"] or opt["mode"] != "executor"):
            raise RuleError("Сначала разрешите ограниченное исполнение")
        if name == "advance_assignment":
            async with self.lock:
                job = await self.db.run(lambda c: plans.detail(c, key))
                if automatic:
                    await self.permit(job)
                if job["kind"] == "research" and "research" in opt["disabled"]:
                    raise RuleError("Исследования отключены")
                return await plans.advance(self, key, automatic)
        if name == "run_memory_consolidation":
            async with self.lock, asyncio.timeout(opt["seconds"]):
                return await self.core.memory_engine.consolidate(
                    opt["batch"], reflect=True, automatic=automatic
                )
        local = self.engine.clock().astimezone(zone((await self.engine.options()).timezone))

        def execute(c):
            c.execute("BEGIN IMMEDIATE" if name in m.WRITE else "BEGIN")
            if (expected_version and name.endswith("_assignment")
                    and one(c, "SELECT updated_at FROM assignments WHERE id=?", key)["updated_at"] != expected_version):
                raise RuleError("Поручение изменилось")
            if (expected_version and name.endswith("_initiative")
                    and not any(r["id"] == key and dump(r) == expected_version for r in reflection.active(c))):
                raise RuleError("Инициатива уже недоступна")
            if automatic and state(c)["stopped"]:
                raise RuleError("Фон остановлен")
            if name == "get_workspace":
                return overview(c)
            if name == "get_background_activity":
                return state(c)
            if name == "get_personal_briefing":
                return summary(c, opt["sections"] or None, opt["brief"])
            if name in ("list_goals", "search_goals"):
                return rec.goals(c, a.query)
            if name in ("create_goal", "update_goal"):
                return rec.save_goal(c, a)
            if name == "get_goal_progress":
                return rec.goal(c, key)
            if name == "save_milestone":
                return rec.milestone(c, a)
            if name.startswith("get_project"):
                project = rec.project(c, key)
                return project["next"] if name.endswith("actions") else project
            if name == "create_execution_plan":
                return plans.compile_plan(c, a)
            if name in ("start_assignment", "create_research"):
                return plans.create(c, a, "research" if name == "create_research" else "assignment")
            if name == "recheck_research":
                old = plans.detail(c, key)
                if old["kind"] != "research" or old["status"] != "completed":
                    raise RuleError("Выберите завершённое исследование")
                return plans.create(
                    c,
                    m.Plan.model_validate({**old["plan"]["input"], "background": False}),
                    "research",
                )
            if name == "revise_assignment":
                old = plans.detail(c, key)
                if old["status"] not in ("completed", "cancelled", "stale"):
                    plans.control(c, key, "cancel")
                return plans.create(c, a, old["kind"])
            if name == "list_assignments":
                return assignments(c, a.query)
            if name in ("get_assignment_status", "get_assignment_results", "get_research_results"):
                return plans.detail(c, key)
            if name in (
                "pause_assignment",
                "resume_assignment",
                "cancel_assignment",
                "review_step",
            ):
                return plans.control(
                    c, key, a.action if name == "review_step" else name.split("_")[0]
                )
            if name == "scan_initiatives":
                return reflection.scan(c, local, self.notice)
            if name == "list_initiatives":
                return reflection.active(c)
            if name.endswith("_initiative"):
                feedback = m.Feedback(
                    id=key,
                    action={"accept": "accepted", "dismiss": "dismissed", "postpone": "postponed"}[
                        name.split("_")[0]
                    ],
                )
                return reflection.feedback(c, feedback)
            if name == "initiative_feedback":
                return reflection.feedback(c, a)
            if name == "get_consolidation_results":
                return rows(c, "SELECT * FROM derived_summaries ORDER BY updated_at DESC LIMIT 100")
            if name == "correct_summary":
                c.execute(
                    "UPDATE derived_summaries SET body=?,updated_at=? WHERE id=?",
                    (a.body, now(), key),
                )
                return one(c, "SELECT * FROM derived_summaries WHERE id=?", key)
            if name == "compare_alternatives":
                return rec.comparison(a)
            if name == "record_decision":
                return rec.decide(c, a)
            if name == "get_decision_history":
                return rec.decisions(c, a.query)
            if name == "remove_workspace_item":
                return c.execute(f"DELETE FROM {a.table} WHERE id=?", (key,)).rowcount
            raise RuleError("Неизвестная операция")

        try:
            return await self.db.run(execute)
        except sqlite3.IntegrityError as exc:
            raise RuleError("Проверьте связи и значения полей") from exc
