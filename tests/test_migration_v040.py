from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from second_mind.agent_engine import AgentEngineStore
from second_mind.config import AppSettings
from second_mind.db import MIGRATIONS, Database


@pytest.mark.asyncio
async def test_v030_database_upgrades_without_losing_user_data(tmp_path: Path) -> None:
    database_path = tmp_path / "second-mind.db"
    connection = sqlite3.connect(database_path)
    connection.executescript(MIGRATIONS[0][1])
    connection.execute("INSERT INTO schema_migrations(version) VALUES(1)")
    connection.execute(
        """INSERT INTO tasks(id,title,description,status,priority,source,created_at,updated_at)
        VALUES('old-task','Данные v0.3','не потерять','open',2,'user','2026-11-26','2026-11-26')"""
    )
    connection.commit()
    connection.close()

    database = Database(database_path)
    await database.initialize()
    settings = AppSettings(data_dir=tmp_path)
    engine = AgentEngineStore(database, settings)
    await engine.initialize()

    task = await database.fetch_one("SELECT * FROM tasks WHERE id='old-task'")
    versions = await database.fetch_all("SELECT version FROM schema_migrations ORDER BY version")
    assert task and task["title"] == "Данные v0.3"
    assert [row["version"] for row in versions] == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]
    assert task["due_date"] is None
    assert len(await engine.list_agents()) == 8
    assert len(await engine.list_skills()) == 85


@pytest.mark.asyncio
async def test_v045_database_upgrades_to_memory_engine_in_place(tmp_path: Path) -> None:
    database_path = tmp_path / "second-mind.db"
    connection = sqlite3.connect(database_path)
    for version, script in MIGRATIONS[:4]:
        connection.executescript(script)
        connection.execute("INSERT INTO schema_migrations(version) VALUES(?)", (version,))
    connection.execute(
        """INSERT INTO memories
        (id,kind,content,content_hash,source,source_ref,metadata_json,created_at,updated_at)
        VALUES('memory-v045','fact','Роутер называется Порфирий','legacy-hash','telegram',
        'message-42','{}','2026-12-03','2026-12-03')"""
    )
    connection.execute(
        """INSERT INTO documents
        (id,filename,media_type,storage_path,sha256,extracted_text,status,source,created_at)
        VALUES('document-v045','network.md','text/markdown','attachments/network.md',
        'legacy-document-hash','NanoPi подключён к роутеру','indexed','telegram','2026-12-03')"""
    )
    connection.execute(
        """INSERT INTO telegram_outbox
        (id,chat_id,recipient_id,markdown_text,status,attempts,next_attempt_at,
        telegram_message_ids_json,delivered_chunks,created_at,updated_at)
        VALUES('outbox-v045','42','42','Готовый ответ','pending',0,'2026-12-04',
        '[]',0,'2026-12-03','2026-12-03')"""
    )
    connection.commit()
    connection.close()

    database = Database(database_path)
    await database.initialize()

    memory = await database.fetch_one("SELECT * FROM memories WHERE id='memory-v045'")
    document = await database.fetch_one("SELECT * FROM documents WHERE id='document-v045'")
    outbox = await database.fetch_one("SELECT * FROM telegram_outbox WHERE id='outbox-v045'")
    job = await database.fetch_one(
        "SELECT * FROM embedding_jobs WHERE owner_type='memory' AND owner_id='memory-v045'"
    )
    assert memory and memory["status"] == "current" and memory["version"] == 1
    assert memory["normalized_content"] == "роутер называется порфирий"
    assert document and document["updated_at"] == "2026-12-03"
    assert outbox and outbox["markdown_text"] == "Готовый ответ"
    assert job and job["status"] == "pending"
    assert await database.fetch_one(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='memory_consolidation_runs'"
    )
