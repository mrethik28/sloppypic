import threading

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
    """Replays one provider result and records the request."""
    monkeypatch.setenv("SLOPPYPIC_API_KEY", "user-key")
    sent = {}

    def replay(result, status=200):
        def post(url, **kwargs):
            sent.update(url=url, **kwargs)
            return httpx.Response(status, json=result)

        monkeypatch.setattr(llm_api.httpx, "post", post)
        return sent

    return replay


def claude_says(text, stop_reason="end_turn"):
    return {"content": [{"type": "text", "text": text}], "stop_reason": stop_reason}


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
    message = {"type": "message", "content": [{"type": "output_text", "text": '{"answer":"OK"}'}]}
    sent = provider({"status": "completed", "output": [{"type": "reasoning"}, message]})
    reply = llm_api.ask_api("Describe", "openai/gpt-5.2", "", (), SCHEMA, False)
    assert reply.data == {"answer": "OK"}
    assert sent["url"] == "https://api.openai.com/v1/responses"
    assert sent["json"]["model"] == "gpt-5.2"


@pytest.mark.parametrize(
    ("model", "result"),
    [
        (CLAUDE, claude_says("<html>half a poster", "max_tokens")),
        (CLAUDE, claude_says("")),
        ("openai/gpt-5.2", {"status": "incomplete", "output": []}),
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
    provider({"error": "invalid key"}, status=401)
    with pytest.raises(llm_api.ModelError, match="401"):
        llm_api.ask_api("Describe", CLAUDE, "", (), None, False)


def test_network_failure_can_be_retried(monkeypatch):
    monkeypatch.setenv("SLOPPYPIC_API_KEY", "user-key")

    def post(url, **kwargs):
        raise httpx.ConnectTimeout("slow")

    monkeypatch.setattr(llm_api.httpx, "post", post)
    with pytest.raises(llm_api.ModelError, match="ConnectTimeout"):
        llm_api.ask_api("Describe", CLAUDE, "", (), None, False)


def test_a_slow_request_can_be_stopped(monkeypatch):
    monkeypatch.setenv("SLOPPYPIC_API_KEY", "user-key")
    answer = threading.Event()
    monkeypatch.setattr(llm_api.httpx, "post", lambda *args, **kwargs: answer.wait(5))
    with pytest.raises(llm.Stopped):
        llm_api.ask_api("Draw", CLAUDE, "", (), None, False, lambda: True)
    answer.set()


def test_key_is_never_sent_for_an_unknown_model(provider):
    sent = provider({})
    with pytest.raises(llm_api.ModelError, match="No direct API"):
        llm_api.ask_api("Describe", "opencode-go/kimi-k3.1-pro", "", (), None, False)
    assert not sent
