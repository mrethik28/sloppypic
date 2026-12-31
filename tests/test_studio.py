from types import SimpleNamespace

from sloppypic import llm, pipeline, poster, studio

TEAM = ["reducer", "storyteller", "typographer"]


def fake_studio(monkeypatch, broken=""):
    """Runs the real pipeline with canned model replies."""

    def ask(prompt, model, system="", images=(), schema=None, web=False, stop=None):
        if schema is pipeline.RESEARCH:
            data = {
                "cliches": ["Gold saxophone", "Smoke", "Fedora", "Fourth"],
                "personas": [{"name": name, "reason": f"{name} fits."} for name in TEAM],
            }
        elif schema is pipeline.PROBLEMS:
            data = {"problems": []}
        elif schema is pipeline.REVIEW:
            data = {"approve": True, "better": "latest", "fixes": []}
        elif schema:
            style = schema["properties"]["styles"]["items"]["enum"][0]
            data = {
                **{key: "x" for key in pipeline.BRIEF["properties"]},
                "styles": [style],
                "considered": ["A sax: too common.", "A bell: chosen."],
                "title": "The Bell",
                "idea": "A bell calls the street.",
                "color": ["#FFCC00: the bell", "no hex here"],
                "text": ["Jazz"],
                "on_purpose": [],
                "leave_out": [],
            }
            if "redraw" in schema["properties"]:
                data.update(redraw="start over" in prompt, considered=["Cat added"], title="Cat")
        else:
            if broken and broken in system:
                raise llm.ModelError("secret provider detail")
            data = None
        return llm.Reply("<!doctype html><html></html>", data, 0.0)

    def render(path, text):
        for suffix in (".png", ".pdf"):
            path.with_suffix(suffix).write_bytes(b"x")
        return SimpleNamespace(png=path.with_suffix(".png"), issues=[])

    monkeypatch.setattr(llm, "ask", ask)
    monkeypatch.setattr(poster, "render", render)


def test_designers_explain_their_real_choices(monkeypatch, tmp_path):
    fake_studio(monkeypatch)
    pipeline.make("Jazz", tmp_path)
    result = studio.report(tmp_path)

    assert [member["id"] for member in result["team"]] == TEAM
    assert {member["stage"] for member in result["team"]} == {"done"}
    assert result["team"][0]["title"] == "The Bell"
    assert (tmp_path / "reducer" / f"v{result['team'][0]['draft']}.png").exists()

    said = [line for line in result["messages"] if line["who"] == "reducer"]
    assert said[0]["text"].endswith("?")
    dropped = next(line for line in said if line["text"].startswith("Ideas I dropped"))
    assert dropped["items"] == ["A sax: too common."]
    colors = next(line["colors"] for line in said if "colors" in line)
    assert colors == [{"hex": "#FFCC00", "job": "the bell"}]
    assert said[-1]["text"] == "My poster is ready."


def test_failed_designer_hides_provider_errors(monkeypatch, tmp_path):
    fake_studio(monkeypatch, broken=pipeline.card("styles", pipeline.STYLES[0])[1][:40])
    pipeline.make("Jazz", tmp_path)
    result = studio.report(tmp_path)
    assert [member["stage"] for member in result["team"]] == ["failed", "done", "done"]
    assert "secret" not in str(result)


def test_report_before_and_during_a_write(tmp_path):
    assert studio.report(tmp_path) == {"messages": [], "team": [], "paused": False}
    (tmp_path / pipeline.EVENTS).write_text(
        '{"kind": "researching", "persona": ""}\n{"kind": "rese'
    )
    assert len(studio.report(tmp_path)["messages"]) == len(pipeline.PERSONAS)
