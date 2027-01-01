"""Personal Workspace. The client never executes steps or opens evidence links."""

import json
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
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
    QScrollArea,
    QSpinBox,
    QSplitter,
    QTabBar,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .desktop import BasePage, local_datetime, local_due
from .ui_theme import Card, MetricCard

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


class WorkspacePage(BasePage):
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
        metrics = QHBoxLayout()
        self.metrics = [
            MetricCard(t, i)
            for t, i in (
                ("Активные цели", "tasks"),
                ("В работе", "projects"),
                ("Предложения", "assistant"),
                ("Автономность", "automations"),
            )
        ]
        for metric in self.metrics:
            metrics.addWidget(metric)
        self.layout.addLayout(metrics)
        self.tabs = QTabBar()
        self.tabs.setExpanding(False)
        for label in TABS.values():
            self.tabs.addTab(label)
        self.tabs.currentChanged.connect(self.render)
        self.layout.addWidget(self.tabs)
        self.bar = QHBoxLayout()
        self.layout.addLayout(self.bar)
        split = QSplitter()
        self.layout.addWidget(split, 1)
        self.list = QListWidget()
        self.list.setFrameShape(QListWidget.Shape.NoFrame)
        self.list.setWordWrap(True)
        self.list.currentRowChanged.connect(self.display)
        split.addWidget(self.list)
        panel = Card(padding=14)
        self.heading = QLabel()
        self.heading.setTextFormat(Qt.TextFormat.PlainText)
        self.heading.setWordWrap(True)
        self.heading.setObjectName("sectionTitle")
        panel.body.addWidget(self.heading)
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        panel.body.addWidget(self.detail)
        self.grid = QTableWidget()
        self.grid.setEditTriggers(self.grid.EditTrigger.NoEditTriggers)
        self.grid.setMaximumHeight(205)
        self.grid.hide()
        panel.body.addWidget(self.grid)
        split.addWidget(panel)
        split.setSizes([325, 620])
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
        self.work(lambda: self.client.request("GET", "/workspace"), self.loaded)

    def send(self, name, data=None, callback=None):
        self.work(
            lambda: self.client.request("POST", "/workspace/" + name, json=data or {}, timeout=200),
            callback or (lambda _: self.refresh()),
        )

    def loaded(self, data):
        self.data = data
        bg = data["background"]
        counts = [
            (sum(g["status"] == "active" for g in data["goals"]), "Из " + str(len(data["goals"]))),
            (
                sum(j["status"] in ("running", "ready") for j in data["assignments"]),
                "Поручения и исследования",
            ),
            (len(data["initiatives"]), "Ждут ответа"),
            (
                "Стоп"
                if bg["stopped"]
                else MODES[bg["settings"]["mode"]].replace("Ограниченный ", ""),
                "Управление на вкладке «Фон»",
            ),
        ]
        for metric, args in zip(self.metrics, counts, strict=True):
            metric.set_value(*map(str, args))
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
            if self.bar.count() >= 5 or text == "Удалить":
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
        old = self.selected().get("id") if hasattr(self, "items") else None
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
        index = 0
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
            status = STATES.get(r.get("status"), "")
            if "choice" in r:
                status = r["choice"] or "Ожидает решения"
            if "total" in r:
                status += f" · {r['done']}/{r['total']}"
            self.list.addItem("  " + label + ("\n  " + status if status else ""))
        if self.items:
            self.list.setCurrentRow(index)
        else:
            self.display(-1)

    def display(self, i):
        self.serial += 1
        serial = self.serial
        self.full = {}
        self.detail.clear()
        self.grid.hide()
        if i < 0:
            self.heading.setText("Записей пока нет")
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
            self.detail.setPlainText(describe(self.tab, record))
            if self.tab == "projects":
                columns = [
                    [t["title"] for t in record["kanban"][k]]
                    for k in ("open", "in_progress", "completed")
                ]
                self.table(["Очередь", "В работе", "Готово"], columns)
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

    if tab == "goals":
        lines = [
            f"{r['progress']}   ·   {GOALS[r['status']]}   ·   Приоритет {r['priority']}",
            "",
            "СЛЕДУЮЩИЙ ШАГ",
            r["next"] or "—",
            "",
        ]
        for k, title in (
            ("due", "Срок"),
            ("description", "Описание"),
            ("outcome", "Результат"),
            ("criteria", "Готовность"),
            ("constraints", "Ограничения"),
            ("original", "Исходный запрос"),
        ):
            if r[k]:
                lines.append(title + " · " + (local_due(r[k]) if k == "due" else r[k]))
        lines.append("")
        section(
            "Задачи",
            [("✓ " if t["status"] == "completed" else "○ ") + t["title"] for t in r["tasks"]],
        )
        for kind, names in r["links"].items():
            if kind != "task":
                section(LINKS[kind], names)
        section(
            "История",
            [
                local_datetime(h["changed_at"]) + " · " + GOALS[json.loads(h["snapshot"])["status"]]
                for h in r["history"]
            ],
        )
    elif tab == "projects":
        lines = [r["stage"], r["description"], ""]
        section("Дальше", r["next"])
        section("Цели", [g["title"] + " · " + g["progress"] for g in r["goals"]])
        section(
            "План",
            [
                ("✓ " if m["done"] else "○ ")
                + KINDS[m["kind"]]
                + " · "
                + m["title"]
                + " "
                + (local_due(m["due"]) if m["due"] else "")
                for m in r["plan"]
            ],
        )
        for key, title in (
            ("open", "В очереди"),
            ("in_progress", "В работе"),
            ("completed", "Завершено"),
        ):
            section(title, [t["title"] for t in r["kanban"][key]])
        section("Знания", [m["content"] for m in r["knowledge"]])
        section(
            "Решения",
            [d["question"] + " → " + (d["choice"] or "Ожидает решения") for d in r["decisions"]],
        )
        section(
            "Исследования",
            [
                j["request"]
                + " · "
                + (json.loads(j["result"]) if j["result"] else STATES[j["status"]])
                for j in r["research"]
            ],
        )
        section(
            "История", [local_datetime(h["changed_at"]) + " · " + h["event"] for h in r["history"]]
        )
    elif tab in ("assignments", "research"):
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
