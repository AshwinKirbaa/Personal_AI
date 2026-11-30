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
        Action = "Status"
    } | ConvertTo-Json -Compress
    exit 0
}

$task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
$taskInfo = if ($null -ne $task) { Get-ScheduledTaskInfo -TaskName $TaskName -ErrorAction SilentlyContinue } else { $null }

# 1. Check project-specific PID file first
$pidFile = Join-Path $ProjectDir "data\PersonalEmailAgent\mail_agent.pid"
$supervisorPid = $null

if (Test-Path -LiteralPath $pidFile) {
    $rawPid = (Get-Content -Raw -LiteralPath $pidFile).Trim()
    if ($rawPid -match '^\d+$') {
        $p = Get-Process -Id ([int]$rawPid) -ErrorAction SilentlyContinue
        if ($null -ne $p) {
            $wmi = Get-CimInstance Win32_Process -Filter "ProcessId = $($p.Id)" -ErrorAction SilentlyContinue
            if ($null -ne $wmi -and $wmi.CommandLine -match [regex]::Escape($ProjectDir) -and $wmi.CommandLine -match [regex]::Escape($ConfigPath)) {
                $supervisorPid = $p.Id
            }
        }
    }
}

# If PID file was not valid, check running processes matching exact ProjectDir and ConfigPath
if ($null -eq $supervisorPid) {
    $matchedProcs = @(Get-CimInstance Win32_Process | Where-Object {
        $_.CommandLine -match "mail_agent\.cli" `
        -and $_.CommandLine -match [regex]::Escape($ProjectDir) `
        -and $_.CommandLine -match [regex]::Escape($ConfigPath)
    })
    if ($matchedProcs.Count -gt 0) {
        $supervisorPid = $matchedProcs[0].ProcessId
    }
}

# Check for running llama-server.exe strictly associated with this project's runtime and model
$projectLlamaServer = Join-Path $ProjectDir "runtime\llama.cpp\llama-server.exe"
$llamaProcs = @(Get-CimInstance Win32_Process | Where-Object {
    $_.Name -eq "llama-server.exe" -and (
        $_.ExecutablePath -eq $projectLlamaServer -or
        $_.CommandLine -match [regex]::Escape($projectLlamaServer) -or
        $_.CommandLine -match [regex]::Escape($ProjectDir)
    )
})

$llamaRunning = $llamaProcs.Count -gt 0

[ordered]@{
    TaskRegistered   = ($null -ne $task)
    TaskState        = if ($null -ne $task) { $task.State.ToString() } else { "NotRegistered" }
    LastRunTime      = if ($null -ne $taskInfo) { $taskInfo.LastRunTime.ToString("o") } else { $null }
    LastTaskResult   = if ($null -ne $taskInfo) { $taskInfo.LastTaskResult } else { $null }
    SupervisorPid    = $supervisorPid
    SupervisorActive = ($null -ne $supervisorPid)
    LlamaServerActive= $llamaRunning
} | ConvertTo-Json -Compress
