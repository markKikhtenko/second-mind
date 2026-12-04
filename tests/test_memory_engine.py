from __future__ import annotations

import json

import httpx
import pytest

from second_mind.container import Container
from second_mind.schemas import (
    EntityCreate,
    EntityLinkCreate,
    EntityUpdate,
    MemoryCreate,
    MemoryUpdate,
)


def embedding_transport() -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/models":
            return httpx.Response(
                200,
                json={
                    "models": [
                        {
                            "key": "text-embedding-nomic-embed-text-v1.5",
                            "display_name": "Nomic Embed Text",
                            "type": "embedding",
                            "status": "loaded",
                        }
                    ]
                },
            )
        if request.url.path == "/v1/embeddings":
            body = json.loads(request.content)
            values = body["input"]
            if isinstance(values, str):
                values = [values]
            data = []
            for index, value in enumerate(values):
                normalized = value.casefold()
                semantic_router = any(
                    token in normalized
                    for token in ("роутер", "интернет", "домашней сети", "порфирий")
                )
                data.append(
                    {"index": index, "embedding": [1.0, 0.0, 0.0] if semantic_router else [0.0, 1.0, 0.0]}
                )
            return httpx.Response(200, json={"data": data})
        return httpx.Response(404)

    return httpx.MockTransport(handler)


@pytest.mark.asyncio
async def test_embeddings_index_and_semantic_retrieval(container: Container) -> None:
    await container.db.initialize()
    transport = embedding_transport()
    container.llm.transport = transport
    container.embedding_engine.transport = transport
    memory = await container.memories.create(
        MemoryCreate(
            content="Мой основной роутер называется Порфирий",
            source="test",
            category="home-network",
        )
    )
    unrelated = await container.memories.create(
        MemoryCreate(content="Резервный роутер пока лежит в коробке", source="test")
    )
    router = await container.entities.create(
        EntityCreate(name="Порфирий", entity_type="device")
    )
    await container.memories.update(
        memory["id"], MemoryUpdate(entity_ids=[router["id"]], change_reason="link entity")
    )

    indexed = await container.memory_engine.process_pending(10)
    assert indexed["processed"] == 2
    status = await container.memory_engine.index_status()
    assert status["indexed"] == 2
    assert status["dimension"] == 3

    result = await container.memory_engine.hybrid_search(
        "Как называется устройство, которое раздаёт интернет в моей домашней сети?"
    )
    assert result["mode"] == "hybrid"
    assert result["results"][0]["id"] == memory["id"]
    assert "vector" in result["results"][0]["channels"]
    filtered = await container.memory_engine.hybrid_search(
        "Как называется устройство, которое раздаёт интернет?", entity_id=router["id"]
    )
    assert [item["id"] for item in filtered["results"]] == [memory["id"]]
    assert unrelated["id"] not in {item["id"] for item in filtered["results"]}
    metadata_filtered = await container.memory_engine.hybrid_search(
        "роутер интернет",
        category="home-network",
        source="test",
        date_from="2020-01-01",
    )
    assert [item["id"] for item in metadata_filtered["results"]] == [memory["id"]]
    out_of_range = await container.memory_engine.hybrid_search(
        "роутер интернет", date_from="2999-01-01"
    )
    assert out_of_range["results"] == []


@pytest.mark.asyncio
async def test_embedding_failure_falls_back_to_fts(container: Container) -> None:
    await container.db.initialize()
    def unavailable(_: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="model offline")

    transport = httpx.MockTransport(unavailable)
    container.llm.transport = transport
    container.embedding_engine.transport = transport
    memory = await container.memories.create(
        MemoryCreate(content="Прокси-шлюз называется Север", source="test")
    )

    result = await container.memory_engine.hybrid_search("прокси шлюз Север")
    assert result["mode"] == "lexical"
    assert result["embedding_error"]
    assert any(item["id"] == memory["id"] for item in result["results"])


