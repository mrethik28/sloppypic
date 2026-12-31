"""What the page shows of a run. Every word comes from the pipeline's own output."""

import json
import re
import time
from concurrent.futures import Future, ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path
from typing import Any

from . import assets
from .pipeline import (
    CHAT,
    DETAILS,
    EVENTS,
    HOST,
    LIVE,
    PERSONAS,
    STUDIO,
    TEAM,
    card,
    json_lines,
)

STAGES = {
    "thinking": "idea",
    "changing": "idea",
    "briefed": "draw",
    "drafted": "draw",
    "reviewing": "review",
    "finished": "done",
    "failed": "failed",
}

PREVIEW = 400  # px, the longest side of a picture in a drawing that is still being made
# An image element, also one that ends in the middle. A quoted value may hold ">".
_IMAGE = re.compile(
    r"""<(?:img|image)\b(?:[^>"']|"[^"]*(?:"|$)|'[^']*(?:'|$))*(>|$)""", re.IGNORECASE
)
_makers = ThreadPoolExecutor(2)


def designers() -> list[dict[str, str]]:
    people = []
    for name in PERSONAS:
        about, _ = card("personas", name)
        people.append(
            {"id": name, "name": about["called"], "role": about["name"], "line": about["line"]}
        )
    return people


def _color(entry: str) -> str | None:
    match = re.match(r"\s*(#[0-9a-fA-F]{6})\b", entry)
    return match[1] if match else None


def _draft(member: dict[str, Any], event: dict[str, Any]) -> None:
    """A draft that nobody judged yet is replaced by the next one. A wish of the client starts
    one new draft, and the corrections that follow belong to it."""
    drafts, version = member["drafts"], event["version"]
    versions = [draft["version"] for draft in drafts]
    if "base" in event:
        member["wish"] = True
        base = versions.index(event["base"]) + 1 if event["base"] in versions else 0
        drafts.append({"version": version, "from": base})
    elif drafts and (member["wish"] or not member["judged"]):
        drafts[-1]["version"] = version
    else:
        drafts.append({"version": version, "from": 0})
    member["judged"] = event["kind"] == "edited"


def _follow(member: dict[str, Any], event: dict[str, Any]) -> None:
    """Moves one designer on by one step."""
    kind = event["kind"]
    member["stage"] = STAGES.get(kind, member["stage"])
    member["paused"] = kind == "paused"
    if kind == "briefed":
        colors = [color for color in map(_color, event["color"]) if color]
        member.update(title=event["title"], styles=event["styles"], colors=colors)
        # Runs made before the notebooks existed only have the idea.
        old = [{"heading": event["title"], "text": event.get("idea", "")}]
        member["pages"] += [{**page, "draft": None} for page in event.get("notebook", old)]
    elif kind in {"drafted", "edited"}:
        _draft(member, event)
    elif kind == "reviewed":
        member["judged"] = True
        if page := event.get("page"):
            member["pages"].append({**page, "draft": len(member["drafts"]) - 1})
    if kind in {"finished", "chosen", "edited"} and (version := event.get("version")):
        versions = [draft["version"] for draft in member["drafts"]]
        if member["wish"] and version not in versions:  # the first try was better
            versions[-1] = member["drafts"][-1]["version"] = version
        member["wish"] = False
        member["final"] = versions.index(version) if version in versions else None
        member["chosen"] = kind != "finished"


def conversation(run_dir: Path) -> list[dict[str, Any]]:
    """Every chat line. A question about whom to ask stays open until the client chose."""
    lines = json_lines(run_dir / CHAT)
    settled = {line["re"] for line in lines if line.get("settles")}
    said = []
    for line in lines:
        offer = line["who"] == STUDIO and line.get("change", False) and line["id"] not in settled
        said.append(
            {key: line.get(key) for key in ("id", "who", "to", "text", "about")}
            | {"offer": offer, "asset_ids": line.get("asset_ids", [])}
        )
    return said


