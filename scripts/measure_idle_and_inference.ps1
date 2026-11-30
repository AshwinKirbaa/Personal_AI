param(
    [string]$ConfigPath = "D:\Projects\Mypersonalai\agent.env",
    [string]$Executable = "D:\Projects\Mypersonalai\.venv\Scripts\python.exe",
    [int]$IdleDurationSeconds = 300,
    [int]$SampleIntervalSeconds = 5,
    [switch]$ShortTestMode,
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"

if ($ShortTestMode) {
    $IdleDurationSeconds = 2
    $SampleIntervalSeconds = 1
}

if ($DryRun) {
    [ordered]@{
        Script = "measure_idle_and_inference.ps1"
        ConfigPath = $ConfigPath
        Executable = $Executable
        IdleDurationSeconds = $IdleDurationSeconds
        SampleIntervalSeconds = $SampleIntervalSeconds
        ShortTestMode = [bool]$ShortTestMode
    } | ConvertTo-Json -Compress
    exit 0
}

$resolvedExecutable = (Resolve-Path -LiteralPath $Executable).Path
$resolvedConfig = (Resolve-Path -LiteralPath $ConfigPath).Path
$workDir = Split-Path -Parent $resolvedConfig

# 1. Do not start a second supervisor if PersonalEmailAgent is already running
$statusScript = Join-Path $PSScriptRoot "agent_status.ps1"
if (Test-Path -LiteralPath $statusScript) {
    $statusJson = & $statusScript -ProjectDir $workDir -ConfigPath $resolvedConfig
    $statusObj = $statusJson | ConvertFrom-Json
    if ($statusObj.SupervisorActive) {
        throw "PersonalEmailAgent supervisor is already running (PID $($statusObj.SupervisorPid)). Stop it before running resource measurement."
    }
}

$stdoutPath = [IO.Path]::GetTempFileName()
$stderrPath = [IO.Path]::GetTempFileName()
$infStdoutPath = [IO.Path]::GetTempFileName()
$infStderrPath = [IO.Path]::GetTempFileName()
$infCodePath = $null

$process = Start-Process -FilePath $resolvedExecutable `
    -ArgumentList "-m mail_agent.cli --config `"$resolvedConfig`" run" `
    -WorkingDirectory $workDir `
    -PassThru `
    -WindowStyle Hidden `
    -RedirectStandardOutput $stdoutPath `
    -RedirectStandardError $stderrPath

$supPid = $process.Id
Write-Host "Supervisor PID: $supPid"

$cpuSamples = [System.Collections.Generic.List[double]]::new()
$memSamplesMB = [System.Collections.Generic.List[double]]::new()
$llamaDetectedDuringIdle = $false

# Identify this project's exact llama-server.exe path
$projectLlamaServer = Join-Path $workDir "runtime\llama.cpp\llama-server.exe"

function Get-ProjectLlamaProcess {
    return @(Get-CimInstance Win32_Process | Where-Object {
        $_.Name -eq "llama-server.exe" -and (
            $_.ExecutablePath -eq $projectLlamaServer -or
            $_.CommandLine -match [regex]::Escape($projectLlamaServer) -or
            $_.CommandLine -match [regex]::Escape($workDir)
        )
    })
}

$stopwatch = [System.Diagnostics.Stopwatch]::StartNew()
$lastCpuTime = $null
$lastTime = $null

try {
    Write-Host "Monitoring idle state for $IdleDurationSeconds seconds..."
    while ($stopwatch.Elapsed.TotalSeconds -lt $IdleDurationSeconds) {
        if ($process.HasExited) {
            $errText = Get-Content -Raw -LiteralPath $stderrPath -ErrorAction SilentlyContinue
            throw "Supervisor process exited prematurely with code $($process.ExitCode). Stderr: $errText"
        }

        # Check for our project's exact llama-server.exe
        $matchingLlama = Get-ProjectLlamaProcess
        if ($matchingLlama.Count -gt 0) {
            $llamaDetectedDuringIdle = $true
            Write-Warning "WARNING: Project llama-server.exe detected during idle measurement!"
        }

        # Measure supervisor CPU & Memory
        $procObj = Get-Process -Id $supPid -ErrorAction SilentlyContinue
        if ($null -ne $procObj) {
            $memMB = [math]::Round($procObj.WorkingSet64 / 1MB, 2)
            $memSamplesMB.Add($memMB)

            $nowTime = [DateTime]::UtcNow
            $nowCpu = $procObj.TotalProcessorTime.TotalMilliseconds
            if ($null -ne $lastCpuTime -and $null -ne $lastTime) {
                $timeDiff = ($nowTime - $lastTime).TotalMilliseconds
                $cpuDiff = $nowCpu - $lastCpuTime
                if ($timeDiff -gt 0) {
                    $cpuPct = [math]::Round(($cpuDiff / ($timeDiff * [Environment]::ProcessorCount)) * 100, 2)
                    $cpuSamples.Add([math]::Max(0.0, $cpuPct))
                }
            }
            $lastCpuTime = $nowCpu
            $lastTime = $nowTime
        }

        Start-Sleep -Seconds $SampleIntervalSeconds
    }

    $avgCpu = if ($cpuSamples.Count -gt 0) { [math]::Round(($cpuSamples | Measure-Object -Average).Average, 2) } else { 0.0 }
    $avgMemMB = if ($memSamplesMB.Count -gt 0) { [math]::Round(($memSamplesMB | Measure-Object -Average).Average, 2) } else { 0.0 }
    $peakMemMB = if ($memSamplesMB.Count -gt 0) { [math]::Round(($memSamplesMB | Measure-Object -Maximum).Maximum, 2) } else { 0.0 }

    Write-Host "Idle phase complete."
    Write-Host "Average Idle CPU: $avgCpu %"
    Write-Host "Average Idle Memory: $avgMemMB MB (Peak: $peakMemMB MB)"
    Write-Host "llama-server present during idle: $llamaDetectedDuringIdle"

    # Now trigger test inference using explicit ConfigPath and without writing permanent python files
    Write-Host "Triggering test inference..."
    $inferenceStopwatch = [System.Diagnostics.Stopwatch]::StartNew()
    
    $infCodePath = [IO.Path]::GetTempFileName()
    $pythonCode = @"
import asyncio
import json
import shlex
import sys
from pathlib import Path
from mail_agent.config import Settings
from mail_agent.inference import InferenceRunner, InferenceRequest

async def main():
    config_file = Path(r'$resolvedConfig')
    settings = Settings.load(config_file)
    runner = InferenceRunner(tuple(shlex.split(settings.model_command, posix=False)))
    req = InferenceRequest(
        task="classify_and_summarize_email",
        content=json.dumps({
            "subject": "Resource test message",
            "sender": "sender@example.com",
            "body": "Quick synthetic test message for idle resource verification",
            "attachment_findings": [],
            "safety_reasons": []
        })
    )
    res = await runner.run(req)
    print("Inference successful:", res.model)

if __name__ == '__main__':
    asyncio.run(main())
"@
    Set-Content -LiteralPath $infCodePath -Value $pythonCode -Encoding utf8

    $infProcess = Start-Process -FilePath $resolvedExecutable `
        -ArgumentList "`"$infCodePath`"" `
        -WorkingDirectory $workDir `
        -PassThru `
        -WindowStyle Hidden `
        -RedirectStandardOutput $infStdoutPath `
        -RedirectStandardError $infStderrPath

    $llamaDetectedDuringInference = $false
    while (-not $infProcess.HasExited) {
        $matchingLlama = Get-ProjectLlamaProcess
        if ($matchingLlama.Count -gt 0) {
            $llamaDetectedDuringInference = $true
        }
        Start-Sleep -Milliseconds 100
    }

    $infProcess.WaitForExit()
    $infExitCode = $infProcess.ExitCode
    $infStderr = (Get-Content -Raw -LiteralPath $infStderrPath -ErrorAction SilentlyContinue)
    $infStdout = (Get-Content -Raw -LiteralPath $infStdoutPath -ErrorAction SilentlyContinue)

    if ($infExitCode -ne 0) {
        throw "Test inference failed with exit code $infExitCode. Stderr: $infStderr"
    }

    $inferenceSeconds = [math]::Round($inferenceStopwatch.Elapsed.TotalSeconds, 2)

    # Check that our project's llama-server is gone after inference
    Start-Sleep -Seconds 1
    $matchingLlamaAfter = Get-ProjectLlamaProcess
    $llamaExitedAfter = ($matchingLlamaAfter.Count -eq 0)

    [ordered]@{
        IdleSecondsMeasured              = [math]::Round($stopwatch.Elapsed.TotalSeconds, 1)
        LlamaServerDetectedDuringIdle     = $llamaDetectedDuringIdle
        AverageIdleCpuPercent            = $avgCpu
        AverageIdleMemoryMB              = $avgMemMB
        PeakIdleMemoryMB                 = $peakMemMB
        LlamaServerDetectedDuringInference = $llamaDetectedDuringInference
        LlamaServerExitedAfterInference  = $llamaExitedAfter
        InferenceDurationSeconds         = $inferenceSeconds
        InferenceExitCode                = $infExitCode
    } | ConvertTo-Json -Compress

} finally {
    if (-not $process.HasExited) {
        Stop-Process -Id $supPid -Force -ErrorAction SilentlyContinue
    }
    Remove-Item -LiteralPath $stdoutPath -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $stderrPath -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $infStdoutPath -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $infStderrPath -Force -ErrorAction SilentlyContinue
    if ($null -ne $infCodePath) {
        Remove-Item -LiteralPath $infCodePath -Force -ErrorAction SilentlyContinue
    }
}
