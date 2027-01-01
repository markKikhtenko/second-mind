from __future__ import annotations

from pathlib import Path

from PIL import Image


def test_windows_icon_frames_and_build_inputs() -> None:
    root = Path(__file__).parents[1]
    assets = root / "src" / "second_mind" / "assets"
    ico = assets / "app-icon.ico"
    assert ico.read_bytes() == (root / "packaging" / "app-icon.ico").read_bytes()
    with Image.open(ico) as icon, Image.open(assets / "app-icon.png") as png:
        assert icon.ico.sizes() == {(n, n) for n in (16, 20, 24, 32, 40, 48, 64, 128, 256)}
        assert icon.size == png.size == (256, 256)
        assert icon.convert("RGBA").tobytes() == png.convert("RGBA").tobytes()
        for size in icon.ico.sizes():
            frame = icon.ico.getimage(size)
            assert frame.size == size and frame.getextrema()[3] == (0, 255)


def test_installer_upgrade_test_never_uses_real_local_appdata() -> None:
    script = (
        Path(__file__).parents[1] / "packaging" / "test_installer.ps1"
    ).read_text(encoding="utf-8")

    assert "$env:LOCALAPPDATA" not in script
    assert 'Start-Core $UpgradeData $PreviousVersion' in script
    assert 'Start-Core $UpgradeData $CurrentVersion' in script
    assert "SECOND_MIND_DATA_DIR" in script
    assert "Remove-Item -LiteralPath $ResolvedTestRoot -Recurse -Force" in script


def test_in_place_update_preserves_shortcuts_and_autostart() -> None:
    root = Path(__file__).parents[1]
    installer = (root / "packaging" / "second-mind.iss").read_text(encoding="utf-8")
    updater = (root / "src" / "second_mind" / "updater.py").read_text(encoding="utf-8")

    assert "Check: ShouldCreateApplicationShortcuts" in installer
    assert "Result := (not ExistingInstallation) or IsRepairMode;" in installer
    assert "Check: ShouldApplyInitialOptions" in installer
    assert "RegKeyExists(HKCU, UninstallKey)" in installer
    assert "RegKeyExists(HKLM, UninstallKey)" in installer
    initialize = installer.split("procedure InitializeWizard();")[1].split("end;")[0]
    assert "ExpandConstant('{app}" not in initialize
    assert "SHChangeNotify(SHCNE_UPDATEITEM, SHCNF_PATHW, Path, 0)" in installer
    assert "SHCNE_ASSOCCHANGED" not in installer
    assert '"/TASKS=",' in updater

    installer_test = (root / "packaging" / "test_installer.ps1").read_text(
        encoding="utf-8"
    )
    assert '"/LOG=`"$InstallerLog`""' in installer_test
    assert "Get-Content -LiteralPath $InstallerLog -Tail 80" in installer_test


def test_frozen_core_bundles_proxy_and_tls_dependencies() -> None:
    build = (Path(__file__).parents[1] / "packaging" / "build.ps1").read_text(
        encoding="utf-8"
    )

    assert "--hidden-import aiohttp_socks" in build
    assert "--hidden-import python_socks" in build
    assert "--collect-data certifi" in build


def test_frozen_core_bundles_locked_pyav_and_ffmpeg_runtime() -> None:
    root = Path(__file__).parents[1]
    build = (root / "packaging" / "build.ps1").read_text(encoding="utf-8")
    lock = (root / "requirements-audio.lock").read_text(encoding="utf-8")

    assert "--collect-all av" in build
    assert "--copy-metadata faster-whisper" in build
    assert "--collect-data faster_whisper" in build
    assert "verify_audio_runtime.py" in build
    assert "faster-whisper==1.2.1" in lock
    assert "av==18.1.1" in lock
    packaged_test = (root / "packaging" / "test_packaged_audio.ps1").read_text(
        encoding="utf-8"
    )
    assert '@("ogg", "wav", "mp3")' in packaged_test
    assert 'whisper_model = "small"' in packaged_test
    assert "/speech/transcribe" in packaged_test


def test_ci_installs_dependencies_for_real_audio_tests() -> None:
    workflow = (
        Path(__file__).parents[1] / ".github" / "workflows" / "ci.yml"
    ).read_text(encoding="utf-8")

    assert '.[desktop,speech,dev]' in workflow
