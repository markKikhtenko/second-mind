from __future__ import annotations

import ctypes
import html
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Callable
from contextlib import suppress
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from PySide6.QtCore import (
    QDate,
    QDateTime,
    QEvent,
    QObject,
    QRunnable,
    QSettings,
    QSize,
    Qt,
    QThreadPool,
    QTimer,
    QUrl,
    Signal,
    Slot,
    qVersion,
)
from PySide6.QtGui import (
    QBrush,
    QColor,
    QDesktopServices,
    QFont,
    QGuiApplication,
    QIcon,
    QKeyEvent,
    QPen,
    QPixmap,
    QTextCursor,
    QTextOption,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QBoxLayout,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDateTimeEdit,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGraphicsEllipseItem,
    QGraphicsLineItem,
    QGraphicsScene,
    QGraphicsSimpleTextItem,
    QGraphicsView,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QStackedWidget,
    QSystemTrayIcon,
    QTabBar,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextBrowser,
    QToolButton,
    QVBoxLayout,
    QWidget,
    QWizard,
    QWizardPage,
)

from . import __version__
from .attachment_ui import MODES, Center, VisionSettings, combo
from .config import ConfigManager, default_data_dir
from .diagnostic_log import COMPONENTS, LEVELS, PERIODS, STATES
from .diagnostic_report import archive, base_report, describe, save_archive
from .ui_theme import (
    DARK,
    LIGHT,
    Card,
    MetricCard,
    Palette,
    ResourceCard,
    StatusPill,
    format_bytes,
    format_duration,
    stylesheet,
    svg_icon,
)
from .user_errors import EMBEDDINGS, INTEGRATION, TELEGRAM, TIMEOUT, WHISPER

# Historical value used by v0.4.x. It is intentionally permanent: changing it
# would break Windows taskbar/Start identity during an in-place update.
APP_USER_MODEL_ID = "SecondMind.SecondMind.0.4"


def asset_path(name: str) -> Path:
    bundled = Path(getattr(sys, "_MEIPASS", Path(__file__).parent))
    candidates = (
        bundled / "second_mind" / "assets" / name,
        bundled / "assets" / name,
        Path(__file__).parent / "assets" / name,
    )
    return next((path for path in candidates if path.exists()), candidates[-1])


def application_icon() -> QIcon:
    icon_name = "app-icon.ico" if sys.platform == "win32" else "app-icon.svg"
    icon = QIcon(str(asset_path(icon_name)))
    return icon if not icon.isNull() else QIcon(str(asset_path("app-icon.svg")))


def local_datetime(value: Any) -> str:
    if not value:
        return "—"
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone().strftime(
            "%d.%m.%Y, %H:%M"
        )
    except (TypeError, ValueError):
        return str(value)


def local_due(value: Any) -> str:
    if not value:
        return "—"
    text = str(value)
    if len(text) == 10:
        try:
            return datetime.fromisoformat(text).strftime("%d.%m.%Y")
        except ValueError:
            pass
    return local_datetime(value)


STATUS_LABELS = {
    "open": "Открыта",
    "in_progress": "В работе",
    "completed": "Завершена",
    "cancelled": "Отменена",
    "active": "Активен",
    "paused": "Приостановлен",
    "archived": "В архиве",
    "scheduled": "Запланировано",
    "delivered": "Доставлено",
    "pending": "В очереди",
    "processed": "Обработано",
    "failed": "Ошибка",
    "indexed": "Проиндексирован",
    "clarification": "Уточнение",
    "pending_confirmation": "Ожидает подтверждения",
    "denied": "Нет доступа",
    "unchanged": "Без изменений",
}


def execution_route(details):
    if not details or not details.get("route"):
        return "—"
    route = "Быстрая команда" if details["route"] == "fast" else "Агент"
    generated = "да" if details["llm_generated"] else "нет"
    return f"{route} · генерация LLM {generated} · вызовов {details['llm_calls']}"


def execution_tools(details):
    if not details:
        return "—"
    names = details.get("tool_names", details.get("tools"))
    return (", ".join(names) or "—") if isinstance(names, list) else "—"


def human_status(value: Any) -> str:
    return STATUS_LABELS.get(str(value), str(value or "—"))


class ThemeManager(QObject):
    changed = Signal(str)

    def __init__(self, app: QApplication) -> None:
        super().__init__()
        self.app = app
        self.settings = QSettings("SecondMind", "Desktop")
        self.mode = str(self.settings.value("theme", "system"))
        self.app.installEventFilter(self)
        hints = QGuiApplication.styleHints()
        if hasattr(hints, "colorSchemeChanged"):
            hints.colorSchemeChanged.connect(
                lambda _value: self.apply() if self.mode == "system" else None
            )

    @property
    def dark(self) -> bool:
        if self.mode == "dark":
            return True
        if self.mode == "light":
            return False
        return QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark

    @property
    def palette(self) -> Palette:
        return DARK if self.dark else LIGHT

    def apply(self) -> None:
        self.app.setStyleSheet(stylesheet(self.palette))
        self.changed.emit(self.mode)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.Show and isinstance(watched, QDialog):
            self._localize_dialog(watched)
        return super().eventFilter(watched, event)

    def _localize_dialog(self, dialog: QDialog) -> None:
        labels = {
            QDialogButtonBox.StandardButton.Yes: "Да",
            QDialogButtonBox.StandardButton.No: "Нет",
            QDialogButtonBox.StandardButton.Close: "Закрыть",
            QDialogButtonBox.StandardButton.Cancel: "Отмена",
            QDialogButtonBox.StandardButton.Save: "Сохранить",
            QDialogButtonBox.StandardButton.Ok: "ОК",
        }
        for box in dialog.findChildren(QDialogButtonBox):
            for button in box.buttons():
                text = labels.get(box.standardButton(button))
                if text:
                    button.setText(text)
        if isinstance(dialog, QMessageBox):
            # A local rule keeps system/native QMessageBox palettes readable even
            # when Windows reports a dark color scheme while the app uses light.
            dialog.setStyleSheet(
                f"""
                QMessageBox {{
                    background-color: {self.palette.surface};
                    color: {self.palette.text};
                }}
                QMessageBox QLabel {{
                    background: transparent;
                    color: {self.palette.text};
                }}
                QMessageBox QPushButton {{
                    background: {self.palette.accent};
                    color: white;
                    border: 1px solid {self.palette.accent};
                    border-radius: 8px;
                    min-height: 34px;
                    padding: 0 13px;
                    font-weight: 600;
                }}
                """
            )
            for button in dialog.buttons():
                text = labels.get(dialog.standardButton(button))
                if text:
                    button.setText(text)

    def set_mode(self, mode: str) -> None:
        if mode in {"system", "light", "dark"}:
            self.mode = mode
            self.settings.setValue("theme", mode)
            self.apply()


class ApiClient:
    def __init__(self, base_url: str) -> None:
        self.base_url = base_url.rstrip("/")

    def request(self, method: str, path: str, **kwargs: Any) -> Any:
        with httpx.Client(timeout=kwargs.pop("timeout", 30), trust_env=False) as client:
            try:
                response = client.request(method, f"{self.base_url}/api{path}", **kwargs)
            except httpx.TimeoutException as exc:
                raise RuntimeError(TIMEOUT) from exc
            except httpx.RequestError as exc:
                raise RuntimeError("Core недоступен. Запустите Core в настройках приложения.") from exc
            try:
                response.raise_for_status()
            except httpx.HTTPStatusError as exc:
                payload = None
                try:
                    payload = response.json()
                    detail = payload.get("detail") if isinstance(payload, dict) else None
                except ValueError:
                    detail = None
                if response.status_code in (408, 504):
                    raise RuntimeError(TIMEOUT) from exc
                if response.status_code == 503 and isinstance(payload, dict):
                    if detail in (TELEGRAM, TIMEOUT) or payload.get("component") in {"llm", "embeddings"}:
                        raise RuntimeError(detail) from exc
                    for prefix, hint in (("/telegram/", TELEGRAM), ("/speech/", WHISPER),
                                         ("/integrations/", INTEGRATION), ("/calendar/", INTEGRATION)):
                        if path.startswith(prefix):
                            raise RuntimeError(TIMEOUT if detail == TIMEOUT else hint) from exc
                safe_path = f"/api{path.partition('?')[0]}"
                reason = f" {response.reason_phrase}" if response.reason_phrase else ""
                diagnostic = f"{method.upper()} {safe_path} — HTTP {response.status_code}{reason}"
                if detail:
                    diagnostic = f"{diagnostic}: {self._redact_detail(str(detail))}"
                raise RuntimeError(diagnostic) from exc
            if path == "/diagnostics/report":
                if response.headers.get("content-type") != "application/zip":
                    raise RuntimeError("Core вернул неверный формат отчёта")
                return response.content
            return None if response.status_code == 204 else response.json()

    @staticmethod
    def _redact_detail(detail: str) -> str:
        redacted = re.sub(
            r"(?i)\b(bearer)\s+\S+",
            r"\1 ***",
            detail,
        )
        redacted = re.sub(
            r"(?i)\b(token|secret|password|api[-_ ]?key)(\s*[:=]\s*)[^\s,;]+",
            r"\1\2***",
            redacted,
        )
        return re.sub(r"\b\d{5,12}:[A-Za-z0-9_-]{20,}\b", "***", redacted)


class WorkerSignals(QObject):
    result = Signal(object)
    error = Signal(str)


class Worker(QRunnable):
    def __init__(self, operation: Callable[[], Any]) -> None:
        super().__init__()
        self.operation = operation
        self.signals = WorkerSignals()

    def run(self) -> None:
        try:
            result = self.operation()
        except Exception as exc:
            with suppress(RuntimeError):
                self.signals.error.emit(str(exc))
        else:
            with suppress(RuntimeError):
                self.signals.result.emit(result)


class WorkerBridge(QObject):
    """Deliver worker callbacks on the GUI thread and keep the runnable alive."""

    def __init__(
        self,
        worker: Worker,
        success: Callable[[Any], None],
        error: Callable[[str], None],
        parent: QObject,
    ) -> None:
        super().__init__(parent)
        self.worker: Worker | None = worker
        self.success = success
        self.error = error

    @Slot(object)
    def deliver_result(self, value: Any) -> None:
        try:
            self.success(value)
        finally:
            self.worker = None
            self.deleteLater()

    @Slot(str)
    def deliver_error(self, message: str) -> None:
        try:
            self.error(message)
        finally:
            self.worker = None
            self.deleteLater()


class ServiceController:
    def __init__(self, api_url: str) -> None:
        self.api_url = api_url

    def running(self) -> bool:
        try:
            return httpx.get(f"{self.api_url}/api/ping", timeout=2).is_success
        except httpx.HTTPError:
            return False

    def start(self) -> None:
        if self.running():
            return
        if getattr(sys, "frozen", False):
            executable = Path(sys.executable)
            command = [
                str(executable.parent.parent / "second-mind-core" / "second-mind-core.exe")
            ]
        else:
            command = [sys.executable, "-m", "second_mind.server"]
        flags = 0
        if sys.platform == "win32":
            flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            creationflags=flags,
        )
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            if self.running():
                return
            time.sleep(0.25)
        raise RuntimeError("Core не запустился за 120 секунд")

    def stop(self) -> None:
        if not self.running():
            return
        with suppress(httpx.HTTPError):
            httpx.post(f"{self.api_url}/api/system/shutdown", timeout=5)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if not self.running():
                return
            time.sleep(0.25)
        raise RuntimeError("Core не завершился за 30 секунд")

    def restart(self) -> None:
        self.stop()
        self.start()


class BasePage(QWidget):
    def __init__(
        self,
        client: ApiClient,
        theme: ThemeManager,
        title: str,
        subtitle: str = "",
    ) -> None:
        super().__init__()
        self.client = client
        self.theme = theme
        self.pool = QThreadPool.globalInstance()
        self.layout = QVBoxLayout(self)
        self.layout.setContentsMargins(28, 24, 28, 24)
        self.layout.setSpacing(18)
        header = QHBoxLayout()
        titles = QVBoxLayout()
        titles.setSpacing(3)
        heading = QLabel(title)
        heading.setObjectName("pageTitle")
        titles.addWidget(heading)
        if subtitle:
            description = QLabel(subtitle)
            description.setObjectName("pageSubtitle")
            description.setWordWrap(True)
            titles.addWidget(description)
        header.addLayout(titles, 1)
        self.actions = QHBoxLayout()
        header.addLayout(self.actions)
        self.layout.addLayout(header)

    def work(
        self,
        operation: Callable[[], Any],
        success: Callable[[Any], None],
        error: Callable[[str], None] | None = None,
    ) -> None:
        worker = Worker(operation)
        bridge = WorkerBridge(worker, success, error or self.show_error, self)
        worker.signals.result.connect(
            bridge.deliver_result, Qt.ConnectionType.QueuedConnection
        )
        worker.signals.error.connect(
            bridge.deliver_error, Qt.ConnectionType.QueuedConnection
        )
        self.pool.start(worker)

    def button(
        self,
        text: str,
        icon: str,
        callback: Callable[[], None],
        *,
        kind: str = "secondary",
    ) -> QPushButton:
        button = QPushButton(text)
        button.setIcon(svg_icon(icon, self.theme.palette.muted))
        button.setIconSize(QSize(17, 17))
        button.setProperty("kind", kind)
        button.clicked.connect(lambda _checked=False: callback())
        return button

    def retry_check(self, message: str, check: Callable[[], None]) -> None:
        dialog = DiagnosticsDialog(self, self.client, error=message, retry=check)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            check()

    def show_error(self, message: str) -> None:
        dialog = DiagnosticsDialog(self, self.client, error=message)
        dialog.exec()

    def refresh(self) -> None:
        pass


class DiagnosticsDialog(QDialog):
    """Reuse the desktop worker bridge, including when Core did not start."""

    def __init__(self, parent, client, *, initial="check", error="", retry=None):
        super().__init__(parent)
        self.client = client
        self.setWindowTitle("Диагностика Second Mind")
        self.resize(900, 630)
        layout = QVBoxLayout(self)
        self.controls = QWidget()
        buttons = QVBoxLayout(self.controls)
        buttons.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.controls)

        def row():
            line = QHBoxLayout()
            buttons.addLayout(line)
            return line

        def add(line, label, action):
            button = QPushButton(label)
            button.setProperty("kind", "secondary")
            button.clicked.connect(lambda _checked=False: action())
            line.addWidget(button)
            return button

        main = row()
        self.period = QComboBox()
        for value, text in PERIODS.items():
            self.period.addItem(text, value)
        self.period.setCurrentIndex(1)
        main.addWidget(self.period)
        if client:
            add(main, "Проверить систему", lambda: self.run("check"))
        add(main, "Сформировать отчёт", lambda: self.run("report"))
        main.addStretch()
        add(main, "Скопировать техническую информацию", self.copy_info)
        if client:
            probes = row()
            add(probes, "Проверить Runtime", lambda: self.run("runtime"))
            add(probes, "Тестовый запрос к модели", lambda: self.run("generate"))
            add(probes, "Telegram · getMe", lambda: self.run("getme"))
            probes.addStretch()
        self.component = QComboBox()
        self.component.addItem("Все компоненты", None)
        for key, label in COMPONENTS.items():
            self.component.addItem(label, key)
        self.level = QComboBox()
        self.level.addItem("Все уровни", None)
        for key, label in LEVELS.items():
            self.level.addItem(label, key)
        if client:
            filters = row()
            filters.addWidget(self.component)
            filters.addWidget(self.level)
            add(filters, "Журнал ошибок", lambda: self.run("errors"))
            filters.addStretch()
            if parent and hasattr(parent.window(), "open_page"):
                add(filters, "К настройкам", self.open_settings)
        if retry:
            add(main, "Повторить", self.accept)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.status)
        self.viewer = QPlainTextEdit()
        self.viewer.setReadOnly(True)
        layout.addWidget(self.viewer, 1)
        self.info = ""
        if error:
            self.status.setText(error[:450])
            part = self.error_component(error)
            self.component.setCurrentIndex(max(0, self.component.findData(part)))
            code = (
                "timeout"
                if error == TIMEOUT
                else "connection"
                if part in ("core", "telegram", "runtime")
                else "failed"
            )
            self.info = f"Second Mind {__version__} · {part} · {code}\n" + describe(
                part, dict(state="error", code=code)
            )
            self.viewer.setPlainText(self.info)
        elif initial == "report":
            self.status.setText(
                "Выберите период и нажмите «Сформировать отчёт». Архив сохраняется только на этом компьютере."
            )
        else:
            self.run(initial)

    def error_component(self, message):
        if "Core" in message:
            return "core"
        for pattern, key in (
            ("telegram", "telegram"),
            ("whisper", "whisper"),
            ("embedding", "embedding"),
            ("интеграц", "calendar"),
            ("lm studio", "runtime"),
            ("модел", "llm"),
            ("updates", "updates"),
            ("storage", "backup"),
            ("mcp", "mcp"),
        ):
            if pattern in message.casefold():
                return key
        page = getattr(self.parent().window(), "current_page", "") if self.parent() else ""
        return {
            "assistant": "llm",
            "playground": "llm",
            "storage": "backup",
            "integrations": "calendar",
            "telegram": "telegram",
            "updates": "updates",
            "models": "llm",
        }.get(page, "desktop")

    def open_settings(self):
        part = self.component.currentData()
        window = self.parent().window()
        self.reject()
        if part in ("ocr", "vision"):
            window.open_page("models")
            VisionSettings(window.pages["models"]).exec()
        elif part in ("calendar", "mcp"):
            window.open_page("integrations")
            window.pages["integrations"].tabs.setCurrentIndex(3 if part == "mcp" else 4)
        elif part in ("backup", "disk", "sqlite"):
            window.open_page("storage")
        elif part in ("updates", "automations"):
            window.open_page(part)
        else:
            window.open_page("settings")
            tab = {
                "runtime": 1,
                "llm": 1,
                "embedding": 1,
                "vision": 1,
                "telegram": 2,
                "whisper": 3,
            }.get(part, 0)
            window.pages["settings"].tabs.setCurrentIndex(tab)

    def copy_info(self):
        if self.info:
            QApplication.clipboard().setText(self.info)
            self.status.setText("Техническая информация скопирована.")

    def run(self, action):
        self.controls.setEnabled(False)
        self.status.setText("Собираем данные…" if action == "report" else "Выполняем проверку…")
        params = dict(
            minutes=self.period.currentData(), desktop_version=__version__, qt_version=qVersion()
        )
        filters = {"minutes": params["minutes"]}
        for key, box in (("component", self.component), ("level", self.level)):
            if box.currentData():
                filters[key] = box.currentData()
        client = self.client

        def operation():
            if action == "errors":
                return client.request("GET", "/diagnostics/errors", params=filters)
            if action == "getme":
                client.request("POST", "/telegram/test", timeout=60)
                return "Telegram · getMe — соединение установлено."
            if action in ("runtime", "generate"):
                return client.request("POST", f"/diagnostics/{action}", timeout=75)
            limited = client is None
            try:
                if client:
                    result = client.request(
                        "POST", f"/diagnostics/{action}", params=params, timeout=35
                    )
            except RuntimeError as exc:
                if not isinstance(exc.__cause__, httpx.RequestError):
                    raise
                limited = True
            if limited:
                result = base_report(default_data_dir(), limited=True, **params)
                if action == "report":
                    result = archive(result)
            if action == "report":
                return save_archive(default_data_dir(), result), limited
            return result

        worker = Worker(operation)
        bridge = WorkerBridge(
            worker, lambda value: self.finished_check(action, value), self.failed, self
        )
        worker.signals.result.connect(bridge.deliver_result, Qt.ConnectionType.QueuedConnection)
        worker.signals.error.connect(bridge.deliver_error, Qt.ConnectionType.QueuedConnection)
        QThreadPool.globalInstance().start(worker)

    def failed(self, message):
        self.controls.setEnabled(True)
        self.status.setText(message[:450])
        self.info = (
            "Second Mind "
            + __version__
            + " · "
            + describe(self.error_component(message), dict(state="error", code="probe"))
        )
        self.viewer.setPlainText(self.info)

    def finished_check(self, action, value):
        self.controls.setEnabled(True)
        self.status.setText("Готово")
        if action == "report":
            path, limited = value
            self.status.setText(("Ограниченный отчёт Desktop. " if limited else "") + str(path))
            if (
                QMessageBox.question(
                    self, "Отчёт сохранён", f"{path.name}\nОткрыть папку с архивом?"
                )
                == QMessageBox.StandardButton.Yes
            ):
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent)))
            return
        if action == "errors":
            self.info = (
                "\n\n".join(
                    f"{local_datetime(e['time'])} · {COMPONENTS[e['component']]} · {LEVELS[e['level']]} · {e['code']} × {e['count']}\n"
                    f"{e['cause']}. {e['action']}\nПоследняя операция · {e['operation_id']}"
                    for e in value
                )
                or "За выбранный период ошибок по этому фильтру нет."
            )
        elif action == "getme":
            self.info = value
        elif action == "generate":
            rows = [describe("llm", value)]
            for key, label in (
                ("elapsed_ms", "Время ответа, мс"),
                ("prompt_tokens", "Токены запроса"),
                ("completion_tokens", "Токены ответа"),
                ("total_tokens", "Всего токенов"),
                ("tokens_per_second", "Генерация, токенов/с"),
                ("effective_tokens_per_second", "За всё время ответа, токенов/с"),
            ):
                if key in value:
                    rows.append(f"{label} — {value[key]}")
            self.info = "\n".join(rows)
        else:
            checks = value["components"] if action == "check" else value
            first_issue = next((k for k in COMPONENTS if checks.get(k, {}).get("code")), None)
            self.component.setCurrentIndex(max(0, self.component.findData(first_issue)))
            rows = [describe(k, checks[k]) for k in COMPONENTS if k in checks]
            if value.get("limited"):
                rows.insert(0, "Ограниченная диагностика Desktop")
            if "whisper" in checks and "loaded" in checks["whisper"]:
                rows.append(
                    "Whisper · модель "
                    + ("загружена" if checks["whisper"]["loaded"] else "не загружена")
                )
            if "queues" in value:
                q = value["queues"]
                rows.append(
                    f"В очереди · запросы — {q['chat']}, индексация — {q['index']}, автоматизации — {q['automations']}, события — {q['events']}"
                )
            tg = checks.get("telegram", {})
            if "inbox" in tg:
                rows.extend(
                    [
                        "",
                        "Telegram · polling " + ("работает" if tg["polling"] else "остановлен"),
                        f"Входящие — {tg['inbox']}, с ошибками — {tg['inbox_failed']}. Outbox — {tg['outbox']}, с ошибками — {tg['failed']}.",
                        f"Не отправлено — {tg['unsent']}. Последняя доставка — {local_datetime(tg['last_delivery']) if tg['last_delivery'] else 'нет данных'}",
                    ]
                )
                for key in ("dns", "tls", "api", "proxy"):
                    if key in tg:
                        rows.append(f"{key.upper()} — {STATES.get(tg[key], 'нет данных')}")
            hw = value.get("hardware", {})
            for key, label in (
                ("disk_free_bytes", "Свободно на диске"),
                ("ram_used_bytes", "Занято RAM"),
                ("ram_total_bytes", "Всего RAM"),
            ):
                if key in hw:
                    rows.append(f"{label} — {format_bytes(hw[key])}")
            if "vram_used_mb" in hw and "vram_total_mb" in hw:
                rows.append(f"VRAM — {hw['vram_used_mb']} / {hw['vram_total_mb']} МиБ")
            self.info = "\n".join(rows)
        self.viewer.setPlainText(self.info)


class DashboardPage(BasePage):
    health_changed = Signal(dict)

    def __init__(self, client: ApiClient, theme: ThemeManager) -> None:
        super().__init__(
            client,
            theme,
            "Обзор",
            "Состояние локального ядра, моделей, очередей и ресурсов в реальном времени.",
        )
        self.details_button = self.button("Подробнее", "logs", lambda: self.show_error(self.summary.text()))
        self.details_button.hide()
        self.actions.addWidget(self.details_button)
        self.actions.addWidget(self.button("Обновить", "refresh", self.refresh))
        self.summary = QLabel("Подключение к Core…")
        self.summary.setProperty("role", "muted")
        self.layout.addWidget(self.summary)
        grid = QGridLayout()
        grid.setSpacing(12)
        self.metrics: dict[str, MetricCard] = {}
        definitions = (
            ("core", "Core", "overview"),
            ("runtime", "LM Studio Runtime", "models"),
            ("model", "Текущая модель", "skills"),
            ("telegram", "Telegram", "telegram"),
            ("speech", "Whisper", "assistant"),
            ("mcp", "MCP", "tools"),
            ("requests", "Запросы", "logs"),
            ("queue", "Очередь", "inbox"),
        )
        for index, (key, title, icon) in enumerate(definitions):
            card = MetricCard(title, icon)
            self.metrics[key] = card
            grid.addWidget(card, index // 4, index % 4)
        for column in range(4):
            grid.setColumnStretch(column, 1)
        self.layout.addLayout(grid)
        self.proactive = QLabel()
        self.proactive.setWordWrap(True)
        self.proactive.setTextFormat(Qt.TextFormat.PlainText)
        self.layout.addWidget(self.proactive)
        section = QLabel("Ресурсы")
        section.setObjectName("sectionTitle")
        self.layout.addWidget(section)
        resources = QGridLayout()
        resources.setSpacing(12)
        self.cpu = ResourceCard("CPU", theme.palette.accent)
        self.ram = ResourceCard("Оперативная память", "#41b8d5")
        self.gpu = ResourceCard("GPU", "#52d29a")
        self.vram = ResourceCard("Видеопамять", "#f2bd58")
        for column, card in enumerate((self.cpu, self.ram, self.gpu, self.vram)):
            resources.addWidget(card, 0, column)
            resources.setColumnStretch(column, 1)
        self.layout.addLayout(resources)
        lower = QGridLayout()
        lower.setSpacing(12)
        activity = Card()
        heading = QLabel("Последние действия")
        heading.setObjectName("sectionTitle")
        self.activity = QTableWidget(0, 4)
        self.activity.setHorizontalHeaderLabels(["Время", "Компонент", "Действие", "Статус"])
        self.activity.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.activity.verticalHeader().setVisible(False)
        self.activity.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.activity.setMaximumHeight(220)
        activity.body.addWidget(heading)
        activity.body.addWidget(self.activity)
        lower.addWidget(activity, 0, 0, 1, 2)
        state = Card()
        heading = QLabel("Данные и версия")
        heading.setObjectName("sectionTitle")
        self.data_state = QLabel("—")
        self.data_state.setWordWrap(True)
        self.last_error = QLabel("Ошибок не зарегистрировано")
        self.last_error.setWordWrap(True)
        self.last_error.setProperty("role", "muted")
        state.body.addWidget(heading)
        state.body.addWidget(self.data_state)
        state.body.addWidget(self.last_error)
        state.body.addStretch()
        lower.addWidget(state, 0, 2)
        lower.setColumnStretch(0, 1)
        lower.setColumnStretch(1, 1)
        lower.setColumnStretch(2, 1)
        self.layout.addLayout(lower, 1)
        self._busy = False
        self.timer = QTimer(self)
        self.timer.setInterval(4000)
        self.timer.timeout.connect(self.refresh)
        self.timer.start()

    def refresh(self) -> None:
        if self._busy:
            return
        self._busy = True
        self.work(
            lambda: self.client.request("GET", "/health", timeout=15),
            self.render,
            self.failed,
        )

    def failed(self, message: str) -> None:
        self._busy = False
        self.details_button.show()
        self.summary.setText(f"Core недоступен: {message}")
        self.metrics["core"].set_value("Отключён", "Проверьте службу Core")
        self.health_changed.emit({"online": False})

    def render(self, data: dict[str, Any]) -> None:
        self._busy = False
        self.details_button.hide()
        self.health_changed.emit({"online": True, **data})
        self.summary.setText(
            f"Данные локальных компонентов • обновлено {local_datetime(data.get('time'))}"
        )
        self.metrics["core"].set_value(
            "Работает",
            f"{data['core']['version']} • {format_duration(data.get('uptime_seconds'))}",
        )
        if stats := data.get("automations"):
            self.proactive.setText(f"Автоматизации · {stats['active']} активны   ·   ближайший запуск {local_datetime(stats['upcoming'])}   ·   сегодня {stats['completed']} выполнено, {stats['failed']} ошибок   ·   в очереди {stats['pending']} заданий, {stats['notifications']} уведомлений   ·   LLM {stats['calls']} вызовов / {stats['tokens']} токенов   ·   {stats['duration_ms']/1000:.1f} с")
        if data.get("workspace"):
            self.proactive.setText(self.proactive.text()+"\n"+"   •   ".join(data["workspace"].splitlines()))
        llm = data.get("llm", {})
        self.metrics["runtime"].set_value(
            "Доступен" if llm.get("available") else "Недоступен",
            f"Моделей: {llm.get('models', 0)}"
            if llm.get("available")
            else "Запустите сервер в LM Studio и проверьте порт.",
        )
        self.metrics["model"].set_value(
            str(llm.get("current_model") or "Не выбрана"),
            {
                "loaded": "Загружена в Runtime",
                "loading": "Загружается в Runtime",
                "available": "Загрузите модель в LM Studio",
                "unavailable": "Недоступна",
            }.get(
                str(llm.get("current_model_status")),
                "Ожидание Runtime" if not llm.get("available") else "Статус неизвестен",
            ),
        )
        telegram = data.get("telegram", {})
        self.metrics["telegram"].set_value(
            "Запущен" if telegram.get("running") else "Остановлен",
            "Настроен" if telegram.get("configured") else "Токен не настроен",
        )
        speech = data.get("speech", {})
        self.metrics["speech"].set_value(
            "Загружен" if speech.get("loaded") else "Не загружен",
            f"{speech.get('model', '—')} • {speech.get('device', '—')}",
        )
        mcp = data.get("mcp", {})
        self.metrics["mcp"].set_value(
            "Готов" if mcp.get("available") else "Недоступен",
            f"Инструментов: {mcp.get('tools', 0)}",
        )
        self.metrics["requests"].set_value(
            str(data.get("requests", 0)),
            f"Среднее время: {data.get('average_request_ms', 0):.0f} мс",
        )
        queue = data.get("queue", {})
        orchestrator = data.get("orchestrator", {})
        current = orchestrator.get("current") or {}
        self.metrics["queue"].set_value(
            str(orchestrator.get("queue_depth", 0)),
            f"{current.get('agent_id', 'Свободно')} • inbox: {queue.get('pending', 0)}",
        )
        system = data.get("system", {})
        cpu = float(system.get("cpu_percent", 0))
        ram = float(system.get("ram_percent", 0))
        self.cpu.update_value(cpu)
        self.ram.update_value(
            ram,
            f"{format_bytes(system.get('ram_used_bytes'))} / {format_bytes(system.get('ram_total_bytes'))}",
        )
        gpu = system.get("gpu")
        if gpu:
            utilization = float(gpu.get("utilization_percent", 0))
            total = float(gpu.get("vram_total_mb", 0))
            used = float(gpu.get("vram_used_mb", 0))
            self.gpu.update_value(utilization, f"{utilization:.0f}% • {gpu.get('name', 'GPU')}")
            self.vram.update_value(used / total * 100 if total else 0, f"{used:.0f} / {total:.0f} МБ")
        else:
            self.gpu.update_value(0, "Не обнаружен")
            self.vram.update_value(0, "Нет данных")
        rows = data.get("recent_activity", [])
        self.activity.setRowCount(len(rows))
        for row_index, row in enumerate(rows):
            values = (
                local_datetime(row.get("created_at")),
                row.get("agent", "—"),
                str(row.get("action", "—")).replace("_", " "),
                human_status(row.get("status")),
            )
            for column, value in enumerate(values):
                self.activity.setItem(row_index, column, QTableWidgetItem(str(value)))
        self.data_state.setText(
            f"Задачи: {data.get('open_tasks', 0)}\n"
            f"Записи памяти: {data.get('memories', 0)}\n"
            f"Версия: {data['core']['version']}"
        )
        error = data.get("last_error")
        self.last_error.setText(
            f"Последняя ошибка: {str(error.get('action', '')).replace('_', ' ')} • "
            f"{local_datetime(error.get('created_at'))}"
            if error
            else "Ошибок не зарегистрировано"
        )


class AutoHeightTextBrowser(QTextBrowser):
    def loadResource(self,kind,url):
        # Markdown must not read local files or fetch remote images.
        return None

    def __init__(self) -> None:
        super().__init__()
        self.document().documentLayout().documentSizeChanged.connect(
            lambda _size: self.update_height()
        )
        self.document().contentsChanged.connect(self.update_height)

    def resizeEvent(self, event: Any) -> None:
        super().resizeEvent(event)
        QTimer.singleShot(0, self, self.update_height)

    def update_height(self) -> None:
        width = max(80, self.viewport().width())
        if abs(self.document().textWidth() - width) > 1:
            self.document().setTextWidth(width)
        document_height = self.document().documentLayout().documentSize().height()
        margins = self.contentsMargins()
        wanted = max(
            34,
            math.ceil(document_height)
            + margins.top()
            + margins.bottom()
            + self.frameWidth() * 2
            + 3,
        )
        if self.height() != wanted:
            self.setFixedHeight(wanted)


def fenced_code(text: str):
    """Keep the original whitespace instead of copying rendered Markdown."""
    fence = ""
    lines = []
    for line in text.splitlines():
        if not fence:
            if match := re.match(r"^ {0,3}(`{3,}|~{3,})", line):
                fence = match[1]
        elif line.strip().startswith(fence) and not line.strip().strip(fence[0]):
            yield "\n".join(lines)
            lines = []
            fence = ""
        else:
            lines.append(line)
    if lines:
        yield "\n".join(lines)


class MessageBubble(QFrame):
    def __init__(self, role: str, text: str, theme: ThemeManager, timing: str = "") -> None:
        super().__init__()
        palette = theme.palette
        user = role == "user"
        self.theme = theme
        self.user = user
        self.code_blocks = []
        theme.changed.connect(self.apply_theme)
        self.setMaximumWidth(820)
        body = QVBoxLayout(self)
        body.setContentsMargins(14, 10, 14, 10)
        top = QHBoxLayout()
        author = QLabel("Вы" if user else "Second Mind")
        author.setStyleSheet("font-weight:700;")
        copy = QToolButton()
        copy.setProperty("kind", "ghost")
        copy.setIcon(svg_icon("copy", palette.muted))
        copy.setToolTip("Копировать сообщение" if user else "Копировать ответ")
        copy.setAccessibleName(copy.toolTip())
        copy.setStyleSheet("padding:0; min-height:0;")
        copy.setFixedSize(28, 28)
        copy.clicked.connect(
            lambda _checked=False: QApplication.clipboard().setText(text)
        )
        top.addWidget(author)
        top.addStretch()
        if timing:
            duration = QLabel(timing)
            duration.setProperty("role", "muted")
            top.addWidget(duration)
        top.addWidget(copy)
        browser = AutoHeightTextBrowser()
        browser.setStyleSheet("padding:0; border:0; background:transparent; min-height:0;")
        browser.setOpenExternalLinks(False)
        browser.setOpenLinks(False)
        option = browser.document().defaultTextOption()
        option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        browser.document().setDefaultTextOption(option)
        browser.document().setDefaultStyleSheet(
            f"body{{color:{palette.text};font-family:'Segoe UI';font-size:13px;}}"
            f"pre{{background:{palette.code};border-radius:8px;padding:10px;white-space:pre-wrap;}}"
            "code{font-family:'Cascadia Code','Consolas';} p{white-space:pre-wrap;}"
        )
        browser.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        browser.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        browser.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        browser.setMarkdown(text)
        # Qt Markdown marks preformatted lines as non-wrapping even in narrow windows.
        block = browser.document().begin()
        while block.isValid():
            if block.blockFormat().nonBreakableLines():
                self.code_blocks.append(block)
            block = block.next()
        self.apply_theme()
        QTimer.singleShot(0, browser, browser.update_height)
        body.addLayout(top)
        body.addWidget(browser)
        blocks = list(fenced_code(text))
        for index, code in enumerate(blocks, 1):
            caption = "Копировать код" + (f" · блок {index}" if len(blocks) > 1 else "")
            button = QPushButton(caption)
            button.setProperty("kind", "secondary")
            button.setIcon(svg_icon("copy", palette.muted))
            button.clicked.connect(lambda _checked=False, value=code: QApplication.clipboard().setText(value))
            body.addWidget(button, alignment=Qt.AlignmentFlag.AlignLeft)

    def apply_theme(self):
        palette = self.theme.palette
        self.setStyleSheet(
            f"QFrame{{background:{palette.accent_soft if self.user else palette.surface};"
            f"border:1px solid {palette.accent if self.user else palette.border};border-radius:12px;}}"
            "QLabel,QTextBrowser,QToolButton{border:0;background:transparent;}"
        )
        for block in self.code_blocks:
            fmt = block.blockFormat()
            fmt.setNonBreakableLines(False)
            fmt.setBackground(QColor(palette.code))
            QTextCursor(block).setBlockFormat(fmt)


class ComposerEdit(QPlainTextEdit):
    submit = Signal()
    pasted=Signal(object)
    def canInsertFromMimeData(self,data):
        return data.hasImage() or data.hasUrls() or super().canInsertFromMimeData(data)
    def insertFromMimeData(self,data):
        if data.hasUrls() and any(url.isLocalFile() for url in data.urls()):
            self.pasted.emit([Path(url.toLocalFile()) for url in data.urls() if url.isLocalFile()])
        elif data.hasImage():
            self.pasted.emit(data.imageData())
        else:
            super().insertFromMimeData(data)


    def keyPressEvent(self, event: QKeyEvent) -> None:
        if (
            event.key() in {Qt.Key.Key_Return, Qt.Key.Key_Enter}
            and not event.modifiers() & (Qt.KeyboardModifier.ShiftModifier | Qt.KeyboardModifier.AltModifier)
        ):
            self.submit.emit()
            return
        super().keyPressEvent(event)


class ChatPage(BasePage):
    def __init__(self, client: ApiClient, theme: ThemeManager) -> None:
        super().__init__(
            client,
            theme,
            "Ассистент",
            "Локальный диалог с историей, Markdown, файлами и прозрачными вызовами инструментов.",
        )
        self.actions.addWidget(
            self.button("Новый диалог", "plus", self.new_conversation, kind="secondary")
        )
        body = QHBoxLayout()
        body.setSpacing(12)
        history = Card(padding=10)
        history.setMinimumWidth(155)
        history.setMaximumWidth(245)
        title = QLabel("История")
        title.setObjectName("sectionTitle")
        self.conversations = QListWidget()
        self.conversations.setFrameShape(QFrame.Shape.NoFrame)
        self.conversations.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.conversations.currentItemChanged.connect(self.load_conversation)
        history.body.addWidget(title)
        history.body.addWidget(self.conversations, 1)
        history.body.addWidget(
            self.button("Удалить", "delete", self.delete_conversation, kind="ghost")
        )
        body.addWidget(history, 1)
        chat = Card(padding=0)
        chat.body.setSpacing(0)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        host = QWidget()
        self.messages = QVBoxLayout(host)
        self.messages.setContentsMargins(18, 18, 18, 18)
        self.messages.setSpacing(12)
        self.messages.addStretch()
        self.scroll.setWidget(host)
        chat.body.addWidget(self.scroll, 1)
        self.follow_latest = True
        self.latest = QPushButton("Вниз ↓")
        self.latest.setToolTip("К последнему сообщению")
        self.latest.setProperty("kind", "secondary")
        self.latest.clicked.connect(self.to_latest)
        self.latest.hide()
        self.actions.addWidget(self.latest)
        bar = self.scroll.verticalScrollBar()
        bar.valueChanged.connect(self.track_scroll)
        bar.rangeChanged.connect(self.follow_scroll)
        separator = QFrame()
        separator.setObjectName("separator")
        chat.body.addWidget(separator)
        composer = QWidget()
        composer_layout = QVBoxLayout(composer)
        composer_layout.setContentsMargins(14, 12, 14, 14)
        self.clipboard_folder=tempfile.TemporaryDirectory(prefix="second-mind-clipboard-")
        self.attachments = QListWidget()
        self.attachments.setMaximumHeight(90)
        self.attachments.setIconSize(QSize(55,40))
        self.attachments.itemDoubleClicked.connect(self.remove_file)
        self.attachments.setProperty("role", "muted")
        self.attachments.hide()
        self.input = ComposerEdit()
        self.input.setPlaceholderText("Enter — отправить · Shift+Enter — новая строка")
        self.input.setMaximumHeight(110)
        self.input.submit.connect(self.submit)
        self.input.pasted.connect(self.add_files)
        self.setAcceptDrops(True)
        self.mode=combo({None:"Из настроек",**MODES})
        actions = QHBoxLayout()
        attach = QToolButton()
        attach.setProperty("kind", "ghost")
        attach.setIcon(svg_icon("attachment", theme.palette.muted))
        attach.setToolTip("Прикрепить файлы или изображения")
        attach.clicked.connect(self.attach_files)
        self.stage = QLabel("Готов к запросу")
        self.stage.setProperty("role", "muted")
        self.stage.setWordWrap(True)
        self.stage.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.error_details = self.button("Подробнее", "logs", lambda: self.show_error(self.last_error))
        self.error_details.hide()
        actions.addWidget(self.error_details)
        self.cancel_request = QPushButton("Отменить")
        self.cancel_request.setProperty("kind", "ghost")
        self.cancel_request.setEnabled(False)
        self.cancel_request.clicked.connect(self.cancel_active_request)
        self.send = QPushButton("Отправить")
        self.send.setIcon(svg_icon("send", "#ffffff"))
        self.send.clicked.connect(self.submit)
        actions.addWidget(attach)
        actions.addWidget(self.mode)
        actions.addStretch()
        actions.addWidget(self.cancel_request)
        actions.addWidget(self.send)
        composer_layout.addWidget(self.attachments)
        composer_layout.addWidget(self.input)
        composer_layout.addLayout(actions)
        composer_layout.addWidget(self.stage)
        chat.body.addWidget(composer)
        body.addWidget(chat, 3)
        self.layout.addLayout(body, 1)
        self.conversation_id: str | None = None
        self.files: list[Path] = []
        self.welcome: QWidget | None = None
        self.active_run_id: str | None = None
        self.request_started = 0.0
        self.status_polling = False
        self.cancel_requested = False
        self.progress_timer = QTimer(self)
        self.progress_timer.setInterval(800)
        self.progress_timer.timeout.connect(self.poll_request_status)
        self._show_welcome()

    def track_scroll(self, value: int) -> None:
        self.follow_latest = value >= self.scroll.verticalScrollBar().maximum() - 2
        self.latest.setVisible(not self.follow_latest)

    def follow_scroll(self, _minimum: int, maximum: int) -> None:
        if self.follow_latest:
            self.scroll.verticalScrollBar().setValue(maximum)

    def to_latest(self) -> None:
        bar = self.scroll.verticalScrollBar()
        bar.setValue(bar.maximum())
        self.track_scroll(bar.value())

    def _clear(self) -> None:
        self.follow_latest = True
        self.latest.hide()
        while self.messages.count() > 1:
            item = self.messages.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self.welcome = None

    def _show_welcome(self) -> None:
        welcome = QFrame()
        welcome.setObjectName("subtleCard")
        welcome.setMaximumWidth(650)
        content = QVBoxLayout(welcome)
        content.setContentsMargins(28, 26, 28, 26)
        content.setSpacing(10)
        icon = QLabel()
        icon.setPixmap(svg_icon("assistant", self.theme.palette.accent).pixmap(34, 34))
        title = QLabel("Чем помочь?")
        title.setStyleSheet("font-size:20px;font-weight:700;")
        description = QLabel(
            "Задайте вопрос, прикрепите документ или попросите локального ассистента "
            "поработать с задачами и памятью."
        )
        description.setProperty("role", "muted")
        description.setWordWrap(True)
        content.addWidget(icon, alignment=Qt.AlignmentFlag.AlignCenter)
        content.addWidget(title, alignment=Qt.AlignmentFlag.AlignCenter)
        content.addWidget(description)
        for prompt in (
            "Покажи мои активные задачи",
            "Что сохранено в памяти?",
            "Помоги разобрать входящие",
        ):
            button = QPushButton(prompt)
            button.setProperty("kind", "secondary")
            button.clicked.connect(lambda _checked=False, text=prompt: self.input.setPlainText(text))
            content.addWidget(button)
        row = QWidget()
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(30, 70, 30, 0)
        row_layout.addStretch()
        row_layout.addWidget(welcome)
        row_layout.addStretch()
        self.welcome = row
        self.messages.insertWidget(0, row)

    def add_message(self, role: str, text: str, timing: str = "") -> None:
        if self.welcome is not None:
            welcome = self.welcome
            self.welcome = None
            welcome.hide()
            self.messages.removeWidget(welcome)
            welcome.deleteLater()
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        bubble = MessageBubble(role, text, self.theme, timing)
        if role == "user":
            layout.addStretch(1)
            layout.addWidget(bubble, 4)
        else:
            layout.addWidget(bubble, 4)
            layout.addStretch(1)
        self.messages.insertWidget(self.messages.count() - 1, row)

    @classmethod
    def redact_trace_value(cls, value: Any) -> Any:
        if isinstance(value, dict):
            return {
                key: (
                    "***"
                    if any(
                        marker in str(key).casefold()
                        for marker in ("token", "secret", "password", "api_key")
                    )
                    else cls.redact_trace_value(item)
                )
                for key, item in value.items()
            }
        if isinstance(value, list):
            return [cls.redact_trace_value(item) for item in value]
        return value

    def add_media_summary(self,result):
        trace=result.get("trace",[])
        media=[row for row in trace if row["stage"]=="attachment"]
        sources=[s for s in result.get("sources",[]) if (s.get("provenance") or {}).get("attachment")]
        if not media and not sources:
            return
        card=Card(padding=14)
        title=QLabel("Обработка вложения" if media else "Найденные источники")
        title.setObjectName("sectionTitle")
        card.body.addWidget(title)
        def source(name,key):
            card.body.addWidget(self.button(name,"attachment",lambda _=False:Center(self,key).exec(),kind="ghost"))
        def metric(name,duration):
            line=QHBoxLayout()
            line.addWidget(QLabel("✓   "+name))
            line.addStretch()
            line.addWidget(QLabel(f"{duration/1000:.2f} с".replace(".",",")))
            card.body.addLayout(line)
        for row in media:
            d=row["details"]
            if d.get("id"):
                source(row["message"]+"   ·   Открыть",d["id"])
            for name,caption in [("cache_ms","Из кэша"),("render_ms","Подготовка PDF"),("prepare_ms","Подготовка изображения"),("ocr_ms","OCR · Tesseract"),("vision_load_ms","Загрузка Vision"),("vision_test_ms","Контроль Vision"),("vision_ms","Vision"),("whisper_ms","Whisper")]:
                if name in d:
                    metric(caption,d[name])
        for row in trace:
            d=row.get("details",{})
            if row["stage"] in ("context_ready","tool_completed") and "duration_ms" in d:
                metric(row["message"],d["duration_ms"])
            if row["stage"]=="retrieval" and "search_ms" in d:
                metric("Поиск по памяти",d["search_ms"])
            if row["stage"]=="llm_completed" and "inference_ms" in d:
                metric("Анализ · "+str(d.get("model","LLM")),d["inference_ms"])
        for s in sources:
            source(f"{s['source']} · стр. {s.get('page_number',1)}",s["provenance"]["attachment"])
        self.messages.insertWidget(self.messages.count()-1,card)

    def add_execution_summary(self, result: dict[str, Any]) -> None:
        trace = result.get("trace") or []
        events = result.get("tool_events") or []
        if not events and (not trace or all(t.get("stage")=="attachment" for t in trace)):
            return
        card = QFrame()
        card.setObjectName("subtleCard")
        layout = QVBoxLayout(card)
        elapsed_ms = int(result.get("duration_ms") or 0) or max(
            (int(item.get("at_ms", 0)) for item in trace), default=0
        )
        failed = [
            event for event in events if not event.get("result", {}).get("ok", True)
        ]
        toggle = QToolButton()
        toggle.setProperty("kind", "ghost")
        toggle.setCheckable(True)
        toggle.setArrowType(Qt.ArrowType.RightArrow)
        toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        toggle.setText(
            f"Выполнение · {result.get('agent_id', 'agent')} · "
            f"{elapsed_ms / 1000:.1f} с · LLM: {result.get('llm_calls', 0)} · "
            f"действий: {len(events)}"
        )
        layout.addWidget(toggle)
        if result.get("feedback_available") and result.get("run_id"):
            ratings=QHBoxLayout()
            status=QLabel("Ответ помог?")
            ratings.addWidget(status)
            def rate(value):
                self.work(lambda:self.client.request("PUT",f"/profile/feedback/{result['run_id']}",json={"rating":value}),
                          lambda _:status.setText("Оценка сохранена"))
            ratings.addWidget(self.button("Да","assistant",lambda:rate(1),kind="ghost"))
            ratings.addWidget(self.button("Нет","assistant",lambda:rate(-1),kind="ghost"))
            ratings.addStretch()
            layout.addLayout(ratings)
        if failed:
            warning = QLabel(f"⚠ Ошибок инструментов: {len(failed)}")
            warning.setStyleSheet(
                f"color:{self.theme.palette.danger};font-weight:650;"
            )
            layout.addWidget(warning)
        details = QWidget()
        details_layout = QVBoxLayout(details)
        details_layout.setContentsMargins(8, 2, 8, 6)
        details_layout.setSpacing(6)
        skills = QLabel(
            f"Skills: {', '.join(result.get('skills') or []) or 'не использованы'}\n"
            f"Токены: вход — {result.get('prompt_tokens') or '—'}, "
            f"выход — {result.get('completion_tokens') or '—'}"
        )
        skills.setProperty("role", "muted")
        skills.setWordWrap(True)
        details_layout.addWidget(skills)
        timings = result.get("timings") or {}
        if timings:
            timing_line = QLabel(
                "Метрики: очередь — "
                f"{timings.get('queue_ms', 0)} мс; разрешение модели — "
                f"{timings.get('model_resolution_ms', 0)} мс; загрузка — "
                f"{timings.get('model_load_ms', 0)} мс "
                f"(Runtime: {timings.get('runtime_load_ms', 0)} мс); инференс — "
                f"{timings.get('inference_ms', 0)} мс; инструменты — "
                f"{timings.get('tools_ms', 0)} мс."
            )
            timing_line.setProperty("role", "muted")
            timing_line.setWordWrap(True)
            details_layout.addWidget(timing_line)
        for item in trace:
            line = QLabel(f"{item.get('at_ms', 0)} мс · {item.get('message', item.get('stage', 'этап'))}")
            line.setProperty("role", "muted")
            line.setWordWrap(True)
            details_layout.addWidget(line)
        for event in events:
            ok = bool(event.get("result", {}).get("ok", True))
            payload = {
                "arguments": self.redact_trace_value(event.get("arguments") or {}),
                "result": self.redact_trace_value(event.get("result") or {}),
            }
            raw = json.dumps(payload, ensure_ascii=False, indent=2, default=str)
            line = QLabel(
                f"{'Выполнено' if ok else 'Ошибка'} · "
                f"{event.get('name', 'инструмент')}\n{raw[:6000]}"
            )
            line.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            line.setWordWrap(True)
            details_layout.addWidget(line)
        details.hide()
        toggle.toggled.connect(
            lambda checked: (
                details.setVisible(checked),
                toggle.setArrowType(
                    Qt.ArrowType.DownArrow if checked else Qt.ArrowType.RightArrow
                ),
            )
        )
        layout.addWidget(details)
        self.messages.insertWidget(self.messages.count() - 1, card)

    def refresh(self) -> None:
        self.work(lambda: self.client.request("GET", "/conversations"), self.render_history)

    def render_history(self, rows: list[dict[str, Any]]) -> None:
        selected = self.conversation_id
        offset = self.conversations.verticalScrollBar().value()
        self.conversations.blockSignals(True)
        self.conversations.clear()
        for row in rows:
            full_title = str(row.get("title") or "Новый диалог").strip()
            display_title = full_title if len(full_title) <= 48 else full_title[:47] + "…"
            item = QListWidgetItem(display_title)
            item.setData(Qt.ItemDataRole.UserRole, row["id"])
            item.setToolTip(
                f"{full_title}\n{row.get('message_count', 0)} сообщений • "
                f"{local_datetime(row.get('updated_at'))}"
            )
            self.conversations.addItem(item)
            if row["id"] == selected:
                self.conversations.setCurrentItem(item)
        self.conversations.blockSignals(False)
        self.conversations.doItemsLayout()
        self.conversations.verticalScrollBar().setValue(offset)

    def load_conversation(
        self, current: QListWidgetItem | None, _old: QListWidgetItem | None
    ) -> None:
        if not current:
            return
        conversation_id = str(current.data(Qt.ItemDataRole.UserRole))
        self.conversation_id = conversation_id
        self.work(
            lambda: self.client.request(
                "GET", f"/conversations/{conversation_id}/messages", params={"limit": 300}
            ),
            lambda rows: self.render_messages(rows) if self.conversation_id == conversation_id and self.send.isEnabled() else None,
        )

    def render_messages(self, rows: list[dict[str, Any]]) -> None:
        self._clear()
        if not rows:
            self._show_welcome()
            return
        for row in rows:
            self.add_message(str(row.get("role", "assistant")), str(row.get("content", "")))

    def new_conversation(self) -> None:
        self.conversation_id = None
        self.conversations.setCurrentRow(-1)
        self._clear()
        self._show_welcome()
        self.stage.setText("Новый диалог")
        self.input.setFocus()

    def delete_conversation(self) -> None:
        if not self.conversation_id:
            return
        if (
            QMessageBox.question(
                self, "Удалить диалог", "Удалить выбранный диалог и всю его историю?"
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        target = self.conversation_id
        self.work(
            lambda: self.client.request("DELETE", f"/conversations/{target}"),
            lambda _value: (self.new_conversation(), self.refresh()),
        )

    def dragEnterEvent(self,event):
        if event.mimeData().hasUrls() or event.mimeData().hasImage():
            event.acceptProposedAction()

    def dropEvent(self,event):
        self.input.insertFromMimeData(event.mimeData())
        event.acceptProposedAction()

    def attach_files(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            "Прикрепить файлы",
            "",
            "Поддерживаемые файлы (*.png *.jpg *.jpeg *.webp *.bmp *.tiff *.tif *.txt *.md *.csv *.json *.pdf *.docx *.xlsx *.yaml *.yml *.conf *.ini *.toml *.log *.ogg *.flac *.mp3 *.wav *.m4a)",
        )
        if paths:
            self.add_files([Path(p) for p in paths])

    def add_files(self,files):
        if not isinstance(files,list):
            path=Path(self.clipboard_folder.name)/("clipboard-"+uuid.uuid4().hex[:8]+".png")
            if not files.save(str(path),"PNG"):
                return
            files=[path]
        for path in files:
            if len(self.files)>=8 or not path.is_file() or path.stat().st_size>25*1024**2:
                self.stage.setText("До 8 файлов по 25 МиБ")
                continue
            self.files.append(path)
            item=QListWidgetItem(path.name+"  ·  "+format_bytes(path.stat().st_size)+"    ×  Дважды нажмите, чтобы убрать")
            if path.suffix.lower() in {".jpg",".jpeg",".png",".webp",".bmp"}:
                from PySide6.QtGui import QImageReader
                reader=QImageReader(str(path))
                size=reader.size()
                if size.isValid() and size.width()*size.height()<=32000000:
                    reader.setScaledSize(size.scaled(55,40,Qt.AspectRatioMode.KeepAspectRatio))
                    item.setIcon(QIcon(QPixmap.fromImage(reader.read())))
            self.attachments.addItem(item)
        self.attachments.setVisible(bool(self.files))

    def remove_file(self,item):
        index=self.attachments.row(item)
        self.files.pop(index)
        self.attachments.takeItem(index)
        self.attachments.setVisible(bool(self.files))

    def submit(self) -> None:
        if not self.send.isEnabled():
            return
        text = self.input.toPlainText().strip()
        if not text and not self.files:
            return
        prompt = text or "Проанализируй прикреплённые материалы."
        self.add_message("user", prompt)
        self.input.clear()
        files = list(self.files)
        self.files.clear()
        self.attachments.clear()
        mode=self.mode.currentData()
        self.attachments.hide()
        self.error_details.hide()
        self.send.setEnabled(False)
        self.cancel_request.setEnabled(False)
        self.stage.setText("Подготовка контекста и обращение к модели…")
        conversation_id = self.conversation_id or str(uuid.uuid4())
        self.conversation_id = conversation_id
        self.active_run_id = None
        self.request_started = time.monotonic()
        self.cancel_requested = False
        self.progress_timer.start()

        def operation() -> dict[str, Any]:
            keys=[]
            for path in files:
                row=self.client.request("POST","/attachments?conversation="+conversation_id,
                   files={"file":(path.name,path.read_bytes())},timeout=180)
                keys.append(row["id"])
                if path.parent==Path(self.clipboard_folder.name):
                    path.unlink(missing_ok=True)
            return self.client.request(
                "POST",
                "/chat",
                json={
                    "text": prompt,
                    "conversation_id": conversation_id,
                    "transport": "desktop",
                    "attachment_ids": keys, "analysis_mode":mode,
                },
                timeout=600,
            )

        def deliver(callback, value):
            if self.conversation_id == conversation_id:
                callback(value)
            else:
                self.progress_timer.stop()
                self.send.setEnabled(True)
                self.active_run_id = None
                self.cancel_request.setEnabled(False)
                self.stage.setText("Готов к запросу")
                self.refresh()

        self.work(operation, lambda result: deliver(self.received, result),
                  lambda error: deliver(self.failed, error))

    def received(self, result: dict[str, Any]) -> None:
        self.progress_timer.stop()
        self.conversation_id = result["conversation_id"]
        self.add_media_summary(result)
        inference = (result.get("timings") or {}).get("inference_ms")
        duration = result.get("duration_ms")
        timing = ""
        if inference is not None and (inference or result.get("llm_calls")):
            timing = f"Модель · {inference / 1000:.2f} с"
        elif duration is not None:
            timing = f"Ответ · {duration / 1000:.2f} с"
        self.add_message("assistant", result["text"], timing)
        self.add_execution_summary(result)
        self.stage.setText("Готово")
        self.active_run_id = None
        self.cancel_request.setEnabled(False)
        self.send.setEnabled(True)
        self.refresh()

    def failed(self, message: str) -> None:
        self.progress_timer.stop()
        if self.cancel_requested:
            self.add_message("assistant", "Запрос отменён.")
            self.stage.setText("Запрос отменён")
        else:
            self.add_message("assistant", f"**Ошибка выполнения**\n\n{message}")
            self.stage.setText("Запрос завершился с ошибкой")
            self.last_error = message
            self.error_details.show()
        self.active_run_id = None
        self.cancel_request.setEnabled(False)
        self.send.setEnabled(True)

    def poll_request_status(self) -> None:
        if self.status_polling or not self.progress_timer.isActive():
            return
        self.status_polling = True
        self.work(
            lambda: self.client.request("GET", "/orchestrator/status", timeout=10),
            self.render_request_status,
            self.request_status_failed,
        )

    def render_request_status(self, status: dict[str, Any]) -> None:
        self.status_polling = False
        if not self.progress_timer.isActive():
            return
        current = next(
            (
                run
                for run in status.get("current_runs", [])
                if run.get("conversation_id") == self.conversation_id
            ),
            None,
        )
        elapsed = max(0, int(time.monotonic() - self.request_started))
        if current:
            self.active_run_id = str(current["id"])
            self.cancel_request.setEnabled(True)
            stage = str(current.get("stage") or "running")
            labels = {
                "classifying": "Определение намерения",
                "context": "Подготовка контекста",
                "queued": "Ожидание очереди LLM",
                "inference": "Генерация ответа",
                "tools": "Выполнение действий",
            }
            self.stage.setText(f"{labels.get(stage, stage)} · {elapsed} с")
        elif status.get("queue_depth"):
            self.stage.setText(f"Ожидание очереди LLM · {elapsed} с")
        else:
            self.stage.setText(f"Запрос выполняется · {elapsed} с")

    def request_status_failed(self, _message: str) -> None:
        self.status_polling = False

    def cancel_active_request(self) -> None:
        if not self.active_run_id:
            return
        run_id = self.active_run_id
        self.cancel_requested = True
        self.cancel_request.setEnabled(False)
        self.stage.setText("Отмена запроса…")

        def cancellation_failed(message: str) -> None:
            self.cancel_requested = False
            self.stage.setText(f"Не удалось отменить: {message}")

        self.work(
            lambda: self.client.request("POST", f"/agent-runs/{run_id}/cancel"),
            lambda _result: self.stage.setText("Запрос отменяется…"),
            cancellation_failed,
        )


class EmptyState(QFrame):
    def __init__(self, icon: str, title: str, description: str, theme: ThemeManager) -> None:
        super().__init__()
        self.setObjectName("card")
        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        symbol = QLabel()
        symbol.setPixmap(svg_icon(icon, theme.palette.subtle).pixmap(36, 36))
        heading = QLabel(title)
        heading.setStyleSheet("font-size:16px;font-weight:700;")
        text = QLabel(description)
        text.setProperty("role", "muted")
        text.setWordWrap(True)
        text.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addStretch()
        layout.addWidget(symbol, alignment=Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(heading, alignment=Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(text, alignment=Qt.AlignmentFlag.AlignCenter)
        layout.addStretch()


class TablePosition:
    """Restore by stable identity after reordering, sorting and filtering."""
    def __init__(self, table: QTableWidget):
        self.table = table
        self.key = self.identity(table.currentRow())
        self.offset = table.verticalScrollBar().value()
        self.horizontal = table.horizontalScrollBar().value()

    def identity(self, index):
        item = self.table.item(index, 0) if index >= 0 else None
        if not item:
            return None
        row = item.data(Qt.ItemDataRole.UserRole) or {}
        return row.get("id") or row.get("run_id") or item.text()

    def restore(self, target=None):
        table = self.table
        key = target or self.key
        if key is not None:
            table.setCurrentCell(-1, -1)
            for i in range(table.rowCount()):
                if self.identity(i) == key and not table.isRowHidden(i):
                    table.selectRow(i)
                    break
        if target is None:
            table.verticalScrollBar().setValue(self.offset)
            table.horizontalScrollBar().setValue(self.horizontal)


class RecordsPage(BasePage):
    def __init__(
        self,
        client: ApiClient,
        theme: ThemeManager,
        title: str,
        subtitle: str,
        endpoint: str,
        columns: list[tuple[str, str, Callable[[Any], str] | None]],
        icon: str,
        empty_title: str,
        empty_text: str,
        *,
        can_create: bool = True,
        can_edit: bool = True,
        can_delete: bool = True,
    ) -> None:
        super().__init__(client, theme, title, subtitle)
        self.endpoint = endpoint
        if endpoint == "/agent-runs":
            self.actions.addWidget(self.button("Проверить систему", "shield", self.check_system))
            self.actions.addWidget(self.button("Сформировать отчёт", "logs", self.create_report))
        elif endpoint == "/logs":
            self.actions.addWidget(self.button("Журнал ошибок", "logs", self.error_log))
        self.target_id = None
        self.refresh_id = 0
        self.columns = columns
        self.rows: list[dict[str, Any]] = []
        if can_create:
            self.actions.addWidget(
                self.button("Создать", "plus", self.create_record, kind="secondary")
            )
        toolbar = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Поиск…")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.apply_filters)
        self.status_filter = QComboBox()
        self.status_filter.addItem("Все статусы", None)
        self.status_filter.currentIndexChanged.connect(self.apply_filters)
        toolbar.addWidget(self.search, 1)
        toolbar.addWidget(self.status_filter)
        toolbar.addWidget(self.button("Обновить", "refresh", self.refresh, kind="ghost"))
        if can_edit:
            toolbar.addWidget(
                self.button("Изменить", "edit", self.edit_record, kind="secondary")
            )
        toolbar.addWidget(
            self.button("Открыть", "overview", self.view_record, kind="secondary")
        )
        if can_delete:
            toolbar.addWidget(
                self.button("Удалить", "delete", self.delete_record, kind="danger")
            )
        self.layout.addLayout(toolbar)
        self.stack = QStackedWidget()
        self.table = QTableWidget(0, len(columns))
        self.table.setHorizontalHeaderLabels([label for _key, label, _format in columns])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSortingEnabled(True)
        self.table.doubleClicked.connect(self.view_record)
        self.empty = EmptyState(icon, empty_title, empty_text, theme)
        self.stack.addWidget(self.table)
        self.stack.addWidget(self.empty)
        self.layout.addWidget(self.stack, 1)

    def check_system(self):
        DiagnosticsDialog(self, self.client).exec()

    def create_report(self):
        DiagnosticsDialog(self, self.client, initial="report").exec()

    def error_log(self):
        DiagnosticsDialog(self, self.client, initial="errors").exec()

    def request_params(self) -> dict[str, Any]:
        return {}

    def refresh(self) -> None:
        self.refresh_id += 1
        revision = self.refresh_id
        params = self.request_params()
        self.work(
            lambda: self.load_rows(params),
            lambda rows: self.render(rows) if revision == self.refresh_id else None,
        )

    def load_rows(self, params):
        return self.client.request("GET", self.endpoint, params=params)

    def render(self, rows: list[dict[str, Any]]) -> None:
        position = TablePosition(self.table)
        self.rows = rows
        statuses = sorted({str(row.get("status")) for row in rows if row.get("status")})
        current = self.status_filter.currentData()
        self.status_filter.blockSignals(True)
        self.status_filter.clear()
        self.status_filter.addItem("Все статусы", None)
        for status in statuses:
            self.status_filter.addItem(human_status(status), status)
        self.status_filter.setCurrentIndex(max(0, self.status_filter.findData(current)))
        self.status_filter.blockSignals(False)
        self.table.setSortingEnabled(False)
        self.table.setRowCount(len(rows))
        for row_index, row in enumerate(rows):
            for column_index, (key, _label, formatter) in enumerate(self.columns):
                raw = row.get(key)
                value = formatter(raw) if formatter else str(raw if raw is not None else "—")
                item = QTableWidgetItem(value)
                item.setData(Qt.ItemDataRole.UserRole, row)
                self.table.setItem(row_index, column_index, item)
        self.table.setSortingEnabled(True)
        self.stack.setCurrentWidget(self.table if rows else self.empty)
        self.apply_filters()
        position.restore(self.target_id)
        self.target_id = None

    def apply_filters(self) -> None:
        query = self.search.text().strip().casefold()
        status = self.status_filter.currentData()
        visible = 0
        for row_index in range(self.table.rowCount()):
            item = self.table.item(row_index, 0)
            row = item.data(Qt.ItemDataRole.UserRole) if item else {}
            matches_text = not query or query in " ".join(
                str(value) for value in row.values()
            ).casefold()
            matches_status = status is None or row.get("status") == status
            hidden = not (matches_text and matches_status)
            self.table.setRowHidden(row_index, hidden)
            visible += 0 if hidden else 1
        if self.rows:
            self.stack.setCurrentWidget(self.table if visible else self.empty)

    def selected(self) -> dict[str, Any] | None:
        row_index = self.table.currentRow()
        item = self.table.item(row_index, 0) if row_index >= 0 else None
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def require_selected(self) -> dict[str, Any] | None:
        row = self.selected()
        if not row:
            QMessageBox.information(self, "Second Mind", "Сначала выберите запись.")
        return row

    def create_record(self) -> None:
        pass

    def edit_record(self) -> None:
        pass

    def delete_label(self, row: dict[str, Any]) -> str:
        return str(
            row.get("title") or row.get("name") or row.get("content") or "запись"
        )[:80]

    def delete_record(self) -> None:
        row = self.require_selected()
        if not row:
            return
        if (
            QMessageBox.question(
                self,
                "Подтверждение удаления",
                f"Удалить «{self.delete_label(row)}»? Это действие нельзя отменить.",
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        self.work(
            lambda: self.client.request("DELETE", f"{self.endpoint}/{row['id']}"),
            lambda _value: self.refresh(),
        )

    def view_record(self) -> None:
        row = self.require_selected()
        if not row:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Карточка записи")
        dialog.resize(560, 420)
        layout = QVBoxLayout(dialog)
        card = Card()
        for key, label, formatter in self.columns:
            value = row.get(key)
            rendered = formatter(value) if formatter else str(value if value is not None else "—")
            name = QLabel(label.upper())
            name.setObjectName("eyebrow")
            content = QLabel(rendered)
            content.setWordWrap(True)
            content.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            card.body.addWidget(name)
            card.body.addWidget(content)
        layout.addWidget(card)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.exec()


class TaskDialog(QDialog):
    def __init__(self, parent: QWidget, row: dict[str, Any] | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Изменить задачу" if row else "Новая задача")
        self.resize(520, 410)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.title = QLineEdit(str((row or {}).get("title", "")))
        self.description = QPlainTextEdit(str((row or {}).get("description", "")))
        self.description.setMaximumHeight(120)
        self.priority = QComboBox()
        for label, value in (
            ("Обычный", 0),
            ("Низкий", 1),
            ("Средний", 2),
            ("Высокий", 3),
            ("Критический", 4),
        ):
            self.priority.addItem(label, value)
        self.priority.setCurrentIndex(
            max(0, self.priority.findData((row or {}).get("priority", 0)))
        )
        self.status = QComboBox()
        for value in ("open", "in_progress", "completed", "cancelled"):
            self.status.addItem(human_status(value), value)
        self.status.setCurrentIndex(
            max(0, self.status.findData((row or {}).get("status", "open")))
        )
        self.no_due = QCheckBox("Без срока")
        self.due = QDateTimeEdit(QDateTime.currentDateTime().addDays(1))
        self.due.setCalendarPopup(True)
        self.has_time = QCheckBox("Указать точное время")
        if (row or {}).get("due_at"):
            parsed = QDateTime.fromString(str(row["due_at"]), Qt.DateFormat.ISODate)
            if parsed.isValid():
                self.due.setDateTime(parsed.toLocalTime())
                self.has_time.setChecked(True)
        elif (row or {}).get("due_date"):
            parsed_date = QDate.fromString(str(row["due_date"]), Qt.DateFormat.ISODate)
            if parsed_date.isValid():
                self.due.setDate(parsed_date)
        else:
            self.no_due.setChecked(True)
        self.no_due.toggled.connect(self.update_due_state)
        self.has_time.toggled.connect(self.update_due_state)
        self.update_due_state()
        form.addRow("Название", self.title)
        form.addRow("Описание", self.description)
        form.addRow("Приоритет", self.priority)
        form.addRow("Статус", self.status)
        form.addRow("Дата", self.due)
        form.addRow("", self.has_time)
        form.addRow("", self.no_due)
        layout.addLayout(form)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def update_due_state(self) -> None:
        enabled = not self.no_due.isChecked()
        self.due.setEnabled(enabled)
        self.has_time.setEnabled(enabled)
        self.due.setDisplayFormat(
            "dd.MM.yyyy HH:mm" if self.has_time.isChecked() else "dd.MM.yyyy"
        )

    def payload(self, creating: bool) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "title": self.title.text().strip(),
            "description": self.description.toPlainText().strip(),
            "priority": self.priority.currentData(),
            "due_at": (
                self.due.dateTime().toUTC().toString(Qt.DateFormat.ISODate)
                if not self.no_due.isChecked() and self.has_time.isChecked()
                else None
            ),
            "due_date": (
                self.due.date().toString(Qt.DateFormat.ISODate)
                if not self.no_due.isChecked() and not self.has_time.isChecked()
                else None
            ),
        }
        if not creating:
            payload["status"] = self.status.currentData()
        return payload


class TasksPage(RecordsPage):
    def __init__(self, client: ApiClient, theme: ThemeManager) -> None:
        super().__init__(
            client,
            theme,
            "Задачи",
            "Планирование, сроки и текущий статус без технических полей.",
            "/tasks",
            [
                ("title", "Задача", None),
                ("status", "Статус", human_status),
                ("due_display", "Срок", local_due),
                (
                    "priority",
                    "Приоритет",
                    lambda value: (
                        "Обычный",
                        "Низкий",
                        "Средний",
                        "Высокий",
                        "Критический",
                    )[int(value or 0)],
                ),
                ("updated_at", "Изменена", local_datetime),
            ],
            "tasks",
            "Задач пока нет",
            "Создайте первую задачу — она будет доступна ассистенту.",
        )

    def request_params(self):
        row = self.selected() or {}
        if self.target_id:
            return self.target_id, self.target_title
        return row.get("id"), row.get("title")

    def load_rows(self, params):
        key, title = params
        rows = super().load_rows({})
        if key and title and not any(r["id"] == key for r in rows):
            # A completed task can fall outside the default list after an edit.
            matches = self.client.request("GET", "/tasks/search", params={
                "q": title, "include_completed": True, "limit": 100,
            })
            rows.extend(r for r in matches if r["id"] == key)
        return rows

    def render(self, rows: list[dict[str, Any]]) -> None:
        if self.target_id and not any(r["id"] == self.target_id for r in rows):
            self.target_id = None
            self.table.setCurrentCell(-1, -1)
            self.show_error("Связанная задача больше не доступна в списке.")
        for row in rows:
            row["due_display"] = row.get("due_at") or row.get("due_date")
        super().render(rows)

    def create_record(self) -> None:
        dialog = TaskDialog(self)
        dialog.finished.connect(dialog.deleteLater)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        payload = dialog.payload(True)
        if not payload["title"]:
            self.show_error("Введите название задачи.")
            return
        self.work(
            lambda: self.client.request("POST", "/tasks", json=payload),
            lambda _value: self.refresh(),
        )

    def edit_record(self) -> None:
        row = self.require_selected()
        if not row:
            return
        dialog = TaskDialog(self, row)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            payload = dialog.payload(False)
            self.work(
                lambda: self.client.request(
                    "PATCH", f"/tasks/{row['id']}", json=payload
                ),
                lambda _value: self.refresh(),
            )


class MemoryDialog(QDialog):
    def __init__(self, parent: QWidget, row: dict[str, Any] | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Изменить запись" if row else "Новая запись памяти")
        self.resize(620, 560)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.kind = QComboBox()
        for value, label in (
            ("fact", "Факт"),
            ("preference", "Предпочтение"),
            ("note", "Заметка"),
            ("event", "Событие"),
            ("decision", "Решение"),
            ("plan", "План"),
            ("idea", "Идея"),
            ("observation", "Наблюдение"),
            ("technical", "Техническая информация"),
            ("history", "История изменений"),
            ("project", "Информация о проекте"),
            ("instruction", "Пользовательская инструкция"),
            ("entity", "Сущность"),
            ("summary", "Резюме"),
        ):
            self.kind.addItem(label, value)
        self.kind.setCurrentIndex(
            max(0, self.kind.findData((row or {}).get("kind", "fact")))
        )
        self.content = QPlainTextEdit(str((row or {}).get("content", "")))
        self.category = QLineEdit(str((row or {}).get("category", "general")))
        self.tags = QLineEdit(", ".join((row or {}).get("tags") or []))
        self.status = QComboBox()
        for value, label in (
            ("current", "Актуальная"),
            ("needs_clarification", "Требует уточнения"),
            ("outdated", "Устаревшая"),
            ("archived", "Архивная"),
        ):
            self.status.addItem(label, value)
        self.status.setCurrentIndex(
            max(0, self.status.findData((row or {}).get("status", "current")))
        )
        self.confidence = QDoubleSpinBox()
        self.confidence.setRange(0, 1)
        self.confidence.setSingleStep(0.05)
        self.confidence.setValue(float((row or {}).get("confidence", 1)))
        self.importance = QDoubleSpinBox()
        self.importance.setRange(0, 1)
        self.importance.setSingleStep(0.05)
        self.importance.setValue(float((row or {}).get("importance", 0.5)))
        form.addRow("Тип", self.kind)
        form.addRow("Содержание", self.content)
        form.addRow("Категория", self.category)
        form.addRow("Теги", self.tags)
        form.addRow("Актуальность", self.status)
        form.addRow("Уверенность", self.confidence)
        form.addRow("Важность", self.importance)
        layout.addLayout(form)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def payload(self, creating: bool) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "kind": self.kind.currentData(),
            "content": self.content.toPlainText().strip(),
            "category": self.category.text().strip() or "general",
            "tags": [item.strip() for item in self.tags.text().split(",") if item.strip()],
            "status": self.status.currentData(),
            "confidence": self.confidence.value(),
            "importance": self.importance.value(),
        }
        if creating:
            payload["source"] = "desktop"
        return payload


class EntityDialog(QDialog):
    def __init__(self, parent: QWidget, row: dict[str, Any] | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Изменить сущность" if row else "Новая сущность")
        self.resize(560, 440)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.name = QLineEdit(str((row or {}).get("name", "")))
        self.entity_type = QComboBox()
        self.entity_type.setEditable(True)
        for value, label in (
            ("person", "Человек"),
            ("organization", "Организация"),
            ("project", "Проект"),
            ("device", "Устройство"),
            ("vehicle", "Транспорт"),
            ("place", "Место"),
            ("real_estate", "Недвижимость"),
            ("software", "Программный продукт"),
            ("service", "Сервис"),
            ("hardware_component", "Компонент оборудования"),
            ("custom", "Пользовательская категория"),
        ):
            self.entity_type.addItem(label, value)
        current_type = str((row or {}).get("entity_type", "device"))
        index = self.entity_type.findData(current_type)
        if index < 0:
            self.entity_type.addItem(current_type, current_type)
            index = self.entity_type.count() - 1
        self.entity_type.setCurrentIndex(index)
        self.aliases = QLineEdit(", ".join((row or {}).get("aliases") or []))
        self.description = QPlainTextEdit(str((row or {}).get("description", "")))
        self.attributes = QPlainTextEdit(
            json.dumps((row or {}).get("attributes") or {}, ensure_ascii=False, indent=2)
        )
        form.addRow("Название", self.name)
        form.addRow("Тип", self.entity_type)
        form.addRow("Алиасы", self.aliases)
        form.addRow("Описание", self.description)
        form.addRow("Атрибуты (JSON)", self.attributes)
        layout.addLayout(form)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def payload(self) -> dict[str, Any]:
        attributes = json.loads(self.attributes.toPlainText().strip() or "{}")
        return {
            "name": self.name.text().strip(),
            "entity_type": self.entity_type.currentData() or self.entity_type.currentText().strip(),
            "description": self.description.toPlainText().strip(),
            "aliases": [item.strip() for item in self.aliases.text().split(",") if item.strip()],
            "attributes": attributes,
        }


class KnowledgeGraphView(QGraphicsView):
    def wheelEvent(self, event: Any) -> None:
        factor = 1.15 if event.angleDelta().y() > 0 else 1 / 1.15
        self.scale(factor, factor)
        event.accept()


class MemoryPage(BasePage):
    def __init__(self, client: ApiClient, theme: ThemeManager) -> None:
        super().__init__(
            client,
            theme,
            "Memory Center",
            "Локальная база знаний, сущности, граф связей и семантический индекс.",
        )
        self.actions.addWidget(self.button("Обновить", "refresh", self.refresh))
        self.tabs = QTabWidget()
        self.layout.addWidget(self.tabs, 1)
        self.memory_rows: list[dict[str, Any]] = []
        self.entity_rows: list[dict[str, Any]] = []
        self._build_overview()
        self._build_knowledge()
        self._build_entities()
        self._build_graph()
        self._build_index()

    @staticmethod
    def _table(columns: list[str]) -> QTableWidget:
        table = QTableWidget(0, len(columns))
        table.setHorizontalHeaderLabels(columns)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        table.verticalHeader().setVisible(False)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setAlternatingRowColors(True)
        return table

    def _build_overview(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        grid = QGridLayout()
        self.overview_metrics: dict[str, MetricCard] = {}
        for index, (key, title, icon) in enumerate(
            (
                ("memories", "Знания", "memory"),
                ("entities", "Сущности", "agents"),
                ("documents", "Документы", "documents"),
                ("relationships", "Связи", "tools"),
                ("current", "Актуальные", "shield"),
                ("outdated", "Устаревшие", "logs"),
                ("indexed", "Векторы", "models"),
                ("storage", "Хранилище", "storage"),
            )
        ):
            card = MetricCard(title, icon)
            self.overview_metrics[key] = card
            grid.addWidget(card, index // 4, index % 4)
        self.overview_status = QLabel("Загрузка состояния памяти…")
        self.overview_status.setProperty("role", "muted")
        layout.addLayout(grid)
        layout.addWidget(self.overview_status)
        layout.addStretch()
        self.tabs.addTab(page, "Обзор")

    def _build_knowledge(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        toolbar = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Поиск на естественном языке…")
        self.search.returnPressed.connect(self.refresh_knowledge)
        self.search_mode = QComboBox()
        self.search_mode.addItem("Гибридный", "hybrid")
        self.search_mode.addItem("Обычный", "plain")
        self.knowledge_status = QComboBox()
        self.knowledge_status.addItem("Все актуальные", None)
        self.knowledge_status.addItem("Актуальные", "current")
        self.knowledge_status.addItem("Требуют уточнения", "needs_clarification")
        self.knowledge_status.addItem("Устаревшие", "outdated")
        self.knowledge_status.addItem("Архив", "archived")
        toolbar.addWidget(self.search, 1)
        toolbar.addWidget(self.search_mode)
        toolbar.addWidget(self.knowledge_status)
        toolbar.addWidget(self.button("Найти", "search", self.refresh_knowledge))
        toolbar.addWidget(self.button("Создать", "plus", self.create_record))
        toolbar.addWidget(self.button("Изменить", "edit", self.edit_record))
        toolbar.addWidget(self.button("История", "logs", self.memory_history))
        toolbar.addWidget(self.button("Архивировать", "storage", self.archive_memory))
        toolbar.addWidget(self.button("Удалить", "delete", self.delete_memory, kind="danger"))
        filters = QHBoxLayout()
        self.knowledge_category = QLineEdit()
        self.knowledge_category.setPlaceholderText("Категория")
        self.knowledge_entity = QComboBox()
        self.knowledge_entity.addItem("Все сущности", None)
        self.knowledge_source = QComboBox()
        self.knowledge_source.addItem("Все источники", None)
        for label, value in (
            ("Desktop", "desktop"),
            ("Telegram", "telegram"),
            ("Документы", "document"),
            ("Пользователь", "user"),
        ):
            self.knowledge_source.addItem(label, value)
        self.knowledge_date_from = QLineEdit()
        self.knowledge_date_from.setPlaceholderText("Дата от: YYYY-MM-DD")
        self.knowledge_date_to = QLineEdit()
        self.knowledge_date_to.setPlaceholderText("Дата до: YYYY-MM-DD")
        filters.addWidget(self.knowledge_category)
        filters.addWidget(self.knowledge_entity)
        filters.addWidget(self.knowledge_source)
        filters.addWidget(self.knowledge_date_from)
        filters.addWidget(self.knowledge_date_to)
        self.memory_table = self._table(
            ["Тип", "Содержание", "Категория", "Статус", "Источник", "Обновлена"]
        )
        self.memory_table.doubleClicked.connect(self.edit_record)
        self.knowledge_hint = QLabel("")
        self.knowledge_hint.setProperty("role", "muted")
        layout.addLayout(toolbar)
        layout.addLayout(filters)
        layout.addWidget(self.knowledge_hint)
        layout.addWidget(self.memory_table, 1)
        self.tabs.addTab(page, "База знаний")

    def _build_entities(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        toolbar = QHBoxLayout()
        self.entity_search = QLineEdit()
        self.entity_search.setPlaceholderText("Имя или алиас сущности…")
        self.entity_search.returnPressed.connect(self.refresh_entities)
        toolbar.addWidget(self.entity_search, 1)
        toolbar.addWidget(self.button("Найти", "search", self.refresh_entities))
        toolbar.addWidget(self.button("Создать", "plus", self.create_entity))
        toolbar.addWidget(self.button("Изменить", "edit", self.edit_entity))
        toolbar.addWidget(self.button("Объединить", "tools", self.merge_entity))
        toolbar.addWidget(self.button("Разделить", "plus", self.split_entity))
        toolbar.addWidget(self.button("Карточка", "overview", self.view_entity))
        self.entity_table = self._table(["Название", "Тип", "Описание", "Статус", "Обновлена"])
        self.entity_table.doubleClicked.connect(self.view_entity)
        layout.addLayout(toolbar)
        layout.addWidget(self.entity_table, 1)
        self.tabs.addTab(page, "Сущности")

    def _build_graph(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        toolbar = QHBoxLayout()
        self.graph_depth = QSpinBox()
        self.graph_depth.setRange(1, 3)
        self.graph_depth.setValue(1)
        self.graph_entity = QComboBox()
        self.graph_entity.addItem("Самые связанные сущности", None)
        self.graph_entity_type = QComboBox()
        self.graph_entity_type.addItem("Все типы сущностей", None)
        for value, label in (
            ("person", "Люди"),
            ("organization", "Организации"),
            ("project", "Проекты"),
            ("device", "Устройства"),
            ("vehicle", "Транспорт"),
            ("place", "Места"),
            ("real_estate", "Недвижимость"),
            ("software", "ПО"),
            ("service", "Сервисы"),
            ("hardware_component", "Компоненты"),
            ("custom", "Пользовательские"),
        ):
            self.graph_entity_type.addItem(label, value)
        self.graph_relationship_type = QComboBox()
        self.graph_relationship_type.addItem("Все типы связей", None)
        for value, label in (
            ("belongs_to", "Принадлежит"),
            ("uses", "Использует"),
            ("part_of", "Является частью"),
            ("connected_to", "Подключён к"),
            ("located_in", "Расположен в"),
            ("related_to", "Связан с"),
            ("depends_on", "Зависит от"),
            ("project_of", "Относится к проекту"),
            ("replaces", "Заменяет"),
            ("interacts_with", "Взаимодействует с"),
        ):
            self.graph_relationship_type.addItem(label, value)
        toolbar.addWidget(QLabel("Центр"))
        toolbar.addWidget(self.graph_entity, 1)
        toolbar.addWidget(self.graph_entity_type)
        toolbar.addWidget(self.graph_relationship_type)
        toolbar.addWidget(QLabel("Глубина"))
        toolbar.addWidget(self.graph_depth)
        toolbar.addWidget(self.button("Показать", "refresh", self.refresh_graph))
        toolbar.addWidget(self.button("Карточка узла", "overview", self.view_graph_entity))
        self.graph_scene = QGraphicsScene(self)
        self.graph_scene.selectionChanged.connect(self.graph_selection_changed)
        self._graph_selected: dict[str, Any] | None = None
        self.graph_view = KnowledgeGraphView(self.graph_scene)
        self.graph_view.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.graph_info = QLabel("Колесо мыши масштабирует граф; узлы можно перемещать и выбирать.")
        self.graph_info.setProperty("role", "muted")
        layout.addLayout(toolbar)
        layout.addWidget(self.graph_view, 1)
        layout.addWidget(self.graph_info)
        self.tabs.addTab(page, "Граф знаний")

    def _build_index(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        card = Card()
        self.index_status = QLabel("Загрузка состояния индекса…")
        self.index_status.setWordWrap(True)
        self.index_progress = QProgressBar()
        self.index_progress.setRange(0, 100)
        controls = QHBoxLayout()
        controls.addWidget(self.button("Переиндексировать", "refresh", self.reindex))
        controls.addWidget(self.button("Приостановить", "pause", lambda: self.pause_index(True)))
        controls.addWidget(self.button("Продолжить", "plus", lambda: self.pause_index(False)))
        controls.addWidget(self.button("Отменить очередь", "delete", self.cancel_index))
        controls.addWidget(self.button("Обработать пакет", "download", self.process_index))
        controls.addWidget(self.button("Проверить целостность", "shield", self.check_index))
        controls.addStretch()
        card.body.addWidget(self.index_status)
        card.body.addWidget(self.index_progress)
        card.body.addLayout(controls)
        layout.addWidget(card)
        layout.addStretch()
        self.tabs.addTab(page, "Управление индексом")

    @staticmethod
    def _selected(table: QTableWidget) -> dict[str, Any] | None:
        row = table.currentRow()
        item = table.item(row, 0) if row >= 0 else None
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def refresh(self) -> None:
        self.work(
            lambda: self.client.request("GET", "/memory/overview"),
            self.render_overview,
        )
        self.refresh_knowledge()
        self.refresh_entities()
        self.refresh_graph()
        self.refresh_index()

    def render_overview(self, value: dict[str, Any]) -> None:
        memory = value.get("memories") or {}
        index = value.get("index") or {}
        values = {
            "memories": memory.get("total", 0),
            "entities": value.get("entities", 0),
            "documents": value.get("documents", 0),
            "relationships": value.get("relationships", 0),
            "current": memory.get("current_count", 0),
            "outdated": memory.get("outdated_count", 0),
            "indexed": index.get("indexed", 0),
            "storage": format_bytes(int(value.get("storage_bytes") or 0)),
        }
        for key, rendered in values.items():
            self.overview_metrics[key].set_value(str(rendered))
        self.overview_status.setText(
            f"Последняя индексация: {local_datetime(index.get('last_indexed'))}; "
            f"последняя консолидация: {local_datetime(value.get('last_consolidation'))}."
        )

    def refresh_knowledge(self) -> None:
        query = self.search.text().strip()
        status = self.knowledge_status.currentData()
        params: dict[str, Any] = {"q": query, "limit": 100}
        for key, value in (
            ("category", self.knowledge_category.text().strip()),
            ("entity_id", self.knowledge_entity.currentData()),
            ("source", self.knowledge_source.currentData()),
            ("date_from", self.knowledge_date_from.text().strip()),
            ("date_to", self.knowledge_date_to.text().strip()),
        ):
            if value:
                params[key] = value
        if self.search_mode.currentData() == "hybrid" and query:
            self.work(
                lambda: self.client.request("GET", "/memory/search", params=params),
                lambda value: self.render_memories(value.get("results") or [], value),
            )
        else:
            params["limit"] = 500
            if status:
                params["status"] = status
                params["include_archived"] = status == "archived"
            self.work(
                lambda: self.client.request("GET", "/memories", params=params),
                self.render_memories,
            )

    def render_memories(
        self, rows: list[dict[str, Any]], search: dict[str, Any] | None = None
    ) -> None:
        position = TablePosition(self.memory_table)
        self.memory_rows = rows
        self.memory_table.setRowCount(len(rows))
        labels = {
            "current": "Актуальная",
            "needs_clarification": "Требует уточнения",
            "outdated": "Устаревшая",
            "archived": "Архивная",
        }
        for index, row in enumerate(rows):
            values = (
                row.get("kind"),
                row.get("content"),
                row.get("category", "—"),
                labels.get(str(row.get("status")), row.get("status", "—")),
                row.get("source"),
                local_datetime(row.get("updated_at")),
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(str(value or "—"))
                item.setData(Qt.ItemDataRole.UserRole, row)
                self.memory_table.setItem(index, column, item)
        position.restore()
        if search:
            metrics = search.get("metrics") or {}
            fallback = " · " + EMBEDDINGS if search.get("embedding_error") else ""
            self.knowledge_hint.setText(
                f"Режим: {search.get('mode')}; найдено: {metrics.get('found', len(rows))}; "
                f"поиск: {metrics.get('search_ms', 0)} мс{fallback}"
            )
        else:
            self.knowledge_hint.setText(f"Записей: {len(rows)}")

    def create_record(self, *, note=False) -> None:
        dialog = MemoryDialog(self)
        dialog.finished.connect(dialog.deleteLater)
        if note:
            dialog.setWindowTitle("Новая заметка")
            dialog.kind.setCurrentIndex(dialog.kind.findData("note"))
            dialog.content.setFocus()
        if dialog.exec() == QDialog.DialogCode.Accepted:
            payload = dialog.payload(True)
            if payload["content"]:
                self.work(
                    lambda: self.client.request("POST", "/memories", json=payload),
                    lambda _value: self.refresh_knowledge(),
                )

    def edit_record(self) -> None:
        row = self._selected(self.memory_table)
        if not row:
            QMessageBox.information(self, "Second Mind", "Сначала выберите запись.")
            return
        dialog = MemoryDialog(self, row)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            payload = dialog.payload(False)
            self.work(
                lambda: self.client.request(
                    "PATCH", f"/memories/{row['id']}", json=payload
                ),
                lambda _value: self.refresh_knowledge(),
            )

    def memory_history(self) -> None:
        row = self._selected(self.memory_table)
        if not row:
            QMessageBox.information(self, "Second Mind", "Сначала выберите запись.")
            return

        def render(history: list[dict[str, Any]]) -> None:
            dialog = QDialog(self)
            dialog.setWindowTitle("История знания")
            dialog.resize(760, 500)
            layout = QVBoxLayout(dialog)
            table = self._table(["Версия", "Содержание", "Статус", "Причина", "Изменена"])
            table.setRowCount(len(history))
            for index, item in enumerate(history):
                for column, value in enumerate(
                    (
                        item.get("version"),
                        item.get("content"),
                        item.get("status"),
                        item.get("change_reason"),
                        local_datetime(item.get("changed_at")),
                    )
                ):
                    table.setItem(index, column, QTableWidgetItem(str(value or "—")))
            layout.addWidget(table)
            buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
            buttons.rejected.connect(dialog.reject)
            layout.addWidget(buttons)
            dialog.exec()

        self.work(
            lambda: self.client.request("GET", f"/memories/{row['id']}/history"),
            render,
        )

    def archive_memory(self) -> None:
        row = self._selected(self.memory_table)
        if not row:
            return
        self.work(
            lambda: self.client.request("POST", f"/memories/{row['id']}/archive"),
            lambda _value: self.refresh(),
        )

    def delete_memory(self) -> None:
        row = self._selected(self.memory_table)
        if not row:
            return
        if QMessageBox.question(
            self,
            "Физическое удаление",
            "Физически удалить знание, его векторы и историю? Резервные копии не изменяются.",
        ) != QMessageBox.StandardButton.Yes:
            return
        self.work(
            lambda: self.client.request("DELETE", f"/memories/{row['id']}"),
            lambda _value: self.refresh(),
        )

    def refresh_entities(self) -> None:
        self.work(
            lambda: self.client.request(
                "GET", "/entities", params={"q": self.entity_search.text().strip(), "limit": 500}
            ),
            self.render_entities,
        )

    def render_entities(self, rows: list[dict[str, Any]]) -> None:
        position = TablePosition(self.entity_table)
        self.entity_rows = rows
        self.entity_table.setRowCount(len(rows))
        selected = self.graph_entity.currentData()
        selected_knowledge = self.knowledge_entity.currentData()
        self.graph_entity.blockSignals(True)
        self.knowledge_entity.blockSignals(True)
        self.graph_entity.clear()
        self.knowledge_entity.clear()
        self.graph_entity.addItem("Самые связанные сущности", None)
        self.knowledge_entity.addItem("Все сущности", None)
        for index, row in enumerate(rows):
            values = (
                row.get("name"),
                row.get("entity_type"),
                row.get("description"),
                row.get("status"),
                local_datetime(row.get("updated_at")),
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(str(value or "—"))
                item.setData(Qt.ItemDataRole.UserRole, row)
                self.entity_table.setItem(index, column, item)
            self.graph_entity.addItem(str(row.get("name")), row.get("id"))
            self.knowledge_entity.addItem(str(row.get("name")), row.get("id"))
        position.restore()
        self.graph_entity.setCurrentIndex(max(0, self.graph_entity.findData(selected)))
        self.knowledge_entity.setCurrentIndex(
            max(0, self.knowledge_entity.findData(selected_knowledge))
        )
        self.graph_entity.blockSignals(False)
        self.knowledge_entity.blockSignals(False)

    def create_entity(self) -> None:
        dialog = EntityDialog(self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            payload = dialog.payload()
        except (ValueError, json.JSONDecodeError) as exc:
            self.show_error(f"Некорректные атрибуты: {exc}")
            return
        if not payload["name"]:
            self.show_error("Введите название сущности.")
            return
        self.work(
            lambda: self.client.request("POST", "/entities", json=payload),
            lambda _value: self.refresh(),
        )

    def edit_entity(self) -> None:
        row = self._selected(self.entity_table)
        if not row:
            return

        def open_dialog(detail: dict[str, Any]) -> None:
            dialog = EntityDialog(self, detail)
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return
            try:
                payload = dialog.payload()
            except (ValueError, json.JSONDecodeError) as exc:
                self.show_error(f"Некорректные атрибуты: {exc}")
                return
            self.work(
                lambda: self.client.request("PATCH", f"/entities/{row['id']}", json=payload),
                lambda _value: self.refresh(),
            )

        self.work(lambda: self.client.request("GET", f"/entities/{row['id']}"), open_dialog)

    def view_entity(self) -> None:
        row = self._selected(self.entity_table)
        if not row:
            return

        self.work(
            lambda: self.client.request("GET", f"/entities/{row['id']}"),
            self.show_entity_detail,
        )

    def show_entity_detail(self, detail: dict[str, Any]) -> None:
        self.entity_detail_dialog(detail).exec()

    def entity_detail_dialog(self, detail: dict[str, Any]) -> QDialog:
        dialog = QDialog(self)
        dialog.setWindowTitle(str(detail.get("name") or "Сущность"))
        dialog.resize(700, 600)
        layout = QVBoxLayout(dialog)
        browser = QTextBrowser()

        def escape(value: Any) -> str:
            return html.escape(str(value or "—"))

        aliases = ", ".join(escape(value) for value in detail.get("aliases") or []) or "—"
        attributes = "".join(
            f"<li><b>{escape(key)}</b>: {escape(value)}</li>"
            for key, value in (detail.get("attributes") or {}).items()
        ) or "<li>Нет атрибутов</li>"
        memories = "".join(
            f"<li>{escape(item.get('content'))} "
            f"<small>({escape(item.get('status'))}, {escape(item.get('source'))})</small></li>"
            for item in detail.get("memories") or []
        ) or "<li>Нет связанных знаний</li>"
        relationships = "".join(
            f"<li><b>{escape(item.get('relationship_type'))}</b>: "
            f"{escape(item.get('source_name'))} → {escape(item.get('target_name'))}</li>"
            for item in detail.get("relationships") or []
        ) or "<li>Нет связанных сущностей</li>"
        documents = "".join(
            f"<li>{escape(item.get('filename'))}</li>" for item in detail.get("documents") or []
        ) or "<li>Нет связанных документов</li>"
        tasks = "".join(
            f"<li>{escape(item.get('title'))} · {escape(item.get('status'))}</li>"
            for item in detail.get("tasks") or []
        ) or "<li>Нет связанных задач</li>"
        history = "".join(
            f"<li>v{escape(item.get('version'))}: {escape(item.get('change_reason'))}, "
            f"{escape(local_datetime(item.get('changed_at')))}</li>"
            for item in detail.get("history") or []
        ) or "<li>Изменений ещё нет</li>"
        text_color = self.theme.palette.text
        muted_color = self.theme.palette.muted
        browser.setHtml(
            f"<body style='color:{text_color}; font-family:Segoe UI; font-size:10pt'>"
            f"<h1>{escape(detail.get('name'))}</h1>"
            f"<p style='color:{muted_color}'>{escape(detail.get('entity_type'))} · "
            f"{escape(detail.get('status'))}</p>"
            f"<p>{escape(detail.get('description'))}</p>"
            f"<p><b>Алиасы:</b> {aliases}</p>"
            f"<h3>Актуальные атрибуты</h3><ul>{attributes}</ul>"
            f"<h3>Связанные знания</h3><ul>{memories}</ul>"
            f"<h3>Связанные сущности</h3><ul>{relationships}</ul>"
            f"<h3>Документы</h3><ul>{documents}</ul>"
            f"<h3>Задачи</h3><ul>{tasks}</ul>"
            f"<h3>История изменений</h3><ul>{history}</ul>"
            "</body>"
        )
        layout.addWidget(browser)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        return dialog

    def graph_selection_changed(self) -> None:
        selected = self.graph_scene.selectedItems()
        self._graph_selected = selected[0].data(0) if selected else None
        if self._graph_selected:
            self.graph_info.setText(
                f"Выбрано: {self._graph_selected.get('name')} · "
                f"{self._graph_selected.get('entity_type')}. Узел можно перемещать."
            )

    def view_graph_entity(self) -> None:
        if not self._graph_selected:
            QMessageBox.information(self, "Граф знаний", "Сначала выберите узел графа.")
            return
        entity_id = self._graph_selected["id"]
        self.work(
            lambda: self.client.request("GET", f"/entities/{entity_id}"),
            self.show_entity_detail,
        )

    def merge_entity(self) -> None:
        source = self._selected(self.entity_table)
        if not source or len(self.entity_rows) < 2:
            return
        candidates = [row for row in self.entity_rows if row["id"] != source["id"]]
        labels = [f"{row['name']} · {row['entity_type']}" for row in candidates]
        selected, ok = QInputDialog.getItem(
            self, "Объединение сущностей", "Перенести выбранную сущность в:", labels, 0, False
        )
        if not ok:
            return
        target = candidates[labels.index(selected)]
        self.work(
            lambda: self.client.request(
                "POST", f"/entities/{source['id']}/merge/{target['id']}"
            ),
            lambda _value: self.refresh(),
        )

    def split_entity(self) -> None:
        source = self._selected(self.entity_table)
        if not source:
            return

        def choose(detail: dict[str, Any]) -> None:
            aliases = [
                alias for alias in detail.get("aliases") or [] if alias != detail.get("name")
            ]
            if not aliases:
                QMessageBox.information(self, "Разделение", "У сущности нет отдельного алиаса.")
                return
            alias, ok = QInputDialog.getItem(
                self, "Разделение сущности", "Алиас для новой сущности:", aliases, 0, False
            )
            if not ok:
                return
            new_name, ok = QInputDialog.getText(
                self, "Разделение сущности", "Название новой сущности:", text=alias
            )
            if not ok or not new_name.strip():
                return
            self.work(
                lambda: self.client.request(
                    "POST",
                    f"/entities/{source['id']}/split",
                    params={"alias": alias, "new_name": new_name.strip()},
                ),
                lambda _value: self.refresh(),
            )

        self.work(lambda: self.client.request("GET", f"/entities/{source['id']}"), choose)

    def refresh_graph(self) -> None:
        params = {
            "depth": self.graph_depth.value(),
            "limit": 200,
        }
        if self.graph_entity.currentData():
            params["entity_id"] = self.graph_entity.currentData()
        if self.graph_entity_type.currentData():
            params["entity_type"] = self.graph_entity_type.currentData()
        if self.graph_relationship_type.currentData():
            params["relationship_type"] = self.graph_relationship_type.currentData()
        self.work(
            lambda: self.client.request("GET", "/entities/graph", params=params),
            self.render_graph,
        )

    def render_graph(self, value: dict[str, Any]) -> None:
        self.graph_scene.clear()
        nodes = value.get("nodes") or []
        edges = value.get("edges") or []
        positions: dict[str, tuple[float, float]] = {}
        radius = max(120, min(360, 45 * len(nodes)))
        for index, node in enumerate(nodes):
            angle = 2 * math.pi * index / max(1, len(nodes))
            positions[str(node["id"])] = (math.cos(angle) * radius, math.sin(angle) * radius)
        for edge in edges:
            left = positions.get(str(edge["source_entity_id"]))
            right = positions.get(str(edge["target_entity_id"]))
            if left and right:
                line = QGraphicsLineItem(left[0], left[1], right[0], right[1])
                line.setPen(QPen(QColor(self.theme.palette.border), 1.5))
                self.graph_scene.addItem(line)
        for node in nodes:
            x, y = positions[str(node["id"])]
            item = QGraphicsEllipseItem(-42, -42, 84, 84)
            item.setPos(x, y)
            item.setBrush(QBrush(QColor(self.theme.palette.accent)))
            item.setPen(QPen(QColor(self.theme.palette.border), 2))
            item.setFlag(QGraphicsEllipseItem.GraphicsItemFlag.ItemIsMovable, True)
            item.setFlag(QGraphicsEllipseItem.GraphicsItemFlag.ItemIsSelectable, True)
            item.setToolTip(f"{node.get('name')}\n{node.get('entity_type')}")
            item.setData(0, node)
            self.graph_scene.addItem(item)
            label = QGraphicsSimpleTextItem(str(node.get("name") or "")[:24], item)
            label.setBrush(QBrush(QColor(self.theme.palette.text)))
            bounds = label.boundingRect()
            label.setPos(-bounds.width() / 2, -bounds.height() / 2)
        self.graph_scene.setSceneRect(self.graph_scene.itemsBoundingRect().adjusted(-80, -80, 80, 80))
        self.graph_view.fitInView(self.graph_scene.sceneRect(), Qt.AspectRatioMode.KeepAspectRatio)
        self.graph_info.setText(f"Сущностей: {len(nodes)}; связей: {len(edges)}; глубина: {self.graph_depth.value()}.")

    def refresh_index(self) -> None:
        self.work(
            lambda: self.client.request("GET", "/memory/index"), self.render_index
        )

    def render_index(self, value: dict[str, Any]) -> None:
        total = int(value.get("indexed", 0)) + int(value.get("pending", 0))
        percent = int(int(value.get("indexed", 0)) * 100 / max(1, total))
        self.index_progress.setValue(percent)
        self.index_status.setText(
            f"Модель: {value.get('model') or 'не выбрана'}\n"
            f"Состояние: {'приостановлен' if value.get('paused') else 'активен'}; "
            f"размерность: {value.get('dimension') or '—'}; совместимость: "
            f"{'да' if value.get('compatible') else 'нет'}\n"
            f"Индексировано: {value.get('indexed', 0)}; в очереди: {value.get('pending', 0)}; "
            f"обрабатывается: {value.get('processing', 0)}; ошибок: {value.get('errors', 0)}; "
            f"последняя индексация: {local_datetime(value.get('last_indexed'))}."
        )

    def reindex(self) -> None:
        self.work(
            lambda: self.client.request("POST", "/memory/index/reindex", timeout=60),
            lambda value: self.render_index(value),
        )

    def pause_index(self, paused: bool) -> None:
        self.work(
            lambda: self.client.request(
                "PATCH", "/settings", json={"embedding_index_paused": paused}
            ),
            lambda _value: self.refresh_index(),
        )

    def process_index(self) -> None:
        self.work(
            lambda: self.client.request("POST", "/memory/index/process", timeout=180),
            lambda _value: self.refresh(),
        )

    def cancel_index(self) -> None:
        self.work(
            lambda: self.client.request("POST", "/memory/index/cancel"),
            lambda _value: self.refresh_index(),
        )

    def check_index(self) -> None:
        self.work(
            lambda: self.client.request("GET", "/memory/index/integrity"),
            lambda value: QMessageBox.information(
                self,
                "Целостность индекса",
                "Индекс совместим." if value.get("ok") else json.dumps(value, ensure_ascii=False),
            ),
        )


class ProjectDialog(QDialog):
    def __init__(self, parent: QWidget, row: dict[str, Any] | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Изменить проект" if row else "Новый проект")
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.name = QLineEdit(str((row or {}).get("name", "")))
        self.description = QPlainTextEdit(str((row or {}).get("description", "")))
        self.status = QComboBox()
        for value in ("active", "paused", "completed", "archived"):
            self.status.addItem(human_status(value), value)
        self.status.setCurrentIndex(
            max(0, self.status.findData((row or {}).get("status", "active")))
        )
        form.addRow("Название", self.name)
        form.addRow("Описание", self.description)
        form.addRow("Статус", self.status)
        layout.addLayout(form)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def payload(self, creating: bool) -> dict[str, Any]:
        value: dict[str, Any] = {
            "name": self.name.text().strip(),
            "description": self.description.toPlainText().strip(),
        }
        if not creating:
            value["status"] = self.status.currentData()
        return value


class ProjectsPage(RecordsPage):
    def __init__(self, client: ApiClient, theme: ThemeManager) -> None:
        super().__init__(
            client,
            theme,
            "Проекты",
            "Группировка задач и контекста по направлениям работы.",
            "/projects",
            [
                ("name", "Проект", None),
                ("status", "Статус", human_status),
                ("description", "Описание", None),
                ("updated_at", "Изменён", local_datetime),
            ],
            "projects",
            "Проектов пока нет",
            "Создайте проект, чтобы объединить связанные задачи и материалы.",
        )

    def create_record(self) -> None:
        dialog = ProjectDialog(self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            payload = dialog.payload(True)
            self.work(
                lambda: self.client.request("POST", "/projects", json=payload),
                lambda _value: self.refresh(),
            )

    def edit_record(self) -> None:
        row = self.require_selected()
        if not row:
            return
        dialog = ProjectDialog(self, row)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            payload = dialog.payload(False)
            self.work(
                lambda: self.client.request(
                    "PATCH", f"/projects/{row['id']}", json=payload
                ),
                lambda _value: self.refresh(),
            )


class ReminderDialog(QDialog):
    def __init__(self, parent: QWidget, row: dict[str, Any] | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Изменить напоминание" if row else "Новое напоминание")
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.text = QLineEdit(str((row or {}).get("text", "")))
        self.due = QDateTimeEdit(QDateTime.currentDateTime().addSecs(3600))
        self.due.setCalendarPopup(True)
        self.due.setDisplayFormat("dd.MM.yyyy HH:mm")
        if (row or {}).get("due_at"):
            parsed = QDateTime.fromString(str(row["due_at"]), Qt.DateFormat.ISODate)
            if parsed.isValid():
                self.due.setDateTime(parsed.toLocalTime())
        self.target = QComboBox()
        self.target.addItem("Приложение", "desktop")
        self.target.addItem("Telegram", "telegram")
        self.target.setCurrentIndex(
            max(0, self.target.findData((row or {}).get("target_transport", "desktop")))
        )
        self.status = QComboBox()
        for value in ("scheduled", "delivered", "cancelled"):
            self.status.addItem(human_status(value), value)
        self.status.setCurrentIndex(
            max(0, self.status.findData((row or {}).get("status", "scheduled")))
        )
        form.addRow("Текст", self.text)
        form.addRow("Дата и время", self.due)
        form.addRow("Канал", self.target)
        form.addRow("Статус", self.status)
        layout.addLayout(form)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def payload(self, creating: bool) -> dict[str, Any]:
        value: dict[str, Any] = {
            "text": self.text.text().strip(),
            "due_at": self.due.dateTime().toUTC().toString(Qt.DateFormat.ISODate),
        }
        if creating:
            value["target_transport"] = self.target.currentData()
        else:
            value["status"] = self.status.currentData()
        return value


class RemindersPage(RecordsPage):
    def __init__(self, client: ApiClient, theme: ThemeManager) -> None:
        super().__init__(
            client,
            theme,
            "Календарь",
            "Локальные напоминания с доставкой в приложение или Telegram.",
            "/reminders",
            [
                ("text", "Напоминание", None),
                ("due_at", "Когда", local_datetime),
                (
                    "target_transport",
                    "Канал",
                    lambda value: "Telegram" if value == "telegram" else "Приложение",
                ),
                ("status", "Статус", human_status),
            ],
            "calendar",
            "Напоминаний нет",
            "Создайте напоминание и выберите удобный канал доставки.",
        )

    def create_record(self) -> None:
        dialog = ReminderDialog(self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            payload = dialog.payload(True)
            self.work(
                lambda: self.client.request("POST", "/reminders", json=payload),
                lambda _value: self.refresh(),
            )


class CalendarEventDialog(QDialog):
    def __init__(
        self,
        parent: QWidget,
        calendars: list[dict[str, Any]],
        row: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Изменить событие" if row else "Новое событие Google Calendar")
        self.resize(620, 560)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.calendar = QComboBox()
        for item in calendars:
            self.calendar.addItem(
                str(item.get("summaryOverride") or item.get("summary") or item.get("id")),
                item.get("id"),
            )
        self.calendar.setCurrentIndex(
            max(0, self.calendar.findData((row or {}).get("calendar_id", "primary")))
        )
        self.summary = QLineEdit(str((row or {}).get("summary", "")))
        self.description = QPlainTextEdit(str((row or {}).get("description", "")))
        self.description.setMaximumHeight(100)
        self.location = QLineEdit(str((row or {}).get("location", "")))
        self.start = QDateTimeEdit(QDateTime.currentDateTime().addSecs(3600))
        self.end = QDateTimeEdit(QDateTime.currentDateTime().addSecs(7200))
        for editor in (self.start, self.end):
            editor.setCalendarPopup(True)
            editor.setDisplayFormat("dd.MM.yyyy HH:mm")
        event_start = (row or {}).get("start") or {}
        event_end = (row or {}).get("end") or {}
        all_day = "date" in event_start and "dateTime" not in event_start
        for editor, value in (
            (self.start, event_start.get("dateTime") or event_start.get("date")),
            (self.end, event_end.get("dateTime") or event_end.get("date")),
        ):
            if value:
                parsed = QDateTime.fromString(str(value), Qt.DateFormat.ISODate)
                if parsed.isValid():
                    editor.setDateTime(parsed.toLocalTime())
        self.all_day = QCheckBox("Событие на весь день")
        self.all_day.setChecked(all_day)
        self.recurrence = QLineEdit(
            "; ".join((row or {}).get("recurrence") or [])
        )
        self.recurrence.setPlaceholderText("Например: RRULE:FREQ=WEEKLY;BYDAY=MO")
        self.reminder_minutes = QSpinBox()
        self.reminder_minutes.setRange(0, 10080)
        self.reminder_minutes.setSpecialValueText("По умолчанию календаря")
        self.send_updates = QComboBox()
        self.send_updates.addItem("Не отправлять приглашения", "none")
        self.send_updates.addItem("Отправить всем участникам", "all")
        self.send_updates.addItem("Только внешним участникам", "externalOnly")
        form.addRow("Календарь", self.calendar)
        form.addRow("Название", self.summary)
        form.addRow("Начало", self.start)
        form.addRow("Конец", self.end)
        form.addRow("Тип", self.all_day)
        form.addRow("Место", self.location)
        form.addRow("Описание", self.description)
        form.addRow("Повтор", self.recurrence)
        form.addRow("Напомнить за, минут", self.reminder_minutes)
        form.addRow("Уведомления участникам", self.send_updates)
        layout.addLayout(form)
        warning = QLabel(
            "Начало и конец сохраняются явно. Приглашения не отправляются, пока вы не выберете это действие."
        )
        warning.setProperty("role", "muted")
        warning.setWordWrap(True)
        layout.addWidget(warning)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def payload(self) -> dict[str, Any]:
        if not self.summary.text().strip():
            raise ValueError("Введите название события.")
        if self.end.dateTime() <= self.start.dateTime():
            raise ValueError("Конец события должен быть позже начала.")
        payload: dict[str, Any] = {
            "calendar_id": self.calendar.currentData() or "primary",
            "summary": self.summary.text().strip(),
            "description": self.description.toPlainText().strip() or None,
            "location": self.location.text().strip() or None,
            "all_day": self.all_day.isChecked(),
            "send_updates": self.send_updates.currentData(),
        }
        if self.all_day.isChecked():
            payload["start"] = self.start.date().toString(Qt.DateFormat.ISODate)
            payload["end"] = self.end.date().toString(Qt.DateFormat.ISODate)
        else:
            payload["start"] = self.start.dateTime().toUTC().toString(Qt.DateFormat.ISODate)
            payload["end"] = self.end.dateTime().toUTC().toString(Qt.DateFormat.ISODate)
        recurrence = [
            value.strip()
            for value in self.recurrence.text().split(";")
            if value.strip()
        ]
        if recurrence:
            # Keep RRULE semicolons intact when the field contains one complete rule.
            raw = self.recurrence.text().strip()
            payload["recurrence"] = [raw] if raw.upper().startswith("RRULE:") else recurrence
        if self.reminder_minutes.value():
            payload["reminders"] = {
                "useDefault": False,
                "overrides": [
                    {"method": "popup", "minutes": self.reminder_minutes.value()}
                ],
            }
        return {key: value for key, value in payload.items() if value is not None}


class CalendarPage(BasePage):
    def __init__(self, client: ApiClient, theme: ThemeManager) -> None:
        super().__init__(
            client,
            theme,
            "Календарь",
            "Локальные напоминания и события Google Calendar без смешивания сущностей.",
        )
        self.actions.addWidget(self.button("Обновить", "refresh", self.refresh))
        self.actions.addWidget(self.button("Синхронизировать", "download", self.sync))
        controls = QHBoxLayout()
        self.mode = QComboBox()
        for value, label in (
            ("day", "День"),
            ("week", "Неделя"),
            ("month", "Месяц"),
            ("list", "Список событий"),
        ):
            self.mode.addItem(label, value)
        self.anchor = QDateEdit(QDate.currentDate())
        self.anchor.setCalendarPopup(True)
        self.anchor.setDisplayFormat("dd.MM.yyyy")
        self.source = QComboBox()
        self.source.addItem("Все источники", "all")
        self.source.addItem("Google Calendar", "google")
        self.source.addItem("Локальные напоминания", "local")
        self.calendar_filter = QComboBox()
        self.calendar_filter.addItem("Все календари", "all")
        self.search = QLineEdit()
        self.search.setPlaceholderText("Поиск событий…")
        for widget in (self.mode, self.anchor, self.source, self.calendar_filter):
            if isinstance(widget, QComboBox):
                widget.currentIndexChanged.connect(lambda _value: self.refresh())
            else:
                widget.dateChanged.connect(lambda _value: self.refresh())
        self.search.returnPressed.connect(self.refresh)
        controls.addWidget(QLabel("Режим"))
        controls.addWidget(self.mode)
        controls.addWidget(self.anchor)
        controls.addWidget(self.source)
        controls.addWidget(self.calendar_filter)
        controls.addWidget(self.search, 1)
        self.layout.addLayout(controls)
        actions = QHBoxLayout()
        actions.addWidget(self.button("Событие Google", "plus", self.create_external))
        actions.addWidget(self.button("Локальное напоминание", "calendar", self.create_local))
        actions.addWidget(self.button("Изменить", "edit", self.edit_selected))
        actions.addWidget(self.button("Удалить", "delete", self.delete_selected, kind="ghost"))
        actions.addStretch()
        self.layout.addLayout(actions)
        self.status = QLabel("Загрузка календаря…")
        self.status.setProperty("role", "muted")
        self.status.setWordWrap(True)
        self.layout.addWidget(self.status)
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(
            ["Когда", "Событие", "Источник", "Календарь / канал", "Статус", "Синхронизация"]
        )
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.layout.addWidget(self.table, 1)
        self.rows: list[dict[str, Any]] = []
        self.calendars: list[dict[str, Any]] = []
        self.integration: dict[str, Any] | None = None

    def _range(self) -> tuple[datetime, datetime]:
        selected = date(
            self.anchor.date().year(), self.anchor.date().month(), self.anchor.date().day()
        )
        mode = self.mode.currentData()
        if mode == "week":
            selected -= timedelta(days=selected.weekday())
            end = selected + timedelta(days=7)
        elif mode == "month":
            selected = selected.replace(day=1)
            end = (selected.replace(day=28) + timedelta(days=4)).replace(day=1)
        elif mode == "list":
            selected -= timedelta(days=30)
            end = selected + timedelta(days=395)
        else:
            end = selected + timedelta(days=1)
        zone = datetime.now().astimezone().tzinfo
        return (
            datetime.combine(selected, datetime.min.time(), zone),
            datetime.combine(end, datetime.min.time(), zone),
        )

    def refresh(self) -> None:
        start, end = self._range()
        query = self.search.text().strip()

        def operation() -> dict[str, Any]:
            integrations = self.client.request("GET", "/integrations")
            google = next(
                (item for item in integrations if item.get("id") == "google-calendar"),
                None,
            )
            local = self.client.request("GET", "/reminders", params={"limit": 500})
            calendars: list[dict[str, Any]] = []
            external: dict[str, Any] = {"events": [], "fresh": True}
            if google and google.get("enabled") and google.get("state") == "connected":
                calendars_result = self.client.request("GET", "/calendar/calendars")
                calendars = calendars_result.get("calendars") or []
                selected_calendar = self.calendar_filter.currentData()
                calendar_ids = (
                    [str(item["id"]) for item in calendars if item.get("id")]
                    if selected_calendar in {None, "all"}
                    else [str(selected_calendar)]
                ) or ["primary"]
                calendar_names = {
                    str(item.get("id")): str(item.get("summary") or item.get("id"))
                    for item in calendars
                }
                merged_events: list[dict[str, Any]] = []
                fresh = True
                warnings: list[str] = []
                for calendar_id in calendar_ids:
                    params: dict[str, Any] = {
                        "calendar_id": calendar_id,
                        "time_min": start.isoformat(),
                        "time_max": end.isoformat(),
                        "limit": 1000,
                    }
                    if query:
                        params["q"] = query
                    result = self.client.request("GET", "/calendar/events", params=params)
                    fresh = fresh and bool(result.get("fresh", True))
                    if result.get("warning"):
                        warnings.append(str(result["warning"]))
                    for event in result.get("events") or []:
                        merged_events.append(
                            {
                                **event,
                                "_calendar_id": calendar_id,
                                "_calendar_name": calendar_names.get(calendar_id, calendar_id),
                            }
                        )
                external = {
                    "events": merged_events,
                    "fresh": fresh,
                    "warning": "; ".join(dict.fromkeys(warnings)),
                }
            return {
                "integration": google,
                "local": local,
                "calendars": calendars,
                "external": external,
                "start": start,
                "end": end,
            }

        self.work(operation, self.render)

    def render(self, value: dict[str, Any]) -> None:
        self.integration = value["integration"]
        self.calendars = value["calendars"]
        selected_calendar = self.calendar_filter.currentData()
        self.calendar_filter.blockSignals(True)
        self.calendar_filter.clear()
        self.calendar_filter.addItem("Все календари", "all")
        for calendar in self.calendars:
            self.calendar_filter.addItem(
                str(calendar.get("summary") or calendar.get("id")), calendar.get("id")
            )
        self.calendar_filter.setCurrentIndex(
            max(0, self.calendar_filter.findData(selected_calendar))
        )
        self.calendar_filter.blockSignals(False)
        start: datetime = value["start"]
        end: datetime = value["end"]
        source = self.source.currentData()
        rows: list[dict[str, Any]] = []
        if source in {"all", "local"}:
            for reminder in value["local"]:
                try:
                    due = datetime.fromisoformat(str(reminder.get("due_at")).replace("Z", "+00:00"))
                except (TypeError, ValueError):
                    continue
                if start.astimezone() <= due.astimezone() < end.astimezone():
                    rows.append(
                        {
                            "kind": "local",
                            "id": reminder["id"],
                            "when": reminder.get("due_at"),
                            "title": reminder.get("text"),
                            "source": "Локально",
                            "calendar": "Telegram" if reminder.get("target_transport") == "telegram" else "Приложение",
                            "status": reminder.get("status"),
                            "sync": "Не требуется",
                            "raw": reminder,
                        }
                    )
        external = value["external"]
        if source in {"all", "google"}:
            for event in external.get("events") or []:
                begin = event.get("start") or {}
                rows.append(
                    {
                        "kind": "google",
                        "id": event.get("id"),
                        "when": begin.get("dateTime") or begin.get("date"),
                        "title": event.get("summary") or "Без названия",
                        "source": "Google Calendar",
                        "calendar": event.get("_calendar_name")
                        or event.get("organizer", {}).get("displayName")
                        or "Google",
                        "status": event.get("status"),
                        "sync": "Актуально" if external.get("fresh", True) else "Кэш устарел",
                        "calendar_id": event.get("_calendar_id") or "primary",
                        "raw": event,
                    }
                )
        rows.sort(key=lambda item: str(item.get("when") or ""))
        position = TablePosition(self.table)
        self.rows = rows
        self.table.setRowCount(len(rows))
        for row_index, row in enumerate(rows):
            values = (
                local_due(row["when"]),
                row["title"],
                row["source"],
                row["calendar"],
                human_status(row["status"]),
                row["sync"],
            )
            for column, rendered in enumerate(values):
                item = QTableWidgetItem(str(rendered or "—"))
                item.setData(Qt.ItemDataRole.UserRole, row)
                self.table.setItem(row_index, column, item)
        position.restore()
        if not self.integration or not self.integration.get("enabled"):
            self.status.setText(
                "Google Calendar не подключён. Локальные напоминания продолжают работать. "
                "Настройте подключение в разделе «Интеграции»."
            )
        elif not external.get("fresh", True):
            self.status.setText(
                "Показан локальный кэш Google Calendar; данные могут быть устаревшими. "
                + str(external.get("warning") or "")
            )
        else:
            self.status.setText(f"Записей в выбранном периоде: {len(rows)}")

    def _selected(self) -> dict[str, Any] | None:
        row = self.table.currentRow()
        item = self.table.item(row, 0) if row >= 0 else None
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def create_local(self) -> None:
        dialog = ReminderDialog(self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.work(
                lambda: self.client.request("POST", "/reminders", json=dialog.payload(True)),
                lambda _value: self.refresh(),
            )

    def create_external(self) -> None:
        if not self.integration or not self.integration.get("enabled"):
            QMessageBox.information(
                self, "Google Calendar", "Сначала подключите Google Calendar в разделе «Интеграции»."
            )
            return
        dialog = CalendarEventDialog(self, self.calendars)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            payload = dialog.payload()
        except ValueError as exc:
            self.show_error(str(exc))
            return
        self.work(
            lambda: self.client.request("POST", "/calendar/events", json=payload),
            lambda _value: self.refresh(),
        )

    def edit_selected(self) -> None:
        row = self._selected()
        if not row:
            return
        if row["kind"] == "local":
            dialog = ReminderDialog(self, row["raw"])
            if dialog.exec() == QDialog.DialogCode.Accepted:
                self.work(
                    lambda: self.client.request(
                        "PATCH", f"/reminders/{row['id']}", json=dialog.payload(False)
                    ),
                    lambda _value: self.refresh(),
                )
            return
        dialog = CalendarEventDialog(
            self,
            self.calendars,
            {**row["raw"], "calendar_id": row.get("calendar_id")},
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            payload = dialog.payload()
        except ValueError as exc:
            self.show_error(str(exc))
            return
        calendar_id = payload.pop("calendar_id")
        self.work(
            lambda: self.client.request(
                "PATCH",
                f"/calendar/events/{row['id']}",
                json={**payload, "calendar_id": calendar_id, "etag": row["raw"].get("etag")},
            ),
            lambda _value: self.refresh(),
        )

    def delete_selected(self) -> None:
        row = self._selected()
        if not row:
            return
        question = (
            "Удалить локальное напоминание?"
            if row["kind"] == "local"
            else f"Удалить событие «{row['title']}» из Google Calendar?"
        )
        if QMessageBox.question(self, "Подтверждение удаления", question) != QMessageBox.StandardButton.Yes:
            return
        if row["kind"] == "local":
            def operation() -> Any:
                return self.client.request("DELETE", f"/reminders/{row['id']}")
        else:
            def operation() -> Any:
                return self.client.request(
                    "DELETE",
                    f"/calendar/events/{row['id']}",
                    params={
                        "calendar_id": row.get("calendar_id", "primary"),
                        "etag": row["raw"].get("etag"),
                    },
                )
        self.work(operation, lambda _value: self.refresh())

    def sync(self) -> None:
        self.work(
            lambda: self.client.request("POST", "/calendar/sync", json={}),
            lambda _value: self.refresh(),
        )

    def edit_record(self) -> None:
        row = self.require_selected()
        if not row:
            return
        dialog = ReminderDialog(self, row)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            payload = dialog.payload(False)
            self.work(
                lambda: self.client.request(
                    "PATCH", f"/reminders/{row['id']}", json=payload
                ),
                lambda _value: self.refresh(),
            )


class DocumentsPage(RecordsPage):
    def __init__(self, client: ApiClient, theme: ThemeManager) -> None:
        super().__init__(
            client,
            theme,
            "Документы",
            "Локальные материалы и извлечённый текст для поиска ассистента.",
            "/documents",
            [
                ("filename", "Документ", None),
                ("media_type", "Тип", None),
                ("status", "Статус", human_status),
                (
                    "text_length",
                    "Символов",
                    lambda value: f"{int(value or 0):,}".replace(",", " "),
                ),
                ("created_at", "Добавлен", local_datetime),
            ],
            "documents",
            "Документов пока нет",
            "Добавьте документ или откройте центр вложений.",
            can_edit=False,
        )
        self.actions.addWidget(self.button("Вложения","attachment",lambda: Center(self).exec()))

    def create_record(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            "Добавить документы",
            "",
            "Документы (*.txt *.md *.csv *.json *.pdf *.docx *.xlsx *.png *.jpg *.jpeg *.webp *.yaml *.log)",
        )
        if not paths:
            return

        def upload() -> int:
            for value in paths:
                path = Path(value)
                self.client.request(
                    "POST",
                    "/documents",
                    files={"file": (path.name, path.read_bytes())},
                    timeout=180,
                )
            return len(paths)

        self.work(
            upload,
            lambda count: (
                QMessageBox.information(self, "Документы", f"Добавлено документов: {count}"),
                self.refresh(),
            ),
        )


class InboxPage(RecordsPage):
    def __init__(self, client: ApiClient, theme: ThemeManager) -> None:
        super().__init__(
            client,
            theme,
            "Входящие",
            "Очередь сообщений из подключённых каналов и результаты обработки.",
            "/inbox",
            [
                (
                    "transport",
                    "Канал",
                    lambda value: "Telegram" if value == "telegram" else str(value),
                ),
                ("sender_id", "Отправитель", lambda _value: "Пользователь"),
                ("status", "Статус", human_status),
                ("attempts", "Попытки", lambda value: str(value or 0)),
                ("created_at", "Получено", local_datetime),
            ],
            "inbox",
            "Входящих нет",
            "Новые сообщения из Telegram и других каналов появятся здесь.",
            can_create=False,
            can_edit=False,
        )

    def delete_label(self, row: dict[str, Any]) -> str:
        return f"входящее сообщение от {local_datetime(row.get('created_at'))}"


class ReadOnlyPage(RecordsPage):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs, can_create=False, can_edit=False, can_delete=False)


class AgentDialog(QDialog):
    def __init__(
        self,
        parent: QWidget,
        row: dict[str, Any] | None,
        tools: list[dict[str, Any]],
        skills: list[dict[str, Any]],
        models: list[dict[str, Any]],
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Настройка агента")
        self.resize(860, 780)
        root = QVBoxLayout(self)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        content = QWidget()
        form = QFormLayout(content)
        self.name = QLineEdit(str((row or {}).get("name", "")))
        self.description = QLineEdit(str((row or {}).get("description", "")))
        self.enabled = QCheckBox("Агент включён")
        self.enabled.setChecked(bool((row or {}).get("enabled", True)))
        self.inherit = QCheckBox("Наследовать глобальную модель")
        self.inherit.setChecked(bool((row or {}).get("inherit_global_model", True)))
        self.model = QComboBox()
        self.model.setEditable(True)
        self.model.addItem("", None)
        for item in models:
            key = item.get("key") or item.get("id") or item.get("display_name")
            if key:
                self.model.addItem(str(item.get("display_name") or key), str(key))
        current_model = (row or {}).get("model")
        if current_model:
            index = self.model.findData(current_model)
            if index < 0:
                self.model.addItem(str(current_model), str(current_model))
                index = self.model.count() - 1
            self.model.setCurrentIndex(index)
        self.temperature = QDoubleSpinBox()
        self.temperature.setRange(0, 2)
        self.temperature.setSingleStep(0.05)
        self.temperature.setValue(float((row or {}).get("temperature", 0.2)))
        self.reasoning = QComboBox()
        for title, value in (("Автоматически", None), ("Нет", "none"), ("Низкий", "low"), ("Средний", "medium"), ("Высокий", "high")):
            self.reasoning.addItem(title, value)
        self.reasoning.setCurrentIndex(max(0, self.reasoning.findData((row or {}).get("reasoning_effort"))))
        self.context_limit = QSpinBox()
        self.context_limit.setRange(1024, 1_000_000)
        self.context_limit.setValue(int((row or {}).get("context_limit", 16_000)))
        self.generation_limit = QSpinBox()
        self.generation_limit.setRange(64, 100_000)
        self.generation_limit.setValue(int((row or {}).get("generation_limit", 2_048)))
        self.timeout = QSpinBox()
        self.timeout.setRange(5, 900)
        self.timeout.setSuffix(" с")
        self.timeout.setValue(int((row or {}).get("timeout_seconds", 180)))
        self.max_tools = QSpinBox()
        self.max_tools.setRange(0, 64)
        self.max_tools.setValue(int((row or {}).get("max_tool_calls", 8)))
        self.memory = QComboBox()
        self.memory.addItem("Релевантная память", "relevant")
        self.memory.addItem("Без памяти", "none")
        self.memory.setCurrentIndex(max(0, self.memory.findData((row or {}).get("memory_policy", "relevant"))))
        self.confirmation = QComboBox()
        self.confirmation.addItem("По политикам инструментов", "policy")
        self.confirmation.addItem("Подтверждать изменения", "always")
        self.confirmation.setCurrentIndex(max(0, self.confirmation.findData((row or {}).get("confirmation_policy", "policy"))))
        self.prompt = QPlainTextEdit(str((row or {}).get("system_prompt", "")))
        self.prompt.setMinimumHeight(150)
        self.tools = QListWidget()
        self.tools.setMinimumHeight(120)
        selected_tools = set((row or {}).get("tools") or [])
        for item in tools:
            entry = QListWidgetItem(f"{item['name']} — {item.get('description', '')}")
            entry.setData(Qt.ItemDataRole.UserRole, item["name"])
            entry.setFlags(entry.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            entry.setCheckState(Qt.CheckState.Checked if item["name"] in selected_tools else Qt.CheckState.Unchecked)
            self.tools.addItem(entry)
        self.skills = QListWidget()
        self.skills.setMinimumHeight(130)
        selected_skills = set((row or {}).get("skills") or [])
        for item in skills:
            entry = QListWidgetItem(f"{item['name']} — {item.get('description', '')}")
            entry.setData(Qt.ItemDataRole.UserRole, item["id"])
            entry.setFlags(entry.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            entry.setCheckState(Qt.CheckState.Checked if item["id"] in selected_skills else Qt.CheckState.Unchecked)
            self.skills.addItem(entry)
        for label, widget in (
            ("Название", self.name),
            ("Описание", self.description),
            ("Состояние", self.enabled),
            ("Модель", self.inherit),
            ("Выбор модели", self.model),
            ("Temperature", self.temperature),
            ("Reasoning effort", self.reasoning),
            ("Лимит контекста", self.context_limit),
            ("Лимит генерации", self.generation_limit),
            ("Таймаут", self.timeout),
            ("Макс. инструментов", self.max_tools),
            ("Доступ к памяти", self.memory),
            ("Подтверждения", self.confirmation),
            ("Системный промпт", self.prompt),
            ("Инструменты", self.tools),
            ("Skills", self.skills),
        ):
            form.addRow(label, widget)
        scroll.setWidget(content)
        root.addWidget(scroll)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    @staticmethod
    def checked_values(widget: QListWidget) -> list[str]:
        return [
            str(widget.item(index).data(Qt.ItemDataRole.UserRole))
            for index in range(widget.count())
            if widget.item(index).checkState() == Qt.CheckState.Checked
        ]

    def payload(self) -> dict[str, Any]:
        return {
            "name": self.name.text().strip(),
            "description": self.description.text().strip(),
            "system_prompt": self.prompt.toPlainText().strip(),
            "enabled": self.enabled.isChecked(),
            "model": self.model.currentData() or self.model.currentText().strip() or None,
            "inherit_global_model": self.inherit.isChecked(),
            "temperature": self.temperature.value(),
            "reasoning_effort": self.reasoning.currentData(),
            "context_limit": self.context_limit.value(),
            "generation_limit": self.generation_limit.value(),
            "timeout_seconds": self.timeout.value(),
            "max_tool_calls": self.max_tools.value(),
            "tools": self.checked_values(self.tools),
            "skills": self.checked_values(self.skills),
            "memory_policy": self.memory.currentData(),
            "confirmation_policy": self.confirmation.currentData(),
        }


class AgentsPage(RecordsPage):
    def __init__(self, client: ApiClient, theme: ThemeManager) -> None:
        super().__init__(
            client,
            theme,
            "Агенты",
            "Профили, модели, Skills, инструменты, лимиты и политики выполнения.",
            "/agents",
            [
                ("name", "Агент", None),
                ("description", "Назначение", None),
                ("enabled", "Состояние", lambda value: "Включён" if value else "Отключён"),
                ("model", "Модель", lambda value: str(value or "Глобальная")),
                ("skills", "Skills", lambda value: str(len(value or []))),
            ],
            "agents",
            "Агенты не настроены",
            "Создайте профиль или восстановите встроенные роли.",
        )
        self.actions.addWidget(self.button("Импорт", "inbox", self.import_agent))
        self.actions.addWidget(self.button("Клонировать", "plus", self.clone_agent))
        self.actions.addWidget(self.button("Экспорт", "documents", self.export_agent))
        self.actions.addWidget(self.button("Сбросить", "refresh", self.reset_agent))
        self.actions.addWidget(self.button("Тест", "assistant", self.test_agent, kind="primary"))

    def catalogs(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
        tools = self.client.request("GET", "/tools")
        skills = self.client.request("GET", "/skills")
        try:
            models = self.client.request("GET", "/models")
        except Exception:
            models = []
        return tools, skills, models

    def create_record(self) -> None:
        try:
            tools, skills, models = self.catalogs()
        except Exception as exc:
            self.show_error(str(exc))
            return
        dialog = AgentDialog(self, None, tools, skills, models)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.work(lambda: self.client.request("POST", "/agents", json=dialog.payload()), lambda _value: self.refresh())

    def edit_record(self) -> None:
        row = self.require_selected()
        if not row:
            return
        try:
            tools, skills, models = self.catalogs()
        except Exception as exc:
            self.show_error(str(exc))
            return
        dialog = AgentDialog(self, row, tools, skills, models)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.work(lambda: self.client.request("PATCH", f"/agents/{row['id']}", json=dialog.payload()), lambda _value: self.refresh())

    def clone_agent(self) -> None:
        row = self.require_selected()
        if row:
            self.work(lambda: self.client.request("POST", f"/agents/{row['id']}/clone"), lambda _value: self.refresh())

    def reset_agent(self) -> None:
        row = self.require_selected()
        if row:
            self.work(lambda: self.client.request("POST", f"/agents/{row['id']}/reset"), lambda _value: self.refresh())

    def import_agent(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Импорт агента", "", "Agent JSON (*.json)")
        if path:
            self.work(lambda: self.client.request("POST", "/agents/import", json={"path": path}), lambda _value: self.refresh())

    def export_agent(self) -> None:
        row = self.require_selected()
        if not row:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Экспорт агента", f"{row['id']}.json", "Agent JSON (*.json)")
        if path:
            self.work(lambda: self.client.request("POST", f"/agents/{row['id']}/export", json={"path": path}), lambda result: QMessageBox.information(self, "Экспорт", f"Сохранено: {result['path']}"))

    def test_agent(self) -> None:
        row = self.require_selected()
        if not row:
            return
        text, ok = QInputDialog.getMultiLineText(self, "Тестовый запуск", row["name"], "Представься и кратко опиши свои возможности.")
        if ok and text.strip():
            self.work(
                lambda: self.client.request("POST", "/playground", json={"text": text, "agent_id": row["id"], "mode": "dry_run"}, timeout=600),
                lambda result: QMessageBox.information(self, "Результат теста", result["text"]),
            )


class SkillDialog(QDialog):
    TEMPLATE = """---
name: New Skill
description: Краткое описание назначения Skill.
version: 1.0.0
---
# Условия применения
Опишите, когда использовать Skill.

# Инструкции
Опишите ожидаемое поведение.

# Ограничения
Опишите запреты и границы.

# Примеры
Ввод: пример. Поведение: ожидаемый результат.
"""

    def __init__(self, parent: QWidget, row: dict[str, Any] | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Редактор SKILL.md")
        self.resize(820, 680)
        layout = QVBoxLayout(self)
        self.enabled = QCheckBox("Skill включён")
        self.enabled.setChecked(bool((row or {}).get("enabled", True)))
        self.content = QPlainTextEdit(str((row or {}).get("content") or self.TEMPLATE))
        self.content.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        layout.addWidget(self.enabled)
        layout.addWidget(self.content, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def payload(self) -> dict[str, Any]:
        return {"content": self.content.toPlainText(), "enabled": self.enabled.isChecked()}


class SkillsPage(RecordsPage):
    def __init__(self, client: ApiClient, theme: ThemeManager) -> None:
        super().__init__(
            client,
            theme,
            "Skills",
            "Версионируемая библиотека стандартных SKILL.md с прогрессивной загрузкой.",
            "/skills",
            [
                ("name", "Skill", None),
                ("description", "Описание", None),
                ("version", "Версия", None),
                ("enabled", "Состояние", lambda value: "Включён" if value else "Отключён"),
                ("agents", "Агенты", lambda value: ", ".join(value or []) or "—"),
            ],
            "skills",
            "Skills не найдены",
            "Импортируйте SKILL.md или восстановите встроенную библиотеку.",
        )
        self.actions.addWidget(self.button("Импорт", "inbox", self.import_skill))
        self.actions.addWidget(self.button("Экспорт", "documents", self.export_skill))
        self.actions.addWidget(self.button("Вкл/выкл", "overview", self.toggle_skill))
        self.actions.addWidget(self.button("Восстановить", "refresh", self.reset_skill))
        self.actions.addWidget(self.button("Тест", "assistant", self.test_skill, kind="primary"))

    def create_record(self) -> None:
        dialog = SkillDialog(self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.work(lambda: self.client.request("POST", "/skills", json=dialog.payload()), lambda _value: self.refresh())

    def edit_record(self) -> None:
        row = self.require_selected()
        if not row:
            return
        dialog = SkillDialog(self, row)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.work(lambda: self.client.request("PUT", f"/skills/{row['id']}", json=dialog.payload()), lambda _value: self.refresh())

    def import_skill(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Импорт каталога Skills")
        if not path:
            path, _ = QFileDialog.getOpenFileName(self, "Импорт SKILL.md", "", "SKILL.md (SKILL.md);;Markdown (*.md)")
        if path:
            self.work(lambda: self.client.request("POST", "/skills/import", json={"path": path}), lambda _value: self.refresh())

    def export_skill(self) -> None:
        row = self.require_selected()
        if not row:
            return
        path = QFileDialog.getExistingDirectory(self, "Экспорт Skill")
        if path:
            self.work(lambda: self.client.request("POST", f"/skills/{row['id']}/export", json={"path": path}), lambda result: QMessageBox.information(self, "Экспорт", f"Сохранено: {result['path']}"))

    def toggle_skill(self) -> None:
        row = self.require_selected()
        if row:
            self.work(lambda: self.client.request("PATCH", f"/skills/{row['id']}/enabled", json={"enabled": not row["enabled"]}), lambda _value: self.refresh())

    def reset_skill(self) -> None:
        row = self.require_selected()
        if row:
            self.work(lambda: self.client.request("POST", f"/skills/{row['id']}/reset"), lambda _value: self.refresh())

    def test_skill(self) -> None:
        row = self.require_selected()
        if not row:
            return
        text, ok = QInputDialog.getMultiLineText(self, "Тест Skill", row["name"], "Проверь применение этого Skill на запросе.")
        if ok and text.strip():
            self.work(
                lambda: self.client.request("POST", "/playground", json={"text": text, "skill_ids": [row["id"]], "mode": "dry_run"}, timeout=600),
                lambda result: QMessageBox.information(self, "Результат теста", result["text"]),
            )


class ToolsPage(ReadOnlyPage):
    def __init__(self, client: ApiClient, theme: ThemeManager) -> None:
        super().__init__(
            client,
            theme,
            "MCP и инструменты",
            "Схемы, backend-политики, подтверждения и фактическая история вызовов.",
            "/tools",
            [
                ("name", "Инструмент", None),
                ("description", "Описание", None),
                ("permission", "Класс доступа", None),
            ],
            "tools",
            "Инструменты не найдены",
            "Проверьте состояние Core и MCP.",
        )
        self.actions.addWidget(self.button("Политика", "settings", self.set_policy))
        self.actions.addWidget(self.button("История", "logs", self.show_history))
        self.actions.addWidget(self.button("Подтверждения", "inbox", self.show_approvals, kind="primary"))

    def set_policy(self) -> None:
        row = self.require_selected()
        if not row:
            return
        try:
            agents = self.client.request("GET", "/agents")
        except Exception as exc:
            self.show_error(str(exc))
            return
        names = [f"{item['name']} ({item['id']})" for item in agents]
        agent_name, ok = QInputDialog.getItem(self, "Политика", "Агент", names, 0, False)
        if not ok:
            return
        agent = agents[names.index(agent_name)]
        policy, ok = QInputDialog.getItem(self, "Политика", "Режим", ["auto", "confirm", "deny"], 0, False)
        if ok:
            self.work(lambda: self.client.request("PUT", f"/tools/{row['name']}/policy", json={"agent_id": agent["id"], "policy": policy, "timeout_seconds": 60}), lambda _value: QMessageBox.information(self, "Политика", "Политика сохранена."))

    def _show_rows(self, title: str, rows: list[dict[str, Any]]) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        dialog.resize(900, 520)
        layout = QVBoxLayout(dialog)
        text = QPlainTextEdit(json.dumps(rows, ensure_ascii=False, indent=2, default=str))
        text.setReadOnly(True)
        layout.addWidget(text)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.exec()

    def show_history(self) -> None:
        try:
            self._show_rows("История инструментов", self.client.request("GET", "/tool-history"))
        except Exception as exc:
            self.show_error(str(exc))

    def show_approvals(self) -> None:
        try:
            rows = self.client.request("GET", "/tool-approvals", params={"status": "pending"})
        except Exception as exc:
            self.show_error(str(exc))
            return
        if not rows:
            QMessageBox.information(self, "Подтверждения", "Ожидающих действий нет.")
            return
        labels = [f"{row['tool_name']} · {row['agent_id']} · {row['id']}" for row in rows]
        selected, ok = QInputDialog.getItem(self, "Подтверждение действия", "Действие", labels, 0, False)
        if not ok:
            return
        row = rows[labels.index(selected)]
        choice = QMessageBox.question(self, "Подтверждение", f"Выполнить {row['tool_name']}?\n{json.dumps(row['arguments'], ensure_ascii=False)}")
        action = "approve" if choice == QMessageBox.StandardButton.Yes else "deny"
        self.work(lambda: self.client.request("POST", f"/tool-approvals/{row['id']}/{action}"), lambda result: QMessageBox.information(self, "Подтверждение", "Действие обработано."))


class PlaygroundPage(BasePage):
    def __init__(self, client: ApiClient, theme: ThemeManager) -> None:
        super().__init__(client, theme, "Agent Playground", "Безопасное тестирование агентов, Skills и инструментов с полной трассой этапов.")
        controls = QHBoxLayout()
        self.mode = QComboBox()
        self.mode.addItem("Dry Run — без изменений", "dry_run")
        self.mode.addItem("Execution — реальные действия", "execution")
        self.agent = QComboBox()
        self.agent.addItem("Автоматическая маршрутизация", None)
        controls.addWidget(QLabel("Режим"))
        controls.addWidget(self.mode)
        controls.addWidget(QLabel("Агент"))
        controls.addWidget(self.agent, 1)
        controls.addWidget(self.button("Обновить", "refresh", self.refresh))
        self.layout.addLayout(controls)
        self.input = QPlainTextEdit()
        self.input.setPlaceholderText("Введите тестовый запрос на русском языке…")
        self.input.setMinimumHeight(150)
        self.layout.addWidget(self.input)
        self.run = self.button("Запустить сценарий", "assistant", self.execute, kind="primary")
        self.layout.addWidget(self.run, alignment=Qt.AlignmentFlag.AlignLeft)
        self.output = QTextBrowser()
        self.output.setPlaceholderText("Здесь появятся выбранный агент, Skills, этапы, инструменты и итоговый ответ.")
        self.layout.addWidget(self.output, 1)

    def refresh(self) -> None:
        self.work(lambda: self.client.request("GET", "/agents"), self.render_agents)

    def render_agents(self, rows: list[dict[str, Any]]) -> None:
        current = self.agent.currentData()
        self.agent.clear()
        self.agent.addItem("Автоматическая маршрутизация", None)
        for row in rows:
            if row.get("enabled"):
                self.agent.addItem(row["name"], row["id"])
        self.agent.setCurrentIndex(max(0, self.agent.findData(current)))

    def execute(self) -> None:
        text = self.input.toPlainText().strip()
        if not text:
            return
        self.run.setEnabled(False)
        payload = {"text": text, "agent_id": self.agent.currentData(), "mode": self.mode.currentData()}
        self.work(lambda: self.client.request("POST", "/playground", json=payload, timeout=600), self.render_result, self.failed)

    def render_result(self, result: dict[str, Any]) -> None:
        self.run.setEnabled(True)
        stages = "\n".join(f"• {item.get('at_ms', 0)} мс — {item.get('message', item.get('stage'))}" for item in result.get("trace", []))
        tools = "\n".join(f"• {item['name']}: {'OK' if item.get('result', {}).get('ok') else item.get('result', {}).get('message') or item.get('result', {}).get('error', 'ошибка')}" for item in result.get("tool_events", [])) or "• Не вызывались"
        self.output.setPlainText(f"Run: {result.get('run_id')}\nАгент: {result.get('agent_id')}\nSkills: {', '.join(result.get('skills') or []) or '—'}\n\nЭтапы:\n{stages}\n\nИнструменты:\n{tools}\n\nОтвет:\n{result['text']}")

    def failed(self, message: str) -> None:
        self.run.setEnabled(True)
        self.show_error(message)


class TelegramPage(BasePage):
    def __init__(self, client: ApiClient, theme: ThemeManager) -> None:
        super().__init__(
            client,
            theme,
            "Telegram",
            "Управление локальным шлюзом и проверка соединения с Bot API.",
        )
        self.actions.addWidget(
            self.button(
                "Проверить соединение", "shield", self.test_connection, kind="secondary"
            )
        )
        grid = QGridLayout()
        grid.setSpacing(12)
        self.status_card = MetricCard("Состояние шлюза", "telegram")
        self.config_card = MetricCard("Конфигурация", "settings")
        self.users_card = MetricCard("Разрешённые пользователи", "agents")
        grid.addWidget(self.status_card, 0, 0)
        grid.addWidget(self.config_card, 0, 1)
        grid.addWidget(self.users_card, 0, 2)
        self.layout.addLayout(grid)
        controls = Card()
        title = QLabel("Управление")
        title.setObjectName("sectionTitle")
        text = QLabel(
            "Long polling работает в Core и не зависит от открытого окна приложения."
        )
        text.setProperty("role", "muted")
        actions = QHBoxLayout()
        for label, action, icon in (
            ("Запустить", "start", "plus"),
            ("Остановить", "stop", "delete"),
            ("Перезапустить", "restart", "refresh"),
        ):
            actions.addWidget(
                self.button(
                    label,
                    icon,
                    lambda _checked=False, value=action: self.action(value),
                    kind="secondary",
                )
            )
        actions.addStretch()
        self.error = QLabel("")
        self.error.setWordWrap(True)
        self.error.setProperty("role", "muted")
        controls.body.addWidget(title)
        controls.body.addWidget(text)
        controls.body.addLayout(actions)
        controls.body.addWidget(self.error)
        self.layout.addWidget(controls)
        metrics = Card()
        metrics_title = QLabel("Фактические показатели")
        metrics_title.setObjectName("sectionTitle")
        self.metrics = QLabel("—")
        self.metrics.setWordWrap(True)
        self.metrics.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        metrics.body.addWidget(metrics_title)
        metrics.body.addWidget(self.metrics)
        self.layout.addWidget(metrics)
        queue = Card()
        queue_title = QLabel("Очередь исходящих сообщений")
        queue_title.setObjectName("sectionTitle")
        self.outbox = QTableWidget(0, 5)
        self.outbox.setHorizontalHeaderLabels(
            ["ID", "Состояние", "Попытки", "Ответ", "Последняя ошибка"]
        )
        self.outbox.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.outbox.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.outbox.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        queue_actions = QHBoxLayout()
        queue_actions.addWidget(
            self.button("Повторить доставку", "refresh", self.retry_selected, kind="secondary")
        )
        queue_actions.addWidget(
            self.button("Состояние и попытки", "logs", self.show_selected, kind="secondary")
        )
        queue_actions.addWidget(
            self.button("Отменить", "delete", self.cancel_selected, kind="secondary")
        )
        queue_actions.addStretch()
        queue.body.addWidget(queue_title)
        queue.body.addWidget(self.outbox)
        queue.body.addLayout(queue_actions)
        self.layout.addWidget(queue)
        self.layout.addStretch()

    def refresh(self) -> None:
        self.work(lambda: self.client.request("GET", "/telegram/status"), self.render)
        self.work(lambda: self.client.request("GET", "/telegram/outbox"), self.render_outbox)

    def action(self, action: str) -> None:
        self.work(lambda: self.client.request("POST", f"/telegram/{action}"), self.render)

    def test_connection(self) -> None:
        self.work(
            lambda: self.client.request("POST", "/telegram/test", timeout=30),
            lambda result: QMessageBox.information(
                self,
                "Telegram",
                f"Соединение установлено.\nБот: @{result.get('username') or 'без имени'}",
            ),
            lambda message: self.retry_check(message, self.test_connection),
        )

    def render(self, result: dict[str, Any]) -> None:
        self.status_card.set_value(
            "Запущен" if result.get("running") else "Остановлен", "Long polling"
        )
        self.config_card.set_value(
            "Готова" if result.get("configured") else "Не настроена",
            "Токен в Credential Manager"
            if result.get("configured")
            else "Укажите токен в настройках",
        )
        self.users_card.set_value(str(result.get("allowed_users", 0)), "Allowlist")
        self.error.setText(
            TELEGRAM
            if result.get("last_error")
            else "Ошибок соединения нет."
        )
        self.metrics.setText(
            "\n".join(
                (
                    f"Long polling: {result.get('long_polling', 'stopped')}",
                    f"Telegram API: {'доступен' if result.get('api_available') else 'нет подтверждения'}",
                    f"Подключение: {result.get('connection_mode', 'direct')}",
                    f"Последнее соединение: {result.get('last_successful_connection_at') or '—'}",
                    f"Последнее сообщение: {result.get('last_received_at') or '—'}",
                    f"Получено / обработано / доставлено: {result.get('received', 0)} / {result.get('processed', 0)} / {result.get('delivered', 0)}",
                    f"В очереди / ошибок / повторов: {result.get('queued', 0)} / {result.get('failed_deliveries', 0)} / {result.get('retries', 0)}",
                )
            )
        )

    def render_outbox(self, rows: list[dict[str, Any]]) -> None:
        position = TablePosition(self.outbox)
        self.outbox.setRowCount(len(rows))
        for row_index, row in enumerate(rows):
            values = (
                str(row.get("id", "")),
                str(row.get("status", "")),
                str(row.get("attempts", 0)),
                str(row.get("markdown_text", ""))[:240],
                str(row.get("last_error") or ""),
            )
            for column, value in enumerate(values):
                self.outbox.setItem(row_index, column, QTableWidgetItem(value))

        position.restore()

    def selected_outbox_id(self) -> str | None:
        row = self.outbox.currentRow()
        item = self.outbox.item(row, 0) if row >= 0 else None
        return item.text() if item else None

    def retry_selected(self) -> None:
        outbox_id = self.selected_outbox_id()
        if not outbox_id:
            self.show_error("Выберите сообщение в очереди.")
            return
        self.work(
            lambda: self.client.request("POST", f"/telegram/outbox/{outbox_id}/retry"),
            lambda _result: self.refresh(),
        )

    def cancel_selected(self) -> None:
        outbox_id = self.selected_outbox_id()
        if not outbox_id:
            self.show_error("Выберите ожидающее сообщение.")
            return
        if QMessageBox.question(
            self,
            "Отменить доставку",
            "Отменить ожидающую отправку? Обработка запроса повторно не запускается.",
        ) != QMessageBox.StandardButton.Yes:
            return
        self.work(
            lambda: self.client.request("POST", f"/telegram/outbox/{outbox_id}/cancel"),
            lambda _result: self.refresh(),
        )

    def show_selected(self) -> None:
        outbox_id = self.selected_outbox_id()
        if not outbox_id:
            self.show_error("Выберите сообщение.")
            return

        def show(result: dict[str, Any]) -> None:
            attempts = result.get("delivery_attempts") or []
            history = "\n".join(
                f"{item.get('created_at')} — {item.get('status')}: {item.get('error') or 'OK'}"
                for item in attempts
            ) or "Попыток доставки пока не было."
            QMessageBox.information(
                self,
                "Состояние доставки",
                f"Статус: {result.get('status')}\nПопытки: {result.get('attempts', 0)}\n\n{history}",
            )

        self.work(
            lambda: self.client.request("GET", f"/telegram/outbox/{outbox_id}"), show
        )


class GoogleIntegrationDialog(QDialog):
    def __init__(self, parent: QWidget, integration: dict[str, Any]) -> None:
        super().__init__(parent)
        self.setWindowTitle("Настройка Google Calendar")
        self.resize(650, 610)
        config = integration.get("config") or {}
        permissions = integration.get("permissions") or {}
        oauth = integration.get("oauth") or {}
        layout = QVBoxLayout(self)
        intro = QLabel(
            "Укажите OAuth Client ID типа Desktop app из Google Cloud Console. "
            "Second Mind не может зарегистрировать OAuth-приложение вместо вас."
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)
        form = QFormLayout()
        self.client_id = QLineEdit(str(oauth.get("client_id") or ""))
        self.client_secret = QLineEdit()
        self.client_secret.setEchoMode(QLineEdit.EchoMode.Password)
        self.client_secret.setPlaceholderText(
            "Оставьте пустым, чтобы сохранить ранее настроенный секрет"
        )
        self.read = QCheckBox("Чтение календарей, событий и занятости")
        self.read.setChecked(bool(permissions.get("read")))
        self.write = QCheckBox("Создание и изменение событий")
        self.write.setChecked(bool(permissions.get("write")))
        self.timezone = QLineEdit(str(config.get("timezone") or "Europe/Moscow"))
        self.timezone.setPlaceholderText("IANA timezone, например Europe/Moscow")
        self.calendars = QLineEdit(
            ", ".join(str(value) for value in config.get("calendar_ids") or ["primary"])
        )
        self.sync_interval = QSpinBox()
        self.sync_interval.setRange(1, 1440)
        self.sync_interval.setValue(int(config.get("sync_interval_minutes") or 15))
        self.cache_freshness = QSpinBox()
        self.cache_freshness.setRange(1, 1440)
        self.cache_freshness.setValue(int(config.get("cache_freshness_minutes") or 15))
        self.default_duration = QSpinBox()
        self.default_duration.setRange(0, 1440)
        self.default_duration.setSpecialValueText("Не задана — всегда уточнять")
        self.default_duration.setValue(
            int(config.get("default_event_duration_minutes") or 0)
        )
        self.workday_start = QLineEdit(str(config.get("workday_start") or ""))
        self.workday_start.setPlaceholderText("Например 09:00")
        self.workday_end = QLineEdit(str(config.get("workday_end") or ""))
        self.workday_end.setPlaceholderText("Например 18:00")
        form.addRow("OAuth Client ID", self.client_id)
        form.addRow("OAuth Client Secret", self.client_secret)
        form.addRow("Разрешение", self.read)
        form.addRow("Разрешение", self.write)
        form.addRow("Часовой пояс", self.timezone)
        form.addRow("Календари для синхронизации", self.calendars)
        form.addRow("Интервал синхронизации, мин", self.sync_interval)
        form.addRow("Свежесть кэша, мин", self.cache_freshness)
        form.addRow("Длительность события по умолчанию", self.default_duration)
        form.addRow("Начало рабочего дня", self.workday_start)
        form.addRow("Конец рабочего дня", self.workday_end)
        layout.addLayout(form)
        security = QLabel(
            "Access token, refresh token и Client Secret сохраняются в Windows Credential Manager. "
            "В SQLite и журналы они не записываются."
        )
        security.setProperty("role", "muted")
        security.setWordWrap(True)
        layout.addWidget(security)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def payload(self) -> dict[str, Any]:
        if not self.client_id.text().strip():
            raise ValueError("Укажите OAuth Client ID.")
        if not self.read.isChecked() and not self.write.isChecked():
            raise ValueError("Выберите хотя бы одно разрешение.")
        payload: dict[str, Any] = {
            "client_id": self.client_id.text().strip(),
            "read": self.read.isChecked(),
            "write": self.write.isChecked(),
            "timezone": self.timezone.text().strip(),
            "calendar_ids": [
                value.strip() for value in self.calendars.text().split(",") if value.strip()
            ]
            or ["primary"],
            "sync_interval_minutes": self.sync_interval.value(),
            "cache_freshness_minutes": self.cache_freshness.value(),
            "default_event_duration_minutes": self.default_duration.value() or None,
            "workday_start": self.workday_start.text().strip() or None,
            "workday_end": self.workday_end.text().strip() or None,
        }
        if self.client_secret.text():
            payload["client_secret"] = self.client_secret.text()
        return payload


class MCPServerDialog(QDialog):
    def __init__(self, parent: QWidget, row: dict[str, Any] | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("MCP-сервер")
        self.resize(660, 570)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.name = QLineEdit(str((row or {}).get("name", "")))
        self.transport = QComboBox()
        self.transport.addItem("Streamable HTTP", "streamable_http")
        self.transport.addItem("stdio — локальный процесс", "stdio")
        self.transport.setCurrentIndex(
            max(0, self.transport.findData((row or {}).get("transport", "streamable_http")))
        )
        self.url = QLineEdit(str((row or {}).get("url") or ""))
        self.url.setPlaceholderText("https://example.test/mcp")
        self.command = QLineEdit(str((row or {}).get("command") or ""))
        self.args = QLineEdit(
            json.dumps((row or {}).get("args") or [], ensure_ascii=False)
        )
        self.cwd = QLineEdit(str((row or {}).get("cwd") or ""))
        self.env = QPlainTextEdit(
            json.dumps((row or {}).get("env") or {}, ensure_ascii=False, indent=2)
        )
        self.env.setMaximumHeight(120)
        self.bearer = QLineEdit()
        self.bearer.setEchoMode(QLineEdit.EchoMode.Password)
        self.bearer.setPlaceholderText("Необязательно; хранится в Credential Manager")
        form.addRow("Название", self.name)
        form.addRow("Транспорт", self.transport)
        form.addRow("URL", self.url)
        form.addRow("Команда", self.command)
        form.addRow("Аргументы JSON", self.args)
        form.addRow("Рабочий каталог", self.cwd)
        form.addRow("Переменные окружения JSON", self.env)
        form.addRow("Bearer token", self.bearer)
        layout.addLayout(form)
        warning = QLabel(
            "Локальная команда не запускается при сохранении или импорте. Для stdio потребуется "
            "отдельное подтверждение. Управление процессом ограничивает жизненный цикл и окружение, "
            "но не является полной Windows sandbox-изоляцией."
        )
        warning.setProperty("role", "muted")
        warning.setWordWrap(True)
        layout.addWidget(warning)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def payload(self) -> dict[str, Any]:
        try:
            args = json.loads(self.args.text() or "[]")
            env = json.loads(self.env.toPlainText() or "{}")
        except json.JSONDecodeError as exc:
            raise ValueError(f"Некорректный JSON: {exc}") from exc
        if not isinstance(args, list) or not isinstance(env, dict):
            raise ValueError("Аргументы должны быть массивом, окружение — объектом JSON.")
        payload: dict[str, Any] = {
            "name": self.name.text().strip(),
            "transport": self.transport.currentData(),
            "url": self.url.text().strip() or None,
            "command": self.command.text().strip() or None,
            "args": args,
            "cwd": self.cwd.text().strip() or None,
            "env": env,
        }
        if self.bearer.text():
            payload["auth_type"] = "bearer"
            payload["bearer_token"] = self.bearer.text()
        return payload


class IntegrationsPage(BasePage):
    def __init__(self, client: ApiClient, theme: ThemeManager) -> None:
        super().__init__(
            client,
            theme,
            "Интеграции",
            "Google Calendar, сторонние MCP-серверы, полномочия и фактическая диагностика.",
        )
        self.actions.addWidget(self.button("Обновить", "refresh", self.refresh))
        self.tabs = QTabWidget()
        self.layout.addWidget(self.tabs, 1)
        self.integrations: list[dict[str, Any]] = []
        self.tools: list[dict[str, Any]] = []
        self.agents: list[dict[str, Any]] = []
        self.servers: list[dict[str, Any]] = []
        self.oauth_session_id: str | None = None
        self.oauth_timer = QTimer(self)
        self.oauth_timer.setInterval(1500)
        self.oauth_timer.timeout.connect(self.poll_oauth)
        self._build_overview()
        self._build_connected()
        self._build_catalog()
        self._build_mcp()
        self._build_authorization()
        self._build_permissions()
        self._build_history()
        self._build_diagnostics()

    @staticmethod
    def _table(headers: list[str]) -> QTableWidget:
        table = QTableWidget(0, len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.verticalHeader().setVisible(False)
        table.setAlternatingRowColors(True)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        return table

    @staticmethod
    def _tab() -> tuple[QWidget, QVBoxLayout]:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)
        return page, layout

    def _build_overview(self) -> None:
        page, layout = self._tab()
        metrics = QHBoxLayout()
        self.integration_metrics: dict[str, MetricCard] = {}
        for key, title in (
            ("connected", "Подключено"),
            ("tools", "Инструменты"),
            ("mcp", "MCP-серверы"),
            ("errors", "Ошибки"),
        ):
            card = MetricCard(title, "integrations")
            self.integration_metrics[key] = card
            metrics.addWidget(card)
        self.overview_table = self._table(
            ["Интеграция", "Тип", "Состояние", "Инструменты", "Последнее подключение"]
        )
        layout.addLayout(metrics)
        layout.addWidget(self.overview_table, 1)
        self.tabs.addTab(page, "Обзор")

    def _build_connected(self) -> None:
        page, layout = self._tab()
        self.connected_table = self._table(
            ["Сервис", "Состояние", "Авторизация", "Разрешения", "Последняя ошибка"]
        )
        controls = QHBoxLayout()
        controls.addWidget(self.button("Настроить", "settings", self.configure_google))
        controls.addWidget(self.button("Включить / отключить", "pause", self.toggle_google))
        controls.addWidget(self.button("Проверить", "refresh", self.test_google))
        controls.addStretch()
        layout.addWidget(self.connected_table, 1)
        layout.addLayout(controls)
        self.tabs.addTab(page, "Подключённые сервисы")

    def _build_catalog(self) -> None:
        page, layout = self._tab()
        card = Card()
        title = QLabel("Google Calendar")
        title.setObjectName("sectionTitle")
        description = QLabel(
            "Календари, события, поиск, перенос, занятость, свободные интервалы и инкрементальная синхронизация."
        )
        description.setWordWrap(True)
        card.body.addWidget(title)
        card.body.addWidget(description)
        card.body.addWidget(
            self.button("Настроить подключение", "plus", self.configure_google),
            alignment=Qt.AlignmentFlag.AlignLeft,
        )
        layout.addWidget(card)
        layout.addStretch()
        self.tabs.addTab(page, "Каталог интеграций")

    def _build_mcp(self) -> None:
        page, layout = self._tab()
        actions = QHBoxLayout()
        actions.addWidget(self.button("Добавить", "plus", self.add_mcp))
        actions.addWidget(self.button("Импорт JSON", "download", self.import_mcp))
        actions.addWidget(self.button("Экспорт", "attachment", self.export_mcp))
        actions.addWidget(self.button("Одобрить команду", "shield", self.approve_mcp))
        actions.addWidget(self.button("Проверить", "refresh", self.test_mcp))
        actions.addWidget(self.button("Вкл. / выкл.", "pause", self.toggle_mcp))
        actions.addWidget(self.button("Перезапустить", "refresh", self.restart_mcp))
        actions.addWidget(self.button("Удалить", "delete", self.delete_mcp, kind="ghost"))
        actions.addStretch()
        self.mcp_table = self._table(
            ["Сервер", "Транспорт", "Состояние", "Инструменты", "Команда одобрена", "Ошибка"]
        )
        layout.addLayout(actions)
        layout.addWidget(self.mcp_table, 1)
        self.tabs.addTab(page, "MCP-серверы")

    def _build_authorization(self) -> None:
        page, layout = self._tab()
        card = Card()
        self.oauth_status = QLabel("OAuth не настроен")
        self.oauth_status.setWordWrap(True)
        controls = QHBoxLayout()
        controls.addWidget(self.button("Настроить Client ID", "settings", self.configure_google))
        controls.addWidget(self.button("Открыть авторизацию", "plus", self.authorize_google))
        controls.addWidget(self.button("Отозвать", "delete", self.revoke_google, kind="ghost"))
        controls.addStretch()
        card.body.addWidget(self.oauth_status)
        card.body.addLayout(controls)
        layout.addWidget(card)
        instruction = QTextBrowser()
        instruction.setHtml(
            "<h3>Первичная настройка Google</h3>"
            "<ol><li>Создайте проект в Google Cloud Console и включите Google Calendar API.</li>"
            "<li>Настройте OAuth consent screen и добавьте свой аккаунт в Test users, если приложение в режиме Testing.</li>"
            "<li>Создайте OAuth Client ID с типом <b>Desktop app</b>.</li>"
            "<li>Скопируйте Client ID (и выданный secret) в Second Mind, затем откройте авторизацию.</li></ol>"
            "<p>Используется системный браузер, loopback callback, PKCE и проверка state. "
            "В режиме Testing refresh token для внешнего приложения может истечь через 7 дней.</p>"
        )
        layout.addWidget(instruction, 1)
        self.tabs.addTab(page, "Авторизация")

    def _build_permissions(self) -> None:
        page, layout = self._tab()
        controls = QHBoxLayout()
        self.permission_agent = QComboBox()
        controls.addWidget(QLabel("Агент"))
        controls.addWidget(self.permission_agent)
        controls.addWidget(self.button("Назначить / снять", "shield", self.assign_tool))
        controls.addWidget(self.button("Включить / отключить tool", "pause", self.toggle_tool))
        controls.addStretch()
        self.permission_table = self._table(
            ["Инструмент", "Источник", "Операция", "Доступность", "Назначенные агенты"]
        )
        layout.addLayout(controls)
        layout.addWidget(self.permission_table, 1)
        self.tabs.addTab(page, "Разрешения")

    def _build_history(self) -> None:
        page, layout = self._tab()
        self.history_table = self._table(
            ["Время", "Интеграция", "Операция", "Статус", "Длительность", "Ошибка"]
        )
        layout.addWidget(self.history_table, 1)
        self.tabs.addTab(page, "История операций")

    def _build_diagnostics(self) -> None:
        page, layout = self._tab()
        self.diagnostics = QPlainTextEdit()
        self.diagnostics.setReadOnly(True)
        layout.addWidget(self.diagnostics, 1)
        self.tabs.addTab(page, "Диагностика")

    @staticmethod
    def _selected(table: QTableWidget) -> dict[str, Any] | None:
        row = table.currentRow()
        item = table.item(row, 0) if row >= 0 else None
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def refresh(self) -> None:
        def operation() -> dict[str, Any]:
            return {
                "integrations": self.client.request("GET", "/integrations"),
                "tools": self.client.request("GET", "/integrations/tools"),
                "agents": self.client.request("GET", "/agents"),
                "history": self.client.request("GET", "/integrations/history", params={"limit": 300}),
                "servers": self.client.request("GET", "/mcp/servers"),
                "sync": self.client.request("GET", "/calendar/sync"),
            }

        self.work(operation, self.render)

    def render(self, value: dict[str, Any]) -> None:
        positions = [TablePosition(table) for table in (
            self.overview_table, self.connected_table, self.mcp_table, self.permission_table,
        )]
        agent = self.permission_agent.currentData()
        self.integrations = value["integrations"]
        self.tools = value["tools"]
        self.agents = value["agents"]
        self.servers = value["servers"]
        connected = sum(item.get("state") == "connected" for item in self.integrations)
        errors = sum(item.get("state") in {"error", "unavailable"} for item in self.integrations)
        for key, rendered in (
            ("connected", connected),
            ("tools", sum(item.get("available") for item in self.tools)),
            ("mcp", len(self.servers)),
            ("errors", errors),
        ):
            self.integration_metrics[key].set_value(str(rendered))
        self.overview_table.setRowCount(len(self.integrations))
        self.connected_table.setRowCount(len(self.integrations))
        for index, integration in enumerate(self.integrations):
            overview_values = (
                integration.get("name"),
                integration.get("integration_type"),
                integration.get("state"),
                f"{integration.get('available_tools', 0)} / {integration.get('tool_count', 0)}",
                local_datetime(integration.get("last_connected_at")),
            )
            for column, rendered in enumerate(overview_values):
                item = QTableWidgetItem(str(rendered or "—"))
                item.setData(Qt.ItemDataRole.UserRole, integration)
                self.overview_table.setItem(index, column, item)
            oauth = integration.get("oauth") or {}
            connected_values = (
                integration.get("name"),
                integration.get("state"),
                oauth.get("status") or integration.get("auth_method"),
                ", ".join(key for key, enabled in integration.get("permissions", {}).items() if enabled) or "—",
                INTEGRATION if integration.get("last_error") else "—",
            )
            for column, rendered in enumerate(connected_values):
                item = QTableWidgetItem(str(rendered or "—"))
                item.setData(Qt.ItemDataRole.UserRole, integration)
                self.connected_table.setItem(index, column, item)
        google = next(
            (item for item in self.integrations if item.get("id") == "google-calendar"),
            {},
        )
        oauth = google.get("oauth") or {}
        self.oauth_status.setText(
            f"Состояние: {oauth.get('status', 'не настроено')}; "
            f"Client ID: {oauth.get('client_id') or 'не задан'}; "
            f"refresh token: {'сохранён' if oauth.get('authorized') else 'нет'}; "
            f"scopes: {', '.join(oauth.get('scopes') or []) or '—'}"
        )
        self.mcp_table.setRowCount(len(self.servers))
        for index, server in enumerate(self.servers):
            values = (
                server.get("name"),
                server.get("transport"),
                server.get("state"),
                f"{server.get('enabled_tool_count', 0)} / {server.get('tool_count', 0)}",
                "Да" if server.get("executable_approved") else "Нет",
                INTEGRATION if server.get("last_error") else "—",
            )
            for column, rendered in enumerate(values):
                item = QTableWidgetItem(str(rendered or "—"))
                item.setData(Qt.ItemDataRole.UserRole, server)
                self.mcp_table.setItem(index, column, item)
        self.permission_agent.clear()
        for agent in self.agents:
            self.permission_agent.addItem(str(agent.get("name")), agent.get("id"))
        self.permission_agent.setCurrentIndex(max(0, self.permission_agent.findData(agent)))
        self.permission_table.setRowCount(len(self.tools))
        for index, tool in enumerate(self.tools):
            values = (
                tool.get("display_name") or tool.get("id"),
                tool.get("integration_name"),
                tool.get("operation_type"),
                "Доступен" if tool.get("available") else "Недоступен",
                ", ".join(tool.get("assigned_agents") or []) or "—",
            )
            for column, rendered in enumerate(values):
                item = QTableWidgetItem(str(rendered or "—"))
                item.setData(Qt.ItemDataRole.UserRole, tool)
                self.permission_table.setItem(index, column, item)
        for position in positions:
            position.restore()
        history = value["history"]
        self.history_table.setRowCount(len(history))
        for index, operation in enumerate(history):
            values = (
                local_datetime(operation.get("started_at")),
                operation.get("integration_name"),
                operation.get("action"),
                operation.get("status"),
                f"{operation.get('duration_ms') or 0} мс",
                operation.get("error") or "—",
            )
            for column, rendered in enumerate(values):
                self.history_table.setItem(index, column, QTableWidgetItem(str(rendered)))
        self.diagnostics.setPlainText(
            json.dumps(
                {
                    "integrations": self.integrations,
                    "mcp_servers": self.servers,
                    "calendar_sync": value["sync"],
                },
                ensure_ascii=False,
                indent=2,
                default=str,
            )
        )

    def _google(self) -> dict[str, Any] | None:
        return next(
            (item for item in self.integrations if item.get("id") == "google-calendar"),
            None,
        )

    def configure_google(self) -> None:
        integration = self._google()
        if not integration:
            return
        dialog = GoogleIntegrationDialog(self, integration)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            payload = dialog.payload()
        except ValueError as exc:
            self.show_error(str(exc))
            return
        self.work(
            lambda: self.client.request("PUT", "/integrations/google-calendar", json=payload),
            lambda _value: self.refresh(),
        )

    def authorize_google(self) -> None:
        def opened(result: dict[str, Any]) -> None:
            self.oauth_session_id = str(result["session_id"])
            QDesktopServices.openUrl(QUrl(str(result["authorization_url"])))
            self.oauth_status.setText("Ожидание ответа системного браузера…")
            self.oauth_timer.start()

        self.work(
            lambda: self.client.request("POST", "/integrations/google-calendar/oauth/start"),
            opened,
        )

    def poll_oauth(self) -> None:
        if not self.oauth_session_id:
            self.oauth_timer.stop()
            return
        session_id = self.oauth_session_id

        def received(value: dict[str, Any]) -> None:
            status = value.get("status")
            self.oauth_status.setText(f"OAuth: {status}")
            if status in {"authorized", "error", "expired", "cancelled"}:
                self.oauth_timer.stop()
                self.oauth_session_id = None
                self.refresh()

        self.work(
            lambda: self.client.request("GET", f"/integrations/oauth/sessions/{session_id}"),
            received,
            lambda _message: None,
        )

    def toggle_google(self) -> None:
        integration = self._google()
        if not integration:
            return
        self.work(
            lambda: self.client.request(
                "PATCH",
                "/integrations/google-calendar/enabled",
                json={"enabled": not integration.get("enabled")},
            ),
            lambda _value: self.refresh(),
        )

    def test_google(self) -> None:
        self.work(
            lambda: self.client.request("POST", "/integrations/google-calendar/test"),
            lambda result: (
                QMessageBox.information(
                    self,
                    "Google Calendar",
                    f"Соединение подтверждено за {result.get('duration_ms', 0)} мс.",
                ),
                self.refresh(),
            ),
            lambda message: self.retry_check(message, self.test_google),
        )

    def revoke_google(self) -> None:
        if QMessageBox.question(
            self, "Отозвать доступ", "Отозвать токены Google Calendar и отключить интеграцию?"
        ) != QMessageBox.StandardButton.Yes:
            return
        self.work(
            lambda: self.client.request("POST", "/integrations/google-calendar/oauth/revoke"),
            lambda _value: self.refresh(),
        )

    def add_mcp(self) -> None:
        dialog = MCPServerDialog(self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            payload = dialog.payload()
        except ValueError as exc:
            self.show_error(str(exc))
            return
        self.work(
            lambda: self.client.request("POST", "/mcp/servers", json=payload),
            lambda _value: self.refresh(),
        )

    def import_mcp(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Импорт MCP JSON", "", "JSON (*.json)")
        if not path:
            return
        try:
            payload = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            self.show_error(str(exc))
            return
        self.work(
            lambda: self.client.request("POST", "/mcp/import", json=payload),
            lambda result: (
                QMessageBox.information(
                    self,
                    "Импорт MCP",
                    f"Импортировано: {len(result.get('servers') or [])}. Команды не запускались.",
                ),
                self.refresh(),
            ),
        )

    def export_mcp(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "Экспорт MCP JSON", "mcp-config.json", "JSON (*.json)"
        )
        if not path:
            return

        def saved(result: dict[str, Any]) -> None:
            Path(path).write_text(
                json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            QMessageBox.information(self, "Экспорт MCP", "Конфигурация экспортирована без секретов.")

        self.work(lambda: self.client.request("GET", "/mcp/export"), saved)

    def _mcp_selected(self) -> dict[str, Any] | None:
        return self._selected(self.mcp_table)

    def approve_mcp(self) -> None:
        server = self._mcp_selected()
        if not server:
            return
        if server.get("transport") != "stdio":
            QMessageBox.information(self, "MCP", "Подтверждение требуется только для stdio.")
            return
        command = " ".join([str(server.get("command")), *(server.get("args") or [])])
        if QMessageBox.warning(
            self,
            "Запуск локального MCP-процесса",
            f"Разрешить Second Mind запускать локальную команду?\n\n{command}\n\n"
            "Это управление процессом, а не полноценная sandbox-изоляция Windows.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        ) != QMessageBox.StandardButton.Yes:
            return
        self.work(
            lambda: self.client.request(
                "POST", f"/mcp/servers/{server['id']}/approve", json={"approved": True}
            ),
            lambda _value: self.refresh(),
        )

    def test_mcp(self) -> None:
        server = self._mcp_selected()
        if not server:
            return
        self.work(
            lambda: self.client.request("POST", f"/mcp/servers/{server['id']}/test", timeout=180),
            lambda result: (
                QMessageBox.information(
                    self,
                    "MCP",
                    f"Протокол: {result.get('protocol_version')}\nИнструментов: {result.get('tools', 0)}",
                ),
                self.refresh(),
            ),
        )

    def toggle_mcp(self) -> None:
        server = self._mcp_selected()
        if not server:
            return
        self.work(
            lambda: self.client.request(
                "PATCH",
                f"/mcp/servers/{server['id']}/enabled",
                json={"enabled": not server.get("enabled")},
                timeout=180,
            ),
            lambda _value: self.refresh(),
        )

    def restart_mcp(self) -> None:
        server = self._mcp_selected()
        if not server:
            return
        self.work(
            lambda: self.client.request("POST", f"/mcp/servers/{server['id']}/restart", timeout=180),
            lambda _value: self.refresh(),
        )

    def delete_mcp(self) -> None:
        server = self._mcp_selected()
        if not server:
            return
        if QMessageBox.question(
            self, "Удалить MCP-сервер", f"Удалить конфигурацию «{server['name']}»?"
        ) != QMessageBox.StandardButton.Yes:
            return
        self.work(
            lambda: self.client.request("DELETE", f"/mcp/servers/{server['id']}"),
            lambda _value: self.refresh(),
        )

    def toggle_tool(self) -> None:
        tool = self._selected(self.permission_table)
        if not tool:
            return
        self.work(
            lambda: self.client.request(
                "PATCH",
                f"/integrations/tools/{tool['id']}/enabled",
                json={"enabled": not tool.get("enabled")},
            ),
            lambda _value: self.refresh(),
        )

    def assign_tool(self) -> None:
        tool = self._selected(self.permission_table)
        agent_id = self.permission_agent.currentData()
        if not tool or not agent_id:
            return
        assigned = agent_id not in (tool.get("assigned_agents") or [])
        self.work(
            lambda: self.client.request(
                "PUT",
                f"/integrations/tools/{tool['id']}/agents/{agent_id}",
                json={"assigned": assigned},
            ),
            lambda _value: self.refresh(),
        )


class ComingSoonPage(BasePage):
    def __init__(
        self,
        client: ApiClient,
        theme: ThemeManager,
        title: str,
        description: str,
        release: str,
    ) -> None:
        super().__init__(client, theme, title, description)
        card = Card()
        icon = QLabel()
        icon.setPixmap(svg_icon("skills", theme.palette.accent).pixmap(44, 44))
        status = StatusPill()
        status.set_status(f"Запланировано на {release}", "accent", theme.palette)
        heading = QLabel("Раздел ещё не реализован")
        heading.setStyleSheet("font-size:18px;font-weight:700;")
        text = QLabel(
            "Интерфейс честно показывает статус функции и не подменяет её демонстрационными данными."
        )
        text.setProperty("role", "muted")
        text.setWordWrap(True)
        card.body.addWidget(icon, alignment=Qt.AlignmentFlag.AlignCenter)
        card.body.addWidget(status, alignment=Qt.AlignmentFlag.AlignCenter)
        card.body.addWidget(heading, alignment=Qt.AlignmentFlag.AlignCenter)
        card.body.addWidget(text, alignment=Qt.AlignmentFlag.AlignCenter)
        card.body.addStretch()
        self.layout.addWidget(card, 1)


class StoragePage(BasePage):
    def __init__(self, client: ApiClient, theme: ThemeManager) -> None:
        super().__init__(
            client,
            theme,
            "Хранилище",
            "SQLite, вложения, резервные копии и свободное место — локально и прозрачно.",
        )
        self.actions.addWidget(
            self.button("Открыть папку", "folder", self.open_folder, kind="secondary")
        )
        self.actions.addWidget(self.button("Обновить", "refresh", self.refresh, kind="ghost"))
        self.data: dict[str, Any] = {}
        path_card = Card()
        row = QHBoxLayout()
        labels = QVBoxLayout()
        title = QLabel("Расположение данных")
        title.setObjectName("sectionTitle")
        self.path = QLabel("—")
        self.path.setProperty("role", "muted")
        self.path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        labels.addWidget(title)
        labels.addWidget(self.path)
        self.integrity = StatusPill("Проверка…")
        row.addLayout(labels, 1)
        row.addWidget(self.integrity)
        path_card.body.addLayout(row)
        self.layout.addWidget(path_card)
        stats = QGridLayout()
        stats.setSpacing(12)
        self.stat_cards: dict[str, MetricCard] = {}
        for index, (key, title, icon) in enumerate(
            (
                ("database", "База данных", "storage"),
                ("attachments", "Вложения", "attachment"),
                ("backups", "Резервные копии", "shield"),
                ("free", "Свободно на диске", "folder"),
            )
        ):
            card = MetricCard(title, icon)
            self.stat_cards[key] = card
            stats.addWidget(card, 0, index)
        self.layout.addLayout(stats)
        tabs = QTabWidget()
        overview = QWidget()
        overview_layout = QHBoxLayout(overview)
        overview_layout.setContentsMargins(16, 16, 16, 16)
        counts_card = Card()
        count_title = QLabel("Записи по категориям")
        count_title.setObjectName("sectionTitle")
        self.counts = QTableWidget(0, 2)
        self.counts.setHorizontalHeaderLabels(["Категория", "Количество"])
        self.counts.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.counts.horizontalHeader().setSectionResizeMode(
            1, QHeaderView.ResizeMode.ResizeToContents
        )
        self.counts.verticalHeader().setVisible(False)
        self.counts.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        counts_card.body.addWidget(count_title)
        counts_card.body.addWidget(self.counts)
        overview_layout.addWidget(counts_card, 1)
        operations = Card()
        operation_title = QLabel("Операции")
        operation_title.setObjectName("sectionTitle")
        operations.body.addWidget(operation_title)
        for text, icon, callback, kind in (
            ("Создать резервную копию", "shield", self.backup, "secondary"),
            ("Восстановить из копии", "refresh", self.restore, "secondary"),
            ("Экспортировать данные", "download", self.export, "secondary"),
            ("Проверить целостность", "shield", self.check_integrity, "secondary"),
            ("Оптимизировать базу", "storage", self.optimize, "secondary"),
            ("Очистить временные файлы", "delete", self.cleanup, "danger"),
            ("Изменить расположение", "folder", self.move_storage, "secondary"),
        ):
            operations.body.addWidget(self.button(text, icon, callback, kind=kind))
        operations.body.addStretch()
        overview_layout.addWidget(operations)
        tabs.addTab(overview, "Обзор и операции")
        backup_tab = QWidget()
        backup_layout = QVBoxLayout(backup_tab)
        backup_layout.setContentsMargins(16, 16, 16, 16)
        options = Card()
        form = QFormLayout()
        self.auto_backup = QCheckBox("Создавать резервные копии автоматически")
        self.interval = QSpinBox()
        self.interval.setRange(1, 720)
        self.interval.setSuffix(" ч")
        self.retention = QSpinBox()
        self.retention.setRange(1, 3650)
        self.retention.setSuffix(" дн")
        form.addRow("Автокопии", self.auto_backup)
        form.addRow("Интервал", self.interval)
        form.addRow("Хранить", self.retention)
        form.addRow(
            "",
            self.button(
                "Сохранить расписание",
                "settings",
                self.save_backup_settings,
                kind="secondary",
            ),
        )
        options.body.addLayout(form)
        self.backup_table = QTableWidget(0, 3)
        self.backup_table.setHorizontalHeaderLabels(["Файл", "Создана", "Размер"])
        self.backup_table.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.Stretch
        )
        self.backup_table.verticalHeader().setVisible(False)
        self.backup_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        backup_layout.addWidget(options)
        backup_layout.addWidget(self.backup_table, 1)
        tabs.addTab(backup_tab, "Резервные копии")
        self.layout.addWidget(tabs, 1)

    def refresh(self) -> None:
        self.work(lambda: self.client.request("GET", "/storage", timeout=90), self.render)

    def render(self, value: dict[str, Any]) -> None:
        self.data = value
        self.path.setText(value.get("database_path", "—"))
        integrity = value.get("integrity", {})
        self.integrity.set_status(
            "Целостность: OK" if integrity.get("ok") else "Требуется проверка",
            "success" if integrity.get("ok") else "danger",
            self.theme.palette,
        )
        self.stat_cards["database"].set_value(
            format_bytes(value.get("database_size")),
            f"Схема: v{value.get('schema_version', 0)}",
        )
        self.stat_cards["attachments"].set_value(
            format_bytes(value.get("attachments_size")),
            f"Документов: {value.get('counts', {}).get('documents', 0)}",
        )
        self.stat_cards["backups"].set_value(
            format_bytes(value.get("backups_size")),
            f"Последняя: {local_datetime(value.get('last_backup_at'))}",
        )
        self.stat_cards["free"].set_value(
            format_bytes(value.get("free_space")),
            f"Всего: {format_bytes(value.get('total_space'))}",
        )
        labels = {
            "tasks": "Задачи",
            "memories": "Память",
            "projects": "Проекты",
            "documents": "Документы",
            "conversations": "Диалоги",
            "messages": "Сообщения",
            "inbox": "Входящие",
            "reminders": "Напоминания",
            "execution_log": "События",
        }
        counts = value.get("counts", {})
        self.counts.setRowCount(len(labels))
        for index, (key, label) in enumerate(labels.items()):
            self.counts.setItem(index, 0, QTableWidgetItem(label))
            self.counts.setItem(index, 1, QTableWidgetItem(str(counts.get(key, 0))))
        backups = value.get("backups", [])
        self.backup_table.setRowCount(len(backups))
        for index, backup in enumerate(backups):
            self.backup_table.setItem(index, 0, QTableWidgetItem(backup["name"]))
            self.backup_table.setItem(
                index, 1, QTableWidgetItem(local_datetime(backup.get("created_at")))
            )
            self.backup_table.setItem(
                index, 2, QTableWidgetItem(format_bytes(backup.get("size")))
            )
        self.auto_backup.setChecked(bool(value.get("automatic_backups")))
        self.interval.setValue(int(value.get("backup_interval_hours", 24)))
        self.retention.setValue(int(value.get("backup_retention_days", 30)))

    def _done(self, message: str) -> Callable[[Any], None]:
        def complete(_value: Any) -> None:
            QMessageBox.information(self, "Хранилище", message)
            self.refresh()

        return complete

    def backup(self) -> None:
        self.work(
            lambda: self.client.request("POST", "/storage/backup", timeout=600),
            lambda result: (
                QMessageBox.information(
                    self, "Резервная копия", f"Копия создана:\n{result['path']}"
                ),
                self.refresh(),
            ),
        )

    def restore(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Резервная копия Second Mind",
            str(Path(self.data.get("data_dir", "")) / "backups"),
            "Second Mind backup (*.zip)",
        )
        if not path:
            return
        answer = QMessageBox.warning(
            self,
            "Восстановление данных",
            "Текущие данные будут заменены. Перед операцией автоматически создаётся страховочная копия. Продолжить?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.work(
            lambda: self.client.request(
                "POST",
                "/storage/restore",
                json={"path": path, "confirmed": True},
                timeout=1800,
            ),
            self._done("Данные восстановлены. Рекомендуется перезапустить Core."),
        )

    def export(self) -> None:
        path, selected_filter = QFileDialog.getSaveFileName(
            self,
            "Экспорт данных",
            str(Path.home() / "second-mind-export.json"),
            "JSON (*.json);;Markdown (*.md)",
        )
        if path:
            self.work(
                lambda: self.client.request(
                    "POST",
                    "/storage/export",
                    json={
                        "path": path,
                        "format": "markdown" if "Markdown" in selected_filter else "json",
                    },
                    timeout=600,
                ),
                lambda result: QMessageBox.information(
                    self, "Экспорт", f"Экспорт сохранён:\n{result['path']}"
                ),
            )

    def check_integrity(self) -> None:
        self.work(
            lambda: self.client.request("POST", "/storage/integrity", timeout=600),
            lambda result: (
                QMessageBox.information(
                    self,
                    "Проверка SQLite",
                    "Целостность подтверждена."
                    if result.get("ok")
                    else f"Обнаружена проблема:\n{result.get('message')}",
                ),
                self.refresh(),
            ),
        )

    def optimize(self) -> None:
        self.work(
            lambda: self.client.request("POST", "/storage/optimize", timeout=1800),
            lambda result: (
                QMessageBox.information(
                    self,
                    "Оптимизация",
                    f"Оптимизация завершена. Освобождено: {format_bytes(result.get('saved'))}",
                ),
                self.refresh(),
            ),
        )

    def cleanup(self) -> None:
        if (
            QMessageBox.question(
                self,
                "Очистка",
                "Удалить временные и незавершённые файлы? Пользовательские документы и резервные копии не затрагиваются.",
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        self.work(
            lambda: self.client.request(
                "POST", "/storage/cleanup", json={"confirmed": True}, timeout=600
            ),
            lambda result: (
                QMessageBox.information(
                    self,
                    "Очистка",
                    f"Удалено файлов: {result.get('files', 0)}\nОсвобождено: {format_bytes(result.get('bytes'))}",
                ),
                self.refresh(),
            ),
        )

    def move_storage(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Новое расположение хранилища")
        if not path:
            return
        answer = QMessageBox.warning(
            self,
            "Перенос хранилища",
            "База, вложения и резервные копии будут безопасно перенесены. Не закрывайте приложение до завершения. Продолжить?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.work(
            lambda: self.client.request(
                "POST",
                "/storage/move",
                json={"path": path, "confirmed": True},
                timeout=3600,
            ),
            self._done("Хранилище перенесено. Новое расположение уже используется Core."),
        )

    def open_folder(self) -> None:
        path = self.data.get("data_dir")
        if path:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def save_backup_settings(self) -> None:
        payload = {
            "automatic_backups": self.auto_backup.isChecked(),
            "backup_interval_hours": self.interval.value(),
            "backup_retention_days": self.retention.value(),
        }
        self.work(
            lambda: self.client.request("PATCH", "/settings", json=payload),
            lambda _value: (
                QMessageBox.information(
                    self, "Резервные копии", "Расписание сохранено."
                ),
                self.refresh(),
            ),
        )


class SettingsPage(BasePage):
    def __init__(
        self, client: ApiClient, theme: ThemeManager, controller: ServiceController
    ) -> None:
        super().__init__(
            client,
            theme,
            "Настройки",
            "Подключения, локальные модели, темы и управление Core.",
        )
        self.controller = controller
        self.tabs = QTabWidget()
        self.layout.addWidget(self.tabs, 1)
        self._build_general()
        self._build_ai()
        self._build_telegram()
        self._build_speech()
        self._build_diagnostics()

    def _tab(self) -> tuple[QWidget, QVBoxLayout]:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(14)
        return page, layout

    def _build_general(self) -> None:
        page, layout = self._tab()
        card = Card()
        form = QFormLayout()
        self.theme_mode = QComboBox()
        self.theme_mode.addItem("Системная", "system")
        self.theme_mode.addItem("Светлая", "light")
        self.theme_mode.addItem("Тёмная", "dark")
        self.autostart = QCheckBox("Запускать Core при входе в Windows")
        form.addRow("Тема", self.theme_mode)
        form.addRow("Автозапуск", self.autostart)
        card.body.addLayout(form)
        card.body.addWidget(
            self.button("Сохранить", "settings", self.save_general, kind="secondary"),
            alignment=Qt.AlignmentFlag.AlignLeft,
        )
        core = Card()
        title = QLabel("Управление Core")
        title.setObjectName("sectionTitle")
        self.core_status = QLabel("Проверка состояния…")
        self.core_status.setProperty("role", "muted")
        controls = QHBoxLayout()
        controls.addWidget(
            self.button(
                "Запустить",
                "plus",
                lambda: self.core_action("start"),
                kind="secondary",
            )
        )
        controls.addWidget(
            self.button(
                "Остановить",
                "delete",
                lambda: self.core_action("stop"),
                kind="secondary",
            )
        )
        controls.addWidget(
            self.button(
                "Перезапустить",
                "refresh",
                lambda: self.core_action("restart"),
                kind="secondary",
            )
        )
        controls.addStretch()
        core.body.addWidget(title)
        core.body.addWidget(self.core_status)
        core.body.addLayout(controls)
        layout.addWidget(card)
        layout.addWidget(core)
        layout.addStretch()
        self.tabs.addTab(page, "Общие")

    def _build_ai(self) -> None:
        page, layout = self._tab()
        card = Card()
        form = QFormLayout()
        self.llm_url = QLineEdit()
        self.models = QComboBox()
        self.models.setEditable(True)
        self.models.setPlaceholderText("Автоматический выбор")
        self.embedding_models = QComboBox()
        self.embedding_models.setEditable(True)
        self.embedding_models.setPlaceholderText("Embedding-модель отключена")
        self.llm_reasoning = QComboBox()
        for title, value in (
            ("Автоматически", None),
            ("Без рассуждений", "none"),
            ("Низкий", "low"),
            ("Средний", "medium"),
            ("Высокий", "high"),
        ):
            self.llm_reasoning.addItem(title, value)
        self.llm_warmup = QCheckBox("Прогревать выбранную модель при запуске Core")
        self.embedding_auto_index = QCheckBox("Индексировать новые знания в фоне")
        self.embedding_batch = QSpinBox()
        self.embedding_batch.setRange(1, 128)
        self.rag_top_k = QSpinBox()
        self.rag_top_k.setRange(1, 50)
        self.rag_context = QSpinBox()
        self.rag_context.setRange(1000, 100000)
        self.rag_context.setSingleStep(1000)
        self.chunk_size = QSpinBox()
        self.chunk_size.setRange(400, 20000)
        self.chunk_overlap = QSpinBox()
        self.chunk_overlap.setRange(0, 5000)
        self.auto_save_mode = QComboBox()
        for label, value in (
            ("Только по команде", "explicit"),
            ("Консервативный", "conservative"),
            ("Сбалансированный", "balanced"),
            ("Расширенный", "extended"),
        ):
            self.auto_save_mode.addItem(label, value)
        self.consolidation = QCheckBox("Включить безопасную фоновую консолидацию")
        form.addRow("LM Studio API", self.llm_url)
        form.addRow("Основная LLM", self.models)
        form.addRow("Embedding-модель", self.embedding_models)
        form.addRow("Reasoning Effort", self.llm_reasoning)
        form.addRow("Автопрогрев", self.llm_warmup)
        form.addRow("Автоиндексация", self.embedding_auto_index)
        form.addRow("Пакет embeddings", self.embedding_batch)
        form.addRow("RAG Top-K", self.rag_top_k)
        form.addRow("Лимит RAG-контекста", self.rag_context)
        form.addRow("Размер чанка", self.chunk_size)
        form.addRow("Перекрытие чанков", self.chunk_overlap)
        form.addRow("Автосохранение знаний", self.auto_save_mode)
        form.addRow("Консолидация", self.consolidation)
        card.body.addLayout(form)
        controls = QHBoxLayout()
        controls.addWidget(
            self.button("Получить модели", "refresh", self.load_models, kind="secondary")
        )
        controls.addWidget(
            self.button(
                "Проверить подключение",
                "shield",
                self.test_llm_connection,
                kind="secondary",
            )
        )
        controls.addWidget(
            self.button(
                "Проверить embeddings",
                "memory",
                self.test_embedding_connection,
                kind="secondary",
            )
        )
        controls.addWidget(
            self.button(
                "Прогреть сейчас",
                "download",
                self.warmup_llm,
                kind="secondary",
            )
        )
        controls.addWidget(
            self.button("Сохранить", "settings", self.save_ai, kind="secondary")
        )
        controls.addStretch()
        self.model_status = QLabel("")
        self.model_status.setProperty("role", "muted")
        card.body.addLayout(controls)
        card.body.addWidget(self.model_status)
        layout.addWidget(card)
        layout.addStretch()
        layout.insertWidget(1,self.button("Vision, OCR и ресурсы","attachment",lambda: VisionSettings(self).exec()))
        self.tabs.addTab(page, "Модели ИИ")

    def _build_telegram(self) -> None:
        page, layout = self._tab()
        card = Card()
        form = QFormLayout()
        self.telegram_token = QLineEdit()
        self.telegram_token.setEchoMode(QLineEdit.EchoMode.Password)
        self.allowed_ids = QLineEdit()
        self.allowed_ids.setPlaceholderText("123456789, 987654321")
        self.telegram_show_transcript = QCheckBox("Показывать расшифровку голосовых сообщений")
        self.telegram_enabled = QCheckBox("Запускать Telegram вместе с Core")
        self.telegram_proxy_mode = QComboBox()
        self.telegram_proxy_mode.addItem("Прямое подключение", "direct")
        self.telegram_proxy_mode.addItem("HTTP-прокси", "http")
        self.telegram_proxy_mode.addItem("SOCKS5-прокси", "socks5")
        self.telegram_proxy_host = QLineEdit()
        self.telegram_proxy_host.setPlaceholderText("127.0.0.1")
        self.telegram_proxy_port = QSpinBox()
        self.telegram_proxy_port.setRange(1, 65535)
        self.telegram_proxy_port.setValue(8080)
        self.telegram_proxy_username = QLineEdit()
        self.telegram_proxy_password = QLineEdit()
        self.telegram_proxy_password.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow("Bot token", self.telegram_token)
        form.addRow("Разрешённые User ID", self.allowed_ids)
        form.addRow("Шлюз", self.telegram_enabled)
        form.addRow("Голос", self.telegram_show_transcript)
        form.addRow("Подключение", self.telegram_proxy_mode)
        form.addRow("Адрес прокси", self.telegram_proxy_host)
        form.addRow("Порт прокси", self.telegram_proxy_port)
        form.addRow("Логин прокси", self.telegram_proxy_username)
        form.addRow("Пароль прокси", self.telegram_proxy_password)
        card.body.addLayout(form)
        controls = QHBoxLayout()
        controls.addWidget(
            self.button("Сохранить", "settings", self.save_telegram, kind="secondary")
        )
        controls.addWidget(
            self.button(
                "Проверить соединение", "shield", self.test_telegram, kind="secondary"
            )
        )
        controls.addStretch()
        self.telegram_test_status = QLabel(
            "Токен хранится в Windows Credential Manager и не отображается повторно."
        )
        self.telegram_test_status.setProperty("role", "muted")
        card.body.addLayout(controls)
        card.body.addWidget(self.telegram_test_status)
        layout.addWidget(card)
        layout.addStretch()
        self.tabs.addTab(page, "Telegram")

    def _build_speech(self) -> None:
        page, layout = self._tab()
        card = Card()
        form = QFormLayout()
        self.whisper_model = QComboBox()
        self.whisper_model.addItems(
            ["tiny", "base", "small", "medium", "large-v3", "turbo"]
        )
        self.whisper_device = QComboBox()
        self.whisper_device.addItems(["cpu", "cuda", "auto"])
        self.compute_type = QComboBox()
        self.compute_type.addItems(["int8", "float16", "int8_float16", "float32"])
        self.language = QComboBox()
        self.language.addItem("Автоопределение", "")
        self.language.addItem("Русский", "ru")
        self.language.addItem("English", "en")
        form.addRow("Модель", self.whisper_model)
        form.addRow("Устройство", self.whisper_device)
        form.addRow("Точность", self.compute_type)
        form.addRow("Язык", self.language)
        card.body.addLayout(form)
        self.speech_progress = QProgressBar()
        self.speech_progress.setRange(0, 100)
        self.speech_progress.setValue(0)
        self.speech_status = QLabel("Модель не загружена")
        self.speech_status.setProperty("role", "muted")
        controls = QHBoxLayout()
        controls.addWidget(
            self.button("Загрузить", "download", self.load_speech, kind="secondary")
        )
        controls.addWidget(
            self.button("Выгрузить", "delete", self.unload_speech, kind="secondary")
        )
        controls.addWidget(
            self.button("Тест аудио", "assistant", self.test_speech, kind="secondary")
        )
        controls.addStretch()
        card.body.addWidget(self.speech_progress)
        card.body.addWidget(self.speech_status)
        card.body.addLayout(controls)
        layout.addWidget(card)
        layout.addStretch()
        self.tabs.addTab(page, "Whisper")

    def _build_diagnostics(self) -> None:
        page, layout = self._tab()
        card = Card()
        title = QLabel("Расширенная диагностика")
        title.setObjectName("sectionTitle")
        description = QLabel(
            "Технические данные и сырой JSON доступны только здесь. Пользовательские экраны используют понятные статусы."
        )
        description.setProperty("role", "muted")
        description.setWordWrap(True)
        self.diagnostic_summary = QLabel("—")
        self.diagnostic_summary.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        card.body.addWidget(title)
        card.body.addWidget(description)
        card.body.addWidget(self.diagnostic_summary)
        card.body.addWidget(
            self.button(
                "Показать полный JSON",
                "logs",
                self.show_raw_diagnostics,
                kind="secondary",
            ),
            alignment=Qt.AlignmentFlag.AlignLeft,
        )
        layout.addWidget(card)
        layout.addStretch()
        self.tabs.addTab(page, "Диагностика")
        self.raw_diagnostics: dict[str, Any] = {}

    def refresh(self) -> None:
        self.core_status.setText(
            "Core работает" if self.controller.running() else "Core остановлен"
        )
        if not self.controller.running():
            return
        self.work(lambda: self.client.request("GET", "/settings"), self.render)
        self.work(lambda: self.client.request("GET", "/health"), self.render_diagnostics)

    def render(self, value: dict[str, Any]) -> None:
        self.theme_mode.setCurrentIndex(
            max(0, self.theme_mode.findData(self.theme.mode))
        )
        self.autostart.setChecked(bool(value.get("autostart_enabled")))
        self.llm_url.setText(value.get("llm_base_url", ""))
        self.set_selected_model(value.get("llm_model"))
        self.llm_warmup.setChecked(bool(value.get("llm_warmup_on_start", True)))
        self.llm_reasoning.setCurrentIndex(
            max(0, self.llm_reasoning.findData(value.get("llm_reasoning_effort")))
        )
        self.set_selected_embedding(value.get("embedding_model"))
        self.embedding_auto_index.setChecked(bool(value.get("embedding_auto_index", True)))
        self.embedding_batch.setValue(int(value.get("embedding_batch_size", 8)))
        self.rag_top_k.setValue(int(value.get("rag_top_k", 8)))
        self.rag_context.setValue(int(value.get("rag_context_chars", 8000)))
        self.chunk_size.setValue(int(value.get("document_chunk_chars", 1600)))
        self.chunk_overlap.setValue(int(value.get("document_chunk_overlap", 240)))
        self.auto_save_mode.setCurrentIndex(
            max(0, self.auto_save_mode.findData(value.get("memory_auto_save_mode", "balanced")))
        )
        self.consolidation.setChecked(bool(value.get("memory_consolidation_enabled", True)))
        self.allowed_ids.setText(
            ", ".join(str(item) for item in value.get("telegram_allowed_user_ids", []))
        )
        self.telegram_show_transcript.setChecked(bool(value.get("telegram_show_transcript")))
        self.telegram_enabled.setChecked(bool(value.get("telegram_enabled")))
        self.telegram_proxy_mode.setCurrentIndex(
            max(0, self.telegram_proxy_mode.findData(value.get("telegram_proxy_mode", "direct")))
        )
        self.telegram_proxy_host.setText(value.get("telegram_proxy_host") or "")
        if value.get("telegram_proxy_port"):
            self.telegram_proxy_port.setValue(int(value["telegram_proxy_port"]))
        self.telegram_proxy_username.setPlaceholderText(
            "Настроен" if value.get("telegram_proxy_username_configured") else "Не настроен"
        )
        self.telegram_proxy_password.setPlaceholderText(
            "Настроен" if value.get("telegram_proxy_password_configured") else "Не настроен"
        )
        self.telegram_token.setPlaceholderText(
            "Настроен" if value.get("telegram_token_configured") else "Не настроен"
        )
        self.whisper_model.setCurrentText(value.get("whisper_model", "small"))
        self.whisper_device.setCurrentText(value.get("whisper_device", "cpu"))
        self.compute_type.setCurrentText(value.get("whisper_compute_type", "int8"))
        self.language.setCurrentIndex(
            max(0, self.language.findData(value.get("whisper_language") or ""))
        )

    def selected_model_id(self) -> str | None:
        text = self.models.currentText().strip()
        index = self.models.currentIndex()
        if index >= 0 and text == self.models.itemText(index).strip():
            data = self.models.itemData(index)
            return str(data).strip() if data is not None else None
        return text or None

    def set_selected_model(self, model_id: Any) -> None:
        value = str(model_id or "").strip()
        index = self.models.findData(value)
        if value and index < 0:
            self.models.addItem(f"{value} · недоступна", value)
            index = self.models.count() - 1
        self.models.setCurrentIndex(index if index >= 0 else 0)
        if not value and self.models.isEditable():
            self.models.setEditText("")

    def selected_embedding_id(self) -> str | None:
        text = self.embedding_models.currentText().strip()
        index = self.embedding_models.currentIndex()
        if index >= 0 and text == self.embedding_models.itemText(index).strip():
            data = self.embedding_models.itemData(index)
            return str(data).strip() if data is not None else None
        return text or None

    def set_selected_embedding(self, model_id: Any) -> None:
        value = str(model_id or "").strip()
        index = self.embedding_models.findData(value)
        if value and index < 0:
            self.embedding_models.addItem(f"{value} · недоступна", value)
            index = self.embedding_models.count() - 1
        self.embedding_models.setCurrentIndex(index if index >= 0 else 0)
        if not value and self.embedding_models.isEditable():
            self.embedding_models.setEditText("")

    def save_general(self) -> None:
        self.theme.set_mode(str(self.theme_mode.currentData()))
        self.work(
            lambda: self.client.request(
                "PATCH",
                "/settings",
                json={"autostart_enabled": self.autostart.isChecked()},
            ),
            lambda _result: QMessageBox.information(
                self, "Настройки", "Общие настройки сохранены."
            ),
        )

    def save_ai(self) -> None:
        payload = {
            "llm_base_url": self.llm_url.text().strip(),
            "llm_model": self.selected_model_id(),
            "llm_warmup_on_start": self.llm_warmup.isChecked(),
            "llm_reasoning_effort": self.llm_reasoning.currentData(),
            "embedding_model": self.selected_embedding_id(),
            "embedding_auto_index": self.embedding_auto_index.isChecked(),
            "embedding_batch_size": self.embedding_batch.value(),
            "rag_top_k": self.rag_top_k.value(),
            "rag_context_chars": self.rag_context.value(),
            "document_chunk_chars": self.chunk_size.value(),
            "document_chunk_overlap": self.chunk_overlap.value(),
            "memory_auto_save_mode": self.auto_save_mode.currentData(),
            "memory_consolidation_enabled": self.consolidation.isChecked(),
        }
        self.model_status.setText("Сохранение настроек Runtime…")
        self.work(
            lambda: self.client.request("PATCH", "/settings", json=payload),
            lambda result: (
                self.llm_url.setText(str(result.get("llm_base_url") or "")),
                self.set_selected_model(result.get("llm_model")),
                self.set_selected_embedding(result.get("embedding_model")),
                self.model_status.setText(
                    "Настройки сохранены и уже применяются Core без перезапуска."
                ),
            ),
            lambda message: self.model_status.setText(f"Ошибка сохранения: {message}"),
        )

    def save_telegram(self) -> None:
        try:
            ids = [
                int(value.strip())
                for value in self.allowed_ids.text().split(",")
                if value.strip()
            ]
        except ValueError:
            self.show_error("Telegram User ID должен состоять из цифр.")
            return
        payload: dict[str, Any] = {
            "telegram_allowed_user_ids": ids,
            "telegram_enabled": self.telegram_enabled.isChecked(),
            "telegram_show_transcript": self.telegram_show_transcript.isChecked(),
            "telegram_proxy_mode": self.telegram_proxy_mode.currentData(),
            "telegram_proxy_host": self.telegram_proxy_host.text().strip() or None,
            "telegram_proxy_port": (
                self.telegram_proxy_port.value()
                if self.telegram_proxy_mode.currentData() != "direct"
                else None
            ),
        }
        if self.telegram_token.text():
            payload["telegram_token"] = self.telegram_token.text()
        if self.telegram_proxy_username.text():
            payload["telegram_proxy_username"] = self.telegram_proxy_username.text()
        if self.telegram_proxy_password.text():
            payload["telegram_proxy_password"] = self.telegram_proxy_password.text()
        self.work(
            lambda: self.client.request("PATCH", "/settings", json=payload),
            lambda _result: (
                self.telegram_token.clear(),
                self.telegram_proxy_username.clear(),
                self.telegram_proxy_password.clear(),
                QMessageBox.information(
                    self, "Настройки", "Настройки Telegram сохранены."
                ),
            ),
        )

    def load_models(self) -> None:
        self.model_status.setText("Подключение к LM Studio Runtime…")

        def render_models(rows: list[dict[str, Any]]) -> None:
            selected = self.selected_model_id()
            selected_embedding = self.selected_embedding_id()
            self.models.clear()
            self.models.addItem("Автоматический выбор", None)
            self.embedding_models.clear()
            self.embedding_models.addItem("Отключена", None)
            language_models = [
                row for row in rows if row.get("type", "llm") in {"llm", "vlm"}
            ]
            embeddings = [row for row in rows if row.get("type") == "embedding"]
            status_labels = {
                "available": "доступна",
                "loaded": "загружена",
                "loading": "загружается",
                "unavailable": "недоступна",
            }
            for row in language_models:
                key = str(row.get("key") or row.get("id") or row.get("display_name"))
                status = status_labels.get(str(row.get("status")), "доступна")
                self.models.addItem(
                    f"{row.get('display_name') or key} · {status}", key
                )
            for row in embeddings:
                key = str(row.get("key") or row.get("id") or row.get("display_name"))
                status = status_labels.get(str(row.get("status")), "доступна")
                self.embedding_models.addItem(
                    f"{row.get('display_name') or key} · {status}", key
                )
            self.set_selected_model(selected)
            self.set_selected_embedding(selected_embedding)
            loaded = sum(row.get("status") == "loaded" for row in language_models)
            self.model_status.setText(
                f"Runtime доступен: LLM — {len(language_models)} "
                f"(загружено {loaded}), embedding — {len(embeddings)}."
            )

        address = self.llm_url.text().strip()
        self.work(
            lambda: self.client.request(
                "GET", "/models", params={"base_url": address}, timeout=30
            ),
            render_models,
            lambda message: self.model_status.setText(f"Runtime недоступен: {message}"),
        )

    def test_llm_connection(self) -> None:
        address = self.llm_url.text().strip()
        self.model_status.setText("Проверка подключения к Runtime…")
        self.work(
            lambda: self.client.request(
                "GET", "/llm/connection", params={"base_url": address}, timeout=30
            ),
            lambda result: self.model_status.setText(
                f"Подключение установлено: LLM — {result.get('language_models', 0)}, "
                f"загружено — {result.get('loaded_language_models', 0)}, "
                f"embedding — {result.get('embedding_models', 0)}."
            ),
            lambda message: (self.model_status.setText(message),
                             self.retry_check(message, self.test_llm_connection)),
        )

    def test_embedding_connection(self, *, retry=False) -> None:
        self.model_status.setText("Проверка embedding-модели…")
        payload = {
            "llm_base_url": self.llm_url.text().strip(),
            "embedding_model": self.selected_embedding_id(),
        }

        def check() -> dict[str, Any]:
            if not retry:
                self.client.request("PATCH", "/settings", json=payload)
            return self.client.request("GET", "/embeddings/connection", timeout=120)

        self.work(
            check,
            lambda result: self.model_status.setText(
                f"Embedding-модель доступна: {result.get('model')}; "
                f"размерность {result.get('dimension')}; {result.get('elapsed_ms')} мс."
            ),
            lambda message: (self.model_status.setText(message),
                             self.retry_check(message, lambda: self.test_embedding_connection(retry=True))),
        )

    def warmup_llm(self) -> None:
        self.model_status.setText("Загрузка выбранной модели в память Runtime…")
        self.work(
            lambda: self.client.request("POST", "/llm/warmup", timeout=900),
            lambda result: (
                self.model_status.setText(
                    f"Модель {result.get('model') or 'LLM'} загружена: "
                    f"Runtime {int(result.get('runtime_load_ms') or result.get('model_load_ms') or 0)} мс."
                ),
                self.load_models(),
            ),
            lambda message: self.model_status.setText(f"Ошибка прогрева: {message}"),
        )

    def test_telegram(self, *, retry=False) -> None:
        token = self.telegram_token.text().strip()

        def operation() -> dict[str, Any]:
            if token and not retry:
                self.client.request("PATCH", "/settings", json={"telegram_token": token})
            return self.client.request("POST", "/telegram/test", timeout=30)

        self.telegram_test_status.setText("Проверка соединения…")
        self.work(
            operation,
            lambda result: self.telegram_test_status.setText(
                f"Соединение установлено: @{result.get('username') or 'бот'}"
            ),
            lambda message: (self.telegram_test_status.setText(message),
                             self.retry_check(message, lambda: self.test_telegram(retry=True))),
        )

    def speech_payload(self) -> dict[str, Any]:
        return {
            "whisper_model": self.whisper_model.currentText(),
            "whisper_device": self.whisper_device.currentText(),
            "whisper_compute_type": self.compute_type.currentText(),
            "whisper_language": self.language.currentData() or None,
        }

    def load_speech(self) -> None:
        payload = self.speech_payload()
        self.speech_progress.setRange(0, 0)
        self.speech_status.setText(
            "Загрузка модели. Первый запуск может занять несколько минут…"
        )

        def operation() -> dict[str, Any]:
            self.client.request("PATCH", "/settings", json=payload)
            return self.client.request("POST", "/speech/load", timeout=1800)

        self.work(operation, self.speech_ready, self.speech_failed)

    def speech_ready(self, result: dict[str, Any]) -> None:
        self.speech_progress.setRange(0, 100)
        self.speech_progress.setValue(100 if result.get("loaded") else 0)
        runtime = result.get("runtime", {})
        runtime_text = (
            f"faster-whisper {runtime.get('faster_whisper') or '—'} • "
            f"PyAV {runtime.get('pyav') or '—'}"
        )
        self.speech_status.setText(
            f"Модель {result.get('model')} загружена на {result.get('device')}.\n{runtime_text}"
        )

    def speech_failed(self, message: str) -> None:
        self.speech_progress.setRange(0, 100)
        self.speech_progress.setValue(0)
        self.speech_status.setText(TIMEOUT if message == TIMEOUT else WHISPER)

    def unload_speech(self) -> None:
        self.work(
            lambda: self.client.request("POST", "/speech/unload"),
            lambda result: (
                self.speech_ready(result),
                self.speech_status.setText("Модель выгружена из памяти."),
            ),
        )

    def test_speech(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Аудиофайл", "", "Аудио (*.wav *.mp3 *.ogg *.m4a *.flac)"
        )
        if not path:
            return
        audio = Path(path)
        self.speech_progress.setRange(0, 0)
        self.work(
            lambda: self.client.request(
                "POST",
                "/speech/transcribe",
                files={"file": (audio.name, audio.read_bytes())},
                timeout=1800,
            ),
            lambda result: (
                self.speech_progress.setRange(0, 100),
                self.speech_progress.setValue(100),
                QMessageBox.information(
                    self,
                    "Распознавание",
                    f"Язык: {result['language']}\n\n{result['text']}",
                ),
            ),
            self.speech_failed,
        )

    def render_diagnostics(self, value: dict[str, Any]) -> None:
        self.raw_diagnostics = value
        system = value.get("system", {})
        llm = value.get("llm", {})
        llm_status = {
            "loaded": "загружена",
            "loading": "загружается",
            "available": "доступна, не загружена",
            "unavailable": "недоступна",
        }.get(str(llm.get("current_model_status")), "состояние неизвестно")
        self.diagnostic_summary.setText(
            f"Core {value.get('core', {}).get('version', '—')} • PID {system.get('pid', '—')}\n"
            f"{system.get('platform', '—')}\nPython {system.get('python', '—')}"
            f"\nLLM {llm.get('current_model') or 'не выбрана'}: {llm_status}"
            f"\nАудио: faster-whisper "
            f"{system.get('audio_runtime', {}).get('faster_whisper') or '—'} • PyAV "
            f"{system.get('audio_runtime', {}).get('pyav') or '—'}"
        )

    def show_raw_diagnostics(self) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle("Расширенная диагностика")
        dialog.resize(780, 600)
        layout = QVBoxLayout(dialog)
        viewer = QPlainTextEdit()
        viewer.setReadOnly(True)
        viewer.setPlainText(json.dumps(self.raw_diagnostics, ensure_ascii=False, indent=2))
        layout.addWidget(viewer)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.exec()

    def core_action(self, action: str) -> None:
        self.core_status.setText(
            {
                "start": "Запуск Core…",
                "stop": "Остановка Core…",
                "restart": "Перезапуск Core…",
            }[action]
        )
        operation = {
            "start": self.controller.start,
            "stop": self.controller.stop,
            "restart": self.controller.restart,
        }[action]
        self.work(
            lambda: (operation(), self.controller.running())[1],
            lambda running: self.core_status.setText(
                "Core работает" if running else "Core остановлен"
            ),
            lambda message: self.core_status.setText(f"Ошибка: {message}"),
        )


class UpdatesPage(BasePage):
    def __init__(self, client: ApiClient, theme: ThemeManager) -> None:
        super().__init__(
            client,
            theme,
            "Обновления",
            "Подписанные релизы, безопасная установка и автоматический откат.",
        )
        self.release: dict[str, Any] | None = None
        self.download: dict[str, Any] | None = None
        self._manual_check = False
        versions = QGridLayout()
        versions.setSpacing(12)
        self.current = MetricCard("Установленная версия", "updates")
        self.available = MetricCard("Доступная версия", "download")
        self.trust = MetricCard("Цепочка доверия", "shield")
        versions.addWidget(self.current, 0, 0)
        versions.addWidget(self.available, 0, 1)
        versions.addWidget(self.trust, 0, 2)
        self.layout.addLayout(versions)
        options = Card()
        form = QFormLayout()
        self.repository = QLineEdit()
        self.automatic = QCheckBox("Проверять обновления автоматически")
        self.update_interval = QSpinBox()
        self.update_interval.setRange(1, 168)
        self.update_interval.setSuffix(" ч")
        form.addRow("GitHub Releases", self.repository)
        form.addRow("Автопроверка", self.automatic)
        form.addRow("Интервал", self.update_interval)
        options.body.addLayout(form)
        buttons = QHBoxLayout()
        self.check_button = self.button(
            "Проверить", "refresh", lambda: self.check_updates(True), kind="secondary"
        )
        self.download_button = self.button(
            "Скачать", "download", self.start_download, kind="secondary"
        )
        self.cancel_button = self.button(
            "Отменить", "delete", self.cancel_download, kind="ghost"
        )
        self.install_button = QPushButton("Установить и перезапустить")
        self.install_button.setIcon(svg_icon("updates", "#ffffff"))
        self.install_button.clicked.connect(self.install_update)
        buttons.addWidget(self.check_button)
        buttons.addWidget(
            self.button(
                "Сохранить настройки",
                "settings",
                self.save_settings,
                kind="secondary",
            )
        )
        buttons.addWidget(self.download_button)
        buttons.addWidget(self.cancel_button)
        buttons.addStretch()
        buttons.addWidget(self.install_button)
        options.body.addLayout(buttons)
        self.status_label = QLabel("Проверка ещё не выполнялась.")
        self.status_label.setProperty("role", "muted")
        self.status_label.setWordWrap(True)
        self.progress = QProgressBar()
        options.body.addWidget(self.status_label)
        options.body.addWidget(self.progress)
        self.layout.addWidget(options)
        changelog_card = Card()
        title = QLabel("Описание релиза")
        title.setObjectName("sectionTitle")
        self.changelog = QTextBrowser()
        self.changelog.setOpenExternalLinks(False)
        self.changelog.setPlaceholderText("CHANGELOG появится после проверки обновлений.")
        changelog_card.body.addWidget(title)
        changelog_card.body.addWidget(self.changelog)
        self.layout.addWidget(changelog_card, 1)
        self.download_button.setEnabled(False)
        self.cancel_button.setEnabled(False)
        self.install_button.setEnabled(False)
        self.poll_timer = QTimer(self)
        self.poll_timer.setInterval(700)
        self.poll_timer.timeout.connect(self.poll_download)
        self.auto_timer = QTimer(self)
        self.auto_timer.timeout.connect(lambda: self.check_updates(False))

    def refresh(self) -> None:
        self.current.set_value(__version__, "Текущая сборка")
        self.work(lambda: self.client.request("GET", "/settings"), self.render_settings)
        self.work(
            lambda: self.client.request("GET", "/updates/status"), self.render_status
        )

    def render_settings(self, value: dict[str, Any]) -> None:
        self.repository.setText(value.get("update_repository") or "")
        self.automatic.setChecked(bool(value.get("automatic_update_checks", True)))
        hours = int(value.get("update_check_interval_hours", 24))
        self.update_interval.setValue(hours)
        self.auto_timer.stop()
        if self.automatic.isChecked():
            self.auto_timer.start(hours * 60 * 60 * 1000)

    def save_settings(self, notify: bool = True) -> None:
        payload = {
            "update_repository": self.repository.text().strip() or None,
            "automatic_update_checks": self.automatic.isChecked(),
            "update_check_interval_hours": self.update_interval.value(),
        }
        self.work(
            lambda: self.client.request("PATCH", "/settings", json=payload),
            lambda value: (
                self.render_settings(value),
                QMessageBox.information(self, "Обновления", "Настройки сохранены.")
                if notify
                else None,
            ),
        )

    def start_automatic_checks(self) -> None:
        def configured(value: dict[str, Any]) -> None:
            self.render_settings(value)
            if self.automatic.isChecked():
                self.check_updates(False)

        self.work(lambda: self.client.request("GET", "/settings"), configured)

    def check_updates(self, manual: bool) -> None:
        payload = {
            "update_repository": self.repository.text().strip(),
            "automatic_update_checks": self.automatic.isChecked(),
            "update_check_interval_hours": self.update_interval.value(),
        }
        if not payload["update_repository"]:
            if manual:
                self.show_error("Укажите GitHub-репозиторий обновлений.")
            return
        self._manual_check = manual
        self.check_button.setEnabled(False)
        self.status_label.setText("Проверяю GitHub Releases и подпись манифеста…")

        def operation() -> dict[str, Any]:
            self.client.request("PATCH", "/settings", json=payload)
            return self.client.request("GET", "/updates/check", timeout=45)

        self.work(operation, self.render_release, self.check_failed)

    def check_failed(self, message: str) -> None:
        self.check_button.setEnabled(True)
        self.status_label.setText(f"Проверка не выполнена: {message}")
        if self._manual_check:
            self.show_error(message)

    def render_release(self, result: dict[str, Any]) -> None:
        self.release = result
        self.check_button.setEnabled(True)
        self.current.set_value(result["current_version"], "Установлена")
        self.available.set_value(
            result["latest_version"], "Доступна" if result["available"] else "Актуальная"
        )
        self.trust.set_value("Проверено", "Ed25519 + SHA-256")
        self.changelog.setMarkdown(
            result.get("changelog") or "Описание изменений отсутствует."
        )
        self.download_button.setEnabled(bool(result["available"]))
        self.status_label.setText(
            f"Доступна версия {result['latest_version']}."
            if result["available"]
            else f"Установлена актуальная версия {result['current_version']}."
        )
        if self._manual_check and not result["available"]:
            QMessageBox.information(self, "Обновления", self.status_label.text())

    def start_download(self) -> None:
        self.download_button.setEnabled(False)
        self.cancel_button.setEnabled(True)
        self.progress.setValue(0)
        self.status_label.setText("Начинаю защищённое скачивание…")
        self.work(
            lambda: self.client.request("POST", "/updates/download", timeout=30),
            lambda _value: self.poll_timer.start(),
            self.download_failed,
        )

    def poll_download(self) -> None:
        self.work(
            lambda: self.client.request("GET", "/updates/status"),
            self.render_status,
            self.download_failed,
        )

    def render_status(self, status: dict[str, Any]) -> None:
        phase = status.get("phase", "idle")
        self.progress.setValue(int(status.get("progress_percent", 0)))
        if phase in {"checking", "downloading"}:
            received = int(status.get("bytes_received", 0)) / (1024 * 1024)
            total = int(status.get("bytes_total", 0)) / (1024 * 1024)
            self.status_label.setText(
                f"Скачивание: {received:.1f} из {total:.1f} МБ"
                if total
                else "Проверяю метаданные релиза…"
            )
        elif phase == "ready":
            self.poll_timer.stop()
            self.download = status.get("download")
            self.cancel_button.setEnabled(False)
            self.install_button.setEnabled(bool(self.download))
            self.status_label.setText(
                "Скачивание завершено. SHA-256 и подпись проверены."
            )
        elif phase in {"failed", "cancelled"}:
            self.poll_timer.stop()
            self.cancel_button.setEnabled(False)
            self.download_button.setEnabled(
                bool(self.release and self.release.get("available"))
            )
            self.status_label.setText(status.get("error") or "Скачивание отменено.")

    def download_failed(self, message: str) -> None:
        self.poll_timer.stop()
        self.cancel_button.setEnabled(False)
        self.status_label.setText(f"Ошибка скачивания: {message}")
        self.show_error(message)

    def cancel_download(self) -> None:
        self.work(
            lambda: self.client.request("POST", "/updates/cancel"), self.render_status
        )

    def install_update(self) -> None:
        if not self.download:
            return
        if not getattr(sys, "frozen", False):
            self.show_error(
                "Установка обновлений доступна в установленной Windows-версии."
            )
            return
        if (
            QMessageBox.question(
                self,
                "Установка обновления",
                "Second Mind закроется, Core будет остановлен, а данные сохранены в резервную копию. Продолжить?",
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        download_path = self.download["path"]
        self.work(
            lambda: self.client.request(
                "POST",
                "/updates/install",
                params={"path": download_path},
                timeout=120,
            ),
            self.launch_updater,
            self.download_failed,
        )

    def launch_updater(self, prepared: dict[str, Any]) -> None:
        install_dir = Path(sys.executable).resolve().parent.parent
        bundled_updater = install_dir / "second-mind-updater.exe"
        if not bundled_updater.exists():
            self.show_error("Компонент обновления не найден. Переустановите Second Mind.")
            return
        updater_copy = (
            Path(prepared["data_dir"])
            / "updates"
            / f"second-mind-updater-{prepared['version']}.exe"
        )
        updater_copy.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(bundled_updater, updater_copy)
        command = [
            str(updater_copy),
            "--installer",
            prepared["path"],
            "--metadata",
            prepared["metadata_path"],
            "--install-dir",
            str(install_dir),
            "--data-dir",
            prepared["data_dir"],
            "--api-url",
            prepared["api_url"],
            "--desktop-pid",
            str(os.getpid()),
            "--current-version",
            prepared["current_version"],
        ]
        subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            creationflags=(
                getattr(subprocess, "DETACHED_PROCESS", 0)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            ),
        )
        for widget in QApplication.topLevelWidgets():
            if isinstance(widget, MainWindow):
                widget._force_quit = True
        QApplication.quit()


class SetupWizard(QWizard):
    def __init__(self, client: ApiClient, current: dict[str, Any]) -> None:
        super().__init__()
        self.client = client
        self.setWindowTitle("Настройка Second Mind")
        self.setWindowIcon(application_icon())
        self.setMinimumSize(720, 520)
        intro = QWizardPage()
        intro.setTitle("Добро пожаловать в Second Mind")
        intro.setSubTitle(
            "Локальный ассистент хранит пользовательские данные на этом компьютере."
        )
        layout = QVBoxLayout(intro)
        layout.addWidget(QLabel(f"Хранилище:\n{current['data_dir']}"))
        self.addPage(intro)
        runtime = QWizardPage()
        runtime.setTitle("LM Studio Runtime")
        runtime.setSubTitle("Подключение выполняется только к локальному loopback API.")
        form = QFormLayout(runtime)
        self.llm_url = QLineEdit(current["llm_base_url"])
        self.model = QComboBox()
        self.model.setEditable(True)
        self.model.addItem(current.get("llm_model") or "")
        form.addRow("Локальный API", self.llm_url)
        form.addRow("Модель", self.model)
        self.addPage(runtime)
        telegram = QWizardPage()
        telegram.setTitle("Telegram")
        telegram.setSubTitle("Токен сохраняется в Windows Credential Manager.")
        form = QFormLayout(telegram)
        self.telegram_token = QLineEdit()
        self.telegram_token.setEchoMode(QLineEdit.EchoMode.Password)
        self.allowed_ids = QLineEdit()
        self.enable_telegram = QCheckBox("Включить long polling")
        form.addRow("Bot token", self.telegram_token)
        form.addRow("Разрешённые User ID", self.allowed_ids)
        form.addRow("", self.enable_telegram)
        self.addPage(telegram)
        speech = QWizardPage()
        speech.setTitle("Распознавание речи")
        form = QFormLayout(speech)
        self.whisper = QComboBox()
        self.whisper.addItems(
            ["tiny", "base", "small", "medium", "large-v3", "turbo"]
        )
        self.whisper.setCurrentText(current["whisper_model"])
        self.device = QComboBox()
        self.device.addItems(["cpu", "cuda", "auto"])
        form.addRow("Whisper", self.whisper)
        form.addRow("Устройство", self.device)
        self.addPage(speech)
        ready = QWizardPage()
        ready.setTitle("Готово")
        ready.setSubTitle(
            "Настройки можно изменить в любой момент. Core продолжает работу после закрытия окна."
        )
        layout = QVBoxLayout(ready)
        layout.addWidget(
            QLabel(
                "После завершения откроется обзор с фактическими статусами компонентов."
            )
        )
        self.addPage(ready)

    def accept(self) -> None:
        try:
            ids = [
                int(value.strip())
                for value in self.allowed_ids.text().split(",")
                if value.strip()
            ]
            payload: dict[str, Any] = {
                "llm_base_url": self.llm_url.text().strip(),
                "llm_model": self.model.currentText().strip() or None,
                "telegram_allowed_user_ids": ids,
                "telegram_enabled": self.enable_telegram.isChecked(),
                "whisper_model": self.whisper.currentText(),
                "whisper_device": self.device.currentText(),
                "setup_completed": True,
            }
            if self.telegram_token.text():
                payload["telegram_token"] = self.telegram_token.text()
            self.client.request("PATCH", "/settings", json=payload)
            if self.enable_telegram.isChecked():
                self.client.request("POST", "/telegram/start")
        except Exception as exc:
            QMessageBox.warning(self, "Настройка", str(exc))
            return
        super().accept()


NAVIGATION = (
    (
        "РАБОЧЕЕ ПРОСТРАНСТВО",
        (
            ("overview", "Обзор", "overview", False),
            ("assistant", "Ассистент", "assistant", False),
            ("inbox", "Входящие", "inbox", False),
            ("tasks", "Задачи", "tasks", False),
            ("workspace", "Цели и поручения", "projects", False),
            ("memory", "Память", "memory", False),
            ("profile", "Персонализация", "agents", False),
            ("projects", "Проекты", "projects", False),
            ("calendar", "Календарь", "calendar", False),
            ("automations","Автоматизации","automations",False),
            ("documents", "Документы", "documents", False),
        ),
    ),
    (
        "ИНТЕЛЛЕКТУАЛЬНОЕ ЯДРО",
        (
            ("models", "Модели ИИ", "models", False),
            ("agents", "Агенты", "agents", False),
            ("skills", "Skills", "skills", False),
            ("playground", "Agent Playground", "assistant", False),
            ("runs", "Мониторинг", "logs", False),
            ("tools", "MCP и инструменты", "tools", False),
        ),
    ),
    (
        "СИСТЕМА",
        (
            ("telegram", "Telegram", "telegram", False),
            ("integrations", "Интеграции", "integrations", False),
            ("storage", "Хранилище", "storage", False),
            ("logs", "Журнал событий", "logs", False),
            ("updates", "Обновления", "updates", False),
            ("settings", "Настройки", "settings", False),
        ),
    ),
)


class NavigationSidebar(QWidget):
    page_requested = Signal(str)

    def __init__(self, theme: ThemeManager) -> None:
        super().__init__()
        self.theme = theme
        self.setObjectName("sidebar")
        self.expanded_width = 252
        self.setMinimumWidth(222)
        self.setMaximumWidth(380)
        self.expanded = True
        self.buttons: dict[str, QToolButton] = {}
        self.group_labels: list[QLabel] = []
        self.button_group = QButtonGroup(self)
        self.button_group.setExclusive(True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 12, 10, 10)
        layout.setSpacing(3)
        self.brand = QHBoxLayout()
        self.brand.setSpacing(8)
        logo = QLabel()
        logo.setPixmap(application_icon().pixmap(QSize(36, 36), self.devicePixelRatioF()))
        logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.brand_text = QWidget()
        names = QVBoxLayout(self.brand_text)
        names.setContentsMargins(0, 0, 0, 0)
        names.setSpacing(0)
        name = QLabel("Second Mind")
        name.setObjectName("brandName")
        version = QLabel(f"v{__version__}")
        version.setObjectName("brandVersion")
        names.addWidget(name)
        names.addWidget(version)
        self.collapse = QToolButton()
        self.collapse.setProperty("kind", "ghost")
        self.collapse.setObjectName("navToggle")
        self.collapse.setFixedSize(32, 32)
        self.collapse.clicked.connect(self.toggle)
        self.brand.addWidget(logo)
        self.brand.addWidget(self.brand_text, 1)
        self.brand.addWidget(self.collapse, 0, Qt.AlignmentFlag.AlignCenter)
        layout.addLayout(self.brand)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        links = QWidget()
        navigation = QVBoxLayout(links)
        navigation.setContentsMargins(0, 0, 0, 0)
        navigation.setSpacing(3)
        self.scroll.setWidget(links)
        layout.addWidget(self.scroll, 1)
        for group_name, entries in NAVIGATION:
            label = QLabel(group_name)
            label.setObjectName("eyebrow")
            label.setContentsMargins(9, 11, 0, 4)
            self.group_labels.append(label)
            navigation.addWidget(label)
            for key, title, _icon, planned in entries:
                button = QToolButton()
                button.setObjectName("navButton")
                button.setCheckable(True)
                button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
                button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
                button.setIconSize(QSize(19, 19))
                button.setText(title + ("  ·  скоро" if planned else ""))
                button.setToolTip(title)
                button.clicked.connect(
                    lambda _checked=False, value=key: self.page_requested.emit(value)
                )
                self.buttons[key] = button
                self.button_group.addButton(button)
                navigation.addWidget(button)
        navigation.addStretch()
        status = QFrame()
        status.setObjectName("subtleCard")
        status_layout = QHBoxLayout(status)
        status_layout.setContentsMargins(10, 8, 10, 8)
        self.core_dot = QLabel("●")
        self.core_dot.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.core_dot.setStyleSheet(f"color:{theme.palette.warning};")
        self.core_text = QLabel("Core: проверка")
        self.core_text.setProperty("role", "muted")
        status_layout.addWidget(self.core_dot)
        status_layout.addWidget(self.core_text, 1)
        layout.addWidget(status)
        self.online: bool | None = None
        theme.changed.connect(self.refresh_colors)
        self.refresh_colors()

    def refresh_colors(self) -> None:
        palette = self.theme.palette
        for _, entries in NAVIGATION:
            for key, _, icon, _ in entries:
                self.buttons[key].setIcon(svg_icon(icon, palette.muted))
        self.collapse.setIcon(svg_icon("collapse" if self.expanded else "expand", palette.muted))
        self.collapse.setToolTip("Свернуть меню" if self.expanded else "Развернуть меню")
        if self.online is not None:
            self.set_core(self.online)

    def select(self, key: str) -> None:
        if key in self.buttons:
            self.buttons[key].setChecked(True)
            self.scroll.ensureWidgetVisible(self.buttons[key], 0, 4)

    def set_core(self, online: bool) -> None:
        self.online = online
        color = self.theme.palette.success if online else self.theme.palette.danger
        self.core_dot.setStyleSheet(f"color:{color};")
        self.core_text.setText("Core: работает" if online else "Core: недоступен")
        self.core_dot.setToolTip(self.core_text.text())

    def toggle(self) -> None:
        if self.expanded:
            self.expanded_width = self.width()
        self.expanded = not self.expanded
        if self.expanded:
            self.setMaximumWidth(380)
            self.setMinimumWidth(222)
        else:
            self.setFixedWidth(76)
        split = self.parentWidget()
        if isinstance(split, QSplitter):
            width = self.expanded_width if self.expanded else 76
            split.setSizes([width, max(1, split.width() - width - split.handleWidth())])
        self.brand.setDirection(
            QBoxLayout.Direction.LeftToRight if self.expanded else QBoxLayout.Direction.TopToBottom
        )
        self.brand_text.setVisible(self.expanded)
        self.core_text.setVisible(self.expanded)
        for label in self.group_labels:
            label.setVisible(self.expanded)
        for button in self.buttons.values():
            button.setToolButtonStyle(
                Qt.ToolButtonStyle.ToolButtonTextBesideIcon
                if self.expanded
                else Qt.ToolButtonStyle.ToolButtonIconOnly
            )
        self.refresh_colors()


class MainWindow(QMainWindow):
    def __init__(
        self, client: ApiClient, theme: ThemeManager, controller: ServiceController
    ) -> None:
        super().__init__()
        self.client = client
        self.theme = theme
        self.controller = controller
        self.setWindowTitle("Second Mind")
        self.setWindowIcon(application_icon())
        self.resize(1500, 920)
        self.setMinimumSize(900, 540)
        root = QWidget()
        root.setObjectName("appRoot")
        body = QHBoxLayout(root)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        self.sidebar = NavigationSidebar(theme)
        self.stack = QStackedWidget()
        self.stack.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.navigation = QSplitter()
        self.navigation.setChildrenCollapsible(False)
        self.navigation.setHandleWidth(5)
        self.navigation.addWidget(self.sidebar)
        self.navigation.addWidget(self.stack)
        self.navigation.setStretchFactor(1, 1)
        body.addWidget(self.navigation)
        self.setCentralWidget(root)
        self.dashboard = DashboardPage(client, theme)
        self.updates_page = UpdatesPage(client, theme)
        self.pages = self._create_pages()
        models_page=self.pages["models"]
        models_page.actions.addWidget(models_page.button("Vision, OCR и ресурсы","attachment",lambda:VisionSettings(models_page).exec()))
        for page in self.pages.values():
            self.stack.addWidget(page)
        self.sidebar.page_requested.connect(self.open_page)
        self.pages["workspace"].task_requested.connect(self.open_task)
        self.dashboard.health_changed.connect(self.show_health)
        self._force_quit = False
        self._create_tray()
        self.notice_timer = QTimer(self)
        self.notice_timer.timeout.connect(self.pages["automations"].poll)
        self.notice_timer.start(15000)
        self.settings = theme.settings
        self.tab_controls = {}
        for key, page in self.pages.items():
            tabs = page.findChild(QTabWidget) or page.findChild(QTabBar)
            if tabs:
                self.tab_controls[key] = tabs
                index = self.settings.value(f"ui/tabs/{key}", 0, type=int)
                if 0 <= index < tabs.count():
                    tabs.setCurrentIndex(index)
        state = self.settings.value("ui/geometry")
        if state:
            self.restoreGeometry(state)
        self.fit_screen()
        for screen in theme.app.screens():
            self.watch_screen(screen)
        theme.app.screenAdded.connect(self.watch_screen)
        theme.app.screenRemoved.connect(self.fit_screen)
        theme.app.aboutToQuit.connect(self.save_state)
        width = max(222, min(380, self.settings.value("ui/sidebar", 252, type=int)))
        if self.settings.value("ui/collapsed", False, type=bool):
            self.sidebar.toggle()
            self.sidebar.expanded_width = width
            width = 76
        self.navigation.setSizes([width, max(1, self.width() - width - self.navigation.handleWidth())])
        state = self.settings.value("ui/workspaceSplit")
        if state:
            self.pages["workspace"].split.restoreState(state)
        page = self.settings.value("ui/page", "overview")
        self.open_page(page if page in self.pages else "overview")
        QTimer.singleShot(2500, self.updates_page, self.updates_page.start_automatic_checks)

    def save_state(self):
        store = self.settings
        store.setValue("ui/geometry", self.saveGeometry())
        store.setValue("ui/page", self.current_page)
        store.setValue("ui/collapsed", not self.sidebar.expanded)
        store.setValue("ui/sidebar", self.sidebar.width() if self.sidebar.expanded else self.sidebar.expanded_width)
        store.setValue("ui/workspaceSplit", self.pages["workspace"].split.saveState())
        for key, tabs in self.tab_controls.items():
            store.setValue(f"ui/tabs/{key}", tabs.currentIndex())
        store.sync()

    def watch_screen(self, screen):
        screen.availableGeometryChanged.connect(self.fit_screen)
        screen.geometryChanged.connect(self.fit_screen)

    def showEvent(self, event):
        super().showEvent(event)
        QTimer.singleShot(0, self, self.fit_screen)

    def fit_screen(self):
        if self.isMaximized() or self.isFullScreen() or self.isMinimized():
            return
        frame = self.frameGeometry()
        screen = QGuiApplication.screenAt(frame.center()) or QGuiApplication.primaryScreen()
        if not screen:
            return
        area = screen.availableGeometry()
        width = max(1, area.width() - max(0, frame.width() - self.width()))
        height = max(1, area.height() - max(0, frame.height() - self.height()))
        self.setMinimumSize(min(900, width), min(540, height))
        self.resize(min(width, self.width()), min(height, self.height()))
        frame = self.frameGeometry()
        self.move(max(area.left(), min(frame.left(), area.right() - frame.width() + 1)),
                  max(area.top(), min(frame.top(), area.bottom() - frame.height() + 1)))

    def _create_pages(self) -> dict[str, BasePage]:
        from .automation_ui import AutomationPage
        from .profile_ui import ProfilePage
        from .workspace_ui import WorkspacePage
        theme, client = self.theme, self.client
        return {
            "overview": self.dashboard,
            "assistant": ChatPage(client, theme),
            "inbox": InboxPage(client, theme),
            "tasks": TasksPage(client, theme),
            "memory": MemoryPage(client, theme),
            "profile": ProfilePage(client, theme),
            "workspace": WorkspacePage(client, theme),
            "projects": ProjectsPage(client, theme),
            "calendar": CalendarPage(client, theme),
            "automations": AutomationPage(client,theme),
            "documents": DocumentsPage(client, theme),
            "models": ReadOnlyPage(
                client,
                theme,
                "Модели ИИ",
                "Реальный список моделей из LM Studio Runtime.",
                "/models",
                [
                    ("display_name", "Модель", None),
                    ("type", "Тип", None),
                    ("params_string", "Параметры", None),
                    (
                        "loaded_instances",
                        "Состояние",
                        lambda value: "Загружена" if value else "Доступна",
                    ),
                ],
                "models",
                "Модели не найдены",
                "Запустите LM Studio Runtime и загрузите совместимую модель.",
            ),
            "agents": AgentsPage(client, theme),
            "skills": SkillsPage(client, theme),
            "playground": PlaygroundPage(client, theme),
            "runs": ReadOnlyPage(
                client,
                theme,
                "Мониторинг",
                "Фактические запуски, выбранные агенты, этапы, время и обращения к модели.",
                "/agent-runs",
                [
                    ("started_at", "Запуск", local_datetime),
                    ("agent_id", "Агент", None),
                    ("stage", "Этап", None),
                    ("status", "Статус", human_status),
                    ("llm_calls", "LLM", lambda value: str(value or 0)),
                    ("tool_calls", "Инструменты", lambda value: str(value or 0)),
                    ("duration_ms", "Время", lambda value: f"{value or 0} мс"),
                ],
                "logs",
                "Запусков пока нет",
                "Запросы из Desktop, Telegram и Playground появятся здесь.",
            ),
            "tools": ToolsPage(client, theme),
            "telegram": TelegramPage(client, theme),
            "integrations": IntegrationsPage(client, theme),
            "storage": StoragePage(client, theme),
            "logs": ReadOnlyPage(
                client,
                theme,
                "Журнал событий",
                "Действия Core, длительность и ошибки в человекочитаемом виде.",
                "/logs",
                [
                    ("created_at", "Время", local_datetime),
                    ("agent", "Компонент", None),
                    ("action", "Действие", lambda value: str(value).replace("_", " ")),
                    ("details", "Маршрут и модель", execution_route),
                    ("details", "Инструменты", execution_tools),
                    ("status", "Статус", human_status),
                    (
                        "duration_ms",
                        "Длительность",
                        lambda value: f"{value} мс" if value is not None else "—",
                    ),
                ],
                "logs",
                "Событий пока нет",
                "Действия Core появятся здесь автоматически.",
            ),
            "updates": self.updates_page,
            "settings": SettingsPage(client, theme, self.controller),
        }

    def _create_tray(self) -> None:
        self.tray = QSystemTrayIcon(application_icon(), self)
        self.tray.setToolTip("Second Mind")
        menu = QMenu(self)
        menu.addAction("Открыть Second Mind", self.show_normal)
        menu.addSeparator()
        menu.addAction("Новый диалог", lambda: self.quick_action("assistant"))
        menu.addAction("Быстро добавить задачу", lambda: self.quick_action("tasks"))
        menu.addAction("Быстро добавить заметку", lambda: self.quick_action("memory"))
        menu.addSeparator()
        self.core_status = menu.addAction("Core · проверка", lambda: self.quick_action("overview"))
        self.telegram_status = menu.addAction("Telegram · проверка", lambda: self.quick_action("telegram"))
        menu.aboutToShow.connect(self.dashboard.refresh)
        menu.addAction("Приостановить фоновую активность", self.pause_background)
        menu.addAction("Настройки", lambda: self.quick_action("settings"))
        menu.addSeparator()
        menu.addAction("Выход", self.quit_gui)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(
            lambda reason: self.show_normal()
            if reason == QSystemTrayIcon.ActivationReason.DoubleClick
            else None
        )
        self.tray.show()

    def show_health(self, health):
        online = bool(health.get("online"))
        self.sidebar.set_core(online)
        self.core_status.setText("Core · " + ("работает" if online else "недоступен"))
        tg = health.get("telegram")
        status = "нет данных"
        if tg:
            status = "работает" if tg.get("running") else "остановлен" if tg.get("configured") else "не настроен"
        self.telegram_status.setText("Telegram · " + status)

    def pause_background(self):
        workspace = self.pages["workspace"]

        def stopped(_state):
            self.tray.showMessage("Second Mind", "Фон остановлен. Возобновить можно на вкладке «Фон».")
            if workspace.isVisible():
                workspace.refresh()

        workspace.send("stop_background_activity", callback=stopped)

    def quick_action(self, key):
        self.show_normal()
        self.open_page(key)
        page = self.pages[key]
        if key == "assistant":
            page.new_conversation()
        elif key == "tasks":
            page.create_record()
        elif key == "memory":
            page.tabs.setCurrentIndex(1)
            page.create_record(note=True)

    def open_task(self, key, title):
        page = self.pages["tasks"]
        page.search.clear()
        page.status_filter.setCurrentIndex(0)
        page.target_id = key
        page.target_title = title
        self.open_page("tasks")

    def open_page(self, key: str) -> None:
        page = self.pages.get(key)
        if page:
            self.current_page = key
            self.sidebar.select(key)
            self.stack.setCurrentWidget(page)
            page.refresh()

    def show_normal(self) -> None:
        if self.isMinimized():
            self.showNormal()
        else:
            self.show()
        self.raise_()
        self.activateWindow()

    def quit_gui(self) -> None:
        self._force_quit = True
        QApplication.quit()

    def closeEvent(self, event: Any) -> None:
        self.save_state()
        if self._force_quit:
            event.accept()
        else:
            event.ignore()
            self.hide()
            self.tray.showMessage(
                "Second Mind",
                "Интерфейс свёрнут. Фоновый Core продолжает работу.",
            )


def main() -> None:
    if sys.platform == "win32":
        with suppress(OSError):
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(  # type: ignore[attr-defined]
                APP_USER_MODEL_ID
            )
    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QApplication(sys.argv)
    app.setApplicationName("Second Mind")
    app.setApplicationDisplayName("Second Mind")
    app.setOrganizationName("SecondMind")
    app.setFont(QFont("Segoe UI", 10))
    app.setWindowIcon(application_icon())
    app.setQuitOnLastWindowClosed(False)
    theme = ThemeManager(app)
    if "--theme" in sys.argv:
        index = sys.argv.index("--theme")
        if index + 1 < len(sys.argv):
            theme.mode = sys.argv[index + 1]
    theme.apply()
    try:
        config = ConfigManager().load()
        controller = ServiceController(config.api_url)
        controller.start()
        client = ApiClient(config.api_url)
        settings = client.request("GET", "/settings")
    except Exception as exc:
        DiagnosticsDialog(None, None, error="Core недоступен. Можно собрать ограниченный отчёт Desktop.").exec()
        raise SystemExit(1) from exc
    if not settings["setup_completed"]:
        wizard = SetupWizard(client, settings)
        if wizard.exec() != QDialog.DialogCode.Accepted:
            raise SystemExit(0)
    window = MainWindow(client, theme, controller)
    window.show()
    if "--page" in sys.argv:
        index = sys.argv.index("--page")
        if index + 1 < len(sys.argv):
            window.open_page(sys.argv[index + 1])
    if "--post-update" in sys.argv:
        index = sys.argv.index("--post-update")
        version = sys.argv[index + 1] if index + 1 < len(sys.argv) else "новая"
        QTimer.singleShot(
            500,
            lambda: QMessageBox.information(
                window,
                "Second Mind обновлён",
                f"Версия {version} установлена. Core перезапущен, данные сохранены.",
            ),
        )
    elif "--update-rolled-back" in sys.argv:
        QTimer.singleShot(
            500,
            lambda: QMessageBox.warning(
                window,
                "Обновление отменено",
                "Новая версия не прошла проверку запуска. Восстановлены предыдущая версия и резервная копия базы данных.",
            ),
        )
    elif "--update-failed" in sys.argv:
        QTimer.singleShot(
            500,
            lambda: QMessageBox.warning(
                window,
                "Обновление не установлено",
                "Установка завершилась ошибкой. Состояние и журнал сохранены в каталоге updates.",
            ),
        )
    raise SystemExit(app.exec())


if __name__ == "__main__":
    main()
