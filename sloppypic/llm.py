"""The only module that talks to a model. Claude Code or OMP, selected by environment."""

import base64
import json
import os
import re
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
# Called with ("text", next part), ("search", query) or ("restart", "") while the model works.
Watch = Callable[[str, str], None]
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
    command: list[str],
    stop: Stop | None,
    cwd: str,
    env: dict[str, str],
    text: str | None = None,
    on_line: Callable[[str], None] | None = None,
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
    out, err = [], []

    def write() -> None:
        try:
            with process.stdin as pipe:
                pipe.write(text)
        except BrokenPipeError:
            pass  # the process ended early; its exit code says why

    def read() -> None:
        for line in process.stdout:
            out.append(line)
            if on_line:
                on_line(line)

    jobs = [read, lambda: err.append(process.stderr.read())] + ([write] if text else [])
    threads = [threading.Thread(target=job, daemon=True) for job in jobs]
    for thread in threads:
        thread.start()
    deadline = time.monotonic() + TIMEOUT
    try:
        while True:
            try:
                code = process.wait(timeout=0.5)
                for thread in threads:
                    thread.join()
                return subprocess.CompletedProcess(command, code, "".join(out), "".join(err))
            except subprocess.TimeoutExpired:
                pass
            if stop and stop():
                raise Stopped
            if time.monotonic() > deadline:
                raise ModelError(f"{command[0]}: no reply in {TIMEOUT} seconds")
    except BaseException:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait()
        raise


def _claude_lines(watch: Watch, structured: bool) -> Callable[[str], None]:
    """Turns Claude Code's stream into watch() calls."""
    block = ""

    def on_line(line: str) -> None:
        nonlocal block
        if not line.startswith("{"):
            return
        message = json.loads(line)
        if message.get("type") == "assistant":
            for part in message["message"]["content"]:
                if part.get("name") == "WebSearch":
                    watch("search", part["input"].get("query", ""))
        if message.get("type") != "stream_event":
            return
        event = message["event"]
        if event["type"] == "content_block_start":
            block = event["content_block"].get("name") or event["content_block"]["type"]
            if block == "StructuredOutput":
                watch("restart", "")
        elif event["type"] == "content_block_delta":
            delta = event["delta"]
            if structured and block == "StructuredOutput":
                watch("text", delta.get("partial_json", ""))
            elif not structured and block == "text":
                watch("text", delta.get("text", ""))

    return on_line


def _omp_lines(watch: Watch, structured: bool) -> Callable[[str], None]:
    """Turns OMP's stream into watch() calls. A structured reply is the "data" of a yield call."""
    call = None  # the start of a tool call, until it is clear which one it is

    def on_line(line: str) -> None:
        nonlocal call
        if not line.startswith("{"):
            return
        message = json.loads(line)
        if message.get("type") == "tool_execution_start" and message["toolName"] == "web_search":
            watch("search", message["args"].get("query", ""))
        event = message.get("assistantMessageEvent") or {}
        kind, part = event.get("type"), event.get("delta", "")
        if kind == "text_delta" and not structured:
            watch("text", part)
        elif kind == "toolcall_start" and structured:
            call = ""
        elif kind == "toolcall_delta" and structured:
            if call is None:
                watch("text", part)
                return
            call += part
            if start := re.match(r'\s*\{\s*"data"\s*:\s*(?=\{)', call):
                watch("restart", "")
                watch("text", call[start.end() :])
                call = None

    return on_line


def ask(
    prompt: str,
    model: str,
    system: str = "You are a precise, thoughtful member of a design studio.",
    images: tuple[Path, ...] = (),
    schema: dict | None = None,
    web: bool = False,
    stop: Stop | None = None,
    watch: Watch | None = None,
) -> Reply:
    if BACKEND == "api":
        from .llm_api import ask_api

        return ask_api(prompt, model, system, images, schema, web, stop, watch)
    if BACKEND == "omp":
        return ask_omp(prompt, model, system, images, schema, web, stop, watch)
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
    if watch:
        command += ["--include-partial-messages"]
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
        on_line = _claude_lines(watch, bool(schema)) if watch else None
        done = _execute(command, stop, empty, process_environment(model), line, on_line)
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
    watch: Watch | None = None,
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
            on_line = _omp_lines(watch, bool(schema)) if watch else None
            done = _execute(command, stop, empty, process_environment(model), on_line=on_line)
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
