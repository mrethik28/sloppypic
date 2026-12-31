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
    prompts, report, _ = studio_run(
        lambda prompt, options: options.get("schema") is pipeline.RESEARCH, say("team")
    )
    research = [prompt for prompt in prompts if "maximalist: suits" in prompt]
    assert [NOTE in prompt for prompt in research] == [False, True]
    briefs = [prompt for prompt in prompts if "taken by" in prompt]
    assert len(briefs) == 3
    assert all(NOTE in prompt for prompt in briefs)
    assert not revisions(prompts)
    assert [line["text"] for line in report["messages"] if line["who"] == "you"] == [NOTE]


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
    changed = next(x for x in report["messages"] if x["text"] == "What I changed for you:")
    assert changed["items"] == ["Cat added"]


def test_a_new_idea_is_drawn_from_nothing(studio_run):
    prompts, _, _ = studio_run(is_polish_of_reducer, say("reducer", "start over"))
    assert len(revisions(prompts)) == 1
    assert not any("The art director wants changes" in prompt for prompt in prompts)
    assert len([prompt for prompt in prompts if prompt.startswith("# Brief")]) == 4


def test_note_to_everyone_while_drawing(studio_run):
    prompts, report, _ = studio_run(is_polish_of_reducer, say("team"))
    # Anyone still thinking takes it into the brief. Anyone drawing revises.
    reached = [
        name for name in TEAM if any(NOTE in p and p.startswith(character(name)) for p in prompts)
    ]
    assert reached == TEAM
    assert len([line for line in report["messages"] if line["who"] == "you"]) == 1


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
    prompts, report, _ = studio_run(is_polish_of_reducer, do("reducer", "pause"))
    assert not revisions(prompts)
    said = [line["text"] for line in report["messages"] if line["who"] == "reducer"]
    stopped = said.index("I stopped. What should I do differently?")
    assert "I did not hear from you, so I carried on." in said[stopped:]


def test_note_to_two_designers_leaves_the_third_alone(studio_run):
    line = {**say("reducer"), "personas": ["reducer", "storyteller"]}
    prompts, report, _ = studio_run(is_polish_of_reducer, line)
    reached = [n for n in TEAM if any(NOTE in p and p.startswith(character(n)) for p in prompts)]
    assert reached == ["reducer", "storyteller"]
    (note,) = [line for line in report["messages"] if line["who"] == "you"]
    assert note["to"] == ["reducer", "storyteller"]
