"""Hit the installed or portable Core; no Python OCR libraries run on the client."""

import argparse
import io
import json
import os
import socket
import subprocess
import tempfile
import time
from pathlib import Path

import httpx
import openpyxl
from PIL import Image, ImageDraw, ImageFont


def verify(url):
    with httpx.Client(base_url=url + "/api/", timeout=120, trust_env=False) as client:
        image = Image.new("RGB", (1080, 180), "white")
        ImageDraw.Draw(image).text(
            (40, 48),
            "Ошибка MCU timeout 192.168.1.1",
            font=ImageFont.truetype("arial.ttf", 42),
            fill="black",
        )
        for fmt in ("PNG", "PDF", "XLSX"):
            data = io.BytesIO()
            if fmt == "XLSX":
                book = openpyxl.Workbook()
                book.active.append(["Router", 42, "=B1+1"])
                book.save(data)
            else:
                image.save(data, fmt)
            item = (
                client.post("attachments", files={"file": ("test." + fmt, data.getvalue())})
                .raise_for_status()
                .json()
            )
            path = "attachments/" + item["id"]
            try:
                response = client.post(path, json={"action": "process", "mode": "ocr"})
                if not response.is_success:
                    raise RuntimeError(response.text)
                row = client.get(path).raise_for_status().json()
                text = row["page"]["content"]
                print(fmt, ascii(text), row["timings"])
                if fmt != "XLSX":
                    assert "Ошибка" in text and "MCU" in text and "192.168.1.1" in text
                    assert row["page"]["details"]["version"].startswith("tesseract 5.")
                else:
                    assert "=B1+1" in text
            finally:
                client.delete(path).raise_for_status()


def launch(exe):
    with tempfile.TemporaryDirectory() as folder:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        url = f"http://127.0.0.1:{port}"
        Path(folder, "config.json").write_text(
            json.dumps(
                dict(
                    api_port=port,
                    llm_warmup_on_start=False,
                    automatic_update_checks=False,
                    embedding_model=None,
                )
            ),
            encoding="utf-8",
        )
        process = subprocess.Popen(
            [str(exe.resolve())],
            env={**os.environ, "SECOND_MIND_DATA_DIR": folder},
            cwd=folder,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        try:
            for _ in range(120):
                if process.poll() is not None:
                    raise RuntimeError("Core exited")
                try:
                    if (
                        httpx.get(url + "/api/ping", timeout=1, trust_env=False).json()["pid"]
                        == process.pid
                    ):
                        break
                except httpx.HTTPError:
                    time.sleep(0.5)
            else:
                raise RuntimeError("Core did not start")
            verify(url)
        finally:
            process.terminate()
            process.wait(20)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--url")
    parser.add_argument("--exe", type=Path)
    args = parser.parse_args()
    if args.url:
        verify(args.url)
    else:
        launch(args.exe)
