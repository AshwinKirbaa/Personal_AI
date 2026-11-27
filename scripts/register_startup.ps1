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
$arguments = "-m mail_agent.cli --config `"$resolvedConfig`" run"

if ($DryRun) {
    [ordered]@{
        TaskName = $TaskName
        Executable = $resolvedExecutable
        ConfigPath = $resolvedConfig
        Arguments = $arguments
        Trigger = "AtLogOn"
        RunLevel = "Limited"
        ReplaceExisting = $true
    } | ConvertTo-Json -Compress
    exit 0
}

$action = New-ScheduledTaskAction -Execute $resolvedExecutable -Argument $arguments -WorkingDirectory (Split-Path -Parent $resolvedConfig)
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Force | Out-Null
Write-Output "Registered $TaskName for the current user."

