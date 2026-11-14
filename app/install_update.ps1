# Installs a new APICaptureGUI.exe build WITHOUT losing any recording: it waits until the running recorder has nothing to
# do (no spectator game running for IdleSeconds, no unsaved capture folder), then closes it, swaps the exe (the old build
# is kept as APICaptureGUI.prev.exe) and starts the new build with --start.
#
#   powershell -ExecutionPolicy Bypass -File install_update.ps1 -New "E:\...\dist\APICaptureGUI.update.exe"
#
# Builds from 2026-11-09 on install updates themselves (drop the new build next to the exe as APICaptureGUI.update.exe);
# this script is for the one time the running build predates that. Everything it does is logged to dist\update.log.
param(
    [Parameter(Mandatory = $true)][string]$New,
    [string]$Dist = (Split-Path -Parent $New),
    [int]$IdleSeconds = 120,
    [int]$MaxWaitMinutes = 720
)
$ErrorActionPreference = 'Continue'
$exe = Join-Path $Dist 'APICaptureGUI.exe'
$prev = Join-Path $Dist 'APICaptureGUI.prev.exe'
$log = Join-Path $Dist 'update.log'
function Say($m) { $line = "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') $m"; $line | Out-File -FilePath $log -Append -Encoding utf8; Write-Host $line }

if (-not (Test-Path $New)) { Say "new build not found: $New"; exit 1 }
if ((Get-Item $New).Length -lt 1000000) { Say "new build looks incomplete ($((Get-Item $New).Length) bytes)"; exit 1 }
# Run the new build once now (--selftest: no window, exits at once) while the old one keeps recording: the first launch of
# a new program can be held up for minutes by the system's checks, and that must not happen after the swap (2026-11-09:
# 9 minutes without a recorder).
function Launch($path, $argString) {
    # not Start-Process: through the shell it has blocked for up to 10 minutes on this exe (seen 2026-11-09).
    # (Works in Windows PowerShell 5.1 too: a plain Arguments string, no ArgumentList.)
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $path; $psi.WorkingDirectory = $Dist; $psi.UseShellExecute = $false; $psi.Arguments = $argString
    # never pass on a onefile program's own start-up variables: a build started with them exits at once (2026-11-10)
    foreach ($k in @($psi.EnvironmentVariables.Keys)) { if ($k -match '^_(PYI|MEI)') { $psi.EnvironmentVariables.Remove($k) } }
    return [System.Diagnostics.Process]::Start($psi)
}
Say "self-testing the new build first"
$warm = Launch $New '--selftest'
if (-not $warm.WaitForExit(900000)) { Say "the new build's self-test did not finish in 15 minutes - not installed"; $warm.Kill(); exit 4 }
if ($warm.ExitCode -ne 0) { Say "the new build failed its self-test (exit code $($warm.ExitCode)) - not installed"; exit 4 }
Say "self-test passed; waiting for an idle moment to install $New over $exe (idle = no echovr1-8.exe for ${IdleSeconds}s and no unsaved capture)"

$quietSince = $null
$deadline = (Get-Date).AddMinutes($MaxWaitMinutes)
while ($true) {
    if ((Get-Date) -gt $deadline) { Say "gave up after $MaxWaitMinutes minutes without an idle moment"; exit 2 }
    $games = @(Get-Process -ErrorAction SilentlyContinue | Where-Object { $_.ProcessName -match '^echovr[1-8]$' })
    $raw = @(Get-ChildItem -Path $Dist -Directory -ErrorAction SilentlyContinue | Where-Object { $_.Name -match '^[0-9A-Fa-f]{8}-([0-9A-Fa-f]{4}-){3}[0-9A-Fa-f]{12}$' })
    if ($games.Count -gt 0 -or $raw.Count -gt 0) {
        $quietSince = $null
    } elseif ($null -eq $quietSince) {
        $quietSince = Get-Date
        Say "recorder is idle (no games, no unsaved capture) - confirming for ${IdleSeconds}s"
    } elseif (((Get-Date) - $quietSince).TotalSeconds -ge $IdleSeconds) {
        break
    }
    Start-Sleep -Seconds 10
}

