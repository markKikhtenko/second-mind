import asyncio
import io
import json
from datetime import UTC, datetime
from difflib import SequenceMatcher

import httpx
import openpyxl
import pytest
from aiogram.types import Chat, Message, PhotoSize, User
from docx import Document
from PIL import Image, ImageDraw, ImageFont
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from second_mind.automation_rules import Automation, Options
from second_mind.config import MultimodalSettings
from second_mind.perception import LIMIT, identify, ocr_info, picture
from second_mind.schemas import EntityCreate
from second_mind.tools import ToolContext


def sample(label="Ошибка MCU timeout 192.168.1.1", size=42, contrast=0, large=False):
    im = Image.new("RGB", (3000, 1500) if large else (1080, 180), "white")
    ImageDraw.Draw(im).text(
        (40, 48), label, font=ImageFont.truetype("arial.ttf", size), fill=(contrast,) * 3
    )
    return im


def dump(im, fmt="PNG"):
    f = io.BytesIO()
    im.save(f, format=fmt)
    return f.getvalue()


@pytest.mark.parametrize(
    "text,fmt,rotation,contrast,large",
    [
        ("Проверка соединения", "PNG", 0, 0, False),
        ("Connection failed", "JPEG", 0, 0, False),
        ("Ошибка MCU timeout", "PNG", 0, 0, False),
        ("MCU message timeout", "PNG", 0, 0, False),
        ("192.168.1.1  8080  255.255.255.0", "PNG", 0, 0, False),
        ("Ошибка сети 404", "PNG", 90, 0, False),
        ("Ошибка соединения", "PNG", 0, 190, False),
        ("OpenWrt status 502", "PNG", 0, 0, True),
    ],
)
def test_real_ocr(text, fmt, rotation, contrast, large):
    image = sample(text, 20 if large else 44, contrast, large).rotate(rotation, expand=True)
    data = dump(image, fmt)
    assert identify(data, "renamed.pdf")[0] == "image"
    got, details, _ = picture(Image.open(io.BytesIO(data)), MultimodalSettings())
    quality = SequenceMatcher(None, " ".join(text.split()), got).ratio()
    print(text, repr(got), quality, details["ocr_ms"])
    assert details["blocks"] and quality > 0.88
    assert "".join(filter(str.isdigit, text)) == "".join(filter(str.isdigit, got))


def test_grid():
    image = sample("Router                 123\nMonitor               567")
    _, details, _ = picture(image, MultimodalSettings())
    assert details["tables"][0]["method"] == "approximate"


def pdf(kinds):
    writer = PdfWriter()
    for kind in kinds:
        if kind == "scan":
            page = PdfReader(io.BytesIO(dump(sample(), "PDF"))).pages[0]
            writer.add_page(page)
        else:
            page = writer.add_blank_page(540, 200)
            page[NameObject("/Resources")] = DictionaryObject(
                {
                    NameObject("/Font"): DictionaryObject(
                        {
                            NameObject("/F1"): DictionaryObject(
                                {
                                    NameObject("/Type"): NameObject("/Font"),
                                    NameObject("/Subtype"): NameObject("/Type1"),
                                    NameObject("/BaseFont"): NameObject("/Helvetica"),
                                }
                            )
                        }
                    )
                }
            )
            stream = DecodedStreamObject()
            stream.set_data(b"BT /F1 20 Tf 40 90 Td (Second Mind text layer) Tj ET")
            page[NameObject("/Contents")] = writer._add_object(stream)
    f = io.BytesIO()
    writer.write(f)
    return f.getvalue()


@pytest.mark.parametrize("kinds", [["scan"], ["text"], ["text", "scan", "text"]])
async def test_pages(container, kinds):
    await container.db.initialize()
    m = container.attachments
    r = await m.receive("scan.bin", pdf(kinds))
    a = await m.process(r["id"])
    assert a["done"] == len(kinds)
    for i, kind in enumerate(kinds, 1):
        p = await m.page(r["id"], i)
        if kind == "scan":
            assert "192.168.1.1" in p["content"] and p["details"]["render_ms"]
        else:
            assert "text layer" in p["content"] and "ocr_ms" not in p["details"]


