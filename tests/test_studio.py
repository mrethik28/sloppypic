import json
from types import SimpleNamespace

from sloppypic import llm, pipeline, poster, studio

TEAM = ["reducer", "storyteller", "typographer"]


def fake_studio(monkeypatch, broken=""):
    """Runs the real pipeline with canned model replies."""

    def ask(prompt, model, system="", images=(), schema=None, web=False, stop=None, watch=None):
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


def test_partial_json_reads_what_is_written_so_far():
    whole = {"items": ['a "quoted" one', "b\\c", "é"], "title": "T, {x}"}
    text = json.dumps(whole)
    last = {}
    for end in range(len(text) + 1):
        now = studio.partial_json(text[:end])
        assert set(last) <= set(now), text[:end]
        for item, real in zip(now.get("items", []), whole["items"], strict=False):
            assert real.startswith(item)
        last = now
    assert last == whole
    assert studio.partial_json("") == studio.partial_json("not json") == {}
    assert studio.partial_json('Here it is: {"title": "Ja') == {"title": "Ja"}


def test_live_output_is_readable_while_it_is_written(tmp_path):
    path = tmp_path / pipeline.LIVE / "reducer.json"
    path.parent.mkdir()

    def now(step, *parts, size=0):
        live = pipeline.Live(path, step, size)
        live.EVERY = 0
        for kind, text in parts:
            live.watch(kind, text)
        return studio.live(tmp_path)["reducer"]

    idea = now("idea", ("text", '{"considered": ["A sax: too com'), ("text", 'mon"], "title": "Be'))
    assert (idea["items"], idea["title"]) == (["A sax: too common"], "Be")
    found = now(
        "research", ("search", "slang"), ("text", '{"language": ["Cats: people. https://x.y')
    )
    assert (found["searches"], found["items"]) == (["slang"], ["Cats: people."])
    assert now("draw", ("text", "```html\n<!doctype html><style>"))["html"] == ""
    drawing = now("draw", ("text", "```html\n<!doctype html><body><svg><circle"))
    assert not drawing["planning"]
    assert now("draw")["planning"]
    assert drawing["html"] == "<!doctype html><body><svg><circle"
    assert now("change", ("text", "x" * 50), size=200)["percent"] == 25
    again = now("review", ("text", '{"fixes": ["Old'), ("restart", ""), ("text", '{"fixes": ["New'))
    assert again["items"] == ["New"]


def test_feed_sends_only_changes():
    feed = studio.Feed()
    drawing = {"a": {"step": "draw", "html": "<body>1"}}
    assert feed.changes(drawing) == drawing
    assert feed.changes(drawing) == {}
    assert feed.changes({"a": {"step": "draw", "html": "<body>12"}}) == {}  # too soon
    assert feed.changes({}) == {"a": None}
    assert feed.changes({}) == {}


def test_audience_guides_every_step_but_is_not_a_fact_to_print(monkeypatch, tmp_path):
    fake_studio(monkeypatch)
    answer, prompts = llm.ask, []

    def ask(prompt, model, **options):
        prompts.append(prompt)
        return answer(prompt, model, **options)

    monkeypatch.setattr(llm, "ask", ask)
    pipeline.make("Jazz", tmp_path, audience="Older neighbours")
    told = [prompt for prompt in prompts if "Older neighbours" in prompt]
    assert len(told) == 1 + 3 * 3  # research, then a brief, a fact check and a review each
    assert all("not text for the poster" in prompt for prompt in told)
    assert not list((tmp_path / pipeline.LIVE).glob("*.json"))


def test_report_before_and_during_a_write(tmp_path):
    assert studio.report(tmp_path) == {
        "messages": [],
        "team": [],
        "paused": False,
        "questions": [],
    }
    (tmp_path / pipeline.EVENTS).write_text(
        '{"kind": "researching", "persona": ""}\n{"kind": "rese'
    )
    assert len(studio.report(tmp_path)["messages"]) == len(pipeline.PERSONAS)
