param(
    [Parameter(Mandatory = $true)]
    [string]$Executable,
    [string]$Arguments = "",
    [string]$InputPath = "",
    [string]$ChildProcessName = "",
    [ValidateRange(10, 5000)]
    [int]$SampleMilliseconds = 100
)

$ErrorActionPreference = "Stop"
$resolvedExecutable = (Resolve-Path -LiteralPath $Executable).Path
$stdoutPath = [IO.Path]::GetTempFileName()
$stderrPath = [IO.Path]::GetTempFileName()
$childPidPath = [IO.Path]::GetTempFileName()
$previousChildPidFile = $env:MAIL_AGENT_CHILD_PID_FILE
$env:MAIL_AGENT_CHILD_PID_FILE = $childPidPath
$startedAt = Get-Date
$idleBytes = 0L
$peakBytes = 0L
$peakAt = $startedAt

function Get-ProcessTreeWorkingSet {
    param(
        [int]$RootProcessId,
        [string]$ChildPidPath,
        [string]$ChildProcessName
    )

    $total = 0L
    $pending = [Collections.Generic.Queue[int]]::new()
    $seen = [Collections.Generic.HashSet[int]]::new()
    $pending.Enqueue($RootProcessId)
    if (Test-Path -LiteralPath $ChildPidPath) {
        $childValue = Get-Content -Raw -LiteralPath $ChildPidPath
        if ($childValue) { $pending.Enqueue([int]$childValue) }
    }
    if ($ChildProcessName) {
        Get-Process -Name $ChildProcessName -ErrorAction SilentlyContinue |
            ForEach-Object { $pending.Enqueue([int]$_.Id) }
    }

    while ($pending.Count -gt 0) {
        $currentId = $pending.Dequeue()
        if (-not $seen.Add($currentId)) { continue }
        $current = Get-Process -Id $currentId -ErrorAction SilentlyContinue
        if ($null -ne $current) {
            $total += [int64]$current.WorkingSet64
        }
        Get-Process -ErrorAction SilentlyContinue | ForEach-Object {
            try {
                if ($null -ne $_.Parent -and $_.Parent.Id -eq $currentId) {
                    $pending.Enqueue([int]$_.Id)
                }
            } catch {
                # A process may exit while its parent relationship is inspected.
            }
        }
    }

    return $total
}

try {
    $startParams = @{
        FilePath = $resolvedExecutable
        ArgumentList = $Arguments
        PassThru = $true
        WindowStyle = "Hidden"
        RedirectStandardOutput = $stdoutPath
        RedirectStandardError = $stderrPath
    }
    if ($InputPath) {
        $startParams.RedirectStandardInput = (Resolve-Path -LiteralPath $InputPath).Path
    }
    $process = Start-Process @startParams
    do {
        try {
            $process.Refresh()
            $workingSet = Get-ProcessTreeWorkingSet -RootProcessId $process.Id -ChildPidPath $childPidPath -ChildProcessName $ChildProcessName
            if ($idleBytes -eq 0) { $idleBytes = $workingSet }
            if ($workingSet -gt $peakBytes) {
                $peakBytes = $workingSet
                $peakAt = Get-Date
            }
        } catch [System.InvalidOperationException] {
            break
        }
        if (-not $process.HasExited) {
            Start-Sleep -Milliseconds $SampleMilliseconds
        }
    } while (-not $process.HasExited)
    $process.WaitForExit()
    $completedAt = Get-Date

    [ordered]@{
        IdleWorkingSetMB = [math]::Round($idleBytes / 1MB, 2)
        PeakWorkingSetMB = [math]::Round($peakBytes / 1MB, 2)
        ColdInferenceSeconds = [math]::Round(($peakAt - $startedAt).TotalSeconds, 3)
        CompletionSeconds = [math]::Round(($completedAt - $startedAt).TotalSeconds, 3)
        ExitCode = $process.ExitCode
    } | ConvertTo-Json -Compress
} finally {
    Remove-Item -LiteralPath $stdoutPath -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $stderrPath -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $childPidPath -Force -ErrorAction SilentlyContinue
    $env:MAIL_AGENT_CHILD_PID_FILE = $previousChildPidFile
}