def report(run_dir: Path) -> dict[str, Any]:
    """Where the host and each chosen designer are, and what was said."""
    team: dict[str, dict[str, Any]] = {}
    paused = asked = False
    questions: list[dict[str, Any]] = []
    known: list[str] = []
    for event in json_lines(run_dir / EVENTS):
        kind, who = event["kind"], event.get("persona", "")
        # Looking at pictures can happen for a chat message while the team is stopped.
        if who in {HOST, TEAM} and kind not in {"looking", "looked"}:
            paused = kind == "paused"
        if kind == "asked":
            asked, questions, known = True, event["questions"], [event["audience"]]
        elif kind == "answered":
            # The mood and the use of a picture guide the designers, but are no details of the event.
            facts = {q["question"] for q in questions if q["topic"] in {"audience", "fact"}}
            known += [a["answer"] for a in event["answers"] if a["question"] in facts]
            questions = []
        elif kind == "researching":
            asked = True
        elif kind == "researched":
            # Older runs also stored the reason for each choice.
            names = [p["name"] if isinstance(p, dict) else p for p in event["personas"]]
            team = {
                name: {
                    "id": name,
                    "stage": "waiting",
                    "paused": False,
                    "pages": [],
                    "drafts": [],
                    "final": None,
                    "chosen": False,
                    "judged": False,
                    "wish": False,
                }
                for name in names
            }
        elif member := team.get(who):
            _follow(member, event)
    details = run_dir / DETAILS
    return {
        "team": [
            {key: value for key, value in member.items() if key not in {"judged", "wish"}}
            for member in team.values()
        ],
        "paused": paused,
        "ready": asked and not questions,
        "questions": questions,
        "details": details.read_text().strip()
        if details.exists()
        else ", ".join(dict.fromkeys(filter(None, known))),
        "chat": conversation(run_dir),
        "assets": [
            {key: known[key] for key in ("id", "role", "name", "described")}
            for known in assets.cards(run_dir)
        ],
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


def _page(value: Any) -> dict[str, str] | None:
    if not isinstance(value, dict) or not value.get("heading"):
        return None
    # A color code that is still being written would show as text.
    text = re.sub(r"\{[^}]*$", "", value.get("text") or "")
    return {"heading": value["heading"], "text": text}


def _embedded(tag: str, run_dir: Path) -> str:
    placed, problems = assets.place(tag, run_dir)
    return "" if problems else assets.inline(placed, run_dir, PREVIEW)


@lru_cache(maxsize=64)
def _picture(tag: str, run_dir: Path) -> Future[str]:
    """One image element with a light copy of its picture inside. The page looks every second."""
    return _makers.submit(_embedded, tag, run_dir)


def _drawing(html: str, run_dir: Path) -> str:
    """A half-written poster that can show its pictures without loading files."""

    def embed(match: re.Match) -> str:
        if not match[1]:
            return ""  # the model is still writing this element
        try:
            # Cutting out a background can take long. Until then the drawing goes on without it.
            return _picture(match[0], run_dir).result(timeout=0.5)
        except Exception:  # noqa: BLE001 - a missing picture must not end the live view
            return ""

    return _IMAGE.sub(embed, html)


def _now(state: dict[str, Any], run_dir: Path) -> dict[str, Any]:
    """What to show of the model output a designer is writing. The research stays private."""
    step, text = state["step"], state["text"]
    now: dict[str, Any] = {"step": step, "since": state["since"]}
    if step in {"idea", "revise"}:
        pages = partial_json(text).get("notebook") or []
        now["pages"] = [page for page in map(_page, pages) if page]
    elif step in {"review", "wish"}:
        page = _page(partial_json(text).get("page"))
        now["pages"] = [page] if page else []
    elif step == "draw":
        start = re.search(r"<!doctype html|<html", text, re.IGNORECASE)
        html = text[start.start() :].split("```")[0] if start and "<body" in text else ""
        now["html"] = _drawing(html, run_dir)
    elif step == "change" and state["size"]:
        now["percent"] = min(95, 100 * len(text.encode()) // state["size"])
    return now


def live(run_dir: Path) -> dict[str, dict[str, Any]]:
    """What each designer is doing at this moment, by name."""
    found = {}
    for path in (run_dir / LIVE).glob("*.json"):
        try:
            found[path.stem] = _now(json.loads(path.read_text()), run_dir)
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
