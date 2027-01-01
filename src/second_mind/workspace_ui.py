"""Personal Workspace. The client never executes steps or opens evidence links."""

import json
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QPainter, QPen
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QTabBar,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .desktop import BasePage, human_status, local_datetime, local_due
from .ui_theme import Card, StatusPill

GOALS = {
    "proposed": "Предложена",
    "active": "Активна",
    "scheduled": "Запланирована",
    "paused": "Пауза",
    "attention": "Требует внимания",
    "achieved": "Достигнута",
    "cancelled": "Отменена",
    "archived": "Архив",
}
STATES = {
    **GOALS,
    "stale": "Источник изменён",
    "completed": "Готово",
    "planned": "В плане",
    "ready": "К запуску",
    "review": "Нужна проверка",
    "running": "В работе",
    "limited": "Лимит",
    "waiting_confirmation": "Проверка владельца",
    "waiting_data": "Нет данных",
    "error": "Ошибка",
    "skipped": "Пропущен",
    "new": "Новое",
    "accepted": "Принято",
    "postponed": "Отложено",
    "dismissed": "Отклонено",
    "muted": "Скрыто",
    "expired": "Неактуально",
}
MODES = {
    "reactive": "Реактивный",
    "observer": "Наблюдатель",
    "advisor": "Советник",
    "executor": "Ограниченный исполнитель",
}
KINDS = {
    "stage": "Этап",
    "milestone": "Контрольная точка",
    "question": "Вопрос",
    "risk": "Риск",
    "constraint": "Ограничение",
}
SECTIONS = {
    "goals": "Цели",
    "projects": "Проекты",
    "assignments": "Поручения",
    "initiatives": "Инициативы",
    "research": "Исследования",
    "decisions": "Решения",
    "reflection": "Память",
    "milestones": "Контрольные точки",
}
TABS = {**dict(list(SECTIONS.items())[:6]), "summaries": "Сводки", "background": "Фон"}
LINKS = {
    "task": "Задачи",
    "dependency": "Зависимости",
    "entity": "Сущности",
    "memory": "Знания",
    "document": "Документы",
    "automation": "Автоматизации",
}
CHECK = Qt.CheckState.Checked


class Form(QDialog):
    def __init__(self, parent, title, data):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(685, 675)
        self.data = data
        self.readers = {}
        layout = QVBoxLayout(self)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        self.form = QFormLayout(body)
        self.form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        scroll.setWidget(body)
        layout.addWidget(scroll)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def field(self, key, label, options=None, *, many=False, limits=None, default="", hint=""):
        value = self.data.get(key, default)
        if many:
            widget = QListWidget()
            widget.setMaximumHeight(116)
            for ref, name in options.items():
                item = QListWidgetItem(name)
                item.setData(Qt.ItemDataRole.UserRole, ref)
                item.setCheckState(CHECK if ref in value else Qt.CheckState.Unchecked)
                widget.addItem(item)

            def read():
                return [
                    widget.item(i).data(Qt.ItemDataRole.UserRole)
                    for i in range(widget.count())
                    if widget.item(i).checkState() == CHECK
                ] + [v for v in value if v not in options]
        elif options is not None:
            widget = QComboBox()
            widget.setMinimumContentsLength(12)
            widget.setSizeAdjustPolicy(
                QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
            )
            if value and value not in options:
                options[value] = "Прежняя запись"
            for ref, name in options.items():
                widget.addItem(name, ref)
            widget.setCurrentIndex(max(0, widget.findData(value)))
            read = widget.currentData
        elif limits:
            widget = QSpinBox()
            widget.setRange(*limits)
            widget.setValue(value if value is not None else -1)
            if limits[0] < 0:
                widget.setSpecialValueText("По задачам")

            def read():
                return None if widget.value() < 0 else widget.value()
        elif isinstance(default, bool):
            widget = QCheckBox(label)
            label = ""
            widget.setChecked(value)
            read = widget.isChecked
        else:
            widget = QLineEdit(value or "")
            widget.setPlaceholderText(hint)

            def read():
                return widget.text().strip() or (None if key == "due" else "")

        self.readers[key] = read
        self.form.addRow(label, widget)
        return widget

    def result_data(self):
        return {key: fn() for key, fn in self.readers.items()}


def label(text, *, muted=False):
    widget = QLabel()
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setText(text)
    widget.setWordWrap(True)
    widget.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    widget.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    if muted:
        widget.setProperty("role", "muted")
    return widget


class TaskCheck(QCheckBox):
    def paintEvent(self, event):
        super().paintEvent(event)
        if self.isChecked():
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(QPen(Qt.GlobalColor.white, 2))
            painter.translate(self.rect().center())
            painter.drawLine(-4, 0, -1, 3)
            painter.drawLine(-1, 3, 5, -3)
            painter.end()


