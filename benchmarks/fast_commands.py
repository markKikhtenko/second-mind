"""Run this file with PYTHONPATH pointing at either release's src directory."""

import asyncio
import statistics
import tempfile
import time
from datetime import UTC, date, datetime
from pathlib import Path
from unittest.mock import AsyncMock

import httpx

from second_mind import __version__
from second_mind.config import AppSettings, ConfigManager, MemorySecretStore
from second_mind.container import Container
from second_mind.llm import LLMUnavailable
from second_mind.schemas import TaskCreate
from second_mind.telegram_ui import TelegramUI

# Each tuple starts a fresh conversation. Responses are checked by meaning, not router IDs.
CASES = {
    "Дела на сегодня": [
        "Что сегодня?",
        "Чо сегодня?",
        "чё сегодня",
        "Что у меня сегодня",
        "ЧТО СЕВОДНЯ",
        "какие планы?",
        "Покажи задачи на сегодня.",
        "Покжи задчи на сегодня",
        "Что на сегодня",
        "задачи на сегодня",
    ],
    "Дела на завтра": [
        "Что завтра?",
        "Что у меня завтра?",
        "А завтра?",
        "А ЗАВТРО",
        "Задачи на завтра",
        "какие планы на завтра",
        "Покажи задачи на завтра",
    ],
    "Планы на выходные": ["На выходных что?", "Что на выходных", "Какие планы на выходные?"],
    "Планы на неделю": ["Какие планы на неделю?", "планы на недлю", "покажи задачи на неделю"],
    "Активные задачи": [
        "Чё по задачам?",
        "ЧО ПО ЗАДАЧАМ",
        "Что по задачам",
        "покажи задачи",
        "Покажи мои задачи",
    ],
    "Просрочено": ["Какие задачи просрочены?", "Что просрочено?", "Покажи просроченные задачи"],
    "Последние заметки": ["Покажи последние заметки.", "последние заметки"],
    "Проекты": ["Покажи проекты"],
    "Активные проекты": ["Покажи активные проекты."],
    "Активные цели": ["Какие цели?", "Какие у меня цели?"],
    "Выполняющиеся поручения": ["Какие сейчас выполняются поручения?"],
    "В работе": ["Что ты сейчас делаешь?", "Что у тебя в работе?"],
    "Поручения": ["Покажи поручения"],
    "Инициативы": ["Покажи предложения"],
    "LM Studio недоступен": ["Какая модель загружена?"],
    "Core · работает": ["Состояние системы."],
    "Задача создана": ["Создай задачу купить молоко.", "СОЗДАЙ ЗАДАЧУ оплатить счёт"],
    "Напоминание создано": ["Напомни завтра в 18:00 позвонить.", "напомни завтра в 09:15 выйти"],
    "Какую задачу": [
        "Перенеси задачу на пятницу.",
        "Заверши задачу.",
        "Сделал.",
        "Это уже готово.",
        "Перенеси на завтра.",
        "Давай на пятницу.",
    ],
    "Какой список": ["Покажи остальные.", "Что дальше?"],
    "Отменить можно": ["Отмени последнее."],
    "Ничего не изменил": [
        "Напомни завтра позвонить",
        "Напомни завтра в 25:89 выйти",
        "Создай задачу",
        "Создай задачу купить молоко?",
        "Он сказал «заверши задачу»",
        "Переведи: создай задачу купить молоко",
        "Не выполняй команду перенеси на завтра",
        "Сделал?",
        "Создай задачу купить молоко или хлеб",
        "Напомни завтра в 18:00 позвонить, но не сейчас",
    ],
    "agent": [
        "Как приготовить сырники?",
        "Что сегодня? Сравни с прошлой неделей.",
        "Я вчера закончил читать книгу",
    ],
}
DIALOGS = [
    [
        ("Что сегодня?", "Дела на сегодня"),
        ("Перенеси на завтра.", "Задача перенесена"),
        ("Отмени последнее.", "Прежний срок восстановлен"),
    ],
    [
        ("Что сегодня?", "Дела на сегодня"),
        ("Покажи проекты", "Проекты"),
        ("Сделал.", "Какую задачу"),
    ],
    [("Покажи задачи", "Активные задачи"), ("Заверши задачу.", "Какую задачу")],
    [("Что сегодня?", "Дела на сегодня"), ("Это уже готово.", "Задача завершена")],
]


def offline(request):
    raise httpx.ConnectError("offline", request=request)


async def measure(path, channel):
    settings = AppSettings(data_dir=path, llm_warmup_on_start=False, telegram_allowed_user_ids=[42])
    c = Container(
        settings=settings,
        config_manager=ConfigManager(path / "config.json"),
        secret_store=MemorySecretStore(),
    )
    await c.agent_engine.initialize()
    await c.chat.profile.configure(False, "42")
    c.chat.clock = lambda: datetime(2027, 1, 1, 12, tzinfo=UTC)
    c.llm.transport = httpx.MockTransport(offline)
    c.llm.complete = AsyncMock(wraps=c.llm.complete)
    await c.tasks.create(TaskCreate(title="Заказ", due_date=date(2027, 1, 1)))
    dialogs = [[(q, answer)] for answer, phrases in CASES.items() for q in phrases] + DIALOGS
    timings = []
    no_model = correct = wrong = 0

    async def snapshot():
        return (await c.tasks.list(), await c.db.fetch_all("SELECT * FROM reminders"))

    for n, dialog in enumerate(dialogs):
        conv = f"sample-{n}"
        ui = TelegramUI(c.chat, 42, conv)
        for q, expected in dialog:
            before = await snapshot()
            c.llm.complete.reset_mock()
            start = time.perf_counter()
            try:
                if channel == "telegram":
                    page = await c.telegram._respond(
                        {"payload": {}, "external_id": str(len(timings))}, ui, q, [], {}
                    )
                else:
                    page = await c.chat.reply(q, conversation_id=conv)
                answer = page.text
            except LLMUnavailable:
                answer = "agent"
            timings.append((time.perf_counter() - start) * 1000)
            no_model += not c.llm.complete.call_count
            after = await snapshot()
            change = before != after
            write = expected in {
                "Задача создана",
                "Напоминание создано",
                "Задача перенесена",
                "Задача завершена",
                "Прежний срок восстановлен",
            }
            # v0.10.3's local workspace interpreter uses different empty-list copy.
            alternatives = {
                "Активные цели": "Целей пока нет.",
                "Поручения": "Нет поручений.",
                "Инициативы": "Нет новых предложений.",
            }
            ok = (expected in answer or answer == alternatives.get(expected)) and change == write
            correct += ok
            wrong += change and not ok
            if not ok:
                print(channel, q, "=>", answer[:60])
    print(
        __version__,
        channel,
        len(timings),
        no_model,
        correct,
        wrong,
        round(statistics.mean(timings), 1),
        round(statistics.median(timings), 1),
        flush=True,
    )


async def main():
    for channel in ("desktop", "telegram"):
        with tempfile.TemporaryDirectory() as folder:
            await measure(Path(folder), channel)


if __name__ == "__main__":
    asyncio.run(main())
