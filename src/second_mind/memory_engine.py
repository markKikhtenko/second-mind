from __future__ import annotations

import asyncio
import hashlib
import json
import math
import re
import sqlite3
import struct
import time
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from difflib import SequenceMatcher
from typing import Any

import httpx

from .config import AppSettings, SecretStore
from .db import Database
from .llm import LMStudioProvider
from .repositories import DocumentRepository, MemoryRepository, new_id, utcnow
from .schemas import EntityCreate, EntityLinkCreate, EntityUpdate


class EmbeddingUnavailable(RuntimeError):
    pass


def _normalized_name(value: str) -> str:
    return " ".join(
        re.findall(r"[\w-]+", value.casefold().replace("ё", "е"), flags=re.UNICODE)
    )


class EmbeddingEngine:
    """OpenAI-compatible, local-only embedding adapter with Nomic preparation."""

    def __init__(
        self,
        settings: AppSettings,
        secrets: SecretStore,
        models: LMStudioProvider,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.settings = settings
        self.secrets = secrets
        self.models = models
        self.transport = transport
        self._cache: dict[str, list[float]] = {}
        self.last_error: str | None = None
        self.last_request_ms = 0

    def _headers(self) -> dict[str, str]:
        token = self.secrets.get("llm_api_token")
        return {"Authorization": f"Bearer {token}"} if token else {}

    async def resolve_model(self) -> str:
        available = [
            item
            for item in await self.models.list_models(
                base_url=self.settings.effective_embedding_base_url
            )
            if item.get("type") == "embedding"
        ]
        configured = self.settings.embedding_model
        if configured:
            match = next((item for item in available if item.get("key") == configured), None)
            if not match:
                raise EmbeddingUnavailable(
                    f"Configured embedding model '{configured}' is unavailable"
                )
            return configured
        if not available:
            raise EmbeddingUnavailable("No embedding model is available in the local Runtime")
        loaded = [item for item in available if item.get("status") == "loaded"]
        return str((loaded or available)[0]["key"])

    @staticmethod
    def prepare_text(text: str, model: str, purpose: str) -> str:
        value = " ".join(text.split())
        lowered_model = model.casefold()
        if "nomic" in lowered_model:
            prefix = "search_query: " if purpose == "query" else "search_document: "
            if not value.casefold().startswith(("search_query:", "search_document:")):
                value = prefix + value
        return value

    async def embed(
        self,
        texts: list[str],
        *,
        purpose: str = "document",
        model: str | None = None,
    ) -> tuple[str, list[list[float]], int]:
        if not texts:
            return model or self.settings.embedding_model or "", [], 0
        selected = model or await self.resolve_model()
        prepared = [self.prepare_text(text, selected, purpose) for text in texts]
        vectors: list[list[float] | None] = [None] * len(prepared)
        missing: list[tuple[int, str, str]] = []
        for index, value in enumerate(prepared):
            key = hashlib.sha256(
                f"{selected}\0{self.settings.embedding_preprocessing_version}\0{value}".encode()
            ).hexdigest()
            cached = self._cache.get(key)
            if cached is None:
                missing.append((index, key, value))
            else:
                vectors[index] = list(cached)

        started = time.perf_counter()
        batch_size = self.settings.embedding_batch_size
        for offset in range(0, len(missing), batch_size):
            batch = missing[offset : offset + batch_size]
            payload = {"model": selected, "input": [item[2] for item in batch]}
            last_error: Exception | None = None
            for attempt in range(3):
                try:
                    async with httpx.AsyncClient(
                        trust_env=False,timeout=min(self.settings.llm_timeout_seconds, 120),
                        transport=self.transport,
                    ) as client:
                        response = await client.post(
                            f"{self.settings.effective_embedding_base_url}/v1/embeddings",
                            headers=self._headers(),
                            json=payload,
                        )
                        response.raise_for_status()
                        data = response.json().get("data", [])
                    ordered = sorted(data, key=lambda item: int(item.get("index", 0)))
                    if len(ordered) != len(batch):
                        raise ValueError("Embedding Runtime returned an incomplete batch")
                    parsed: list[list[float]] = []
                    for item in ordered:
                        vector = [float(value) for value in item.get("embedding", [])]
                        if not vector or not all(math.isfinite(value) for value in vector):
                            raise ValueError("Embedding Runtime returned an invalid vector")
                        parsed.append(vector)
                    dimensions = {len(vector) for vector in parsed}
                    if len(dimensions) != 1:
                        raise ValueError("Embedding Runtime returned mixed vector dimensions")
                    for (index, key, _value), vector in zip(batch, parsed, strict=True):
                        self._cache[key] = vector
                        vectors[index] = list(vector)
                    break
                except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
                    last_error = exc
                    if attempt < 2:
                        await asyncio.sleep(0.25 * (attempt + 1))
            else:
                detail = str(last_error or "unknown error")
                if isinstance(last_error, httpx.HTTPStatusError):
                    detail = last_error.response.text[:1000]
                self.last_error = detail
                raise EmbeddingUnavailable(f"Local embedding request failed: {detail}")

        elapsed = int((time.perf_counter() - started) * 1000)
        self.last_request_ms = elapsed
        result = [vector for vector in vectors if vector is not None]
        if len(result) != len(texts):
            raise EmbeddingUnavailable("Embedding cache returned an incomplete result")
        self.last_error = None
        if len(self._cache) > 4096:
            for key in list(self._cache)[:2048]:
                self._cache.pop(key, None)
        return selected, result, elapsed

    async def check(self) -> dict[str, Any]:
        model, vectors, elapsed = await self.embed(["Second Mind index probe"], purpose="query")
        return {
            "available": True,
            "model": model,
            "dimension": len(vectors[0]),
            "elapsed_ms": elapsed,
            "base_url": self.settings.effective_embedding_base_url,
        }


class SQLiteVectorStore:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def upsert(
        self,
        *,
        owner_type: str,
        owner_id: str,
        model: str,
        vector: list[float],
        text_hash: str,
        preprocessing_version: str,
        metadata: dict[str, Any] | None = None,
        model_revision: str = "",
    ) -> None:
        if not vector or not all(math.isfinite(item) for item in vector):
            raise ValueError("Cannot store an empty or invalid embedding")
        norm = math.sqrt(sum(item * item for item in vector))
        if norm <= 0:
            raise ValueError("Cannot store a zero-norm embedding")
        blob = struct.pack(f"<{len(vector)}f", *vector)
        await self.db.execute(
            """INSERT INTO embeddings
            (owner_type,owner_id,model,model_revision,dimension,preprocessing_version,
             text_hash,vector_blob,vector_norm,indexed_at,metadata_json)
            VALUES(?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(owner_type,owner_id,model,preprocessing_version) DO UPDATE SET
            model_revision=excluded.model_revision,dimension=excluded.dimension,
            text_hash=excluded.text_hash,vector_blob=excluded.vector_blob,
            vector_norm=excluded.vector_norm,indexed_at=excluded.indexed_at,
            metadata_json=excluded.metadata_json""",
            (
                owner_type,
                owner_id,
                model,
                model_revision,
                len(vector),
                preprocessing_version,
                text_hash,
                blob,
                norm,
                utcnow(),
                json.dumps(metadata or {}, ensure_ascii=False),
            ),
        )

    async def delete(self, owner_type: str, owner_id: str) -> None:
        await self.db.execute(
            "DELETE FROM embeddings WHERE owner_type=? AND owner_id=?",
            (owner_type, owner_id),
        )

    async def search(
        self,
        vector: list[float],
        *,
        model: str,
        preprocessing_version: str,
        owner_types: tuple[str, ...] = ("memory", "document_chunk"),
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        if not vector:
            return []
        placeholders = ",".join("?" for _ in owner_types)
        rows = await self.db.fetch_all(
            f"""SELECT owner_type,owner_id,dimension,vector_blob,vector_norm,indexed_at
            FROM embeddings WHERE model=? AND preprocessing_version=? AND dimension=?
            AND owner_type IN ({placeholders})""",
            (model, preprocessing_version, len(vector), *owner_types),
        )
        query_norm = math.sqrt(sum(item * item for item in vector))
        if query_norm <= 0:
            return []
        scored: list[dict[str, Any]] = []
        for row in rows:
            blob = row["vector_blob"]
            expected = int(row["dimension"]) * 4
            if not isinstance(blob, bytes) or len(blob) != expected:
                continue
            candidate = struct.unpack(f"<{row['dimension']}f", blob)
            score = sum(left * right for left, right in zip(vector, candidate, strict=True))
            score /= query_norm * float(row["vector_norm"])
            scored.append(
                {
                    "owner_type": row["owner_type"],
                    "owner_id": row["owner_id"],
                    "score": max(-1.0, min(1.0, score)),
                    "indexed_at": row["indexed_at"],
                }
            )
        return sorted(scored, key=lambda item: item["score"], reverse=True)[:limit]

    async def integrity(self, model: str | None = None) -> dict[str, Any]:
        clauses = " WHERE model=?" if model else ""
        params: tuple[Any, ...] = (model,) if model else ()
        rows = await self.db.fetch_all(
            "SELECT owner_type,owner_id,model,dimension,length(vector_blob) AS bytes,vector_norm "
            f"FROM embeddings{clauses}",
            params,
        )
        invalid = [
            row
            for row in rows
            if int(row["bytes"] or 0) != int(row["dimension"]) * 4
            or float(row["vector_norm"] or 0) <= 0
        ]
        dimensions = sorted({int(row["dimension"]) for row in rows})
        return {
            "ok": not invalid and len(dimensions) <= 1,
            "vectors": len(rows),
            "dimensions": dimensions,
            "invalid": invalid[:100],
        }


class EntityRepository:
    RELATIONSHIP_TYPES = {
        "owns",
        "uses",
        "part_of",
        "connected_to",
        "located_in",
        "related_to",
        "depends_on",
        "belongs_to_project",
        "replaces",
        "interacts_with",
    }

    def __init__(self, db: Database) -> None:
        self.db = db

    @staticmethod
    def _decode(row: dict[str, Any] | None) -> dict[str, Any] | None:
        if row and "attributes_json" in row:
            row["attributes"] = json.loads(row.pop("attributes_json") or "{}")
        return row

    async def resolve(self, name: str, entity_type: str | None = None) -> dict[str, Any]:
        normalized = _normalized_name(name)
        params: list[Any] = [normalized, normalized]
        type_clause = ""
        if entity_type:
            type_clause = " AND e.entity_type=?"
            params.append(entity_type)
        exact = await self.db.fetch_all(
            """SELECT DISTINCT e.* FROM entities e LEFT JOIN entity_aliases a ON a.entity_id=e.id
            WHERE e.status='active' AND (e.normalized_name=? OR a.normalized_alias=?)"""
            + type_clause,
            params,
        )
        if len(exact) == 1:
            return {"match": self._decode(exact[0]), "confidence": 1.0, "ambiguous": False}
        if len(exact) > 1:
            return {
                "match": None,
                "confidence": 1.0,
                "ambiguous": True,
                "candidates": [self._decode(row) for row in exact],
            }
        rows = await self.db.fetch_all(
            "SELECT * FROM entities WHERE status='active'"
            + (" AND entity_type=?" if entity_type else "")
            + " ORDER BY updated_at DESC LIMIT 1000",
            (entity_type,) if entity_type else (),
        )
        aliases = await self.db.fetch_all(
            """SELECT a.entity_id,a.normalized_alias FROM entity_aliases a
            JOIN entities e ON e.id=a.entity_id WHERE e.status='active'"""
            + (" AND e.entity_type=?" if entity_type else ""),
            (entity_type,) if entity_type else (),
        )
        by_entity: dict[str, list[str]] = {}
        for alias in aliases:
            by_entity.setdefault(str(alias["entity_id"]), []).append(alias["normalized_alias"])
        scored: list[tuple[float, dict[str, Any]]] = []
        for row in rows:
            names = [row["normalized_name"], *by_entity.get(str(row["id"]), [])]
            score = max(SequenceMatcher(None, normalized, candidate).ratio() for candidate in names)
            if score >= 0.78:
                scored.append((score, row))
        scored.sort(key=lambda item: item[0], reverse=True)
        if not scored or scored[0][0] < 0.9:
            return {
                "match": None,
                "confidence": scored[0][0] if scored else 0.0,
                "ambiguous": False,
                "candidates": [self._decode(row) for _score, row in scored[:5]],
            }
        if len(scored) > 1 and scored[0][0] - scored[1][0] < 0.05:
            return {
                "match": None,
                "confidence": scored[0][0],
                "ambiguous": True,
                "candidates": [self._decode(row) for _score, row in scored[:5]],
            }
        return {
            "match": self._decode(scored[0][1]),
            "confidence": scored[0][0],
            "ambiguous": False,
        }

    async def create(self, value: EntityCreate) -> dict[str, Any]:
        resolved = await self.resolve(value.name, value.entity_type)
        if resolved.get("match") and float(resolved.get("confidence", 0)) >= 0.98:
            existing = await self.get(str(resolved["match"]["id"]))
            if existing:
                return existing
        entity_id, now = new_id(), utcnow()

        def insert(connection: sqlite3.Connection) -> None:
            connection.execute(
                """INSERT INTO entities
                (id,name,normalized_name,entity_type,description,attributes_json,status,
                 confidence,created_at,updated_at) VALUES(?,?,?,?,?,?,'active',?,?,?)""",
                (
                    entity_id,
                    value.name.strip(),
                    _normalized_name(value.name),
                    value.entity_type,
                    value.description,
                    json.dumps(value.attributes, ensure_ascii=False),
                    value.confidence,
                    now,
                    now,
                ),
            )
            aliases = [value.name, *value.aliases]
            for alias in dict.fromkeys(item.strip() for item in aliases if item.strip()):
                connection.execute(
                    """INSERT OR IGNORE INTO entity_aliases
                    (id,entity_id,alias,normalized_alias,source,confidence,created_at)
                    VALUES(?,?,?,?,'user',1.0,?)""",
                    (new_id(), entity_id, alias, _normalized_name(alias), now),
                )

        await self.db.run(insert)
        result = await self.get(entity_id)
        if result is None:
            raise RuntimeError("Entity was not created")
        return result

    async def get(self, entity_id: str) -> dict[str, Any] | None:
        entity = self._decode(
            await self.db.fetch_one("SELECT * FROM entities WHERE id=?", (entity_id,))
        )
        if not entity:
            return None
        entity["aliases"] = [
            row["alias"]
            for row in await self.db.fetch_all(
                "SELECT alias FROM entity_aliases WHERE entity_id=? ORDER BY alias",
                (entity_id,),
            )
        ]
        entity["memories"] = await self.db.fetch_all(
            """SELECT m.id,m.kind,m.content,m.status,m.source,m.updated_at,me.role
            FROM memory_entities me JOIN memories m ON m.id=me.memory_id
            WHERE me.entity_id=? ORDER BY m.updated_at DESC LIMIT 200""",
            (entity_id,),
        )
        entity["relationships"] = await self.db.fetch_all(
            """SELECT r.*,s.name AS source_name,t.name AS target_name
            FROM entity_relationships r JOIN entities s ON s.id=r.source_entity_id
            JOIN entities t ON t.id=r.target_entity_id
            WHERE (r.source_entity_id=? OR r.target_entity_id=?) AND r.status='current'
            ORDER BY r.updated_at DESC""",
            (entity_id, entity_id),
        )
        entity["documents"] = await self.db.fetch_all(
            """SELECT d.id,d.filename,d.media_type,d.created_at FROM document_entities de
            JOIN documents d ON d.id=de.document_id WHERE de.entity_id=?""",
            (entity_id,),
        )
        entity["tasks"] = await self.db.fetch_all(
            """SELECT t.id,t.title,t.status,t.due_at,t.due_date FROM task_entities te
            JOIN tasks t ON t.id=te.task_id WHERE te.entity_id=?""",
            (entity_id,),
        )
        history = await self.db.fetch_all(
            """SELECT id,version,snapshot_json,changed_at,change_reason FROM entity_versions
            WHERE entity_id=? ORDER BY changed_at DESC""",
            (entity_id,),
        )
        for item in history:
            snapshot = json.loads(item.pop("snapshot_json") or "{}")
            snapshot["attributes"] = json.loads(snapshot.pop("attributes_json", "{}") or "{}")
            item["snapshot"] = snapshot
        entity["history"] = history
        return entity

    async def search(
        self, query: str = "", entity_type: str | None = None, limit: int = 100
    ) -> list[dict[str, Any]]:
        clauses = ["e.status<>'merged'"]
        params: list[Any] = []
        if query.strip():
            normalized = _normalized_name(query)
            clauses.append(
                "(e.normalized_name LIKE ? OR EXISTS(SELECT 1 FROM entity_aliases a "
                "WHERE a.entity_id=e.id AND a.normalized_alias LIKE ?))"
            )
            params.extend((f"%{normalized}%", f"%{normalized}%"))
        if entity_type:
            clauses.append("e.entity_type=?")
            params.append(entity_type)
        rows = await self.db.fetch_all(
            "SELECT e.* FROM entities e WHERE "
            + " AND ".join(clauses)
            + " ORDER BY e.updated_at DESC LIMIT ?",
            (*params, limit),
        )
        return [self._decode(row) or {} for row in rows]

    async def update(self, entity_id: str, value: EntityUpdate) -> dict[str, Any] | None:
        changes = value.model_dump(exclude_unset=True)
        aliases = changes.pop("aliases", None)
        reason = changes.pop("change_reason", None) or "update"
        if "attributes" in changes:
            changes["attributes_json"] = json.dumps(
                changes.pop("attributes") or {}, ensure_ascii=False
            )
        if "name" in changes:
            changes["name"] = changes["name"].strip()
            changes["normalized_name"] = _normalized_name(changes["name"])

        def mutate(connection: sqlite3.Connection) -> bool:
            row = connection.execute("SELECT * FROM entities WHERE id=?", (entity_id,)).fetchone()
            if not row:
                return False
            version = int(
                connection.execute(
                    "SELECT COUNT(*) FROM entity_versions WHERE entity_id=?", (entity_id,)
                ).fetchone()[0]
            ) + 1
            connection.execute(
                """INSERT INTO entity_versions
                (id,entity_id,version,snapshot_json,changed_at,change_reason)
                VALUES(?,?,?,?,?,?)""",
                (new_id(), entity_id, version, json.dumps(dict(row), ensure_ascii=False), utcnow(), reason),
            )
            if changes:
                changes["updated_at"] = utcnow()
                connection.execute(
                    f"UPDATE entities SET {','.join(f'{key}=?' for key in changes)} WHERE id=?",
                    (*changes.values(), entity_id),
                )
            if aliases is not None:
                current_name = str(changes.get("name") or row["name"])
                connection.execute("DELETE FROM entity_aliases WHERE entity_id=?", (entity_id,))
                for alias in dict.fromkeys([current_name, *aliases]):
                    alias = alias.strip()
                    if alias:
                        connection.execute(
                            """INSERT INTO entity_aliases
                            (id,entity_id,alias,normalized_alias,created_at) VALUES(?,?,?,?,?)""",
                            (new_id(), entity_id, alias, _normalized_name(alias), utcnow()),
                        )
            return True

        if not await self.db.run(mutate):
            return None
        return await self.get(entity_id)

    async def link(self, value: EntityLinkCreate) -> dict[str, Any]:
        if value.relationship_type not in self.RELATIONSHIP_TYPES:
            allowed = ", ".join(sorted(self.RELATIONSHIP_TYPES))
            raise ValueError(f"Unsupported relationship type; use one of: {allowed}")
        if value.source_entity_id == value.target_entity_id:
            raise ValueError("An entity cannot be linked to itself")
        relationship_id, now = new_id(), utcnow()
        await self.db.execute(
            """INSERT INTO entity_relationships
            (id,source_entity_id,target_entity_id,relationship_type,description,
             source_memory_id,confidence,status,created_at,updated_at)
            VALUES(?,?,?,?,?,?,?,'current',?,?)
            ON CONFLICT(source_entity_id,target_entity_id,relationship_type) DO UPDATE SET
            description=excluded.description,source_memory_id=excluded.source_memory_id,
            confidence=excluded.confidence,status='current',updated_at=excluded.updated_at""",
            (
                relationship_id,
                value.source_entity_id,
                value.target_entity_id,
                value.relationship_type,
                value.description,
                value.source_memory_id,
                value.confidence,
                now,
                now,
            ),
        )
        row = await self.db.fetch_one(
            """SELECT * FROM entity_relationships WHERE source_entity_id=?
            AND target_entity_id=? AND relationship_type=?""",
            (value.source_entity_id, value.target_entity_id, value.relationship_type),
        )
        if row is None:
            raise RuntimeError("Relationship was not created")
        return row

    async def graph(
        self,
        entity_id: str | None = None,
        depth: int = 1,
        limit: int = 200,
        entity_type: str | None = None,
        relationship_type: str | None = None,
    ) -> dict[str, Any]:
        depth = max(1, min(depth, 3))
        if not entity_id:
            nodes = await self.db.fetch_all(
                """SELECT e.*,COUNT(r.id) AS degree FROM entities e
                LEFT JOIN entity_relationships r ON r.status='current' AND
                (r.source_entity_id=e.id OR r.target_entity_id=e.id)
                WHERE e.status='active'"""
                + (" AND e.entity_type=?" if entity_type else "")
                + " GROUP BY e.id ORDER BY degree DESC,e.updated_at DESC LIMIT ?",
                (entity_type, min(limit, 100)) if entity_type else (min(limit, 100),),
            )
            ids = {row["id"] for row in nodes}
        else:
            ids = {entity_id}
            frontier = {entity_id}
            for _ in range(depth):
                if not frontier or len(ids) >= limit:
                    break
                placeholders = ",".join("?" for _ in frontier)
                rows = await self.db.fetch_all(
                    f"""SELECT source_entity_id,target_entity_id FROM entity_relationships
                    WHERE status='current' AND (source_entity_id IN ({placeholders})
                    OR target_entity_id IN ({placeholders})) LIMIT ?""",
                    (*frontier, *frontier, limit * 2),
                )
                found = {
                    str(value)
                    for row in rows
                    for value in (row["source_entity_id"], row["target_entity_id"])
                }
                frontier = found - ids
                ids.update(found)
            placeholders = ",".join("?" for _ in ids)
            nodes = await self.db.fetch_all(
                f"SELECT * FROM entities WHERE id IN ({placeholders}) LIMIT ?", (*ids, limit)
            )
            if entity_type:
                nodes = [row for row in nodes if row.get("entity_type") == entity_type]
                ids = {row["id"] for row in nodes}
        if not ids:
            return {"nodes": [], "edges": []}
        placeholders = ",".join("?" for _ in ids)
        edges = await self.db.fetch_all(
            f"""SELECT * FROM entity_relationships WHERE status='current'
            AND source_entity_id IN ({placeholders}) AND target_entity_id IN ({placeholders})
            {"AND relationship_type=?" if relationship_type else ""}
            LIMIT ?""",
            (*ids, *ids, relationship_type, limit * 3)
            if relationship_type
            else (*ids, *ids, limit * 3),
        )
        return {
            "nodes": [self._decode(row) or {} for row in nodes],
            "edges": edges,
        }

    async def merge(self, source_id: str, target_id: str) -> dict[str, Any] | None:
        if source_id == target_id:
            raise ValueError("Source and target entities must differ")

        def mutate(connection: sqlite3.Connection) -> bool:
            source = connection.execute("SELECT * FROM entities WHERE id=?", (source_id,)).fetchone()
            target = connection.execute("SELECT * FROM entities WHERE id=?", (target_id,)).fetchone()
            if not source or not target:
                return False
            connection.execute(
                """INSERT OR IGNORE INTO entity_aliases
                (id,entity_id,alias,normalized_alias,source,confidence,created_at)
                SELECT lower(hex(randomblob(16))),?,alias,normalized_alias,source,confidence,created_at
                FROM entity_aliases WHERE entity_id=?""",
                (target_id, source_id),
            )
            for table, owner in (
                ("memory_entities", "memory_id"),
                ("document_entities", "document_id"),
                ("task_entities", "task_id"),
            ):
                extra = ",role,confidence" if table == "memory_entities" else ""
                connection.execute(
                    f"INSERT OR IGNORE INTO {table}({owner},entity_id{extra}) "
                    f"SELECT {owner},?{extra} FROM {table} WHERE entity_id=?",
                    (target_id, source_id),
                )
                connection.execute(f"DELETE FROM {table} WHERE entity_id=?", (source_id,))
            relationships = connection.execute(
                """SELECT * FROM entity_relationships
                WHERE source_entity_id=? OR target_entity_id=?""",
                (source_id, source_id),
            ).fetchall()
            for relation in relationships:
                row = dict(relation)
                left = target_id if row["source_entity_id"] == source_id else row["source_entity_id"]
                right = target_id if row["target_entity_id"] == source_id else row["target_entity_id"]
                if left != right:
                    connection.execute(
                        """INSERT OR IGNORE INTO entity_relationships
                        (id,source_entity_id,target_entity_id,relationship_type,description,
                         source_memory_id,confidence,status,created_at,updated_at)
                        VALUES(?,?,?,?,?,?,?,?,?,?)""",
                        (
                            new_id(), left, right, row["relationship_type"], row["description"],
                            row["source_memory_id"], row["confidence"], row["status"],
                            row["created_at"], utcnow(),
                        ),
                    )
            connection.execute(
                "DELETE FROM entity_relationships WHERE source_entity_id=? OR target_entity_id=?",
                (source_id, source_id),
            )
            connection.execute(
                "UPDATE entities SET status='merged',merged_into=?,updated_at=? WHERE id=?",
                (target_id, utcnow(), source_id),
            )
            return True

        if not await self.db.run(mutate):
            return None
        return await self.get(target_id)

    async def split_alias(
        self,
        entity_id: str,
        alias: str,
        *,
        new_name: str | None = None,
        entity_type: str | None = None,
    ) -> dict[str, Any] | None:
        normalized = _normalized_name(alias)
        new_id_value, now = new_id(), utcnow()

        def mutate(connection: sqlite3.Connection) -> bool:
            source = connection.execute(
                "SELECT * FROM entities WHERE id=? AND status='active'", (entity_id,)
            ).fetchone()
            alias_row = connection.execute(
                """SELECT * FROM entity_aliases WHERE entity_id=? AND normalized_alias=?""",
                (entity_id, normalized),
            ).fetchone()
            if not source or not alias_row:
                return False
            name = (new_name or alias).strip()
            connection.execute(
                """INSERT INTO entities
                (id,name,normalized_name,entity_type,description,attributes_json,status,
                 confidence,created_at,updated_at) VALUES(?,?,?,?,?,'{}','active',1.0,?,?)""",
                (
                    new_id_value,
                    name,
                    _normalized_name(name),
                    entity_type or source["entity_type"],
                    "",
                    now,
                    now,
                ),
            )
            connection.execute(
                "DELETE FROM entity_aliases WHERE id=?", (alias_row["id"],)
            )
            connection.execute(
                """INSERT INTO entity_aliases
                (id,entity_id,alias,normalized_alias,source,confidence,created_at)
                VALUES(?,?,?,?,?,1.0,?)""",
                (new_id(), new_id_value, alias, normalized, "manual_split", now),
            )
            connection.execute(
                "UPDATE entities SET updated_at=? WHERE id=?", (now, entity_id)
            )
            return True

        if not await self.db.run(mutate):
            return None
        return await self.get(new_id_value)


class MemoryEngine:
    """Coordinates persistent indexing, hybrid retrieval, RAG provenance and maintenance."""

    def __init__(
        self,
        db: Database,
        settings: AppSettings,
        embeddings: EmbeddingEngine,
        vectors: SQLiteVectorStore,
        memories: MemoryRepository,
        documents: DocumentRepository,
        entities: EntityRepository,
        *,
        model_lock: asyncio.Lock | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.embeddings = embeddings
        self.vectors = vectors
        self.memories = memories
        self.documents = documents
        self.entities = entities
        self.model_lock = model_lock or asyncio.Lock()
        self._worker: asyncio.Task[None] | None = None
        self._wake = asyncio.Event()
        self._stopping = False
        self.last_indexed_at: str | None = None
        self.last_consolidated_at: str | None = None
        self._last_consolidation_monotonic = time.monotonic()

    def start(self) -> None:
        if self._worker and not self._worker.done():
            return
        self._stopping = False
        self._worker = asyncio.create_task(self._run_worker(), name="memory-embedding-index")

    async def stop(self) -> None:
        self._stopping = True
        self._wake.set()
        if self._worker and not self._worker.done():
            self._worker.cancel()
            with suppress(asyncio.CancelledError):
                await self._worker

    async def _run_worker(self) -> None:
        await asyncio.sleep(1)
        while not self._stopping:
            if self.settings.embedding_auto_index and not self.settings.embedding_index_paused:
                await self.process_pending(self.settings.embedding_batch_size)
            if (
                self.settings.memory_consolidation_enabled
                and not self.model_lock.locked()
                and time.monotonic() - self._last_consolidation_monotonic >= 6 * 3600
            ):
                if not await self.db.fetch_one("SELECT 1 FROM autonomy_settings WHERE stopped=1"):
                    await self.consolidate()
                self._last_consolidation_monotonic = time.monotonic()
            self._wake.clear()
            with suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), timeout=3)

    async def _source(self, owner_type: str, owner_id: str) -> dict[str, Any] | None:
        if owner_type == "memory":
            row = await self.db.fetch_one("SELECT * FROM memories WHERE id=?", (owner_id,))
            if not row or row.get("status") == "archived":
                return None
            row["owner_type"] = "memory"
            row["owner_id"] = owner_id
            return row
        if owner_type == "document_chunk":
            row = await self.db.fetch_one(
                """SELECT c.*,d.filename,d.source AS document_source,d.id AS source_ref
                FROM document_chunks c JOIN documents d ON d.id=c.document_id WHERE c.id=?""",
                (owner_id,),
            )
            if row:
                row["owner_type"] = "document_chunk"
                row["owner_id"] = owner_id
            return row
        return None

    async def process_pending(self, limit: int | None = None) -> dict[str, Any]:
        if not self.settings.embedding_model:
            return {"processed": 0, "failed": 0, "reason": "embedding model disabled"}
        limit = limit or self.settings.embedding_batch_size
        now = utcnow()
        jobs = await self.db.fetch_all(
            """SELECT * FROM embedding_jobs WHERE status IN ('pending','error')
            AND next_attempt_at<=? AND attempts<5 ORDER BY created_at LIMIT ?""",
            (now, limit),
        )
        if not jobs:
            return {"processed": 0, "failed": 0}
        sources: list[tuple[dict[str, Any], dict[str, Any]]] = []
        for job in jobs:
            source = await self._source(job["owner_type"], job["owner_id"])
            if source is None:
                await self.vectors.delete(job["owner_type"], job["owner_id"])
                await self.db.execute(
                    "DELETE FROM embedding_jobs WHERE owner_type=? AND owner_id=?",
                    (job["owner_type"], job["owner_id"]),
                )
                continue
            sources.append((job, source))
        if not sources:
            return {"processed": 0, "failed": 0}
        for job, _source in sources:
            await self.db.execute(
                """UPDATE embedding_jobs SET status='processing',attempts=attempts+1,
                updated_at=? WHERE owner_type=? AND owner_id=?""",
                (utcnow(), job["owner_type"], job["owner_id"]),
            )
        try:
            texts = [str(source["content"]) for _job, source in sources]
            async with self.model_lock:
                model, vectors, elapsed = await self.embeddings.embed(texts, purpose="document")
            for (job, source), vector in zip(sources, vectors, strict=True):
                text_hash = hashlib.sha256(str(source["content"]).encode("utf-8")).hexdigest()
                await self.vectors.upsert(
                    owner_type=job["owner_type"],
                    owner_id=job["owner_id"],
                    model=model,
                    vector=vector,
                    text_hash=text_hash,
                    preprocessing_version=self.settings.embedding_preprocessing_version,
                    metadata={"embedding_ms": elapsed, "source_ref": source.get("source_ref")},
                )
                await self.db.execute(
                    """UPDATE embedding_jobs SET status='completed',last_error=NULL,updated_at=?
                    WHERE owner_type=? AND owner_id=?""",
                    (utcnow(), job["owner_type"], job["owner_id"]),
                )
            self.last_indexed_at = utcnow()
            return {"processed": len(sources), "failed": 0, "embedding_ms": elapsed}
        except Exception as exc:
            retry_at = (datetime.now(UTC) + timedelta(seconds=30)).isoformat()
            for job, _source in sources:
                await self.db.execute(
                    """UPDATE embedding_jobs SET status='error',last_error=?,next_attempt_at=?,
                    updated_at=? WHERE owner_type=? AND owner_id=?""",
                    (str(exc)[:2000], retry_at, utcnow(), job["owner_type"], job["owner_id"]),
                )
            return {"processed": 0, "failed": len(sources), "error": str(exc)}

    async def reindex(self) -> dict[str, Any]:
        # A controlled full reindex is also the cleanup boundary for vectors made by a
        # previous model or preprocessing revision. They must never silently accumulate or
        # become interchangeable with the selected index.
        await self.db.execute("DELETE FROM embeddings")
        now = utcnow()

        def enqueue(connection: sqlite3.Connection) -> None:
            connection.execute(
                """INSERT INTO embedding_jobs
                (owner_type,owner_id,status,attempts,next_attempt_at,last_error,created_at,updated_at)
                SELECT 'memory',id,'pending',0,?,NULL,?,? FROM memories WHERE status<>'archived'
                ON CONFLICT(owner_type,owner_id) DO UPDATE SET status='pending',attempts=0,
                next_attempt_at=excluded.next_attempt_at,last_error=NULL,updated_at=excluded.updated_at""",
                (now, now, now),
            )
            connection.execute(
                """INSERT INTO embedding_jobs
                (owner_type,owner_id,status,attempts,next_attempt_at,last_error,created_at,updated_at)
                SELECT 'document_chunk',id,'pending',0,?,NULL,?,? FROM document_chunks
                ON CONFLICT(owner_type,owner_id) DO UPDATE SET status='pending',attempts=0,
                next_attempt_at=excluded.next_attempt_at,last_error=NULL,updated_at=excluded.updated_at""",
                (now, now, now),
            )

        await self.db.run(enqueue)
        self._wake.set()
        return await self.index_status()

    async def cancel_pending(self) -> dict[str, Any]:
        cancelled = await self.db.execute(
            """UPDATE embedding_jobs SET status='cancelled',updated_at=?
            WHERE status IN ('pending','error')""",
            (utcnow(),),
        )
        return {"cancelled": cancelled, **await self.index_status()}

    async def index_status(self) -> dict[str, Any]:
        counts = await self.db.fetch_all(
            "SELECT status,COUNT(*) AS count FROM embedding_jobs GROUP BY status"
        )
        queue = {str(row["status"]): int(row["count"]) for row in counts}
        model = self.settings.embedding_model
        vectors = await self.db.fetch_one(
            """SELECT COUNT(*) AS count,MIN(dimension) AS min_dimension,
            MAX(dimension) AS max_dimension,MAX(indexed_at) AS last_indexed
            FROM embeddings WHERE model=? AND preprocessing_version=?""",
            (model or "", self.settings.embedding_preprocessing_version),
        )
        errors = await self.db.fetch_all(
            """SELECT owner_type,owner_id,last_error,attempts,updated_at FROM embedding_jobs
            WHERE status='error' ORDER BY updated_at DESC LIMIT 20"""
        )
        count = int((vectors or {}).get("count") or 0)
        minimum = (vectors or {}).get("min_dimension")
        maximum = (vectors or {}).get("max_dimension")
        return {
            "model": model,
            "preprocessing_version": self.settings.embedding_preprocessing_version,
            "enabled": bool(model),
            "paused": self.settings.embedding_index_paused,
            "indexed": count,
            "dimension": minimum if minimum == maximum else None,
            "compatible": not count or minimum == maximum,
            "pending": queue.get("pending", 0),
            "processing": queue.get("processing", 0),
            "errors": queue.get("error", 0),
            "last_indexed": (vectors or {}).get("last_indexed") or self.last_indexed_at,
            "recent_errors": errors,
        }

    @staticmethod
    def should_retrieve(text: str) -> bool:
        normalized = " ".join(text.casefold().split())
        if not normalized or normalized in {
            "привет",
            "здравствуй",
            "добрый день",
            "спасибо",
            "hello",
            "hi",
            "thanks",
        }:
            return False
        if normalized.startswith(("/task", "/задача", "/confirm", "/deny")):
            return False
        task_only = any(
            token in normalized for token in ("создай задачу", "добавь задачу", "закрой задачу")
        )
        memory_signal = any(
            token in normalized
            for token in (
                "мой",
                "моя",
                "мои",
                "у меня",
                "помнишь",
                "раньше",
                "проект",
                "устройство",
                "документ",
                "сеть",
                "сервер",
                "роутер",
                "what do you know",
                "my ",
            )
        )
        return not task_only or memory_signal

    async def _record(self, owner_type: str, owner_id: str) -> dict[str, Any] | None:
        source = await self._source(owner_type, owner_id)
        if source is None:
            return None
        if owner_type == "memory":
            return {
                "owner_type": owner_type,
                "id": owner_id,
                "content": source["content"],
                "kind": source["kind"],
                "status": source["status"],
                "source": source["source"],
                "source_type": source["source"],
                "source_ref": source["source_ref"],
                "category": source.get("category"),
                "confidence": float(source["confidence"]),
                "valid_from": source.get("valid_from"),
                "valid_to": source.get("valid_to"),
                "occurred_at": source.get("occurred_at"),
                "created_at": source.get("created_at"),
                "importance": float(source["importance"]),
                "updated_at": source["updated_at"],
            }
        return {
            "owner_type": owner_type,
            "id": owner_id,
            "content": source["content"],
            "kind": "document_chunk",
            "status": "current",
            "source": source.get("filename") or "document",
            "source_type": "document",
            "source_ref": source.get("document_id"),
            "category": "document",
            "provenance": json.loads(source.get("metadata_json") or "{}"),
            "created_at": source.get("created_at"),
            "page_number": source.get("page_number"),
            "section": source.get("section"),
            "importance": 0.5,
            "updated_at": source["updated_at"],
        }

    async def hybrid_search(
        self,
        query: str,
        *,
        limit: int | None = None,
        kinds: list[str] | None = None,
        category: str | None = None,
        entity_id: str | None = None,
        source: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        include_documents: bool = True,
    ) -> dict[str, Any]:
        started = time.perf_counter()
        query = query.strip()
        if not query:
            return {"query": query, "mode": "lexical", "results": [], "metrics": {}}
        limit = limit or self.settings.rag_top_k
        candidate_limit = max(limit * 5, 30)
        rankings: list[tuple[str, float, list[tuple[str, str]]]] = []

        memory_rows = await self.memories.search(
            query,
            limit=candidate_limit,
            entity_id=entity_id,
            category=category,
            source=source,
            date_from=date_from,
            date_to=date_to,
        )
        if kinds:
            memory_rows = [row for row in memory_rows if row.get("kind") in kinds]
        rankings.append(
            ("fts", 1.6, [("memory", str(row["id"])) for row in memory_rows])
        )
        if include_documents:
            chunk_rows = await self.documents.search_chunks(query, candidate_limit)
            rankings.append(
                (
                    "document_fts",
                    1.4,
                    [("document_chunk", str(row["id"])) for row in chunk_rows],
                )
            )

        exact_memories = await self.db.fetch_all(
            """SELECT id FROM memories m WHERE status<>'archived' AND normalized_content LIKE ?"""
            + (
                " AND EXISTS(SELECT 1 FROM memory_entities me WHERE me.memory_id=m.id AND me.entity_id=?)"
                if entity_id
                else ""
            )
            + " ORDER BY importance DESC,updated_at DESC LIMIT ?",
            (f"%{MemoryRepository.normalize_content(query)}%", entity_id, candidate_limit)
            if entity_id
            else (f"%{MemoryRepository.normalize_content(query)}%", candidate_limit),
        )
        rankings.append(
            ("exact", 3.0, [("memory", str(row["id"])) for row in exact_memories])
        )

        lexical_pool = await self.db.fetch_all(
            """SELECT id,content FROM memories WHERE status<>'archived'
            ORDER BY importance DESC,updated_at DESC LIMIT 2000"""
        )
        query_tokens = MemoryRepository.meaning_tokens(query)
        lexical_scored: list[tuple[float, str]] = []
        for row in lexical_pool:
            tokens = MemoryRepository.meaning_tokens(str(row["content"]))
            overlap = len(query_tokens & tokens)
            token_score = overlap / max(1, len(query_tokens | tokens))
            phrase = SequenceMatcher(
                None,
                MemoryRepository.normalize_content(query),
                MemoryRepository.normalize_content(str(row["content"])),
            ).ratio()
            score = token_score * 0.75 + phrase * 0.25
            if score >= 0.12:
                lexical_scored.append((score, str(row["id"])))
        lexical_scored.sort(reverse=True)
        rankings.append(
            (
                "lexical",
                1.0,
                [("memory", owner_id) for _score, owner_id in lexical_scored[:candidate_limit]],
            )
        )

        entity_matches = await self.entities.search(query, limit=20)
        if entity_matches:
            placeholders = ",".join("?" for _ in entity_matches)
            linked = await self.db.fetch_all(
                f"""SELECT memory_id FROM memory_entities WHERE entity_id IN ({placeholders})
                LIMIT ?""",
                (*[row["id"] for row in entity_matches], candidate_limit),
            )
            rankings.append(
                ("entity", 1.8, [("memory", str(row["memory_id"])) for row in linked])
            )

        embedding_ms = 0
        mode = "lexical"
        embedding_error: str | None = None
        if self.settings.embedding_model and not self.settings.embedding_index_paused:
            try:
                async with self.model_lock:
                    model, vectors, embedding_ms = await self.embeddings.embed(
                        [query], purpose="query"
                    )
                vector_rows = await self.vectors.search(
                    vectors[0],
                    model=model,
                    preprocessing_version=self.settings.embedding_preprocessing_version,
                    owner_types=("memory", "document_chunk")
                    if include_documents
                    else ("memory",),
                    limit=candidate_limit,
                )
                rankings.append(
                    (
                        "vector",
                        2.2,
                        [
                            (str(row["owner_type"]), str(row["owner_id"]))
                            for row in vector_rows
                            if float(row["score"]) > 0
                        ],
                    )
                )
                mode = "hybrid"
            except Exception as exc:
                embedding_error = str(exc)

        fused: dict[tuple[str, str], dict[str, Any]] = {}
        for channel, weight, ranking in rankings:
            for rank, key in enumerate(ranking, 1):
                item = fused.setdefault(key, {"rrf": 0.0, "channels": []})
                item["rrf"] += weight / (60 + rank)
                item["channels"].append(channel)
        results: list[dict[str, Any]] = []
        for (owner_type, owner_id), score in fused.items():
            record = await self._record(owner_type, owner_id)
            if not record:
                continue
            if kinds and owner_type == "memory" and record["kind"] not in kinds:
                continue
            if category and record.get("category") != category:
                continue
            if source and record.get("source_type") != source:
                continue
            record_date = str(record.get("occurred_at") or record.get("created_at") or "")[:10]
            if date_from and record_date < date_from:
                continue
            if date_to and record_date > date_to:
                continue
            if entity_id:
                if owner_type == "memory":
                    linked = await self.db.fetch_one(
                        "SELECT 1 AS linked FROM memory_entities WHERE memory_id=? AND entity_id=?",
                        (owner_id, entity_id),
                    )
                else:
                    linked = await self.db.fetch_one(
                        "SELECT 1 AS linked FROM document_entities WHERE document_id=? AND entity_id=?",
                        (record.get("source_ref"), entity_id),
                    )
                if not linked:
                    continue
            lifecycle_weight = {
                "current": 0.004,
                "needs_clarification": -0.001,
                "outdated": -0.004,
            }.get(str(record.get("status")), 0.0)
            record["score"] = (
                float(score["rrf"])
                + float(record["importance"]) * 0.002
                + lifecycle_weight
            )
            record["channels"] = score["channels"]
            results.append(record)
        results.sort(key=lambda item: (item["score"], item["updated_at"]), reverse=True)
        search_ms = int((time.perf_counter() - started) * 1000)
        return {
            "query": query,
            "mode": mode,
            "results": results[:limit],
            "metrics": {
                "embedding_ms": embedding_ms,
                "search_ms": search_ms,
                "found": len(results),
                "returned": min(limit, len(results)),
            },
            "embedding_error": embedding_error,
        }

    async def retrieve(
        self, query: str, *, conversation_id: str | None = None, transient: str=""
    ) -> dict[str, Any]:
        started = time.perf_counter()
        search = await self.hybrid_search(query+" "+transient if transient else query)
        sources: list[dict[str, Any]] = []
        blocks: list[str] = []
        used = 0
        budget = self.settings.rag_context_chars
        for index, result in enumerate(search["results"], 1):
            if result.get("owner_type")=="memory" and (
                result.get("status") in ("outdated","archived")
                or (result.get("valid_to") and result["valid_to"]<=utcnow())
                or (result.get("valid_from") and result["valid_from"]>utcnow())
            ):
                continue
            content = str(result["content"]).strip()
            source = {
                key: result.get(key)
                for key in (
                    "owner_type",
                    "id",
                    "kind",
                    "source",
                    "source_ref",
                    "page_number",
                    "provenance",
                    "section",
                    "status",
                    "score",
                    "channels",
                )
                if result.get(key) is not None
            }
            block = (
                f"[{index}] type={source.get('kind')}; source={source.get('source')}; "
                f"source_ref={source.get('source_ref')}; status={source.get('status', 'current')}\n"
                f"{content}"
            )
            if used + len(block) > budget:
                remaining = budget - used
                if remaining < 300:
                    break
                block = block[:remaining]
            blocks.append(block)
            sources.append(source)
            used += len(block)
        context = "\n\n".join(blocks)
        retrieval_id = new_id()
        context_ms = int((time.perf_counter() - started) * 1000)
        await self.db.execute(
            """INSERT INTO retrieval_runs
            (id,conversation_id,query,mode,results_json,context_text,result_count,used_count,
             context_chars,embedding_ms,search_ms,context_ms,created_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                retrieval_id,
                conversation_id,
                query,
                search["mode"],
                json.dumps(sources, ensure_ascii=False),
                context,
                int(search["metrics"].get("found", 0)),
                len(sources),
                len(context),
                int(search["metrics"].get("embedding_ms", 0)),
                int(search["metrics"].get("search_ms", 0)),
                context_ms,
                utcnow(),
            ),
        )
        return {
            "id": retrieval_id,
            "query": query,
            "mode": search["mode"],
            "context": context,
            "sources": sources,
            "metrics": search["metrics"] | {"context_ms": context_ms, "context_chars": len(context)},
            "embedding_error": search.get("embedding_error"),
        }

    async def latest_retrieval(self, conversation_id: str) -> dict[str, Any] | None:
        row = await self.db.fetch_one(
            """SELECT * FROM retrieval_runs WHERE conversation_id=?
            ORDER BY created_at DESC LIMIT 1""",
            (conversation_id,),
        )
        if row:
            row["results"] = json.loads(row.pop("results_json") or "[]")
        return row

    async def overview(self) -> dict[str, Any]:
        memory = await self.memories.stats()
        entity = await self.db.fetch_one(
            "SELECT COUNT(*) AS count FROM entities WHERE status='active'"
        )
        documents = await self.db.fetch_one("SELECT COUNT(*) AS count FROM documents")
        relationships = await self.db.fetch_one(
            "SELECT COUNT(*) AS count FROM entity_relationships WHERE status='current'"
        )
        chunks = await self.db.fetch_one("SELECT COUNT(*) AS count FROM document_chunks")
        index = await self.index_status()
        consolidation = await self.db.fetch_one(
            "SELECT created_at FROM memory_consolidation_runs "
            "WHERE status='completed' ORDER BY created_at DESC LIMIT 1"
        )
        return {
            "memories": memory,
            "entities": int((entity or {}).get("count", 0)),
            "documents": int((documents or {}).get("count", 0)),
            "document_chunks": int((chunks or {}).get("count", 0)),
            "relationships": int((relationships or {}).get("count", 0)),
            "index": index,
            "storage_bytes": self.db.path.stat().st_size if self.db.path.exists() else 0,
            "last_consolidation": (consolidation or {}).get("created_at")
            or self.last_consolidated_at,
        }

    async def consolidate(self, limit: int | None = None, *, reflect=False, automatic=False) -> dict[str, Any]:
        started = time.perf_counter()
        limit = limit or self.settings.memory_consolidation_batch_size
        rows = await self.db.fetch_all(
            """SELECT id,name,normalized_name,entity_type FROM entities WHERE status='active'
            ORDER BY updated_at DESC LIMIT ?""",
            (limit,),
        )
        suggestions: list[dict[str, Any]] = []
        for index, left in enumerate(rows):
            for right in rows[index + 1 :]:
                if left["entity_type"] != right["entity_type"]:
                    continue
                similarity = SequenceMatcher(
                    None, str(left["normalized_name"]), str(right["normalized_name"])
                ).ratio()
                if 0.86 <= similarity < 1:
                    suggestions.append(
                        {
                            "id": new_id(),
                            "suggestion_type": "merge_entities",
                            "subject_ids": [left["id"], right["id"]],
                            "payload": {"similarity": similarity},
                        }
                    )
        now = utcnow()
        for suggestion in suggestions[:100]:
            await self.db.execute(
                """INSERT INTO consolidation_suggestions
                (id,suggestion_type,subject_ids_json,payload_json,status,created_at)
                VALUES(?,?,?,?,'pending',?)""",
                (
                    suggestion["id"],
                    suggestion["suggestion_type"],
                    json.dumps(suggestion["subject_ids"]),
                    json.dumps(suggestion["payload"]),
                    now,
                ),
            )
        summaries = []
        if reflect:
            from .reflection import reflections
            summaries = await self.db.run(lambda conn: reflections(conn, limit, automatic))
        self.last_consolidated_at = now
        duration_ms = int((time.perf_counter() - started) * 1000)
        await self.db.execute(
            """INSERT INTO memory_consolidation_runs
            (id,processed_count,suggestion_count,duration_ms,status,created_at)
            VALUES(?,?,?,?,?,?)""",
            (new_id(), len(rows), len(suggestions[:100]), duration_ms, "completed", now),
        )
        return {
            "summaries": summaries,
            "processed": len(rows),
            "suggestions": len(suggestions[:100]),
            "duration_ms": duration_ms,
            "at": now,
        }
