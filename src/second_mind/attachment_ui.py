"""Qt views use the same Core API and worker pool as the surrounding page."""

import base64
import json
from pathlib import Path
from urllib.parse import quote

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

MODES = {
    "auto": "Авто",
    "ocr": "Только OCR",
    "vision": "Только Vision",
    "both": "OCR + Vision",
    "save": "Только сохранить",
}
STATES = {
    "received": "Получено",
    "checking": "Проверка",
    "queued": "В очереди",
    "processing": "Обработка",
    "recognized": "Распознано",
    "analyzed": "Готово",
    "failed": "Ошибка",
    "partial": "Частично",
    "cancelled": "Отменено",
}


def combo(options):
    box = QComboBox()
    for value, label in options.items():
        box.addItem(label, value)
    return box


def button(text, slot, kind="secondary"):
    b = QPushButton(text)
    b.setProperty("kind", kind)
    b.setAutoDefault(False)
    b.clicked.connect(slot)
    return b


def line(layout):
    row = QHBoxLayout()
    layout.addLayout(row)
    return row


def label(text):
    item = QLabel()
    item.setTextFormat(Qt.TextFormat.PlainText)
    item.setText(text)
    item.setWordWrap(True)
    return item


class Panel(QDialog):
    def __init__(self, parent, title):
        super().__init__(parent)
        self.owner = parent
        self.setWindowTitle(title)
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(22, 20, 22, 20)
        self.body.setSpacing(14)
        self.status = label("")
        self.status.setProperty("role", "muted")

    def call(self, method, path, success, **kwargs):
        self.owner.work(
            lambda: self.owner.client.request(method, path, timeout=900, **kwargs),
            success,
            self.status.setText,
        )


class VisionSettings(Panel):
    def __init__(self, parent):
        super().__init__(parent, "Модели ИИ · Зрение и распознавание")
        self.resize(800, 620)
        self.fields = {}
        self.tabs = QTabWidget()
        self.body.addWidget(self.tabs)
        self.body.addWidget(self.status)
        self.status.setText("Проверяю локальные модели…")
        self.call("GET", "/multimodal", self.loaded)

    def loaded(self, data):
        def tab(name, description):
            page = QWidget()
            self.tabs.addTab(page, name)
            form = QFormLayout(page)
            form.setSpacing(14)
            form.setContentsMargins(20, 20, 20, 20)
            form.addRow(label(description))
            return form

        def add(form, key, name, choices):
            current = data["settings"][key]
            if isinstance(choices, dict):
                widget = combo(choices)
                widget.setCurrentIndex(max(0, widget.findData(current)))
            else:
                widget = QSpinBox()
                widget.setRange(*choices)
                widget.setValue(current)
            form.addRow(name, widget)
            self.fields[key] = widget

        choices = {None: "Отключена · использовать OCR"}
        for item in data["models"]:
            if item["vision"]:
                choices[item["id"]] = item["id"] + " · " + item["status"]
        if selected := data["settings"]["vision_model"]:
            choices.setdefault(selected, selected + " · недоступна")
        form = tab(
            "Vision",
            "В Bionic или LM Studio установите VLM, например Qwen3-VL-4B-Instruct Q4, и включите локальный сервер. Показаны модели с заявленной поддержкой изображений.",
        )
        add(form, "vision_model", "Модель", choices)
        add(form, "vision_edge", "Длинная сторона, пикс.", (512, 3072))
        add(form, "max_images", "Вложений за запрос", (1, 8))
        add(form, "timeout", "Таймаут этапа, с", (10, 600))
        form.addRow(button("Сохранить и проверить изображение", lambda: self.save(True)))
        for item in data["tests"][:3]:
            form.addRow(
                label(
                    f"{item['model']} · {item['checked'][:19]} · {item['error'] or 'Тест пройден'}\n{item['timing']}"
                )
            )
        ocr = data["ocr"]
        form = tab(
            "OCR и PDF",
            f"Встроенный {ocr['version']}  ·  {', '.join(ocr['languages'])}  ·  Контрольные суммы проверены. Обновляется с приложением.",
        )
        add(
            form,
            "language",
            "Языки",
            {"rus+eng": "Русский + английский", "rus": "Русский", "eng": "Английский"},
        )
        add(
            form,
            "quality",
            "Подготовка",
            {"normal": "Автоконтраст", "clean": "Удаление шума", "binary": "Бинаризация"},
        )
        add(form, "pdf_dpi", "Сканирование PDF, DPI", (96, 300))
        add(form, "max_pages", "Лимит страниц", (1, 500))
        form.addRow(button("Проверить OCR на файле", self.test))
        form = tab(
            "Хранение",
            "Временные материалы не включаются в поиск по базе знаний. Добавление в память создаёт постоянный документ.",
        )
        add(form, "mode", "Режим обработки", MODES)
        add(
            form,
            "retention",
            "Хранение",
            {
                "dialog": "Только текущий диалог",
                "original": "Оригинал и результаты",
                "results": "Только результаты",
                "knowledge": "В базу знаний",
            },
        )
        add(form, "ttl_days", "Срок временных файлов, дней", (1, 3650))
        form = tab(
            "Ресурсы",
            f"Свободно RAM · {data['resources']['ram_mb']} МиБ. VRAM · {str(data['resources']['vram_mb']) + ' МиБ' if data['resources']['vram_mb'] is not None else 'нет данных'}. Тяжёлые запросы выполняются по очереди. Сторонние модели не выгружаются.",
        )
        add(
            form,
            "strategy",
            "Стратегия",
            {
                "balanced": "Сбалансированная",
                "economy": "Экономная",
                "manual": "Ручная загрузка Vision",
            },
        )
        add(form, "min_ram_mb", "Резерв RAM, МиБ", (256, 32768))
        for item in data["models"][:6]:
            form.addRow(label(f"{item['kind']}  ·  {item['id']}  ·  {item['status']}"))
        form.addRow(
            label("Whisper  ·  " + data["speech"]["model"] + "  ·  " + data["speech"]["device"])
        )
        self.status.setText(
            "Runtime доступен"
            if data["models"]
            else "Runtime недоступен или нет моделей. OCR работает автономно."
        )
        self.body.addWidget(button("Сохранить настройки", lambda: self.save(False), "primary"))

    def save(self, test):
        values = {
            k: w.currentData() if isinstance(w, QComboBox) else w.value()
            for k, w in self.fields.items()
        }

        def saved(_):
            self.status.setText("Сохранено")
            if test:
                self.status.setText("Проверяю цвета контрольного изображения…")
                self.call(
                    "POST",
                    "/multimodal/test",
                    lambda r: self.status.setText(
                        "Проверка пройдена. Несколько изображений · "
                        + ("да" if r["multiple"] else "не подтверждено")
                    ),
                )

        self.call("PATCH", "/settings", saved, json={"multimodal": values})

    def test(self):
        path = QFileDialog.getOpenFileName(self, "Проверить сохранённые настройки")[0]
        if path:

            def check():
                p = Path(path)
                client = self.owner.client
                key = client.request(
                    "POST", "/attachments", files={"file": (p.name, p.read_bytes())}
                )["id"]
                client.request(
                    "POST",
                    "/attachments/" + key,
                    json={"action": "process", "mode": "ocr"},
                    timeout=600,
                )
                return key

            self.owner.work(check, lambda key: Center(self.owner, key).exec(), self.status.setText)


