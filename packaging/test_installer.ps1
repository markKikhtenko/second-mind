param(
    [Parameter(Mandatory = $true)][string]$CurrentInstaller,
    [Parameter(Mandatory = $true)][string]$CurrentVersion,
    [string]$PreviousInstaller,
    [string]$PreviousVersion,
    [switch]$TestShortcutIdentity,
    [ValidateRange(1024, 65535)][int]$ApiPort = 8765
)

$ErrorActionPreference = "Stop"
$TestRoot = Join-Path $env:RUNNER_TEMP "second-mind-installer-test"
$ResolvedRunnerTemp = [System.IO.Path]::GetFullPath($env:RUNNER_TEMP)
$ResolvedTestRoot = [System.IO.Path]::GetFullPath($TestRoot)
if (-not $ResolvedTestRoot.StartsWith($ResolvedRunnerTemp, [System.StringComparison]::OrdinalIgnoreCase)) {
    throw "Installer test directory escaped RUNNER_TEMP."
}
if (Test-Path -LiteralPath $ResolvedTestRoot) {
    Remove-Item -LiteralPath $ResolvedTestRoot -Recurse -Force
}
New-Item -ItemType Directory -Path $ResolvedTestRoot | Out-Null

$InstallDir = Join-Path $ResolvedTestRoot "application"
$CoreProcess = $null
$ApiBaseUrl = "http://127.0.0.1:$ApiPort"

if ($TestShortcutIdentity -and $env:GITHUB_ACTIONS -ne "true") {
    throw "Shortcut identity testing is restricted to the disposable GitHub Actions runner."
}

function Install-SecondMind(
    [string]$Installer,
    [bool]$RequireUpdater,
    [string]$Tasks = ""
) {
    $InstallerLog = Join-Path $ResolvedTestRoot (
        "installer-{0}.log" -f [Guid]::NewGuid().ToString("N")
    )
    $process = Start-Process -FilePath $Installer -ArgumentList @(
        "/VERYSILENT",
        "/SUPPRESSMSGBOXES",
        "/NORESTART",
        "/CURRENTUSER",
        "/TASKS=$Tasks",
        "/LOG=`"$InstallerLog`"",
        "/DIR=`"$InstallDir`""
    ) -PassThru -Wait -WindowStyle Hidden
    if ($process.ExitCode -ne 0) {
        $Diagnostics = if (Test-Path -LiteralPath $InstallerLog) {
            (Get-Content -LiteralPath $InstallerLog -Tail 80) -join [Environment]::NewLine
        } else {
            "Installer log was not created."
        }
        throw "Installer failed with exit code $($process.ExitCode).`n$Diagnostics"
    }
    $core = Join-Path $InstallDir "second-mind-core\second-mind-core.exe"
    $desktop = Join-Path $InstallDir "second-mind-desktop\second-mind-desktop.exe"
    $updater = Join-Path $InstallDir "second-mind-updater.exe"
    if (-not (Test-Path -LiteralPath $core) -or -not (Test-Path -LiteralPath $desktop)) {
        throw "The installed application is incomplete."
    }
    if ($RequireUpdater -and -not (Test-Path -LiteralPath $updater)) {
        throw "The installed updater is missing."
    }
}

