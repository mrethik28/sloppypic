import json
import threading
from contextlib import contextmanager

import httpx
import pytest

from sloppypic import llm, llm_api

SCHEMA = {
    "type": "object",
    "properties": {"answer": {"type": "string"}},
    "required": ["answer"],
    "additionalProperties": False,
}
CLAUDE = "claude-opus-5-6"


@pytest.fixture
def provider(monkeypatch):
    """Streams one provider result and records the request."""
    monkeypatch.setenv("SLOPPYPIC_API_KEY", "user-key")
    sent = {}

    def replay(events, status=200):
        @contextmanager
        def stream(method, url, **kwargs):
            sent.update(url=url, **kwargs)
            lines = "".join(f"event: x\ndata: {json.dumps(event)}\n\n" for event in events)
            yield httpx.Response(status, text=lines)

        monkeypatch.setattr(llm_api.httpx, "stream", stream)
        return sent

    return replay


def claude_says(text, stop_reason="end_turn"):
    middle = len(text) // 2
    return [
        {"type": "message_start"},
        {"type": "content_block_start", "content_block": {"type": "text"}},
        *(
            {"type": "content_block_delta", "delta": {"type": "text_delta", "text": part}}
            for part in (text[:middle], text[middle:])
        ),
        {"type": "content_block_stop"},
        {"type": "message_delta", "delta": {"stop_reason": stop_reason}},
    ]


def openai_says(text, ending="completed"):
    return [
        {"type": "response.output_text.delta", "delta": text},
        {"type": f"response.{ending}", "response": {}},
    ]


@pytest.mark.parametrize(
    "text",
    [
        '{"answer":"OK"}',
        '```json\n{"answer":"OK"}\n```\n',
        'I searched the web first.\n\n{"answer":"OK"}',
    ],
)
def test_anthropic_structured_reply(provider, text):
    sent = provider(claude_says(text))
    reply = llm_api.ask_api("Research", CLAUDE, "", (), SCHEMA, True)
    assert reply.data == {"answer": "OK"}
    assert sent["url"] == "https://api.anthropic.com/v1/messages"
    assert sent["headers"]["x-api-key"] == "user-key"
    assert sent["json"]["model"] == CLAUDE


@pytest.mark.parametrize(
    ("suffix", "media_type"),
    [(".png", "image/png"), (".jpg", "image/jpeg"), (".webp", "image/webp")],
)
def test_reference_images_keep_their_type(provider, tmp_path, suffix, media_type):
    image = tmp_path / f"reference{suffix}"
    image.write_bytes(b"image bytes")
    sent = provider(claude_says("A poster"))
    llm_api.ask_api("Describe", CLAUDE, "", (image,), None, False)
    assert sent["json"]["messages"][0]["content"][0]["source"]["media_type"] == media_type


def test_openai_structured_reply(provider):
    sent = provider(openai_says('{"answer":"OK"}'))
    reply = llm_api.ask_api("Describe", "openai/gpt-5.2", "", (), SCHEMA, False)
    assert reply.data == {"answer": "OK"}
    assert sent["url"] == "https://api.openai.com/v1/responses"
    assert sent["json"]["model"] == "gpt-5.2"


@pytest.mark.parametrize(
    ("model", "result"),
    [
        (CLAUDE, claude_says("<html>half a poster", "max_tokens")),
        (CLAUDE, claude_says("")),
        ("openai/gpt-5.2", openai_says("<html>half", "incomplete")),
    ],
)
def test_incomplete_replies_are_errors(provider, model, result):
    provider(result)
    with pytest.raises(llm_api.ModelError):
        llm_api.ask_api("Draw", model, "", (), None, False)


def test_invalid_json_and_rejected_key_are_errors(provider):
    provider(claude_says("not json"))
    with pytest.raises(llm_api.ModelError, match="structured output"):
        llm_api.ask_api("Describe", CLAUDE, "", (), SCHEMA, False)
    provider([{"error": "invalid key"}], status=401)
    with pytest.raises(llm_api.ModelError, match="401"):
        llm_api.ask_api("Describe", CLAUDE, "", (), None, False)


def test_network_failure_can_be_retried(monkeypatch):
    monkeypatch.setenv("SLOPPYPIC_API_KEY", "user-key")

    def stream(*args, **kwargs):
        raise httpx.ConnectTimeout("slow")

    monkeypatch.setattr(llm_api.httpx, "stream", stream)
    with pytest.raises(llm_api.ModelError, match="ConnectTimeout"):
        llm_api.ask_api("Describe", CLAUDE, "", (), None, False)


def test_a_stopped_request_hangs_up(monkeypatch):
    monkeypatch.setenv("SLOPPYPIC_API_KEY", "user-key")
    more, closed = threading.Event(), threading.Event()

    class Slow:
        is_error = False

        def iter_lines(self):
            yield 'data: {"type": "ping"}'
            more.wait(5)
            yield 'data: {"type": "ping"}'
            raise AssertionError("still reading after the stop")

    @contextmanager
    def stream(*args, **kwargs):
        try:
            yield Slow()
        finally:
            closed.set()

    monkeypatch.setattr(llm_api.httpx, "stream", stream)
    with pytest.raises(llm.Stopped):
        llm_api.ask_api("Draw", CLAUDE, "", (), None, False, lambda: True)
    more.set()
    assert closed.wait(2)


def test_text_and_searches_can_be_watched(provider):
    seen = []

    def watch(kind, text):
        seen.append((kind, text))

    query = {"type": "input_json_delta", "partial_json": '{"query": "jazz slang"}'}
    search = [
        {"type": "content_block_start", "content_block": {"type": "server_tool_use"}},
        {"type": "content_block_delta", "delta": query},
        {"type": "content_block_stop"},
    ]
    provider(search + claude_says("Hello you"))
    llm_api.ask_api("Hi", CLAUDE, "", (), None, True, watch=watch)
    assert seen == [("search", "jazz slang"), ("text", "Hell"), ("text", "o you")]

    seen.clear()
    item = {"type": "web_search_call", "action": {"query": "jazz"}}
    provider([{"type": "response.output_item.done", "item": item}, *openai_says("Hello")])
    llm_api.ask_api("Hi", "openai/gpt-5.2", "", (), None, True, watch=watch)
    assert seen == [("search", "jazz"), ("text", "Hello")]


def test_an_error_in_the_stream_is_reported(provider):
    provider([*claude_says("Hel")[:3], {"type": "error", "error": {"type": "overloaded_error"}}])
    with pytest.raises(llm_api.ModelError, match="overloaded"):
        llm_api.ask_api("Hi", CLAUDE, "", (), None, False)


def test_key_is_never_sent_for_an_unknown_model(provider):
    sent = provider([])
    with pytest.raises(llm_api.ModelError, match="No direct API"):
        llm_api.ask_api("Describe", "opencode-go/kimi-k3.1-pro", "", (), None, False)
    assert not sent
