"""PySide6 Automation Center. All writes and previews go through Core."""

from __future__ import annotations

import contextlib
import json
from functools import partial

from pydantic import ValidationError
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QStackedWidget,
    QTabBar,
    QVBoxLayout,
    QWidget,
)

from .automation_catalog import (
    ACTIONS,
    CHANNELS,
    DAYS,
    EVENTS,
    LABELS,
    MODES,
    SCHEDULES,
    period,
    preset,
)
from .automation_rules import Automation, Options
from .desktop import BasePage, local_datetime
from .ui_theme import Card, MetricCard, StatusPill, svg_icon

STATUS = {
    "active": "Активна",
    "draft": "Черновик",
    "running": "Выполняется",
    "paused": "На паузе",
    "archived": "В архиве",
    "completed": "Завершено",
    "queued": "В очереди",
    "attention": "Требует внимания",
    "error": "Ошибка",
    "failed": "Ошибка",
    "interrupted": "Прервано",
    "cancelled": "Отменено",
    "manual": "Вручную",
    "schedule": "По расписанию",
    "pending": "Ожидает",
    "delivered": "Доставлено",
    "retry_wait": "Повтор",
    "sending": "Отправка",
}
OPS = {
    "eq": "Равно",
    "ne": "Не равно",
    "lt": "Меньше",
    "gt": "Больше",
    "le": "Не больше",
    "ge": "Не меньше",
    "contains": "Содержит",
    "excludes": "Не содержит",
    "changed": "Изменилось",
    "added": "Добавлено",
    "removed": "Исчезло",
    "approaching": "Осталось часов",
}


def label(text, role=""):
    w = QLabel(str(text))
    w.setTextFormat(Qt.TextFormat.PlainText)
    w.setWordWrap(True)
    if role == "title":
        w.setStyleSheet("font-weight:650;font-size:15px")
    elif role:
        w.setProperty("role", role)
    return w


def button(text, callback, primary=False):
    w = QPushButton(text)
    w.setAutoDefault(False)
    w.setProperty("kind", "primary" if primary else "secondary")
    w.clicked.connect(lambda _: callback())
    return w


def combo(values, current):
    w = QComboBox()
    for k, v in values.items():
        w.addItem(v, k)
    w.setCurrentIndex(max(0, w.findData(current)))
    return w


def line(layout):
    box = QHBoxLayout()
    box.setSpacing(10)
    layout.addLayout(box)
    return box


def scroll():
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setFrameShape(QScrollArea.Shape.NoFrame)
    root = QWidget()
    area.setWidget(root)
    layout = QVBoxLayout(root)
    layout.setContentsMargins(0, 0, 10, 0)
    layout.setSpacing(10)
    return area, layout


def error_text(error):
    if isinstance(error, ValidationError):
        return "\n".join(
            " · ".join(map(str, e["loc"])) + " — " + e["msg"].replace("Value error, ", "")
            for e in error.errors()[:3]
        )
    return str(error).partition("Unprocessable Entity: ")[2] or str(error)[:250]


class Fields:
    def __init__(self, data):
        self.data = data
        self.values = {}
        self.widgets = {}

    def field(self, form, key, title, choices=None, limits=None):
        value = self.data.get(key)
        if choices:
            widget = combo(choices, value)
            getter = widget.currentData
        elif limits:
            widget = QSpinBox()
            widget.setRange(*limits)
            widget.setValue(value)
            getter = widget.value
        elif isinstance(value, bool):
            widget = QCheckBox(title)
            title = ""
            widget.setChecked(value)
            getter = widget.isChecked
        else:
            widget = QLineEdit(str(value) if value is not None else "")
            getter = widget.text
        form.addRow(title, widget)
        self.values[key] = getter
        self.widgets[key] = widget
        return widget

    def checks(self, form, key, title, choices):
        row = QHBoxLayout()
        checks = {}
        for k, name in choices.items():
            w = QCheckBox(name)
            w.setChecked(k in self.data[key])
            row.addWidget(w)
            checks[k] = w
        form.addRow(title, row)
        self.values[key] = lambda: [k for k, w in checks.items() if w.isChecked()]
        return row

    def payload(self):
        return {**self.data, **{k: f() for k, f in self.values.items()}}