function Start-Core([string]$DataDir, [string]$ExpectedVersion) {
    if ($DataDir) {
        $env:SECOND_MIND_DATA_DIR = $DataDir
    } else {
        Remove-Item Env:SECOND_MIND_DATA_DIR -ErrorAction SilentlyContinue
    }
    $core = Join-Path $InstallDir "second-mind-core\second-mind-core.exe"
    # Match the production desktop launcher: the Python process exits after
    # creating a detached frozen Core process with no inherited stdio handles.
    $env:SECOND_MIND_TEST_CORE = $core
    & python -c @'
import os
import subprocess

subprocess.Popen(
    [os.environ["SECOND_MIND_TEST_CORE"]],
    stdin=subprocess.DEVNULL,
    stdout=subprocess.DEVNULL,
    stderr=subprocess.DEVNULL,
    close_fds=True,
    creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
)
'@
    if ($LASTEXITCODE -ne 0) {
        throw "Core launcher failed with exit code $LASTEXITCODE."
    }
    Remove-Item Env:SECOND_MIND_TEST_CORE -ErrorAction SilentlyContinue
    $resolvedCore = [System.IO.Path]::GetFullPath($core)
    $processDeadline = [DateTime]::UtcNow.AddSeconds(15)
    do {
        $coreProcessInfo = Get-CimInstance Win32_Process | Where-Object {
            $_.ExecutablePath -and
            [System.IO.Path]::GetFullPath($_.ExecutablePath).Equals(
                $resolvedCore,
                [System.StringComparison]::OrdinalIgnoreCase
            )
        } | Select-Object -First 1
        if ($coreProcessInfo) {
            $script:CoreProcess = Get-Process -Id $coreProcessInfo.ProcessId
            break
        }
        Start-Sleep -Milliseconds 200
    } while ([DateTime]::UtcNow -lt $processDeadline)
    if (-not $script:CoreProcess) {
        throw "Core process did not start."
    }
    $deadline = [DateTime]::UtcNow.AddSeconds(180)
    do {
        try {
            $health = Invoke-RestMethod -Uri "$ApiBaseUrl/api/ping" -TimeoutSec 3
            if ($health.version -eq $ExpectedVersion) {
                return
            }
        } catch {
            try {
                # v0.1.0 predates /api/ping; OpenAPI metadata is lightweight
                # and does not call external LLM health checks.
                $legacyMetadata = Invoke-RestMethod -Uri "$ApiBaseUrl/openapi.json" -TimeoutSec 3
                if ($legacyMetadata.info.version -eq $ExpectedVersion) {
                    return
                }
            } catch {
                Start-Sleep -Milliseconds 500
            }
        }
    } while ([DateTime]::UtcNow -lt $deadline)
    throw "Core $ExpectedVersion did not become healthy."
}

function Stop-Core {
    try {
        Invoke-RestMethod -Method Post -Uri "$ApiBaseUrl/api/system/shutdown" -TimeoutSec 5 | Out-Null
    } catch {
    }
    if ($script:CoreProcess) {
        $script:CoreProcess.WaitForExit(30000) | Out-Null
        if (-not $script:CoreProcess.HasExited) {
            $script:CoreProcess.Kill($true)
            throw "Core required forced termination."
        }
        $script:CoreProcess = $null
    }
}

