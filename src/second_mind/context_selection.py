"""Extractive context. Never persist a second copy of the user's messages."""

import json
import re

from .personalization import SECRET, STYLE
from .repositories import MemoryRepository

STOP = {
    "какой",
    "какие",
    "меня",
    "расскаж",
    "покаж",
    "объясн",
    "нужн",
    "сегодня",
    "пожалуйст",
    "новая",
    "тем",
    "моих",
    "сдела",
    "про",
    "что",
    "как",
    "мне",
    "это",
    "для",
    "есть",
    "или",
    "теперь",
    "хочу",
}


def terms(text):
    return {t for t in MemoryRepository.meaning_tokens(text) if len(t) >= 3 and t not in STOP}


def extract(rows, text, remaining):
    from .adaptive import FOLLOW

    if re.match(r"(новая тема|сменим тему|другой вопрос|забудь контекст)", text, re.I):
        return [], []
    focus = terms(text)
    if FOLLOW.search(text):
        focus.update(terms(next((m["content"] for m in rows if m["role"] == "user"), "")))
    short = []
    summary = []
    seen = set()
    # Group replies with their originating question, never orphan a stale answer.
    answer = None
    for i, m in enumerate(rows):
        if m["role"] == "assistant":
            answer = m
            continue
        if m["role"] != "user":
            answer = None
            continue
        pair = [m, answer] if answer else [m]
        answer = None
        if not (terms(m["content"]) & focus or (i < 3 and FOLLOW.search(text))):
            continue
        if any(SECRET.search(p["content"]) for p in pair):
            continue
        if m["content"] in seen:
            continue
        seen.add(m["content"])
        size = sum(len(p["content"]) for p in pair)
        if i < 8 and size <= remaining:
            short = pair + short
            remaining -= size
        elif len(summary) < 5:
            item = {"request": m["content"][:130], "message": m["id"]}
            if len(pair) > 1:
                item.update(result=pair[1]["content"][:180], reply=pair[1]["id"])
            length = len(json.dumps(item, ensure_ascii=False)) + 3
            if length <= remaining:
                summary.insert(0, item)
                remaining -= length
    return [{"role": m["role"], "content": m["content"]} for m in short], summary


async def select_context(db, text, conversation, current, after, owner, limit, retrieved):
    focus = terms(text)

    def read(c):
        history = c.execute(
            """SELECT id,role,substr(content,1,1600) AS content FROM messages
            WHERE conversation_id=? AND id<>? AND created_at>? AND
            coalesce(json_extract(metadata_json,'$.private'),0)=0
            ORDER BY created_at DESC LIMIT 160""",
            (conversation, current, after),
        ).fetchall()
        profile = []
        related = []
        if owner and limit > 200:
            for row in c.execute("""SELECT id,category,kind,value,slot FROM profile_entries
                WHERE status='confirmed' AND (expires_at IS NULL OR julianday(expires_at)>julianday('now'))
                ORDER BY category IN ('rules','style') DESC, updated_at DESC LIMIT 96"""):
                overlap = len(focus & terms(row["value"]))
                relevant = (
                    row["category"] in ("style", "rules")
                    or row["slot"] == "name"
                    or (
                        row["category"] == "devices"
                        and re.search("компьютер|желез|моей системе|устройств", text, re.I)
                    )
                    or (row["category"] == "goals" and re.search("проект|цел[ьи]", text, re.I))
                )
                if STYLE.search(text) and STYLE.search(row["value"]):
                    continue
                if (overlap or relevant) and row["value"] not in retrieved:
                    profile.append((overlap + int(relevant), dict(row)))
            if focus:
                for table, column, status in (
                    ("projects", "name", "active"),
                    ("tasks", "title", "open"),
                ):
                    for row in c.execute(
                        f"SELECT {column},id FROM {table} WHERE status=? ORDER BY updated_at DESC LIMIT 40",
                        (status,),
                    ):
                        score = len(terms(row[0]) & focus)
                        if score and row[0] not in retrieved:
                            related.append(
                                (score, {"type": table, "title": row[0][:150], "id": row[1]})
                            )
        return history, profile, related

    rows, profile, related = await db.run(read)
    data = {}
    used = 0
    for key, items in (("profile", profile), ("open", related)):
        for _, item in sorted(items, key=lambda p: -p[0])[:6]:
            size = len(json.dumps(item, ensure_ascii=False)) + 4
            if used + size <= min(1800, limit // 2):
                data.setdefault(key, []).append(item)
                used += size
    short, summary = extract(rows, text, max(0, limit - used - 120))
    if summary:
        data["summary"] = summary
    return short, data
