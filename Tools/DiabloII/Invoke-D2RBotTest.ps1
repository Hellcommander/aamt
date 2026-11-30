<#
.SYNOPSIS
    Starts Diablo II: Resurrected with the BotHarness plugin armed, runs a test script in the game, and reports the result (see README.md).
.DESCRIPTION
    Makes a run folder under <Root>\d2rloader\botharness\runs, puts the script there as script.txt, and starts
    D2RLoader with BOTHARNESS_DIR pointing at it. The plugin writes result.log and screenshots to the same folder.
    Exit code: 0 = RESULT PASS, 1 = RESULT FAIL, 2 = no result (crash, timeout, plugin not loaded).
.EXAMPLE
    .\Invoke-D2RBotTest.ps1 -Root 'D:\games\Steam\steamapps\common\Diablo II Resurrected' -Script .\BotScripts\smoke-menu.txt
.EXAMPLE
    # Step by step: start the game, then add lines to script.txt in the printed folder and read result.log.
    .\Invoke-D2RBotTest.ps1 -Root 'D:\games\Steam\steamapps\common\Diablo II Resurrected' -Commands 'waitfor menu','screenshot menu' -NoWait
#>
[CmdletBinding()]
param(
    [string]$Root = $env:D2R_PATH,
    [string]$Script,
    [string[]]$Commands,
    [string]$Character,
    [string]$Mod = 'D2RMM',
    [string]$GameArgs = '-txt',
    [int]$TimeoutSec = 300,
    # The game is a GPU job: the toolkit GPU hub lease is taken before the launch (another job holding
    # it, or a busy card, makes the game wait this long and then not start at all).
    [int]$GpuWaitSec = 120,
    [switch]$NoWait
)
$ErrorActionPreference = 'Stop'
if (-not $Root -or -not (Test-Path (Join-Path $Root 'D2RLoader.exe'))) { throw 'Pass -Root (or set D2R_PATH) to the folder that contains D2RLoader.exe.' }
if (-not $Script -and -not $Commands) { throw 'Pass -Script <file> or -Commands <lines>.' }
if ($Script -and -not (Test-Path $Script)) { throw "Script not found: $Script" }
if (Get-Process -Name 'D2RLoader', 'D2R' -ErrorAction SilentlyContinue) { throw 'The game is already running. Close it first.' }

$dll = @((Join-Path $Root "mods\$Mod\d2rloader\plugins"), (Join-Path $Root 'd2rloader\plugins')) |
    Where-Object { Test-Path $_ } |
    ForEach-Object { Get-ChildItem $_ -Filter '*botharness*.dll' } |
    Select-Object -First 1
if (-not $dll) { throw "botharness.dll is not installed for mod '$Mod'. In D2RMM: Plugins > Refresh, enable BotHarness, Install mods." }

if ($Character) {
    # The main menu lists characters by last played and selects the first, which is the one "ui MainMenuHD:Play"
    # enters. The script cannot see a character's name, so check here that the wanted one was played last.
    $saves = Join-Path ([Environment]::GetFolderPath('UserProfile')) 'Saved Games\Diablo II Resurrected'
    $newest = Get-ChildItem $saves -Recurse -Filter '*.d2s' -ErrorAction SilentlyContinue | Sort-Object LastWriteTime | Select-Object -Last 1
    if (-not $newest -or $newest.BaseName -ne $Character) {
        throw "The character played last is '$($newest.BaseName)', not '$Character'. Enter a game with '$Character' once (and leave), so the menu selects it."
    }
}

