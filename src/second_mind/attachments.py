"""Receipt, resumable extraction, and explicit promotion to the document index."""

from __future__ import annotations

import asyncio
import hashlib
import json
import multiprocessing
import os
import re
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zipfile import BadZipFile

from .perception import identify, ms, ocr_info, worker
from .vision import Vision, check_ram


def now():
    return datetime.now(UTC).isoformat()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encode(value):
    return json.dumps(value, ensure_ascii=False, default=str)


def clean(text):
    text = re.sub(
        r"-----BEGIN [^-\n]*PRIVATE KEY-----.*?(?:-----END [^-\n]*PRIVATE KEY-----|\Z)",
        "[скрыто]",
        text,
        flags=re.S | re.I,
    )
    return re.sub(
        r"(?im)^.*(?:парол[ьяе]|секрет|токен|password|passwd|passphrase|bearer\s|secret|authorization|token|api[ _-]?key|private[ _-]?key|sk-[\w-]{12,}|gh[pousr]_|(?:\d{7,}:[\w-]{25,})|[\w+/=-]{48,}).*$",
        "[скрыто]",
        text,
    )


def route(kind, mode, question, opt):
    visual = kind in ("image", "docx", "pdf")
    if mode == "auto":
        wants = (
            kind == "image"
            and opt.vision_model
            and not re.search(r"только текст|распознай текст|ocr only", question, re.I)
        )
        return True, bool(wants)
    return mode != "vision", visual and mode in ("vision", "both")