class RecordCard(QWidget):
    """The owner estimate is independent of task completion."""

    def __init__(self, page, record):
        super().__init__()
        self.page = page
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(2, 0, 10, 4)
        self.body.setSpacing(8)
        goal = page.tab == "goals"
        status = record["status"]
        meta = QHBoxLayout()
        pill = StatusPill()
        tone = {
            "active": "accent",
            "achieved": "success",
            "completed": "success",
            "attention": "danger",
            "paused": "warning",
            "scheduled": "accent",
        }.get(status, "neutral")
        pill.set_status(
            GOALS[status] if goal else human_status(status), tone, page.theme.palette, size=13
        )
        meta.addWidget(pill)
        if goal:
            due = "До " + local_due(record["due"]) if record["due"] else "Без срока"
            meta.addWidget(label(f"Приоритет {record['priority']}   ·   {due}", muted=True), 1)
            tasks = record["tasks"]
        else:
            meta.addWidget(label(record["stage"], muted=True), 1)
            tasks = [task for group in record["kanban"].values() for task in group]
        self.body.addLayout(meta)
        total = sum(t["status"] in ("open", "in_progress", "completed") for t in tasks)
        done = sum(t["status"] == "completed" for t in tasks)
        estimate = record.get("estimate")
        if total or estimate is not None:
            value = round(done * 100 / total) if total else estimate
            caption = f"{done} из {total} задач   ·   {value}%" if total else record["progress"]
            if total and estimate is not None:
                caption += "   ·   " + record["progress"]
            self.body.addWidget(label(caption))
            progress = QProgressBar()
            progress.setAccessibleName("Выполнение задач" if total else "Оценка владельца")
            progress.setTextVisible(False)
            progress.setFixedHeight(8)
            progress.setValue(value)
            self.body.addWidget(progress)
        self.section("Следующий шаг", record["next"] if goal else record["next"][:1])
        if goal and (key := record["project_id"]):
            title = next((p["name"] for p in page.data["projects"] if p["id"] == key), "")
            self.link(title, "Проект", lambda: page.follow("projects", key))
        if tasks:
            self.title("Связанные задачи")
            for task in tasks:
                self.task(task)
        else:
            self.body.addWidget(
                label(
                    "Свяжите задачи с целью через «Изменить», чтобы отслеживать прогресс."
                    if goal
                    else "В этом проекте пока нет задач.",
                    muted=True,
                )
            )
        self.section("Описание", record["description"])
        if goal:
            self.goal_details(record)
        else:
            self.project_details(record)
        self.body.addStretch()

    def title(self, text):
        heading = label(text)
        heading.setObjectName("sectionTitle")
        heading.setContentsMargins(0, 6, 0, 0)
        self.body.addWidget(heading)

    def section(self, title, values):
        if values:
            self.title(title)
            self.body.addWidget(label(values if isinstance(values, str) else "\n".join(values)))

    def link(self, text, action, callback, check=None):
        row = QHBoxLayout()
        if check:
            row.addWidget(check)
        row.addWidget(label(text, muted=bool(check and check.isChecked())), 1)
        button = QPushButton(action + "  →")
        button.setProperty("kind", "ghost")
        button.setStyleSheet("min-height:26px; padding:0 6px;")
        button.setAccessibleName(action + " · " + text)
        button.clicked.connect(lambda: callback())
        row.addWidget(button)
        self.body.addLayout(row)

    def task(self, task):
        check = TaskCheck()
        check.setFixedSize(18, 18)
        check.setAccessibleName(task["title"])
        check.setChecked(task["status"] == "completed")
        check.setEnabled(task["status"] != "cancelled" and task["id"] not in self.page.pending)
        check.clicked.connect(lambda checked: self.page.toggle_task(task["id"], checked, check))
        text = task["title"]
        if task["status"] in ("in_progress", "cancelled"):
            text += "   ·   " + human_status(task["status"])
        self.link(
            text, "Открыть", lambda: self.page.task_requested.emit(task["id"], task["title"]), check
        )

    def goal_details(self, r):
        self.section("Результат", r["outcome"])
        self.section("Критерии достижения", r["criteria"])
        self.section("Ограничения", r["constraints"])
        if r["original"] != r["title"]:
            self.section("Исходный запрос", r["original"])
        for kind, names in r["links"].items():
            if kind != "task":
                self.section(LINKS[kind], names)
        history = []
        for row in r["history"]:
            snapshot = json.loads(row["snapshot"])
            history.append(
                local_datetime(row["changed_at"])
                + "   ·   "
                + GOALS[snapshot["status"]]
                + "   ·   "
                + snapshot["title"]
            )
        self.section("История изменений", history)

    def project_details(self, r):
        for g in r["goals"]:
            self.link(
                g["title"] + "   ·   " + g["progress"],
                "Цель",
                lambda key=g["id"]: self.page.follow("goals", key),
            )
        self.section(
            "План",
            [
                ("✓ " if m["done"] else "○ ")
                + KINDS[m["kind"]]
                + " · "
                + m["title"]
                + (" · " + local_due(m["due"]) if m["due"] else "")
                for m in r["plan"]
            ],
        )
        self.section("Знания", [m["content"] for m in r["knowledge"]])
        self.section(
            "Решения",
            [d["question"] + " → " + (d["choice"] or "Ожидает решения") for d in r["decisions"]],
        )
        self.section(
            "Исследования",
            [
                j["request"]
                + " · "
                + (str(json.loads(j["result"])) if j["result"] else STATES[j["status"]])
                for j in r["research"]
            ],
        )
        self.section(
            "История изменений",
            [local_datetime(h["changed_at"]) + "   ·   " + h["event"] for h in r["history"]],
        )