class Center(Panel):
    def __init__(self, parent, key=None):
        super().__init__(parent, "Second Mind · Вложения")
        self.resize(1150, 770)
        self.key = key
        self.item = {}
        self.pixmap = QPixmap()
        self.generation = 0
        top = line(self.body)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Поиск по названию, тексту OCR и описанию Vision")
        self.search.returnPressed.connect(self.refresh)
        self.archive = QCheckBox("Архив")
        self.archive.toggled.connect(self.refresh)
        top.addWidget(self.search, 1)
        self.filter = combo({"": "Все статусы", **STATES})
        self.filter.activated.connect(self.refresh)
        top.addWidget(self.filter)
        top.addWidget(self.archive)
        top.addWidget(button("Найти", self.refresh))
        top.addWidget(button("Добавить файл", self.upload, "primary"))
        splitter = QSplitter()
        self.body.addWidget(splitter, 1)
        self.list = QListWidget()
        self.list.setMinimumWidth(255)
        self.list.currentItemChanged.connect(self.choose)
        splitter.addWidget(self.list)
        content = QWidget()
        pane = QVBoxLayout(content)
        pane.setContentsMargins(16, 0, 2, 0)
        splitter.addWidget(content)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([280, 820])
        self.title = label("Вложения")
        self.title.setObjectName("sectionTitle")
        self.meta = label("Выберите файл слева")
        self.meta.setProperty("role", "muted")
        pane.addWidget(self.title)
        pane.addWidget(self.meta)
        nav = line(pane)
        self.history = QComboBox()
        self.history.activated.connect(lambda: self.load(1, self.history.currentData()))
        nav.addWidget(self.history, 1)
        nav.addWidget(label("Страница"))
        self.number = QSpinBox()
        self.number.setMinimum(1)
        self.number.valueChanged.connect(lambda n: self.load(n, self.history.currentData()))
        nav.addWidget(self.number)
        self.preview = QLabel()
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.setMinimumHeight(155)
        self.preview.setMaximumHeight(270)
        self.preview.setStyleSheet("background:rgba(100,100,130,0.12);border-radius:10px")
        pane.addWidget(self.preview)
        self.tabs = QTabWidget()
        pane.addWidget(self.tabs, 1)
        self.texts = []
        for title in ["Текст / OCR", "Vision", "Таблицы", "Чанки", "Связи"]:
            viewer = QPlainTextEdit()
            viewer.setReadOnly(True)
            self.tabs.addTab(viewer, title)
            self.texts.append(viewer)
        self.words = QListWidget()
        self.words.currentRowChanged.connect(self.highlight)
        self.tabs.addTab(self.words, "Блоки OCR")
        bar = line(pane)
        self.mode = combo(MODES)
        bar.addWidget(self.mode)
        for text, op in [
            ("Анализ", "process"),
            ("Повторить", "repeat"),
            ("Отменить", "cancel"),
            ("В память / индекс", "index"),
        ]:
            bar.addWidget(button(text, lambda _, a=op: self.action(a)))
        bar = line(pane)
        for text, slot in [
            ("Оригинал", self.original),
            ("Область", self.region),
            ("Связать", self.link),
            ("Экспорт", self.export),
            ("Архив ↔", lambda: self.action("restore" if self.archive.isChecked() else "archive")),
            ("Удалить", self.remove),
        ]:
            bar.addWidget(button(text, slot, "danger" if text == "Удалить" else "secondary"))
        self.body.addWidget(self.status)
        self.refresh()

    def upload(self):
        path = QFileDialog.getOpenFileName(self, "Добавить вложение")[0]
        if path:
            p = Path(path)
            if p.stat().st_size > 25 * 1024**2:
                self.status.setText("Файл больше 25 МиБ")
                return

            def ready(row):
                self.key = row["id"]
                self.filter.setCurrentIndex(0)
                self.archive.setChecked(False)
                self.search.clear()
                self.refresh()

            self.owner.work(
                lambda: self.owner.client.request(
                    "POST", "/attachments", files={"file": (p.name, p.read_bytes())}
                ),
                ready,
                self.status.setText,
            )

    def refresh(self):
        def show(rows):
            if selected_state := self.filter.currentData():
                rows = [r for r in rows if r["status"] == selected_state]
            self.list.clear()
            selected = 0
            for i, r in enumerate(rows):
                item = QListWidgetItem(
                    f"{r['filename']}\n{r['source']}  ·  {STATES.get(r['status'], r['status'])}  ·  {r['size'] / 1024:.1f} КБ"
                )
                item.setData(Qt.ItemDataRole.UserRole, r["id"])
                self.list.addItem(item)
                if self.key == r["id"]:
                    selected = i
            if rows:
                self.list.setCurrentRow(selected)
            else:
                self.key = None
                self.show_item({})

        self.call(
            "GET",
            f"/attachments?q={quote(self.search.text())}&archived={int(self.archive.isChecked())}",
            show,
        )

    def choose(self, item):
        if item:
            self.key = item.data(Qt.ItemDataRole.UserRole)
            self.load()

    def load(self, n=1, run=None):
        if not self.key:
            return
        self.generation += 1
        seq = self.generation
        self.call(
            "GET",
            f"/attachments/{self.key}?number={n}" + ("&run=" + run if run else ""),
            lambda row: self.show_item(row, run) if seq == self.generation else None,
        )

    def show_item(self, item, run=None):
        self.item = item
        page = item.get("page", {})
        details = page.get("details", {})
        self.title.setText(item.get("filename", "Нет вложений"))
        self.meta.setText(
            "  ·  ".join(
                str(x)
                for x in [
                    item.get("mime"),
                    item.get("source"),
                    {
                        "indexed": "В базе знаний",
                        "none": "Без индекса",
                        "indexing": "Индексация",
                        "failed": "Сбой индексации",
                    }.get(item.get("index_status")),
                    details.get("version"),
                    details.get("language"),
                    "Уверенность OCR " + str(details["confidence"]) + "%"
                    if "confidence" in details
                    else None,
                    "Проверьте символы" if details.get("uncertain") else None,
                ]
                if x
            )
        )
        self.history.clear()
        for h in item.get("history", []):
            self.history.addItem(
                h["started"][:19].replace("T", " ")
                + " UTC  ·  "
                + h["mode"]
                + "  ·  "
                + STATES.get(h["status"], h["status"]),
                h["id"],
            )
        if run:
            self.history.setCurrentIndex(self.history.findData(run))
        selected = next(
            (h for h in item.get("history", []) if h["id"] == self.history.currentData()), {}
        )
        self.number.blockSignals(True)
        self.number.setMaximum(max(1, selected.get("done") or 1))
        self.number.setValue(page.get("number", 1))
        self.number.blockSignals(False)
        self.status.setText(
            selected.get("error")
            or (
                "Обработано "
                + str(item.get("done") or 0)
                + " из "
                + str(item.get("total") or "—")
                + "  ·  "
                + str(item.get("sha256", ""))[:20]
            )
        )
        self.pixmap = QPixmap()
        self.pixmap.loadFromData(base64.b64decode(item.get("preview", "")))
        self.preview.setVisible(not self.pixmap.isNull())
        self.blocks = details.get("blocks", [])
        self.words.clear()
        self.words.addItems([f"{b['text']}   ·   {b['confidence']}%" for b in self.blocks])
        self.highlight(-1)
        self.texts[0].setPlainText(page.get("content", ""))
        self.texts[1].setPlainText(selected.get("vision") or "")
        self.texts[2].setPlainText(
            json.dumps(details.get("tables", []), ensure_ascii=False, indent=2)
        )
        self.texts[3].clear()
        self.texts[4].setPlainText(
            "\n".join(f"{r['kind']} · {r['title']}" for r in item.get("links", []))
        )
        if item.get("document_id"):
            self.call(
                "GET",
                "/documents/" + item["document_id"] + "/chunks",
                lambda rows: (
                    self.texts[3].setPlainText("\n\n".join(r["content"] for r in rows))
                    if item is self.item
                    else None
                ),
            )
        if (
            item.get("status") in ("queued", "processing", "recognized", "checking")
            and self.isVisible()
        ):
            QTimer.singleShot(900, self.load)

    def highlight(self, index):
        if self.pixmap.isNull():
            self.preview.clear()
            return
        pix = self.pixmap.copy()
        if 0 <= index < len(self.blocks):
            w, h = self.item["page"]["details"]["size"]
            a, b, c, d = self.blocks[index]["box"]
            painter = QPainter(pix)
            painter.setPen(QPen(QColor("#865fff"), 4))
            painter.drawRect(
                round(a * pix.width() / w),
                round(b * pix.height() / h),
                round((c - a) * pix.width() / w),
                round((d - b) * pix.height() / h),
            )
            painter.end()
        self.preview.setPixmap(
            pix.scaled(
                720,
                232,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )

    def action(self, op, **kwargs):
        if self.key:
            self.status.setText("Выполняется…")
            self.call(
                "POST",
                "/attachments/" + self.key,
                lambda _: self.refresh(),
                json=dict(action=op, mode=self.mode.currentData(), **kwargs),
            )
            if op in ("repeat", "process"):
                QTimer.singleShot(450, self.load)

    def region(self):
        if self.item.get("kind") != "image":
            self.status.setText("Выберите изображение")
            return
        value, ok = QInputDialog.getText(
            self, "Область изображения", "Пиксели после EXIF · слева, сверху, справа, снизу"
        )
        if ok:
            try:
                box = list(map(int, value.split(",")))
                if len(box) != 4:
                    raise ValueError
            except ValueError:
                self.status.setText("Нужны четыре целых числа через запятую")
                return
            self.action("process", region=box)

    def link(self):
        if not self.key:
            return
        types = {
            "Сущность": ("entities", "entity"),
            "Проект": ("projects", "project"),
            "Задача": ("tasks", "task"),
        }
        name, ok = QInputDialog.getItem(self, "Связать", "Тип", list(types), 0, False)
        if ok:
            path, kind = types[name]

            def pick(rows):
                if kind == "entity":
                    text = self.texts[0].toPlainText().casefold()
                    rows.sort(key=lambda r: r["name"].casefold() not in text)
                choices = [
                    (row.get("name") or row.get("title", "")) + " · " + row["id"][:8]
                    for row in rows
                ]
                if not rows:
                    self.status.setText("Нет доступных записей")
                    return
                selected, ok = QInputDialog.getItem(self, "Связать", "Запись", choices, 0, False)
                if ok:
                    self.action("link", kind=kind, target=rows[choices.index(selected)]["id"])

            self.call("GET", "/" + path, pick)

    def original(self):
        if not self.key:
            return

        def save(data):
            filename = QFileDialog.getSaveFileName(
                self, "Сохранить проверенный оригинал", "original.bin"
            )[0]
            if filename:
                Path(filename).write_bytes(base64.b64decode(data["data"]))

        self.call("GET", f"/attachments/{self.key}/original", save)

    def export(self):
        tab = self.tabs.currentIndex()
        if tab >= len(self.texts):
            return
        path = QFileDialog.getSaveFileName(
            self, "Экспорт текущей вкладки", "tables.json" if tab == 2 else "page.txt"
        )[0]
        if path:
            Path(path).write_text(self.texts[tab].toPlainText(), encoding="utf-8")

    def remove(self):
        if (
            self.key
            and QMessageBox.question(
                self, "Удалить вложение?", "Удалить оригинал, анализ и неиспользуемые индексы?"
            )
            == QMessageBox.StandardButton.Yes
        ):
            self.call("DELETE", "/attachments/" + self.key, lambda _: self.refresh())
