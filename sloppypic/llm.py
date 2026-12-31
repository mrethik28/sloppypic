"""The only module that talks to a model. Claude Code or OMP, selected by environment."""

import base64
import json
import os
import signal
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

BACKEND = os.environ.get("SLOPPYPIC_BACKEND", "claude")
MODEL = os.environ.get("SLOPPYPIC_MODEL")
OPUS = MODEL or ("kimi" if BACKEND == "omp" else "claude-opus-5-6")
SONNET = MODEL or ("kimi" if BACKEND == "omp" else "claude-sonnet-5-6")


def process_environment(model: str) -> dict[str, str]:
    """Select a provider key without putting it in command arguments or logs."""
    env = os.environ.copy()
    key = os.environ.get("SLOPPYPIC_API_KEY")
    if key:
        variable = (
            "OPENAI_API_KEY"
            if model.startswith(("openai/", "gpt-"))
            else "OPENCODE_API_KEY"
            if model.startswith("opencode")
            else "ANTHROPIC_API_KEY"
        )
        env[variable] = key
    return env


TIMEOUT = 900
IMAGE_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}
Stop = Callable[[], bool]
_slots = threading.Semaphore(4)


@dataclass
class Reply:
    text: str
    data: dict | None
    cost: float


class ModelError(RuntimeError):
    pass


class Stopped(Exception):
    """The caller's stop() became true while the model was working."""


@contextmanager
def _slot(stop: Stop | None) -> Iterator[None]:
    while not _slots.acquire(timeout=0.5):
        if stop and stop():
            raise Stopped
    try:
        yield
    finally:
        _slots.release()


def _execute(
    command: list[str], stop: Stop | None, cwd: str, env: dict[str, str], text: str | None = None
) -> subprocess.CompletedProcess:
    """Runs a CLI and ends it, with everything it started, when stop() becomes true."""
    process = subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL if text is None else subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=cwd,
        env=env,
        start_new_session=True,
    )
    deadline = time.monotonic() + TIMEOUT
    try:
        while True:
            try:
                out, err = process.communicate(text, timeout=0.5)
                return subprocess.CompletedProcess(command, process.returncode, out, err)
            except subprocess.TimeoutExpired:
                text = None  # already handed over
            if stop and stop():
                raise Stopped
            if time.monotonic() > deadline:
                raise ModelError(f"{command[0]}: no reply in {TIMEOUT} seconds")
    except BaseException:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.communicate()
        raise


def ask(
    prompt: str,
    model: str,
    system: str = "You are a precise, thoughtful member of a design studio.",
    images: tuple[Path, ...] = (),
    schema: dict | None = None,
    web: bool = False,
    stop: Stop | None = None,
) -> Reply:
    if BACKEND == "api":
        from .llm_api import ask_api

        return ask_api(prompt, model, system, images, schema, web, stop)
    if BACKEND == "omp":
        return ask_omp(prompt, model, system, images, schema, web, stop)
    if BACKEND != "claude":
        raise ModelError(f"Unknown SLOPPYPIC_BACKEND: {BACKEND}")
    content = [
        {
            "type": "image",
            "source": {
                "type": "base64",
                "media_type": IMAGE_TYPES[image.suffix.lower()],
                "data": base64.b64encode(image.read_bytes()).decode(),
            },
        }
        for image in images
    ]
    content.append({"type": "text", "text": prompt})
    message = {"type": "user", "message": {"role": "user", "content": content}}

    command = ["claude", "-p", "--model", model, "--effort", "medium"]
    command += ["--input-format", "stream-json", "--output-format", "stream-json", "--verbose"]
    # Nothing from the user's own Claude setup may leak into the designs.
    command += ["--no-session-persistence", "--strict-mcp-config", "--disable-slash-commands"]
    command += ["--setting-sources", "", "--system-prompt", system]
    command += ["--tools", "WebSearch" if web else ""]
    if web:
        command += ["--allowedTools", "WebSearch"]
    if schema:
        command += ["--json-schema", json.dumps(schema)]

    with _slot(stop), tempfile.TemporaryDirectory() as empty:
        line = json.dumps(message) + "\n"
        done = _execute(command, stop, empty, process_environment(model), line)
    events = [json.loads(line) for line in done.stdout.splitlines() if line.startswith("{")]
    result = next((e for e in reversed(events) if e.get("type") == "result"), None)
    if result is None or result.get("is_error"):
        detail = (result or {}).get("result") or done.stderr[-500:] or "no result"
        raise ModelError(f"{model}: {detail}")
    data = result.get("structured_output")
    if schema and data is None:
        raise ModelError(f"{model}: no structured reply")
    return Reply(result.get("result") or "", data, result.get("total_cost_usd") or 0.0)


def ask_omp(
    prompt: str,
    model: str,
    system: str,
    images: tuple[Path, ...],
    schema: dict | None,
    web: bool,
    stop: Stop | None = None,
) -> Reply:
    """OMP needs a direct prompt; piped stdin can stall in its headless startup."""
    command = [
        "omp",
        "-p",
        *(f"@{image.resolve()}" for image in images),
        prompt,
        "--model",
        model,
        "--mode",
        "json",
        "--no-session",
        "--no-extensions",
        "--no-skills",
        "--no-context-files",
        "--system-prompt",
        system,
        "--tools",
        "web_search" if web else "",
    ]
    with tempfile.TemporaryDirectory() as empty:
        if schema:
            schema_path = Path(empty) / "schema.json"
            schema_path.write_text(json.dumps(schema))
            command += ["--output-schema", str(schema_path)]
        with _slot(stop):
            done = _execute(command, stop, empty, process_environment(model))
    events = []
    for line in done.stdout.splitlines():
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            pass
    if done.returncode:
        raise ModelError(f"{model}: {done.stderr[-500:] or done.stdout[-500:]}")
    assistants = [
        event["message"]
        for event in events
        if event.get("type") == "message_end"
        and event.get("message", {}).get("role") == "assistant"
    ]
    if not assistants:
        raise ModelError(f"{model}: no assistant reply")
    text = "\n".join(
        part.get("text", "")
        for message in assistants
        for part in message.get("content", [])
        if part.get("type") == "text"
    ).strip()
    data = next(
        (
            event.get("result", {}).get("details", {}).get("data")
            for event in reversed(events)
            if event.get("type") == "tool_execution_end" and event.get("toolName") == "yield"
        ),
        None,
    )
    if schema and data is None:
        raise ModelError(f"{model}: no structured reply")
    cost = sum(message.get("usage", {}).get("cost", {}).get("total", 0.0) for message in assistants)
    return Reply(text, data, cost)
