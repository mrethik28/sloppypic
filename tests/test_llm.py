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

    def execute(command, stop, cwd, env, text=None):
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


def test_omp_reports_process_failure(monkeypatch):
    monkeypatch.setattr(
        llm,
        "_execute",
        lambda *args: subprocess.CompletedProcess(args, 1, stdout="", stderr="bad model"),
    )
    try:
        llm.ask_omp("Hello", "kimi", "Be exact", (), None, False)
    except llm.ModelError as error:
        assert "bad model" in str(error)
    else:
        raise AssertionError("A failed OMP process must not look like an empty reply")
