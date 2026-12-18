"""Derived, revocable views over existing memory and owner records."""

import hashlib
import json
from collections import defaultdict
from datetime import datetime, timedelta

from .automation_rules import RuleError
from .repositories import MemoryRepository
from .workspace_plan import conflicts, tokens
from .workspace_records import dump, now, one, rows, safe, uid


def reflections(c, batch, automatic):
    c.execute("BEGIN IMMEDIATE")
    stamp = now()
    cursor = one(c, "SELECT cursor FROM autonomy_settings")["cursor"]
    base = """SELECT id,substr(content,1,1000) AS content,category,version,updated_at,source_ref FROM memories
        WHERE status='current' AND (valid_to IS NULL OR valid_to>?) AND (valid_from IS NULL OR valid_from<=?)"""
    facts = (
        rows(
            c,
            base + " AND updated_at||id>? ORDER BY updated_at,id LIMIT ?",
            stamp,
            stamp,
            cursor if automatic else "",
            batch,
        )
        if automatic
        else rows(c, base + " ORDER BY updated_at DESC,id DESC LIMIT ?", stamp, stamp, batch)
    )
    if not facts:
        c.execute("UPDATE autonomy_settings SET last_reflection=?", (stamp,))
        return []
    newest = max(r["updated_at"] + r["id"] for r in facts)
    if len(facts) < batch and automatic:
        facts += rows(
            c,
            base + " AND updated_at||id<=? ORDER BY updated_at DESC LIMIT ?",
            stamp,
            stamp,
            cursor,
            batch - len(facts),
        )
    projects = rows(
        c, "SELECT id,name FROM projects WHERE status='active' ORDER BY updated_at DESC LIMIT 100"
    )
    groups = defaultdict(list)
    terms = {r["id"]: tokens(r["content"]) for r in facts}
    for r in facts:
        words = terms[r["id"]]
        project = next((p["name"] for p in projects if tokens(p["name"]) & words), None)
        if not project:
            link = c.execute(
                "SELECT name FROM projects JOIN memory_projects ON project_id=id WHERE memory_id=? AND status='active'",
                (r["id"],),
            ).fetchone()
            if link:
                project = link[0]
        shared = {
            word
            for word in words
            if any(word in other for key, other in terms.items() if key != r["id"])
        }
        topic = project or (
            sorted(shared, key=lambda w: (-sum(w in s for s in terms.values()), -len(w), w))[0]
            if shared
            else r["category"]
        )
        groups[safe(topic)].append(r)
    results = []
    for topic, items in groups.items():
        items = sorted(items, key=lambda r: r["updated_at"], reverse=True)[:12]
        sources = [
            dict(id=r["id"], version=r["version"], updated_at=r["updated_at"]) for r in items
        ]
        lines = ["Сводка по записям · " + topic]
        for i, r in enumerate(items):
            text = safe(r["content"])[:270]
            kind = (
                "Открытый вопрос" if "?" in text else "Изменение" if r["version"] > 1 else "Запись"
            )
            lines.append(f"{kind} [{i + 1}] · {text}")
            if any(
                MemoryRepository.equivalent_content(text, other["content"][:270])
                for other in items[:i]
            ):
                lines.append("Возможный дубликат · сверьте первоисточники")
        for field in conflicts([safe(r["content"]) for r in items]):
            lines.append("Возможное расхождение · проверьте " + field)
        body = "\n".join(lines)
        c.execute(
            """INSERT INTO derived_summaries VALUES(?,?,?,?,?) ON CONFLICT(topic) DO UPDATE SET
            body=excluded.body,sources=excluded.sources,updated_at=excluded.updated_at WHERE sources!=excluded.sources""",
            (uid(), topic, dump(sources), body, stamp),
        )
        results.append(one(c, "SELECT * FROM derived_summaries WHERE topic=?", topic))
    c.execute(
        "UPDATE autonomy_settings SET cursor=max(cursor,?),last_reflection=?", (newest, stamp)
    )
    return results