class AttachmentManager:
    def __init__(self, core):
        self.core = core
        self.db = core.db
        self.vision = Vision(core)
        self.active = {}
        self.files = asyncio.Lock()
        self.recovery = None

    @property
    def opt(self):
        return self.core.settings.multimodal

    def path(self, sha):
        root = self.core.settings.attachments_dir
        if (
            not re.fullmatch("[a-f0-9]{64}", sha)
            or root.resolve() != self.core.settings.data_dir.resolve() / "attachments"
        ):
            raise ValueError("Недопустимый путь")
        path = root / ("media-" + sha)
        if path.resolve() != root.resolve() / path.name:
            raise ValueError("Недопустимая ссылка")
        return path

    async def receive(
        self, name, data, source="desktop", external=None, conversation=None, retention=None
    ):
        name = (
            re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", Path(name.replace("\\", "/")).name)[:160]
            or "file"
        )
        try:
            kind, mime = await asyncio.to_thread(identify, data, name)
        except (
            BadZipFile,
            UnicodeError,
            OSError,
            KeyError,
            OverflowError,
            SyntaxError,
            RecursionError,
        ) as exc:
            raise ValueError("Формат повреждён или не поддерживается") from exc
        sha = digest(data)
        key = uuid.uuid4().hex
        async with self.files:
            if external:
                existing = await self.db.fetch_one(
                    "SELECT * FROM attachments WHERE source=? AND external_id=? AND sha256=?",
                    (source, external, sha),
                )
                if existing:
                    return existing
            path = self.path(sha)

            def persist():
                path.parent.mkdir(parents=True, exist_ok=True)
                if path.exists():
                    if path.stat().st_size != len(data) or digest(path.read_bytes()) != sha:
                        raise ValueError("Оригинал повреждён")
                    return
                temp = path.with_suffix("." + key)
                try:
                    with temp.open("xb") as file:
                        file.write(data)
                    os.replace(temp, path)
                finally:
                    temp.unlink(missing_ok=True)

            await asyncio.to_thread(persist)
            await self.db.execute(
                """INSERT INTO attachments(id,sha256,filename,kind,mime,size,source,external_id,conversation_id,received,retention)
                VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    key,
                    sha,
                    name,
                    kind,
                    mime,
                    len(data),
                    source,
                    external,
                    conversation,
                    now(),
                    retention or self.opt.retention,
                ),
            )
        return await self.get(key)

    async def get(self, key):
        row = await self.db.fetch_one(
            """SELECT a.*,r.done,r.total,r.mode,r.vision,r.model,r.timings
          FROM attachments a LEFT JOIN attachment_analysis r ON a.current_run=r.id WHERE a.id=?""",
            (key,),
        )
        if not row:
            raise ValueError("Вложение не найдено")
        row["timings"] = json.loads(row["timings"] or "{}")
        return row

    async def listing(self, q="", archived=False):
        rows = await self.db.fetch_all(
            """SELECT a.*,r.done,r.total FROM attachments a LEFT JOIN attachment_analysis r ON a.current_run=r.id
         WHERE a.archived=? AND (?='' OR instr(unicode_fold(a.filename),unicode_fold(?)) OR instr(unicode_fold(r.vision),unicode_fold(?))
         OR EXISTS(SELECT 1 FROM document_pages p WHERE p.run=a.current_run AND instr(unicode_fold(p.content),unicode_fold(?))))
         ORDER BY received DESC LIMIT 200""",
            (archived, q, q, q, q),
        )
        return rows

    async def original(self, row):
        if not row["original"]:
            raise ValueError("Оригинал удалён политикой хранения")
        path = self.path(row["sha256"])
        if not path.is_file() or path.stat().st_size != row["size"]:
            raise ValueError("Оригинал отсутствует или повреждён")
        data = await asyncio.to_thread(path.read_bytes)
        if digest(data) != row["sha256"]:
            raise ValueError("Контрольная сумма не совпадает")
        return data

    async def page(self, key, number=1, run=None, preview=False):
        row = await self.get(key)
        fields = "preview" if preview else "number,engine,content,details"
        record = await self.db.fetch_one(
            f"""SELECT {fields} FROM document_pages WHERE number=? AND run=?
            AND run IN (SELECT id FROM attachment_analysis WHERE attachment_id=?)""",
            (number, run or row["current_run"], key),
        )
        if not record:
            raise ValueError("Нет страницы")
        if preview:
            return record["preview"]
        record["details"] = json.loads(record["details"])
        return record

    async def _state(self, key, run, status, error=None):
        def change(conn):
            conn.execute(
                "UPDATE attachment_analysis SET status=?,error=? WHERE id=?", (status, error, run)
            )
            conn.execute(
                "UPDATE attachments SET status=?,error=? WHERE id=? AND current_run=?",
                (status, error, key, run),
            )

        await self.db.run(change)

    async def _pages(self, row, run, data, ocr, skip, timings, region):
        ctx = multiprocessing.get_context("spawn")
        pipe, child = ctx.Pipe()
        options = self.opt
        proc = ctx.Process(
            target=worker, args=(child, data, row["kind"], options, ocr, skip, region), daemon=True
        )
        pending = asyncio.create_task(asyncio.to_thread(proc.start))
        try:
            await asyncio.shield(pending)
        except asyncio.CancelledError:
            await pending
            proc.terminate()
            proc.join()
            proc.close()
            pipe.close()
            raise
        finally:
            child.close()
        total_bytes = 0
        try:
            while True:
                async with asyncio.timeout(options.timeout):
                    while not pipe.poll():
                        if not proc.is_alive():
                            raise ValueError("Декодер остановлен")
                        await asyncio.sleep(0.035)
                    record = await asyncio.to_thread(pipe.recv)
                if record is None:
                    return
                if isinstance(record, str):
                    raise ValueError(record)
                count, engine, text, details, preview = record
                skip += 1
                total_bytes += len(details) + len(text) + len(preview or b"")
                if total_bytes > 96 * 1024**2:
                    raise ValueError("Превышен общий лимит результатов документа")
                info = json.loads(details)
                for name in ("prepare_ms", "render_ms", "ocr_ms"):
                    if name in info:
                        timings[name] = timings.get(name, 0) + info[name]
                await self._save_page(run, skip, count, engine, text, details, preview, timings)
                pipe.send(True)
        finally:
            pipe.close()
            if proc.is_alive():
                proc.terminate()
            await asyncio.to_thread(proc.join, 3)
            if proc.is_alive():
                proc.kill()
                proc.join()
            proc.close()

    async def _save_page(self, run, n, total, engine, text, details, preview, timings):
        def commit(conn):
            conn.execute(
                "INSERT INTO document_pages VALUES(?,?,?,?,?,?)",
                (run, n, engine, text, details, preview),
            )
            conn.execute(
                "UPDATE attachment_analysis SET done=?,total=?,timings=? WHERE id=?",
                (n, total, encode(timings), run),
            )

        await self.db.run(commit)

    async def process(
        self, key, question="", mode=None, *, force=False, background=False, region=None
    ):
        if key in self.active:
            raise ValueError("Вложение уже обрабатывается")
        task = asyncio.create_task(self._run(key, question, mode, force, background, region))
        self.active[key] = task
        try:
            return await task
        finally:
            self.active.pop(key, None)

    async def _run(self, key, question, mode, force, background, region):
        start = time.perf_counter()
        row = await self.get(key)
        opt = self.opt
        mode = mode or opt.mode
        if mode == "save":
            return row
        ocr, vision = route(row["kind"], mode, question, opt)
        signature = digest(
            encode(
                [
                    row["sha256"],
                    "v8.1",
                    ocr,
                    region,
                    opt.language,
                    opt.quality,
                    opt.pdf_dpi,
                    opt.vision_edge,
                    opt.max_pages,
                    ocr_info()["version"]
                    if ocr and row["kind"] in {"image", "pdf", "docx"}
                    else None,
                    self.core.settings.whisper_model if row["kind"] == "audio" else None,
                ]
            ).encode()
        )
        previous = await self.db.fetch_one(
            "SELECT * FROM attachment_analysis WHERE id=? AND cache_key=?",
            (row["current_run"], signature),
        )
        if not row["original"] and previous and not force and not vision:
            return row
        timings = {}
        skip = 0
        if (
            not force
            and previous
            and previous["status"]
            in ("queued", "checking", "processing", "cancelled", "failed", "recognized")
        ):
            run = previous["id"]
            skip = previous["done"]
            timings = json.loads(previous["timings"])
        else:
            run = uuid.uuid4().hex
            await self.db.execute(
                """INSERT INTO attachment_analysis(id,attachment_id,cache_key,mode,question,started,model)
            VALUES(?,?,?,?,?,?,?)""",
                (
                    run,
                    key,
                    signature,
                    mode,
                    clean(question)[:3000],
                    now(),
                    opt.vision_model if vision else None,
                ),
            )
        await self.db.execute(
            "UPDATE attachment_analysis SET region=?,mode=?,question=?,model=? WHERE id=?",
            (
                encode(region),
                mode,
                clean(question)[:3000],
                opt.vision_model if vision else None,
                run,
            ),
        )
        await self.db.execute(
            "UPDATE attachments SET current_run=?,status='queued',error=NULL WHERE id=?", (run, key)
        )
        try:
            await self._state(key, run, "checking")
            cached = (
                None
                if force or skip
                else await self.db.fetch_one(
                    """SELECT * FROM attachment_analysis WHERE cache_key=? AND id<>?
              AND status IN ('analyzed','partial') AND done=total AND total>0 ORDER BY started DESC LIMIT 1""",
                    (signature, run),
                )
            )
            await self._state(key, run, "processing")
            if cached:
                await self.original(row)
                await self.db.execute(
                    "INSERT INTO document_pages SELECT ?,number,engine,content,details,preview FROM document_pages WHERE run=?",
                    (run, cached["id"]),
                )
                await self.db.execute(
                    "UPDATE attachment_analysis SET total=?,done=? WHERE id=?",
                    (cached["total"], cached["done"], run),
                )
                timings["cache_ms"] = ms(start)
            elif row["kind"] == "audio":
                if not skip:
                    await self.original(row)
                    speech = await self.core.speech.transcribe(self.path(row["sha256"]))
                    timings["whisper_ms"] = ms(start)
                    await self._save_page(
                        run, 1, 1, "whisper", speech.pop("text"), encode(speech), None, timings
                    )
            else:
                gate = self.core.model_lock
                async with gate.background() if background else gate:
                    check_ram(self.core.settings)
                    await self._pages(
                        row, run, await self.original(row), ocr, skip, timings, region
                    )
            await self._state(key, run, "recognized")
            warning = None
            if vision:
                images = await self.db.fetch_all(
                    "SELECT preview FROM document_pages WHERE run=? AND preview IS NOT NULL ORDER BY number LIMIT ?",
                    (run, opt.max_images),
                )
                if images:
                    old = (
                        None
                        if force
                        else await self.db.fetch_one(
                            """SELECT vision FROM attachment_analysis WHERE cache_key=? AND question=? AND model=? AND vision IS NOT NULL AND status='analyzed' LIMIT 1""",
                            (signature, question, opt.vision_model),
                        )
                    )
                    try:
                        if old:
                            description = old["vision"]
                        else:
                            description, t = await self.vision.analyze(
                                [p["preview"] for p in images], question, background=background
                            )
                            timings.update(t)
                            if not description:
                                descriptions = []
                                for image in images:
                                    single, t = await self.vision.analyze(
                                        [image["preview"]], question, background=background
                                    )
                                    descriptions.append(single)
                                    for metric, value in t.items():
                                        timings[metric] = timings.get(metric, 0) + value
                                description = "Раздельный анализ изображений.\n" + "\n".join(
                                    descriptions
                                )
                        await self.db.execute(
                            "UPDATE attachment_analysis SET vision=? WHERE id=?", (description, run)
                        )
                    except ValueError as exc:
                        warning = str(exc)
                        if not ocr:
                            await self._state(key, run, "partial", warning)
                            result = await self._run(
                                key, question, "ocr", False, background, region
                            )
                            await self._state(
                                key,
                                result["current_run"],
                                "partial",
                                warning + " • использован OCR",
                            )
                            return await self.get(key)
            timings["total_ms"] = ms(start)
            await self.db.execute(
                "UPDATE attachment_analysis SET timings=? WHERE id=?", (encode(timings), run)
            )
            await self._state(key, run, "partial" if warning else "analyzed", warning)
        except asyncio.CancelledError:
            await self._state(key, run, "cancelled")
            raise
        except Exception as exc:
            message = (
                str(exc)
                if type(exc) in (ValueError, MemoryError)
                else "Ошибка обработки (" + type(exc).__name__ + ")"
            )
            await self._state(key, run, "failed", message)
            raise ValueError(message) from exc
        if row["retention"] == "knowledge":
            await self.index(key)
        elif row["retention"] == "results":
            await self._discard(row, False)
        return await self.get(key)

    async def evidence(self, row, question=""):
        pages = await self.db.fetch_all(
            """SELECT number,engine,substr(content,1,24000) AS text,
          json_extract(details,'$.confidence') AS confidence,json_extract(details,'$.uncertain') AS uncertain
          FROM document_pages WHERE run=? ORDER BY number""",
            (row["current_run"],),
        )
        words = set(re.findall(r"\w{3,}", question.lower()))

        def rank(page):
            content = page["text"].lower()
            return -sum(w in content for w in words)

        best = sorted(pages, key=rank)[:8]
        for p in best:
            p["text"] = clean(p["text"])[: max(800, 6500 // len(best))]
        return dict(
            id=row["id"],
            filename=clean(row["filename"]),
            pages=best,
            vision_hypothesis=clean(row["vision"] or "")[:2000],
            warning=row["error"],
        )

    async def index(self, key):
        async with self.files:
            row = await self.get(key)
            if row["status"] not in ("analyzed", "partial"):
                raise ValueError("Сначала выполните анализ")
            await self.db.execute(
                "UPDATE attachments SET index_status='indexing' WHERE id=?", (key,)
            )
            try:
                result = await self._index(row)
            except Exception:
                await self.db.execute(
                    "UPDATE attachments SET index_status='failed' WHERE id=?", (key,)
                )
                raise
            return result

    async def _index(self, row):
        pages = await self.db.fetch_all(
            """SELECT number,engine,content,json_extract(details,'$.region') AS region,
          json_extract(details,'$.confidence') AS confidence FROM document_pages WHERE run=? ORDER BY number""",
            (row["current_run"],),
        )
        chunks = []
        full = []
        for p in pages:
            text = clean(p["content"])
            if p["number"] == 1 and row["vision"]:
                text += "\n[Гипотеза Vision] " + clean(row["vision"])
            full.append(text)
            for item in self.core.document_service._chunks(text):
                item.update(
                    page_number=p["number"],
                    metadata=dict(
                        attachment=row["id"],
                        analysis=row["current_run"],
                        engine=p["engine"],
                        region=p["region"],
                        confidence=p["confidence"],
                    ),
                )
                chunks.append(item)
        if not chunks:
            raise ValueError("Нет распознанного текста")
        doc = await self.core.documents.create(
            filename=clean(row["filename"]),
            storage_path=str(self.path(row["sha256"])),
            media_type=row["mime"],
            sha256=row["sha256"],
            extracted_text="\f".join(full),
            source="attachment",
            metadata={"attachment": row["id"]},
        )
        if doc["source"] == "attachment":
            await self.core.documents.replace_chunks(doc["id"], chunks)
            await self.db.execute(
                "UPDATE documents SET extracted_text=? WHERE id=?", ("\f".join(full), doc["id"])
            )
        await self.db.execute(
            "UPDATE attachments SET document_id=?,index_status='indexed',retention='knowledge' WHERE id=?",
            (doc["id"], row["id"]),
        )
        await self.db.execute(
            "INSERT OR IGNORE INTO document_entities(document_id,entity_id) SELECT ?,target FROM attachment_links WHERE attachment_id=? AND kind='entity'",
            (doc["id"], row["id"]),
        )
        return await self.core.documents.get(doc["id"])

    async def link(self, key, kind, target):
        table = {"entity": "entities", "task": "tasks", "project": "projects"}[kind]
        if not await self.db.fetch_one(f"SELECT id FROM {table} WHERE id=?", (target,)):
            raise ValueError("Связанная запись не найдена")
        row = await self.get(key)
        await self.db.execute(
            "INSERT OR IGNORE INTO attachment_links VALUES(?,?,?)", (key, kind, target)
        )
        if kind == "entity" and row["document_id"]:
            await self.db.execute(
                "INSERT OR IGNORE INTO document_entities(document_id,entity_id) VALUES(?,?)",
                (row["document_id"], target),
            )

    async def _discard(self, row, remove):
        async with self.files:
            if remove:
                row = await self.get(row["id"])
                await self.db.execute(
                    "DELETE FROM retrieval_runs WHERE instr(results_json,?) OR instr(query,?)",
                    (row["id"], row["id"]),
                )
                await self.db.execute("DELETE FROM attachments WHERE id=?", (row["id"],))
                if row["document_id"] and not await self.db.fetch_one(
                    "SELECT id FROM attachments WHERE document_id=?", (row["document_id"],)
                ):
                    await self.db.execute(
                        "DELETE FROM documents WHERE id=? AND source='attachment'",
                        (row["document_id"],),
                    )
                elif row["document_id"]:
                    other = await self.db.fetch_one(
                        "SELECT id,current_run FROM attachments WHERE document_id=? LIMIT 1",
                        (row["document_id"],),
                    )
                    await self.db.execute(
                        """UPDATE document_chunks SET metadata_json=json_set(metadata_json,'$.attachment',?,'$.analysis',?)
                             WHERE document_id=? AND json_extract(metadata_json,'$.attachment')=?""",
                        (other["id"], other["current_run"], row["document_id"], row["id"]),
                    )
            else:
                await self.db.execute("UPDATE attachments SET original=0 WHERE id=?", (row["id"],))
            if not await self.db.fetch_one(
                "SELECT id FROM attachments WHERE sha256=? AND original=1", (row["sha256"],)
            ):
                self.path(row["sha256"]).unlink(missing_ok=True)

    async def delete(self, key):
        if key in self.active:
            raise ValueError("Сначала отмените обработку")
        await self._discard(await self.get(key), True)

    async def recover(self):
        while True:
            cutoff = (datetime.now(UTC) - timedelta(days=self.opt.ttl_days)).isoformat()
            for item in await self.db.fetch_all(
                "SELECT id FROM attachments WHERE retention='dialog' AND received<?", (cutoff,)
            ):
                if item["id"] not in self.active:
                    await self.delete(item["id"])
            for job in await self.db.fetch_all("""SELECT a.id,r.question,r.mode,r.region FROM attachments a JOIN attachment_analysis r ON a.current_run=r.id
                    WHERE a.status IN ('queued','checking','processing','recognized')"""):
                if job["id"] not in self.active:
                    try:
                        await self.process(
                            job["id"],
                            job["question"],
                            job["mode"],
                            background=True,
                            region=json.loads(job["region"] or "null"),
                        )
                    except ValueError:
                        continue
            for item in await self.db.fetch_all(
                "SELECT id FROM attachments WHERE index_status='indexing' AND status IN ('analyzed','partial')"
            ):
                if item["id"] not in self.active:
                    try:
                        await self.index(item["id"])
                    except ValueError:
                        continue
            await asyncio.sleep(3600)