@pytest.mark.asyncio
async def test_memory_lifecycle_keeps_previous_ram_value(container: Container) -> None:
    await container.db.initialize()
    memory = await container.memories.create(
        MemoryCreate(content="На сервере установлено 16 ГБ RAM", source="test")
    )
    current = await container.memories.update(
        memory["id"],
        MemoryUpdate(
            content="На сервере установлено 32 ГБ RAM",
            change_reason="user_hardware_upgrade",
        ),
    )

    assert current and current["version"] == 2
    assert "32 ГБ" in current["content"]
    history = await container.memories.history(memory["id"])
    assert len(history) == 1
    assert history[0]["version"] == 1
    assert "16 ГБ" in history[0]["content"]
    restored = await container.memories.restore(memory["id"], 1)
    assert restored and "16 ГБ" in restored["content"]
    assert restored["version"] == 3


@pytest.mark.asyncio
async def test_entity_resolution_aliases_and_typed_relationships(container: Container) -> None:
    await container.db.initialize()
    nanopi = await container.entities.create(
        EntityCreate(
            name="NanoPi R3S",
            entity_type="device",
            aliases=["NanoPi", "Нанопай", "Прокси-шлюз"],
            attributes={"ram_gb": 16},
        )
    )
    router = await container.entities.create(
        EntityCreate(name="Домашний роутер", entity_type="device")
    )
    resolution = await container.entities.resolve("Нанопай", "device")
    assert resolution["match"]["id"] == nanopi["id"]
    updated = await container.entities.update(
        nanopi["id"],
        EntityUpdate(attributes={"ram_gb": 32}, change_reason="hardware upgrade"),
    )
    assert updated and updated["attributes"]["ram_gb"] == 32
    assert updated["history"][0]["snapshot"]["attributes"]["ram_gb"] == 16

    relationship = await container.entities.link(
        EntityLinkCreate(
            source_entity_id=nanopi["id"],
            target_entity_id=router["id"],
            relationship_type="connected_to",
        )
    )
    assert relationship["relationship_type"] == "connected_to"
    graph = await container.entities.graph(nanopi["id"], 1)
    assert {node["id"] for node in graph["nodes"]} == {nanopi["id"], router["id"]}
    assert len(graph["edges"]) == 1
    connected_only = await container.entities.graph(
        nanopi["id"], 1, relationship_type="connected_to"
    )
    assert len(connected_only["edges"]) == 1


@pytest.mark.asyncio
async def test_consolidation_run_is_persisted(container: Container) -> None:
    await container.db.initialize()
    await container.entities.create(EntityCreate(name="Router Alpha", entity_type="device"))
    await container.entities.create(EntityCreate(name="Router Alfa", entity_type="device"))

    result = await container.memory_engine.consolidate()
    overview = await container.memory_engine.overview()
    runs = await container.db.fetch_one(
        "SELECT COUNT(*) AS count FROM memory_consolidation_runs WHERE status='completed'"
    )
    assert result["processed"] == 2
    assert result["suggestions"] == 1
    assert overview["last_consolidation"] == result["at"]
    assert runs and runs["count"] == 1


@pytest.mark.asyncio
async def test_document_chunks_keep_page_and_are_removed_with_document(
    container: Container,
) -> None:
    await container.db.initialize()
    document = await container.document_service.ingest_bytes(
        "network.md",
        ("# Proxy\nNanoPi sends selected traffic through Amsterdam VPS.\n\n" * 80).encode(),
        "text/markdown",
        source="test",
    )
    chunks = await container.documents.chunks(document["id"])
    assert len(chunks) > 1
    assert chunks[0]["section"] == "Proxy"
    jobs = await container.db.fetch_one(
        "SELECT COUNT(*) AS count FROM embedding_jobs WHERE owner_type='document_chunk'"
    )
    assert jobs and jobs["count"] == len(chunks)

    assert await container.document_service.delete(document["id"])
    remaining = await container.db.fetch_one(
        "SELECT COUNT(*) AS count FROM embedding_jobs WHERE owner_type='document_chunk'"
    )
    assert remaining and remaining["count"] == 0
