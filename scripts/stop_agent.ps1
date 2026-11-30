param(
    [string]$TaskName = "PersonalEmailAgent",
    [string]$ProjectDir = "D:\Projects\Mypersonalai",
    [string]$ConfigPath = "D:\Projects\Mypersonalai\agent.env",
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"

if ($DryRun) {
    [ordered]@{
        TaskName = $TaskName
        ProjectDir = $ProjectDir
        ConfigPath = $ConfigPath
        Action = "Stop"
    } | ConvertTo-Json -Compress
    exit 0
}

# 1. Stop scheduled task if running
$task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($null -ne $task) {
    Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
}

# 2. Check project-specific PID file first
$pidFile = Join-Path $ProjectDir "data\PersonalEmailAgent\mail_agent.pid"
$targetPids = [System.Collections.Generic.List[int]]::new()

if (Test-Path -LiteralPath $pidFile) {
    $rawPid = (Get-Content -Raw -LiteralPath $pidFile).Trim()
    if ($rawPid -match '^\d+$') {
        $p = Get-Process -Id ([int]$rawPid) -ErrorAction SilentlyContinue
        if ($null -ne $p) {
            $wmi = Get-CimInstance Win32_Process -Filter "ProcessId = $($p.Id)" -ErrorAction SilentlyContinue
            if ($null -ne $wmi -and $wmi.CommandLine -match [regex]::Escape($ProjectDir) -and $wmi.CommandLine -match [regex]::Escape($ConfigPath)) {
                $targetPids.Add($p.Id)
            }
        }
    }
}

# If PID file was missing or stale, scan processes with strict match on ProjectDir and ConfigPath
if ($targetPids.Count -eq 0) {
    $matchedProcs = Get-CimInstance Win32_Process | Where-Object {
        $_.CommandLine -match "mail_agent\.cli" `
        -and $_.CommandLine -match [regex]::Escape($ProjectDir) `
        -and $_.CommandLine -match [regex]::Escape($ConfigPath)
    }
    foreach ($m in $matchedProcs) {
        $targetPids.Add($m.ProcessId)
    }
}

# Stop validated supervisor processes and their direct descendants only
foreach ($supPid in $targetPids) {
    $children = Get-CimInstance Win32_Process | Where-Object { $_.ParentProcessId -eq $supPid }
    foreach ($child in $children) {
        # Check if child is a descendant worker or llama-server belonging to this project
        $childWmi = Get-CimInstance Win32_Process -Filter "ProcessId = $($child.ProcessId)" -ErrorAction SilentlyContinue
        if ($null -ne $childWmi -and ($childWmi.CommandLine -match [regex]::Escape($ProjectDir) -or $childWmi.ExecutablePath -match [regex]::Escape($ProjectDir))) {
            Stop-Process -Id $child.ProcessId -Force -ErrorAction SilentlyContinue
        }
    }
    Stop-Process -Id $supPid -Force -ErrorAction SilentlyContinue
}

# Clean up any orphaned llama-server belonging strictly to this project's runtime and model
$projectLlamaServer = Join-Path $ProjectDir "runtime\llama.cpp\llama-server.exe"
$llamaProcs = Get-CimInstance Win32_Process | Where-Object {
    $_.Name -eq "llama-server.exe" -and (
        $_.ExecutablePath -eq $projectLlamaServer -or
        $_.CommandLine -match [regex]::Escape($projectLlamaServer) -or
        $_.CommandLine -match [regex]::Escape($ProjectDir)
    )
}
foreach ($lp in $llamaProcs) {
    Stop-Process -Id $lp.ProcessId -Force -ErrorAction SilentlyContinue
}

if (Test-Path -LiteralPath $pidFile) {
    Remove-Item -LiteralPath $pidFile -Force -ErrorAction SilentlyContinue
}

Write-Output "Stopped $TaskName."
