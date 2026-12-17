"""Bounded local ranking, with no second agent loop or model call."""

import json
import re
from collections import Counter

from .agent_engine import ROUTING_KEYWORDS
from .repositories import utcnow

FOLLOW = re.compile(
    r"^(а (ещ[её]|как|что|если)|продолж|подробнее|дальше|уточни|повтори|и (ещ[её]|что)|объясни это|расскажи больше)",
    re.I,
)
MUTATION = re.compile(
    r"запомни|сохрани|добавь|запиши|обнови|измени|создай|удали|отправь|перенеси|закрой|напомни|поставь|выполни|заверши|отмени|remember|create|delete|update|send|remind|buy ",
    re.I,
)
NAMES = {
    "technical": "техническ",
    "document": "документ",
    "memory": "памят",
    "calendar": "календар",
    "task": "задач",
}


def intent(text):
    text = text.casefold()
    topics = sorted(k for k, words in ROUTING_KEYWORDS.items() if any(w in text for w in words))
    if not topics:
        topics = ["general"]
    return ("action" if MUTATION.search(text) else "query") + ":" + "+".join(topics)


class Experience:
    def __init__(self, store, tools):
        self.store = store
        self.tools = tools
        self.db = store.db

    async def record(self, run, chat, task, agent, events, result, duration, calls, generation):
        # Names of external tools and user-defined agents can themselves contain private data.
        names = [
            e.name
            for e in events
            if e.name in self.tools.specs
            and self.tools.specs[e.name].source == "builtin"
            and not e.result.get("suppressed")
        ]
        if result == "success" and any(
            not e.result.get("ok") or not e.result.get("executed", True) for e in events
        ):
            result = "tool_error"
        await self.db.execute(
            """INSERT INTO task_experience
            SELECT ?,?,?,?,?,?,?,?,NULL,? FROM profile_settings WHERE learning=1 AND generation=?
            AND EXISTS(SELECT 1 FROM conversations WHERE id=?)""",
            (
                run,
                chat,
                task,
                agent if agent in {*NAMES, "automation", "personal"} else "custom",
                json.dumps(names),
                result,
                duration,
                calls,
                utcnow(),
                generation,
                chat,
            ),
        )

    async def route(self, agent, text, chat, task):
        rows = await self.db.fetch_all(
            """SELECT * FROM task_experience WHERE task_type=?
            ORDER BY created_at DESC LIMIT 40""",
            (task,),
        )
        votes = Counter()
        tools = Counter()
        avoided = set()
        for row in rows:
            score = (
                4 * row["rating"] if row["rating"] else (1 if row["outcome"] == "success" else -2)
            )
            votes[row["agent"]] += score
            for name in json.loads(row["tools"]):
                tools[name] += score
                if row["rating"] == -1:
                    avoided.add(name)
        avoided = {name for name in avoided if tools[name] < 0}
        ranked = [name for name, n in tools.most_common() if n >= 2]
        base = (agent, None, ranked, avoided)
        if (
            agent["id"] != "personal"
            or task.startswith("action")
            or agent["memory_policy"] == "none"
        ):
            return base
        choices = task.split(":")[1].split("+")
        reason = "опыт похожих запросов"
        if FOLLOW.search(text):
            prev = await self.db.fetch_one(
                """SELECT agent FROM task_experience WHERE conversation_id=?
                AND created_at>(SELECT history_after FROM profile_settings) ORDER BY created_at DESC LIMIT 1""",
                (chat,),
            )
            if prev and prev["agent"] in NAMES:
                choices = [prev["agent"]]
                votes[prev["agent"]] += 2
                reason = "продолжение темы"
        elif len(choices) < 2:
            return base
        rules = await self.db.fetch_all("""SELECT normalized FROM profile_entries WHERE kind='rule'
            AND status='confirmed' AND normalized LIKE '%агент%' ORDER BY updated_at DESC LIMIT 10""")
        for key in choices:
            if key in NAMES and any(
                NAMES[key] in r["normalized"] and " не " not in r["normalized"] for r in rules
            ):
                votes[key] += 6
                reason = "предпочтение пользователя"
        if votes["personal"] < 0:
            # A rejected mixed approach may be specialized once.
            for key in choices:
                if key in NAMES and votes[key] >= 0:
                    votes[key] += sum(text.casefold().count(w) for w in ROUTING_KEYWORDS[key])
        candidates = sorted(((votes[k], k) for k in choices if k in NAMES), reverse=True)
        for score, key in candidates:
            if score <= max(0, votes["personal"]):
                continue
            other = await self.store.get_agent(key)
            if not other or not other["enabled"]:
                continue
            # One pre-inference delegation, read-only even for hallucinated tool calls.
            common = []
            for name in await self.store.select_tools(other, text):
                spec = self.tools.specs.get(name)
                if (
                    name in agent["tools"]
                    and spec
                    and spec.source == "builtin"
                    and spec.permission == "read"
                    and name not in avoided
                    and await self.store.tool_policy(agent["id"], name, "read") == "auto"
                    and await self.store.tool_policy(key, name, "read") == "auto"
                ):
                    common.append(name)
            if not common:
                continue
            result = {**other, "tools": common}
            for limit in ("context_limit", "max_tool_calls", "timeout_seconds", "generation_limit"):
                result[limit] = min(agent[limit], other[limit])
            return result, reason, ranked, avoided
        return base
