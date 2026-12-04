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
if ([System.IO.Path]::GetFileName($resolvedExecutable).ToLowerInvariant() -eq "python.exe") {
    $pythonw = Join-Path (Split-Path -Parent $resolvedExecutable) "pythonw.exe"
    if (-not (Test-Path -LiteralPath $pythonw)) {
        throw "Windowless Python executable not found: $pythonw"
    }
    $resolvedExecutable = (Resolve-Path -LiteralPath $pythonw).Path
}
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
        Triggers = @(
            [ordered]@{
                Type = "AtLogOn"
                User = $env:USERNAME
            }
            [ordered]@{
                Type = "Once"
                RepetitionInterval = "PT5M"
            }
        )
        RunLevel = "Limited"
        StartWhenAvailable = $true
        MultipleInstances = "IgnoreNew"
        RestartCount = 3
        RestartInterval = "PT1M"
        ExecutionTimeLimit = "PT0S"
        AllowStartIfOnBatteries = $true
        DontStopIfGoingOnBatteries = $true
        ReplaceExisting = $true
    } | ConvertTo-Json -Compress -Depth 4
    exit 0
}

$action = New-ScheduledTaskAction -Execute $resolvedExecutable -Argument $arguments -WorkingDirectory $workingDir
$triggers = @(
    (New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME),
    (New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 5))
)
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $triggers -Principal $principal -Settings $settings -Force | Out-Null
Write-Output "Registered $TaskName for the current user."

