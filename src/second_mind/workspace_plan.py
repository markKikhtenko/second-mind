"""Deterministic, bounded read operations. Only the backend compiles step specs."""

import asyncio
import hashlib
import json
import re
import time

from .automation_rules import Automation, RuleError
from .repositories import MemoryRepository
from .workspace_models import Plan
from .workspace_records import dump, goal, now, one, project, rows, safe, uid

REMOTE = {"github", "rss", "http", "json", "price", "mcp"}
LABEL = {
    "memory": "Найти связанные знания",
    "documents": "Собрать выдержки из документов",
    "goal": "Проверить задачи и зависимости цели",
    "project": "Определить этап и открытые вопросы",
    "report": "Подготовить отчёт с источниками",
}


def provider(c, key):
    row = one(c, "SELECT * FROM automations WHERE id=? AND status='active'", key)
    a = Automation.model_validate_json(row["config"])
    if a.source not in REMOTE or a.action != "report":
        raise RuleError("Разрешены только активные источники чтения")
    if safe(a.endpoint or a.tool) == "[скрыто]":
        raise RuleError("Источник содержит секрет")
    return a, hashlib.sha256(row["config"].encode()).hexdigest()


def compile_plan(c, p):
    plan = Plan.model_validate(p.model_dump(exclude={"id"}))
    if p.goal_id:
        one(c, "SELECT id FROM goals WHERE id=?", p.goal_id)
    if p.project_id:
        one(c, "SELECT id FROM projects WHERE id=?", p.project_id)
    if not p.sources and not p.providers:
        plan.sources = (
            ["goal"] if p.goal_id else ["project"] if p.project_id else ["documents", "memory"]
        )
        plan = Plan.model_validate(plan.model_dump())
    steps = []
    actions = []
    if "goal" in plan.sources:
        g = goal(c, p.goal_id, False)
        actions = [
            dict(
                id=t["id"],
                title=safe(t["title"]),
                depends_on_goals=g["dependency"],
                due=t["due_at"] or t["due_date"],
            )
            for t in g["tasks"]
            if t["status"] in ("open", "in_progress")
        ]
    elif "project" in plan.sources:
        actions = [dict(title=safe(title)) for title in project(c, p.project_id)["next"][:64]]
    for source in plan.sources:
        steps.append(
            dict(
                tool=source,
                label=LABEL[source],
                permission="local_read",
                depends=[],
                expected="Записи со ссылками",
                blocker="Нет подходящих данных",
            )
        )
    for ref in p.providers:
        a, signature = provider(c, ref)
        steps.append(
            dict(
                tool="provider",
                provider=ref,
                signature=signature,
                label=safe(a.name),
                agent=a.agent,
                source=a.source,
                endpoint=a.endpoint or a.tool,
                depends=[],
                permission="approved_read",
                expected="Значение источника",
                blocker="Нет доступа или конфигурация изменилась",
            )
        )
    steps.append(
        dict(
            tool="report",
            label=LABEL["report"],
            permission="local",
            depends=list(range(len(steps))),
            expected=p.criteria or "Обзор фактов с датами и ограничениями",
            blocker="Сбор не завершён",
        )
    )
    return {
        "input": plan.model_dump(),
        "suggested_actions": actions,
        "steps": steps,
        "depth": 2,
        "llm_calls": 0,
        "agent": "workspace",
    }


def event(c, key, state, pos=None):
    stamp = now()
    c.execute("UPDATE assignments SET status=?,updated_at=? WHERE id=?", (state, stamp, key))
    c.execute("INSERT INTO assignment_runs VALUES(?,?,?,?)", (key, pos, state, stamp))


def create(c, p, kind):
    plan = compile_plan(c, p)
    key = uid()
    stamp = now()
    c.execute(
        """INSERT INTO assignments(id,request,kind,project_id,goal_id,plan,status,background,created_at,updated_at)
    VALUES(?,?,?,?,?,?,'ready',?,?,?)""",
        (key, p.request, kind, p.project_id, p.goal_id, dump(plan), p.background, stamp, stamp),
    )
    for pos, spec in enumerate(plan["steps"]):
        c.execute(
            "INSERT INTO execution_steps(assignment_id,position,spec,status) VALUES(?,?,?,?)",
            (key, pos, dump(spec), "planned" if spec["depends"] else "ready"),
        )
    event(c, key, "ready")
    return detail(c, key)


