"""Direct provider APIs for hosted BYOK jobs. No subscription CLI is used."""

import base64
import json
import os
from collections.abc import Iterator
from concurrent.futures import Future
from concurrent.futures import TimeoutError as NotYet
from pathlib import Path
from threading import Event, Thread

import httpx
import jsonschema

from .llm import IMAGE_TYPES, TIMEOUT, ModelError, Reply, Stop, Stopped, Watch

MAX_TOKENS = 32000


def _image(image: Path) -> tuple[str, str]:
    return IMAGE_TYPES[image.suffix.lower()], base64.b64encode(image.read_bytes()).decode()


def _image_url(image: Path) -> str:
    media_type, data = _image(image)
    return f"data:{media_type};base64,{data}"


def _structured(system: str, schema: dict | None) -> str:
    if not schema:
        return system
    return system + "\nReturn only JSON that matches this schema:\n" + json.dumps(schema)


def _reply(text: str, schema: dict | None) -> Reply:
    if not text.strip():
        raise ModelError("Provider returned an empty reply")
    if not schema:
        return Reply(text, None, 0.0)
    try:
        # Models may put a sentence or a code fence around the object.
        data = json.loads(text[text.find("{") : text.rfind("}") + 1])
        jsonschema.validate(data, schema)
    except (json.JSONDecodeError, jsonschema.ValidationError) as error:
        raise ModelError(f"Provider returned invalid structured output: {error}") from error
    return Reply(text, data, 0.0)


def _stream(provider: str, url: str, headers: dict, body: dict, gone: Event) -> Iterator[dict]:
    """The provider's events. Hangs up when nobody waits for the reply any more."""
    try:
        with httpx.stream(
            "POST", url, headers=headers, json={**body, "stream": True}, timeout=TIMEOUT
        ) as response:
            if response.is_error:
                response.read()
                raise ModelError(f"{provider} API {response.status_code}: {response.text[-500:]}")
            for line in response.iter_lines():
                if gone.is_set():
                    raise Stopped
                if line.startswith("data: {"):
                    event = json.loads(line[6:])
                    if event.get("type") == "error":
                        raise ModelError(f"{provider} API: {line[-500:]}")
                    yield event
    except httpx.HTTPError as error:
        raise ModelError(f"{provider} API: {type(error).__name__}") from error


def ask_api(
    prompt: str,
    model: str,
    system: str,
    images: tuple[Path, ...],
    schema: dict | None,
    web: bool,
    stop: Stop | None = None,
    watch: Watch | None = None,
) -> Reply:
    reply: Future[Reply] = Future()
    gone = Event()
    watch = watch or (lambda kind, text: None)

    def work() -> None:
        try:
            reply.set_result(_ask(prompt, model, system, images, schema, web, watch, gone))
        except Exception as error:  # noqa: BLE001 - raised again where the reply is read
            reply.set_exception(error)

    # A silent connection cannot be checked, so the request runs beside the stop() check.
    Thread(target=work, daemon=True).start()
    while True:
        try:
            return reply.result(timeout=0.5)
        except NotYet:
            if stop and stop():
                gone.set()
                raise Stopped from None


def _ask(prompt, model, system, images, schema, web, watch, gone) -> Reply:
    key = os.environ.get("SLOPPYPIC_API_KEY")
    if not key:
        raise ModelError("This deployment requires an API key")
    if model.startswith("claude-"):
        return _anthropic(prompt, model, system, images, schema, web, watch, gone, key)
    if model.startswith("openai/"):
        name = model.removeprefix("openai/")
        return _openai(prompt, name, system, images, schema, web, watch, gone, key)
    raise ModelError(f"No direct API for model: {model}")


def _anthropic(prompt, model, system, images, schema, web, watch, gone, key) -> Reply:
    content = []
    for image in images:
        media_type, data = _image(image)
        source = {"type": "base64", "media_type": media_type, "data": data}
        content.append({"type": "image", "source": source})
    content.append({"type": "text", "text": prompt})
    body = {
        "model": model,
        "max_tokens": MAX_TOKENS,
        "messages": [{"role": "user", "content": content}],
    }
    if instructions := _structured(system, schema):
        body["system"] = instructions
    if web:
        body["tools"] = [{"type": "web_search_20250305", "name": "web_search", "max_uses": 3}]
    events = _stream(
        "Anthropic",
        "https://api.anthropic.com/v1/messages",
        {"x-api-key": key, "anthropic-version": "2023-06-01"},
        body,
        gone,
    )
    text, query, ending = "", "", None
    for event in events:
        if event["type"] == "content_block_start":
            query = ""
        elif event["type"] == "content_block_delta":
            if part := event["delta"].get("text"):
                text += part
                watch("text", part)
            query += event["delta"].get("partial_json", "")
        elif event["type"] == "content_block_stop" and query:
            watch("search", json.loads(query).get("query", ""))
            query = ""
        elif event["type"] == "message_delta":
            ending = event["delta"].get("stop_reason")
    if ending != "end_turn":
        raise ModelError(f"Anthropic API stopped early: {ending}")
    return _reply(text, schema)


def _openai(prompt, model, system, images, schema, web, watch, gone, key) -> Reply:
    content = [{"type": "input_image", "image_url": _image_url(image)} for image in images]
    content.append({"type": "input_text", "text": prompt})
    body = {
        "model": model,
        "instructions": system,
        "input": [{"role": "user", "content": content}],
        "max_output_tokens": MAX_TOKENS,
        "store": False,
    }
    if web:
        body["tools"] = [{"type": "web_search"}]
    if schema:
        body["text"] = {
            "format": {"type": "json_schema", "name": "response", "strict": True, "schema": schema}
        }
    events = _stream(
        "OpenAI",
        "https://api.openai.com/v1/responses",
        {"Authorization": f"Bearer {key}"},
        body,
        gone,
    )
    text, ending = "", None
    for event in events:
        if event["type"] == "response.output_text.delta":
            text += event["delta"]
            watch("text", event["delta"])
        elif event["type"] == "response.output_item.done":
            if event["item"]["type"] == "web_search_call":
                watch("search", event["item"].get("action", {}).get("query", ""))
        elif event["type"] in {"response.completed", "response.incomplete", "response.failed"}:
            ending = event["type"].removeprefix("response.")
    if ending != "completed":
        raise ModelError(f"OpenAI API stopped early: {ending}")
    return _reply(text, schema)
