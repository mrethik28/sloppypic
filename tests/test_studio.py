import json
from types import SimpleNamespace

from sloppypic import llm, pipeline, poster, studio

TEAM = ["reducer", "storyteller", "typographer"]


def fake_studio(monkeypatch, broken=""):
    """Runs the real pipeline with canned model replies."""

    def ask(prompt, model, system="", images=(), schema=None, web=False, stop=None, watch=None):
        if schema is pipeline.RESEARCH:
            data = {
                "cliches": ["Gold saxophone", "Smoke"],
                "personas": [{"name": name, "reason": f"{name} fits."} for name in TEAM],
            }
        elif schema is pipeline.PROBLEMS:
            data = {"problems": []}
        elif schema is pipeline.REVIEW:
            page = {"heading": "Done", "text": "I stop here."}
            data = {"approve": True, "better": "latest", "fixes": [], "page": page}
        elif schema is pipeline.TALK:
            wants = "Make it" in prompt.split("What the client says now")[1]
            note = "Make it blue" if wants else ""
            data = {"change": wants, "note": note, "redraw": False, "reply": "Hello."}
        elif schema in (pipeline.EDITS, pipeline.WISH):
            # Corrections add a letter. A look at a wish finds nothing to repair.
            edits = [{"find": "</html>", "replace": "x</html>", "every": False}]
            data = {"edits": [] if "Look only for damage" in prompt else edits}
            if schema is pipeline.WISH:
                page = {"heading": "Your wish", "text": "Done."}
                data |= {"page": page, "text": ["Jazz", "8 pm"], "color": ["#FFFF00: wall"]}
        elif schema:
            style = schema["properties"]["styles"]["items"]["enum"][0]
            data = {
                **{key: "x" for key in pipeline.BRIEF["properties"]},
                "styles": [style],
                "considered": ["A sax: too common.", "A bell: chosen."],
                "notebook": [{"heading": f"Page {n}", "text": "A {#FFCC00} bell."} for n in "123"],
                "title": "The Bell",
                "idea": "A bell calls the street.",
                "color": ["#FFCC00: the bell", "no hex here"],
                "text": ["Jazz"],
                "on_purpose": [],
                "leave_out": [],
            }
            if "redraw" in schema["properties"]:
                data.update(redraw="start over" in prompt, title="Cat")
                data["notebook"] = [{"heading": "You asked", "text": "A cat, then."}]
        else:
            if broken and broken in system:
                raise llm.ModelError("secret provider detail")
            data = None
        return llm.Reply("<!doctype html><html></html>", data, 0.0)

    def render(path, text):
        for suffix in (".png", ".pdf"):
            path.with_suffix(suffix).write_bytes(b"x")
        return SimpleNamespace(png=path.with_suffix(".png"), issues=[], pictures=[])

    monkeypatch.setattr(llm, "ask", ask)
    monkeypatch.setattr(poster, "render", render)


def test_each_designer_keeps_a_notebook(monkeypatch, tmp_path):
    fake_studio(monkeypatch)
    pipeline.make("Jazz", tmp_path)
    result = studio.report(tmp_path)

    assert [member["id"] for member in result["team"]] == TEAM
    for member in result["team"]:
        assert member["stage"] == "done"
        assert [page["heading"] for page in member["pages"]] == [
            "Page 1",
            "Page 2",
            "Page 3",
            "Done",
        ]
        # The drafts nobody judged were replaced, so the client sees one.
        assert [page["draft"] for page in member["pages"]] == [None, None, None, 0]
        (draft,) = member["drafts"]
        assert draft["from"] == 0
        assert (member["final"], member["chosen"]) == (0, False)
        assert (tmp_path / member["id"] / f"v{draft['version']}.png").exists()
    assert result["team"][0]["colors"] == ["#FFCC00"]
    assert "Gold saxophone" not in str(result)  # the research stays private