# Still idle: close the running recorder. At this point it has nothing in flight (settings and log lines are written
# as they happen; replays are saved only after a match), so closing it loses nothing.
$gui = @(Get-Process -Name 'APICaptureGUI' -ErrorAction SilentlyContinue)
$wasRunning = $gui.Count -gt 0
if ($wasRunning) {
    # last check right before closing: a game may have been launched in the last seconds
    if (@(Get-Process -ErrorAction SilentlyContinue | Where-Object { $_.ProcessName -match '^echovr[1-8]$' }).Count -gt 0) {
        Say "a spectator game appeared at the last moment - starting the wait again"
        & $PSCommandPath -New $New -Dist $Dist -IdleSeconds $IdleSeconds -MaxWaitMinutes $MaxWaitMinutes
        exit $LASTEXITCODE
    }
    Say "closing the running recorder (pids $($gui.Id -join ', '))"
    foreach ($p in ($gui | Sort-Object StartTime -Descending)) { try { Stop-Process -Id $p.Id -Force -ErrorAction Stop } catch { Say "stop $($p.Id): $($_.Exception.Message)" } }
    foreach ($p in $gui) { try { Wait-Process -Id $p.Id -Timeout 60 -ErrorAction SilentlyContinue } catch {} }
}
$ok = $false
for ($i = 0; $i -lt 30 -and -not $ok; $i++) {
    try {
        if (Test-Path $prev) { Remove-Item $prev -Force -ErrorAction Stop }
        if (Test-Path $exe) { Move-Item $exe $prev -Force -ErrorAction Stop }
        try { Move-Item $New $exe -Force -ErrorAction Stop } catch { if (Test-Path $prev) { Move-Item $prev $exe -Force }; throw }
        $ok = $true
    } catch { Say "swap attempt $i failed: $($_.Exception.Message)"; Start-Sleep -Seconds 2 }
}
function Alive($p, $since) {
    # A onefile exe is up once its child process exists; the launcher alone, for minutes, means it is stuck at start
    # (seen 2026-11-09 10:10: a freshly installed build sat 5 min with one thread and no log line). A new recorder log
    # line counts too.
    if ($p.HasExited) { return $false }
    if (@(Get-CimInstance Win32_Process -Filter "ParentProcessId = $($p.Id)" -ErrorAction SilentlyContinue).Count -gt 0) { return $true }
    $recLog = Join-Path $Dist 'APICapture.log'
    return ((Test-Path $recLog) -and ((Get-Item $recLog).LastWriteTime -gt $since))
}
function StartChecked($path, $argString, $what) {
    for ($try = 1; $try -le 3; $try++) {
        $since = Get-Date
        $p = Launch $path $argString
        Say "started $what (pid $($p.Id), try $try)"
        for ($w = 0; $w -lt 45; $w++) {
            Start-Sleep -Seconds 2
            if (Alive $p $since) { Say "$what is running (pid $($p.Id))"; return $true }
            if ($p.HasExited) { break }
        }
        if ($p.HasExited) { Say "$what exited at once (code $($p.ExitCode))"; return $false }
        Say "$what did not come up within 90 s (pid $($p.Id) stuck at launch) - closing it and trying again"
        try { Stop-Process -Id $p.Id -Force -ErrorAction Stop } catch {}
        Start-Sleep -Seconds 2
    }
    return $false
}
$startArgs = ''
if ($wasRunning) { $startArgs = '--start' }
if (-not $ok) {
    Say "could not swap the files - starting the old build again"
    if ($wasRunning) { StartChecked $exe $startArgs 'the old build' | Out-Null }
    exit 3
}
Say "installed: $exe (previous build kept as $prev)"
if (StartChecked $exe $startArgs "the new build$(if ($wasRunning) { ' with --start (it was recording before)' })") { exit 0 }
Say "the new build could not be started - going back to the previous build (the new one is kept as APICaptureGUI.failed.exe)"
try {
    Move-Item $exe (Join-Path $Dist 'APICaptureGUI.failed.exe') -Force -ErrorAction Stop
    Move-Item $prev $exe -Force -ErrorAction Stop
} catch { Say "rollback failed: $($_.Exception.Message)" }
StartChecked $exe $startArgs 'the previous build' | Out-Null
exit 5
