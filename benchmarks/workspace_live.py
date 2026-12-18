"""Real read-only research using the public release endpoint and temporary owner database."""

import asyncio
import os
import tempfile
from pathlib import Path

from second_mind.automation_rules import Automation
from second_mind.config import MemorySecretStore
from second_mind.container import Container
from second_mind.workspace_models import Settings


async def run():
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["SECOND_MIND_DATA_DIR"] = tmp
        root = Path(tmp)

        def new():
            c = Container.for_data_dir(root, MemorySecretStore())
            c.settings.llm_warmup_on_start = False
            c.settings.embedding_auto_index = False
            return c

        c = new()
        await c.start()
        try:
            a = await c.automations.save(
                Automation(
                    name="Second Mind",
                    source="github",
                    endpoint="markKikhtenko/second-mind",
                    schedule="manual",
                ),
                confirmed=True,
            )
            await c.workspace.configure(Settings(mode="executor", disabled=["initiatives"]))
            j = await c.workspace.owner(
                "create_research",
                dict(
                    request="Какой последний выпуск Second Mind?",
                    providers=[a["id"]],
                    background=True,
                ),
            )
            ref = dict(id=j["id"])
            await c.automations.tick()
            await asyncio.gather(*list(c.automations.running.values()))
            initial = await c.workspace.owner("get_assignment_status", ref)
            print(initial["steps"][0])
            assert initial["steps"][0]["status"] == "completed"
        finally:
            await c.stop()
        c = new()
        await c.start()
        try:
            await c.automations.tick()
            await asyncio.gather(*list(c.automations.running.values()))
            job = await c.workspace.owner("get_assignment_status", ref)
            print(job["result"])
            assert job["steps"][0] == initial["steps"][0] and job["status"] == "completed"
        finally:
            await c.stop()


if __name__ == "__main__":
    asyncio.run(run())
