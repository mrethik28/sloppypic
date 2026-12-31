"""What the designers say while they work. Every line comes from the pipeline's own output."""

import json
import re
import time
from pathlib import Path
from typing import Any

from .pipeline import EVENTS, HOST, LIVE, PERSONAS, TEAM, card, json_lines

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


def _short(text: str) -> str:
    return re.split(r"(?<=[.!?])\s", text.strip(), maxsplit=1)[0]


def _color(entry: str) -> dict[str, str] | None:
    match = re.match(r"\s*(#[0-9a-fA-F]{6})\b[\s:–-]*(.*)", entry)
    return {"hex": match[1], "job": match[2]} if match else None


def _says(event: dict[str, Any]) -> list[dict[str, Any]]:
    kind = event["kind"]
    if kind == "researching" and event.get("again"):
        return [{"who": "studio", "text": "The designers start the research again with your note."}]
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
    if who == TEAM:
        text = {
            "paused": "The designers stopped. What should they know?",
            "resumed": "The designers carried on with the research.",
        }.get(kind)
        return [{"who": "studio", "text": text, "now": True}] if text else []
    if kind == "asked":
        known = f"I understand this is for: {event['audience']}." if event["audience"] else ""
        if not event["questions"]:
            return [{"who": who, "text": f"{known} I have what I need, so we can start.".strip()}]
        count = len(event["questions"])
        ask = "One quick question" if count == 1 else f"{count} quick questions"
        return [{"who": who, "text": f"{known} {ask} before the designers start.".strip()}]
    if kind == "answered":
        reply = {
            "answered": "Thank you. The designers start now.",
            "skipped": "No problem. The designers start with what you gave us.",
            "late": "I did not hear from you, so the designers start with what you gave us.",
            "note": "Thank you. The designers start with that.",
        }[event["how"]]
        said = [f"{answer['question']} {answer['answer']}" for answer in event["answers"]]
        lines = [{"who": "you", "text": "", "items": said, "to": [who]}] if said else []
        return [*lines, {"who": who, "text": reply, "now": True}]
    if kind == "paused":
        return [{"who": who, "text": "I stopped. What should I do differently?", "now": True}]
    if kind == "resumed":
        waited = "I did not hear from you, so I carried on." if event["late"] else "I carried on."
        return [{"who": who, "text": waited}]
    if kind == "steered":
        return [{"who": who, "text": "Understood. I will work that in."}]
    if kind == "briefed" and event["revised"]:
        return [
            {"who": who, "text": "What I changed for you:", "items": event["considered"][:4]},
            {"who": who, "title": event["title"], "text": event["idea"]},
        ]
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
    paused = False
    questions: list[dict[str, Any]] = []
    heard = set()
    for event in json_lines(run_dir / EVENTS):
        if event["kind"] == "steered" and event["id"] not in heard:
            heard.add(event["id"])  # a note to everyone reaches three designers but was said once
            messages.append({"who": "you", "text": event["text"], "to": event["to"]})
        messages += _says(event)
        if event.get("persona") in {HOST, TEAM}:
            paused = event["kind"] == "paused"
        if event["kind"] in {"asked", "answered"}:
            questions = event.get("questions", [])
        if event["kind"] == "researched":
            team = {p["name"]: {"id": p["name"], "stage": "waiting"} for p in event["personas"]}
        member = team.get(event.get("persona", ""))
        if member is None:
            continue
        member["stage"] = STAGES.get(event["kind"], member["stage"])
        member["paused"] = event["kind"] == "paused"
        if event["kind"] == "briefed":
            colors = [color["hex"] for color in map(_color, event["color"]) if color]
            member.update(title=event["title"], styles=event["styles"], colors=colors)
        if "version" in event:
            member["draft"] = event["version"]
    return {
        "messages": messages,
        "team": list(team.values()),
        "paused": paused,
        "questions": questions,
    }


def partial_json(text: str) -> dict[str, Any]:
    """The part of a JSON object that a model has written so far."""
    text = text[max(text.find("{"), 0) :]
    stack: list[str] = []
    cuts = []  # places where the text can end without a half-written entry
    quoted = escaped = False
    for index, char in enumerate(text):
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char in "{[":
            stack.append("}" if char == "{" else "]")
        elif char in "}]" and stack:
            stack.pop()
        elif char == ",":
            cuts.append((index, "".join(reversed(stack))))
    ends = "".join(reversed(stack))
    if quoted:
        text = (
            re.sub(r"\\(u[0-9a-fA-F]{0,3})?$", "", text) if escaped or "\\u" in text[-5:] else text
        )
        ends = '"' + ends
    for part, closing in [(text, ends), *((text[:i], c) for i, c in reversed(cuts[-3:]))]:
        try:
            data = json.loads(part + closing)
            return data if isinstance(data, dict) else {}
        except json.JSONDecodeError:
            continue
    return {}


def _texts(value: Any) -> list[str]:
    return [item for item in value if isinstance(item, str) and item] if value else []


def _now(state: dict[str, Any]) -> dict[str, Any]:
    """What to show of the model output a designer is writing."""
    step, text = state["step"], state["text"]
    now: dict[str, Any] = {"step": step, "since": state["since"]}
    if step == "research":
        found = partial_json(text)
        notes = _texts(found.get("language")) + _texts(found.get("visual_links"))
        now["searches"] = state["searches"][-3:]
        now["items"] = [re.sub(r"\s*\(?https?://\S*", "", note) for note in notes[-2:]]
    elif step in {"idea", "revise"}:
        brief = partial_json(text)
        now["items"] = _texts(brief.get("considered"))[-3:]
        now["title"] = brief.get("title") or ""
        now["text"] = brief.get("visual") or brief.get("idea") or ""
    elif step == "review":
        now["items"] = [_short(fix) for fix in _texts(partial_json(text).get("fixes"))]
    elif step == "stranger":
        now["text"] = text.replace("*", "")
    elif step == "draw":
        start = re.search(r"<!doctype html|<html", text, re.IGNORECASE)
        now["planning"] = start is None
        now["html"] = text[start.start() :].split("```")[0] if start and "<body" in text else ""
    elif step == "change" and state["size"]:
        now["percent"] = min(95, 100 * len(text.encode()) // state["size"])
    return now


def live(run_dir: Path) -> dict[str, dict[str, Any]]:
    """What each designer is doing at this moment, by name."""
    found = {}
    for path in (run_dir / LIVE).glob("*.json"):
        try:
            found[path.stem] = _now(json.loads(path.read_text()))
        except FileNotFoundError:  # the designer finished between the two reads
            continue
    return found


class Feed:
    """Picks what changed since the last look, for a live connection."""

    HTML_EVERY = 1.0  # seconds between two looks at a drawing in progress

    def __init__(self) -> None:
        self.sent: dict[str, dict[str, Any]] = {}
        self.drawn: dict[str, float] = {}

    def changes(self, now: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any] | None]:
        changed: dict[str, dict[str, Any] | None] = {}
        for who, state in now.items():
            if state == self.sent.get(who):
                continue
            if state.get("html"):
                if time.monotonic() - self.drawn.get(who, 0) < self.HTML_EVERY:
                    continue
                self.drawn[who] = time.monotonic()
            changed[who] = state
        changed |= {who: None for who in self.sent if who not in now}
        for who, state in changed.items():
            if state is None:
                del self.sent[who]
            else:
                self.sent[who] = state
        return changed
