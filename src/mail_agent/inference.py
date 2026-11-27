import asyncio
import json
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
        timeout_seconds: float = 120,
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
                )
                try:
                    stdout, stderr = await asyncio.to_thread(
                        self._process.communicate, payload, self._timeout
                    )
                except subprocess.TimeoutExpired as exc:
                    self._process.kill()
                    await asyncio.to_thread(self._process.wait)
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
                self._process = None

    async def close(self) -> None:
        if self._process and self._process.returncode is None:
            self._process.kill()
            await asyncio.to_thread(self._process.wait)
        self._process = None
