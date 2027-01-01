"""Personalization Center, shared theme and asynchronous Core client."""

import json
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .desktop import BasePage, MemoryPage, TablePosition, local_datetime
from .personalization import CATEGORIES, KINDS, STATES
from .ui_theme import Card, MetricCard

OUTCOMES = {
    "success": "Успех",
    "tool_error": "Действие не выполнено",
    "model_error": "Ошибка модели",
    "failed": "Ошибка",
    "timeout": "Тайм-аут",
    "limited": "Лимит",
    "cancelled": "Отмена",
}
CHANNELS = {"desktop": "Компьютер", "telegram": "Telegram"}


def populate(table, rows, records=None):
    position = TablePosition(table)
    table.clearSelection()
    table.setRowCount(len(rows))
    table.setCurrentCell(-1, -1)
    for i, values in enumerate(rows):
        for j, value in enumerate(values):
            cell = QTableWidgetItem(str(value))
            cell.setToolTip(str(value))
            if records and j == 0:
                cell.setData(Qt.ItemDataRole.UserRole, records[i])
            table.setItem(i, j, cell)
    position.restore()


class ProfilePage(BasePage):
    def __init__(self, client, theme):
        super().__init__(
            client,
            theme,
            "Персонализация",
            "Профиль хранится на этом компьютере. Гипотезы ждут вашего подтверждения.",
        )
        self.data = {}
        self.visible = []
        self.actions.addWidget(self.button("Обновить", "refresh", self.refresh))
        self.actions.addWidget(self.button("Экспорт", "download", self.export))
        self.actions.addWidget(self.button("Сброс", "delete", self.reset, kind="danger"))
        metrics = QHBoxLayout()
        self.metrics = [
            MetricCard(*x)
            for x in (("Профиль", "agents"), ("На проверке", "memory"), ("Опыт", "logs"))
        ]
        for metric in self.metrics:
            metrics.addWidget(metric)
        self.layout.addLayout(metrics)
        card = Card(padding=12)
        controls = QHBoxLayout()
        self.learning = QCheckBox("Автоматическое обучение")
        self.learning.setToolTip("Изучать прямые сообщения и собирать статистику выполнения задач")
        controls.addWidget(self.learning)
        controls.addStretch()
        controls.addWidget(QLabel("Владелец в Telegram"))
        self.link = QComboBox()
        self.link.setMinimumWidth(166)
        controls.addWidget(self.link)
        controls.addWidget(self.button("Применить", "edit", self.apply))
        card.body.addLayout(controls)
        self.layout.addWidget(card)
        tabs = QTabWidget()
        self.layout.addWidget(tabs, 1)

        def panel(title, headers):
            page = QWidget()
            layout = QVBoxLayout(page)
            bar = QHBoxLayout()
            layout.addLayout(bar)
            table = MemoryPage._table(headers)
            layout.addWidget(table, 1)
            tabs.addTab(page, title)
            return bar, table

        bar, self.entries = panel(
            "Профиль", ["Раздел", "Тип", "Содержание", "Состояние", "Источник", "Обновлено"]
        )
        header = self.entries.horizontalHeader()
        for i in (0, 1, 3, 4, 5):
            header.setSectionResizeMode(i, QHeaderView.ResizeMode.ResizeToContents)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Поиск по профилю")
        bar.addWidget(self.search, 1)
        self.filter = QComboBox()
        self.filter.setMinimumWidth(185)
        self.filter.addItem("Все записи", "")
        for key, label in {**KINDS, **STATES, "similar": "Похожие"}.items():
            self.filter.addItem(label, key)
        bar.addWidget(self.filter)
        self.filter.currentIndexChanged.connect(self.render_entries)
        self.search.textChanged.connect(self.render_entries)
        bar.addWidget(self.button("Добавить", "plus", lambda: self.edit(True)))
        bar.addWidget(self.button("Проверить", "edit", self.edit))
        bar.addWidget(self.button("Удалить", "delete", self.remove, kind="danger"))
        self.entries.doubleClicked.connect(lambda *_: self.edit())
        bar, self.changes = panel(
            "История обучения", ["Дата", "Содержание", "Состояние", "Источник", "Сообщение"]
        )
        bar.addWidget(QLabel("Последние 500 изменений. Полный текст доступен при наведении."))
        bar, self.experience = panel(
            "Ответы и действия",
            ["Дата", "Задача", "Агент", "Инструменты", "Результат", "мс", "LLM", "Оценка"],
        )
        bar.addWidget(QLabel("Оцените выбранный запуск"))
        bar.addStretch()
        bar.addWidget(self.button("Помогло", "assistant", lambda: self.rate(1)))
        bar.addWidget(self.button("Не помогло", "assistant", lambda: self.rate(-1)))
        self.ready = False

    def refresh(self):
        self.work(lambda: self.client.request("GET", "/profile"), self.render)

    def send(self, path, body=None, method="PUT"):
        self.work(
            lambda: self.client.request(method, "/profile/" + path, json=body),
            lambda _: self.refresh(),
        )

    def render(self, data):
        self.data = data
        self.ready = True
        self.learning.setChecked(bool(data["settings"]["learning"]))
        self.link.clear()
        self.link.addItem("Не привязан", None)
        for key in data["telegram_ids"]:
            self.link.addItem(key, key)
        self.link.setCurrentIndex(max(0, self.link.findData(data["settings"]["telegram_id"])))
        rows = data["entries"]
        count = sum(r["status"] == "confirmed" for r in rows)
        pending = sum(r["status"] in ("proposed", "conflict") for r in rows)
        self.metrics[0].set_value(str(count), f"Подтверждено из {len(rows)}")
        self.metrics[1].set_value(
            str(pending), f"Конфликтов · {sum(r['status'] == 'conflict' for r in rows)}"
        )
        stats = data["stats"]
        self.metrics[2].set_value(
            str(stats["total"]), f"Успешно · {stats['successful']}     Оценено · {stats['rated']}"
        )
        self.render_entries()
        populate(
            self.changes,
            [
                [
                    local_datetime(r["changed_at"]),
                    r["value"],
                    STATES[r["status"]],
                    CHANNELS.get(r["source"], r["source"]),
                    r["message_id"] or "—",
                ]
                for r in data["history"]
            ],
        )
        populate(
            self.experience,
            [
                [
                    local_datetime(r["created_at"]),
                    r["task_type"],
                    r["agent"],
                    ", ".join(json.loads(r["tools"])) or "—",
                    OUTCOMES[r["outcome"]],
                    r["duration_ms"],
                    r["llm_calls"],
                    {None: "—", 1: "Помогло", -1: "Не помогло"}[r["rating"]],
                ]
                for r in data["experience"]
            ],
            data["experience"],
        )

    def render_entries(self):
        key = self.filter.currentData()
        self.visible = [
            r
            for r in self.data.get("entries", [])
            if (not key or key in (r["kind"], r["status"]) or key == "similar" and r.get("similar"))
            and self.search.text().casefold() in r["value"].casefold()
        ]
        populate(
            self.entries,
            [
                [
                    CATEGORIES[r["category"]],
                    KINDS[r["kind"]],
                    r["value"],
                    STATES[r["status"]],
                    CHANNELS[r["source"]],
                    local_datetime(r["updated_at"]),
                ]
                for r in self.visible
            ],
            self.visible,
        )

    def yes(self, text):
        return (
            QMessageBox.question(
                self,
                "Персонализация",
                text,
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            == QMessageBox.StandardButton.Yes
        )

    def apply(self):
        if not self.ready:
            return
        key = self.link.currentData()
        if (
            key
            and key != self.data["settings"]["telegram_id"]
            and not self.yes(
                f"Предоставить Telegram ID {key} доступ на чтение и изменение личного профиля?"
            )
        ):
            return
        self.send("settings", {"learning": self.learning.isChecked(), "telegram_id": key})

    def edit(self, create=False):
        if not create and self.entries.currentRow() < 0:
            return self.show_error("Выберите запись")
        row = {} if create else self.visible[self.entries.currentRow()]
        dialog = QDialog(self)
        dialog.setWindowTitle("Подтверждение записи")
        dialog.setMinimumWidth(530)
        form = QFormLayout(dialog)

        def combo(title, items, key):
            widget = QComboBox()
            for code, label in items.items():
                widget.addItem(label, code)
            widget.setCurrentIndex(max(0, widget.findData(row.get(key))))
            form.addRow(title, widget)
            return widget

        group = combo("Раздел", CATEGORIES, "category")
        kind = combo("Тип", KINDS, "kind")
        field = QPlainTextEdit(row.get("value", ""))
        form.addRow("Содержание", field)

        def note(text):
            label = QLabel()
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setText(text)
            label.setWordWrap(True)
            label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            form.addRow(label)

        if row:
            note(
                f"{CHANNELS[row['source']]} · {local_datetime(row['created_at'])}\nДиалог  {row.get('conversation_id') or '—'}\nСообщение  {row['message_id'] or '—'}"
            )
            if row.get("message_id"):

                def display_source(message):
                    if dialog.isVisible():
                        source.setPlainText(message["content"])
                        source.show()

                def load_source():
                    self.work(
                        lambda: self.client.request("GET", f"/profile/entries/{row['id']}/source"),
                        display_source,
                    )

                source = QPlainTextEdit(dialog)
                source.setReadOnly(True)
                source.setMaximumHeight(96)
                form.addRow(self.button("Показать исходное сообщение", "assistant", load_source))
                form.addRow(source)
                source.hide()
            if row.get("expires_at"):
                note("До " + local_datetime(row["expires_at"]))
            if row.get("similar"):
                note(
                    "Возможный дубль · "
                    + row["similar"]
                    + "\nПроверьте обе записи перед объединением вручную."
                )
            for other in self.data["entries"]:
                if (
                    row["slot"]
                    and other["slot"] == row["slot"]
                    and other["id"] != row["id"]
                    and other["status"] in ("confirmed", "conflict")
                ):
                    note("Будет заменено · " + other["value"])
        note("Подтверждение делает запись доступной модели. Временная запись действует 24 часа.")
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Подтвердить")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Отмена")
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec():
            from .personalization import classify

            new_slot = (classify(field.toPlainText().strip()) or (None, None, ""))[2]
            if new_slot and new_slot != row.get("slot"):
                conflicts = [
                    r["value"]
                    for r in self.data.get("entries", [])
                    if r["slot"] == new_slot and r["status"] in ("confirmed", "conflict")
                ]
                if conflicts and not self.yes(
                    "Заменить прежние сведения?\n" + "\n".join(conflicts)
                ):
                    return
            self.send(
                "entries",
                dict(
                    entry_id=row.get("id"),
                    value=field.toPlainText(),
                    category=group.currentData(),
                    kind=kind.currentData(),
                    confirm=True,
                ),
            )

    def remove(self):
        index = self.entries.currentRow()
        if index < 0:
            return self.show_error("Выберите запись")
        if self.yes(
            "Удалить запись с историей изменений? Переписка и старые резервные копии сохранятся."
        ):
            self.send("entries/" + self.visible[index]["id"], method="DELETE")

    def rate(self, rating):
        index = self.experience.currentRow()
        if index < 0:
            return self.show_error("Выберите запуск")
        self.send("feedback/" + self.data["experience"][index]["run_id"], {"rating": rating})

    def reset(self):
        if self.yes(
            "Удалить профиль, историю обучения и оценки, отключить обучение и связь с Telegram? Задачи, память, чаты и архивы сохранятся."
        ):
            self.send("reset", {"confirm": True}, "POST")

    def export(self):
        path, _ = QFileDialog.getSaveFileName(
            self, "Личные данные без шифрования", "profile.json", "JSON (*.json)"
        )
        if path:

            def write():
                data = self.client.request("GET", "/profile")
                Path(path).write_text(
                    json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
                )

            self.work(write, lambda _: QMessageBox.information(self, "Экспорт", "Профиль сохранён"))