def active(c):
    stamp = now()
    return rows(
        c,
        """SELECT * FROM initiatives WHERE expires>? AND (status='new' OR
        (status='postponed' AND until_at<=?)) ORDER BY priority DESC,created_at DESC LIMIT 100""",
        stamp,
        stamp,
    )


def feedback(c, f):
    one(c, "SELECT id FROM initiatives WHERE id=?", f.id)
    stamp = now()
    if f.action == "edit":
        if not f.replacement:
            raise RuleError("Укажите новое действие")
        c.execute("UPDATE initiatives SET action=? WHERE id=?", (f.replacement, f.id))
    else:
        until = (datetime.fromisoformat(stamp) + timedelta(days=f.days)).isoformat()
        c.execute(
            "UPDATE initiatives SET status=?,until_at=?,expires=max(expires,?) WHERE id=?",
            (
                f.action,
                until,
                (datetime.fromisoformat(until) + timedelta(days=2)).isoformat(),
                f.id,
            ),
        )
    c.execute("INSERT INTO initiative_feedback VALUES(?,?,?)", (f.id, f.action, stamp))
    return one(c, "SELECT * FROM initiatives WHERE id=?", f.id)


def scan(c, local, notice):
    stamp = now()
    muted = {r["kind"] for r in rows(c, "SELECT kind FROM initiatives WHERE status='muted'")}
    found = set()
    added = []

    def propose(kind, src, reason, action, benefit, priority=1):
        if kind in muted:
            return
        reason = safe(reason)
        fingerprint = hashlib.sha256(dump([kind, src, reason]).encode()).hexdigest()
        found.add(fingerprint)
        expiry = (datetime.fromisoformat(stamp) + timedelta(days=7)).isoformat()
        if c.execute(
            "UPDATE initiatives SET expires=? WHERE fingerprint=? AND status IN ('new','postponed')",
            (expiry, fingerprint),
        ).rowcount:
            return
        key = uid()
        if c.execute(
            "INSERT OR IGNORE INTO initiatives VALUES(?,?,?,?,?,?,?,?,?,'new',NULL,?)",
            (key, fingerprint, kind, src, reason, action, benefit, priority, expiry, stamp),
        ).rowcount:
            added.append(key)

    for t in rows(
        c,
        """SELECT DISTINCT t.id,t.title,t.due_at,t.due_date FROM tasks t JOIN goal_links l ON l.target=t.id AND l.kind='task'
        JOIN goals g ON g.id=l.goal_id WHERE g.status='active' AND t.status IN ('open','in_progress')
        AND coalesce(due_at,due_date) IS NOT NULL ORDER BY coalesce(due_at,due_date) LIMIT 100""",
    ):
        due = t["due_at"] or t["due_date"]
        late = (
            datetime.fromisoformat(due) < local if t["due_at"] else due < local.date().isoformat()
        )
        if late or due[:10] <= (local.date() + timedelta(days=2)).isoformat():
            propose(
                "deadline",
                t["id"],
                ("Просрочено" if late else "Срок близко") + f" · {t['title']} · {due}",
                "Проверить срок и выделить время",
                "Снизить риск задержки цели",
                3,
            )
    for g in rows(
        c,
        """SELECT id,title FROM goals WHERE status='active' AND json_extract(details,'$.next_action')=''
        AND NOT EXISTS(SELECT 1 FROM goal_links l JOIN tasks t ON l.target=t.id WHERE l.kind='task' AND l.goal_id=goals.id
        AND t.status IN ('open','in_progress')) LIMIT 50""",
    ):
        propose(
            "next",
            g["id"],
            "Нет открытых задач · " + g["title"],
            "Определить следующий шаг или проверить критерии",
            "Уточнить состояние цели",
            2,
        )
    for p in rows(
        c,
        """SELECT p.id,p.name,
            max(p.updated_at,coalesce((SELECT max(updated_at) FROM tasks WHERE project_id=p.id),''),
                coalesce((SELECT max(updated_at) FROM project_milestones WHERE project_id=p.id),''),
                coalesce((SELECT max(updated_at) FROM goals WHERE project_id=p.id),''),
                coalesce((SELECT max(created_at) FROM decisions WHERE project_id=p.id),'')) AS touched
            FROM projects p WHERE p.status='active' AND EXISTS(SELECT 1 FROM tasks WHERE project_id=p.id AND status IN ('open','in_progress'))
            AND touched<? ORDER BY touched LIMIT 20""",
        (local - timedelta(days=14)).isoformat(),
    ):
        propose(
            "project",
            p["id"],
            f"Открытые задачи · {p['name']} · последние изменения плана {p['touched'][:10]}",
            "Сверить план проекта",
            "Проверить актуальность задач",
        )
    for p in rows(
        c, """SELECT * FROM project_milestones WHERE done=0 AND kind='question' LIMIT 50"""
    ):
        propose(
            "question",
            p["id"],
            "Открытый вопрос · " + p["title"],
            "Собрать данные для решения",
            "Снять блокировку проекта",
        )
    for d in rows(
        c,
        """SELECT * FROM decisions WHERE json_extract(data,'$.choice')=''
        AND NOT EXISTS(SELECT 1 FROM decisions d WHERE d.previous=decisions.id) LIMIT 30""",
    ):
        propose(
            "decision",
            d["id"],
            "Выбор не зафиксирован · " + d["question"],
            "Сверить критерии и риски",
            "Зафиксировать выбор",
        )
    for s in rows(c, "SELECT * FROM derived_summaries ORDER BY updated_at DESC LIMIT 30"):
        if any(
            term in s["body"]
            for term in ("Возможное расхождение", "Возможный дубликат", "Открытый вопрос")
        ):
            propose(
                "knowledge",
                json.loads(s["sources"])[0]["id"],
                "Требуется сверка · " + s["topic"],
                "Проверить источники сводки",
                "Уточнить сведения",
            )
    for a in rows(
        c,
        """SELECT id,json_extract(config,'$.name') AS name FROM automations WHERE status IN ('attention','error') LIMIT 20""",
    ):
        propose(
            "automation",
            a["id"],
            "Автоматизация требует проверки · " + a["name"],
            "Проверить журнал запусков",
            "Восстановить наблюдение",
        )
    for i in rows(
        c,
        "SELECT id,name,state FROM integrations WHERE enabled=1 AND state IN ('error','disconnected','expired')",
    ):
        propose(
            "integration",
            i["id"],
            i["name"] + " · " + i["state"],
            "Проверить подключение",
            "Восстановить доступ к источнику",
        )
    for e in rows(
        c,
        """SELECT a.event_id,a.summary,a.start_at,b.summary AS other FROM calendar_event_cache a
        JOIN calendar_event_cache b ON a.start_at=b.start_at AND a.event_id<b.event_id
        JOIN integrations i ON i.id=a.integration_id AND i.id=b.integration_id WHERE i.enabled=1 AND a.deleted=0 AND b.deleted=0
        AND a.status!='cancelled' AND b.status!='cancelled' AND a.all_day=0 AND b.all_day=0
        AND a.stale_after>? AND b.stale_after>? AND a.start_at>=? LIMIT 20""",
        stamp,
        stamp,
        stamp,
    ):
        propose(
            "calendar",
            e["event_id"],
            f"{e['start_at']} · {e['summary']} / {e['other']}",
            "Сверить встречи с одинаковым началом",
            "Избежать накладки",
        )
    c.execute(
        "UPDATE initiatives SET status='expired' WHERE status IN ('new','postponed') AND fingerprint NOT IN (SELECT value FROM json_each(?))",
        (dump(sorted(found)),),
    )
    c.execute("UPDATE autonomy_settings SET last_scan=?", (stamp,))
    if added:
        notice(c, "Есть новые предложения", added[0])
    return active(c)
