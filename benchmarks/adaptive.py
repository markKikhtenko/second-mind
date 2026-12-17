"""Repeatable backend-only quality probes. Run against either source tree with PYTHONPATH."""

import asyncio
import json
import os
import statistics
import tempfile
import time
from pathlib import Path

from second_mind import __version__
from second_mind.config import MemorySecretStore
from second_mind.container import Container


async def run():
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["SECOND_MIND_DATA_DIR"] = tmp
        core = Container.for_data_dir(Path(tmp), MemorySecretStore())
        core.settings.embedding_model = None
        await core.agent_engine.initialize()
        prompts = []

        async def mock(messages, tools):
            prompts.append("\n".join(m["content"] for m in messages))
            return {"content": "Ответ стенда"}

        core.llm.complete = mock
        if hasattr(core.chat, "profile"):
            await core.chat.profile.configure(True, None)
        routes = [
            ("Покажи задачи", "task"),
            ("Что в документе PDF", "document"),
            ("Напомни о встрече", "calendar"),
            ("Ошибка запуска приложения", "technical"),
            ("Что в памяти", "memory"),
            ("Объясни радугу", "personal"),
            ("Проверь лог", "technical"),
            ("Продолжи", "technical"),
        ]
        for i in range(12):
            await core.conversations.add_message("a", "user", f"Старая тема спутник {i}", "desktop")
        began = time.perf_counter()
        answers = [await core.chat.reply(q, conversation_id="a") for q, _ in routes]
        correct = sum(r.agent_id == ref for r, (_, ref) in zip(answers, routes, strict=True))
        good = ["спутник" not in prompts[0]]
        await core.chat.reply("Отвечай короче")
        await core.chat.reply("Объясни молнию")
        good.append("Отвечай короче" in prompts[-1])
        await core.chat.reply("Запомни, что меня зовут Альфа", conversation_id="b")
        await core.chat.reply("Исправь информацию, меня зовут Бета", conversation_id="b")
        info = await core.chat.reply("Что ты знаешь обо мне?")
        good.append("Бета" in info.text and "Альфа" not in info.text)
        await core.chat.reply("Забудь Бета")
        info = await core.chat.reply("Что ты знаешь обо мне?")
        good.append(good[-1] and "Бета" not in info.text)
        return dict(
            routes=correct,
            checks=sum(good),
            calls=len(prompts),
            chars=sum(map(len, prompts)),
            ms=round((time.perf_counter() - began) * 1000),
        )


async def main():
    rows = [await run() for _ in range(3)]
    print(
        json.dumps(
            {
                "version": __version__,
                "runs": rows,
                "median": {k: statistics.median(r[k] for r in rows) for k in rows[0]},
            }
        )
    )


if __name__ == "__main__":
    asyncio.run(main())
