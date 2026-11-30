param(
    [Parameter(Mandatory = $true)]
    [string]$Executable,
    [Parameter(Mandatory = $true)]
    [string]$ConfigPath,
    [string]$TaskName = "PersonalEmailAgent",
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"
$resolvedExecutable = (Resolve-Path -LiteralPath $Executable).Path
$resolvedConfig = (Resolve-Path -LiteralPath $ConfigPath).Path
$workingDir = Split-Path -Parent $resolvedConfig
$arguments = "-m mail_agent.cli --config `"$resolvedConfig`" run"

if ($DryRun) {
    [ordered]@{
        TaskName = $TaskName
        Executable = $resolvedExecutable
        ConfigPath = $resolvedConfig
        WorkingDirectory = $workingDir
        Arguments = $arguments
        Trigger = "AtLogOn"
        RunLevel = "Limited"
        StartWhenAvailable = $true
        MultipleInstances = "IgnoreNew"
        RestartCount = 3
        RestartInterval = "PT1M"
        ExecutionTimeLimit = "PT0S"
        AllowStartIfOnBatteries = $true
        DontStopIfGoingOnBatteries = $true
        ReplaceExisting = $true
    } | ConvertTo-Json -Compress
    exit 0
}

$action = New-ScheduledTaskAction -Execute $resolvedExecutable -Argument $arguments -WorkingDirectory $workingDir
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero)
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Force | Out-Null
Write-Output "Registered $TaskName for the current user."

