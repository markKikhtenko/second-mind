"""Explicit, non-recursive, read-only local sources for the existing scheduler."""

import asyncio
import os
import stat
from pathlib import Path

from .attachments import clean, digest
from .automation_rules import RuleError
from .perception import LIMIT


def local(path):
    if not path.is_absolute() or str(path).startswith(("\\\\", "//")) or ".." in path.parts:
        raise RuleError("Выберите локальный абсолютный путь")
    for p in [*reversed(path.parents), path]:
        info = p.lstat()
        if (
            stat.S_ISLNK(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise RuleError("Ссылки и точки перенаправления запрещены")
    return path


def selected(c):
    try:
        root = local(Path(c.endpoint))
        if c.source == "local_file" and root.is_file():
            return [root]
        if c.source == "local_folder" and root.is_dir() and root != root.parent:
            paths = []
            for n, path in enumerate(root.iterdir()):
                if n >= 500:
                    raise RuleError("Выберите папку до 500 записей")
                if path.suffix.lower() not in {
                    ".pdf",
                    ".docx",
                    ".xlsx",
                    ".csv",
                    ".txt",
                    ".png",
                    ".jpg",
                    ".jpeg",
                    ".tif",
                    ".tiff",
                    ".webp",
                    ".bmp",
                    ".md",
                }:
                    continue
                try:
                    if local(path).is_file():
                        paths.append(path)
                except (OSError, RuleError):
                    continue
            return sorted(paths)
    except OSError as exc:
        raise RuleError("Источник недоступен") from exc
    raise RuleError("Укажите файл или папку в мастере")


def read(path):
    before = local(path).stat()
    if not stat.S_ISREG(before.st_mode) or before.st_size > LIMIT or before.st_nlink != 1:
        raise RuleError("Проверьте размер и тип файла")
    with path.open("rb") as stream:
        if not os.path.samestat(before, os.fstat(stream.fileno())) or local(path).resolve() != path:
            raise RuleError("Источник изменился")
        return stream.read(LIMIT + 1)


async def report(core, c):
    manager = core.attachments
    paths = await asyncio.to_thread(selected, c)
    messages = []
    hashes = []
    new = 0
    for path in paths:
        data = await asyncio.to_thread(read, path)
        sha = digest(data)
        hashes.append(sha)
        external = digest(str(path).encode())
        row = await core.db.fetch_one(
            "SELECT * FROM attachments WHERE source='automation' AND external_id=? AND sha256=?",
            (external, sha),
        )
        if not row or row["status"] != "analyzed":
            if new >= 5:
                continue
            new += 1
            row = await manager.receive(
                path.name,
                data,
                "automation",
                external,
                retention="knowledge" if c.source == "local_folder" else "original",
            )
            row = await manager.process(row["id"], mode="ocr", background=True)
        if c.source == "local_file" or len(messages) < 10:
            evidence = await manager.evidence(row, c.instruction)
            lines = [
                line
                for page in evidence["pages"]
                for line in page["text"].splitlines()
                if c.instruction.casefold() in line.casefold()
            ]
            messages.append(clean(path.name + " · " + (" ".join(lines)[:350] or "Совпадений нет")))
    return {
        "value": len(paths),
        "revision": digest("".join(hashes).encode()),
        "identity": c.endpoint,
    }, "Файлов: " + str(len(paths)) + "\n" + "\n".join(messages)