function Test-InstalledDiagnostics([string]$Marker) {
    $query = "minutes=15&desktop_version=$CurrentVersion"
    $check = Invoke-RestMethod -Method Post -Uri "$ApiBaseUrl/api/diagnostics/check?$query" -TimeoutSec 45
    if ($check.version -ne $CurrentVersion -or $check.components.sqlite.state -ne "ok" -or
        $check.components.ocr.state -ne "ok" -or $check.components.telegram.state -ne "disabled" -or
        -not $check.libraries.fastapi -or -not $check.libraries.aiogram -or $check.limited) {
        throw "Installed diagnostics failed"
    }
    $zip = Join-Path $ResolvedTestRoot "diagnostics.zip"
    Invoke-WebRequest -Method Post -Uri "$ApiBaseUrl/api/diagnostics/report?$query" -OutFile $zip -TimeoutSec 45
    $archive = [System.IO.Compression.ZipFile]::OpenRead($zip)
    try {
        if ($archive.Entries.Count -ne 2) { throw "Unexpected diagnostic files" }
        foreach ($name in @("summary.txt", "report.json")) {
            $reader = [System.IO.StreamReader]::new($archive.GetEntry($name).Open())
            try { $text = $reader.ReadToEnd() } finally { $reader.Dispose() }
            if (-not $text -or $text.Contains($Marker) -or $text.Contains("Users\") -or
                $text.Contains("upgrade-marker") -or $text.Contains("telegram_bot_token")) {
                throw "Invalid diagnostic projection"
            }
            if ($name -eq "report.json" -and ($text | ConvertFrom-Json).version -ne $CurrentVersion) {
                throw "Wrong installed report version"
            }
        }
    } finally { $archive.Dispose() }
    Write-Host "Installed diagnostics and local archive verified on $CurrentVersion"
}

function Test-DesktopStartup {
    $desktop = Join-Path $InstallDir "second-mind-desktop\second-mind-desktop.exe"
    $desktopProcess = Start-Process -FilePath $desktop -ArgumentList @(
        "--theme", "dark"
    ) -PassThru -WindowStyle Hidden
    if ($desktopProcess.WaitForExit(12000)) {
        throw "Desktop crashed during startup with exit code $($desktopProcess.ExitCode)."
    }
    Stop-Process -Id $desktopProcess.Id
    $desktopProcess.WaitForExit(10000) | Out-Null
}

function Uninstall-SecondMind {
    $uninstaller = Join-Path $InstallDir "unins000.exe"
    if (Test-Path -LiteralPath $uninstaller) {
        $process = Start-Process -FilePath $uninstaller -ArgumentList @(
            "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"
        ) -PassThru -Wait -WindowStyle Hidden
        if ($process.ExitCode -ne 0) {
            throw "Uninstaller failed with exit code $($process.ExitCode)."
        }
    }
}

try {
    $CleanData = Join-Path $ResolvedTestRoot "clean-data"
    New-Item -ItemType Directory -Path $CleanData -Force | Out-Null
    @{ api_port = $ApiPort } | ConvertTo-Json |
        Set-Content -LiteralPath (Join-Path $CleanData "config.json") -Encoding UTF8
    Install-SecondMind $CurrentInstaller $true
    if ($TestShortcutIdentity) {
        $CleanShortcut = Join-Path ([Environment]::GetFolderPath("Desktop")) "Second Mind.lnk"
        if (Test-Path -LiteralPath $CleanShortcut) {
            throw "Clean install with /TASKS= unexpectedly created a desktop shortcut."
        }
    }
    Start-Core $CleanData $CurrentVersion
    $ProfileState = Invoke-RestMethod -Uri "$ApiBaseUrl/api/profile"
    if ($ProfileState.settings.learning -ne 0) { throw "Learning must be opt-in" }
    $Workspace = Invoke-RestMethod -Uri "$ApiBaseUrl/api/workspace"
    if ($Workspace.background.settings.mode -ne "reactive") { throw "Workspace must be opt-in" }
    $Goal = Invoke-RestMethod -Method Post -Uri "$ApiBaseUrl/api/workspace/create_goal" -ContentType "application/json" -Body '{"title":"Test goal","status":"active"}'
    if ($Goal.status -ne 'active') { throw "Installed workspace failed to save a goal" }
    $Entry = Invoke-RestMethod -Method Put -Uri "$ApiBaseUrl/api/profile/entries" `
        -ContentType "application/json" -Body '{"category":"style","kind":"preference","value":"Concise answers","confirm":true}'
    if ($Entry.status -ne 'confirmed') { throw "Profile CRUD smoke failed" }
    Invoke-RestMethod -Method Delete -Uri "$ApiBaseUrl/api/profile/entries/$($Entry.id)" | Out-Null
    $Python = Join-Path (Split-Path -Parent $PSScriptRoot) ".venv\Scripts\python.exe"
    & $Python (Join-Path $PSScriptRoot "verify_multimodal.py") --url $ApiBaseUrl
    if ($LASTEXITCODE -ne 0) { throw "Installed OCR/PDF/XLSX verification failed" }
    $created = Invoke-RestMethod -Method Post -Uri "$ApiBaseUrl/api/tasks" `
        -ContentType "application/json" -Body '{"title":"clean-install-marker"}'
    if (-not $created.id) { throw "Clean install API smoke test failed." }
    Invoke-RestMethod -Method Patch -Uri "$ApiBaseUrl/api/settings" `
        -ContentType "application/json" `
        -Body '{"setup_completed":true,"automatic_update_checks":true}' | Out-Null
    Test-InstalledDiagnostics "clean-install-marker"
    Test-DesktopStartup
    Stop-Core
    Uninstall-SecondMind
    if (-not (Test-Path -LiteralPath (Join-Path $CleanData "second-mind.db"))) {
        throw "Uninstall removed user data."
    }

    if ($PreviousInstaller) {
        $UpgradeData = Join-Path $ResolvedTestRoot "upgrade-data"
        New-Item -ItemType Directory -Path $UpgradeData -Force | Out-Null
        @{ api_port = $ApiPort } | ConvertTo-Json |
            Set-Content -LiteralPath (Join-Path $UpgradeData "config.json") -Encoding UTF8
        $UpgradeTasks = if ($TestShortcutIdentity) { "desktopicon,autostart" } else { "" }
        $DesktopShortcut = Join-Path ([Environment]::GetFolderPath("Desktop")) "Second Mind.lnk"
        if ($TestShortcutIdentity -and (Test-Path -LiteralPath $DesktopShortcut)) {
            throw "Disposable runner unexpectedly already has the Second Mind desktop shortcut."
        }
        Install-SecondMind $PreviousInstaller $false $UpgradeTasks
        $ShortcutIdentity = $null
        $ShortcutHash = $null
        $CustomAutostart = $null
        if ($TestShortcutIdentity) {
            if (-not (Test-Path -LiteralPath $DesktopShortcut)) {
                throw "Initial install did not create the requested desktop shortcut."
            }
            $ShortcutIdentity = (fsutil file queryfileid $DesktopShortcut | Out-String).Trim()
            $ShortcutHash = (Get-FileHash -LiteralPath $DesktopShortcut -Algorithm SHA256).Hash
            $CustomAutostart = '"C:\custom-user-location\second-mind-core.exe" --preserved'
            Set-ItemProperty -LiteralPath "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run" `
                -Name "SecondMindCore" -Value $CustomAutostart
        }
        Start-Core $UpgradeData $PreviousVersion
        $SavedTask = Invoke-RestMethod -Method Post -Uri "$ApiBaseUrl/api/tasks" `
            -ContentType "application/json" -Body '{"title":"upgrade-preservation-marker"}'
        $SavedGoal = Invoke-RestMethod -Method Post -Uri "$ApiBaseUrl/api/workspace/create_goal" `
            -ContentType "application/json" -Body (@{title="Workspace marker"; task=@($SavedTask.id)} | ConvertTo-Json)
        $SavedEntry = Invoke-RestMethod -Method Put -Uri "$ApiBaseUrl/api/profile/entries" `
            -ContentType "application/json" -Body '{"category":"style","kind":"preference","value":"Concise answers","confirm":true}'
        Invoke-RestMethod -Method Patch -Uri "$ApiBaseUrl/api/settings" `
            -ContentType "application/json" -Body '{"setup_completed":true,"llm_model":"upgrade-marker","llm_warmup_on_start":false,"telegram_allowed_user_ids":[123456],"telegram_show_transcript":true}' | Out-Null
        if ($TestShortcutIdentity) {
            # Only the disposable Actions runner may write a Credential Manager fixture.
            Invoke-RestMethod -Method Patch -Uri "$ApiBaseUrl/api/settings" `
                -ContentType "application/json" -Body '{"telegram_token":"upgrade-test-placeholder"}' | Out-Null
        }
        Invoke-RestMethod -Method Put -Uri "$ApiBaseUrl/api/integrations/google-calendar" `
            -ContentType "application/json" -Body '{"client_id":"upgrade-marker.apps.googleusercontent.com","read":true,"write":false,"timezone":"Asia/Tokyo"}' | Out-Null
        $UpgradeDatabase = Join-Path $UpgradeData "second-mind.db"
        if (-not (Test-Path -LiteralPath $UpgradeDatabase)) {
            throw "Previous version did not create its database in the isolated profile."
        }
        Stop-Core

        Install-SecondMind $CurrentInstaller $true
        if ($TestShortcutIdentity) {
            $ExpectedIcon = Get-FileHash -LiteralPath (Join-Path $PSScriptRoot "app-icon.ico")
            $InstalledIcon = Get-FileHash -LiteralPath (Join-Path $InstallDir "app-icon.ico")
            if ($ExpectedIcon.Hash -ne $InstalledIcon.Hash) {
                throw "Upgrade did not replace the icon at the existing shortcut's path."
            }
            if (-not (Test-Path -LiteralPath $DesktopShortcut)) {
                throw "Upgrade removed the existing desktop shortcut."
            }
            $IdentityAfter = (fsutil file queryfileid $DesktopShortcut | Out-String).Trim()
            $HashAfter = (Get-FileHash -LiteralPath $DesktopShortcut -Algorithm SHA256).Hash
            if ($IdentityAfter -ne $ShortcutIdentity -or $HashAfter -ne $ShortcutHash) {
                throw "Upgrade recreated or modified the existing desktop shortcut."
            }
            $AutostartAfter = Get-ItemPropertyValue `
                -LiteralPath "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run" `
                -Name "SecondMindCore"
            if ($AutostartAfter -ne $CustomAutostart) {
                throw "Upgrade changed the user-managed autostart value."
            }
            Remove-Item -LiteralPath $DesktopShortcut -Force
            Install-SecondMind $CurrentInstaller $true "desktopicon"
            if (Test-Path -LiteralPath $DesktopShortcut) {
                throw "In-place update recreated a shortcut removed by the user."
            }
        }
        Start-Core $UpgradeData $CurrentVersion
        Test-InstalledDiagnostics $SavedTask.title
        $Calendar = (Invoke-RestMethod -Uri "$ApiBaseUrl/api/integrations") | Where-Object { $_.id -eq "google-calendar" }
        if ($Calendar.config.timezone -ne "Asia/Tokyo" -or $Calendar.oauth.client_id -ne "upgrade-marker.apps.googleusercontent.com" -or
            -not $Calendar.permissions.read -or $Calendar.permissions.write) {
            throw "Upgrade did not preserve calendar configuration."
        }
        $Workspace = Invoke-RestMethod -Uri "$ApiBaseUrl/api/workspace"
        if ($Workspace.background.settings.mode -ne "reactive" -or $Workspace.goals.Count -ne 1 -or
            $Workspace.goals[0].id -ne $SavedGoal.id -or $Workspace.goals[0].task -notcontains $SavedTask.id) {
            throw "Upgrade did not preserve the workspace goal and its linked task."
        }
        $Storage = Invoke-RestMethod -Uri "$ApiBaseUrl/api/storage"
        if ($Storage.schema_version -lt 10) { throw "Upgrade did not migrate the database" }
        $ProfileState = Invoke-RestMethod -Uri "$ApiBaseUrl/api/profile"
        if ($ProfileState.settings.learning -ne 0 -or $ProfileState.entries.Count -ne 1 -or
            $ProfileState.entries[0].id -ne $SavedEntry.id -or $ProfileState.entries[0].value -ne $SavedEntry.value -or
            $ProfileState.entries[0].status -ne 'confirmed') {
            throw "Upgrade did not preserve the confirmed profile and learning settings."
        }
        $tasks = Invoke-RestMethod -Uri "$ApiBaseUrl/api/tasks"
        $settings = Invoke-RestMethod -Uri "$ApiBaseUrl/api/settings"
        if ($TestShortcutIdentity) {
            if (-not $settings.telegram_token_configured) { throw "Telegram token was lost." }
            & .\.venv\Scripts\python.exe -c "import keyring; assert keyring.get_password('SecondMind', 'telegram_bot_token') == 'upgrade-test-placeholder'"
            if ($LASTEXITCODE -ne 0) { throw "Telegram credential changed during upgrade." }
        }
        if (-not ($tasks.title -contains "upgrade-preservation-marker")) {
            throw "Upgrade did not preserve the database."
        }
        if (-not $settings.setup_completed) {
            throw "Upgrade did not preserve settings."
        }
        if ($settings.llm_model -ne "upgrade-marker" -or $settings.llm_warmup_on_start -or
            $settings.telegram_allowed_user_ids -notcontains 123456 -or -not $settings.telegram_show_transcript) {
            throw "Upgrade did not preserve model and Telegram configuration."
        }
        Stop-Core
        Uninstall-SecondMind
        if (-not (Test-Path -LiteralPath $UpgradeDatabase)) {
            throw "Upgrade uninstall removed user data."
        }
    }
} finally {
    if ($script:CoreProcess) {
        try { Stop-Core } catch { $script:CoreProcess.Kill($true) }
    }
    Remove-Item Env:SECOND_MIND_DATA_DIR -ErrorAction SilentlyContinue
    Remove-Item Env:SECOND_MIND_TEST_CORE -ErrorAction SilentlyContinue
    if (Test-Path -LiteralPath $ResolvedTestRoot) {
        Remove-Item -LiteralPath $ResolvedTestRoot -Recurse -Force
    }
    if ($TestShortcutIdentity) {
        $CleanupShortcut = Join-Path ([Environment]::GetFolderPath("Desktop")) "Second Mind.lnk"
        Remove-Item -LiteralPath $CleanupShortcut -Force -ErrorAction SilentlyContinue
        Remove-ItemProperty `
            -LiteralPath "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run" `
            -Name "SecondMindCore" -ErrorAction SilentlyContinue
    }
}
