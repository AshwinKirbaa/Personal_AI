param(
    [string]$TaskName = "PersonalEmailAgent",
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"

if ($DryRun) {
    [ordered]@{
        TaskName = $TaskName
        Action = "Unregister"
    } | ConvertTo-Json -Compress
    exit 0
}

$task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($null -ne $task) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Output "Unregistered $TaskName."
} else {
    Write-Output "$TaskName is not registered."
}

