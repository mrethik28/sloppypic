"""What the designers say while they work. Every line comes from the pipeline's own output."""

import json
import re
from pathlib import Path
from typing import Any

from .pipeline import EVENTS, PERSONAS, card

STAGES = {
    "thinking": "idea",
    "briefed": "draw",
    "drafted": "draw",
    "reviewing": "review",
    "reviewed": "review",
    "finished": "done",
    "failed": "failed",
}


def designers() -> list[dict[str, str]]:
    people = []
    for name in PERSONAS:
        about, body = card("personas", name)
        question = re.search(r"You ask: (.+?\?)", body)
        people.append(
            {"id": name, "name": about["name"], "asks": question[1] if question else about["suits"]}
        )
    return people


def read_events(run_dir: Path) -> list[dict[str, Any]]:
    try:
        lines = (run_dir / EVENTS).read_text().splitlines()
    except FileNotFoundError:
        return []
    events = []
    for line in lines:
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:  # the pipeline may be in the middle of writing the last line
            break
    return events


def _short(text: str) -> str:
    return re.split(r"(?<=[.!?])\s", text.strip(), maxsplit=1)[0]


def _color(entry: str) -> dict[str, str] | None:
    match = re.match(r"\s*(#[0-9a-fA-F]{6})\b[\s:–-]*(.*)", entry)
    return {"hex": match[1], "job": match[2]} if match else None


def _says(event: dict[str, Any]) -> list[dict[str, Any]]:
    kind = event["kind"]
    if kind == "researching":
        return [{"who": p["id"], "text": f"I always ask: {p['asks']}"} for p in designers()]
    if kind == "researched":
        lines = [
            {"who": "studio", "text": "We will not use these clichés:", "items": event["cliches"]}
        ]
        lines += [
            {"who": p["name"], "text": f"Why I am on this one: {p['reason']}"}
            for p in event["personas"]
        ]
        return lines
    who = event["persona"]
    if kind == "briefed":
        dropped = [idea for idea in event["considered"] if "chosen" not in idea.lower()][:3]
        colors = [color for color in map(_color, event["color"]) if color]
        lines = [{"who": who, "text": "Ideas I dropped:", "items": dropped}] if dropped else []
        lines.append({"who": who, "title": event["title"], "text": event["idea"]})
        if colors:
            lines.append({"who": who, "text": "Each color has a job:", "colors": colors})
        lines.append({"who": who, "text": f"The type: {event['type']}"})
        return lines
    if kind == "drafted":
        version = event["version"]
        return [{"who": who, "text": f"Draft {version} is on the wall.", "draft": version}]
    if kind == "reviewed":
        if event["approve"]:
            return [{"who": who, "text": "I checked it again. I approve this one."}]
        fixes = [_short(fix) for fix in event["fixes"][:3]]
        return [{"who": who, "text": "I am not happy yet. I will fix this:", "items": fixes}]
    if kind == "kept":
        text = f"That change made it worse. I went back to draft {event['version']}."
        return [{"who": who, "text": text, "draft": event["version"]}]
    if kind == "finished":
        return [{"who": who, "text": "My poster is ready."}]
    if kind == "failed":
        return [{"who": who, "text": "I could not finish my poster this time."}]
    return []


def report(run_dir: Path) -> dict[str, Any]:
    """The conversation so far, and where each chosen designer is."""
    messages: list[dict[str, Any]] = []
    team: dict[str, dict[str, Any]] = {}
    for event in read_events(run_dir):
        messages += _says(event)
        if event["kind"] == "researched":
            team = {p["name"]: {"id": p["name"], "stage": "waiting"} for p in event["personas"]}
        member = team.get(event.get("persona", ""))
        if member is None:
            continue
        member["stage"] = STAGES.get(event["kind"], member["stage"])
        if event["kind"] == "briefed":
            member.update(title=event["title"], styles=event["styles"])
        if "version" in event:
            member["draft"] = event["version"]
    return {"messages": messages, "team": list(team.values())}
