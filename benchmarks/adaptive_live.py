"""Opt-in local Runtime check on a temporary SQLite profile and synthetic text."""

import asyncio
import os
import tempfile
from pathlib import Path

from second_mind.config import MemorySecretStore
from second_mind.container import Container
from second_mind.schemas import MemoryCreate


async def run():
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["SECOND_MIND_DATA_DIR"] = tmp
        core = Container.for_data_dir(Path(tmp), MemorySecretStore())
        core.settings.llm_base_url = os.getenv("SECOND_MIND_TEST_RUNTIME",core.settings.llm_base_url)
        core.settings.llm_model = "openai/gpt-oss-20b"
        core.settings.llm_reasoning_effort = "low"
        await core.agent_engine.initialize()
        await core.chat.profile.configure(True, None)
        print(await core.embedding_engine.check())
        memory = await core.memories.create(
            MemoryCreate(content="Кодовое название стенда Арктур", source="desktop")
        )
        print(await core.memory_engine.process_pending())
        retrieval = await core.memory_engine.retrieve("название стенда")
        print(retrieval["mode"], retrieval["sources"])
        assert any("vector" in s["channels"] for s in retrieval["sources"])
        await core.memories.delete(memory["id"])
        assert not (await core.memory_engine.retrieve("название стенда"))["sources"]
        local = await core.chat.reply("Отвечай кратко, одним предложением")
        assert local.llm_calls == 0
        for request in (
            "Почему небо голубое?",
            "Ответь подробно в трёх пунктах, почему небо голубое?",
        ):
            response = await core.chat.reply(request)
            print(
                response.text,
                response.llm_calls,
                response.duration_ms,
                response.prompt_tokens,
                response.completion_tokens,
            )
            assert response.text and response.llm_calls == 1 and not response.tool_events
        print((await core.chat.profile.overview())["stats"])


if __name__ == "__main__":
    asyncio.run(run())