$run = Join-Path $Root ('d2rloader\botharness\runs\' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
New-Item -ItemType Directory -Force $run | Out-Null
$lines = if ($Script) { Get-Content $Script } else { $Commands }
# No byte order mark, and a line feed after the last line: the plugin runs complete lines only.
[IO.File]::WriteAllText((Join-Path $run 'script.txt'), (($lines -join "`n") + "`n"), (New-Object Text.UTF8Encoding $false))

# One CUDA job at a time, and the game is one (2026-11-26: launched beside an SD job, the PC hard-reset).
# A holder process takes the GPU hub's job lease (it waits for other jobs, evicts left-over model servers,
# refuses while Ollama has a model loaded, waits for a clear card), keeps it while the game runs and
# gives it back once the game is closed, so no GPU job starts beside the game. See Tools\Common\gpu_hub.py.
$hub = Join-Path $PSScriptRoot '..\Common\gpu_hub.py'
$python = if ($env:AAMT_PYTHON) { $env:AAMT_PYTHON } else { (Get-Command python -ErrorAction SilentlyContinue).Source }
if (-not $python) { throw 'Python not found (needed for the GPU lease; set AAMT_PYTHON). The game was not started.' }
$gpuReady = Join-Path $run 'gpu.ready'
$gpuStop = Join-Path $run 'gpu.stop'
$gpuLog = Join-Path $run 'gpu_hub.log'
$gpuLabel = 'D2R bot test: ' + $(if ($Script) { Split-Path $Script -Leaf } else { 'commands' })
$holderArgs = '"{0}" --hold-for-game --label "{1}" --timeout {2} --start-timeout 180 --ready-file "{3}" --stop-file "{4}"' -f `
    $hub, $gpuLabel, $GpuWaitSec, $gpuReady, $gpuStop
$holder = Start-Process -FilePath $python -ArgumentList $holderArgs -WindowStyle Hidden -PassThru `
    -RedirectStandardError $gpuLog -RedirectStandardOutput (Join-Path $run 'gpu_hub.out')
Write-Host "Taking the GPU lease (up to $GpuWaitSec s)..."
while (-not (Test-Path $gpuReady)) {
    if ($holder.HasExited) {
        if (Test-Path $gpuLog) { Get-Content $gpuLog | Write-Host }
        $why = switch ($holder.ExitCode) { 2 { 'another GPU job holds the lease or the card is busy' } 3 { 'the GPU is lost (reboot)' }
            4 { 'Ollama has a model loaded' } 5 { 'the game is running already' } default { "exit $($holder.ExitCode)" } }
        throw "No GPU lease ($why): the game was not started."
    }
    Start-Sleep -Milliseconds 500
}

# Bot runs cheat levels, kills and skills; none of that may count towards the user's achievements
# (2026-11-29: a run's "cheat level 99" completed the level 99 achievement). The local tracker is
# copied into the run folder and made read-only while the game runs, then put back as it was.
$tracker = Join-Path ([Environment]::GetFolderPath('UserProfile')) 'Saved Games\Diablo II Resurrected\AchievementTracker.json'
$trackerCopy = Join-Path $run 'AchievementTracker.json.bak'
if (Test-Path $tracker) {
    Copy-Item -LiteralPath $tracker -Destination $trackerCopy -Force
    (Get-Item -LiteralPath $trackerCopy).IsReadOnly = $false
    (Get-Item -LiteralPath $tracker).IsReadOnly = $true
    Write-Host "Achievements read-only for the run (copy: $trackerCopy)."
}
# Restores the tracker once no game process is left; the same code runs inline or in a watcher.
$restoreCode = @'
param($tracker, $copy)
while (Get-Process -Name 'D2RLoader', 'D2R' -ErrorAction SilentlyContinue) { Start-Sleep -Seconds 2 }
if (Test-Path -LiteralPath $copy) {
    if (Test-Path -LiteralPath $tracker) { (Get-Item -LiteralPath $tracker).IsReadOnly = $false }
    Copy-Item -LiteralPath $copy -Destination $tracker -Force
    (Get-Item -LiteralPath $tracker).IsReadOnly = $false
}
'@
function Restore-Achievements { & ([scriptblock]::Create($restoreCode)) $tracker $trackerCopy }

$started = Get-Date
$env:BOTHARNESS_DIR = $run
try {
    $arguments = (@('-mod', $Mod, $GameArgs) | Where-Object { $_ }) -join ' '
    $process = Start-Process -FilePath (Join-Path $Root 'D2RLoader.exe') -ArgumentList $arguments -WorkingDirectory $Root -PassThru
} catch {
    New-Item -ItemType File -Force $gpuStop | Out-Null  # the holder gives the lease back
    Restore-Achievements
    throw
} finally {
    Remove-Item Env:BOTHARNESS_DIR
}
Write-Host "Run folder: $run"
if ($NoWait) {
    # This script ends now, so a hidden watcher puts the achievements back once the game is closed.
    if (Test-Path $trackerCopy) {
        $watcher = Join-Path $run 'restore_achievements.ps1'
        [IO.File]::WriteAllText($watcher, $restoreCode, (New-Object Text.UTF8Encoding $false))
        Start-Sleep -Seconds 5  # D2RLoader starts D2R; let it appear before the watcher looks
        Start-Process -FilePath 'powershell.exe' -WindowStyle Hidden -ArgumentList `
            ('-NoProfile -ExecutionPolicy Bypass -File "{0}" "{1}" "{2}"' -f $watcher, $tracker, $trackerCopy) | Out-Null
    }
    Write-Host 'Started. Add lines to script.txt (end with "exit"); read result.log and shots\ in the run folder.'
    Write-Host "The GPU lease is held until the game is closed (pid $($holder.Id), log gpu_hub.log)."
    Write-Host 'Achievements are put back (and writable again) once the game is closed.'
    exit 0
}

$log = Join-Path $run 'result.log'
$deadline = $started.AddSeconds($TimeoutSec)
$timedOut = $false
while (Get-Process -Name 'D2RLoader', 'D2R' -ErrorAction SilentlyContinue) {
    if ((Get-Date) -gt $deadline) {
        $timedOut = $true
        Get-Process -Name 'D2RLoader', 'D2R' -ErrorAction SilentlyContinue | Stop-Process -Force
        break
    }
    Start-Sleep -Milliseconds 500
}
Restore-Achievements

if (Test-Path $log) { Get-Content $log | Write-Host } else { Write-Host 'No result.log: the plugin did not load (see d2rloader\logs).' }
if ($timedOut) { Write-Host "TIMEOUT: the game was still running after $TimeoutSec s and was stopped." }
if (Test-Path $gpuLog) {
    Select-String -Path $gpuLog -Pattern 'WARNING' | ForEach-Object { Write-Host "GPU: $($_.Line)" }
}
$crashes = Join-Path $Root 'd2rloader\crashes'
if (Test-Path $crashes) {
    Get-ChildItem $crashes -Recurse -File | Where-Object { $_.LastWriteTime -ge $started } | ForEach-Object { Write-Host "CRASH REPORT: $($_.FullName)" }
}

$hasResult = (Test-Path $log) -and (Select-String -Path $log -Pattern '\] RESULT (PASS|FAIL)' -Quiet)
$loaderLog = Join-Path $Root 'd2rloader\logs\d2rloader.log'
if (-not $hasResult -and (Test-Path $loaderLog) -and (Get-Item $loaderLog).LastWriteTime -ge $started) {
    # The game ended on its own before the script did: show what the loader complained about.
    $errors = @(Select-String -Path $loaderLog -Pattern '\[ERROR\]')
    if ($errors) {
        Write-Host "LOADER ERRORS ($($errors.Count) in $loaderLog), last 12:"
        $errors | Select-Object -Last 12 | ForEach-Object { Write-Host ('  ' + $_.Line.Substring(0, [Math]::Min(300, $_.Line.Length))) }
    }
}

$result = if (Test-Path $log) { Select-String -Path $log -Pattern '\] RESULT (PASS|FAIL)' | Select-Object -Last 1 } else { $null }
if (-not $result) { Write-Host 'NO RESULT: the script did not reach "exit" (crash, timeout, or the game was closed).'; exit 2 }
if ($timedOut) { exit 2 }
if ($result.Matches[0].Groups[1].Value -eq 'PASS') { exit 0 } else { exit 1 }
