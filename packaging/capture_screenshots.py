from __future__ import annotations

import argparse
import sys
from pathlib import Path

from PySide6.QtCore import QThreadPool, QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication

from second_mind.desktop import ApiClient, MainWindow, ServiceController, ThemeManager


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--api-url", default="http://127.0.0.1:8765")
    parser.add_argument("--output", type=Path, default=Path("docs/screenshots"))
    parser.add_argument(
        "--pages",
        default="",
        help="Optional comma-separated page ids; captures all standard pages by default.",
    )
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)

    app = QApplication(sys.argv[:1])
    app.setApplicationName("Second Mind Screenshot")
    app.setFont(QFont("Segoe UI", 10))
    app.setQuitOnLastWindowClosed(False)
    theme = ThemeManager(app)
    window = MainWindow(ApiClient(args.api_url), theme, ServiceController(args.api_url))
    window.resize(1500, 920)
    window.show()
    captures = [
        ("dark", "overview", "overview"),
        ("dark", "assistant", "assistant"),
        ("dark", "agents", "agents"),
        ("dark", "skills", "skills"),
        ("dark", "playground", "playground"),
        ("dark", "storage", "storage"),
        ("dark", "telegram", "telegram"),
        ("dark", "settings", "telegram-settings"),
        ("light", "overview", "overview"),
        ("light", "assistant", "assistant"),
        ("light", "agents", "agents"),
        ("light", "skills", "skills"),
        ("light", "playground", "playground"),
        ("light", "storage", "storage"),
        ("light", "telegram", "telegram"),
        ("light", "settings", "telegram-settings"),
    ]
    if args.pages:
        requested = {value.strip() for value in args.pages.split(",") if value.strip()}
        captures = [item for item in captures if item[1] in requested or item[2] in requested]

    def capture(index: int = 0) -> None:
        if index >= len(captures):
            QThreadPool.globalInstance().waitForDone(5000)
            window._force_quit = True
            window.close()
            app.quit()
            return
        mode, page, capture_name = captures[index]
        theme.mode = mode
        theme.apply()
        window.open_page(page)

        if capture_name == "telegram-settings":
            window.pages["settings"].tabs.setCurrentIndex(2)

        if page == "assistant":
            chat = window.pages["assistant"]
            chat.new_conversation()
            chat.add_message(
                "user",
                "Перенеси задачу по проверке домашней сети на понедельник, время пока не назначай.",
            )
            chat.add_message(
                "assistant",
                "Задача **«Проверить домашнюю сеть»** перенесена на понедельник без точного времени.",
            )
            chat.add_execution_summary(
                {
                    "agent_id": "task",
                    "skills": ["task-management", "deadline-parsing", "result-validation"],
                    "duration_ms": 7900,
                    "llm_calls": 2,
                    "prompt_tokens": 1180,
                    "completion_tokens": 146,
                    "trace": [
                        {"at_ms": 0, "message": "Определение намерения и профиля агента"},
                        {"at_ms": 430, "message": "Формирование ограниченного контекста"},
                        {"at_ms": 7850, "message": "Итоговый ответ сформирован"},
                    ],
                    "tool_events": [
                        {"name": "search_tasks", "arguments": {"query": "проверка домашней сети"}, "result": {"ok": True, "count": 1}},
                        {"name": "update_task", "arguments": {"task_id": "redacted", "due_date": "2026-12-07"}, "result": {"ok": True}},
                    ],
                }
            )

        def save() -> None:
            destination = args.output / f"{capture_name}-{mode}.png"
            if not window.grab().save(str(destination), "PNG"):
                raise RuntimeError(f"Cannot save {destination}")
            print(destination)
            QTimer.singleShot(200, lambda: capture(index + 1))

        wait_ms = 7000 if page == "overview" else 2200
        QTimer.singleShot(wait_ms, save)

    QTimer.singleShot(500, capture)
    raise SystemExit(app.exec())


if __name__ == "__main__":
    main()
