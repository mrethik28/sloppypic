"""One designer changes the selected parts of a poster. Runs as its own process, so each request
uses only the model credentials of the person who asked."""

import json
import sys
from pathlib import Path

from .llm import SONNET, ask
from .pipeline import PERSONAS, card, fill

ANSWER = {
    "type": "object",
    "additionalProperties": False,
    "required": ["say", "parts"],
    "properties": {
        "say": {"type": "string"},
        "parts": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["part", "markup"],
                "properties": {"part": {"type": "integer"}, "markup": {"type": "string"}},
            },
        },
    },
}


def persona_of(poster: str) -> str:
    """Remixed posters are named after their designer and their style, as in reducer--pixel."""
    name = poster.split("--")[0]
    return name if name in PERSONAS else ""


def designer_name(poster: str) -> str:
    persona = persona_of(poster)
    return card("personas", persona)[0]["called"] if persona else "the designer"


def problem_with(answer: dict, count: int) -> str:
    from .editor import validate_part

    for part in answer["parts"]:
        if not 1 <= part["part"] <= count:
            return f"There is no part {part['part']}."
        try:
            validate_part(part["markup"])
        except ValueError as error:
            return f"Part {part['part']}: {error}"
    return ""


def touch_up(poster: str, html: str, note: str, count: int, idea: str, picture: Path) -> dict:
    persona = persona_of(poster)
    about, character = card("personas", persona) if persona else ({}, "")
    problem = ""
    for _ in range(2):
        prompt = fill(
            "touchup",
            designer=designer_name(poster),
            persona=character,
            voice=about.get("voice", "plain and friendly"),
            idea=idea or "Not written down. Judge it from the picture.",
            note=note,
            html=html,
            problem=problem and f"\nYour last answer could not be used. {problem}",
        )
        answer = ask(prompt, SONNET, images=(picture,), schema=ANSWER).data
        problem = problem_with(answer, count)
        if not problem:
            return answer
    raise ValueError(problem)


if __name__ == "__main__":
    task = json.load(sys.stdin)
    task["picture"] = Path(task["picture"])
    json.dump(touch_up(**task), sys.stdout)