async def test_office(container):
    await container.db.initialize()
    m = container.attachments
    doc = Document()
    doc.add_heading("Devices", 1)
    doc.add_table(rows=1, cols=1).cell(0, 0).text = "router"
    doc.add_picture(io.BytesIO(dump(sample())))
    out = io.BytesIO()
    doc.save(out)
    item = await m.receive("wrong.png", out.getvalue())
    assert (await m.process(item["id"]))["done"] == 2
    assert "router" in (await m.page(item["id"]))["content"]
    assert "MCU" in (await m.page(item["id"], 2))["content"]
    book = openpyxl.Workbook()
    book.active.append(["host", 123, "=B1+1"])
    book.create_sheet("Лист").append(["NanoPi"])
    out = io.BytesIO()
    book.save(out)
    item = await m.receive("data.xlsx", out.getvalue())
    assert (await m.process(item["id"]))["done"] == 2
    cell = (await m.page(item["id"]))["details"]["tables"][0]["rows"][0][2]
    assert cell["state"] == "uncertain" and cell["formula"] == "=B1+1"
    assert "NanoPi" in (await m.page(item["id"], 2))["content"]


async def test_receipt_chat_cache_index_delete(container):
    await container.db.initialize()
    m = container.attachments
    container.settings.embedding_model = None
    container.settings.multimodal.vision_model = "local-vlm"

    async def offline(**kwargs):
        return []

    container.llm.list_models = offline
    data = dump(sample())
    a = await m.receive("../test.png", data)
    b = await m.receive("same", data)
    assert a["filename"] == "test.png" and a["sha256"] == b["sha256"]
    result = await container.chat.reply("Что за ошибка?", attachment_ids=[a["id"]])
    assert "192.168.1.1" in result.text
    assert not await container.documents.list()
    assert "cache_ms" in (await m.process(b["id"], mode="ocr"))["timings"]
    doc = await m.index(b["id"])
    assert (await container.documents.search_chunks("timeout", 10))[0]["document_id"] == doc["id"]
    await m.delete(b["id"])
    assert await m.original(a) == data and not await container.documents.list()
    await m.delete(a["id"])
    assert not m.path(a["sha256"]).exists()


async def test_control(container, monkeypatch):
    await container.db.initialize()
    opt = container.settings.multimodal
    opt.vision_model = "test-vlm"
    opt.max_images = 1
    replies = ["not a visual answer", "blue black yellow red", "visible interface"]

    def handle(request):
        if request.method == "GET":
            return httpx.Response(
                200, json={"models": [dict(key="test-vlm", type="vlm", status="loaded")]}
            )
        body = json.loads(request.content)
        assert "reasoning_effort" not in body and "tools" not in body
        assert body["messages"][1]["content"][1]["image_url"]["url"].startswith("data:image/")
        return httpx.Response(200, json={"choices": [{"message": {"content": replies.pop(0)}}]})

    container.llm.transport = httpx.MockTransport(handle)
    monkeypatch.setattr(
        "second_mind.vision.challenge", lambda: (b"mock", ["blue", "black", "yellow", "red"])
    )
    with pytest.raises(ValueError, match="контрольный"):
        await container.attachments.vision.analyze([], "", test=True)
    assert (await container.attachments.vision.analyze([b"mock"], "show"))[0] == "visible interface"


async def test_limits_security(container, monkeypatch):
    assert "5." in ocr_info()["version"]
    await container.agent_engine.initialize()
    m = container.attachments
    for data in (b"\x89PNG\x00", b"a" * (LIMIT + 1), b"PK\x00"):
        with pytest.raises(ValueError):
            await m.receive("test.png", data)
    key = (await m.receive("note.txt", b"line\npassword: hidden"))["id"]
    monkeypatch.setattr("second_mind.vision.resources", lambda: {"ram_mb": 1})
    with pytest.raises(ValueError, match="RAM"):
        await m.process(key)
    monkeypatch.undo()
    await m.process(key)
    assert "hidden" not in (await m.index(key))["extracted_text"]
    result = await container.tools.execute(
        "get_attachment", {"attachment_id": key}, ToolContext(transport="mcp", agent_id="personal")
    )
    assert result.get("requires_confirmation") and "data" not in result


