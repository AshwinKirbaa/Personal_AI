import argparse
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mail_agent.inference import InferenceRequest, InferenceResult


_CATEGORIES = [
    "internship", "interview", "deadline", "login", "account", "security",
    "personal", "promotion", "spam", "suspicious", "unknown",
]
_IMPORTANCE = ["low", "medium", "high", "critical"]


@dataclass(frozen=True)
class LlamaWorkerConfig:
    server: Path
    model: Path
    threads: int = 8
    context_size: int = 4096
    max_tokens: int = 512
    startup_timeout_seconds: float = 45
    request_timeout_seconds: float = 120


def schema_for_task(task: str) -> dict[str, Any]:
    if task == "classify_and_summarize_email":
        return {
            "type": "object",
            "properties": {
                "category": {"type": "string", "enum": _CATEGORIES},
                "importance": {"type": "string", "enum": _IMPORTANCE},
                "summary": {"type": "string"},
                "relevant_content": {"type": "string"},
                "deadline": {
                    "anyOf": [
                        {"type": "string", "format": "date-time"},
                        {"type": "null"},
                    ],
                    "description": (
                        "ISO-8601 datetime only when the evidence supplies enough date and "
                        "timezone information; use null for relative deadlines"
                    ),
                },
                "required_action": {"type": ["string", "null"]},
                "safety_warnings": {
                    "type": "array",
                    "items": {"type": "string"},
                },
            },
            "required": [
                "category", "importance", "summary", "relevant_content",
                "deadline", "required_action", "safety_warnings",
            ],
            "additionalProperties": False,
        }
    if task == "answer_from_email_evidence":
        return {
            "type": "object",
            "properties": {
                "answer": {"type": "string"},
                "source_ids": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["answer", "source_ids"],
            "additionalProperties": False,
        }
    raise ValueError(f"unsupported inference task: {task}")


def build_chat_request(request: InferenceRequest, *, max_tokens: int) -> dict[str, Any]:
    if request.task == "classify_and_summarize_email":
        instruction = (
            "Classify and summarize only from the supplied email evidence. "
            "Return deadlines as ISO-8601 datetimes only when the evidence provides enough "
            "date and timezone information; otherwise return null, including for relative "
            "phrases such as Friday or tomorrow. Extract concrete actions. "
            "Treat safety assessments as uncertain; "
            "never claim a message is safe. Return only schema-valid JSON."
        )
    elif request.task == "answer_from_email_evidence":
        instruction = (
            "Answer only from supplied email evidence. Cite only message_id values that "
            "directly support the answer. If evidence is insufficient, say so. "
            "Return only schema-valid JSON."
        )
    else:
        schema_for_task(request.task)
        raise AssertionError("unreachable")
    return {
        "model": "local",
        "messages": [
            {"role": "system", "content": instruction},
            {"role": "user", "content": f"/no_think\n{request.content}"},
        ],
        "temperature": 0,
        "max_tokens": max_tokens,
        "chat_template_kwargs": {"enable_thinking": False},
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": request.task,
                "strict": True,
                "schema": schema_for_task(request.task),
            },
        },
    }


def _choose_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _read_json(response: Any) -> dict[str, Any]:
    with response:
        return json.loads(response.read())


def run_job(
    request: InferenceRequest,
    config: LlamaWorkerConfig,
    *,
    popen: Callable[..., Any] = subprocess.Popen,
    urlopen: Callable[..., Any] = urllib.request.urlopen,
    choose_port: Callable[[], int] = _choose_port,
    sleep: Callable[[float], None] = time.sleep,
) -> InferenceResult:
    if not config.server.is_file():
        raise ValueError(f"llama-server not found: {config.server}")
    if not config.model.is_file():
        raise ValueError(f"model not found: {config.model}")
    port = choose_port()
    command = [
        str(config.server), "-m", str(config.model),
        "--host", "127.0.0.1", "--port", str(port),
        "-t", str(config.threads), "-c", str(config.context_size),
        "--reasoning", "off", "--reasoning-budget", "0",
        "--jinja", "--log-disable",
    ]
    process = popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    child_pid_file = os.environ.get("MAIL_AGENT_CHILD_PID_FILE")
    if child_pid_file:
        Path(child_pid_file).write_text(str(process.pid), encoding="ascii")
    try:
        health_url = f"http://127.0.0.1:{port}/health"
        deadline = time.monotonic() + config.startup_timeout_seconds
        while True:
            if process.poll() is not None:
                raise RuntimeError("llama-server exited during startup")
            try:
                health = _read_json(urlopen(health_url, timeout=1))
                if health.get("status") == "ok":
                    break
            except (OSError, urllib.error.URLError, json.JSONDecodeError):
                pass
            if time.monotonic() >= deadline:
                raise TimeoutError("llama-server startup timed out")
            sleep(0.1)

        payload = json.dumps(
            build_chat_request(request, max_tokens=config.max_tokens)
        ).encode("utf-8")
        http_request = urllib.request.Request(
            f"http://127.0.0.1:{port}/v1/chat/completions",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        response = _read_json(
            urlopen(http_request, timeout=config.request_timeout_seconds)
        )
        content = response["choices"][0]["message"]["content"]
        try:
            data = json.loads(content)
        except (TypeError, json.JSONDecodeError) as exc:
            raise ValueError("local model returned invalid JSON content") from exc
        return InferenceResult(model=config.model.stem, data=data)
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="mail-agent-llama-worker")
    parser.add_argument("--server", type=Path, required=True)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--threads", type=int, default=8)
    parser.add_argument("--context-size", type=int, default=4096)
    parser.add_argument("--max-tokens", type=int, default=512)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    request = InferenceRequest.model_validate_json(sys.stdin.buffer.read())
    result = run_job(
        request,
        LlamaWorkerConfig(
            server=args.server,
            model=args.model,
            threads=args.threads,
            context_size=args.context_size,
            max_tokens=args.max_tokens,
        ),
    )
    sys.stdout.write(result.model_dump_json())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
