"""The host asks the client questions before the designers start."""

import json

import pytest
from test_studio import fake_studio

from sloppypic import llm, pipeline, studio

FOR = {"topic": "audience", "question": "Who will read it?", "options": ["Families", "Students"]}
WHEN = {"topic": "fact", "question": "What time does it start?", "options": []}


@pytest.fixture
def host(monkeypatch, tmp_path):
    """Makes the posters after a canned intake. The client replies while the host waits."""

    def run(questions, audience="", reply=None, **options):
        fake_studio(monkeypatch)
        answer, prompts, open_questions = llm.ask, [], []

        def ask(prompt, model, schema=None, **rest):
            prompts.append(prompt)
            if schema is pipeline.INTAKE:
                return llm.Reply("", {"audience": audience, "questions": questions}, 0.0)
            return answer(prompt, model, schema=schema, **rest)

        def wait(seconds):
            open_questions.append(studio.report(tmp_path)["questions"])
            name, content = reply
            (tmp_path / name).write_text(json.dumps(content) + "\n")

        monkeypatch.setattr(llm, "ask", ask)
        if reply:
            monkeypatch.setattr(pipeline.time, "sleep", wait)
        pipeline.make("Jazz", tmp_path, ask_client=True, **options)
        report = studio.report(tmp_path)
        assert report["questions"] == []
        assert {member["stage"] for member in report["team"]} == {"done"}
        texts = [line["text"] for line in report["messages"]]
        return prompts[1:], texts, open_questions

    return run


def test_answers_reach_every_step_and_set_the_audience(host):
    reply = (pipeline.ANSWERS, {"0": "Families", "1": "8 pm"})
    prompts, texts, open_questions = host([FOR, WHEN], reply=reply)
    assert open_questions == [[FOR, WHEN]]
    told = [prompt for prompt in prompts if "What time does it start? 8 pm" in prompt]
    assert len(told) == 1 + 3 * 3
    assert all("Target audience: Families" in prompt for prompt in told)
    assert "Thank you. The designers start now." in texts


def test_skipping_starts_without_answers(host):
    prompts, texts, _ = host([FOR, WHEN], reply=(pipeline.ANSWERS, {}))
    assert not any("The client answered" in prompt for prompt in prompts)
    assert any(text.startswith("No problem.") for text in texts)


def test_a_complete_request_is_not_questioned(host):
    prompts, texts, open_questions = host([], audience="People in the building")
    assert not open_questions
    assert "Target audience: People in the building" in prompts[0]
    expected = "I understand this is for: People in the building. I have what I need"
    assert any(text.startswith(expected) for text in texts)


def test_the_audience_is_always_asked_when_unknown(host):
    _, _, open_questions = host([WHEN, WHEN, WHEN], reply=(pipeline.ANSWERS, {}))
    assert [question["topic"] for question in open_questions[0]] == ["audience", "fact", "fact"]


def test_an_audience_clear_from_the_request_is_not_asked(host):
    prompts, _, open_questions = host(
        [FOR, WHEN], reply=(pipeline.ANSWERS, {"0": "8 pm"}), audience="The building"
    )
    assert open_questions == [[WHEN]]
    assert "What time does it start? 8 pm" in prompts[0]


def test_no_answer_does_not_block_the_job(host, monkeypatch):
    monkeypatch.setattr(pipeline, "ANSWER_LIMIT", -1)
    _, texts, _ = host([FOR])
    assert any(text.startswith("I did not hear from you, so the designers") for text in texts)


def test_a_note_to_everyone_counts_as_an_answer_once(host):
    note = {"id": "1", "personas": ["team"], "action": "say", "text": "It is for students"}
    prompts, texts, _ = host([FOR], reply=(pipeline.STEERING, note))
    assert all(prompt.count("It is for students") <= 1 for prompt in prompts)
    assert "It is for students" in prompts[0]
    assert texts.count("It is for students") == 1
