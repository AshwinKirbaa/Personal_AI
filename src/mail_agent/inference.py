import asyncio
import json
import os
import signal
import subprocess
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError


class InferenceRequest(BaseModel):
    model_config = ConfigDict(frozen=True)

    task: str = Field(min_length=1)
    content: str


class InferenceResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    model: str = Field(min_length=1)
    data: dict[str, Any]


class InferenceError(RuntimeError):
    pass


class InferenceRunner:
    def __init__(
        self,
        command: tuple[str, ...],
        *,
        timeout_seconds: float = 180,
        max_input_chars: int = 100_000,
    ) -> None:
        if not command:
            raise ValueError("model command must not be empty")
        self._command = command
        self._timeout = timeout_seconds
        self._max_input_chars = max_input_chars
        self._process: subprocess.Popen[bytes] | None = None
        self._lock = asyncio.Lock()

    @property
    def active_pid(self) -> int | None:
        return self._process.pid if self._process and self._process.returncode is None else None

    async def run(self, request: InferenceRequest) -> InferenceResult:
        if len(request.content) > self._max_input_chars:
            raise ValueError("input exceeds configured character limit")
        payload = request.model_dump_json().encode("utf-8")
        async with self._lock:
            try:
                self._process = subprocess.Popen(
                    self._command,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
                    start_new_session=os.name != "nt",
                )
                try:
                    stdout, stderr = await asyncio.to_thread(
                        self._process.communicate, payload, self._timeout
                    )
                except subprocess.TimeoutExpired as exc:
                    _kill_process_tree(self._process)
                    raise InferenceError("local model timed out") from exc
                if self._process.returncode != 0:
                    detail = stderr.decode("utf-8", errors="replace").strip()
                    suffix = f": {detail}" if detail else ""
                    raise InferenceError(
                        f"local model exited with code {self._process.returncode}{suffix}"
                    )
                try:
                    return InferenceResult.model_validate_json(stdout)
                except (ValidationError, ValueError) as exc:
                    raise InferenceError("local model returned invalid JSON") from exc
            finally:
                if self._process and self._process.returncode is None:
                    _kill_process_tree(self._process)
                self._process = None

    async def close(self) -> None:
        if self._process and self._process.returncode is None:
            _kill_process_tree(self._process)
        self._process = None


def _kill_process_tree(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(process.pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=10,
        )
    else:
        try:
            os.killpg(os.getpgid(process.pid), signal.SIGKILL)
        except ProcessLookupError:
            pass
    if process.poll() is None:
        process.kill()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass
