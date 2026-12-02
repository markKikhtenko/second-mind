from __future__ import annotations

from pathlib import Path


def test_installer_upgrade_test_never_uses_real_local_appdata() -> None:
    script = (
        Path(__file__).parents[1] / "packaging" / "test_installer.ps1"
    ).read_text(encoding="utf-8")

    assert "$env:LOCALAPPDATA" not in script
    assert 'Start-Core $UpgradeData $PreviousVersion' in script
    assert 'Start-Core $UpgradeData $CurrentVersion' in script
    assert "SECOND_MIND_DATA_DIR" in script
    assert "Remove-Item -LiteralPath $ResolvedTestRoot -Recurse -Force" in script
