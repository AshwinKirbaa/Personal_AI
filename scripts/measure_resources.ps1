param(
    [Parameter(Mandatory = $true)]
    [string]$Executable,
    [string]$Arguments = "",
    [ValidateRange(10, 5000)]
    [int]$SampleMilliseconds = 100
)

$ErrorActionPreference = "Stop"
$resolvedExecutable = (Resolve-Path -LiteralPath $Executable).Path
$stdoutPath = [IO.Path]::GetTempFileName()
$stderrPath = [IO.Path]::GetTempFileName()
$startedAt = Get-Date
$idleBytes = 0L
$peakBytes = 0L
$peakAt = $startedAt

try {
    $process = Start-Process -FilePath $resolvedExecutable -ArgumentList $Arguments -PassThru -WindowStyle Hidden -RedirectStandardOutput $stdoutPath -RedirectStandardError $stderrPath
    do {
        try {
            $process.Refresh()
            $workingSet = [int64]$process.WorkingSet64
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
}

