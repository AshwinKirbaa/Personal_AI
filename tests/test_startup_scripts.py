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
    pythonw = tmp_path / "venv" / "pythonw.exe"
    pythonw.write_bytes(b"")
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
    assert result["Executable"] == str(pythonw.resolve())
    assert result["ConfigPath"] == str(config.resolve())
    assert result["WorkingDirectory"] == str(config.resolve().parent)
    assert result["Arguments"] == f'-m mail_agent.cli --config "{config.resolve()}" run'
    assert len(result["Triggers"]) == 2
    assert result["Triggers"][0]["Type"] == "AtLogOn"
    assert result["Triggers"][0]["User"]
    assert result["Triggers"][1] == {"Type": "Once", "RepetitionInterval": "PT5M"}
    assert result["RunLevel"] == "Limited"
    assert result["StartWhenAvailable"] is True
    assert result["MultipleInstances"] == "IgnoreNew"
    assert result["RestartCount"] == 3
    assert result["RestartInterval"] == "PT1M"
    assert result["ExecutionTimeLimit"] == "PT0S"
    assert result["AllowStartIfOnBatteries"] is True
    assert result["DontStopIfGoingOnBatteries"] is True
    assert result["ReplaceExisting"] is True


def test_register_startup_script_configures_logon_and_watchdog_triggers() -> None:
    script = (ROOT / "scripts" / "register_startup.ps1").read_text(encoding="utf-8")

    assert "New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME" in script
    assert "New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 5)" in script
    assert "-Trigger $triggers" in script


def test_unregister_startup_dry_run_targets_only_named_task() -> None:
    result = powershell_json(ROOT / "scripts" / "unregister_startup.ps1")

    assert result == {"TaskName": "PersonalEmailAgent", "Action": "Unregister"}


def test_start_stop_status_scripts_dry_run() -> None:
    start_res = powershell_json(ROOT / "scripts" / "start_agent.ps1")
    assert start_res == {"TaskName": "PersonalEmailAgent", "Action": "Start"}

    stop_res = powershell_json(ROOT / "scripts" / "stop_agent.ps1")
    assert stop_res["TaskName"] == "PersonalEmailAgent"
    assert stop_res["Action"] == "Stop"
    assert "ProjectDir" in stop_res
    assert "ConfigPath" in stop_res

    status_res = powershell_json(ROOT / "scripts" / "agent_status.ps1")
    assert status_res["TaskName"] == "PersonalEmailAgent"
    assert status_res["Action"] == "Status"
    assert "ProjectDir" in status_res
    assert "ConfigPath" in status_res


def test_measure_idle_and_inference_dry_run() -> None:
    measure_res = powershell_json(ROOT / "scripts" / "measure_idle_and_inference.ps1")
    assert measure_res["Script"] == "measure_idle_and_inference.ps1"
    assert "ConfigPath" in measure_res
    assert "Executable" in measure_res
    assert measure_res["IdleDurationSeconds"] == 300
    assert measure_res["ShortTestMode"] is False


def test_stop_agent_refuses_to_kill_unrelated_process(tmp_path: Path) -> None:
    # Test that stop_agent targeting a non-existent/unrelated PID doesn't kill anything
    fake_pid_file = tmp_path / "mail_agent.pid"
    fake_pid_file.write_text("99999999", encoding="ascii")
    # Calling stop_agent with custom project dir pointing to tmp_path should handle gracefully
    completed = subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(ROOT / "scripts" / "stop_agent.ps1"),
            "-TaskName",
            "NonExistentTaskForTesting",
            "-ProjectDir",
            str(tmp_path),
            "-ConfigPath",
            str(tmp_path / "fake.env"),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "Stopped NonExistentTaskForTesting." in completed.stdout



