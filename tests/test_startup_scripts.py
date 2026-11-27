import json
import subprocess
from pathlib import Path


ROOT = Path(__file__).parents[1]


def powershell_json(script: Path, *arguments: str) -> dict:
    completed = subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(script),
            *arguments,
            "-DryRun",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(completed.stdout)


def test_register_startup_dry_run_resolves_paths_and_uses_user_logon(tmp_path: Path) -> None:
    executable = tmp_path / "venv" / "python.exe"
    executable.parent.mkdir()
    executable.write_bytes(b"")
    config = tmp_path / "agent.env"
    config.write_text("settings", encoding="utf-8")

    result = powershell_json(
        ROOT / "scripts" / "register_startup.ps1",
        "-Executable",
        str(executable),
        "-ConfigPath",
        str(config),
    )

    assert result["TaskName"] == "PersonalEmailAgent"
    assert result["Executable"] == str(executable.resolve())
    assert result["ConfigPath"] == str(config.resolve())
    assert result["Arguments"] == f'-m mail_agent.cli --config "{config.resolve()}" run'
    assert result["Trigger"] == "AtLogOn"
    assert result["RunLevel"] == "Limited"
    assert result["ReplaceExisting"] is True


def test_unregister_startup_dry_run_targets_only_named_task() -> None:
    result = powershell_json(ROOT / "scripts" / "unregister_startup.ps1")

    assert result == {"TaskName": "PersonalEmailAgent", "Action": "Unregister"}

