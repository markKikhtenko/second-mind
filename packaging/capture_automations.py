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
from second_mind.automation_catalog import preset
from second_mind.automation_ui import Builder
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
    out = Path("docs/screenshots/v0.7.0")
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["SECOND_MIND_DATA_DIR"] = tmp
        core = Container.for_data_dir(Path(tmp), MemorySecretStore())
        core.settings.llm_warmup_on_start = False
        core.settings.automatic_update_checks = False
        with TestClient(create_app(core)) as test:
            client = CaptureClient(test)
            for key in ("morning", "disk", "week", "ram"):
                item = client.request(
                    "POST", "/automations", json={"config": preset(key), "confirmed": True}
                )
                client.request(
                    "POST",
                    "/automations/" + item["id"] + "/control",
                    json={"action": "run", "confirmed": True},
                )
            for _ in range(50):
                data = client.request("GET", "/automations")
                if not data["metrics"]["pending"]:
                    break
                time.sleep(0.2)
            data = client.request("GET", "/automations")
            assert data["metrics"]["completed"] == 4, data["history"]
            app = QApplication(sys.argv[:1])
            app.setFont(QFont("Segoe UI", 10))
            theme = ThemeManager(app)
            theme.mode = "dark"
            theme.apply()
            win = MainWindow(client, theme, ServiceController("http://127.0.0.1:1"))
            win.resize(1400, 1080)
            win.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
            win.show()
            page = win.pages["automations"]
            win.open_page("automations")
            page.loaded(data)
            win.sidebar.set_core(client.request("GET", "/ping")["status"] == "ok")

            def capture(w, name):
                for _ in range(8):
                    app.processEvents()
                assert w.grab().save(str(out / (name + ".png")))

            for i, name in ((0, "center"), (2, "schedule"), (3, "history")):
                page.tabs.setCurrentIndex(i)
                capture(win, name)
            for source in ("morning", "disk", "week", "ram"):
                wizard = Builder(page, preset(source), advanced=True)
                wizard.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
                wizard.show()
                d = wizard.payload()
                wizard.show_step(1)
                if source == "week":
                    capture(wizard, "builder")
                wizard.review(client.request("POST", "/automations/preview", json=d))
                wizard.close()
            page.pool.waitForDone(5000)
            win._force_quit = True
            win.close()


if __name__ == "__main__":
    main()
