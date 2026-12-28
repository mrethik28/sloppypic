"""The only module that talks to a model. Claude Code or OMP, selected by environment."""

import base64
import json
import os
import subprocess
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path

BACKEND = os.environ.get("SLOPPYPIC_BACKEND", "claude")
OPUS = "kimi" if BACKEND == "omp" else "claude-opus-5-6"
SONNET = "kimi" if BACKEND == "omp" else "claude-sonnet-5-6"

_slots = threading.Semaphore(4)


@dataclass
class Reply:
    text: str
    data: dict | None
    cost: float


class ModelError(RuntimeError):
    pass


def ask(
    prompt: str,
    model: str,
    system: str = "You are a precise, thoughtful member of a design studio.",
    images: tuple[Path, ...] = (),
    schema: dict | None = None,
    web: bool = False,
) -> Reply:
    if BACKEND == "omp":
        return ask_omp(prompt, model, system, images, schema, web)
    if BACKEND != "claude":
        raise ModelError(f"Unknown SLOPPYPIC_BACKEND: {BACKEND}")
    content = [
        {
            "type": "image",
            "source": {
                "type": "base64",
                "media_type": "image/png",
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

    with _slots, tempfile.TemporaryDirectory() as empty:
        done = subprocess.run(
            command,
            check=False,
            input=json.dumps(message) + "\n",
            capture_output=True,
            text=True,
            cwd=empty,
            timeout=900,
        )
    events = [json.loads(line) for line in done.stdout.splitlines() if line.startswith("{")]
    result = next((e for e in reversed(events) if e.get("type") == "result"), None)
    if result is None or result.get("is_error"):
        detail = (result or {}).get("result") or done.stderr[-500:] or "no result"
        raise ModelError(f"{model}: {detail}")
    data = result.get("structured_output")
    if schema and data is None:
        raise ModelError(f"{model}: no structured reply")
    return Reply(result.get("result") or "", data, result.get("total_cost_usd") or 0.0)
