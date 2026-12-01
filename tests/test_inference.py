import sys
import subprocess
import time
from pathlib import Path

import pytest

from mail_agent.inference import (
    InferenceError,
    InferenceRequest,
    InferenceRunner,
)


def script(tmp_path: Path, name: str, body: str) -> Path:
    path = tmp_path / name
    path.write_text(body, encoding="utf-8")
    return path


@pytest.mark.asyncio
async def test_runner_is_idle_until_run_and_process_exits_after_job(tmp_path: Path) -> None:
    child = script(
        tmp_path,
        "echo_model.py",
        "import json,sys\nrequest=json.load(sys.stdin)\n"
        "print(json.dumps({'model':'fake','data':{'seen':request['content']}}))\n",
    )
    runner = InferenceRunner((sys.executable, str(child)), timeout_seconds=2)

    assert runner.active_pid is None
    result = await runner.run(InferenceRequest(task="summarize", content="hello"))

    assert result.model == "fake"
    assert result.data == {"seen": "hello"}
    assert runner.active_pid is None


@pytest.mark.asyncio
async def test_runner_rejects_input_over_limit_before_starting_process(tmp_path: Path) -> None:
    runner = InferenceRunner((sys.executable, "unused.py"), max_input_chars=4)

    with pytest.raises(ValueError, match="input exceeds"):
        await runner.run(InferenceRequest(task="summarize", content="12345"))

    assert runner.active_pid is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body,error",
    [
        ("print('not json')\n", "invalid JSON"),
        ("import sys\nsys.exit(3)\n", "exited with code 3"),
    ],
)
async def test_runner_reports_invalid_output_and_nonzero_exit(
    tmp_path: Path, body: str, error: str
) -> None:
    child = script(tmp_path, "bad_model.py", body)
    runner = InferenceRunner((sys.executable, str(child)), timeout_seconds=2)

    with pytest.raises(InferenceError, match=error):
        await runner.run(InferenceRequest(task="summarize", content="hello"))

    assert runner.active_pid is None


@pytest.mark.asyncio
async def test_runner_times_out_and_terminates_child(tmp_path: Path) -> None:
    child = script(tmp_path, "slow_model.py", "import time\ntime.sleep(30)\n")
    runner = InferenceRunner((sys.executable, str(child)), timeout_seconds=0.05)

    with pytest.raises(InferenceError, match="timed out"):
        await runner.run(InferenceRequest(task="summarize", content="hello"))

    assert runner.active_pid is None


def test_constructing_runner_does_not_import_or_start_model_runtime() -> None:
    before = set(sys.modules)
    runner = InferenceRunner(("local-model",))

    assert runner.active_pid is None
    assert {"llama_cpp", "ollama"}.isdisjoint(set(sys.modules) - before)


def process_exists(pid: int) -> bool:
    result = subprocess.run(
        ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
        capture_output=True,
        text=True,
        check=False,
    )
    return f'"{pid}"' in result.stdout


@pytest.mark.asyncio
async def test_timeout_kills_wrapper_child_process_tree(tmp_path: Path) -> None:
    pid_file = tmp_path / "child.pid"
    wrapper = script(
        tmp_path,
        "tree_model.py",
        "import pathlib,subprocess,sys,time\n"
        "child=subprocess.Popen([sys.executable,'-c','import time; time.sleep(30)'])\n"
        f"pathlib.Path(r'{pid_file}').write_text(str(child.pid))\n"
        "time.sleep(30)\n",
    )
    runner = InferenceRunner((sys.executable, str(wrapper)), timeout_seconds=0.2)

    with pytest.raises(InferenceError, match="timed out"):
        await runner.run(InferenceRequest(task="summarize", content="hello"))

    child_pid = int(pid_file.read_text())
    for _ in range(20):
        if not process_exists(child_pid):
            break
        time.sleep(0.05)
    assert process_exists(child_pid) is False


@pytest.mark.asyncio
async def test_cancellation_kills_wrapper_child_process_tree(tmp_path: Path) -> None:
    pid_file = tmp_path / "cancel-child.pid"
    wrapper = script(
        tmp_path,
        "cancel_tree_model.py",
        "import pathlib,subprocess,sys,time\n"
        "child=subprocess.Popen([sys.executable,'-c','import time; time.sleep(30)'])\n"
        f"pathlib.Path(r'{pid_file}').write_text(str(child.pid))\n"
        "time.sleep(30)\n",
    )
    runner = InferenceRunner((sys.executable, str(wrapper)), timeout_seconds=30)
    task = __import__("asyncio").create_task(
        runner.run(InferenceRequest(task="summarize", content="hello"))
    )
    for _ in range(100):
        if pid_file.exists():
            break
        await __import__("asyncio").sleep(0.01)

    task.cancel()
    with pytest.raises(__import__("asyncio").CancelledError):
        await task

    child_pid = int(pid_file.read_text())
    assert process_exists(child_pid) is False


@pytest.mark.asyncio
async def test_windows_popen_uses_create_new_process_group_and_create_no_window(
    monkeypatch,
) -> None:
    import subprocess
    from mail_agent import inference as inference_mod

    captured: dict[str, object] = {}

    class FakeProcess:
        pid = 4242
        returncode = 0

        def communicate(self, input_bytes: bytes, timeout: float):
            return (b'{"model":"stub","data":{"ok":true}}', b"")

    def fake_popen(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        return FakeProcess()

    monkeypatch.setattr(inference_mod.os, "name", "nt")
    monkeypatch.setattr(inference_mod.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(inference_mod.subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200, raising=False)
    monkeypatch.setattr(inference_mod.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)

    runner = InferenceRunner(("python", "-m", "mail_agent.llama_worker"))
    res = await runner.run(InferenceRequest(task="summarize", content="hello"))

    assert res.model == "stub"
    assert res.data == {"ok": True}
    flags = captured["kwargs"]["creationflags"]
    assert flags & 0x200
    assert flags & 0x08000000
    assert captured["kwargs"]["start_new_session"] is False
    assert captured["kwargs"].get("shell", False) is False


@pytest.mark.asyncio
async def test_inference_receives_json_over_stdin_and_returns_json_over_stdout(
    tmp_path: Path,
) -> None:
    worker = script(
        tmp_path,
        "echo_json_worker.py",
        "import json, sys\n"
        "req = json.loads(sys.stdin.read())\n"
        "print(json.dumps({'model': 'echo-model', 'data': {'task': req['task'], 'content': req['content']}}))\n",
    )
    runner = InferenceRunner((sys.executable, str(worker)))
    res = await runner.run(InferenceRequest(task="classify", content="test-payload"))

    assert res.model == "echo-model"
    assert res.data == {"task": "classify", "content": "test-payload"}

