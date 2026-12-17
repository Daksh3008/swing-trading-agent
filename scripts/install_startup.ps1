# Install (or remove) per-user logon launchers for the two STA web desks.
#
# The launchers are tiny VBScripts in the current user's Startup folder, so
# they run at logon without the elevation that an ONLOGON scheduled task needs.
# Each supervisor refuses to start a second copy on its own port.
#
#   powershell -ExecutionPolicy Bypass -File scripts\install_startup.ps1
#   powershell -ExecutionPolicy Bypass -File scripts\install_startup.ps1 -Remove

param(
    [switch]$Remove
)

$ErrorActionPreference = "Stop"
$startup = [Environment]::GetFolderPath("Startup")
$desks = @(
    @{ Name = "STA Web.vbs"; Extra = "" },
    @{ Name = "STA Swarm Web.vbs"; Extra = " -Port 8001 -Command swarm-web" }
)

if ($Remove) {
    foreach ($desk in $desks) {
        $launcher = Join-Path $startup $desk.Name
        if (Test-Path -LiteralPath $launcher) {
            Remove-Item -LiteralPath $launcher -Force
            Write-Host "Removed $launcher"
        } else {
            Write-Host "Nothing to remove at $launcher"
        }
    }
    exit 0
}

$repo = Split-Path -Parent $PSScriptRoot
$supervisor = Join-Path $repo "scripts\run_web.ps1"
foreach ($desk in $desks) {
    $launcher = Join-Path $startup $desk.Name
    $line = 'CreateObject("WScript.Shell").Run "powershell -NoProfile -WindowStyle Hidden ' +
            '-ExecutionPolicy Bypass -File ""' + $supervisor + '""' + $desk.Extra + '", 0, False'
    Set-Content -LiteralPath $launcher -Value $line -Encoding Unicode
    Write-Host "Installed $launcher"
}
Write-Host "They start scripts\run_web.ps1 at logon (8000 paper desk, 8001 breakout desk) and restart each app if it dies."
