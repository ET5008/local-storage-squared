<#
Overnight launcher for the local-storage-squared multi-agent build.

Usage (from the repo root, in its own PowerShell window):
    powershell -ExecutionPolicy Bypass -File overnight\run.ps1
    powershell -ExecutionPolicy Bypass -File overnight\run.ps1 -Until 08:30 -MaxStarts 12
    powershell -ExecutionPolicy Bypass -File overnight\run.ps1 -Smoke     # 1-minute permission check, builds nothing

It starts a headless Claude Code lead session (overnight\ORCHESTRATOR.md), and restarts it
whenever it exits, until STATE.md says RUN COMPLETE, the deadline passes, or it stops making progress.
Keeps the PC awake while it runs. Never pushes; works only on the overnight-build branch.
#>
param(
    [string]$Until = "13:00",
    [int]$MaxStarts = 15,
    [int]$MaxStalls = 3,
    [switch]$Smoke
)

$ErrorActionPreference = "Continue"
$repo = Split-Path -Parent $PSScriptRoot
Set-Location $repo
$logDir = Join-Path $repo "overnight\logs"
New-Item -ItemType Directory -Force $logDir | Out-Null
$settings = Join-Path $repo "overnight\claude-settings.json"
$state = Join-Path $repo "overnight\STATE.md"

function Write-Status([string]$msg) { Write-Host ("[{0:HH:mm:ss}] {1}" -f (Get-Date), $msg) }
function Stop-Run([string]$msg) { Write-Host "ERROR: $msg" -ForegroundColor Red; exit 1 }

# Parses "resets 4pm" / "resets 4:30pm" from Claude's usage-limit message. Returns the next such
# local time plus 2 minutes; if the message can't be parsed, 30 minutes from now.
function Get-LimitReset([string]$text) {
    if ($text -match "resets\s+(\d{1,2})(?::(\d{2}))?\s*([ap]m)") {
        $h = [int]$Matches[1] % 12
        if ($Matches[3] -eq "pm") { $h += 12 }
        $m = if ($Matches[2]) { [int]$Matches[2] } else { 0 }
        $t = (Get-Date).Date.AddHours($h).AddMinutes($m + 2)
        if ($t -lt (Get-Date)) { $t = $t.AddDays(1) }
        return $t
    }
    return (Get-Date).AddMinutes(30)
}

# ---- Pre-flight ----
if (-not (Get-Command claude -ErrorAction SilentlyContinue)) { Stop-Run "claude is not on PATH." }
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Stop-Run "uv is not on PATH. Run: winget install --id astral-sh.uv -e   then open a new PowerShell window."
}
if (-not (Get-Command npm -ErrorAction SilentlyContinue)) { Stop-Run "npm is not on PATH (install Node.js LTS)." }
$branch = (git rev-parse --abbrev-ref HEAD).Trim()
if ($branch -ne "overnight-build") { Stop-Run "Current branch is '$branch'. Run: git switch overnight-build" }
$dirty = git status --porcelain
if ($dirty -and -not $Smoke) {
    Write-Status "Note: working tree has uncommitted changes; the lead will inspect them on start."
}
try { $null = Get-Content $settings -Raw | ConvertFrom-Json } catch { Stop-Run "overnight\claude-settings.json is not valid JSON." }

$deadline = [datetime]::ParseExact($Until, "HH:mm", $null)
if ($deadline -lt (Get-Date)) { $deadline = $deadline.AddDays(1) }

# ---- Keep the PC awake while this script runs ----
Add-Type -Namespace Lss -Name Power -MemberDefinition @'
[DllImport("kernel32.dll")] public static extern uint SetThreadExecutionState(uint esFlags);
'@
# ES_CONTINUOUS | ES_SYSTEM_REQUIRED (display may sleep)
[void][Lss.Power]::SetThreadExecutionState([uint32]"0x80000001")

$claudeArgs = @("--settings", $settings, "--permission-mode", "acceptEdits", "--verbose", "--output-format", "text")

if ($Smoke) {
    $log = Join-Path $logDir ("smoke-{0:yyyyMMdd-HHmm}.log" -f (Get-Date))
    Write-Status "Smoke test -> $log"
    $prompt = "Smoke test of permissions, change nothing. Run these and report each command's exit status in one line: (1) uv --version (2) npm --version (3) git status --short (4) git log --oneline -1 (5) use the Agent tool to start a general-purpose subagent that runs 'uv run python --version' and reports the output. Then try 'git push --dry-run' and report whether it was denied. Do not edit any file."
    & claude -p $prompt @claudeArgs 2>&1 | Tee-Object -FilePath $log
    Write-Status "Smoke test finished. Check that every step ran and git push was denied."
    exit 0
}

Write-Status "Overnight run starting. Deadline $($deadline.ToString('ddd HH:mm')), up to $MaxStarts starts. Logs: $logDir"
$stalls = 0
for ($n = 1; $n -le $MaxStarts; $n++) {
    if ("$(Get-Content $state -TotalCount 1)".Trim() -eq "RUN COMPLETE") { Write-Status "STATE.md says RUN COMPLETE."; break }
    if ((Get-Date) -ge $deadline) { Write-Status "Deadline reached; not starting another session."; break }

    $beforeHead = (git rev-parse HEAD).Trim()
    $beforeState = (Get-FileHash $state).Hash
    $log = Join-Path $logDir ("run-{0:yyyyMMdd-HHmm}-start{1}.log" -f (Get-Date), $n)
    Write-Status "Start $n -> $log"

    $prompt = "Read overnight/ORCHESTRATOR.md and follow it exactly. This is lead start number $n of the night; the hard deadline is $($deadline.ToString('HH:mm')) local time, so prioritise finishing and recording tasks over starting new ones when it is near. Resume from overnight/STATE.md."
    $out = & claude -p $prompt @claudeArgs 2>&1 | Tee-Object -FilePath $log
    Write-Status "Start $n exited with code $LASTEXITCODE."

    # Usage limit: sleep until it resets, then retry. Doesn't count as a start or a stall.
    $text = ($out | Out-String)
    if ($text -match "hit your .*limit") {
        $resume = Get-LimitReset $text
        if ($resume -ge $deadline) { Write-Status "Usage limit resets at $($resume.ToString('ddd HH:mm')), after the deadline. Stopping."; break }
        Write-Status "Usage limit hit. Sleeping until $($resume.ToString('ddd HH:mm')), then resuming."
        while ((Get-Date) -lt $resume) { Start-Sleep -Seconds 60 }
        $n--
        continue
    }

    $afterHead = (git rev-parse HEAD).Trim()
    $afterState = (Get-FileHash $state).Hash
    if ($afterHead -eq $beforeHead -and $afterState -eq $beforeState) {
        $stalls++
        Write-Status "No new commits and no STATE.md change (stall $stalls of $MaxStalls)."
        if ($stalls -ge $MaxStalls) { Write-Status "Stopping: no progress."; break }
        Start-Sleep -Seconds 60
    } else {
        $stalls = 0
    }
}

[void][Lss.Power]::SetThreadExecutionState([uint32]"0x80000000")
Write-Status "Overnight run ended. Read docs\reports\OVERNIGHT.md and overnight\STATE.md."