def detail(c, key):
    r = one(c, "SELECT * FROM assignments WHERE id=?", key)
    r["plan"] = json.loads(r["plan"])
    r["steps"] = rows(
        c, "SELECT * FROM execution_steps WHERE assignment_id=? ORDER BY position", key
    )
    for step in r["steps"]:
        step["spec"] = json.loads(step["spec"])
        if step["result"]:
            step["result"] = json.loads(step["result"])
    r["events"] = rows(
        c, "SELECT * FROM assignment_runs WHERE assignment_id=? ORDER BY rowid DESC LIMIT 50", key
    )
    r["result"] = r["steps"][-1]["result"]
    return r


def control(c, key, op):
    job = detail(c, key)
    if op == "cancel" and job["status"] not in ("completed", "cancelled", "stale"):
        c.execute(
            "UPDATE execution_steps SET status='cancelled' WHERE assignment_id=? AND status NOT IN ('completed','skipped')",
            (key,),
        )
        event(c, key, "cancelled")
    elif op == "pause" and job["status"] in ("running", "ready"):
        if job["status"] == "running":
            interrupt(c, key)
        else:
            event(c, key, "paused")
    elif op == "resume" and job["status"] == "paused":
        event(c, key, "ready")
    elif op in ("retry", "skip", "approve") and job["status"] == "review":
        step = next(
            s
            for s in job["steps"]
            if s["status"] in ("waiting_data", "error", "waiting_confirmation")
        )
        if op == "approve" and step["status"] != "waiting_confirmation":
            raise RuleError("Проверьте ошибку перед повтором")
        if op == "retry" and step["status"] == "waiting_confirmation":
            raise RuleError("Для повтора нужна явная проверка")
        c.execute(
            "UPDATE execution_steps SET status=? WHERE assignment_id=? AND position=?",
            ("skipped" if op == "skip" else "ready", key, step["position"]),
        )
        event(c, key, "ready", step["position"])
    else:
        raise RuleError("Переход недоступен в текущем состоянии")
    return detail(c, key)


def interrupt(c, key):
    c.execute(
        """UPDATE execution_steps SET status='waiting_confirmation',error='Прервано. Проверьте результат перед повтором'
        WHERE assignment_id=? AND status='running'""",
        (key,),
    )
    event(c, key, "review")


def recover(c):
    c.execute("BEGIN IMMEDIATE")
    for row in rows(c, "SELECT id FROM assignments WHERE status='running'"):
        interrupt(c, row["id"])


def claim(c, key, background):
    c.execute("BEGIN IMMEDIATE")
    job = detail(c, key)
    if background:
        opts = one(c, "SELECT stopped,settings FROM autonomy_settings")
        config = json.loads(opts["settings"])
        if (
            opts["stopped"]
            or config.get("mode") != "executor"
            or "assignments" in config.get("disabled", [])
        ):
            raise RuleError("Фон остановлен")
    if job["status"] != "ready" or background and not job["background"]:
        raise RuleError("Нет готового шага")
    p = Plan.model_validate(job["plan"]["input"])
    steps = job["steps"]
    step = next(s for s in steps if s["status"] not in ("completed", "skipped"))
    if step["status"] not in ("planned", "ready") or any(
        steps[i]["status"] not in ("completed", "skipped") for i in step["spec"]["depends"]
    ):
        raise RuleError("Сначала завершите зависимости")
    spent = c.execute(
        "SELECT count(*) FROM assignment_runs WHERE assignment_id=? AND event='running'", (key,)
    ).fetchone()[0]
    external = c.execute(
        """SELECT count(*) FROM assignment_runs JOIN execution_steps USING(assignment_id,position)
        WHERE assignment_id=? AND event='running' AND json_extract(spec,'$.tool')='provider'""",
        (key,),
    ).fetchone()[0]
    if (
        spent >= p.max_operations
        or job["elapsed"] >= p.max_seconds
        or (step["spec"]["tool"] == "provider" and external >= p.max_external)
    ):
        c.execute(
            "UPDATE execution_steps SET status='error',error='Исчерпан бюджет. Измените поручение' WHERE assignment_id=? AND position=?",
            (key, step["position"]),
        )
        event(c, key, "limited")
        return None
    stamp = now()
    c.execute(
        "UPDATE execution_steps SET status='running',started_at=?,error=NULL WHERE assignment_id=? AND position=?",
        (stamp, key, step["position"]),
    )
    event(c, key, "running", step["position"])
    return job, step, p, stamp


def tokens(text):
    text = re.sub(r"(?<=[^\W\d_])(?=\d)|(?<=\d)(?=[^\W\d_])", " ", text.replace("_", " "))
    return MemoryRepository.meaning_tokens(text) - {
        "сравн",
        "вариант",
        "подготовь",
        "исследован",
        "изуч",
        "документ",
        "найд",
        "оборудован",
        "проанализируй",
    }


