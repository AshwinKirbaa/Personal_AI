param(
    [string]$TaskName = "PersonalEmailAgent",
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"

if ($DryRun) {
    [ordered]@{
        TaskName = $TaskName
        Action = "Start"
    } | ConvertTo-Json -Compress
    exit 0
}

$task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($null -eq $task) {
    throw "Scheduled task '$TaskName' is not registered. Run register_startup.ps1 first."
}

Start-ScheduledTask -TaskName $TaskName
Write-Output "Started $TaskName."
