from __future__ import annotations

import os
from typing import Any

import httpx
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")

from PySide6.QtCore import QCoreApplication, QEvent, Qt, QThreadPool  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QDialog,
    QDialogButtonBox,
    QMessageBox,
    QPushButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from second_mind.desktop import (  # noqa: E402
    ApiClient,
    AutoHeightTextBrowser,
    ChatPage,
    MainWindow,
    MessageBubble,
    SettingsPage,
    TelegramPage,
    ThemeManager,
    local_due,
)
from second_mind.ui_theme import LIGHT  # noqa: E402


@pytest.fixture(autouse=True)
def isolate_theme_settings(monkeypatch, tmp_path):
    from PySide6.QtCore import QSettings

    monkeypatch.setattr(
        "second_mind.desktop.QSettings",
        lambda *_: QSettings(str(tmp_path / "theme.ini"), QSettings.Format.IniFormat),
    )


class FakeClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def request(self, _method: str, path: str, **_kwargs: Any) -> Any:
        self.calls.append((_method, path))
        if path == "/health":
            return {
                "time": "2026-11-27T10:00:00+00:00",
                "uptime_seconds": 42,
                "core": {"version": "0.3.0"},
                "llm": {
                    "available": False,
                    "models": 0,
                    "current_model": None,
                    "error": "Runtime offline",
                },
                "telegram": {"running": False, "configured": False},
                "speech": {"loaded": False, "model": "small", "device": "cpu"},
                "mcp": {"available": True, "tools": 5},
                "requests": 0,
                "average_request_ms": 0,
                "queue": {},
                "system": {
                    "cpu_percent": 1,
                    "ram_percent": 20,
                    "ram_used_bytes": 1,
                    "ram_total_bytes": 10,
                    "gpu": None,
                },
                "recent_activity": [],
                "open_tasks": 0,
                "memories": 0,
                "last_error": None,
            }
        if path == "/settings":
            return {
                "update_repository": "markKikhtenko/second-mind",
                "automatic_update_checks": True,
                "update_check_interval_hours": 24,
            }
        if path == "/updates/status":
            return {"phase": "idle"}
        if path == "/updates/check":
            return {
                "current_version": "0.3.1",
                "latest_version": "0.3.1",
                "available": False,
                "changelog": "Thread-safe desktop startup",
            }
        if path == "/storage":
            return {
                "database_path": "C:/Second Mind/second-mind.db",
                "data_dir": "C:/Second Mind",
                "integrity": {"ok": True, "message": "ok"},
                "schema_version": 1,
                "counts": {},
                "backups": [],
                "automatic_backups": True,
                "backup_interval_hours": 24,
                "backup_retention_days": 30,
            }
        if path.startswith("/telegram/"):
            return {
                "running": path != "/telegram/stop",
                "configured": True,
                "allowed_users": 1,
                "last_error": None,
            }
        return []


class FakeController:
    def running(self) -> bool:
        return True

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass

    def restart(self) -> None:
        pass


@pytest.fixture(autouse=True)
def cleanup_qt_objects() -> None:
    """Drain Qt work and destroy top-level widgets before interpreter teardown."""
    yield
    app = QApplication.instance()
    if app is None:
        return
    QThreadPool.globalInstance().waitForDone(5000)
    app.processEvents()
    for widget in list(app.topLevelWidgets()):
        widget.close()
        widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


def test_date_only_task_does_not_render_midnight() -> None:
    assert local_due("2030-01-02") == "02.01.2030"


def test_long_markdown_message_recalculates_full_height_after_resize() -> None:
    app = QApplication.instance() or QApplication([])
    theme = ThemeManager(app)
    host = QWidget()
    host.resize(520, 800)
    layout = QVBoxLayout(host)
    text = "# Заголовок\n\n" + "Длинная строка сообщения " * 80 + "\n\n```python\nprint('last line')\n```"
    bubble = MessageBubble("assistant", text, theme)
    layout.addWidget(bubble)
    host.show()
    QTest.qWait(100)
    browser = bubble.findChild(AutoHeightTextBrowser)
    assert browser is not None
    assert "last line" in browser.toPlainText()
    assert browser.verticalScrollBar().maximum() == 0
    assert browser.height() >= int(browser.document().size().height())

    host.resize(340, 800)
    QTest.qWait(100)
    assert browser.verticalScrollBar().maximum() == 0
    assert browser.height() >= int(browser.document().size().height())
    host.close()


def test_execution_summary_is_compact_redacted_and_expandable() -> None:
    app = QApplication.instance() or QApplication([])
    theme = ThemeManager(app)
    page = ChatPage(FakeClient(), theme)
    page.add_execution_summary(
        {
            "agent_id": "task",
            "skills": ["task-management"],
            "trace": [{"at_ms": 1250, "message": "Выполнение инструментов"}],
            "tool_events": [
                {
                    "name": "update_task",
                    "arguments": {"task_id": "internal", "api_token": "secret-value"},
                    "result": {"ok": False, "error": "Task not found"},
                }
            ],
        }
    )
    toggle = next(
        button
        for button in page.findChildren(QToolButton)
        if button.text().startswith("Выполнение · task")
    )
    assert toggle.isChecked() is False
    assert "1.2 с" in toggle.text()
    assert ChatPage.redact_trace_value({"api_token": "secret-value"}) == {
        "api_token": "***"
    }
    toggle.click()
    assert toggle.isChecked() is True

    page.progress_timer.start()
    page.request_started = 0
    page.conversation_id = "conversation"
    page.render_request_status(
        {
            "current_runs": [
                {"id": "run", "conversation_id": "conversation", "stage": "tools"}
            ],
            "queue_depth": 0,
        }
    )
    assert page.active_run_id == "run"
    assert page.cancel_request.isEnabled()
    assert "Выполнение действий" in page.stage.text()
    page.progress_timer.stop()
    page.close()
    page.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


def test_model_combo_returns_runtime_id_not_display_name() -> None:
    app = QApplication.instance() or QApplication([])
    theme = ThemeManager(app)
    page = SettingsPage(FakeClient(), theme, FakeController())  # type: ignore[arg-type]
    page.models.clear()
    page.models.addItem("GPT OSS 20B · загружена", "openai/gpt-oss-20b")
    page.models.setCurrentIndex(0)

    assert page.selected_model_id() == "openai/gpt-oss-20b"


def test_telegram_control_buttons_send_expected_actions_on_real_clicks() -> None:
    app = QApplication.instance() or QApplication([])
    theme = ThemeManager(app)
    client = FakeClient()
    page = TelegramPage(client, theme)

    def run_immediately(operation: Any, success: Any, _error: Any = None) -> None:
        success(operation())

    page.work = run_immediately  # type: ignore[method-assign]
    buttons = {button.text(): button for button in page.findChildren(QPushButton)}
    for label in ("Запустить", "Остановить", "Перезапустить"):
        QTest.mouseClick(buttons[label], Qt.MouseButton.LeftButton)

    assert client.calls == [
        ("POST", "/telegram/start"),
        ("POST", "/telegram/stop"),
        ("POST", "/telegram/restart"),
    ]
    app.removeEventFilter(theme)


def test_standard_gui_button_does_not_override_callback_default() -> None:
    app = QApplication.instance() or QApplication([])
    theme = ThemeManager(app)
    page = TelegramPage(FakeClient(), theme)
    received: list[str] = []
    button = page.button(
        "Проверка clicked",
        "shield",
        lambda value="expected": received.append(value),
    )

    QTest.mouseClick(button, Qt.MouseButton.LeftButton)

    assert received == ["expected"]
    app.removeEventFilter(theme)


def test_api_error_diagnostic_includes_route_and_redacts_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_client = httpx.Client

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            404,
            json={"detail": "token=server-secret 123456:ABCDEFGHIJKLMNOPQRSTUVWXYZ123456"},
            request=request,
        )

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(
        "second_mind.desktop.httpx.Client",
        lambda **kwargs: real_client(transport=transport, **kwargs),
    )

    with pytest.raises(RuntimeError) as raised:
        ApiClient("http://127.0.0.1:8765").request(
            "POST",
            "/telegram/start?token=query-secret",
            json={"telegram_token": "body-secret"},
        )

    diagnostic = str(raised.value)
    assert diagnostic.startswith("POST /api/telegram/start — HTTP 404 Not Found")
    assert "query-secret" not in diagnostic
    assert "body-secret" not in diagnostic
    assert "server-secret" not in diagnostic
    assert "ABCDEFGHIJKLMNOPQRSTUVWXYZ123456" not in diagnostic


def test_light_dialog_uses_theme_and_localized_standard_buttons() -> None:
    app = QApplication.instance() or QApplication([])
    theme = ThemeManager(app)
    theme.set_mode("light")
    dialog = QDialog()
    layout = QVBoxLayout(dialog)
    buttons = QDialogButtonBox(
        QDialogButtonBox.StandardButton.Yes
        | QDialogButtonBox.StandardButton.No
        | QDialogButtonBox.StandardButton.Close
    )
    layout.addWidget(buttons)
    dialog.show()
    app.processEvents()

    assert "QDialog, QMessageBox" in app.styleSheet()
    assert buttons.button(QDialogButtonBox.StandardButton.Yes).text() == "Да"
    assert buttons.button(QDialogButtonBox.StandardButton.No).text() == "Нет"
    assert buttons.button(QDialogButtonBox.StandardButton.Close).text() == "Закрыть"
    dialog.close()

    message = QMessageBox(QMessageBox.Icon.Warning, "Second Mind", "Ошибка проверки")
    message.setStandardButtons(QMessageBox.StandardButton.Ok)
    message.show()
    app.processEvents()
    assert LIGHT.surface in message.styleSheet()
    assert LIGHT.text in message.styleSheet()
    assert message.button(QMessageBox.StandardButton.Ok).text() == "ОК"
    message.close()


def test_all_desktop_pages_construct_and_themes_apply() -> None:
    app = QApplication.instance() or QApplication([])
    theme = ThemeManager(app)
    theme.set_mode("dark")
    client = FakeClient()
    window = MainWindow(client, theme, FakeController())  # type: ignore[arg-type]
    window.show()
    assert len(window.pages) == 23
    assert window.pages['workspace'].tabs.count() == 8
    assert 'profile' in window.pages
    assert set(window.sidebar.buttons) == set(window.pages)
    window.resize(1100, 700)
    app.processEvents()
    sidebar = window.sidebar
    assert sidebar.scroll.verticalScrollBar().maximum() > 0
    assert sidebar.core_text.height() >= sidebar.core_text.fontMetrics().height()
    assert not window.tray.icon().pixmap(16, 16).isNull()
    assert window.tray.contextMenu() is not None
    sidebar.toggle()
    app.processEvents()
    assert sidebar.core_text.isHidden() and sidebar.brand_text.isHidden()
    assert sidebar.rect().contains(sidebar.collapse.geometry())
    sidebar.toggle()
    app.processEvents()
    assert sidebar.core_text.isVisible()
    sidebar.set_core(True)
    window.open_page("storage")
    assert window.stack.currentWidget() is window.pages["storage"]
    theme.set_mode("light")
    assert theme.dark is False
    assert LIGHT.success in sidebar.core_dot.styleSheet()
    window.updates_page.start_automatic_checks()
    for _ in range(60):
        if ("GET", "/updates/check") in client.calls:
            break
        QTest.qWait(50)
    assert ("GET", "/updates/check") in client.calls
    window._force_quit = True
    window.close()
    app.processEvents()


def test_automation_wizard_to_sqlite(container) -> None:
    from fastapi.testclient import TestClient

    from second_mind.api import create_app
    from second_mind.automation_catalog import preset
    from second_mind.automation_ui import AutomationPage, Builder

    app = QApplication.instance() or QApplication([])
    theme = ThemeManager(app)
    with TestClient(create_app(container)) as api:
        class Client:
            def request(self, method, path, **kwargs):
                response = api.request(method, "/api" + path, **kwargs)
                response.raise_for_status()
                return response.json()

        page = AutomationPage(Client(), theme)
        page.work = lambda operation, success, error=None: success(operation())
        page.refresh()
        dlg = Builder(page, preset("disk"), advanced=True)
        dlg.show()
        schedule = dlg.f.widgets["schedule"]
        schedule.setCurrentIndex(schedule.findData("weekdays"))
        dlg.f.widgets["time"].setText("08:30")
        for _ in dlg.steps:
            QTest.mouseClick(dlg.next, Qt.MouseButton.LeftButton)
        assert dlg.result() == QDialog.DialogCode.Accepted
        (record,) = page.data["items"]
        assert record["status"] == "active" and record["next_at"]
        assert record["config"]["schedule"] == "weekdays"
        assert record["config"]["time"] == "08:30"
        assert record["config"]["conditions"][0]["target"] == 20
        for i in range(page.tabs.count()):
            page.tabs.setCurrentIndex(i)
            app.processEvents()
        page.close()
        page.deleteLater()
    app.removeEventFilter(theme)


def test_card_actions_and_tray_save_through_core(container, monkeypatch):
    from fastapi.testclient import TestClient
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QCheckBox, QProgressBar

    from second_mind.api import create_app
    from second_mind.desktop import BasePage, MemoryDialog, TaskDialog, UpdatesPage

    app = QApplication.instance() or QApplication([])
    theme = ThemeManager(app)
    theme.set_mode("dark")
    monkeypatch.setattr(
        BasePage, "work", lambda self, operation, success, error=None: success(operation())
    )
    monkeypatch.setattr(UpdatesPage, "start_automatic_checks", lambda self: None)
    with TestClient(create_app(container)) as api:

        class Client:
            def request(self, method, path, **kwargs):
                kwargs.pop("timeout", None)
                response = api.request(method, "/api" + path, **kwargs)
                response.raise_for_status()
                return response.json()

        client = Client()
        project = client.request("POST", "/projects", json={"name": "Мастерская"})
        task = client.request(
            "POST",
            "/tasks",
            json={"title": "Колёса", "description": "Две штуки", "project_id": project["id"]},
        )
        goal = client.request(
            "POST",
            "/workspace/create_goal",
            json={
                "title": "Сборка",
                "task": [task["id"]],
                "project_id": project["id"],
                "status": "active",
                "description": "Проверить сборку. " * 60,
                "priority": 1,
                "criteria": "Пробная поездка",
            },
        )
        client.request(
            "POST",
            "/workspace/create_goal",
            json={"title": "Другая цель", "status": "active", "priority": 2},
        )
        theme.settings.setValue("ui/page", "workspace")
        window = MainWindow(client, theme, FakeController())
        window.dashboard.timer.stop()
        window.show()
        QTest.qWait(20)
        window.resize(1150, 680)
        ws = window.pages["workspace"]
        QTest.qWait(20)
        QTest.mouseClick(
            ws.list.viewport(),
            Qt.MouseButton.LeftButton,
            pos=ws.list.visualItemRect(ws.list.item(1)).center(),
        )
        assert ws.full["id"] == goal["id"]
        assert ws.card.widget().findChild(QProgressBar).value() == 0
        check = ws.card.widget().findChild(QCheckBox)
        QTest.mouseClick(check, Qt.MouseButton.LeftButton)
        QTest.qWait(20)
        assert ws.card.widget().findChild(QProgressBar).value() == 100
        assert ws.full["next"] == "Проверить критерии"
        saved = client.request("GET", "/tasks")[0]
        assert saved["status"] == "completed" and saved["description"] == "Две штуки"
        bar = ws.card.verticalScrollBar()
        bar.setValue(60)
        assert bar.value() == 60
        client.request(
            "POST",
            "/workspace/update_goal",
            json={"id": goal["id"], "title": "Сборка велосипеда", "priority": 5},
        )
        QTest.mouseClick(
            next(b for b in ws.findChildren(QPushButton) if b.text() == "Обновить"),
            Qt.MouseButton.LeftButton,
        )
        QTest.qWait(20)
        assert ws.full["id"] == goal["id"] and ws.list.currentRow() == 0
        assert bar.value() == 60
        bar.setValue(0)

        def click_link(name):
            button = next(
                b for b in ws.card.widget().findChildren(QPushButton) if b.text().startswith(name)
            )
            ws.card.ensureWidgetVisible(button)
            QTest.mouseClick(button, Qt.MouseButton.LeftButton)
            QTest.qWait(10)

        click_link("Проект")
        assert ws.tab == "projects" and ws.full["id"] == project["id"]
        QTest.mouseClick(ws.card.widget().findChild(QCheckBox), Qt.MouseButton.LeftButton)
        assert client.request("GET", "/tasks")[0]["status"] == "open"
        click_link("Цель")
        assert ws.full["id"] == goal["id"] and ws.card.widget().findChild(QProgressBar).value() == 0
        click_link("Открыть")
        assert window.current_page == "tasks"
        assert window.pages["tasks"].selected()["id"] == task["id"]

        notifications = []
        monkeypatch.setattr(window.tray, "showMessage", lambda _, text: notifications.append(text))
        actions = {a.text(): a for a in window.tray.contextMenu().actions()}

        def accept():
            dialog = app.activeModalWidget()
            if isinstance(dialog, TaskDialog):
                dialog.title.setText("Из трея")
            elif isinstance(dialog, MemoryDialog):
                dialog.content.setPlainText("Заметка из трея")
            buttons = dialog.findChild(QDialogButtonBox)
            QTest.mouseClick(
                buttons.button(QDialogButtonBox.StandardButton.Save), Qt.MouseButton.LeftButton
            )

        for key in ("Быстро добавить задачу", "Быстро добавить заметку"):
            QTimer.singleShot(0, accept)
            actions[key].trigger()
            # Drain the offscreen platform's mouse release and popup events
            # before opening the next modal dialog or destroying the owner.
            QTest.qWait(450)
        assert "Из трея" in [t["title"] for t in client.request("GET", "/tasks")]
        assert any(
            m["kind"] == "note" and m["content"] == "Заметка из трея"
            for m in client.request("GET", "/memories")
        )
        actions["Новый диалог"].trigger()
        assert window.current_page == "assistant"
        chat = window.pages["assistant"]
        chat.input.setPlainText("Черновик")
        window.open_page("tasks")
        window.open_page("assistant")
        assert chat.input.toPlainText() == "Черновик"
        actions["Приостановить фоновую активность"].trigger()
        assert client.request("GET", "/workspace")["background"]["stopped"]
        assert "Фон остановлен" in notifications[-1]
        window._force_quit = True
        window.close()
        app.removeEventFilter(theme)
        window.deleteLater()
        QTest.qWait(50)