def test_one_wish_gives_one_new_draft(tmp_path):
    def step(kind, **data):
        pipeline.record(tmp_path, kind, "reducer", **data)
        return studio.report(tmp_path)["team"][0]

    pipeline.record(tmp_path, "researched", personas=["reducer"])
    step("drafted", version=1)
    step("reviewed")
    step("drafted", version=2)  # a correction the client did not ask for stays visible
    step("reviewed")
    step("finished", version=2)
    step("drafted", version=3, base=1)
    step("reviewed")
    member = step("drafted", version=4)
    assert member["drafts"][2:] == [{"version": 4, "from": 1}]
    member = step("finished", version=3)
    assert member["drafts"][2:] == [{"version": 3, "from": 1}]
    assert member["final"] == 2


def test_runs_from_before_the_notebooks_still_open(tmp_path):
    events = [
        {"kind": "researched", "personas": [{"name": "reducer", "reason": "x"}], "cliches": []},
        {
            "kind": "briefed",
            "persona": "reducer",
            "title": "Sign",
            "idea": "A sign.",
            "color": [],
            "styles": ["flat"],
        },
        {"kind": "drafted", "persona": "reducer", "version": 1},
        {"kind": "reviewed", "persona": "reducer", "approve": True, "fixes": []},
        {"kind": "finished", "persona": "reducer"},
    ]
    (tmp_path / pipeline.EVENTS).write_text("".join(json.dumps(e) + "\n" for e in events))
    (member,) = studio.report(tmp_path)["team"]
    assert member["pages"] == [{"heading": "Sign", "text": "A sign.", "draft": None}]
    assert member["drafts"] == [{"version": 1, "from": 0}]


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

    idea = now(
        "idea",
        ("text", '{"considered": ["Private"], "notebook": [{"heading": "One si'),
        ("text", 'gn", "text": "Red {#D42'),
    )
    assert idea["pages"] == [{"heading": "One sign", "text": "Red "}]
    assert "Private" not in str(idea)
    found = now("research", ("search", "slang"), ("text", '{"language": ["Cats"'))
    assert set(found) == {"step", "since"}
    assert now("draw", ("text", "```html\n<!doctype html><style>"))["html"] == ""
    drawing = now("draw", ("text", "```html\n<!doctype html><body><svg><circle"))
    assert drawing["html"] == "<!doctype html><body><svg><circle"
    assert now("change", ("text", "x" * 50), size=200)["percent"] == 25
    again = now(
        "review",
        ("text", '{"page": {"heading": "Old'),
        ("restart", ""),
        ("text", '{"page": {"heading": "New'),
    )
    assert again["pages"] == [{"heading": "New", "text": ""}]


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
    empty = {
        "team": [],
        "paused": False,
        "ready": False,
        "questions": [],
        "details": "",
        "chat": [],
        "assets": [],
    }
    assert studio.report(tmp_path) == empty
    (tmp_path / pipeline.EVENTS).write_text(
        '{"kind": "researching", "persona": ""}\n{"kind": "rese'
    )
    assert studio.report(tmp_path) == empty | {"ready": True}


def test_only_audience_and_facts_are_shown_as_details(tmp_path):
    questions = [
        {"question": "Who is it for?", "topic": "audience"},
        {"question": "When?", "topic": "fact"},
        {"question": "What mood?", "topic": "direction"},
        {"question": "How should the photo be used?", "topic": "picture"},
    ]
    pipeline.record(tmp_path, "asked", "host", questions=questions, audience="Neighbours")
    pipeline.record(
        tmp_path,
        "answered",
        "host",
        answers=[
            {"question": "Who is it for?", "answer": "Neighbours"},
            {"question": "When?", "answer": "Saturday"},
            {"question": "What mood?", "answer": "Warm"},
            {"question": "How should the photo be used?", "answer": "In the poster"},
        ],
    )
    assert studio.report(tmp_path)["details"] == "Neighbours, Saturday"
