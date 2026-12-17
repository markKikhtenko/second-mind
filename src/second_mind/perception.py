"""Local, bounded document decoders. Native parsers run in a disposable process."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import re
import time
import zipfile
from contextlib import suppress
from pathlib import Path, PurePosixPath

from PIL import Image, ImageFilter, ImageOps

LIMIT = 25 * 1024**2
PIXELS = 32_000_000
DATA = Path(__file__).with_name("tessdata")
HASHES = {
    "rus": "e16e5e036cce1d9ec2b00063cf8b54472625b9e14d893a169e2b0dedeB4df225".lower(),
    "eng": "7d4322bd2a7749724879683fc3912cb542f19906c83bcc1a52132556427170b2",
}
FORMATS = ("PNG", "JPEG", "WEBP", "BMP", "TIFF")
Image.MAX_IMAGE_PIXELS = PIXELS


def ocr_info():
    import tesserocr as tess

    languages = [
        name
        for name, checksum in HASHES.items()
        if hashlib.sha256((DATA / f"{name}.traineddata").read_bytes()).hexdigest() == checksum
    ]
    if len(languages) != 2:
        raise ValueError("Нарушена целостность языковых данных OCR")
    return dict(version=tess.tesseract_version().splitlines()[0], languages=languages)


def check_size(image):
    if image.width * image.height > PIXELS or max(image.size) > 20000:
        raise ValueError("Слишком большое изображение")


def identify(data, name):
    if not 0 < len(data) <= LIMIT:
        raise ValueError("Пустой файл или превышен лимит 25 МиБ")
    if data.startswith(b"%PDF-"):
        return "pdf", "application/pdf"
    if data.startswith(b"PK"):
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            items = archive.infolist()
            if len(items) > 3000 or sum(i.file_size for i in items) > 64 * 1024**2:
                raise ValueError("Превышен лимит распаковки Office")
            names = set()
            for item in items:
                path = PurePosixPath(item.filename)
                if (
                    path.is_absolute()
                    or ".." in path.parts
                    or "\\" in item.filename
                    or ":" in item.filename
                    or item.filename in names
                    or item.flag_bits & 1
                ):
                    raise ValueError("Недопустимый архив")
                names.add(item.filename)
            for marker, kind, mime in (
                ("word/document.xml", "docx", "wordprocessingml.document"),
                ("xl/workbook.xml", "xlsx", "spreadsheetml.sheet"),
            ):
                if marker in names and "[Content_Types].xml" in names:
                    return kind, "application/vnd.openxmlformats-officedocument." + mime
        raise ValueError("Неизвестный архив")
    for magic, mime in [
        (b"OggS", "ogg"),
        (b"fLaC", "flac"),
        (b"ID3", "mpeg"),
        (b"\xff\xfb", "mpeg"),
    ]:
        if data.startswith(magic):
            return "audio", "audio/" + mime
    if data[8:12] == b"WAVE" or data[4:8] == b"ftyp":
        return "audio", "audio/wav" if data[8:12] == b"WAVE" else "audio/mp4"
    try:
        with Image.open(io.BytesIO(data), formats=FORMATS) as image:
            check_size(image)
            mime = Image.MIME[image.format]
            image.verify()
            return "image", mime
    except Image.UnidentifiedImageError:
        pass
    if b"\x00" in data or data.startswith((b"MZ", b"\x7fELF")) or len(data) > 4_000_000:
        raise ValueError("Неизвестный формат или слишком большой текст")
    text = data.decode("utf-8-sig")
    if any(ord(c) < 32 and c not in "\r\n\t\f" for c in text):
        raise ValueError("Двоичный файл")
    if Path(name).suffix.lower() == ".csv" and any(c in text for c in ",;\t"):
        return "csv", "text/csv"
    if text.lstrip().startswith(("{", "[")):
        try:
            json.loads(text)
            return "text", "application/json"
        except ValueError:
            pass
    return "text", {
        ".md": "text/markdown",
        ".yaml": "application/yaml",
        ".yml": "application/yaml",
    }.get(Path(name).suffix.lower(), "text/plain")


def jpeg(image, edge):
    small = image.copy()
    small.thumbnail((edge, edge))
    out = io.BytesIO()
    small.convert("RGB").save(out, "JPEG", quality=90)
    return out.getvalue()


def areas(image):
    # Preserve native resolution and global coordinates on large screenshots.
    nx = min(3, math.ceil(image.width / 3300))
    ny = min(3, math.ceil(image.height / 3300))
    for j in range(ny):
        for i in range(nx):
            x, y = i * image.width // nx, j * image.height // ny
            yield (
                x,
                y,
                image.crop((x, y, (i + 1) * image.width // nx, (j + 1) * image.height // ny)),
            )


def read_words(api, image):
    import tesserocr as tess

    lines = []
    words = []
    for x, y, tile in areas(image):
        api.SetImage(tile)
        api.Recognize(timeout=20000)
        it = api.GetIterator()
        if not it:
            continue
        for word in tess.iterate_level(it, tess.RIL.WORD):
            label = word.GetUTF8Text(tess.RIL.WORD)
            if not label:
                continue
            if len(words) >= 12000:
                raise ValueError("Слишком много блоков OCR")
            a, b, c, d = word.BoundingBox(tess.RIL.WORD)
            confidence = round(word.Confidence(tess.RIL.WORD), 1)
            if not lines or word.IsAtBeginningOf(tess.RIL.TEXTLINE):
                lines.append([])
            item = dict(text=label, box=[a + x, b + y, c + x, d + y], confidence=confidence)
            lines[-1].append(item)
            words.append(item)
    return lines, words


def grid(lines):
    rows = []
    for line in lines:
        cells = []
        right = None
        for word in line:
            a, b, c, d = word["box"]
            if right is None or a - right > max(16, d - b):
                cells.append(dict(value="", state="approximate", x=a))
            cell = cells[-1]
            cell["value"] = (cell["value"] + " " + word["text"]).strip()
            if word["confidence"] < 65:
                cell["state"] = "uncertain"
            right = c
        if len(cells) >= 2:
            rows.append(cells)
    return [dict(method="approximate", rows=rows)] if len(rows) >= 2 else []


def picture(image, options, ocr=True, region=None):
    started = time.perf_counter()
    check_size(image)
    image = ImageOps.exif_transpose(image)
    if region:
        a, b, c, d = region
        if not (0 <= a < c <= image.width and 0 <= b < d <= image.height):
            raise ValueError("Область вне изображения")
        image = image.crop(region)
    if "A" in image.getbands() or "transparency" in image.info:
        flat = Image.new("RGB", image.size, "white")
        rgba = image.convert("RGBA")
        flat.paste(rgba, mask=rgba.getchannel("A"))
        image = flat
    if not ocr:
        return (
            "",
            dict(size=image.size, region=region, prepare_ms=ms(started)),
            jpeg(image, options.vision_edge),
        )
    import tesserocr as tess

    gray = ImageOps.autocontrast(image.convert("L"))
    if options.quality == "clean":
        gray = gray.filter(ImageFilter.MedianFilter(3))
    if options.quality == "binary":
        gray = gray.point(lambda v: 255 if v > 140 else 0)
    if gray.resize((1, 1)).getpixel((0, 0)) < 110:
        gray = ImageOps.invert(gray)
    prepare = ms(started)
    start = time.perf_counter()
    best = -1
    with tess.PyTessBaseAPI(
        path=str(DATA), lang=options.language, psm=tess.PSM.SINGLE_BLOCK
    ) as api:
        for angle in (0, 90, 270, 180):
            rows, blocks = read_words(api, gray.rotate(angle, expand=True) if angle else gray)
            score = sum(len(w["text"]) * max(0, w["confidence"] - 40) for w in blocks)
            conf = round(sum(w["confidence"] for w in blocks) / max(1, len(blocks)), 1)
            if score > best:
                best = score
                result = rows, blocks, angle, conf
            if conf >= 82 and score > 120 or not angle and not blocks and not gray.getbbox():
                break
    rows, blocks, angle, conf = result
    text = "\n".join(" ".join(w["text"] for w in line) for line in rows)
    view = image.rotate(angle, expand=True) if angle else image
    return (
        text,
        dict(
            **ocr_info(),
            language=options.language,
            quality=options.quality,
            rotation=angle,
            region=region,
            confidence=conf,
            uncertain=not blocks or any(w["confidence"] < 65 for w in blocks),
            blocks=blocks,
            tables=grid(rows),
            size=view.size,
            ocr_ms=ms(start),
            prepare_ms=prepare,
        ),
        jpeg(view, options.vision_edge),
    )


def ms(start):
    return round((time.perf_counter() - start) * 1000, 2)


def office_tables(data, options, skip):
    from openpyxl import load_workbook

    # read_only prevents expanding sparse ranges into in-memory worksheets.
    book, cached = [
        load_workbook(io.BytesIO(data), read_only=True, data_only=flag, keep_links=False)
        for flag in (False, True)
    ]
    try:
        count = len(book.worksheets)
        if not 0 < count <= options.max_pages:
            raise ValueError("Недопустимое количество листов")
        for number, sheet in enumerate(book.worksheets, 1):
            if number <= skip:
                continue
            if (
                (sheet.max_column or 1) > 512
                or (sheet.max_row or 1) > 50000
                or (sheet.max_row or 1) * (sheet.max_column or 1) > 100000
            ):
                raise ValueError("Слишком большой диапазон XLSX")
            lines = ["# " + sheet.title]
            rows = []
            for n, (row, values) in enumerate(
                zip(sheet.rows, cached[sheet.title].rows, strict=True), 1
            ):
                if n > 50000 or len(row) > 512 or n * len(row) > 100000:
                    raise ValueError("Слишком много ячеек")
                cells = []
                parts = []
                for cell, value in zip(row, values, strict=True):
                    formula = cell.data_type == "f"
                    actual = value.value if formula else cell.value
                    item = dict(
                        type=cell.data_type,
                        value=actual,
                        state="confirmed"
                        if actual is not None
                        else "uncertain"
                        if formula
                        else "empty",
                    )
                    if formula:
                        item["formula"] = str(cell.value)
                    parts.append(
                        (str(cell.value) + " → " if formula else "")
                        + (str(actual) if actual is not None else "?" if formula else "")
                    )
                    cells.append(item)
                rows.append(cells)
                lines.append("\t".join(parts))
            yield (
                count,
                "openpyxl",
                "\n".join(lines),
                dict(
                    tables=[
                        dict(
                            sheet=sheet.title,
                            range=sheet.calculate_dimension(force=True),
                            rows=rows,
                        )
                    ]
                ),
                None,
            )
    finally:
        book.close()
        cached.close()


def text_grid(text):
    rows = [re.split(r"\t| {3,}", line.strip()) for line in text.splitlines()]
    aligned = [row for row in rows if len(row) > 1]
    return [dict(method="approximate", rows=aligned)] if len(aligned) > 1 else []


def decode(data, kind, options, ocr, skip, region):
    if kind == "pdf":
        import pypdfium2 as pdf

        with pdf.PdfDocument(data) as doc:
            count = len(doc)
            if not 0 < count <= options.max_pages:
                raise ValueError("Превышен лимит страниц PDF")
            for n in range(skip, count):
                page = doc[n]
                try:
                    layer = page.get_textpage()
                    text = layer.get_text_bounded().strip()
                    layer.close()
                    if len(re.sub(r"\W", "", text)) >= 12:
                        yield (
                            count,
                            "pdfium",
                            text,
                            dict(
                                headings=[
                                    line
                                    for line in text.splitlines()
                                    if line.isupper() and len(line) < 100
                                ][:64],
                                tables=text_grid(text),
                            ),
                            None,
                        )
                    else:
                        start = time.perf_counter()
                        scale = options.pdf_dpi / 72
                        width, height = page.get_size()
                        if not (
                            0 < width * height * scale**2 < PIXELS
                            and max(width, height) * scale <= 20000
                        ):
                            raise ValueError("Недопустимый размер страницы")
                        bitmap = page.render(scale=scale)
                        image = bitmap.to_pil().copy()
                        bitmap.close()
                        elapsed = ms(start)
                        recognized, details, preview = picture(image, options, ocr)
                        details.update(render_ms=elapsed, dpi=options.pdf_dpi, layer=text)
                        yield (
                            count,
                            "tesseract" if ocr else "pdfium",
                            recognized or text,
                            details,
                            preview,
                        )
                finally:
                    page.close()
    elif kind == "xlsx":
        yield from office_tables(data, options, skip)
    elif kind == "docx":
        from docx import Document
        from docx.table import Table

        doc = Document(io.BytesIO(data))
        lines = []
        tables = []
        for node in doc.iter_inner_content():
            if isinstance(node, Table):
                rows = [[c.text for c in row.cells] for row in node.rows]
                tables.append(dict(rows=rows))
                lines.extend("\t".join(row) for row in rows)
            else:
                style = node.style.name if node.style else ""
                lines.append(
                    (
                        "# "
                        if style.startswith("Heading")
                        else "[Подпись] "
                        if style == "Caption"
                        else ""
                    )
                    + node.text
                )
        pictures = [
            rel.target_part
            for rel in doc.part.rels.values()
            if not rel.is_external and rel.reltype.endswith("/image")
        ]
        count = len(pictures) + 1
        if count > options.max_pages:
            raise ValueError("Превышен лимит иллюстраций")
        if not skip:
            yield count, "docx", "\n".join(lines), dict(tables=tables), None
        for part in pictures[max(0, skip - 1) :]:
            with Image.open(io.BytesIO(part.blob), formats=FORMATS) as image:
                yield count, "tesseract" if ocr else "image", *picture(image, options, ocr)
    elif kind == "image" and not skip:
        with Image.open(io.BytesIO(data), formats=FORMATS) as image:
            yield 1, "tesseract" if ocr else "image", *picture(image, options, ocr, region)
    elif not skip:
        text = data.decode("utf-8-sig")
        details = {}
        if kind == "csv":
            delimiter = max(",;\t", key=text.splitlines()[0].count)
            details["tables"] = [
                dict(rows=list(csv.reader(io.StringIO(text), delimiter=delimiter)))
            ]
        yield 1, kind, text, details, None


def worker(pipe, data, kind, options, ocr, skip, region):
    try:
        for count, engine, text, details, preview in decode(data, kind, options, ocr, skip, region):
            record = json.dumps(details, ensure_ascii=False, default=str)
            if len(text) > 4000000 or len(record) > 12000000:
                raise ValueError("Превышен лимит извлечённых данных")
            pipe.send((count, engine, text, record, preview))
            if not pipe.recv():
                return
        pipe.send(None)
    except (BrokenPipeError, ConnectionResetError, EOFError):
        # The previous Core no longer owns this job. The next instance resumes
        # from committed pages, so there is no peer left to receive an error.
        return
    except Exception as exc:
        with suppress(OSError, EOFError):
            pipe.send(
                str(exc)[:160]
                if type(exc) is ValueError and re.fullmatch(r"[А-Яа-яёЁA-Za-z0-9 .]+", str(exc))
                else "Ошибка декодирования: " + type(exc).__name__
            )
    finally:
        pipe.close()
