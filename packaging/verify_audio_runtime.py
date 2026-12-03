from __future__ import annotations

import importlib.metadata
import json

import av

EXPECTED = {"faster-whisper": "1.2.1", "av": "18.1.1"}


def main() -> None:
    installed = {name: importlib.metadata.version(name) for name in EXPECTED}
    if installed != EXPECTED:
        raise SystemExit(f"Incompatible audio dependencies: {installed}; expected {EXPECTED}")
    required_codecs = {"libopus", "libmp3lame", "pcm_s16le"}
    missing = required_codecs.difference(av.codecs_available)
    if missing:
        raise SystemExit(f"PyAV is missing required codecs: {sorted(missing)}")
    print(
        json.dumps(
            {
                "packages": installed,
                "ffmpeg": {
                    name: ".".join(str(part) for part in version)
                    for name, version in av.library_versions.items()
                },
                "required_codecs": sorted(required_codecs),
            },
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