async def test_resume(container):
    await container.db.initialize()
    m = container.attachments
    key = (await m.receive("a.pdf", pdf(["text", "scan", "text"])))["id"]
    saved = m._save_page

    async def stop(*args):
        await saved(*args)
        raise asyncio.CancelledError

    m._save_page = stop
    with pytest.raises(asyncio.CancelledError):
        await m.process(key)
    row = await m.get(key)
    assert row["done"] == 1 and row["status"] == "cancelled"
    m._save_page = saved
    final = await m.process(key)
    assert final["done"] == 3 and final["current_run"] == row["current_run"]


async def test_image_agent_and_injection(container):
    await container.agent_engine.initialize()
    container.settings.embedding_model = None
    key = (await container.attachments.receive("log.png", dump(sample())))["id"]
    calls = []

    async def complete(messages, tools):
        assert all(isinstance(m["content"], str) for m in messages if m["role"] == "user")
        assert "192.168.1.1" not in messages[0]["content"]
        if not calls:
            assert "192.168.1.1" in messages[-2]["content"]
        calls.append(tools)
        if len(calls) == 2:
            assert "create_task" in [s["function"]["name"] for s in tools]
        return {
            "tool_calls": [
                dict(
                    id="1", function=dict(name="create_task", arguments={"title": "Проверить сеть"})
                )
            ]
        }

    container.llm.complete = complete
    r = await container.chat.reply("Что за ошибка?", attachment_ids=[key])
    assert not r.tool_events[0].result["ok"]
    r = await container.chat.reply(
        "Создай задачу по скриншоту", attachment_ids=[key], conversation_id=r.conversation_id
    )
    assert r.tool_events[0].result["ok"]
    assert len(await container.db.fetch_all("SELECT * FROM tasks")) == 1


async def test_attachment_knowledge_roundtrip(container, tmp_path):
    await container.db.initialize()
    container.settings.embedding_model = None
    manager = container.attachments
    key = (await manager.receive("Router.png", dump(sample())))["id"]
    await manager.process(key)
    entity = await container.entities.create(EntityCreate(name="Router", entity_type="device"))
    await manager.link(key, "entity", entity["id"])
    doc = await manager.index(key)
    result = await container.memory_engine.retrieve("timeout", conversation_id="new-session")
    assert result["sources"][0]["provenance"]["attachment"] == key
    assert (await container.entities.get(entity["id"]))["documents"][0]["id"] == doc["id"]
    await container.storage.export_json(tmp_path / "export.json")
    backup = await container.storage.create_backup()
    await manager.delete(key)
    await container.storage.restore(backup, confirmed=True)
    assert (await manager.page(key))["details"]["blocks"]
    assert await manager.original(await manager.get(key))


async def test_telegram_album(container, monkeypatch):
    await container.agent_engine.initialize()
    container.settings.telegram_allowed_user_ids = [42]
    container.settings.embedding_model = None
    gateway = container.telegram
    calls = []

    async def complete(messages, tools):
        assert "Раздельный анализ" in messages[-2]["content"]
        calls.append(messages)
        return {"content": "Сравнил два текста"}

    container.llm.complete = complete

    async def download(file_id, destination, kind):
        destination.write_bytes(dump(sample("Router 192.168.1." + file_id)))

    monkeypatch.setattr(gateway, "_download_attachment", download)

    def photo(n):
        return Message(
            message_id=n,
            date=datetime.now(UTC),
            chat=Chat(id=42, type="private"),
            from_user=User(id=42, is_bot=False, first_name="test"),
            media_group_id="abc",
            caption="Сравни фотографии" if n == 1 else None,
            photo=[PhotoSize(file_id=str(n), file_unique_id=str(n), width=100, height=100)],
        )

    await asyncio.gather(*(gateway._handle_message(photo(i)) for i in [1, 2, 2]))
    assert len(calls) == 1
    assert len(await container.attachments.listing()) == 2
    assert len(await container.telegram_outbox.list()) == 1
    await gateway._handle_message(photo(1))
    assert len(calls) == 1


