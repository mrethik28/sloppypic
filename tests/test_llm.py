import json
import subprocess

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

    def run(command, **kwargs):
        assert command[0] == "omp"
        assert command[1] == "-p"
        assert command[2].startswith("@")
        assert kwargs["stdin"] == subprocess.DEVNULL
        assert "--output-schema" in command
        return subprocess.CompletedProcess(command, 0, stdout="\n".join(map(json.dumps, events)))

    monkeypatch.setattr(llm.subprocess, "run", run)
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


def test_omp_reports_process_failure(monkeypatch):
    monkeypatch.setattr(
        llm.subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(args, 1, stdout="", stderr="bad model"),
    )
    try:
        llm.ask_omp("Hello", "kimi", "Be exact", (), None, False)
    except llm.ModelError as error:
        assert "bad model" in str(error)
    else:
        raise AssertionError("A failed OMP process must not look like an empty reply")
