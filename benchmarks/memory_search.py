from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import sqlite3
import struct
import tempfile
import time
from pathlib import Path

from second_mind.config import AppSettings, MemorySecretStore
from second_mind.db import Database
from second_mind.llm import LMStudioProvider
from second_mind.memory_engine import (
    EmbeddingEngine,
    EntityRepository,
    MemoryEngine,
    SQLiteVectorStore,
)
from second_mind.repositories import DocumentRepository, MemoryRepository


def percentile(values: list[float], value: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(len(ordered) * value))]


async def benchmark(size: int, queries: int) -> dict[str, float | int]:
    with tempfile.TemporaryDirectory(prefix=f"second-mind-benchmark-{size}-") as temporary:
        root = Path(temporary)
        settings = AppSettings(
            data_dir=root,
            llm_warmup_on_start=False,
            embedding_model=None,
        )
        db = Database(settings.database_path)
        await db.initialize()
        memories = MemoryRepository(db)
        documents = DocumentRepository(db)
        provider = LMStudioProvider(settings, MemorySecretStore())
        embedding_engine = EmbeddingEngine(settings, MemorySecretStore(), provider)
        vectors = SQLiteVectorStore(db)
        entities = EntityRepository(db)
        engine = MemoryEngine(
            db, settings, embedding_engine, vectors, memories, documents, entities
        )
        now = "2026-12-04T00:00:00+00:00"
        dimensions = 32

        def seed(connection: sqlite3.Connection) -> None:
            rows = []
            embedding_rows = []
            for index in range(size):
                content = (
                    f"Устройство router-{index} обслуживает домашнюю сеть segment-{index % 97} "
                    f"и использует proxy profile-{index % 31}"
                )
                digest = hashlib.sha256(content.casefold().encode()).hexdigest()
                memory_id = f"memory-{index}"
                rows.append(
                    (
                        memory_id,
                        "technical",
                        content,
                        digest,
                        "benchmark",
                        "{}",
                        now,
                        now,
                        content.casefold(),
                    )
                )
                vector = [0.0] * dimensions
                vector[index % dimensions] = 1.0
                embedding_rows.append(
                    (
                        "memory",
                        memory_id,
                        "benchmark",
                        dimensions,
                        "benchmark-v1",
                        digest,
                        struct.pack(f"<{dimensions}f", *vector),
                        math.sqrt(sum(item * item for item in vector)),
                        now,
                    )
                )
            connection.executemany(
                """INSERT INTO memories
                (id,kind,content,content_hash,source,metadata_json,created_at,updated_at,
                 normalized_content) VALUES(?,?,?,?,?,?,?,?,?)""",
                rows,
            )
            connection.executemany(
                """INSERT INTO embeddings
                (owner_type,owner_id,model,dimension,preprocessing_version,text_hash,
                 vector_blob,vector_norm,indexed_at) VALUES(?,?,?,?,?,?,?,?,?)""",
                embedding_rows,
            )

        seed_started = time.perf_counter()
        await db.run(seed)
        seed_seconds = time.perf_counter() - seed_started
        fts_times: list[float] = []
        hybrid_times: list[float] = []
        vector_times: list[float] = []
        for index in range(queries):
            started = time.perf_counter()
            await memories.search(f"router-{index % size} proxy", limit=10)
            fts_times.append((time.perf_counter() - started) * 1000)
            started = time.perf_counter()
            await engine.hybrid_search(
                f"какой роутер использует profile-{index % 31}", limit=10
            )
            hybrid_times.append((time.perf_counter() - started) * 1000)
            query = [0.0] * dimensions
            query[index % dimensions] = 1.0
            started = time.perf_counter()
            await vectors.search(
                query,
                model="benchmark",
                preprocessing_version="benchmark-v1",
                limit=10,
            )
            vector_times.append((time.perf_counter() - started) * 1000)
        return {
            "records": size,
            "seed_seconds": round(seed_seconds, 3),
            "database_bytes": settings.database_path.stat().st_size,
            "fts_p50_ms": round(percentile(fts_times, 0.5), 2),
            "fts_p95_ms": round(percentile(fts_times, 0.95), 2),
            "hybrid_fallback_p50_ms": round(percentile(hybrid_times, 0.5), 2),
            "hybrid_fallback_p95_ms": round(percentile(hybrid_times, 0.95), 2),
            "vector_32d_p50_ms": round(percentile(vector_times, 0.5), 2),
            "vector_32d_p95_ms": round(percentile(vector_times, 0.95), 2),
        }


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--sizes", default="1000,10000,50000")
    parser.add_argument("--queries", type=int, default=10)
    arguments = parser.parse_args()
    results = [
        await benchmark(int(size), arguments.queries)
        for size in arguments.sizes.split(",")
    ]
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