def test_restore_navigation_geometry_and_splitters(monkeypatch):
    from second_mind.desktop import BasePage

    app = QApplication.instance() or QApplication([])
    theme = ThemeManager(app)
    monkeypatch.setattr(BasePage, "work", lambda *args, **kwargs: None)
    window = MainWindow(FakeClient(), theme, FakeController())
    window.show()
    QTest.qWait(30)
    area = app.primaryScreen().availableGeometry()
    window.resize(window.width(), 615)
    window.move(0, 55)
    window.navigation.setSizes([280, window.navigation.width() - 285])
    QTest.mouseClick(window.sidebar.buttons["workspace"], Qt.MouseButton.LeftButton)
    ws = window.pages["workspace"]
    QTest.mouseClick(ws.tabs, Qt.MouseButton.LeftButton, pos=ws.tabs.tabRect(1).center())
    QTest.mouseClick(window.sidebar.collapse, Qt.MouseButton.LeftButton)
    QTest.qWait(20)
    ws.split.setSizes([222, ws.split.width() - 234])
    old = ws.split.sizes()
    previous = window.geometry()
    window._force_quit = True
    window.close()
    second = MainWindow(FakeClient(), theme, FakeController())
    second.show()
    QTest.qWait(40)
    assert second.current_page == "workspace"
    assert second.pages["workspace"].tab == "projects"
    assert not second.sidebar.expanded
    assert abs(second.pages["workspace"].split.sizes()[0] - old[0]) < 3
    assert second.geometry().height() == previous.height()
    assert abs(second.y() - 55) < 4
    QTest.mouseClick(second.sidebar.collapse, Qt.MouseButton.LeftButton)
    QTest.qWait(30)
    assert abs(second.sidebar.width() - 280) < 3
    second.move(-9000, 9000)
    second.resize(3600, 2400)
    second.fit_screen()
    assert area.contains(second.frameGeometry())
    second._force_quit = True
    second.close()


