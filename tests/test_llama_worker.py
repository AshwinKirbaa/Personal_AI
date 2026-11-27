import json
from pathlib import Path

import pytest

from mail_agent.inference import InferenceRequest
from mail_agent.llama_worker import (
    LlamaWorkerConfig,
    build_chat_request,
    run_job,
    schema_for_task,
)


def test_analysis_schema_requires_every_validated_field() -> None:
    schema = schema_for_task("classify_and_summarize_email")

    assert set(schema["required"]) == {
        "category", "importance", "summary", "relevant_content", "deadline",
        "required_action", "safety_warnings",
    }
    assert schema["properties"]["category"]["enum"] == [
        "internship", "interview", "deadline", "login", "account", "security",
        "personal", "promotion", "spam", "suspicious", "unknown",
    ]
    deadline = schema["properties"]["deadline"]
    assert deadline["anyOf"][0]["format"] == "date-time"
    assert "relative" in deadline["description"]
    assert schema["additionalProperties"] is False


def test_answer_schema_requires_citations() -> None:
    schema = schema_for_task("answer_from_email_evidence")

    assert schema["required"] == ["answer", "source_ids"]
    assert schema["properties"]["source_ids"]["items"] == {"type": "string"}


def test_unknown_task_is_rejected_before_model_start() -> None:
    with pytest.raises(ValueError, match="unsupported inference task"):
        schema_for_task("do_anything")


def test_chat_request_disables_thinking_and_constrains_json() -> None:
    request = build_chat_request(
        InferenceRequest(task="classify_and_summarize_email", content='{"body":"deadline Friday"}'),
        max_tokens=256,
    )

    assert request["temperature"] == 0
    assert request["max_tokens"] == 256
    assert request["chat_template_kwargs"] == {"enable_thinking": False}
    assert request["response_format"]["type"] == "json_schema"
    assert request["messages"][0]["role"] == "system"
    assert "ISO-8601" in request["messages"][0]["content"]
    assert "/no_think" in request["messages"][1]["content"]


class Response:
    def __init__(self, payload: dict) -> None:
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def read(self) -> bytes:
        return json.dumps(self.payload).encode()


class Process:
    def __init__(self) -> None:
        self.returncode = None
        self.terminated = False
        self.killed = False

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = 0

    def wait(self, timeout=None):
        return self.returncode

    def kill(self):
        self.killed = True
        self.returncode = -1


def test_run_job_starts_local_server_returns_data_and_terminates(tmp_path: Path) -> None:
    server = tmp_path / "llama-server.exe"
    model = tmp_path / "model.gguf"
    server.write_bytes(b"")
    model.write_bytes(b"")
    process = Process()
    commands = []
    calls = 0

    def popen(command, **kwargs):
        commands.append((command, kwargs))
        return process

    def urlopen(request, timeout):
        nonlocal calls
        calls += 1
        if calls == 1:
            return Response({"status": "ok"})
        return Response(
            {"choices": [{"message": {"content": '{"answer":"Friday","source_ids":["m1"]}'}}]}
        )

    result = run_job(
        InferenceRequest(task="answer_from_email_evidence", content="evidence"),
        LlamaWorkerConfig(server=server, model=model, threads=8, context_size=2048),
        popen=popen,
        urlopen=urlopen,
        choose_port=lambda: 19001,
        sleep=lambda _: None,
    )

    assert result.model == "model"
    assert result.data == {"answer": "Friday", "source_ids": ["m1"]}
    command = commands[0][0]
    assert command[:3] == [str(server), "-m", str(model)]
    assert ["--host", "127.0.0.1"] == command[3:5]
    assert "--reasoning" in command and "off" in command
    assert "--reasoning-budget" in command and "0" in command
    assert commands[0][1]["stdout"] is not None
    assert process.terminated is True


def test_run_job_terminates_server_when_response_is_invalid(tmp_path: Path) -> None:
    server = tmp_path / "llama-server.exe"
    model = tmp_path / "model.gguf"
    server.write_bytes(b"")
    model.write_bytes(b"")
    process = Process()
    responses = iter(
        [Response({"status": "ok"}), Response({"choices": [{"message": {"content": "not json"}}]})]
    )

    with pytest.raises(ValueError, match="invalid JSON"):
        run_job(
            InferenceRequest(task="answer_from_email_evidence", content="evidence"),
            LlamaWorkerConfig(server=server, model=model),
            popen=lambda *args, **kwargs: process,
            urlopen=lambda *args, **kwargs: next(responses),
            choose_port=lambda: 19001,
            sleep=lambda _: None,
        )

    assert process.terminated is True