def evidence(c, p, source):
    stamp = now()

    def cite(key, title, text):
        return dict(
            id=key,
            source=source,
            title=safe(title)[:150],
            excerpt=safe(text)[: min(600, p.context_chars // 6)],
            retrieved=stamp,
        )

    if source == "goal":
        g = goal(c, p.goal_id, False)
        return [
            cite(
                g["id"],
                g["title"],
                f"{g['progress']} · {g['constraints']} · Следующий шаг · {g['next']}",
            )
        ] + [
            cite(
                t["id"],
                "Задача",
                t["title"]
                + " · "
                + {
                    "open": "открыта",
                    "in_progress": "в работе",
                    "completed": "выполнена",
                    "cancelled": "отменена",
                }[t["status"]],
            )
            for t in g["tasks"][:4]
        ]
    if source == "project":
        proj = project(c, p.project_id)
        return [
            cite(
                proj["id"],
                proj["name"],
                " · ".join([proj["stage"], *proj["questions"][:2], *proj["next"][:4]]),
            )
        ]
    words = tokens(p.inputs or p.request)
    if source == "memory":
        items = rows(
            c,
            """SELECT id,category AS name,substr(content,1,4000) AS body FROM memories WHERE status='current'
        AND (valid_to IS NULL OR valid_to>?) AND (valid_from IS NULL OR valid_from<=?) ORDER BY updated_at DESC LIMIT 500""",
            stamp,
            stamp,
        )
    else:
        items = rows(
            c,
            """SELECT id,filename AS name,substr(extracted_text,1,24000) AS body FROM documents WHERE status='indexed'
        AND (?=0 OR id IN (SELECT value FROM json_each(?))) ORDER BY created_at DESC LIMIT 100""",
            len(p.documents),
            dump(p.documents),
        )
    ranked = []
    for item in items:
        if not item["body"].strip():
            continue
        chunks = [item["body"][i : i + 450] for i in range(0, len(item["body"]), 450)]
        score, _, chunk = max(
            (len(words & tokens(item["name"] + " " + x)), -i, x) for i, x in enumerate(chunks)
        )
        if score or (source == "documents" and p.documents):
            ranked.append((score, cite(item["id"], item["name"], chunk)))
    return [v for _, v in sorted(ranked, key=lambda pair: -pair[0])[:5]]


def conflicts(excerpts):
    values = {}
    for text in excerpts:
        for key, value in re.findall(r"(?m)^([^:=\n]{2,60})\s*[:=]\s*([^\n]{1,120})", text):
            values.setdefault(key.strip().casefold(), set()).add(value.strip().casefold())
    return [k for k, v in values.items() if len(v) > 1]


def report(job, p):
    sources = []
    missing = []
    for step in job["steps"][:-1]:
        if step["result"]:
            sources.extend(step["result"])
        else:
            missing.append(step["spec"]["label"])
    lines = [p.request, "Сопоставление материалов"]
    fields = {}
    for i, r in enumerate(sources, 1):
        for label, value, unit in re.findall(
            r"(?m)^([^:=\n]{2,45})\s*[:=]\s*(\d{1,12}(?:[.,]\d{1,5})?) *([а-яА-Яa-zA-Z₽%]+) *$",
            r["excerpt"],
        ):
            fields.setdefault((label.strip().casefold(), unit), []).append(
                (float(value.replace(",", ".")), i)
            )
    for (label, unit), values in fields.items():
        if len({i for _, i in values}) >= 2:
            low, high = min(values), max(values)
            lines.append(
                f"{label} · минимум {low[0]:g} {unit} [{low[1]}], максимум {high[0]:g} {unit} [{high[1]}]"
            )

    for i, r in enumerate(sources, 1):
        lines.append(
            f"[{i}] {r['title']} · {r['retrieved'][:10]} · {r.get('location') or r['id']}\n{r['excerpt']}"
        )
    if missing:
        lines.append("Нет данных · " + ", ".join(missing))
    disagreements = conflicts(r["excerpt"] for r in sources)
    if disagreements:
        lines.append("Требуют проверки расхождения · " + ", ".join(disagreements))
    if not sources:
        lines.append("Недостаточно данных для вывода.")
    else:
        lines.append(f"Найдено материалов · {len(sources)}. Выдержки не проверены независимо.")
    return "\n\n".join(lines)[: p.context_chars]


def finish(c, key, pos, stamp, result, error, elapsed, notify):
    if not c.execute(
        """UPDATE execution_steps SET result=?,error=?,status=?,finished_at=?
        WHERE assignment_id=? AND position=? AND status='running' AND started_at=?""",
        (
            dump(result) if result else None,
            error,
            "completed" if result else "error" if error else "waiting_data",
            now(),
            key,
            pos,
            stamp,
        ),
    ).rowcount:
        return
    c.execute("UPDATE assignments SET elapsed=elapsed+? WHERE id=?", (elapsed, key))
    if not result:
        event(c, key, "review", pos)
        notify(c, "Поручение требует проверки", key)
        return
    done = not c.execute(
        "SELECT 1 FROM execution_steps WHERE assignment_id=? AND status NOT IN ('completed','skipped')",
        (key,),
    ).fetchone()
    event(c, key, "completed" if done else "ready", pos)
    if done:
        notify(c, "Отчёт по поручению готов", key)
    elif not c.execute(
        "SELECT 1 FROM execution_steps WHERE assignment_id=? AND status='ready'", (key,)
    ).fetchone():
        c.execute(
            "UPDATE execution_steps SET status='ready' WHERE assignment_id=? AND status='planned'",
            (key,),
        )


async def advance(workspace, key, background=False):
    db = workspace.db
    # SQLite runs on a worker thread. Observe a committed claim even if the
    # coroutine is cancelled between BEGIN and COMMIT.
    pending = asyncio.create_task(db.run(lambda c: claim(c, key, background)))
    try:
        claimed = await asyncio.shield(pending)
    except asyncio.CancelledError:
        claimed = await pending
        if claimed:
            await db.run(recover_interrupted(key, claimed[-1]))
        raise
    if not claimed:
        return await db.run(lambda c: detail(c, key))
    job, step, p, stamp = claimed
    spec = step["spec"]
    tool = spec["tool"]
    start = time.monotonic()
    result = error = None
    try:
        async with asyncio.timeout(p.max_seconds - job["elapsed"]):
            if tool == "provider":
                a, signature = await db.run(lambda c: provider(c, spec["provider"]))
                if signature != spec["signature"]:
                    raise RuleError("Источник изменился. Утвердите новый план")
                engine = workspace.core.automations
                await engine.validate(a)
                if background:
                    await workspace.permit(job)
                current = await db.fetch_one(
                    "SELECT status FROM execution_steps WHERE assignment_id=? AND position=? AND started_at=?",
                    (key, step["position"], stamp),
                )
                if not current or current["status"] != "running":
                    raise RuleError("Шаг остановлен")
                _, text = await engine.sources.read(a, engine.clock())
                if a.source == "http" and text == "Недоступен":
                    raise RuleError("Ресурс недоступен")
                result = [
                    dict(
                        id=spec["provider"],
                        source=a.source,
                        title=safe(a.name),
                        location=spec["endpoint"],
                        excerpt=safe(text)[:600],
                        retrieved=now(),
                    )
                ]
            elif tool == "report":
                result = report(job, p)
            elif tool in LABEL:
                result = await db.run(lambda c: evidence(c, p, tool))
            else:
                raise RuleError("Недопустимый инструмент")
    except asyncio.CancelledError:
        await db.run(recover_interrupted(key, stamp))
        raise
    except Exception as exc:
        error = (
            str(exc)
            if isinstance(exc, RuleError)
            else "Источник недоступен или превышено время ожидания"
        )

    def commit(c):
        c.execute("BEGIN IMMEDIATE")
        # A concurrent source edit invalidates even the first, not yet committed, batch.
        if result and tool in ("documents", "memory", "project", "goal") and result != []:
            if not c.execute(
                "SELECT 1 FROM execution_steps WHERE assignment_id=? AND position=? AND status='running' AND started_at=?",
                (key, step["position"], stamp),
            ).fetchone():
                return
            current = evidence(c, p, tool)
            if [(r["id"], r["excerpt"]) for r in current] != [
                (r["id"], r["excerpt"]) for r in result
            ]:
                return recover_interrupted(key, stamp)(c)
        finish(
            c,
            key,
            step["position"],
            stamp,
            result,
            error,
            time.monotonic() - start,
            workspace.notice,
        )

    try:
        await db.run(commit)
    except Exception:
        await db.run(recover_interrupted(key, stamp))
        raise
    return await db.run(lambda c: detail(c, key))


def recover_interrupted(key, stamp):
    def interrupted(c):
        if not c.in_transaction:
            c.execute("BEGIN IMMEDIATE")
        if c.execute(
            "SELECT 1 FROM execution_steps WHERE assignment_id=? AND status='running' AND started_at=?",
            (key, stamp),
        ).fetchone():
            interrupt(c, key)

    return interrupted
