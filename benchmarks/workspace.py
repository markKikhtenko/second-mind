"""Repeatable v0.9/v0.10 probes. No real profile, no network and no downloaded models."""

import asyncio
import json
import os
import tempfile
import time
from pathlib import Path

from second_mind import __version__
from second_mind.config import MemorySecretStore
from second_mind.container import Container
from second_mind.schemas import MemoryCreate, TaskCreate


async def run():
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["SECOND_MIND_DATA_DIR"] = tmp
        c = Container.for_data_dir(Path(tmp), MemorySecretStore())
        c.settings.embedding_model = None
        await c.agent_engine.initialize()
        prompts = []

        async def mock(messages, tools):
            prompts.append(sum(len(m["content"]) for m in messages))
            return {"content": "Ответ стенда"}

        c.llm.complete = mock
        t = await c.tasks.create(TaskCreate(title="Заказать обод", due_date="2020-02-02"))
        facts = [
            await c.memories.create(MemoryCreate(content=text))
            for text in (
                "Арктур поддерживает SQLite",
                "Арктур требует Python",
                "Карта виноградников",
            )
        ]
        for i in [3, 5]:
            await c.documents.create(
                filename=f"Рама{i}.txt",
                storage_path=str(i),
                sha256=str(i),
                media_type="text/plain",
                extracted_text=f"Вес: {i} кг",
            )
        start = time.perf_counter()
        answers = []
        for prompt in (
            "Создай цель Собрать велосипед",
            "Хочу когда-нибудь посетить Луну",
            "Какие у меня сейчас цели?",
            "Привяжи задачу обод к цели велосипед",
            "Найди инициативы",
            "Отклони предложение обод",
            "Найди инициативы",
            "Подготовь исследование Сравнить рамы | документы",
            "Продолжи исследование",
            "Продолжи исследование",
            "Покажи результат исследования",
            "Запусти консолидацию памяти",
        ):
            answers.append((await c.chat.reply(prompt, conversation_id="owner")).text)
        metrics = dict(
            version=__version__,
            calls=len(prompts),
            chars=sum(prompts),
            ms=round(1000 * (time.perf_counter() - start)),
            goal_checks=sum(
                [
                    "Актив" in answers[0] or "добавлена" in answers[0],
                    "Предложение" in answers[1],
                    "велосипед" in answers[2],
                ]
            ),
            overdue="Просрочено" in answers[4],
            repeated="Просрочено" in answers[6],
            report=all(k in answers[10] for k in ("3 кг", "5 кг", "[1]", "[2]")),
        )
        if hasattr(c, "workspace"):
            s = await c.workspace.owner("get_workspace")
            metrics["backed"] = sum(i["source"] == t["id"] for i in s["feedback"])
            metrics["initiatives"] = len(s["feedback"]) + len(s["initiatives"])
            refs = {
                r["id"]
                for summary in s["summaries"]
                if "арктур" in summary["topic"]
                for r in json.loads(summary["sources"])
            }
            metrics["relevant"] = len(refs & {f["id"] for f in facts[:2]})
            metrics["retrieved"] = len(refs)
            job = await c.workspace.owner(
                "get_assignment_status", dict(id=s["assignments"][0]["id"])
            )
            metrics["steps"] = [
                (r["spec"]["tool"], r["spec"]["depends"], r["status"]) for r in job["steps"]
            ]
            metrics["tool_errors"] = (
                await c.db.fetch_one(
                    "SELECT COUNT(*) AS n FROM tool_call_history WHERE status='failed'"
                )
            )["n"]
        print(json.dumps(metrics, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(run())
