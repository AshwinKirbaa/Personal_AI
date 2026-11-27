import sys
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

