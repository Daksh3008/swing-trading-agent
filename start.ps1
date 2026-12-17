# One-command launcher for the Swing Trading Agent.
#
# Creates a local virtual environment, installs the project on first run, then
# starts BOTH web desks:
#   - the momentum paper desk   http://127.0.0.1:8000
#   - the breakout desk         http://127.0.0.1:8001
#
#   powershell -ExecutionPolicy Bypass -File .\start.ps1
#   powershell -ExecutionPolicy Bypass -File .\start.ps1 -Daily   # sync + scan + track, both desks
#   powershell -ExecutionPolicy Bypass -File .\start.ps1 -Stop    # stop both desks
#   powershell -ExecutionPolicy Bypass -File .\start.ps1 -Test
#
# Everything after installation is idempotent, so this is safe to run daily.

#requires -Version 5.1

[CmdletBinding()]
param(
    [int]$Port = 8000,
    [int]$SwarmPort = 8001,
    [string]$HostName = "127.0.0.1",
    [string]$Config = "",
    [switch]$Bootstrap,
    [switch]$Sync,
    [switch]$Scan,
    [switch]$Track,
    [switch]$Daily,
    [switch]$Stop,
    [switch]$Test,
    [switch]$Reinstall,
    [switch]$NoVenv,
    [switch]$NoBrowser,
    [switch]$NoSwarm
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest
$env:PYTHONIOENCODING = "utf-8"

$repo = $PSScriptRoot
Set-Location $repo

function Write-Step([string]$Message) {
    Write-Host ""
    Write-Host "==> $Message" -ForegroundColor Cyan
}

function Fail([string]$Message) {
    Write-Host "ERROR: $Message" -ForegroundColor Red
    exit 1
}

function Find-SystemPython {
    $candidates = @(
        @{ Name = "py"; Args = @("-3") },
        @{ Name = "python"; Args = @() },
        @{ Name = "python3"; Args = @() }
    )
    foreach ($candidate in $candidates) {
        if (-not (Get-Command $candidate.Name -ErrorAction SilentlyContinue)) { continue }
        $version = & $candidate.Name @($candidate.Args) -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
        if ($LASTEXITCODE -ne 0) { continue }
        if ([version]$version -ge [version]"3.11") {
            return $candidate
        }
    }
    return $null
}

function New-Venv([string]$Path) {
    $system = Find-SystemPython
    if ($null -eq $system) {
        Fail "Python 3.11 or newer was not found on PATH. Install it from https://www.python.org/downloads/ and retry."
    }
    Write-Step "Creating virtual environment at $Path"
    & $system.Name @($system.Args) -m venv $Path
    if ($LASTEXITCODE -ne 0) { Fail "Could not create the virtual environment." }
}

function Get-ProjectHash {
    return (Get-FileHash -LiteralPath (Join-Path $repo "pyproject.toml") -Algorithm SHA256).Hash
}

function Install-Project([string]$Python, [string]$Marker) {
    Write-Step "Installing project dependencies (this can take a few minutes)"
    & $Python -m pip install --upgrade pip
    if ($LASTEXITCODE -ne 0) { Fail "pip upgrade failed." }
    & $Python -m pip install -e ".[dev]"
    if ($LASTEXITCODE -ne 0) { Fail "Dependency installation failed." }
    Set-Content -LiteralPath $Marker -Value (Get-ProjectHash) -Encoding ASCII
}

$venvPath = Join-Path $repo ".venv"
$venvPython = Join-Path $venvPath "Scripts\python.exe"
$marker = Join-Path $venvPath ".sta-installed"

if ($NoVenv) {
    $python = (Get-Command python -ErrorAction SilentlyContinue).Source
    if (-not $python) { Fail "No python on PATH. Drop -NoVenv or install Python 3.11+." }
} else {
    if (-not (Test-Path -LiteralPath $venvPython)) {
        New-Venv -Path $venvPath
        if (-not (Test-Path -LiteralPath $venvPython)) {
            Fail "Virtual environment creation did not produce $venvPython."
        }
    }
    $python = $venvPython
}

if ($NoVenv) {
    & $python -c "import sta" 2>$null
    $projectReady = ($LASTEXITCODE -eq 0)
    if ($Reinstall -or -not $projectReady) {
        Install-Project -Python $python -Marker $marker
    } else {
        Write-Step "Using the active Python environment"
    }
} else {
    $installedHash = if (Test-Path -LiteralPath $marker) { (Get-Content -LiteralPath $marker -Raw).Trim() } else { "" }
    $currentHash = Get-ProjectHash
    if ($Reinstall -or $installedHash -ne $currentHash) {
        Install-Project -Python $python -Marker $marker
    } else {
        Write-Step "Dependencies already installed"
    }
}

function Invoke-Sta([string[]]$Arguments) {
    $full = @()
    if ($Config) { $full += @("--config", $Config) }
    $full += $Arguments
    & $python -m sta @full
    if ($LASTEXITCODE -ne 0) { Fail "python -m sta $($Arguments -join ' ') failed (exit $LASTEXITCODE)." }
}

if ($Bootstrap) {
    $membership = Join-Path $repo "data\universe\membership.parquet"
    $daily = Join-Path $repo "data\daily"
    $cached = @(Get-ChildItem -LiteralPath $daily -Filter "*.parquet" -ErrorAction SilentlyContinue)
    if (-not (Test-Path -LiteralPath $membership)) {
        Invoke-Sta @("universe")
    }
    if ($cached.Count -eq 0) {
        Invoke-Sta @("download")
    }
    if ($cached.Count -eq 0) { Fail "No price history was downloaded." }
}

if ($Daily) { $Sync = $true; $Scan = $true; $Track = $true }

if ($Sync) { Invoke-Sta @("sync", "--catch-up") }
if ($Scan) {
    Invoke-Sta @("scan", "--commit")
    Invoke-Sta @("swarm-scan", "--commit")
}
if ($Track) {
    Invoke-Sta @("track", "--catch-up")
    Invoke-Sta @("swarm-track", "--catch-up")
}

if ($Test) {
    Write-Step "Running the test suite"
    & $python -m pytest tests -q
    exit $LASTEXITCODE
}

function Test-PortBusy([int]$Number) {
    try {
        $client = New-Object System.Net.Sockets.TcpClient
        $task = $client.ConnectAsync("127.0.0.1", $Number)
        $ready = $task.Wait(300)
        $client.Close()
        return ($ready -and $task.Result)
    } catch {
        return $false
    }
}

function Wait-Port([int]$Number, [int]$TimeoutMs = 30000) {
    $deadline = (Get-Date).AddMilliseconds($TimeoutMs)
    while ((Get-Date) -lt $deadline) {
        if (Test-PortBusy -Number $Number) { return $true }
        Start-Sleep -Milliseconds 400
    }
    return $false
}

if ($Stop) {
    foreach ($number in @($Port, $SwarmPort)) {
        $conn = Get-NetTCPConnection -LocalPort $number -State Listen -ErrorAction SilentlyContinue
        if ($conn) {
            Stop-Process -Id $conn.OwningProcess -Force
            Write-Step "Stopped the desk on port $number"
        } else {
            Write-Step "Nothing listening on port $number"
        }
    }
    Write-Step "If a supervisor restarted it, remove the logon launcher with scripts\install_startup.ps1 -Remove"
    exit 0
}

function Start-Desk([string]$Label, [string]$Command, [int]$Number) {
    $url = "http://${HostName}:$Number"
    if (Test-PortBusy -Number $Number) {
        Write-Step "$Label is already running at $url"
    } else {
        Write-Step "Starting $Label at $url"
        $appArgs = @()
        if ($Config) { $appArgs += @("--config", $Config) }
        $appArgs += @($Command, "--host", $HostName, "--port", "$Number")
        $argLine = (@("-m", "sta") + $appArgs | ForEach-Object {
            if ($_ -match '\s') { '"{0}"' -f $_ } else { $_ }
        }) -join ' '
        # ShellExecute (no redirection) keeps the child from inheriting this
        # console's handles, so the command returns while the desk keeps serving.
        Start-Process -FilePath $python -ArgumentList $argLine `
            -WorkingDirectory $repo -WindowStyle Hidden
        if (-not (Wait-Port -Number $Number)) {
            Fail "$Label did not come up on port $Number. See data\logs\sta.log"
        }
        Write-Step "$Label is up (its log is data\logs\sta.log)"
    }
    if (-not $NoBrowser) { Start-Process $url }
}

Start-Desk -Label "momentum paper desk" -Command "web" -Number $Port
if (-not $NoSwarm) {
    Start-Desk -Label "breakout desk" -Command "swarm-web" -Number $SwarmPort
}

Write-Host ""
Write-Host "  momentum paper desk  http://${HostName}:$Port" -ForegroundColor Green
if (-not $NoSwarm) {
    Write-Host "  breakout desk        http://${HostName}:$SwarmPort" -ForegroundColor Green
}
Write-Host "  stop both with       .\start.ps1 -Stop" -ForegroundColor DarkGray
Write-Step "Both desks are running; this window can be closed."
