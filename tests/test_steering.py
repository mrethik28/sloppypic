"""The client stops a designer in the middle of a model call, at each stage of the work."""

import json

import pytest
from test_studio import TEAM, fake_studio

from sloppypic import llm, pipeline, studio

NOTE = "Use a cat instead"


def say(persona, text=NOTE):
    return {"id": f"{persona}-{text}", "personas": [persona], "action": "say", "text": text}


def do(persona, action):
    return {"id": action, "personas": [persona], "action": action, "text": ""}


@pytest.fixture
def studio_run(monkeypatch, tmp_path):
    """Makes the posters, and writes steering lines during the first call that matches."""

    def run(when, *lines, stopped=True):
        fake_studio(monkeypatch)
        answer, prompts, used = llm.ask, [], []

        def ask(prompt, model, stop=None, **options):
            prompts.append(prompt)
            if not used and when(prompt, options):
                used.append(True)
                assert not stop()
                with (tmp_path / pipeline.STEERING).open("a") as file:
                    file.write("".join(json.dumps(line) + "\n" for line in lines))
                assert stop()
                if stopped:
                    raise llm.Stopped
            return answer(prompt, model, **options)

        monkeypatch.setattr(llm, "ask", ask)
        results = pipeline.make("Jazz", tmp_path)
        assert used
        assert not any("error" in result for result in results)
        report = studio.report(tmp_path)
        assert {member["stage"] for member in report["team"]} == {"done"}
        assert not any(member["paused"] for member in report["team"])
        return prompts, report, tmp_path

    return run


def character(name):
    return pipeline.card("personas", name)[1][:60]


def is_brief(name):
    return lambda prompt, options: prompt.startswith(character(name)) and "taken by" in prompt


def is_polish_of_reducer(prompt, options):
    # The reducer thinks first, so it has the first style.
    style = pipeline.card("styles", pipeline.STYLES[0])[1]
    return "Problems found by automatic" in prompt and style in options.get("system", "")


def revisions(prompts):
    return [prompt for prompt in prompts if "What the client just said" in prompt]


def test_note_during_research_reaches_everyone_once(studio_run):
    prompts, _report, _ = studio_run(
        lambda prompt, options: options.get("schema") is pipeline.RESEARCH, say("team")
    )
    research = [prompt for prompt in prompts if "maximalist: suits" in prompt]
    assert [NOTE in prompt for prompt in research] == [False, True]
    briefs = [prompt for prompt in prompts if "taken by" in prompt]
    assert len(briefs) == 3
    assert all(NOTE in prompt for prompt in briefs)
    assert not revisions(prompts)


def test_note_while_thinking_changes_only_that_designer(studio_run):
    prompts, _, _ = studio_run(
        is_brief("storyteller"), do("storyteller", "pause"), say("storyteller")
    )
    briefs = [prompt for prompt in prompts if "taken by" in prompt]
    assert [NOTE in prompt for prompt in briefs] == [False, False, True, False]
    assert briefs[2].startswith(character("storyteller"))
    assert not revisions(prompts)


def test_note_while_drawing_revises_the_brief_and_adapts_the_draft(studio_run):
    prompts, report, out = studio_run(is_polish_of_reducer, say("reducer"))
    assert len(revisions(prompts)) == 1
    adapted = [p for p in prompts if "The art director wants changes" in p and NOTE in p]
    assert len(adapted) == 1
    assert "<!doctype html>" in adapted[0]
    reviews = [p for p in prompts if "Judge" in p and NOTE in p]
    assert len(reviews) == 1
    assert reviews[0].startswith(character("reducer"))
    titles = {name: json.loads((out / name / "brief.json").read_text())["title"] for name in TEAM}
    assert titles == {"reducer": "Cat", "storyteller": "The Bell", "typographer": "The Bell"}
    assert json.loads((out / "reducer" / "result.json").read_text())["title"] == "Cat"
    reducer = next(member for member in report["team"] if member["id"] == "reducer")
    assert "You asked" in [page["heading"] for page in reducer["pages"]]
    assert [draft["from"] for draft in reducer["drafts"]] == [0, 1]  # the old draft stays


def test_a_new_idea_is_drawn_from_nothing(studio_run):
    prompts, _, _ = studio_run(is_polish_of_reducer, say("reducer", "start over"))
    assert len(revisions(prompts)) == 1
    assert not any("The art director wants changes" in prompt for prompt in prompts)
    assert len([prompt for prompt in prompts if prompt.startswith("# Brief")]) == 4


def test_note_to_everyone_while_drawing(studio_run):
    prompts, _report, _ = studio_run(is_polish_of_reducer, say("team"))
    # Anyone still thinking takes it into the brief. Anyone drawing revises.
    reached = [
        name for name in TEAM if any(NOTE in p and p.startswith(character(name)) for p in prompts)
    ]
    assert reached == TEAM


def test_note_sent_during_the_last_review_is_not_lost(studio_run):
    def last_review(prompt, options):
        return "Judge" in prompt and prompt.startswith(character("typographer"))

    prompts, _, out = studio_run(last_review, say("typographer"), stopped=False)
    assert len(revisions(prompts)) == 1
    assert json.loads((out / "typographer" / "brief.json").read_text())["title"] == "Cat"


def test_carrying_on_repeats_the_step_without_changes(studio_run):
    lines = do("reducer", "pause"), do("reducer", "resume")
    prompts, _, _ = studio_run(is_polish_of_reducer, *lines)
    assert not revisions(prompts)


def test_a_forgotten_pause_ends_by_itself(studio_run, monkeypatch):
    monkeypatch.setattr(pipeline, "PAUSE_LIMIT", 0.5)
    prompts, _report, _ = studio_run(is_polish_of_reducer, do("reducer", "pause"))
    assert not revisions(prompts)


