param(
    [Parameter(Mandatory = $true)][string]$CoreDirectory,
    [string]$AudioDirectory = "tests\fixtures\audio",
    [ValidateRange(0, 65535)][int]$ApiPort = 0
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$Core = Join-Path ([System.IO.Path]::GetFullPath($CoreDirectory)) "second-mind-core.exe"
$AudioRoot = [System.IO.Path]::GetFullPath((Join-Path $ProjectRoot $AudioDirectory))
if (-not (Test-Path -LiteralPath $Core)) { throw "Packaged Core was not found: $Core" }

$TempBase = if ($env:RUNNER_TEMP) { $env:RUNNER_TEMP } else { $env:TEMP }
$ResolvedTempBase = [System.IO.Path]::GetFullPath($TempBase)
$TestRoot = [System.IO.Path]::GetFullPath(
    (Join-Path $ResolvedTempBase "second-mind-packaged-audio-test")
)
if (-not $TestRoot.StartsWith($ResolvedTempBase, [System.StringComparison]::OrdinalIgnoreCase)) {
    throw "Packaged audio test directory escaped the temporary directory."
}
if (Test-Path -LiteralPath $TestRoot) {
    Remove-Item -LiteralPath $TestRoot -Recurse -Force
}
New-Item -ItemType Directory -Path $TestRoot | Out-Null

if ($ApiPort -eq 0) {
    $Listener = [System.Net.Sockets.TcpListener]::new(
        [System.Net.IPAddress]::Loopback, 0
    )
    $Listener.Start()
    $ApiPort = ([System.Net.IPEndPoint]$Listener.LocalEndpoint).Port
    $Listener.Stop()
}
$ApiBase = "http://127.0.0.1:$ApiPort/api"
$PreviousDataDir = $env:SECOND_MIND_DATA_DIR
$Process = $null

try {
    $Config = @{
        data_dir = $TestRoot
        api_host = "127.0.0.1"
        api_port = $ApiPort
        llm_warmup_on_start = $false
        whisper_model = "small"
        whisper_device = "cpu"
        whisper_compute_type = "int8"
        whisper_language = "ru"
        automatic_update_checks = $false
        automatic_backups = $false
    } | ConvertTo-Json
    [System.IO.File]::WriteAllText(
        (Join-Path $TestRoot "config.json"),
        $Config,
        [System.Text.UTF8Encoding]::new($false)
    )
    $env:SECOND_MIND_DATA_DIR = $TestRoot
    $CoreStdout = Join-Path $TestRoot "core-stdout.log"
    $CoreStderr = Join-Path $TestRoot "core-stderr.log"
    $Process = Start-Process -FilePath $Core -PassThru -WindowStyle Hidden `
        -RedirectStandardOutput $CoreStdout -RedirectStandardError $CoreStderr

    $Ready = $false
    for ($Attempt = 0; $Attempt -lt 60; $Attempt++) {
        try {
            $Ping = Invoke-RestMethod -Uri "$ApiBase/ping" -TimeoutSec 2
            if ($Ping.pid -eq $Process.Id) { $Ready = $true; break }
        } catch {
            Start-Sleep -Milliseconds 500
        }
    }
    if (-not $Ready) {
        $CoreError = if (Test-Path -LiteralPath $CoreStderr) {
            [System.IO.File]::ReadAllText($CoreStderr)
        } else { "no stderr log" }
        throw "Packaged Core did not become ready. $CoreError"
    }

    $Health = Invoke-RestMethod -Uri "$ApiBase/health" -TimeoutSec 10
    if ($Health.speech.runtime.faster_whisper -ne "1.2.1") {
        throw "Packaged Core has unexpected faster-whisper version."
    }
    if ($Health.speech.runtime.pyav -ne "18.1.1") {
        throw "Packaged Core has unexpected PyAV version."
    }
    if (-not $Health.speech.runtime.ffmpeg.libavcodec) {
        throw "Packaged Core did not load the bundled FFmpeg libraries."
    }

    foreach ($Extension in @("ogg", "wav", "mp3")) {
        $Audio = Get-Item -LiteralPath (Join-Path $AudioRoot "russian-voice.$Extension")
        try {
            $Result = Invoke-RestMethod -Uri "$ApiBase/speech/transcribe" -Method Post `
                -Form @{ file = $Audio } -TimeoutSec 1800
        } catch {
            try {
                Invoke-RestMethod -Uri "$ApiBase/system/shutdown" -Method Post `
                    -TimeoutSec 3 | Out-Null
            } catch {}
            if ($Process -and -not $Process.HasExited) {
                [void]$Process.WaitForExit(10000)
            }
            $CoreError = if (Test-Path -LiteralPath $CoreStderr) {
                [System.IO.File]::ReadAllText($CoreStderr)
            } else { "no stderr log" }
            throw "Packaged Core failed $Extension transcription. $CoreError"
        }
        $Recognized = $Result.text.ToLowerInvariant()
        if ($Result.language -ne "ru" -or $Recognized -notmatch "провер") {
            throw "Packaged Core failed Russian $Extension transcription: $($Result.text)"
        }
        Write-Host "Packaged Core decoded and transcribed $Extension ($($Result.language))."
    }
} finally {
    try { Invoke-RestMethod -Uri "$ApiBase/system/shutdown" -Method Post -TimeoutSec 3 | Out-Null } catch {}
    if ($Process -and -not $Process.HasExited) {
        if (-not $Process.WaitForExit(10000)) { Stop-Process -Id $Process.Id -Force }
    }
    if ($null -eq $PreviousDataDir) {
        Remove-Item Env:SECOND_MIND_DATA_DIR -ErrorAction SilentlyContinue
    } else {
        $env:SECOND_MIND_DATA_DIR = $PreviousDataDir
    }
    if (Test-Path -LiteralPath $TestRoot) {
        Remove-Item -LiteralPath $TestRoot -Recurse -Force
    }
}
