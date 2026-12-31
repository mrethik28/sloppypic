import json
import os
import subprocess
import time

import pytest

from sloppypic import llm


def test_omp_reads_text_structured_data_and_cost(monkeypatch, tmp_path):
    events = [
        {
            "type": "tool_execution_end",
            "toolName": "yield",
            "result": {"details": {"data": {"title": "Night music"}}},
        },
        {
            "type": "message_end",
            "message": {
                "role": "assistant",
                "content": [{"type": "text", "text": "Finished."}],
                "usage": {"cost": {"total": 0.025}},
            },
        },
    ]

    def execute(command, stop, cwd, env, text=None, on_line=None):
        assert command[0] == "omp"
        assert command[1] == "-p"
        assert command[2].startswith("@")
        assert text is None
        assert "--output-schema" in command
        return subprocess.CompletedProcess(command, 0, stdout="\n".join(map(json.dumps, events)))

    monkeypatch.setattr(llm, "_execute", execute)
    image = tmp_path / "poster.png"
    image.write_bytes(b"not decoded by this test")
    reply = llm.ask_omp("Describe it", "kimi", "Be exact", (image,), {"type": "object"}, False)
    assert reply.text == "Finished."
    assert reply.data == {"title": "Night music"}
    assert reply.cost == 0.025


def test_provider_keys_use_environment_not_arguments(monkeypatch):
    monkeypatch.setenv("SLOPPYPIC_API_KEY", "secret-test-key")
    for model, variable in (
        ("openai/gpt-5.2", "OPENAI_API_KEY"),
        ("opencode-go/kimi-k3.1-pro", "OPENCODE_API_KEY"),
        ("claude-opus-5-6", "ANTHROPIC_API_KEY"),
    ):
        env = llm.process_environment(model)
        assert env[variable] == "secret-test-key"
        assert "--api-key" not in env


def test_stop_ends_the_process_and_its_children(tmp_path):
    asked = []

    def stop():
        asked.append(1)
        return (tmp_path / "started").exists()

    script = "sh -c 'touch started; sleep 3; touch survived' & wait"
    with pytest.raises(llm.Stopped):
        llm._execute(["sh", "-c", script], stop, str(tmp_path), dict(os.environ))
    time.sleep(3)
    assert asked
    assert not (tmp_path / "survived").exists()


def test_execute_passes_input_and_waits_for_slow_replies(tmp_path):
    script = "read line; sleep 1; echo got $line"
    done = llm._execute(
        ["sh", "-c", script], lambda: False, str(tmp_path), dict(os.environ), "hello\n"
    )
    assert (done.returncode, done.stdout) == (0, "got hello\n")


def test_large_input_and_output_do_not_block(tmp_path):
    lines = []
    text = "x" * 3_000_000 + "\n"
    done = llm._execute(["cat"], None, str(tmp_path), dict(os.environ), text, lines.append)
    assert done.stdout == text
    assert lines == [text]


def test_claude_stream_is_watched():
    def event(kind, **data):
        return json.dumps({"type": "stream_event", "event": {"type": kind, **data}})

    def tool(name):
        return event("content_block_start", content_block={"type": "tool_use", "name": name})

    def part(text):
        delta = {"type": "input_json_delta", "partial_json": text}
        return event("content_block_delta", delta=delta)

    use = {"type": "tool_use", "name": "WebSearch", "input": {"query": "slang"}}
    lines = [
        "a warning, not JSON",
        tool("WebSearch"),
        part('{"query"'),
        json.dumps({"type": "assistant", "message": {"content": [use]}}),
        tool("StructuredOutput"),
        part('{"title":'),
        part('"Jazz"}'),
    ]
    seen = []
    on_line = llm._claude_lines(lambda kind, text: seen.append((kind, text)), structured=True)
    for line in lines:
        on_line(line)
    assert seen == [
        ("search", "slang"),
        ("restart", ""),
        ("text", '{"title":'),
        ("text", '"Jazz"}'),
    ]


def test_omp_stream_is_watched():
    def update(kind, delta=""):
        event = {"type": kind, "delta": delta}
        return json.dumps({"type": "message_update", "assistantMessageEvent": event})

    search = {"type": "tool_execution_start", "toolName": "web_search", "args": {"query": "slang"}}
    lines = [
        update("thinking_delta", "private"),
        update("toolcall_start"),
        update("toolcall_delta", '{"query":"slang"}'),
        json.dumps(search),
        update("toolcall_start"),
        update("toolcall_delta", '{"da'),
        update("toolcall_delta", 'ta": {"title":'),
        update("toolcall_delta", '"Jazz"}}'),
    ]
    seen = []
    on_line = llm._omp_lines(lambda kind, text: seen.append((kind, text)), structured=True)
    for line in lines:
        on_line(line)
    assert seen[:2] == [("search", "slang"), ("restart", "")]
    assert "".join(text for kind, text in seen if kind == "text") == '{"title":"Jazz"}}'

    seen.clear()
    llm._omp_lines(lambda kind, text: seen.append((kind, text)), False)(update("text_delta", "Hi"))
    assert seen == [("text", "Hi")]


def test_omp_reports_process_failure(monkeypatch):
    monkeypatch.setattr(
        llm,
        "_execute",
        lambda *args, **kwargs: subprocess.CompletedProcess(args, 1, "", "bad model"),
    )
    try:
        llm.ask_omp("Hello", "kimi", "Be exact", (), None, False)
    except llm.ModelError as error:
        assert "bad model" in str(error)
    else:
        raise AssertionError("A failed OMP process must not look like an empty reply")
