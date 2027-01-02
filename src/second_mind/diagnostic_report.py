"""Report fields shared by Core and the standalone Desktop recovery path."""

import io
import json
import platform
import re
import shutil
import sqlite3
import time
import zipfile
from datetime import UTC, datetime

import psutil

from . import __version__
from .diagnostic_log import COMPONENTS, PERIODS, REASONS, STATES, timestamp
from .runtime_info import _package_version
from .system import diagnostics


def numeric_version(value):
    return (
        value
        if isinstance(value, str) and re.fullmatch(r"[0-9]{1,6}(?:\.[0-9]{1,6}){1,4}", value)
        else None
    )


def last_update(directory):
    path = directory / "updates" / "last-update.json"
    try:
        if path.stat().st_size > 65536:
            return {"status": "invalid"}
        raw = json.loads(path.read_bytes())
        valid = (
            "waiting_for_app",
            "stopping_core",
            "backing_up",
            "installing",
            "validating",
            "succeeded",
            "rolling_back",
            "rolled_back",
            "rollback_failed",
            "failed",
        )
        status = raw.get("status")
        return {
            "status": status if status in valid else "unknown",
            "from_version": numeric_version(raw.get("from_version")),
            "to_version": numeric_version(raw.get("to_version")),
            "updated_at": timestamp(raw.get("updated_at")),
        }
    except FileNotFoundError:
        return {"status": "none"}
    except (OSError, ValueError, AttributeError, RecursionError):
        return {"status": "invalid"}


def base_report(directory, minutes, desktop_version=None, qt_version=None, *, limited=False):
    if minutes not in PERIODS:
        raise ValueError("Неизвестный период отчёта")
    checks = {"core": {"state": "offline", "code": "connection"} if limited else {"state": "ok"}}
    checks["desktop"] = (
        {"state": "ok"}
        if desktop_version == __version__
        else {"state": "warning", "code": "version"}
        if desktop_version
        else {"state": "offline"}
    )
    hardware = {
        "logical_cpus": psutil.cpu_count(),
        "physical_cores": psutil.cpu_count(logical=False),
    }
    try:
        info = diagnostics()
        hardware.update(
            {
                k: info[k]
                for k in ("cpu_percent", "ram_used_bytes", "ram_total_bytes", "ram_percent")
                if type(info.get(k)) in (int, float)
            }
        )
        gpu = info.get("gpu") or {}
        hardware.update(
            {
                k: gpu[k]
                for k in ("vram_used_mb", "vram_total_mb", "utilization_percent")
                if type(gpu.get(k)) in (int, float)
            }
        )
        for key, percent in (
            ("ram", hardware.get("ram_percent")),
            (
                "vram",
                hardware.get("vram_used_mb", 0) * 100 / hardware["vram_total_mb"]
                if hardware.get("vram_total_mb")
                else None,
            ),
        ):
            checks[key] = (
                {"state": "offline"}
                if percent is None
                else {"state": "warning", "code": "memory"}
                if percent >= 95
                else {"state": "ok"}
            )
    except (OSError, ImportError, psutil.Error):
        checks["ram"] = checks["vram"] = {"state": "offline", "code": "probe"}
    try:
        disk = shutil.disk_usage(directory)
        hardware.update(disk_free_bytes=disk.free, disk_total_bytes=disk.total)
        checks["disk"] = (
            {"state": "warning", "code": "space"} if disk.free < 2**30 else {"state": "ok"}
        )
    except OSError:
        checks["disk"] = {"state": "offline", "code": "probe"}
    libraries = {
        name: numeric_version(_package_version(name))
        for name in (
            "fastapi",
            "httpx",
            "pydantic",
            "psutil",
            "aiogram",
            "mcp",
            "faster-whisper",
            "av",
            "tesserocr",
            "Pillow",
        )
    }
    libraries.update(
        sqlite=sqlite3.sqlite_version,
        python=platform.python_version(),
        qt=numeric_version(qt_version),
    )
    update = last_update(directory)
    checks["updates"] = (
        {"state": "warning", "code": "failed"}
        if update["status"] in ("failed", "rolled_back", "rollback_failed", "invalid")
        else {"state": "ok"}
    )
    return dict(
        version=__version__,
        desktop_version=numeric_version(desktop_version),
        os=platform.system(),
        os_version=numeric_version(platform.version()),
        architecture=platform.machine()
        if platform.machine() in ("AMD64", "x86_64", "ARM64", "aarch64", "x86", "i386")
        else "other",
        created_at=datetime.now(UTC).isoformat(),
        minutes=minutes,
        limited=limited,
        hardware=hardware,
        libraries=libraries,
        update=update,
        components=checks,
        errors=[],
    )


def describe(key, check):
    text = f"{COMPONENTS[key]} — {STATES[check['state']]}"
    if check.get("code") in REASONS:
        cause, action = REASONS[check["code"]]
        text += f". {cause}. {action}"
    return text


def archive(report):
    """Only call with the allowlisted local snapshot, never a health/config dump."""
    lines = [f"Second Mind {__version__} · {PERIODS[report['minutes']]}", report["created_at"]]
    if report["limited"]:
        lines.append("Ограниченный отчёт Desktop. Данные Core недоступны.")
    issues = [
        describe(key, check)
        for key, check in report["components"].items()
        if check["state"] in ("error", "warning", "offline") and check.get("code")
    ]
    lines.extend(issues or ["Текущих ошибок и предупреждений не обнаружено."])
    if report["errors"]:
        lines.append("Последние события за выбранный период")
        for item in report["errors"][:10]:
            lines.append(
                f"{COMPONENTS[item['component']]} · {item['cause']} × {item['count']}. {item['action']}"
            )
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("summary.txt", "\n".join(lines) + "\n")
        z.writestr("report.json", json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
    return output.getvalue()


def save_archive(directory, content):
    folder = directory / "diagnostics"
    folder.mkdir(parents=True, exist_ok=True)
    for _ in range(3):
        path = folder / datetime.now().strftime("SecondMind-Diagnostics-%Y%m%d-%H%M%S.zip")
        try:
            with path.open("xb") as stream:
                stream.write(content)
            return path
        except FileExistsError:
            time.sleep(1)
    raise FileExistsError("Не удалось выбрать свободное имя отчёта")