async def test_local_automation(container, tmp_path):
    await container.agent_engine.initialize()
    folder = tmp_path / "scans"
    folder.mkdir()
    (folder / "scan.png").write_bytes(dump(sample()))
    e = container.automations
    e.clock = lambda: datetime(2026, 12, 17, 10, tzinfo=UTC)
    await e.configure(Options(cpu_limit=100, ram_limit=100))
    c = Automation(
        name="Scan",
        source="local_folder",
        endpoint=str(folder),
        schedule="manual",
        channels=["center"],
        instruction="MCU",
    )
    job = await e.save(c, confirmed=True)
    await e.control(job["id"], "run")
    await asyncio.gather(*list(e.running.values()))
    assert (await e.history(job["id"]))[0]["status"] == "completed"
    assert len(await container.documents.list()) == 1
    assert "MCU" in (await e.notifications.recent())[0]["body"]


@pytest.mark.parametrize("disconnect", [BrokenPipeError, EOFError, OSError])
def test_worker_loses_core(disconnect):
    from second_mind.perception import worker

    class ClosedChannel:
        closed = False

        def send(self, value):
            raise disconnect()

        def close(self):
            self.closed = True

    pipe = ClosedChannel()
    worker(pipe, b"data", "text", MultimodalSettings(), True, 0, None)
    assert pipe.closed


async def test_ocr_rejects_damaged_language_data(container, tmp_path, monkeypatch):
    await container.db.initialize()
    manager = container.attachments
    data = dump(sample())
    receipt = await manager.receive("sample.png", data)
    monkeypatch.setattr("second_mind.perception.DATA", tmp_path)
    for language in ("rus", "eng"):
        (tmp_path / f"{language}.traineddata").write_bytes(b"damaged")
    with pytest.raises(ValueError, match="целостность"):
        await manager.process(receipt["id"], mode="ocr")
    assert await manager.original(receipt) == data
    assert not manager.active
    monkeypatch.undo()
    assert (await manager.process(receipt["id"], mode="ocr"))["status"] == "analyzed"


@pytest.mark.parametrize("kind", ["document", "photo"])
async def test_telegram_attachment_evidence(container, monkeypatch, kind):
    from aiogram.types import Document as TelegramDocument

    await container.agent_engine.initialize()
    container.settings.telegram_allowed_user_ids = [42]
    container.settings.embedding_model = None
    gateway = container.telegram
    observed = []
    opt = container.settings.multimodal
    if kind == "document":
        opt.retention = "knowledge"
        data = pdf(["scan"])
        material = dict(
            document=TelegramDocument(
                file_id="doc",
                file_unique_id="doc",
                file_name="scan.pdf",
                mime_type="application/pdf",
            )
        )
    else:
        opt.vision_model = "test-vlm"
        data = dump(sample(), "JPEG")
        material = dict(
            photo=[PhotoSize(file_id="photo", file_unique_id="photo", width=1080, height=180)]
        )
        colors = ["blue", "black", "yellow", "red"]
        monkeypatch.setattr("second_mind.vision.challenge", lambda: (b"probe", colors))
        outputs = iter([" ".join(colors), "router interface"])

        def respond(request):
            if request.method == "GET":
                model = dict(key="test-vlm", type="vlm", status="loaded")
                return httpx.Response(200, json={"models": [model]})
            query = json.loads(request.content)
            assert query["model"] == opt.vision_model and "tools" not in query
            return httpx.Response(200, json={"choices": [{"message": {"content": next(outputs)}}]})

        container.llm.transport = httpx.MockTransport(respond)

    async def download(file_id, destination, media_type):
        assert media_type == kind
        destination.write_bytes(data)

    async def complete(messages, tools):
        observed.append(messages[-2]["content"])
        return {"content": "Проверено"}

    monkeypatch.setattr(gateway, "_download_attachment", download)
    container.llm.complete = complete
    incoming = Message(
        message_id=43,
        date=datetime.now(UTC),
        chat=Chat(id=42, type="private"),
        from_user=User(id=42, is_bot=False, first_name="test"),
        caption="Что видно на снимке?",
        **material,
    )
    await gateway._handle_message(incoming)
    await gateway._handle_message(incoming)
    assert len(observed) == 1 and "192.168.1.1" in observed[0]
    assert len(await container.telegram_outbox.list()) == 1
    (receipt,) = await container.attachments.listing()
    if kind == "photo":
        assert "router interface" in observed[0]
        assert not await container.documents.list()
    else:
        result = await container.memory_engine.retrieve("timeout", conversation_id="desktop")
        assert result["sources"][0]["provenance"]["attachment"] == receipt["id"]