class Builder(QDialog):
    def __init__(self, page, config, aid=None, advanced=False):
        super().__init__(page)
        self.page = page
        self.aid = aid
        self.advanced = advanced
        self.setWindowTitle("Конструктор автоматизаций")
        self.resize(800, 630)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(26, 22, 26, 22)
        self.heading = label("", "title")
        layout.addWidget(self.heading)
        self.stack = QStackedWidget()
        layout.addWidget(self.stack, 1)
        self.steps = []
        c = Automation(name="Задание").model_dump(mode="json") | config
        self.f = Fields(c)
        f = self.f
        form = self.step(
            "Поручение", "Выберите сценарий в библиотеке шаблонов или заполните параметры здесь."
        )
        f.field(form, "name", "Название")
        f.field(form, "description", "Описание")
        f.field(form, "instruction", "Текст поручения")
        meta = page.data
        form = self.step(
            "Триггер и расписание",
            "Время указано для выбранного часового пояса. Если компьютер выключен или спит, запуск может задержаться.",
        )
        schedule = f.field(form, "schedule", "Когда запускать", SCHEDULES)
        f.field(form, "timezone", "Часовой пояс IANA")
        f.field(form, "time", "Время · ЧЧ:ММ")
        days = f.checks(form, "days", "Дни", dict(enumerate(DAYS)))
        f.field(form, "day", "Число месяца", limits=(1, 31))
        f.field(form, "minutes", "Интервал, мин", limits=(1, 525600))
        f.field(form, "at", "Дата и время").setPlaceholderText("2027-01-15 10:00")
        f.field(form, "cron", "Cron · 5 полей").setPlaceholderText("0 9 * * mon-fri")
        f.field(form, "event", "Событие", EVENTS)
        f.field(
            form,
            "missed",
            "Если запуск пропущен",
            {
                "once": "Выполнить один раз",
                "skip": "Пропустить",
                "limited": "Догнать с ограничением",
            },
        )
        f.field(form, "catchup", "Максимум запусков", limits=(1, 5))

        def trigger(*_, form=form):
            kind = schedule.currentData()
            for k in ("at", "cron", "event", "day", "minutes", "time", "days", "catchup"):
                form.setRowVisible(
                    days if k == "days" else f.widgets[k],
                    {
                        "at": kind == "once",
                        "cron": kind == "cron",
                        "event": kind == "event",
                        "day": kind == "monthly",
                        "minutes": kind == "interval",
                        "time": kind in ("daily", "weekly", "monthly", "weekdays"),
                        "days": kind == "weekly",
                        "catchup": f.values["missed"]() == "limited",
                    }[k],
                )

        schedule.currentIndexChanged.connect(trigger)
        f.widgets["missed"].currentIndexChanged.connect(trigger)
        trigger()
        form = self.step(
            "Источник данных",
            "Разрешение действует только для указанного источника. Не добавляйте пароли и токены в адрес или параметры.",
        )
        source = f.field(form, "source", "Источник", LABELS)
        sections = f.checks(
            form,
            "sections",
            "Включить",
            {
                "tasks": "Задачи",
                "calendar": "Календарь",
                "reminders": "Напоминания",
                "results": "Итоги",
            },
        )
        f.field(form, "endpoint", "Адрес / запрос").setPlaceholderText(
            "URL, owner/repo для GitHub или фраза из памяти"
        )
        def choose():
            if source.currentData()=="local_folder":
                value=QFileDialog.getExistingDirectory(self,"Папка для индексации")
            else:
                value=QFileDialog.getOpenFileName(self,"Файл для распознавания")[0]
            if value:
                f.widgets["endpoint"].setText(value)
        browse=button("Выбрать локальный источник…",choose)
        form.addRow("Разрешить чтение",browse)
        hint=label("В поле инструкции можно указать фрагмент для отбора строк. Папка индексируется без подпапок и без Vision.","muted")
        form.addRow(hint)
        f.field(form, "local_http", "Разрешаю локальный адрес для этой проверки HTTP")
        f.field(
            form,
            "tool",
            "MCP · чтение",
            {v: v or "Выберите инструмент" for v in ["", *meta["tools"], c["tool"]]},
        )
        f.field(form, "arguments", "Аргументы MCP · JSON").setText(
            json.dumps(c["arguments"], ensure_ascii=False)
        )
        f.field(form, "field", "Путь к значению")
        f.field(form, "unit", "Единица")
        self.ident = []
        for key, title in (
            ("sku", "Артикул"),
            ("currency", "Валюта"),
            ("variant", "Вариант"),
            ("package", "Комплектация"),
            ("shipping", "Доставка"),
            ("price_type", "Тип цены"),
        ):
            w = QLineEdit(c["identity"].get(key, ""))
            form.addRow(title, w)
            self.ident.append((key, w))

        def provider(*_, form=form):
            key = source.currentData()
            form.setRowVisible(browse,key in ("local_folder","local_file"))
            form.setRowVisible(hint,key in ("local_folder","local_file"))
            for name, allowed in {
                "endpoint": "github json rss price http memory local_folder local_file",
                "tool": "mcp",
                "arguments": "mcp",
                "local_http": "http",
                "unit": "json mcp",
                "field": "json mcp price",
            }.items():
                form.setRowVisible(f.widgets[name], key in allowed.split())
            for _, w in self.ident:
                form.setRowVisible(w, key in ("price", "json", "mcp"))
            form.setRowVisible(
                sections,
                key
                in (
                    "morning",
                    "evening",
                    "week",
                    "tomorrow",
                    "tasks",
                    "deadlines",
                    "overdue",
                    "suggestions",
                    "calendar",
                ),
            )

        source.currentIndexChanged.connect(provider)
        provider()
        form = self.step(
            "Условия",
            "Пустой список означает запуск без условий. Для доступности введите true или false. Отсутствие значения считается ошибкой.",
        )
        f.field(form, "logic", "Объединить", {"and": "Все условия (И)", "or": "Любое (ИЛИ)"})
        self.rules = []
        for i in range(8 if advanced else max(1, len(c["conditions"]))):
            rule = c["conditions"][i] if i < len(c["conditions"]) else {}
            row = QHBoxLayout()
            op = combo({"": "Без условия", **OPS}, rule.get("op", ""))
            target = rule.get("target")
            value = QLineEdit(
                ""
                if target is None
                else str(target).lower()
                if isinstance(target, bool)
                else str(target)
            )
            value.setPlaceholderText("Значение")
            field = QLineEdit(rule.get("field", "value"))
            row.addWidget(field)
            row.addWidget(op)
            row.addWidget(value)
            self.rules.append((field, op, value))
            form.addRow(f"Условие {i + 1}", row)
        form = self.step(
            "Действие и разрешения",
            "Уровень 1 — чтение. Уровень 2 — предложения. Уровень 3 разрешает создание одной локальной задачи с заданным текстом. Агент получает только результат и не может менять права.",
        )
        f.field(form, "action", "Действие", ACTIONS)
        f.field(form, "agent", "Агент", {v: v for v in meta["agents"] + [c["agent"]]})
        f.field(
            form,
            "autonomy",
            "Автономность",
            {1: "1 · Наблюдение", 2: "2 · Предложения", 3: "3 · Разрешённые действия"},
        )
        if advanced:
            f.field(form, "memory_query", "Контекст памяти").setPlaceholderText(
                "Только для агента · необязательная поисковая фраза"
            )
            self.skill_boxes = []
            for i in range(4):
                skill = combo(
                    {"": "Автовыбор" if i == 0 else "—", **{s: s for s in meta["skills"]}},
                    (c["skills"] + [""] * 4)[i],
                )
                form.addRow(f"Навык {i + 1}", skill)
                self.skill_boxes.append(skill)
            form = self.step(
                "Лимиты исполнения",
                "Фоновая модель обрабатывает один ограниченный запрос. Приоритет остаётся за интерактивным диалогом.",
            )
            for key, title, lo, hi in (
                ("timeout", "Таймаут, с", 1, 300),
                ("retries", "Повторы чтения", 0, 3),
                ("max_calls", "Вызовы LLM", 0, 1),
                ("max_tools", "Вызовы инструментов", 0, 2),
                ("tokens", "Токены ответа", 64, 2048),
                ("priority", "Приоритет", 0, 5),
            ):
                f.field(form, key, title, limits=(lo, hi))
        form = self.step(
            "Уведомления",
            "Telegram доставляет сообщения через общую очередь. Тихие часы и лимиты задаются в настройках раздела.",
        )
        f.field(form, "mode", "Когда сообщать", MODES)
        f.field(form, "baseline", "Первый результат только для сравнения")
        f.field(form, "delta", "Порог изменения")
        f.field(form, "cooldown", "Пауза, мин", limits=(0, 525600))
        f.field(form, "importance", "Важность", {1: "Обычная", 2: "Важная", 3: "Срочная"})
        f.checks(form, "channels", "Каналы", CHANNELS)
        f.field(
            form,
            "recipient",
            "Получатель",
            {"": "Без Telegram", **{str(i): str(i) for i in meta["recipients"]}},
        )
        form = self.step(
            "Проверка и активация",
            "Проверьте доступ к данным, действие и адрес доставки. После активации Core начнёт выполнять задание самостоятельно.",
        )
        self.summary = QPlainTextEdit()
        self.summary.setReadOnly(True)
        self.summary.setMinimumHeight(300)
        form.addRow(self.summary)
        self.feedback = label("", "muted")
        layout.addWidget(self.feedback)
        row = line(layout)
        row.addWidget(button("Отмена", self.reject))
        row.addStretch()
        self.back = button("Назад", lambda: self.show_step(self.stack.currentIndex() - 1))
        row.addWidget(self.back)
        row.addWidget(button("В черновики", self.draft))
        self.next = button("Далее", self.advance, True)
        row.addWidget(self.next)
        self.show_step(0)

    def step(self, title, help_text):
        self.steps.append(title)
        area, body = scroll()
        card = Card()
        card.body.addWidget(label(help_text, "muted"))
        form = QFormLayout()
        form.setVerticalSpacing(12)
        form.setHorizontalSpacing(18)
        card.body.addLayout(form)
        body.addWidget(card)
        body.addStretch()
        self.stack.addWidget(area)
        return form

    def show_step(self, i):
        self.stack.setCurrentIndex(i)
        self.heading.setText(f"{i + 1} / {len(self.steps)}    {self.steps[i]}")
        self.back.setEnabled(i > 0)
        self.next.setText(
            "Активировать"
            if i == len(self.steps) - 1
            else "Проверить"
            if i == len(self.steps) - 2
            else "Далее"
        )
        self.feedback.clear()

    def payload(self):
        d = self.f.payload()
        d["at"] = d["at"] if d["schedule"] == "once" else None
        if d["schedule"] != "event":
            d["event"] = None
        if d["source"] != "http":
            d["local_http"] = False
        d["arguments"] = json.loads(d["arguments"] or "{}") if d["source"] == "mcp" else {}
        if d["source"] != "mcp":
            d["tool"] = ""
        d["identity"] = (
            {k: w.text() for k, w in self.ident if w.text()}
            if d["source"] in ("price", "json", "mcp")
            else {}
        )
        if self.advanced:
            d["skills"] = [w.currentData() for w in self.skill_boxes if w.currentData()]
        d["conditions"] = []
        for field, op, value in self.rules:
            if op.currentData():
                target = value.text()
                with contextlib.suppress(ValueError):
                    target = json.loads(target or "null")
                d["conditions"].append(
                    {"field": field.text(), "op": op.currentData(), "target": target}
                )
        return Automation.model_validate(d).model_dump(mode="json")

    def draft(self):
        try:
            d = self.payload()
        except ValueError as exc:
            self.failed(exc)
            return
        if (
            self.aid
            and QMessageBox.question(
                self, "Черновик", "Сохранить без активации и отключить расписание?"
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        self.page.work(
            lambda: self.page.client.request(
                "POST", "/automations", json={"config": d, "id": self.aid, "active": False}
            ),
            self.saved,
            self.failed,
        )

    def advance(self):
        i = self.stack.currentIndex()
        if i < len(self.steps) - 2:
            self.show_step(i + 1)
            return
        try:
            d = self.payload()
        except ValueError as exc:
            self.failed(exc)
            return
        self.next.setEnabled(False)
        self.back.setEnabled(False)
        self.feedback.setText("Проверяю параметры в Core…")
        if i == len(self.steps) - 2:
            self.page.work(
                lambda: self.page.client.request("POST", "/automations/preview", json=d),
                self.review,
                self.failed,
            )
        else:
            self.page.work(
                lambda: self.page.client.request(
                    "POST", "/automations", json={"config": d, "id": self.aid, "confirmed": True}
                ),
                self.saved,
                self.failed,
            )

    def saved(self, _):
        self.page.refresh()
        self.accept()

    def failed(self, error):
        self.feedback.setText(error_text(error))
        self.next.setEnabled(True)
        self.back.setEnabled(True)

    def review(self, result):
        c = result["config"]
        conditions = (" И " if c["logic"] == "and" else " ИЛИ ").join(
            f"{r['field']} {OPS[r['op']]} {r['target'] if r['target'] is not None else ''}"
            for r in c["conditions"]
        )
        self.summary.setPlainText(
            "\n".join(
                [
                    c["name"],
                    c["instruction"],
                    period(c) + " · " + c["timezone"],
                    "Ближайший запуск · " + local_datetime(result["next_at"]),
                    "Источник · " + LABELS[c["source"]] + " " + c["endpoint"] + " " + c["tool"],
                    "Разделы · " + ", ".join(c["sections"])
                    if c["source"] in ("morning", "evening", "tasks", "week", "tomorrow")
                    else "",
                    "Параметры · " + json.dumps(c["arguments"] or c["identity"], ensure_ascii=False)
                    if c["arguments"] or c["identity"]
                    else "",
                    "Чтение памяти · " + c["memory_query"] if c["memory_query"] else "",
                    "Условия · " + (conditions or "без ограничений"),
                    ACTIONS[c["action"]] + f" · {c['agent']} · уровень {c['autonomy']}",
                    MODES[c["mode"]]
                    + " · "
                    + ", ".join(CHANNELS[ch] for ch in c["channels"])
                    + " "
                    + c["recipient"],
                    f"До {c['timeout']} с · {c['max_tools']} инструментов · {c['max_calls']} вызовов LLM",
                    "Разрешён локальный HTTP" if c["local_http"] else "",
                ]
            )
        )
        self.next.setEnabled(True)
        self.show_step(len(self.steps) - 1)


class AutomationPage(BasePage):
    def __init__(self, client, theme):
        super().__init__(client, theme, "Автоматизации", "Персональный проактивный ассистент")
        self.data = {}
        self.busy = False
        self.actions.addWidget(self.button("Обновить", "refresh", self.refresh))
        self.actions.addWidget(self.button("Создать", "plus", self.create, kind="primary"))
        self.tabs = QTabBar()
        self.tabs.setExpanding(False)
        self.tabs.setUsesScrollButtons(True)
        for tab in (
            "Обзор",
            "Задания",
            "Расписание",
            "История",
            "Шаблоны",
            "Уведомления",
            "Настройки",
        ):
            self.tabs.addTab(tab)
        self.tabs.currentChanged.connect(self.render)
        self.layout.addWidget(self.tabs)
        self.area = None
        self.hint = label("Загрузка…", "muted")
        self.layout.addWidget(self.hint)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.auto_refresh)
        self.timer.start(12000)

    def poll(self):
        def show(items):
            for item in items:
                channels = json.loads(item["channels"])
                if "tray" in channels or not self.window().isVisible():
                    self.window().tray.showMessage("Second Mind", item["body"][:320])
                elif "desktop" in channels:
                    self.window().statusBar().showMessage(
                        item["body"].replace("\n", " · ")[:180], 12000
                    )

        self.work(
            lambda: self.client.request("POST", "/notifications/pop", timeout=4),
            show,
            lambda _: None,
        )

    def auto_refresh(self):
        if self.isVisible() and self.tabs.currentIndex() not in (4, 6) and not self.busy:
            self.refresh()

    def refresh(self):
        self.busy = True
        self.work(lambda: self.client.request("GET", "/automations"), self.loaded, self.failed)

    def failed(self, error):
        self.busy = False
        self.hint.setText(error_text(error))

    def loaded(self, data):
        self.busy = False
        if not isinstance(data, dict) or "items" not in data:
            return
        self.data = data
        self.render(keep=True)

    def create(self):
        if not self.data:
            self.refresh()
            return
        self.tabs.setCurrentIndex(4)

    def wizard(self, config, aid=None, advanced=False):
        if "timezone" not in config:
            config = {**config, "timezone": self.data["settings"]["timezone"]}
        dlg = Builder(self, config, aid, advanced)
        dlg.exec()

    def parse(self):
        query = self.query.text().strip()
        if not query:
            return
        self.hint.setText("Разбираю поручение…")
        self.work(
            lambda: self.client.request(
                "POST", "/automations/parse", json={"query": query}, timeout=120
            ),
            lambda c: self.wizard(c, advanced=True),
            self.failed,
        )

    def control(self, r, action):
        if (
            action in ("delete", "resume")
            and QMessageBox.question(
                self,
                "Автоматизации",
                (
                    "Удалить задание и историю"
                    if action == "delete"
                    else "Активировать с сохранёнными разрешениями"
                )
                + f" «{r['config']['name']}»?",
            )
            != QMessageBox.StandardButton.Yes
        ):
            return

        def done(result):
            if action == "check":
                QMessageBox.information(
                    self,
                    "Проверка",
                    "Параметры проверены. Следующий запуск · " + local_datetime(result["next_at"]),
                )
            self.refresh()
            if action == "run":
                QTimer.singleShot(1000, self.refresh)

        self.work(
            lambda: self.client.request(
                "POST",
                f"/automations/{r['id']}/control",
                json={"action": action, "confirmed": True},
            ),
            done,
            self.failed,
        )

    def menu(self, r, w):
        menu = QMenu(self)
        menu.addAction("Редактировать", lambda: self.wizard(r["config"], r["id"], True))
        for key, title in (
            ("clone", "Клонировать"),
            ("check", "Проверить конфигурацию"),
            ("pause", "Приостановить") if r["status"] == "active" else ("resume", "Возобновить"),
            ("archive", "Архивировать"),
            ("delete", "Удалить…"),
        ):
            menu.addAction(title, lambda checked=False, action=key: self.control(r, action))
        menu.addAction("История запусков", lambda: self.view_history(r))
        menu.exec(w.mapToGlobal(w.rect().bottomLeft()))

    def view_history(self, r):
        self.work(
            lambda: self.client.request("GET", "/automations/history", params={"id": r["id"]}),
            lambda rows: self.details(
                r["config"]["name"],
                "\n\n".join(
                    local_datetime(x["started_at"])
                    + " · "
                    + STATUS.get(x["status"], "")
                    + "\n"
                    + str(x["result"] or "—")
                    for x in rows
                )
                or "Запусков пока нет",
            ),
        )

    def details(self, title, text):
        dlg = QDialog(self)
        dlg.resize(670, 470)
        dlg.setWindowTitle(title)
        layout = QVBoxLayout(dlg)
        content = QPlainTextEdit()
        content.setReadOnly(True)
        content.setPlainText(text)
        layout.addWidget(content)
        layout.addWidget(button("Закрыть", dlg.accept))
        dlg.exec()

    def item(self, r, compact=False):
        c = r["config"]
        card = Card(padding=14)
        top = line(card.body)
        icon = label("")
        symbol = {
            "morning": "skills",
            "evening": "assistant",
            "disk": "storage",
            "backup": "storage",
            "github": "updates",
            "calendar": "calendar",
            "week": "calendar",
            "cpu": "models",
            "tasks": "tasks",
            "outbox": "telegram",
        }.get(c["source"], "automations")
        icon.setPixmap(svg_icon(symbol, self.theme.palette.accent).pixmap(24, 24))
        top.addWidget(icon)
        captions = QVBoxLayout()
        captions.setSpacing(3)
        captions.addWidget(label(c["name"], "title"))
        captions.addWidget(label(period(c) + "   ·   " + c["timezone"], "muted"))
        top.addLayout(captions, 1)
        state = r.get("execution") or r["status"]
        pill = StatusPill()
        pill.set_status(
            STATUS.get(state, state),
            "success"
            if state == "active"
            else "warning"
            if state in ("attention", "error")
            else "neutral",
            self.theme.palette,
        )
        top.addWidget(pill)
        if state in ("active", "paused"):
            toggle = button(
                "Ⅱ" if state == "active" else "▶",
                lambda: self.control(r, "pause" if state == "active" else "resume"),
            )
            toggle.setToolTip("Приостановить" if state == "active" else "Возобновить")
            toggle.setAccessibleName(toggle.toolTip())
            top.addWidget(toggle)
        if r.get("execution"):
            top.addWidget(button("Отменить", lambda: self.control(r, "cancel")))
        elif r["status"] not in ("draft", "archived"):
            top.addWidget(button("Запустить сейчас", lambda: self.control(r, "run")))
        else:
            top.addWidget(button("Настроить", lambda: self.wizard(c, r["id"], True)))
        more = button("•••", lambda: self.menu(r, more))
        top.addWidget(more)
        if not compact:
            card.body.addWidget(
                label(
                    (c["description"] or LABELS[c["source"]])
                    + f"   ·   Агент {c['agent']}   ·   Ошибок {r['failures']}",
                    "muted",
                )
            )
            card.body.addWidget(
                label(
                    "Последний запуск · "
                    + local_datetime(r["last_at"])
                    + "    "
                    + (r["last_result"] or "").replace("\n", " ")[:170]
                )
            )
        lower = line(card.body)
        lower.addWidget(label("Следующий запуск", "muted"))
        lower.addStretch()
        lower.addWidget(label(local_datetime(r["next_at"]) if r["status"] == "active" else "—"))
        self.body.addWidget(card)

    def history(self, rows, compact=False):
        if not rows:
            self.body.addWidget(label("Запусков пока нет", "muted"))
            return
        card = Card()
        for r in rows:
            row = line(card.body)
            icon = label("✓" if r["status"] == "completed" else "•")
            icon.setStyleSheet(
                "font-size:18px;color:"
                + (
                    self.theme.palette.success
                    if r["status"] == "completed"
                    else self.theme.palette.warning
                )
            )
            row.addWidget(icon)
            info = QVBoxLayout()
            info.addWidget(label(r["name"], "title"))
            info.addWidget(
                label((r["result"] or STATUS[r["status"]]).replace("\n", " ")[:120], "muted")
            )
            row.addLayout(info, 1)
            row.addWidget(label(local_datetime(r["started_at"] or r["created_at"]), "muted"))
            if not compact:
                row.addWidget(label(STATUS.get(r["status"], r["status"])))
            row.addWidget(button("Подробнее", partial(self.run_details, r)))
        self.body.addWidget(card)

    def run_details(self, r):
        d = json.loads(r["details"])
        text = [
            local_datetime(r["started_at"]) + " — " + local_datetime(r["finished_at"]),
            str(r["result"] or "—"),
            "Триггер · " + STATUS.get(r["trigger"], EVENTS.get(r["trigger"], "—")),
            "Доставка · " + STATUS.get(r["delivery"], local_datetime(r["sent_at"])),
            f"Длительность {r['duration_ms']} мс · LLM {r['calls']} · {r['tokens']} токенов",
        ]
        for key, title in (
            ("source", "Источник"),
            ("endpoint", "Адрес"),
            ("agent", "Агент"),
            ("skills", "Навыки"),
            ("tools", "Инструменты"),
            ("actions", "Действия"),
            ("conditions", "Условия"),
            ("matched", "Совпадение"),
            ("previous", "Ранее"),
            ("current", "Сейчас"),
            ("source_ms", "Получение, мс"),
            ("inference_ms", "Модель, мс"),
        ):
            if key in d:
                text.append(title + " · " + str(d[key]))
        self.details(r["name"], "\n\n".join(text))

    def notice(self, n, action):
        self.work(
            lambda: self.client.request(
                "POST", "/notifications/" + n["id"], json={"action": action}
            ),
            lambda _: self.refresh(),
        )

    def render(self, *_, keep=False):
        if not self.data:
            return
        old = self.area.verticalScrollBar().value() if keep and self.area else 0
        if self.area:
            self.layout.removeWidget(self.area)
            self.area.deleteLater()
        self.area, self.body = scroll()
        self.layout.insertWidget(2, self.area, 1)
        disabled = not self.data["settings"]["enabled"]
        self.hint.setText(
            ("Автоматизации отключены. " if disabled else "")
            + "Для запуска нужен работающий Core. Во сне и при выключенном ПК задания могут быть пропущены."
        )
        i = self.tabs.currentIndex()
        items = self.data["items"]
        active = [r for r in items if r["status"] == "active"]
        m = self.data["metrics"]
        if i == 0:
            row = line(self.body)
            total = m["completed"] + m["failed"]
            for title, symbol, value, detail in (
                ("Активные задания", "automations", m["active"], f"В очереди · {m['pending']}"),
                ("Выполнено сегодня", "tasks", m["completed"], f"Ошибок · {m['failed']}"),
                (
                    "Успешность",
                    "shield",
                    f"{m['completed'] / total:.0%}" if total else "—",
                    "За сегодня",
                ),
                (
                    "Следующий запуск",
                    "calendar",
                    local_datetime(m["upcoming"])[-5:],
                    local_datetime(m["upcoming"])[:10],
                ),
            ):
                metric = MetricCard(title, symbol)
                metric.set_value(str(value), detail)
                row.addWidget(metric, 1)
            self.body.addWidget(label("Активные задания", "title"))
            if not active:
                self.body.addWidget(
                    label("Нет активных заданий. Выберите шаблон или опишите поручение.")
                )
            for r in active[:4]:
                self.item(r, True)
            if len(active) > 4:
                self.body.addWidget(
                    button("Показать все задания", lambda: self.tabs.setCurrentIndex(1))
                )
            self.body.addWidget(label("Последние выполнения", "title"))
            self.history(self.data["history"][:3], True)
        elif i in (1, 2):
            rows = items if i == 1 else [r for r in active if r["next_at"]]
            self.body.addWidget(
                label("Все задания" if i == 1 else "Ближайшие запуски · местное время", "title")
            )
            if not rows:
                self.body.addWidget(label("Нет заданий для отображения", "muted"))
            for r in rows:
                self.item(r, i == 2)
        elif i == 3:
            self.history(self.data["history"])
        elif i == 4:
            self.body.addWidget(label("Создать из поручения", "title"))
            row = line(self.body)
            self.query = QLineEdit()
            self.query.setPlaceholderText("Каждый будний день в 9 утра присылай список задач")
            self.query.returnPressed.connect(self.parse)
            row.addWidget(self.query, 1)
            row.addWidget(button("Разобрать", self.parse, True))
            row.addWidget(
                button("Расширенный режим", lambda: self.wizard(preset("reminder"), advanced=True))
            )
            self.body.addWidget(label("Готовые сценарии · отключены до активации", "title"))
            for key, title in LABELS.items():
                card = Card(padding=10)
                row = line(card.body)
                row.addWidget(label(title, "title"), 1)
                row.addWidget(
                    label(
                        "Требуется источник"
                        if key in ("rss", "price", "json", "http", "mcp", "memory", "calendar")
                        else "Настраиваемое расписание",
                        "muted",
                    )
                )
                row.addWidget(button("Настроить", partial(self.wizard, preset(key))))
                self.body.addWidget(card)
        elif i == 5:
            if not self.data["notifications"]:
                self.body.addWidget(label("Новых уведомлений нет"))
            for n in self.data["notifications"]:
                card = Card()
                card.body.addWidget(label(n["body"]))
                row = line(card.body)
                row.addWidget(
                    label(
                        local_datetime(n["created_at"])
                        + " · "
                        + STATUS.get(n["telegram_status"], "Центр")
                        + f" · ×{n['merged']}",
                        "muted",
                    ),
                    1,
                )
                if not n["is_read"]:
                    row.addWidget(button("Прочитано", partial(self.notice, n, "read")))
                row.addWidget(button("В архив", partial(self.notice, n, "archive")))
                self.body.addWidget(card)
        else:
            self.settings_form()
        self.body.addStretch()
        if old:
            QTimer.singleShot(0, lambda: self.area.verticalScrollBar().setValue(old))

    def settings_form(self):
        card = Card()
        f = Fields(self.data["settings"])
        form = QFormLayout()
        card.body.addLayout(form)
        f.field(form, "enabled", "Выполнять автоматизации")
        f.field(form, "suggestions", "Разрешить проактивные предложения")
        f.field(form, "timezone", "Часовой пояс")
        for key, title in (
            ("start", "Работа с"),
            ("end", "Работа до"),
            ("quiet_start", "Тишина с"),
            ("quiet_end", "Тишина до"),
        ):
            f.field(form, key, title + " · ЧЧ:ММ")
        f.field(form, "urgent_override", "Срочные уведомления в тихие часы")
        f.checks(form, "channels", "Каналы", CHANNELS)
        for key, title, lo, hi in (
            ("importance", "Минимальная важность", 1, 3),
            ("hourly", "Сообщений в час", 1, 100),
            ("spacing", "Пауза между сообщениями, с", 0, 3600),
            ("network", "Сетевых заданий одновременно", 1, 6),
            ("llm_hourly", "Фоновых вызовов LLM в час", 0, 60),
            ("min_minutes", "Минимальный интервал, мин", 1, 1440),
            ("cpu_limit", "Предел CPU, %", 1, 100),
            ("ram_limit", "Предел RAM, %", 1, 100),
            ("retention", "Хранить историю, дней", 1, 365),
        ):
            f.field(form, key, title, limits=(lo, hi))
        f.field(
            form,
            "model_failure",
            "Без модели",
            {"fallback": "Показать исходные данные", "fail": "Завершить с ошибкой"},
        )

        def save():
            try:
                opts = Options.model_validate(f.payload()).model_dump()
            except ValueError as exc:
                self.failed(exc)
                return
            self.work(
                lambda: self.client.request("PUT", "/automations/settings", json=opts),
                lambda _: self.refresh(),
                self.failed,
            )

        card.body.addWidget(button("Сохранить настройки", save, True))
        self.body.addWidget(card)
