import json
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).parents[1]


def test_resource_script_reports_only_bounded_metrics(tmp_path: Path) -> None:
    worker = tmp_path / "worker.py"
    worker.write_text(
        "import os,pathlib,subprocess,sys\nsys.stdin.read()\n"
        "child=subprocess.Popen([sys.executable,'-c',"
            "\"import time; data=bytearray(b'x'*60_000_000); time.sleep(2)\"])\n"
        "pathlib.Path(os.environ['MAIL_AGENT_CHILD_PID_FILE']).write_text(str(child.pid))\n"
        "child.wait()\n",
        encoding="utf-8",
    )
    input_file = tmp_path / "request.json"
    input_file.write_text('{"sample":"private test content"}', encoding="utf-8")
    completed = subprocess.run(
        [
            "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
            str(ROOT / "scripts" / "measure_resources.ps1"),
            "-Executable", sys.executable,
            "-Arguments", f'"{worker}"',
            "-InputPath", str(input_file),
            "-ChildProcessName", "python",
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
    assert result["PeakWorkingSetMB"] >= 50
    assert result["CompletionSeconds"] > 0
    assert str(worker) not in completed.stdout
    assert "private test content" not in completed.stdout

