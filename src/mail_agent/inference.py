import asyncio
import json
import logging
import os
import signal
import subprocess
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

logger = logging.getLogger("mail_agent.inference")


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
                logger.info("Starting local model runner for task %s", request.task)
                creationflags = (
                    getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                    | getattr(subprocess, "CREATE_NO_WINDOW", 0)
                    if os.name == "nt"
                    else 0
                )
                self._process = subprocess.Popen(
                    self._command,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    creationflags=creationflags,
                    start_new_session=os.name != "nt",
                )
                try:
                    stdout, stderr = await asyncio.to_thread(
                        self._process.communicate, payload, self._timeout
                    )
                except subprocess.TimeoutExpired as exc:
                    logger.error("Local model timed out after %.1f seconds", self._timeout)
                    _kill_process_tree(self._process)
                    raise InferenceError("local model timed out") from exc
                if self._process.returncode != 0:
                    detail = stderr.decode("utf-8", errors="replace").strip()
                    logger.error("Local model process failed with exit code %s", self._process.returncode)
                    suffix = f": {detail}" if detail else ""
                    raise InferenceError(
                        f"local model exited with code {self._process.returncode}{suffix}"
                    )
                try:
                    res = InferenceResult.model_validate_json(stdout)
                    logger.info("Local model finished successfully for task %s (model: %s)", request.task, res.model)
                    return res
                except (ValidationError, ValueError) as exc:
                    logger.error("Local model returned invalid JSON output")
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
        try:
            subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=5,
            )
        except Exception:
            pass
    else:
        try:
            os.killpg(os.getpgid(process.pid), signal.SIGKILL)
        except (ProcessLookupError, OSError):
            pass
    if process.poll() is None:
        try:
            process.kill()
        except OSError:
            pass
    try:
        process.wait(timeout=3)
    except subprocess.TimeoutExpired:
        pass


class OpenRouterInferenceRunner:
    def __init__(
        self,
        *,
        api_key: str,
        model: str = "openai/gpt-4o-mini",
        base_url: str = "https://openrouter.ai/api/v1",
        timeout_seconds: float = 60.0,
        max_retries: int = 2,
    ) -> None:
        if not api_key.strip():
            raise ValueError("OpenRouter API key must not be blank")
        self._api_key = api_key
        self._model = model
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout_seconds
        self._max_retries = max_retries

    async def run(self, request: InferenceRequest) -> InferenceResult:
        import urllib.error
        import urllib.request
        from mail_agent.llama_worker import schema_for_task

        body = json.dumps(
            {
                "model": self._model,
                "messages": [
                    {
                        "role": "system",
                        "content": (
                            "Analyze the email JSON and return strictly valid JSON matching the schema. "
                            "Never invent dates, years, or actions."
                        ),
                    },
                    {"role": "user", "content": request.content},
                ],
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {
                        "name": request.task,
                        "strict": True,
                        "schema": schema_for_task(request.task),
                    },
                },
                "max_tokens": 1024,
            }
        ).encode("utf-8")

        url = f"{self._base_url}/chat/completions"
        last_exc: Exception | None = None
        for attempt in range(self._max_retries + 1):
            req = urllib.request.Request(
                url,
                data=body,
                headers={
                    "Authorization": f"Bearer {self._api_key}",
                    "Content-Type": "application/json",
                },
                method="POST",
            )
            try:
                raw = await asyncio.to_thread(self._send_request, req)
                parsed = json.loads(raw)
                content = parsed["choices"][0]["message"]["content"]
                return InferenceResult(model=self._model, data=json.loads(content))
            except urllib.error.HTTPError as exc:
                last_exc = exc
                logger.warning("OpenRouter HTTP error %s on attempt %d", exc.code, attempt + 1)
                if exc.code < 500 and exc.code != 429:
                    raise InferenceError(f"OpenRouter request failed with status {exc.code}") from None
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, KeyError, IndexError) as exc:
                last_exc = exc
                logger.warning("OpenRouter transient failure (%s) on attempt %d", type(exc).__name__, attempt + 1)
            if attempt < self._max_retries:
                await asyncio.sleep(0.5 * (2**attempt))

        raise InferenceError(
            f"OpenRouter request failed after {self._max_retries + 1} attempts ({type(last_exc).__name__})"
        ) from None

    def _send_request(self, req: Any) -> str:
        import urllib.request

        with urllib.request.urlopen(req, timeout=self._timeout) as resp:
            return resp.read().decode("utf-8")
