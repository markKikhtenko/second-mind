"""Short SQLite transactions for goals, project views and owner decisions."""

import json
from datetime import UTC, datetime
from uuid import uuid4

from .automation_rules import RuleError
from .research import clean
from .workspace_models import SECRET


def uid():
    return str(uuid4())


def now():
    return datetime.now(UTC).isoformat()


def dump(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True)


def safe(text):
    return "[скрыто]" if SECRET.search(str(text)) else clean(text)


def rows(c, sql, *params):
    return [dict(row) for row in c.execute(sql, params)]


def one(c, sql, *params):
    row = c.execute(sql, params).fetchone()
    if not row:
        raise RuleError("Запись не найдена или удалена")
    return dict(row)


LINKS = {
    "task": ("tasks", "title"),
    "document": ("documents", "filename"),
    "entity": ("entities", "name"),
    "memory": ("memories", "content"),
    "dependency": ("goals", "title"),
    "automation": ("automations", "json_extract(config,'$.name')"),
}
OPEN = ("open", "in_progress")


def save_goal(c, g):
    key = getattr(g, "id", None) or uid()
    stamp = now()
    original = getattr(g, "original", "") or g.title
    if hasattr(g, "id"):
        previous = goal(c, key, history=False)
        original = previous["original"]
        # A partial edit must not replace omitted fields or links with schema defaults.
        values = {field: previous[field] for field in type(g).model_fields}
        g = type(g).model_validate(values | g.model_dump(exclude_unset=True))
    data = g.model_dump(exclude={"id", "original", "title", "status", "project_id", *LINKS})
    c.execute(
        """INSERT INTO goals VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
    title=excluded.title,project_id=excluded.project_id,status=excluded.status,details=excluded.details,updated_at=excluded.updated_at""",
        (key, g.title, original, g.project_id, g.status, dump(data), stamp, stamp),
    )
    c.execute("DELETE FROM goal_links WHERE goal_id=?", (key,))
    for kind, (table, _) in LINKS.items():
        for ref in set(getattr(g, kind)):
            one(c, f"SELECT id FROM {table} WHERE id=?", ref)
            c.execute("INSERT INTO goal_links VALUES(?,?,?)", (key, kind, ref))
    if c.execute(
        """WITH RECURSIVE deps(id) AS (
        SELECT target FROM goal_links WHERE goal_id=? AND kind='dependency'
        UNION SELECT target FROM goal_links JOIN deps ON goal_id=deps.id WHERE kind='dependency'
        ) SELECT 1 FROM deps WHERE id=?""",
        (key, key),
    ).fetchone():
        raise RuleError("Циклическая зависимость целей")
    c.execute("INSERT INTO goal_history VALUES(?,?,?)", (key, g.model_dump_json(), stamp))
    return goal(c, key)


def goal(c, key, history=True):
    item = one(c, "SELECT * FROM goals WHERE id=?", key)
    item.update(json.loads(item.pop("details")))
    names = {}
    for kind, (table, label) in LINKS.items():
        linked = rows(
            c,
            f"""SELECT id,{label} AS name FROM {table} JOIN goal_links ON target=id
        WHERE goal_id=? AND goal_links.kind=? ORDER BY name""",
            key,
            kind,
        )
        item[kind] = [r["id"] for r in linked]
        names[kind] = [safe(r["name"])[:180] for r in linked]
    item["links"] = names
    tasks = rows(
        c,
        """SELECT id,title,status,priority,due_date,due_at FROM tasks JOIN goal_links ON target=id
    WHERE goal_id=? AND kind='task' ORDER BY priority DESC,coalesce(due_at,due_date,'9999'),created_at""",
        key,
    )
    pending = [t for t in tasks if t["status"] in OPEN]
    done = sum(t["status"] == "completed" for t in tasks)
    total = done + len(pending)
    estimate = item["estimate"]
    item["progress"] = (
        f"{estimate}% · оценка владельца"
        if estimate is not None
        else f"{done} из {total} задач"
        if total
        else "Нет оценки"
    )
    blockers = rows(
        c,
        "SELECT title FROM goals JOIN goal_links ON target=id WHERE goal_id=? AND kind='dependency' AND status!='achieved'",
        key,
    )
    item["tasks"] = tasks
    item["next"] = (
        "Сначала завершить · " + blockers[0]["title"]
        if blockers
        else item["next_action"]
        or (
            pending[0]["title"]
            if pending
            else "Проверить критерии"
            if total
            else "Уточнить первый шаг"
        )
    )
    if item["status"] in ("achieved", "archived", "cancelled"):
        item["next"] = ""
    if history:
        item["history"] = rows(
            c, "SELECT * FROM goal_history WHERE goal_id=? ORDER BY changed_at DESC LIMIT 100", key
        )
    return item


def goals(c, q=""):
    return [
        goal(c, r["id"], False)
        for r in rows(
            c,
            """SELECT id FROM goals WHERE instr(unicode_fold(title),unicode_fold(?))>0
    ORDER BY status='active' DESC,json_extract(details,'$.priority') DESC,updated_at DESC LIMIT 100""",
            q,
        )
    ]


def milestone(c, m):
    key = m.id or uid()
    if m.id:
        one(c, "SELECT id FROM project_milestones WHERE id=? AND project_id=?", key, m.project_id)
    stamp = now()
    c.execute(
        "INSERT OR REPLACE INTO project_milestones VALUES(?,?,?,?,?,?,?)",
        (key, m.project_id, m.title, m.kind, m.done, m.due, stamp),
    )
    c.execute(
        "INSERT INTO project_history VALUES(?,?,?)",
        (m.project_id, ("Закрыто · " if m.done else "Открыто · ") + m.title, stamp),
    )
    return one(c, "SELECT * FROM project_milestones WHERE id=?", key)


def project(c, key):
    p = one(c, "SELECT * FROM projects WHERE id=?", key)
    tasks = rows(
        c,
        "SELECT id,title,status,priority,due_date,due_at FROM tasks WHERE project_id=? ORDER BY priority DESC,coalesce(due_at,due_date,'9999'),created_at",
        key,
    )
    milestones = rows(
        c,
        "SELECT * FROM project_milestones WHERE project_id=? ORDER BY coalesce(due,'9999'),rowid",
        key,
    )
    p["plan"] = milestones
    p["kanban"] = {
        k: [t for t in tasks if t["status"] == k] for k in (*OPEN, "completed", "cancelled")
    }
    p["goals"] = [
        goal(c, r["id"], False) for r in rows(c, "SELECT id FROM goals WHERE project_id=?", key)
    ]
    p["questions"] = [m["title"] for m in milestones if m["kind"] == "question" and not m["done"]]
    pending = [
        m["title"] for m in milestones if m["kind"] in ("stage", "milestone") and not m["done"]
    ]
    p["stage"] = pending[0] if pending else "Нет открытых этапов"
    p["next"] = [t["title"] for t in tasks if t["status"] in OPEN] or pending or p["questions"]
    p["knowledge"] = rows(
        c,
        """SELECT id,content FROM memories JOIN memory_projects ON memory_id=id
        WHERE project_id=? AND status='current' ORDER BY updated_at DESC LIMIT 50""",
        key,
    )
    for item in p["goals"]:
        for kind in ("memory", "document", "entity", "automation"):
            p["knowledge"].extend(
                {"id": link, "content": label}
                for link, label in zip(item[kind], item["links"][kind], strict=True)
                if not any(r["id"] == link for r in p["knowledge"])
            )
    p["decisions"] = decisions(c, project_id=key)
    p["research"] = rows(
        c,
        """SELECT id,request,assignments.status,result FROM assignments LEFT JOIN execution_steps
        ON id=assignment_id AND json_extract(spec,'$.tool')='report' WHERE project_id=? AND kind='research'""",
        key,
    )
    p["history"] = rows(
        c,
        "SELECT * FROM project_history WHERE project_id=? ORDER BY changed_at DESC LIMIT 100",
        key,
    )
    return p


def comparison(d):
    result = d.model_dump()
    result["ranking"] = []
    if d.weights:
        result["ranking"] = sorted(
            [
                {
                    "name": o.name,
                    "score": round(
                        sum(w * o.scores[k] for k, w in d.weights.items())
                        / sum(d.weights.values()),
                        3,
                    ),
                }
                for o in d.options
            ],
            key=lambda r: -r["score"],
        )
    return result


def decide(c, d):
    data = comparison(d)
    if d.previous:
        one(c, "SELECT id FROM decisions WHERE id=?", d.previous)
    key = uid()
    c.execute(
        "INSERT INTO decisions VALUES(?,?,?,?,?,?)",
        (key, d.project_id, d.question, dump(data), d.previous, now()),
    )
    return dict(data, id=key)


def decisions(c, q="", project_id=None):
    return [
        {**json.loads(r["data"]), "id": r["id"], "created_at": r["created_at"]}
        for r in rows(
            c,
            """SELECT * FROM decisions WHERE instr(unicode_fold(question),unicode_fold(?))>0 AND (? IS NULL OR project_id=?) ORDER BY created_at DESC LIMIT 100""",
            q,
            project_id,
            project_id,
        )
    ]
