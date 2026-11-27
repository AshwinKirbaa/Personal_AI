param(
    [Parameter(Mandatory = $true)]
    [string]$Executable,
    [string]$Arguments = "",
    [string]$InputPath = "",
    [ValidateRange(10, 5000)]
    [int]$SampleMilliseconds = 100
)

$ErrorActionPreference = "Stop"
$resolvedExecutable = (Resolve-Path -LiteralPath $Executable).Path
$stdoutPath = [IO.Path]::GetTempFileName()
$stderrPath = [IO.Path]::GetTempFileName()
$childPidPath = [IO.Path]::GetTempFileName()
$startedAt = Get-Date
$idleBytes = 0L
$peakBytes = 0L
$peakAt = $startedAt
$childProcessMeasured = $false

function Get-ProcessTreeWorkingSet {
    param(
        [int]$RootProcessId,
        [string]$ChildPidPath
    )

    $total = 0L
    $pending = [Collections.Generic.Queue[int]]::new()
    $seen = [Collections.Generic.HashSet[int]]::new()
    $pending.Enqueue($RootProcessId)
    if (Test-Path -LiteralPath $ChildPidPath) {
        $childValue = Get-Content -Raw -LiteralPath $ChildPidPath
        if ($childValue) { $pending.Enqueue([int]$childValue) }
    }

    while ($pending.Count -gt 0) {
        $currentId = $pending.Dequeue()
        if (-not $seen.Add($currentId)) { continue }
        $current = Get-Process -Id $currentId -ErrorAction SilentlyContinue
        if ($null -ne $current) {
            $total += [math]::Max(
                [int64]$current.WorkingSet64,
                [int64]$current.PrivateMemorySize64
            )
        }
    }

    return $total
}

try {
    $effectiveArguments = $Arguments.Replace("{CHILD_PID_FILE}", $childPidPath)
    $startParams = @{
        FilePath = $resolvedExecutable
        ArgumentList = $effectiveArguments
        PassThru = $true
        WindowStyle = "Hidden"
        RedirectStandardOutput = $stdoutPath
        RedirectStandardError = $stderrPath
    }
    if ($InputPath) {
        $startParams.RedirectStandardInput = (Resolve-Path -LiteralPath $InputPath).Path
    }
    $process = Start-Process @startParams
    $null = $process.Handle
    if ($Arguments.Contains("{CHILD_PID_FILE}")) {
        for ($attempt = 0; $attempt -lt 100; $attempt++) {
            if ((Get-Content -Raw -LiteralPath $childPidPath -ErrorAction SilentlyContinue)) {
                $childProcessMeasured = $true
                break
            }
            if ($process.HasExited) { break }
            Start-Sleep -Milliseconds 20
        }
    }
    do {
        try {
            $process.Refresh()
            $workingSet = Get-ProcessTreeWorkingSet -RootProcessId $process.Id -ChildPidPath $childPidPath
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
    $process.Refresh()
    $completedAt = Get-Date

    [ordered]@{
        IdleWorkingSetMB = [math]::Round($idleBytes / 1MB, 2)
        PeakWorkingSetMB = [math]::Round($peakBytes / 1MB, 2)
        ColdInferenceSeconds = [math]::Round(($peakAt - $startedAt).TotalSeconds, 3)
        CompletionSeconds = [math]::Round(($completedAt - $startedAt).TotalSeconds, 3)
        ExitCode = $process.ExitCode
        ChildProcessMeasured = $childProcessMeasured
    } | ConvertTo-Json -Compress
} finally {
    Remove-Item -LiteralPath $stdoutPath -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $stderrPath -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $childPidPath -Force -ErrorAction SilentlyContinue
}

