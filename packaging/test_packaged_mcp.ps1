param(
    [Parameter(Mandatory = $true)][string]$CoreDirectory,
    [Parameter(Mandatory = $true)][string]$McpDirectory,
    [ValidateRange(0, 65535)][int]$ApiPort = 0
)

$ErrorActionPreference = "Stop"
$Core = Join-Path ([System.IO.Path]::GetFullPath($CoreDirectory)) "second-mind-core.exe"
$Mcp = Join-Path ([System.IO.Path]::GetFullPath($McpDirectory)) "second-mind-mcp.exe"
if (-not (Test-Path -LiteralPath $Core)) { throw "Packaged Core was not found: $Core" }
if (-not (Test-Path -LiteralPath $Mcp)) { throw "Packaged MCP server was not found: $Mcp" }

$TempBase = if ($env:RUNNER_TEMP) { $env:RUNNER_TEMP } else { $env:TEMP }
$ResolvedTempBase = [System.IO.Path]::GetFullPath($TempBase)
$TestRoot = [System.IO.Path]::GetFullPath(
    (Join-Path $ResolvedTempBase "second-mind-packaged-mcp-test")
)
if (-not $TestRoot.StartsWith($ResolvedTempBase, [System.StringComparison]::OrdinalIgnoreCase)) {
    throw "Packaged MCP test directory escaped the temporary directory."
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

    $Payload = @{
        name = "Packaged Second Mind MCP"
        transport = "stdio"
        command = $Mcp
        args = @()
        executable_approved = $true
    } | ConvertTo-Json -Depth 4
    $Server = Invoke-RestMethod -Uri "$ApiBase/mcp/servers" -Method Post `
        -ContentType "application/json" -Body $Payload -TimeoutSec 20
    $Connected = Invoke-RestMethod -Uri "$ApiBase/mcp/servers/$($Server.id)/enabled" `
        -Method Patch -ContentType "application/json" -Body '{"enabled":true}' `
        -TimeoutSec 60
    if ($Connected.state -ne "connected") {
        throw "Packaged MCP server did not connect: $($Connected.last_error)"
    }
    $Tools = Invoke-RestMethod -Uri "$ApiBase/integrations/tools" -TimeoutSec 20
    $Discovered = @($Tools | Where-Object { $_.integration_id -eq $Server.integration_id })
    if ($Discovered.Count -lt 4) {
        throw "Packaged MCP discovery returned only $($Discovered.Count) tools."
    }
    Write-Host "Packaged Core discovered $($Discovered.Count) tools from packaged MCP server."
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
