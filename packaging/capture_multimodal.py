"""Exercise the real Desktop against isolated Core without a network or user profile."""

import io
import os
import tempfile
import time
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw, ImageFont
from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication

from second_mind.api import create_app
from second_mind.attachment_ui import Center, VisionSettings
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


def fixture():
    image = Image.new("RGB", (1110, 345), "#101117")
    draw = ImageDraw.Draw(image)
    for i, line in enumerate(
        [
            "OpenWrt   /   system log",
            "kernel: mt7603e 0000:01:00.0",
            "MCU message timeout",
            "wlan0: interface state changed",
            "AP-DISABLED",
            "Адрес сети 192.168.1.1",
        ]
    ):
        draw.text(
            (30, 18 + 52 * i),
            line,
            font=ImageFont.truetype("consola.ttf", 34),
            fill="#ffbc70" if i in (2, 4) else "#e2e5ef",
        )
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


def main():
    out = Path("docs/screenshots/v0.8.0")
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["SECOND_MIND_DATA_DIR"] = tmp
        core = Container.for_data_dir(Path(tmp), MemorySecretStore())
        core.settings.llm_warmup_on_start = False
        core.settings.automatic_update_checks = False
        core.settings.embedding_model = None
        core.settings.llm_base_url = "http://127.0.0.1:1"
        with TestClient(create_app(core)) as test:
            client = CaptureClient(test)
            key = client.request(
                "POST", "/attachments", files={"file": ("openwrt-log.png", fixture())}
            )["id"]
            prompt = "Посмотри, что за ошибка. Это опять Wi-Fi отваливается?"
            result = client.request("POST", "/chat", json={"text": prompt, "attachment_ids": [key]})
            assert "192.168.1.1" in result["text"], result
            os.environ["QT_QPA_PLATFORM"] = "windows"
            app = QApplication([])
            app.setFont(QFont("Segoe UI", 10))
            theme = ThemeManager(app)
            theme.mode = "dark"
            theme.apply()
            win = MainWindow(client, theme, ServiceController("http://127.0.0.1:1"))
            win.resize(1380, 1020)
            win.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
            win.show()
            win.open_page("assistant")
            chat = win.pages["assistant"]
            chat.add_message("user", prompt)
            chat.received(result)

            def capture(widget, name, condition):
                for _ in range(400):
                    app.processEvents()
                    time.sleep(0.025)
                    if condition():
                        break
                assert condition(), name
                for _ in range(12):
                    app.processEvents()
                from PySide6.QtCore import QCoreApplication, QEvent

                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                app.processEvents()
                assert widget.grab().save(str(out / (name + ".png")))

            capture(win, "chat", lambda: chat.send.isEnabled())
            for cls, name in [(Center, "attachments"), (VisionSettings, "settings")]:
                panel = cls(chat)
                panel.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
                panel.show()
                capture(
                    panel,
                    name,
                    lambda p=panel: bool(p.item) if isinstance(p, Center) else bool(p.fields),
                )
                if cls == VisionSettings:
                    panel.tabs.setCurrentIndex(1)
                    capture(panel, "ocr", lambda: True)
                panel.close()
            chat.pool.waitForDone(10000)
            win._force_quit = True
            win.close()


if __name__ == "__main__":
    main()
