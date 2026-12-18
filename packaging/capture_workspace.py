"""Capture actual Qt pages against an isolated Core API with real executions."""

import os
import sys
import tempfile
import time
from pathlib import Path

from fastapi.testclient import TestClient
from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication

from second_mind.api import create_app
from second_mind.config import MemorySecretStore
from second_mind.container import Container
from second_mind.desktop import MainWindow, ServiceController, ThemeManager


class CaptureClient:
    def __init__(self, test):
        self.test = test

    def request(self, method, path, **kwargs):
        kwargs.pop("timeout", None)
        r = self.test.request(method, "/api" + path, **kwargs)
        r.raise_for_status()
        return r.json()


def main():
    out = Path("docs/screenshots/v0.10.0")
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["SECOND_MIND_DATA_DIR"] = tmp
        core = Container.for_data_dir(Path(tmp), MemorySecretStore())
        core.settings.llm_warmup_on_start = False
        core.settings.automatic_update_checks = False
        with TestClient(create_app(core)) as test:
            client = CaptureClient(test)

            def post(name, **data):
                return client.request("POST", "/workspace/" + name, json=data)

            project = client.request("POST", "/projects", json={"name": "Веломастерская"})
            tasks = [
                client.request("POST", "/tasks", json={"title": title, "project_id": project["id"]})
                for title in ("Проверить размер рамы", "Подобрать колёса", "Собрать трансмиссию")
            ]
            client.request("PATCH", "/tasks/" + tasks[0]["id"], json={"status": "completed"})
            goal = post(
                "create_goal",
                title="Собрать велосипед",
                project_id=project["id"],
                task=[t["id"] for t in tasks],
                status="active",
                constraints="Бюджет до 45 000 ₽",
                due="2027-04-01",
                criteria="Пройти контрольный маршрут 15 км",
                priority=4,
            )
            post("create_goal", title="Подготовиться к собеседованиям", status="active")
            post("create_goal", title="Организовать домашнюю сеть", status="scheduled")
            post("scan_initiatives")
            job = post("start_assignment", request="Проверить план сборки", goal_id=goal["id"])
            post("advance_assignment", id=job["id"])
            data = client.request("GET", "/workspace")
            app = QApplication(sys.argv[:1])
            app.setFont(QFont("Segoe UI", 10))
            theme = ThemeManager(app)
            theme.mode = "dark"
            theme.apply()
            win = MainWindow(client, theme, ServiceController("http://127.0.0.1:1"))
            win.resize(1400, 1080)
            win.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
            win.show()
            page = win.pages["workspace"]
            win.open_page("workspace")
            page.loaded(data)
            win.sidebar.set_core(client.request("GET", "/ping")["status"] == "ok")

            def capture(w, name):
                for _ in range(8):
                    app.processEvents()
                assert w.grab().save(str(out / (name + ".png")))

            for i, name in ((0, "goals"), (2, "assignment"), (3, "initiatives"), (7, "control")):
                page.tabs.setCurrentIndex(i)
                for _ in range(10):
                    app.processEvents()
                    page.pool.waitForDone(2000)
                    time.sleep(0.025)
                assert page.detail.toPlainText(), name
                capture(win, name)
            page.pool.waitForDone(5000)
            win._force_quit = True
            win.close()


if __name__ == "__main__":
    main()
