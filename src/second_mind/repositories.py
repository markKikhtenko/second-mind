from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import uuid
from datetime import UTC, datetime
from difflib import SequenceMatcher
from typing import Any

from .db import Database
from .schemas import (
    MemoryCreate,
    MemoryUpdate,
    ProjectCreate,
    ProjectUpdate,
    ReminderCreate,
    ReminderUpdate,
    TaskCreate,
    TaskUpdate,
)


def utcnow() -> str:
    return datetime.now(UTC).isoformat()


def new_id() -> str:
    return str(uuid.uuid4())


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _decode(row: dict[str, Any] | None, fields: tuple[str, ...] = ()) -> dict[str, Any] | None:
    if row is None:
        return None
    for field in fields:
        if field in row:
            row[field.removesuffix("_json")] = json.loads(row.pop(field))
    return row


class TaskRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def create(self, value: TaskCreate) -> dict[str, Any]:
        task_id, now = new_id(), utcnow()
        await self.db.execute(
            """INSERT INTO tasks
            (id,title,description,status,priority,project_id,due_at,due_date,source,created_at,updated_at)
            VALUES (?,?,?,'open',?,?,?,?,?,?,?)""",
            (
                task_id,
                value.title.strip(),
                value.description,
                value.priority,
                value.project_id,
                value.due_at.astimezone(UTC).isoformat() if value.due_at else None,
                value.due_date.isoformat() if value.due_date else None,
                value.source,
                now,
                now,
            ),
        )
        return await self.get(task_id)  # type: ignore[return-value]

    async def get(self, task_id: str) -> dict[str, Any] | None:
        return await self.db.fetch_one("SELECT * FROM tasks WHERE id=?", (task_id,))

    async def list(self, status: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        if status:
            return await self.db.fetch_all(
                "SELECT * FROM tasks WHERE status=? "
                "ORDER BY priority DESC, COALESCE(due_date,due_at), created_at DESC LIMIT ?",
                (status, limit),
            )
        return await self.db.fetch_all(
            "SELECT * FROM tasks ORDER BY status='completed', priority DESC, "
            "COALESCE(due_date,due_at), created_at DESC LIMIT ?",
            (limit,),
        )

    @staticmethod
    def _search_tokens(value: str) -> list[str]:
        return re.findall(r"[\w-]+", value.casefold(), flags=re.UNICODE)

    @classmethod
    def _search_score(cls, query: str, task: dict[str, Any]) -> float:
        needle = " ".join(cls._search_tokens(query))
        haystack = " ".join(
            cls._search_tokens(f"{task.get('title', '')} {task.get('description', '')}")
        )
        if not needle or not haystack:
            return 0
        if needle in haystack:
            return 10 + len(needle) / max(1, len(haystack))
        query_tokens = needle.split()
        task_tokens = haystack.split()
        matches = 0.0
        for token in query_tokens:
            similarity = max(
                (
                    SequenceMatcher(None, token, candidate).ratio()
                    for candidate in task_tokens
                ),
                default=0.0,
            )
            if similarity >= 0.72:
                matches += similarity
        coverage = matches / len(query_tokens)
        phrase_similarity = SequenceMatcher(None, needle, haystack).ratio()
        return coverage * 5 + phrase_similarity if coverage >= 0.5 else 0

    async def search(
        self,
        query: str,
        status: str | None = None,
        include_completed: bool = False,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            clauses.append("status=?")
            params.append(status)
        elif not include_completed:
            clauses.append("status IN ('open','in_progress')")
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = await self.db.fetch_all(
            f"SELECT * FROM tasks{where} ORDER BY updated_at DESC LIMIT 1000", params
        )
        scored = [(self._search_score(query, row), row) for row in rows]
        return [
            row
            for score, row in sorted(
                (item for item in scored if item[0] > 0),
                key=lambda item: (item[0], item[1]["updated_at"]),
                reverse=True,
            )[:limit]
        ]

    async def update(self, task_id: str, value: TaskUpdate) -> dict[str, Any] | None:
        changes = value.model_dump(exclude_unset=True)
        allowed = {
            "title",
            "description",
            "status",
            "priority",
            "project_id",
            "due_at",
            "due_date",
        }
        changes = {key: val for key, val in changes.items() if key in allowed}
        if "due_at" in changes and changes["due_at"] is not None:
            changes["due_at"] = changes["due_at"].astimezone(UTC).isoformat()
            changes["due_date"] = None
        if "due_date" in changes and changes["due_date"] is not None:
            changes["due_date"] = changes["due_date"].isoformat()
            changes["due_at"] = None
        if not changes:
            return await self.get(task_id)
        changes["updated_at"] = utcnow()
        assignments = ",".join(f"{key}=?" for key in changes)
        await self.db.execute(
            f"UPDATE tasks SET {assignments} WHERE id=?", (*changes.values(), task_id)
        )
        return await self.get(task_id)

    async def delete(self, task_id: str) -> bool:
        return bool(await self.db.execute("DELETE FROM tasks WHERE id=?", (task_id,)))


class MemoryRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    @staticmethod
    def content_hash(content: str) -> str:
        normalized = " ".join(content.casefold().split())
        return hashlib.sha256(normalized.encode("utf-8")).hexdigest()

    @staticmethod
    def meaning_tokens(content: str) -> set[str]:
        synonyms = {
            "предпочитаю": "preference",
            "предпочитает": "preference",
            "нравится": "preference",
            "люблю": "preference",
            "prefer": "preference",
            "prefers": "preference",
            "like": "preference",
            "likes": "preference",
            "основной": "main",
            "главный": "main",
            "называется": "name",
            "название": "name",
        }
        stop_words = {
            "я",
            "мне",
            "мой",
            "моя",
            "моё",
            "мое",
            "user",
            "the",
            "is",
            "что",
            "это",
            "запомни",
        }
        suffixes = (
            "иями",
            "ями",
            "ами",
            "ого",
            "ему",
            "ыми",
            "ими",
            "ую",
            "юю",
            "ая",
            "яя",
            "ый",
            "ий",
            "ое",
            "ее",
            "ах",
            "ях",
            "ы",
            "и",
            "а",
            "я",
            "у",
            "ю",
            "е",
            "о",
        )
        result: set[str] = set()
        for raw in re.findall(r"[\w-]+", content.casefold().replace("ё", "е"), re.UNICODE):
            if raw in stop_words or len(raw) < 3:
                continue
            token = synonyms.get(raw, raw)
            if token == raw:
                for suffix in suffixes:
                    if token.endswith(suffix) and len(token) - len(suffix) >= 3:
                        token = token[: -len(suffix)]
                        break
            result.add(token)
        return result

    @classmethod
    def equivalent_content(cls, left: str, right: str) -> bool:
        normalized_left = " ".join(left.casefold().replace("ё", "е").split())
        normalized_right = " ".join(right.casefold().replace("ё", "е").split())
        if SequenceMatcher(None, normalized_left, normalized_right).ratio() >= 0.9:
            return True
        left_tokens = cls.meaning_tokens(left)
        right_tokens = cls.meaning_tokens(right)
        if len(left_tokens) < 2 or len(right_tokens) < 2:
            return False
        overlap = len(left_tokens & right_tokens)
        dice = 2 * overlap / (len(left_tokens) + len(right_tokens))
        return overlap >= 2 and dice >= 0.8

    async def create(self, value: MemoryCreate) -> dict[str, Any]:
        memory_id, now = new_id(), utcnow()
        digest = self.content_hash(value.content)

        def insert(connection: sqlite3.Connection) -> str:
            existing = connection.execute(
                "SELECT id FROM memories WHERE content_hash=?", (digest,)
            ).fetchone()
            if existing:
                return str(existing[0])
            candidates = connection.execute(
                "SELECT id,content FROM memories WHERE kind=? "
                "ORDER BY updated_at DESC LIMIT 1000",
                (value.kind,),
            ).fetchall()
            equivalent = next(
                (
                    row
                    for row in candidates
                    if self.equivalent_content(value.content, str(row[1]))
                ),
                None,
            )
            if equivalent:
                return str(equivalent[0])
            connection.execute(
                """INSERT INTO memories
                (id,kind,content,content_hash,source,source_ref,metadata_json,created_at,updated_at)
                VALUES (?,?,?,?,?,?,?,?,?)""",
                (
                    memory_id,
                    value.kind,
                    value.content.strip(),
                    digest,
                    value.source,
                    value.source_ref,
                    _json(value.metadata),
                    now,
                    now,
                ),
            )
            return memory_id

        actual_id = await self.db.run(insert)
        return await self.get(actual_id)  # type: ignore[return-value]

    async def get(self, memory_id: str) -> dict[str, Any] | None:
        return _decode(
            await self.db.fetch_one("SELECT * FROM memories WHERE id=?", (memory_id,)),
            ("metadata_json",),
        )

    async def search(
        self, query: str = "", kind: str | None = None, limit: int = 20
    ) -> list[dict[str, Any]]:
        if query.strip():
            tokens = [token.replace('"', "") for token in query.split() if token]
            fts_query = " OR ".join(f'"{token}"*' for token in tokens)
            if not fts_query:
                return []
            sql = """SELECT m.* FROM memory_fts f
                     JOIN memories m ON m.rowid=f.rowid
                     WHERE memory_fts MATCH ?"""
            params: list[Any] = [fts_query]
            if kind:
                sql += " AND m.kind=?"
                params.append(kind)
            sql += " ORDER BY bm25(memory_fts), m.updated_at DESC LIMIT ?"
            params.append(limit)
            try:
                rows = await self.db.fetch_all(sql, params)
            except sqlite3.OperationalError:
                rows = await self.db.fetch_all(
                    "SELECT * FROM memories WHERE content LIKE ? ORDER BY updated_at DESC LIMIT ?",
                    (f"%{query}%", limit),
                )
        else:
            if kind:
                rows = await self.db.fetch_all(
                    "SELECT * FROM memories WHERE kind=? ORDER BY updated_at DESC LIMIT ?",
                    (kind, limit),
                )
            else:
                rows = await self.db.fetch_all(
                    "SELECT * FROM memories ORDER BY updated_at DESC LIMIT ?", (limit,)
                )
        return [_decode(row, ("metadata_json",)) or {} for row in rows]

    async def update(self, memory_id: str, value: MemoryUpdate) -> dict[str, Any] | None:
        changes = value.model_dump(exclude_unset=True)
        if "metadata" in changes:
            changes["metadata_json"] = _json(changes.pop("metadata"))
        if "content" in changes:
            changes["content"] = changes["content"].strip()
            changes["content_hash"] = self.content_hash(changes["content"])
        if not changes:
            return await self.get(memory_id)
        changes["updated_at"] = utcnow()
        assignments = ",".join(f"{key}=?" for key in changes)
        await self.db.execute(
            f"UPDATE memories SET {assignments} WHERE id=?", (*changes.values(), memory_id)
        )
        return await self.get(memory_id)

    async def delete(self, memory_id: str) -> bool:
        return bool(await self.db.execute("DELETE FROM memories WHERE id=?", (memory_id,)))


class ProjectRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def create(self, value: ProjectCreate) -> dict[str, Any]:
        project_id, now = new_id(), utcnow()
        await self.db.execute(
            "INSERT INTO projects(id,name,description,status,created_at,updated_at) VALUES (?,?,?,'active',?,?)",
            (project_id, value.name.strip(), value.description, now, now),
        )
        return await self.db.fetch_one("SELECT * FROM projects WHERE id=?", (project_id,))  # type: ignore[return-value]

    async def list(self, limit: int = 100) -> list[dict[str, Any]]:
        return await self.db.fetch_all(
            "SELECT * FROM projects ORDER BY status, updated_at DESC LIMIT ?", (limit,)
        )

    async def get(self, project_id: str) -> dict[str, Any] | None:
        return await self.db.fetch_one("SELECT * FROM projects WHERE id=?", (project_id,))

    async def update(
        self, project_id: str, value: ProjectUpdate
    ) -> dict[str, Any] | None:
        changes = value.model_dump(exclude_unset=True)
        if not changes:
            return await self.get(project_id)
        if "name" in changes:
            changes["name"] = changes["name"].strip()
        changes["updated_at"] = utcnow()
        assignments = ",".join(f"{key}=?" for key in changes)
        await self.db.execute(
            f"UPDATE projects SET {assignments} WHERE id=?", (*changes.values(), project_id)
        )
        return await self.get(project_id)

    async def delete(self, project_id: str) -> bool:
        return bool(await self.db.execute("DELETE FROM projects WHERE id=?", (project_id,)))


class ConversationRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def ensure(self, conversation_id: str, transport: str, title: str = "") -> None:
        now = utcnow()
        await self.db.execute(
            """INSERT INTO conversations(id,title,transport,created_at,updated_at)
            VALUES (?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET updated_at=excluded.updated_at""",
            (conversation_id, title[:200], transport, now, now),
        )

    async def add_message(
        self,
        conversation_id: str,
        role: str,
        content: str,
        transport: str,
        external_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        await self.ensure(conversation_id, transport, content[:80] if role == "user" else "")
        message_id = new_id()
        await self.db.execute(
            """INSERT INTO messages
            (id,conversation_id,role,content,transport,external_id,metadata_json,created_at)
            VALUES (?,?,?,?,?,?,?,?)""",
            (
                message_id,
                conversation_id,
                role,
                content,
                transport,
                external_id,
                _json(metadata or {}),
                utcnow(),
            ),
        )
        return await self.db.fetch_one("SELECT * FROM messages WHERE id=?", (message_id,))  # type: ignore[return-value]

    async def history(self, conversation_id: str, limit: int = 30) -> list[dict[str, Any]]:
        rows = await self.db.fetch_all(
            """SELECT role,content,created_at FROM (
                SELECT role,content,created_at FROM messages WHERE conversation_id=?
                ORDER BY created_at DESC LIMIT ?
            ) ORDER BY created_at""",
            (conversation_id, limit),
        )
        return rows

    async def list(self, limit: int = 100) -> list[dict[str, Any]]:
        return await self.db.fetch_all(
            """SELECT c.id,c.title,c.transport,c.created_at,c.updated_at,
            COUNT(m.id) AS message_count
            FROM conversations c LEFT JOIN messages m ON m.conversation_id=c.id
            GROUP BY c.id ORDER BY c.updated_at DESC LIMIT ?""",
            (limit,),
        )

    async def delete(self, conversation_id: str) -> bool:
        return bool(
            await self.db.execute("DELETE FROM conversations WHERE id=?", (conversation_id,))
        )


class ReminderRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def create(self, value: ReminderCreate) -> dict[str, Any]:
        reminder_id = new_id()
        await self.db.execute(
            """INSERT INTO reminders
            (id,text,due_at,target_transport,target_user_id,status,created_at)
            VALUES (?,?,?,?,?,'scheduled',?)""",
            (
                reminder_id,
                value.text,
                value.due_at.astimezone(UTC).isoformat(),
                value.target_transport,
                value.target_user_id,
                utcnow(),
            ),
        )
        return await self.db.fetch_one("SELECT * FROM reminders WHERE id=?", (reminder_id,))  # type: ignore[return-value]

    async def due(self) -> list[dict[str, Any]]:
        return await self.db.fetch_all(
            "SELECT * FROM reminders WHERE status='scheduled' AND due_at<=? ORDER BY due_at",
            (utcnow(),),
        )

    async def delivered(self, reminder_id: str) -> None:
        await self.db.execute(
            "UPDATE reminders SET status='delivered', delivered_at=? WHERE id=?",
            (utcnow(), reminder_id),
        )

    async def get(self, reminder_id: str) -> dict[str, Any] | None:
        return await self.db.fetch_one("SELECT * FROM reminders WHERE id=?", (reminder_id,))

    async def update(
        self, reminder_id: str, value: ReminderUpdate
    ) -> dict[str, Any] | None:
        changes = value.model_dump(exclude_unset=True)
        if "due_at" in changes and changes["due_at"] is not None:
            changes["due_at"] = changes["due_at"].astimezone(UTC).isoformat()
        if not changes:
            return await self.get(reminder_id)
        assignments = ",".join(f"{key}=?" for key in changes)
        await self.db.execute(
            f"UPDATE reminders SET {assignments} WHERE id=?",
            (*changes.values(), reminder_id),
        )
        return await self.get(reminder_id)

    async def delete(self, reminder_id: str) -> bool:
        return bool(
            await self.db.execute("DELETE FROM reminders WHERE id=?", (reminder_id,))
        )


class InboxRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def enqueue(
        self, transport: str, external_id: str, sender_id: str, payload: dict[str, Any]
    ) -> tuple[dict[str, Any], bool]:
        item_id, now = new_id(), utcnow()

        def insert(connection: sqlite3.Connection) -> tuple[str, bool]:
            existing = connection.execute(
                "SELECT id FROM inbox WHERE transport=? AND external_id=?",
                (transport, external_id),
            ).fetchone()
            if existing:
                return str(existing[0]), False
            connection.execute(
                """INSERT INTO inbox
                (id,transport,external_id,sender_id,payload_json,status,
                 processing_status,delivery_status,processing_stage,next_processing_at,
                 created_at,updated_at)
                VALUES (?,?,?,?,?,'received','pending','not_applicable','received',?,?,?)""",
                (item_id, transport, external_id, sender_id, _json(payload), now, now, now),
            )
            return item_id, True

        actual_id, created = await self.db.run(insert)
        row = await self.db.fetch_one("SELECT * FROM inbox WHERE id=?", (actual_id,))
        return _decode(row, ("payload_json",)) or {}, created

    async def mark(self, item_id: str, status: str, error: str | None = None) -> None:
        processing = {
            "received": "pending",
            "pending": "pending",
            "processing": "processing",
            "processed": "completed",
            "failed": "failed",
        }.get(status)
        await self.db.execute(
            """UPDATE inbox SET status=?, attempts=attempts+1, last_error=?,
            processing_status=COALESCE(?,processing_status),
            processed_at=CASE WHEN ? IN ('completed','failed') THEN ? ELSE processed_at END,
            updated_at=?
            WHERE id=?""",
            (
                status,
                error[:2000] if error else None,
                processing,
                processing,
                utcnow(),
                utcnow(),
                item_id,
            ),
        )

    async def mark_processing(
        self, item_id: str, status: str, error: str | None = None
    ) -> None:
        legacy = {
            "pending": "pending",
            "processing": "processing",
            "completed": "processed",
            "failed": "failed",
            "cancelled": "failed",
        }.get(status, status)
        await self.db.execute(
            """UPDATE inbox SET status=?, processing_status=?, last_error=?,
            attempts=attempts+CASE WHEN ?='processing' THEN 1 ELSE 0 END,
            processed_at=CASE WHEN ? IN ('completed','failed','cancelled') THEN ? ELSE processed_at END,
            updated_at=? WHERE id=?""",
            (
                legacy,
                status,
                error[:2000] if error else None,
                status,
                status,
                utcnow(),
                utcnow(),
                item_id,
            ),
        )

    async def claim_processing(self, item_id: str) -> dict[str, Any] | None:
        now = utcnow()

        def claim(connection: sqlite3.Connection) -> dict[str, Any] | None:
            row = connection.execute(
                """SELECT * FROM inbox WHERE id=?
                AND processing_status IN ('pending','network_failed')
                AND processing_stage IN ('received','download','transcribe')""",
                (item_id,),
            ).fetchone()
            if not row:
                return None
            connection.execute(
                """UPDATE inbox SET status='processing',processing_status='processing',
                attempts=attempts+1,last_error=NULL,updated_at=? WHERE id=?""",
                (now, item_id),
            )
            return dict(
                connection.execute("SELECT * FROM inbox WHERE id=?", (item_id,)).fetchone()
            )

        return _decode(await self.db.run(claim), ("payload_json",))

    async def claim_recoverable(self) -> dict[str, Any] | None:
        now = utcnow()

        def claim(connection: sqlite3.Connection) -> dict[str, Any] | None:
            row = connection.execute(
                """SELECT id FROM inbox WHERE transport='telegram'
                AND processing_status IN ('pending','network_failed')
                AND processing_stage IN ('received','download','transcribe')
                AND COALESCE(next_processing_at,created_at)<=?
                ORDER BY created_at LIMIT 1""",
                (now,),
            ).fetchone()
            if not row:
                return None
            item_id = str(row[0])
            connection.execute(
                """UPDATE inbox SET status='processing',processing_status='processing',
                attempts=attempts+1,last_error=NULL,updated_at=? WHERE id=?""",
                (now, item_id),
            )
            return dict(
                connection.execute("SELECT * FROM inbox WHERE id=?", (item_id,)).fetchone()
            )

        return _decode(await self.db.run(claim), ("payload_json",))

    async def mark_processing_stage(
        self,
        item_id: str,
        status: str,
        stage: str,
        error: str | None = None,
        next_processing_at: str | None = None,
    ) -> None:
        legacy = {
            "pending": "pending",
            "processing": "processing",
            "network_failed": "retry_wait",
            "completed": "processed",
            "failed": "failed",
            "cancelled": "failed",
        }.get(status, status)
        await self.db.execute(
            """UPDATE inbox SET status=?,processing_status=?,processing_stage=?,
            last_error=?,next_processing_at=?,
            processed_at=CASE WHEN ? IN ('completed','failed','cancelled') THEN ? ELSE processed_at END,
            updated_at=? WHERE id=?""",
            (
                legacy,
                status,
                stage,
                error[:2000] if error else None,
                next_processing_at,
                status,
                utcnow(),
                utcnow(),
                item_id,
            ),
        )

    async def recover_interrupted_downloads(self) -> int:
        now = utcnow()

        def recover(connection: sqlite3.Connection) -> int:
            recoverable = connection.execute(
                """UPDATE inbox SET status='retry_wait',processing_status='network_failed',
                last_error='Core stopped before Telegram inference',
                next_processing_at=?,updated_at=? WHERE transport='telegram'
                AND processing_status='processing'
                AND processing_stage IN ('received','download','transcribe')""",
                (now, now),
            ).rowcount
            connection.execute(
                """UPDATE inbox SET status='failed',processing_status='failed',
                last_error='Core stopped after inference began; automatic replay was suppressed',
                processed_at=?,updated_at=? WHERE transport='telegram'
                AND processing_status='processing'
                AND processing_stage NOT IN ('received','download','transcribe')""",
                (now, now),
            )
            return recoverable

        return await self.db.run(recover)

    async def mark_delivery(self, item_id: str, status: str) -> None:
        legacy = {
            "pending": "delivery_pending",
            "delivered": "delivered",
            "failed": "delivery_failed",
            "cancelled": "delivery_cancelled",
        }.get(status, "processed")
        await self.db.execute(
            "UPDATE inbox SET status=?,delivery_status=?,updated_at=? WHERE id=?",
            (legacy, status, utcnow(), item_id),
        )

    async def counts(self) -> dict[str, int]:
        rows = await self.db.fetch_all("SELECT status,COUNT(*) AS count FROM inbox GROUP BY status")
        return {str(row["status"]): int(row["count"]) for row in rows}

    async def metrics(self) -> dict[str, Any]:
        return (
            await self.db.fetch_one(
                """SELECT COUNT(*) AS received,
                SUM(CASE WHEN processing_status='completed' THEN 1 ELSE 0 END) AS processed,
                MAX(created_at) AS last_received_at,
                MAX(processed_at) AS last_processed_at
                FROM inbox WHERE transport='telegram'"""
            )
            or {}
        )


class TelegramOutboxRepository:
    ACTIVE_STATUSES = ("pending", "sending", "retry_wait")

    def __init__(self, db: Database) -> None:
        self.db = db

    async def enqueue(
        self,
        chat_id: str,
        recipient_id: str,
        markdown_text: str,
        inbox_id: str | None = None,
    ) -> dict[str, Any]:
        outbox_id, now = new_id(), utcnow()

        def insert(connection: sqlite3.Connection) -> str:
            if inbox_id:
                existing = connection.execute(
                    "SELECT id FROM telegram_outbox WHERE inbox_id=? ORDER BY created_at LIMIT 1",
                    (inbox_id,),
                ).fetchone()
                if existing:
                    return str(existing[0])
            connection.execute(
                """INSERT INTO telegram_outbox
                (id,inbox_id,chat_id,recipient_id,markdown_text,status,next_attempt_at,
                 created_at,updated_at)
                VALUES (?,?,?,?,?,'pending',?,?,?)""",
                (
                    outbox_id,
                    inbox_id,
                    chat_id,
                    recipient_id,
                    markdown_text,
                    now,
                    now,
                    now,
                ),
            )
            if inbox_id:
                connection.execute(
                    """UPDATE inbox SET status='delivery_pending',delivery_status='pending',
                    updated_at=? WHERE id=?""",
                    (now, inbox_id),
                )
            return outbox_id

        actual_id = await self.db.run(insert)
        return await self.get(actual_id) or {}

    async def recover_interrupted(self) -> int:
        now = utcnow()
        return await self.db.execute(
            """UPDATE telegram_outbox SET status='retry_wait',next_attempt_at=?,
            last_error='Core restarted while delivery acknowledgement was pending',
            updated_at=? WHERE status='sending'""",
            (now, now),
        )

    @staticmethod
    def _decode_outbox(row: dict[str, Any] | None) -> dict[str, Any] | None:
        return _decode(row, ("telegram_message_ids_json",))

    async def get(self, outbox_id: str) -> dict[str, Any] | None:
        return self._decode_outbox(
            await self.db.fetch_one("SELECT * FROM telegram_outbox WHERE id=?", (outbox_id,))
        )

    async def claim_due(self) -> dict[str, Any] | None:
        now = utcnow()

        def claim(connection: sqlite3.Connection) -> dict[str, Any] | None:
            row = connection.execute(
                """SELECT * FROM telegram_outbox
                WHERE status IN ('pending','retry_wait') AND next_attempt_at<=?
                ORDER BY next_attempt_at,created_at LIMIT 1""",
                (now,),
            ).fetchone()
            if not row:
                return None
            changed = connection.execute(
                """UPDATE telegram_outbox SET status='sending',attempts=attempts+1,
                updated_at=? WHERE id=? AND status IN ('pending','retry_wait')""",
                (now, row["id"]),
            ).rowcount
            if not changed:
                return None
            claimed = dict(
                connection.execute(
                    "SELECT * FROM telegram_outbox WHERE id=?", (row["id"],)
                ).fetchone()
            )
            return self._decode_outbox(claimed)

        return await self.db.run(claim)

    async def record_chunk(self, outbox_id: str, message_id: int) -> None:
        def update(connection: sqlite3.Connection) -> None:
            row = connection.execute(
                """SELECT telegram_message_ids_json,delivered_chunks
                FROM telegram_outbox WHERE id=?""",
                (outbox_id,),
            ).fetchone()
            if not row:
                return
            identifiers = json.loads(row[0])
            identifiers.append(int(message_id))
            connection.execute(
                """UPDATE telegram_outbox SET telegram_message_ids_json=?,
                delivered_chunks=?,updated_at=? WHERE id=?""",
                (_json(identifiers), int(row[1]) + 1, utcnow(), outbox_id),
            )

        await self.db.run(update)

    async def delivered(self, outbox_id: str) -> None:
        now = utcnow()

        def update(connection: sqlite3.Connection) -> None:
            row = connection.execute(
                "SELECT inbox_id,attempts,telegram_message_ids_json FROM telegram_outbox WHERE id=?",
                (outbox_id,),
            ).fetchone()
            if not row:
                return
            connection.execute(
                """UPDATE telegram_outbox SET status='delivered',last_error=NULL,
                delivered_at=?,updated_at=? WHERE id=?""",
                (now, now, outbox_id),
            )
            connection.execute(
                """INSERT INTO telegram_delivery_attempts
                (id,outbox_id,attempt,status,telegram_message_ids_json,created_at)
                VALUES (?,?,?,'delivered',?,?)""",
                (new_id(), outbox_id, int(row[1]), row[2], now),
            )
            if row[0]:
                connection.execute(
                    """UPDATE inbox SET status='delivered',delivery_status='delivered',
                    updated_at=? WHERE id=?""",
                    (now, row[0]),
                )

        await self.db.run(update)

    async def failed(
        self,
        outbox_id: str,
        error: str,
        *,
        next_attempt_at: str | None,
    ) -> None:
        now = utcnow()
        safe_error = error[:2000]
        final = next_attempt_at is None

        def update(connection: sqlite3.Connection) -> None:
            row = connection.execute(
                "SELECT inbox_id,attempts,telegram_message_ids_json FROM telegram_outbox WHERE id=?",
                (outbox_id,),
            ).fetchone()
            if not row:
                return
            status = "failed" if final else "retry_wait"
            connection.execute(
                """UPDATE telegram_outbox SET status=?,last_error=?,next_attempt_at=?,
                updated_at=? WHERE id=?""",
                (status, safe_error, next_attempt_at or now, now, outbox_id),
            )
            connection.execute(
                """INSERT INTO telegram_delivery_attempts
                (id,outbox_id,attempt,status,error,telegram_message_ids_json,created_at)
                VALUES (?,?,?,?,?,?,?)""",
                (new_id(), outbox_id, int(row[1]), status, safe_error, row[2], now),
            )
            if final and row[0]:
                connection.execute(
                    """UPDATE inbox SET status='delivery_failed',delivery_status='failed',
                    updated_at=? WHERE id=?""",
                    (now, row[0]),
                )

        await self.db.run(update)

    async def retry(self, outbox_id: str) -> bool:
        return bool(
            await self.db.execute(
                """UPDATE telegram_outbox SET status='pending',next_attempt_at=?,
                last_error=NULL,updated_at=? WHERE id=? AND status IN ('failed','retry_wait')""",
                (utcnow(), utcnow(), outbox_id),
            )
        )

    async def cancel(self, outbox_id: str) -> bool:
        now = utcnow()

        def update(connection: sqlite3.Connection) -> bool:
            row = connection.execute(
                "SELECT inbox_id FROM telegram_outbox WHERE id=?", (outbox_id,)
            ).fetchone()
            if not row:
                return False
            changed = connection.execute(
                """UPDATE telegram_outbox SET status='cancelled',cancelled_at=?,updated_at=?
                WHERE id=? AND status IN ('pending','retry_wait')""",
                (now, now, outbox_id),
            ).rowcount
            if changed and row[0]:
                connection.execute(
                    """UPDATE inbox SET status='delivery_cancelled',delivery_status='cancelled',
                    updated_at=? WHERE id=?""",
                    (now, row[0]),
                )
            return bool(changed)

        return await self.db.run(update)

    async def list(self, limit: int = 100) -> list[dict[str, Any]]:
        rows = await self.db.fetch_all(
            "SELECT * FROM telegram_outbox ORDER BY created_at DESC LIMIT ?", (limit,)
        )
        return [self._decode_outbox(row) or {} for row in rows]

    async def detail(self, outbox_id: str) -> dict[str, Any] | None:
        item = await self.get(outbox_id)
        if not item:
            return None
        attempts = await self.db.fetch_all(
            """SELECT * FROM telegram_delivery_attempts WHERE outbox_id=?
            ORDER BY created_at DESC""",
            (outbox_id,),
        )
        item["delivery_attempts"] = [
            _decode(row, ("telegram_message_ids_json",)) or {} for row in attempts
        ]
        return item

    async def counts(self) -> dict[str, int]:
        rows = await self.db.fetch_all(
            "SELECT status,COUNT(*) AS count FROM telegram_outbox GROUP BY status"
        )
        return {str(row["status"]): int(row["count"]) for row in rows}

    async def metrics(self) -> dict[str, Any]:
        return (
            await self.db.fetch_one(
                """SELECT
                SUM(CASE WHEN status='delivered' THEN 1 ELSE 0 END) AS delivered,
                SUM(CASE WHEN status='failed' THEN 1 ELSE 0 END) AS failed,
                SUM(CASE WHEN status IN ('pending','sending','retry_wait') THEN 1 ELSE 0 END) AS queued,
                COALESCE(SUM(CASE WHEN attempts>1 THEN attempts-1 ELSE 0 END),0) AS retries,
                MAX(delivered_at) AS last_delivered_at
                FROM telegram_outbox"""
            )
            or {}
        )

    async def conversation_id(self, chat_id: str) -> str:
        row = await self.db.fetch_one(
            "SELECT conversation_id FROM telegram_dialogs WHERE chat_id=?", (chat_id,)
        )
        if row:
            return str(row["conversation_id"])
        return await self.new_conversation(chat_id)

    async def new_conversation(self, chat_id: str) -> str:
        conversation_id = f"telegram:{chat_id}:{new_id()}"
        await self.db.execute(
            """INSERT INTO telegram_dialogs(chat_id,conversation_id,updated_at) VALUES (?,?,?)
            ON CONFLICT(chat_id) DO UPDATE SET conversation_id=excluded.conversation_id,
            updated_at=excluded.updated_at""",
            (chat_id, conversation_id, utcnow()),
        )
        return conversation_id


class ExecutionLogRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def add(
        self,
        agent: str,
        action: str,
        status: str,
        duration_ms: int | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        safe_details = {
            key: value
            for key, value in (details or {}).items()
            if "token" not in key.casefold() and "secret" not in key.casefold()
        }
        await self.db.execute(
            """INSERT INTO execution_log
            (id,agent,action,status,duration_ms,details_json,created_at) VALUES (?,?,?,?,?,?,?)""",
            (new_id(), agent, action, status, duration_ms, _json(safe_details), utcnow()),
        )

    async def list(self, limit: int = 100) -> list[dict[str, Any]]:
        rows = await self.db.fetch_all(
            "SELECT * FROM execution_log ORDER BY created_at DESC LIMIT ?", (limit,)
        )
        return [_decode(row, ("details_json",)) or {} for row in rows]


class DocumentRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def create(
        self,
        *,
        filename: str,
        media_type: str,
        storage_path: str,
        sha256: str,
        extracted_text: str,
        source: str = "upload",
    ) -> dict[str, Any]:
        document_id = new_id()

        def insert(connection: sqlite3.Connection) -> str:
            existing = connection.execute(
                "SELECT id FROM documents WHERE sha256=?", (sha256,)
            ).fetchone()
            if existing:
                return str(existing[0])
            connection.execute(
                """INSERT INTO documents
                (id,filename,media_type,storage_path,sha256,extracted_text,status,source,created_at)
                VALUES (?,?,?,?,?,?,'indexed',?,?)""",
                (
                    document_id,
                    filename,
                    media_type,
                    storage_path,
                    sha256,
                    extracted_text,
                    source,
                    utcnow(),
                ),
            )
            return document_id

        actual_id = await self.db.run(insert)
        return await self.get(actual_id)  # type: ignore[return-value]

    async def get(self, document_id: str) -> dict[str, Any] | None:
        return await self.db.fetch_one("SELECT * FROM documents WHERE id=?", (document_id,))

    async def list(self, limit: int = 100) -> list[dict[str, Any]]:
        return await self.db.fetch_all(
            """SELECT id,filename,media_type,status,source,created_at,
            length(extracted_text) AS text_length FROM documents
            ORDER BY created_at DESC LIMIT ?""",
            (limit,),
        )

    async def search(self, query: str, limit: int = 20) -> list[dict[str, Any]]:
        tokens = [token.replace('"', "") for token in query.split() if token]
        if not tokens:
            return await self.list(limit)
        fts_query = " OR ".join(f'"{token}"*' for token in tokens)
        try:
            return await self.db.fetch_all(
                """SELECT d.id,d.filename,d.media_type,d.status,d.source,d.created_at,
                snippet(document_fts, 1, '[', ']', ' … ', 24) AS excerpt
                FROM document_fts f JOIN documents d ON d.rowid=f.rowid
                WHERE document_fts MATCH ? ORDER BY bm25(document_fts) LIMIT ?""",
                (fts_query, limit),
            )
        except sqlite3.OperationalError:
            return await self.db.fetch_all(
                """SELECT id,filename,media_type,status,source,created_at,
                substr(extracted_text,1,500) AS excerpt FROM documents
                WHERE extracted_text LIKE ? OR filename LIKE ? ORDER BY created_at DESC LIMIT ?""",
                (f"%{query}%", f"%{query}%", limit),
            )

    async def delete(self, document_id: str) -> dict[str, Any] | None:
        row = await self.get(document_id)
        if row:
            await self.db.execute("DELETE FROM documents WHERE id=?", (document_id,))
        return row