def test_note_to_two_designers_leaves_the_third_alone(studio_run):
    line = {**say("reducer"), "personas": ["reducer", "storyteller"]}
    prompts, _report, _ = studio_run(is_polish_of_reducer, line)
    reached = [n for n in TEAM if any(NOTE in p and p.startswith(character(n)) for p in prompts)]
    assert reached == ["reducer", "storyteller"]


def test_a_note_starts_from_the_draft_the_client_looked_at(studio_run):
    _, _report, out = studio_run(is_polish_of_reducer, {**say("reducer"), "version": 1})
    events = pipeline.json_lines(out / pipeline.EVENTS)
    assert [event["base"] for event in events if "base" in event] == [1]


# After the posters are finished


@pytest.fixture
def finished(monkeypatch, tmp_path):
    fake_studio(monkeypatch)
    answer, prompts = llm.ask, []

    def ask(prompt, model, **options):
        prompts.append(prompt)
        reply = answer(prompt, model, **options)
        if not options.get("schema"):  # tell the drafts apart
            reply.text = f"<!doctype html><html>{len(prompts)}</html>"
        return reply

    monkeypatch.setattr(llm, "ask", ask)
    pipeline.make("Jazz", tmp_path, audience="Neighbours")
    prompts.clear()
    return prompts, tmp_path


def wish(out, *personas, text=NOTE, **data):
    line = {"id": text, "personas": list(personas), "action": "change", "text": text, **data}
    with (out / pipeline.STEERING).open("a") as file:
        file.write(json.dumps(line) + "\n")
    return pipeline.change(out, text)


def state(out, name="reducer"):
    return next(member for member in studio.report(out)["team"] if member["id"] == name)


def result_of(out, name="reducer"):
    return json.loads((out / name / "result.json").read_text())


def test_a_change_makes_a_new_draft_from_the_one_in_view(finished):
    prompts, out = finished
    first = state(out)["drafts"][0]["version"]
    others = (out / "storyteller" / "result.json").read_bytes()
    assert wish(out, "reducer")
    assert wish(out, "reducer", text="Now a dog", version=first, final=result_of(out)["versions"])
    drafts = state(out)["drafts"]
    assert [draft["from"] for draft in drafts] == [0, 1, 1]
    assert state(out)["final"] == 2
    final = (out / "reducer" / f"v{drafts[-1]['version']}.html").read_text()
    assert (out / "reducer" / "poster.html").read_text() == final
    assert (out / "storyteller" / "result.json").read_bytes() == others
    # Earlier wishes and the audience still count.
    review = [prompt for prompt in prompts if "Judge" in prompt][-1]
    assert NOTE in review and "Now a dog" in review and "Neighbours" in review


def test_changing_several_posters_leaves_the_rest_alone(finished):
    _, out = finished
    assert wish(out, "reducer", "typographer")
    assert [len(state(out, name)["drafts"]) for name in TEAM] == [2, 1, 2]


def test_edits_by_hand_become_a_draft_and_the_base_of_a_change(finished):
    prompts, out = finished
    (out / "reducer" / "poster.html").write_text("<html>edited by hand</html>")
    assert wish(out, "reducer")
    fix = next(prompt for prompt in prompts if "The art director wants changes" in prompt)
    assert "edited by hand" in fix
    assert [draft["from"] for draft in state(out)["drafts"]] == [0, 0, 2]


def test_choosing_an_older_draft_keeps_edits(finished):
    _, out = finished
    folder = out / "reducer"
    first = state(out)["drafts"][0]["version"]
    original = (folder / f"v{first}.html").read_text()
    (folder / "poster.html").write_text("<html>edited by hand</html>")
    pipeline.choose(folder, first)
    member = state(out)
    assert (member["final"], member["chosen"]) == (0, True)
    assert (folder / "poster.html").read_text() == original
    kept = member["drafts"][1]["version"]
    assert (folder / f"v{kept}.html").read_text() == "<html>edited by hand</html>"


def test_a_failed_change_leaves_the_poster_as_it_was(finished, monkeypatch):
    _, out = finished
    folder = out / "reducer"
    before = {name: (folder / name).read_bytes() for name in ("poster.html", "brief.json")}

    def broken(*args, **options):
        raise llm.ModelError("secret provider detail")

    monkeypatch.setattr(llm, "ask", broken)
    assert not wish(out, "reducer")
    assert before == {name: (folder / name).read_bytes() for name in before}
    member = state(out)
    assert (member["stage"], member["final"]) == ("done", 0)
    (line,) = studio.report(out)["chat"]
    assert line["to"] == "reducer"
    assert "secret" not in str(line)


def test_a_reply_knows_the_poster_and_the_conversation(finished):
    prompts, out = finished
    pipeline.chat(out, "you", "Hello Bo", to="reducer")
    pipeline.chat(out, "you", "Not for Bo", to="storyteller")
    asked = pipeline.chat(out, "you", "Why a bell?", to="reducer")
    pipeline.converse(out, asked)
    (prompt,) = prompts
    assert "A bell calls the street." in prompt
    assert "Client: Hello Bo" in prompt
    assert "Not for Bo" not in prompt
    line = pipeline.json_lines(out / pipeline.CHAT)[-1]
    assert (line["who"], line["to"], line["re"], line["change"]) == (
        "reducer",
        "reducer",
        asked,
        False,
    )


def test_corrected_details_reach_the_next_step(finished):
    prompts, out = finished
    (out / pipeline.DETAILS).write_text("Students, 9 pm\n")
    assert studio.report(out)["details"] == "Students, 9 pm"
    wish(out, "reducer")
    assert "Students, 9 pm" in prompts[0]
