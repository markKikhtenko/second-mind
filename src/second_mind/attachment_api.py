import asyncio
import base64
from typing import Annotated, Literal

from fastapi import File, HTTPException, UploadFile
from pydantic import BaseModel, ConfigDict, Field

from .perception import LIMIT, ocr_info
from .vision import resources, supports


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Search(Strict):
    query: str = Field("", max_length=200)


class Key(Strict):
    attachment_id: str = Field(pattern="^[0-9a-f]{32}$")


class Page(Key):
    number: int = Field(1, ge=1, le=500)


class Link(Key):
    entity_id: str = Field(min_length=1, max_length=100)


class Compare(Strict):
    ids: list[Annotated[str, Field(pattern="^[0-9a-f]{32}$")]] = Field(min_length=2, max_length=8)
    question: str = Field("", max_length=1000)


class Operation(Strict):
    action: Literal["process", "repeat", "index", "cancel", "archive", "restore", "link", "verify"]
    mode: Literal["auto", "ocr", "vision", "both", "save"] = "auto"
    question: str = Field("", max_length=2000)
    region: list[int] | None = Field(None, min_length=4, max_length=4)
    kind: Literal["entity", "project", "task"] = "entity"
    target: str = Field("", max_length=100)


READ = {
    "list_attachments": Search,
    "search_attachments": Search,
    "get_attachment": Key,
    "get_ocr_result": Page,
    "get_document_page": Page,
    "get_visual_evidence": Key,
    "extract_document_tables": Page,
    "search_document_content": Search,
    "get_model_capabilities": Strict,
    "get_model_status": Strict,
    "compare_images": Compare,
}
WRITE = {
    "analyze_image": Key,
    "extract_image_text": Key,
    "analyze_document": Key,
    "reprocess_attachment": Key,
    "index_attachment": Key,
    "link_attachment_to_entity": Link,
}
NAMES = [*READ, *WRITE]


async def status(core):
    try:
        models = await core.llm.list_models()
    except Exception:
        models = []
    return dict(
        models=[
            dict(id=m["key"], kind=m["type"], vision=supports(m), status=m["status"])
            for m in models
        ],
        tests=await core.db.fetch_all(
            "SELECT * FROM model_capabilities WHERE runtime=?", (core.settings.llm_base_url,)
        ),
        speech=core.speech.status(),
        ocr=await asyncio.to_thread(ocr_info),
        resources=await asyncio.to_thread(resources, True),
        settings=core.settings.multimodal.model_dump(),
    )


def register_tools(core):
    manager = core.attachments
    core.tools.attachment_names = NAMES

    def handler(name):
        async def execute(args, context):
            if name.startswith("get_model_"):
                value = await status(core)
            elif isinstance(args, Search):
                value = await manager.listing(args.query)
            elif isinstance(args, Compare):
                value = [
                    await manager.evidence(await manager.get(k), args.question) for k in args.ids
                ]
            else:
                key = args.attachment_id
                row = await manager.get(key)
                if isinstance(args, Page):
                    value = await manager.page(key, args.number)
                    if name == "extract_document_tables":
                        value = value["details"].get("tables", [])
                elif name == "get_visual_evidence":
                    value = await manager.evidence(row)
                elif name == "index_attachment":
                    value = {"document_id": (await manager.index(key))["id"]}
                elif name == "link_attachment_to_entity":
                    await manager.link(key, "entity", args.entity_id)
                    value = {"linked": True}
                elif name in WRITE:
                    value = await manager.process(
                        key,
                        mode="ocr" if name == "extract_image_text" else "auto",
                        force=name == "reprocess_attachment",
                    )
                else:
                    value = row
            return {"ok": True, "data": value}

        return execute

    for name, schema in (READ | WRITE).items():
        core.tools._add(
            name,
            name.replace("_", " "),
            schema,
            handler(name),
            "write" if name in WRITE else "read",
        )


def register_media(router, core):
    manager = core.attachments

    @router.get("/multimodal")
    async def models():
        return await status(core)

    @router.post("/multimodal/test")
    async def probe():
        try:
            return await manager.vision.analyze([], "", test=True)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @router.get("/attachments")
    async def listing(q: str = "", archived: bool = False):
        return await manager.listing(q[:200], archived)

    @router.post("/attachments", status_code=201)
    async def receive(file: Annotated[UploadFile, File()], conversation: str | None = None):
        try:
            return await manager.receive(
                file.filename or "file", await file.read(LIMIT + 1), conversation=conversation
            )
        except Exception as exc:
            raise HTTPException(
                415, str(exc) if type(exc) is ValueError else "Файл отклонён"
            ) from exc

    @router.get("/attachments/{key}")
    async def detail(key: str, number: int = 1, run: str | None = None):
        try:
            item = await manager.get(key)
            item["history"] = await core.db.fetch_all(
                "SELECT id,started,status,mode,vision,done,error FROM attachment_analysis WHERE attachment_id=? ORDER BY started DESC",
                (key,),
            )
            item["links"] = await core.db.fetch_all(
                """SELECT l.kind,l.target,coalesce(e.name,p.name,t.title) AS title FROM attachment_links l
             LEFT JOIN entities e ON l.kind='entity' AND l.target=e.id LEFT JOIN projects p ON l.kind='project' AND l.target=p.id
             LEFT JOIN tasks t ON l.kind='task' AND l.target=t.id WHERE attachment_id=?""",
                (key,),
            )
            if run or item["done"]:
                item["page"] = await manager.page(key, number, run)
                preview = await manager.page(key, number, run, True)
                item["preview"] = base64.b64encode(preview or b"").decode()
            return item
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc

    @router.get("/attachments/{key}/original")
    async def original(key: str):
        try:
            data = await manager.original(await manager.get(key))
            return {"data": base64.b64encode(data).decode()}
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc

    @router.post("/attachments/{key}")
    async def act(key: str, op: Operation):
        try:
            if op.action == "cancel":
                if task := manager.active.get(key):
                    task.cancel()
            elif op.action == "index":
                await manager.index(key)
            elif op.action == "verify":
                await manager.original(await manager.get(key))
            elif op.action == "link":
                await manager.link(key, op.kind, op.target)
            elif op.action in ("archive", "restore"):
                await core.db.execute(
                    "UPDATE attachments SET archived=? WHERE id=?", (op.action == "archive", key)
                )
            else:
                return await manager.process(
                    key, op.question, op.mode, force=op.action == "repeat", region=op.region
                )
            return await manager.get(key)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @router.delete("/attachments/{key}")
    async def delete(key: str):
        try:
            await manager.delete(key)
            return {"deleted": True}
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
