"""Direct provider APIs for hosted BYOK jobs. No subscription CLI is used."""

import base64
import json
import os
from concurrent.futures import Future
from concurrent.futures import TimeoutError as NotYet
from pathlib import Path
from threading import Thread

import httpx
import jsonschema

from .llm import IMAGE_TYPES, TIMEOUT, ModelError, Reply, Stop, Stopped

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


def _post(provider: str, url: str, headers: dict, body: dict) -> dict:
    try:
        response = httpx.post(url, headers=headers, json=body, timeout=TIMEOUT)
    except httpx.HTTPError as error:
        raise ModelError(f"{provider} API: {type(error).__name__}") from error
    if response.is_error:
        raise ModelError(f"{provider} API {response.status_code}: {response.text[-500:]}")
    return response.json()


def ask_api(
    prompt: str,
    model: str,
    system: str,
    images: tuple[Path, ...],
    schema: dict | None,
    web: bool,
    stop: Stop | None = None,
) -> Reply:
    if stop is None:
        return _ask(prompt, model, system, images, schema, web)
    reply: Future[Reply] = Future()

    def work() -> None:
        try:
            reply.set_result(_ask(prompt, model, system, images, schema, web))
        except Exception as error:  # noqa: BLE001 - raised again where the reply is read
            reply.set_exception(error)

    # A sent request cannot be recalled, so a stopped one is left to end unread.
    Thread(target=work, daemon=True).start()
    while True:
        try:
            return reply.result(timeout=0.5)
        except NotYet:
            if stop():
                raise Stopped from None


def _ask(prompt, model, system, images, schema, web) -> Reply:
    key = os.environ.get("SLOPPYPIC_API_KEY")
    if not key:
        raise ModelError("This deployment requires an API key")
    if model.startswith("claude-"):
        return _anthropic(prompt, model, system, images, schema, web, key)
    if model.startswith("openai/"):
        return _openai(prompt, model.removeprefix("openai/"), system, images, schema, web, key)
    raise ModelError(f"No direct API for model: {model}")


def _anthropic(prompt, model, system, images, schema, web, key) -> Reply:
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
    result = _post(
        "Anthropic",
        "https://api.anthropic.com/v1/messages",
        {"x-api-key": key, "anthropic-version": "2023-06-01"},
        body,
    )
    if result.get("stop_reason") != "end_turn":
        raise ModelError(f"Anthropic API stopped early: {result.get('stop_reason')}")
    text = "".join(part["text"] for part in result["content"] if part["type"] == "text")
    return _reply(text, schema)


def _openai(prompt, model, system, images, schema, web, key) -> Reply:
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
    result = _post(
        "OpenAI",
        "https://api.openai.com/v1/responses",
        {"Authorization": f"Bearer {key}"},
        body,
    )
    if result.get("status") != "completed":
        raise ModelError(f"OpenAI API stopped early: {result.get('incomplete_details')}")
    text = "".join(
        part["text"]
        for item in result["output"]
        if item["type"] == "message"
        for part in item["content"]
        if part["type"] == "output_text"
    )
    return _reply(text, schema)