def test_chat_keyboard_clipboard_timing_and_scrolling(monkeypatch):
    from PySide6.QtWidgets import QLabel

    app = QApplication.instance() or QApplication([])
    theme = ThemeManager(app)
    page = ChatPage(FakeClient(), theme)
    page.resize(1020, 680)
    page.show()
    captured = []
    page.work = lambda *args: captured.append(args)
    page.input.setPlainText("Первая строка")
    page.input.moveCursor(page.input.textCursor().MoveOperation.End)
    QTest.keyClick(page.input, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
    assert page.input.toPlainText() == "Первая строка\n"
    QTest.keyClick(page.input, Qt.Key.Key_Return)
    assert len(captured) == 1 and not page.input.toPlainText()
    page.input.setPlainText("Следующий запрос")
    QTest.keyClick(page.input, Qt.Key.Key_Return)
    assert len(captured) == 1 and page.input.toPlainText() == "Следующий запрос"
    code = "for x in values:\n    print(x)"
    text = "Пример\n\n~~~python\n" + code + "\n~~~"
    captured[0][1](
        {"conversation_id": page.conversation_id, "text": text, "timings": {"inference_ms": 1250}}
    )
    QTest.qWait(50)
    assert any("1.25 с" in lbl.text() for lbl in page.findChildren(QLabel))

    class Clipboard:
        def setText(self, value):
            self.value = value

    clipboard = Clipboard()
    monkeypatch.setattr(QApplication, "clipboard", lambda: clipboard)
    QTest.mouseClick(
        next(b for b in page.findChildren(QToolButton) if b.toolTip() == "Копировать ответ"),
        Qt.MouseButton.LeftButton,
    )
    assert clipboard.value == text
    QTest.mouseClick(
        next(b for b in page.findChildren(QPushButton) if b.text() == "Копировать код"),
        Qt.MouseButton.LeftButton,
    )
    assert clipboard.value == code
    for i in range(12):
        page.add_message("assistant", f"Ответ {i} " * 20)
    bar = page.scroll.verticalScrollBar()
    for _ in range(100):
        QTest.qWait(25)
        if bar.maximum() and bar.value() == bar.maximum():
            break
    assert bar.value() == bar.maximum() > 0
    bar.setValue(45)
    page.add_message("assistant", "Новый ответ")
    QTest.qWait(70)
    assert bar.value() == 45 and page.latest.isVisible()
    QTest.mouseClick(page.latest, Qt.MouseButton.LeftButton)
    assert bar.value() == bar.maximum() and page.latest.isHidden()


def test_sorted_task_table_keeps_record_and_scroll():
    from second_mind.desktop import TasksPage

    app = QApplication.instance() or QApplication([])
    page = TasksPage(FakeClient(), ThemeManager(app))
    page.resize(950, 540)
    page.show()
    rows = [dict(id=str(i), title=f"Задача {i:03}", status="open") for i in range(80)]
    page.render(rows)
    QTest.qWait(30)
    page.table.selectRow(42)
    key = page.selected()["id"]
    bar = page.table.verticalScrollBar()
    bar.setValue(23)
    page.render([dict(r, title="Изменено") if r["id"] == key else r for r in reversed(rows)])
    assert page.selected()["id"] == key
    assert bar.value() == 23


def test_telegram_transcript_toggle_roundtrip(monkeypatch):
    app = QApplication.instance() or QApplication([])
    client = FakeClient()
    page = SettingsPage(client, ThemeManager(app), FakeController())
    page.render({"telegram_show_transcript": True, "telegram_allowed_user_ids": [42]})
    assert page.telegram_show_transcript.isChecked()
    page.telegram_show_transcript.click()
    calls = []
    monkeypatch.setattr(
        client, "request", lambda method, path, json: calls.append((method, path, json))
    )
    monkeypatch.setattr(page, "work", lambda job, done: job())
    page.save_telegram()
    method, path, payload = calls.pop()
    assert (method, path) == ("PATCH", "/settings")
    assert payload["telegram_show_transcript"] is False
    assert payload["telegram_allowed_user_ids"] == [42] and "telegram_token" not in payload


def test_offline_desktop_diagnostics(monkeypatch, tmp_path):
    import json
    import zipfile

    from second_mind.desktop import DiagnosticsDialog

    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.No)

    class Offline:
        def request(self, *args, **kwargs):
            raise RuntimeError("Core недоступен") from httpx.ConnectError("private-value")

    def wait(dialog):
        assert QThreadPool.globalInstance().waitForDone(15000)
        app.processEvents()
        assert dialog.controls.isEnabled()

    dialog = DiagnosticsDialog(None, Offline())
    wait(dialog)
    assert "Ограниченная" in dialog.viewer.toPlainText()
    assert "Core — Недоступен" in dialog.viewer.toPlainText()
    dialog.period.setCurrentIndex(3)
    dialog.run("report")
    wait(dialog)
    path, = list((tmp_path / "isolated-user-data" / "diagnostics").glob("*.zip"))
    with zipfile.ZipFile(path) as z:
        data = json.loads(z.read("report.json"))
        assert data["limited"] and data["minutes"] == 10080
        assert "private-value" not in str(data)
    recovery = DiagnosticsDialog(None, None, error="Core недоступен private-value")
    assert "private-value" not in recovery.info
    assert "connection" in recovery.info
