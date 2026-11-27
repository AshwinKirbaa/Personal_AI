import json
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).parents[1]


def test_resource_script_reports_only_bounded_metrics(tmp_path: Path) -> None:
    worker = tmp_path / "worker.py"
    worker.write_text(
        "import time\ndata=bytearray(2_000_000)\ntime.sleep(.25)\n",
        encoding="utf-8",
    )
    completed = subprocess.run(
        [
            "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
            str(ROOT / "scripts" / "measure_resources.ps1"),
            "-Executable", sys.executable,
            "-Arguments", f'"{worker}"',
            "-SampleMilliseconds", "20",
        ],
        check=True,
        capture_output=True,
        text=True,
    )

    result = json.loads(completed.stdout)
    assert set(result) == {
        "IdleWorkingSetMB", "PeakWorkingSetMB", "ColdInferenceSeconds",
        "CompletionSeconds", "ExitCode",
    }
    assert result["PeakWorkingSetMB"] >= result["IdleWorkingSetMB"] >= 0
    assert result["CompletionSeconds"] > 0
    assert str(worker) not in completed.stdout