class WorkspacePage(BasePage):
    task_requested = Signal(str, str)

    def __init__(self, client, theme):
        super().__init__(
            client,
            theme,
            "Цели и поручения",
            "Личное пространство · решения и действия под вашим контролем",
        )
        self.data = {}
        self.serial = 0
        self.actions.addWidget(self.button("Обновить", "refresh", self.refresh))
        self.actions.addWidget(
            self.button(
                "Остановить фон",
                "stop",
                lambda: self.send("stop_background_activity"),
                kind="danger",
            )
        )
        self.layout.setSpacing(12)
        self.pending = set()
        self.positions = {}
        self.current_tab = None
        self.revision = 0
        self.items = []
        self.full = {}
        self.summary = label("", muted=True)
        self.layout.addWidget(self.summary)
        self.tabs = QTabBar()
        self.tabs.setExpanding(False)
        self.tabs.setUsesScrollButtons(True)
        for title in TABS.values():
            self.tabs.addTab(title)
        self.tabs.currentChanged.connect(self.render)
        self.layout.addWidget(self.tabs)
        self.bar = QHBoxLayout()
        self.bar.setAlignment(Qt.AlignmentFlag.AlignLeft)
        self.layout.addLayout(self.bar)
        self.split = split = QSplitter()
        split.setChildrenCollapsible(False)
        split.setHandleWidth(12)
        self.layout.addWidget(split, 1)
        self.list = QListWidget()
        self.list.setFrameShape(QListWidget.Shape.NoFrame)
        self.list.setWordWrap(True)
        self.list.setMinimumWidth(180)
        self.list.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.list.setTextElideMode(Qt.TextElideMode.ElideNone)
        self.list.currentRowChanged.connect(self.display)
        split.addWidget(self.list)
        panel = Card(padding=14)
        self.heading = QLabel()
        self.heading.setTextFormat(Qt.TextFormat.PlainText)
        self.heading.setWordWrap(True)
        self.heading.setObjectName("sectionTitle")
        self.heading.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.heading.setStyleSheet("font-size:19px; font-weight:700;")
        self.heading.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        panel.body.addWidget(self.heading)
        self.card = QScrollArea()
        self.card.setWidgetResizable(True)
        self.card.hide()
        panel.body.addWidget(self.card, 1)
        panel.setMinimumWidth(300)
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setStyleSheet("border:0; padding:0;")
        panel.body.addWidget(self.detail)
        self.grid = QTableWidget()
        self.grid.setEditTriggers(self.grid.EditTrigger.NoEditTriggers)
        self.grid.setMaximumHeight(205)
        self.grid.hide()
        panel.body.addWidget(self.grid)
        split.addWidget(panel)
        split.setSizes([325, 720])
        theme.changed.connect(self.recolor)
        self.timer = QTimer(self)
        self.timer.setInterval(12500)
        self.timer.timeout.connect(
            lambda: (
                self.refresh()
                if self.isVisible()
                and self.tab in ("assignments", "research", "background")
                and not self.active_dialog()
                else None
            )
        )
        self.timer.start()

    def active_dialog(self):
        return any(d.isVisible() for d in self.findChildren(QDialog))

    @property
    def tab(self):
        return list(TABS)[self.tabs.currentIndex()]

    def refresh(self):
        self.revision += 1
        revision = self.revision
        self.work(
            lambda: self.client.request("GET", "/workspace"),
            lambda data: self.loaded(data) if revision == self.revision else None,
        )

    def toggle_task(self, key, checked, check):
        self.pending.add(key)
        check.setEnabled(False)

        def finish(error=None):
            self.pending.discard(key)
            if error:
                # Restore the last acknowledged state even when Core is offline.
                if self.full and self.tab in ("goals", "projects"):
                    self.recolor()
                self.show_error(error)
            else:
                self.refresh()

        self.work(
            lambda: self.client.request(
                "PATCH", f"/tasks/{key}", json={"status": "completed" if checked else "open"}
            ),
            lambda _: finish(),
            finish,
        )

    def follow(self, tab, key):
        def select():
            self.positions[tab] = (key, None, 0)
            self.tabs.setCurrentIndex(list(TABS).index(tab))

        if any(r["id"] == key for r in self.data[tab]):
            select()
        else:
            # Workspace lists are capped. Resolve older linked records by ID.
            def include(record):
                self.data[tab].append(record)
                select()

            op = "get_project_overview" if tab == "projects" else "get_goal_progress"
            self.send(op, {"id": key}, include)

    def recolor(self):
        if self.full and self.tab in ("goals", "projects"):
            self.show_card(self.full, self.card.verticalScrollBar().value())

    def show_card(self, record, offset):
        if old := self.card.takeWidget():
            old.deleteLater()
        self.card.setWidget(RecordCard(self, record))
        self.card.show()
        serial = self.serial
        self.card.verticalScrollBar().setValue(offset)
        if offset:
            QTimer.singleShot(
                0,
                self,
                lambda: (
                    self.card.verticalScrollBar().setValue(offset)
                    if self.serial == serial
                    else None
                ),
            )

    def send(self, name, data=None, callback=None):
        self.work(
            lambda: self.client.request("POST", "/workspace/" + name, json=data or {}, timeout=200),
            callback or (lambda _: self.refresh()),
        )

    def loaded(self, data):
        self.data = data
        bg = data["background"]
        goals = sum(g["status"] == "active" for g in data["goals"])
        jobs = sum(j["status"] in ("running", "ready") for j in data["assignments"])
        mode = "Остановлен" if bg["stopped"] else MODES[bg["settings"]["mode"]]
        self.summary.setText(
            f"Активных целей — {goals}     ·     В работе — {jobs}     ·     "
            f"Предложений — {len(data['initiatives'])}     ·     Фон — {mode}"
        )
        self.render()

    def selected(self):
        i = self.list.currentRow()
        return self.items[i] if 0 <= i < len(self.items) else {}

    def render(self, *_):
        if not self.data:
            return
        tab = self.tab
        while self.bar.count():
            previous = self.bar.takeAt(0).widget()
            previous.hide()
            previous.deleteLater()
        more = self.button("Ещё", "settings", lambda: None)
        menu = QMenu(more)
        more.setMenu(menu)

        def add(text, fn, icon="edit"):
            if self.bar.count() >= 4 or text == "Удалить":
                menu.addAction(text, lambda checked=False: fn())
            else:
                self.bar.addWidget(self.button(text, icon, lambda: fn()))

        if tab == "goals":
            add("Новая цель", lambda: self.edit("goal", {}), "plus")
            add("Изменить", lambda: self.edit("goal", self.selected()))
        if tab == "projects":
            add("Добавить этап или вопрос", lambda: self.edit("milestone", {}), "plus")
            add("Изменить этап", self.pick_stage)
        if tab in ("research", "assignments"):
            add("Создать", lambda: self.edit("job", {}), "plus")
            add(
                "Изменить",
                lambda: self.edit("job", self.full["plan"]["input"]) if self.full else None,
            )
            add("Шаг", lambda: self.command("advance_assignment"), "play")
            add("Пауза", lambda: self.command("pause_assignment"))
            add("Продолжить", lambda: self.command("resume_assignment"))
            add("Проверить", self.review)
            add("Отменить", lambda: self.command("cancel_assignment"))
            if tab == "research":
                add("Повторить", lambda: self.command("recheck_research"))
        if tab == "decisions":
            add("Сравнить варианты", lambda: self.edit("decision", {}), "plus")
            add("Пересмотреть", lambda: self.edit("decision", self.selected()))
        if tab == "initiatives":
            add("Найти", lambda: self.send("scan_initiatives"), "refresh")
            for key, label in (
                ("accepted", "Принять"),
                ("postponed", "Отложить"),
                ("dismissed", "Отклонить"),
                ("muted", "Скрыть похожие"),
                ("edit", "Изменить"),
            ):
                add(label, lambda k=key: self.react(k))
        if tab == "summaries":
            add("Осмыслить записи", lambda: self.send("run_memory_consolidation"), "refresh")
            add("Исправить", lambda: self.edit("summary", self.selected()))
        if tab == "background":
            add(
                "Режим и ограничения",
                lambda: self.edit("settings", self.data["background"]["settings"]),
            )
            if self.data["background"]["stopped"]:
                add(
                    "Снять остановку",
                    lambda: self.configure(self.data["background"]["settings"], True),
                )
        if tab not in ("background", "projects"):
            add("Удалить", self.remove, "delete")
        add("Экспорт", self.export, "download")
        if not menu.isEmpty():
            self.bar.addWidget(more)
        else:
            more.hide()
            more.deleteLater()
        if self.current_tab:
            view = self.card if self.current_tab in ("goals", "projects") else self.detail
            self.positions[self.current_tab] = (
                self.selected().get("id"),
                self.list.verticalScrollBar().value(),
                view.verticalScrollBar().value(),
            )
        self.current_tab = tab
        old, offset, detail_offset = self.positions.get(tab, (None, None, 0))
        previous_row = self.list.currentRow() if old else 0
        self.list.blockSignals(True)
        self.list.clear()
        if tab == "background":
            self.items = [{"title": "Управление фоном", **self.data["background"]}]
        elif tab == "summaries":
            self.items = [
                {
                    "title": "Персональная сводка",
                    "body": self.data["briefing"] or "Нет актуальных записей.",
                },
                *self.data[tab],
            ]
        elif tab in ("assignments", "research"):
            self.items = [
                j
                for j in self.data["assignments"]
                if j["kind"] == ("research" if tab == "research" else "assignment")
            ]
        else:
            self.items = self.data[tab]
            if tab == "initiatives":
                self.items = self.items + [
                    r for r in self.data["feedback"] if r["id"] not in {i["id"] for i in self.items}
                ]
        index = max(0, min(previous_row, len(self.items) - 1))
        for i, r in enumerate(self.items):
            if r.get("id") == old:
                index = i
            label = next(
                (
                    r[k]
                    for k in ("title", "name", "request", "reason", "question", "topic")
                    if k in r
                ),
                "",
            )
            status = (
                human_status(r["status"]) if tab == "projects" else STATES.get(r.get("status"), "")
            )
            if tab == "goals":
                status += "  ·  " + r["progress"].split(" · ")[0]
            if "choice" in r:
                status = r["choice"] or "Ожидает решения"
            if "total" in r:
                status += f" · {r['done']}/{r['total']}"
            item = QListWidgetItem(label + ("\n" + status if status else ""))
            item.setToolTip(item.text())
            self.list.addItem(item)
        self.list.setCurrentRow(index if self.items else -1)
        self.list.blockSignals(False)
        if offset is not None and self.selected().get("id") == old:
            self.list.doItemsLayout()
            self.list.verticalScrollBar().setValue(offset)
        else:
            detail_offset = 0
        self.display(self.list.currentRow(), detail_offset)

    def display(self, i, offset=0):
        self.serial += 1
        serial = self.serial
        self.full = {}
        self.detail.clear()
        self.grid.hide()
        structured = self.tab in ("goals", "projects")
        self.detail.setVisible(not structured and i >= 0)
        self.card.hide()
        if i < 0:
            self.heading.setText(
                {
                    "goals": "Создайте первую цель кнопкой «Новая цель»",
                    "projects": "Добавьте проект в разделе «Проекты»",
                    "assignments": "Нажмите «Создать», чтобы добавить поручение",
                    "research": "Нажмите «Создать», чтобы начать исследование",
                    "initiatives": "Нажмите «Найти», чтобы проверить предложения",
                    "decisions": "Начните со сравнения вариантов",
                }.get(self.tab, "Записей пока нет")
            )
            return
        item = self.selected()
        self.heading.setText(self.list.item(i).text().splitlines()[0].strip())
        op = {
            "assignments": "get_assignment_status",
            "research": "get_research_results",
            "projects": "get_project_overview",
            "goals": "get_goal_progress",
        }.get(self.tab)

        def show(record):
            if serial != self.serial:
                return
            self.full = record
            if structured:
                self.show_card(record, offset)
                return
            self.detail.setPlainText(describe(self.tab, record))
            self.detail.verticalScrollBar().setValue(offset)
            if self.tab == "decisions":
                self.table(
                    ["Вариант", "Плюсы", "Минусы", "Риски", "Источники"],
                    [
                        [r[k] for r in record["options"]]
                        for k in ("name", "pros", "cons", "risks", "sources")
                    ],
                )

        if op:
            self.send(op, {"id": item["id"]}, show)
        else:
            show(item)

    def table(self, headers, columns):
        from PySide6.QtWidgets import QHeaderView

        self.grid.clear()
        self.grid.setColumnCount(len(columns))
        self.grid.setRowCount(max(map(len, columns)))
        self.grid.setHorizontalHeaderLabels(headers)
        self.grid.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        for col, values in enumerate(columns):
            for row, text in enumerate(values):
                cell = QTableWidgetItem(text)
                cell.setToolTip(text)
                self.grid.setItem(row, col, cell)
        self.grid.resizeRowsToContents()
        self.grid.show()

    def command(self, name, **extra):
        if key := self.selected().get("id"):
            self.send(name, dict(id=key, **extra))

    def react(self, action):
        if action == "edit":
            self.edit("feedback", self.selected())
        else:
            self.command("initiative_feedback", action=action)

    def review(self):
        if self.full.get("status") != "review":
            return
        from PySide6.QtWidgets import QInputDialog

        choice, ok = QInputDialog.getItem(
            self,
            "Проверка шага",
            "Проверьте источник перед повторным чтением",
            ["Пропустить", "Повторить чтение"],
            0,
            False,
        )
        if ok:
            pending = any(s["status"] == "waiting_confirmation" for s in self.full["steps"])
            self.command(
                "review_step",
                action="skip" if choice == "Пропустить" else "approve" if pending else "retry",
            )

    def remove(self):
        if (
            self.selected().get("id")
            and QMessageBox.question(self, "Удаление", "Удалить выбранную запись и её историю?")
            == QMessageBox.StandardButton.Yes
        ):
            self.command(
                "remove_workspace_item",
                table={"research": "assignments", "summaries": "derived_summaries"}.get(
                    self.tab, self.tab
                ),
            )

    def pick_stage(self):
        from PySide6.QtWidgets import QInputDialog

        stages = self.full.get("plan", [])
        if stages:
            names = [f"{i + 1}. {r['title']}" for i, r in enumerate(stages)]
            chosen, ok = QInputDialog.getItem(self, "Этап", "Выберите запись", names, 0, False)
            if ok:
                self.edit("milestone", stages[names.index(chosen)])

    def export(self):
        if not self.full:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Экспорт", "Second Mind", "Markdown (*.md);;JSON (*.json);;Текст (*.txt)"
        )
        if path:
            target = Path(path)
            title = self.heading.text()
            text = self.detail.toPlainText()
            value = (
                json.dumps(self.full, ensure_ascii=False, indent=2)
                if target.suffix.lower() == ".json"
                else ("# " if target.suffix.lower() == ".md" else "") + title + "\n\n" + text
            )
            target.write_text(value, encoding="utf-8")

    def configure(self, data, restart=False):
        if (
            restart
            and QMessageBox.question(
                self, "Возобновление", "Разрешить запуски по действующим расписаниям и настройкам?"
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        self.work(
            lambda: self.client.request(
                "PUT", "/workspace/settings", params={"restart": restart}, json=data
            ),
            lambda _: self.refresh(),
        )

    def edit(self, kind, data):
        if kind in ("feedback", "summary", "milestone") and not self.selected().get("id"):
            return
        f = Form(self, "Настройки · " + TABS[self.tab], data)
        field = f.field
        selectors = self.data["selectors"]

        def options(key):
            return {r["id"]: r["name"] for r in selectors[key]}

        def project():
            field(
                "project_id",
                "Проект",
                {None: "Без проекта", **{p["id"]: p["name"] for p in self.data["projects"]}},
            )

        extra = {}
        if kind == "goal":
            field("title", "Цель")
            field("status", "Состояние", GOALS, default="active")
            field("priority", "Приоритет", limits=(0, 5), default=1)
            field("due", "Срок", hint="ГГГГ-ММ-ДД")
            project()
            for key, label in (
                ("description", "Описание"),
                ("category", "Категория"),
                ("outcome", "Результат"),
                ("criteria", "Критерии"),
                ("constraints", "Ограничения"),
                ("next_action", "Следующий шаг"),
            ):
                field(key, label, default="Личное" if key == "category" else "")
            field("estimate", "Моя оценка, %", limits=(-1, 100), default=-1)
            for key, label in LINKS.items():
                choices = options(key)
                if key == "dependency":
                    choices.pop(data.get("id"), None)
                field(key, label, choices, many=True, default=[])
            op = "update_goal" if data else "create_goal"
        elif kind == "milestone":
            field("kind", "Тип", KINDS)
            field("title", "Название")
            field("due", "Срок", hint="ГГГГ-ММ-ДД")
            field("done", "Завершено", default=False)
            extra["project_id"] = self.selected()["id"]
            op = "save_milestone"
        elif kind == "job":
            field("request", "Вопрос или поручение")
            field("inputs", "Ключевые слова")
            field("criteria", "Критерий готовности")
            project()
            field("goal_id", "Цель", {None: "Без цели", **options("dependency")})
            field(
                "sources",
                "Данные",
                {
                    "memory": "Личная база знаний",
                    "documents": "Документы",
                    "goal": "Задачи цели",
                    "project": "Состояние проекта",
                },
                many=True,
                default=["documents", "memory"],
            )
            field("documents", "Только выбранные файлы", options("document"), many=True, default=[])
            field(
                "providers", "Источники автоматизаций", options("providers"), many=True, default=[]
            )
            field("max_operations", "Шагов с повторами", limits=(1, 10), default=8)
            field("max_seconds", "Бюджет, с", limits=(1, 180), default=60)
            field("max_external", "Внешних чтений", limits=(0, 4), default=2)
            field("context_chars", "Контекст, символов", limits=(1000, 24000), default=8000)
            field("background", "Разрешить фоновое выполнение этого плана", default=False)
            op = "create_research" if self.tab == "research" else "start_assignment"
            if data:
                op = "revise_assignment"
                extra["id"] = self.selected()["id"]
        elif kind == "settings":
            field("mode", "Самостоятельность", MODES)
            field(
                "reflection",
                "Консолидация",
                {
                    "manual": "Только вручную",
                    "idle": "При простое",
                    "threshold": "При накоплении",
                    "scheduled": "По интервалу",
                },
            )
            for key, label, limits in (
                ("minutes", "Период, минут", (5, 1440)),
                ("batch", "Записей за проход", (2, 100)),
                ("threshold", "Порог новых записей", (1, 100)),
                ("seconds", "Лимит, секунд", (1, 60)),
            ):
                field(key, label, limits=limits)
            field(
                "disabled",
                "Отключить",
                {
                    **dict(list(SECTIONS.items())[:-1]),
                    "planning": "Планирование",
                    "briefing": "Сводки",
                },
                many=True,
            )
            field("sections", "В регулярных сводках", SECTIONS, many=True)
            field("brief", "Краткие сводки", default=True)
            field("telegram", "Уведомления владельцу в Telegram", default=False)
            f.form.addRow(QLabel("Часы работы, тихий режим и сеть задаются в Автоматизациях."))
        elif kind == "decision":
            field("question", "Вопрос")
            project()
            for key, label in (
                ("context", "Контекст"),
                ("requirements", "Требования"),
                ("constraints", "Ограничения"),
                ("criteria", "Критерии"),
                ("sources", "Источники"),
            ):
                field(key, label)
            headers = {
                "name": "Вариант",
                "pros": "Плюсы",
                "cons": "Минусы",
                "risks": "Риски",
                "unknown": "Неизвестно",
                "sources": "Источники",
                "scores": "Оценки",
            }
            grid = QTableWidget(10, len(headers))
            grid.setMinimumHeight(214)
            grid.setHorizontalHeaderLabels(list(headers.values()))

            def pairs(obj):
                return ", ".join(f"{k}={v}" for k, v in obj.items())

            for i, alt in enumerate(data.get("options", [])):
                for j, k in enumerate(headers):
                    grid.setItem(i, j, QTableWidgetItem(pairs(alt[k]) if k == "scores" else alt[k]))
            f.form.addRow(grid)
            f.form.addRow(
                QLabel("Оценки от 0 до 10, например «Масса=8, Цена=6». Веса необязательны.")
            )
            weights = QLineEdit(pairs(data.get("weights", {})))
            f.form.addRow("Веса", weights)
            field("choice", "Мой выбор", hint="Название варианта или пусто").clear()
            field("rationale", "Обоснование").clear()
            op = "record_decision"
            if data:
                extra["previous"] = data["id"]
        elif kind == "feedback":
            op = "initiative_feedback"
            field("replacement", "Предложение", default=data["action"])
            extra["action"] = "edit"
        else:
            op = "correct_summary"
            content = QPlainTextEdit(data["body"])
            f.form.addRow("Содержание", content)
            f.readers["body"] = content.toPlainText
        if f.exec() != QDialog.DialogCode.Accepted:
            return
        payload = {**f.result_data(), **extra}
        if kind == "settings":
            self.configure(payload)
            return
        if kind == "decision":

            def parse(text):
                return {
                    k.strip(): float(v)
                    for k, v in (part.rsplit("=", 1) for part in text.split(",") if part.strip())
                }

            try:
                payload["weights"] = parse(weights.text())
                payload["options"] = []
                for i in range(grid.rowCount()):
                    if grid.item(i, 0) and grid.item(i, 0).text().strip():
                        alt = {
                            key: grid.item(i, j).text() if grid.item(i, j) else ""
                            for j, key in enumerate(headers)
                        }
                        alt["scores"] = parse(alt["scores"])
                        payload["options"].append(alt)
            except ValueError:
                self.show_error("Оценки и веса должны иметь вид Цена=5, Масса=4")
                return
        elif data.get("id"):
            payload["id"] = data["id"]
        if kind == "job":
            if not (payload["sources"] or payload["providers"]):
                self.show_error("Отметьте хотя бы один источник.")
                return

            def preview(plan):
                question = "\n".join(
                    f"{i + 1}. {s['label']}  {s.get('endpoint', '')}"
                    for i, s in enumerate(plan["steps"])
                )
                if data:
                    question += "\nНезавершённое поручение будет отменено. История сохранится."
                if (
                    QMessageBox.question(self, "Утвердить план", question)
                    != QMessageBox.StandardButton.Yes
                ):
                    return
                self.send(op, payload)

            self.send(
                "create_execution_plan", {k: v for k, v in payload.items() if k != "id"}, preview
            )
            return
        self.send(op, payload)


def describe(tab, r):
    lines = []

    def section(label, values):
        if values:
            lines.extend([label.upper(), *["• " + str(v) for v in values], ""])

    if tab in ("assignments", "research"):
        p = r["plan"]["input"]
        lines = [
            STATES[r["status"]] + " · " + ("Фон" if r["background"] else "Ручной запуск"),
            f"{r['elapsed']:.2f} из {p['max_seconds']} с · до {p['max_external']} внешних чтений · 0 вызовов LLM",
            p["criteria"] or "Цель · отчёт с источниками",
            "",
        ]
        for step in r["steps"]:
            spec = step["spec"]
            lines.extend(
                [
                    f"{step['position'] + 1}. {spec['label']} · {STATES[step['status']]}",
                    spec.get("endpoint")
                    or {
                        "goal": "Цель и задачи",
                        "project": "Проект",
                        "memory": "База знаний",
                        "documents": "Документы",
                        "report": "Сопоставление материалов",
                    }.get(spec["tool"], spec["tool"]),
                ]
            )
            if step["error"]:
                lines.append(step["error"])
            if isinstance(step["result"], list):
                for v in step["result"]:
                    lines.append(v["title"] + " · " + v["retrieved"][:10] + "\n" + v["excerpt"])
            lines.append("")
        section(
            "Предложенный план действий",
            [a["title"] for a in r["plan"].get("suggested_actions", [])],
        )
        if r["result"]:
            lines.append(r["result"])
    elif tab == "decisions":
        lines = [
            r["choice"] or "Выбор ещё не сделан",
            r["rationale"],
            r["context"],
            r["requirements"],
            r["constraints"],
            r["criteria"],
            r["sources"],
        ]
        section("Расчёт по вашим весам", [f"{v['name']} · {v['score']}/10" for v in r["ranking"]])
        for alt in r["options"]:
            section(
                alt["name"],
                [
                    label + " · " + str(alt[k])
                    for k, label in (
                        ("pros", "Плюсы"),
                        ("cons", "Минусы"),
                        ("risks", "Риски"),
                        ("unknown", "Неизвестно"),
                        ("sources", "Источники"),
                        ("scores", "Оценки"),
                    )
                    if alt[k]
                ],
            )
    elif tab == "initiatives":
        lines = [
            r["action"],
            "",
            r["benefit"],
            "",
            f"Приоритет {r['priority']} · до {local_datetime(r['expires'])}",
            "Источник · " + r["source"],
        ]
    elif tab == "summaries":
        lines = [r["body"], ""]
        section(
            "Источники",
            [
                f"[{i + 1}] {s['id']} · v{s['version']}"
                for i, s in enumerate(json.loads(r.get("sources", "[]")))
            ],
        )
    else:
        opt = r["settings"]
        lines = [
            MODES[opt["mode"]],
            "Остановлено" if r["stopped"] else "Остановка не установлена",
            r["last_error"],
            "",
            "Последний поиск · " + local_datetime(r["last_scan"]),
            "Консолидация · " + local_datetime(r["last_reflection"]),
            "",
            "Наблюдатель обновляет сводки, если включена консолидация.",
            "Советник также ищет предложения.",
            "Исполнитель продолжает только разрешённые поручения.",
            "",
            "Фоновые шаги читают выбранные данные. Покупки, удаление и сообщения третьим лицам недоступны.",
        ]
    return "\n".join(lines).strip()
