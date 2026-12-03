from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version
from typing import Any


def _package_version(name: str) -> str | None:
    try:
        return version(name)
    except PackageNotFoundError:
        return None


def audio_runtime_info() -> dict[str, Any]:
    result: dict[str, Any] = {
        "faster_whisper": _package_version("faster-whisper"),
        "pyav": _package_version("av"),
        "ffmpeg": {},
    }
    try:
        import av

        result["ffmpeg"] = {
            name: ".".join(str(part) for part in library_version)
            for name, library_version in av.library_versions.items()
        }
    except (ImportError, OSError):
        pass
    return result
