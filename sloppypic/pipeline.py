"""Request in, three finished posters out. Then remix any of them."""

import io
import json
import os
import re
import shutil
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from html import escape
from pathlib import Path

from PIL import Image, ImageStat

from . import assets, llm, poster

PROMPTS = Path(__file__).parent.parent / "prompts"
PERSONAS = sorted(path.stem for path in (PROMPTS / "personas").glob("*.md"))
STYLES = sorted(path.stem for path in (PROMPTS / "styles").glob("*.md"))
EVENTS = "events.jsonl"
STEERING = "steering.jsonl"
TEAM = "team"  # a steering line for every designer
LIVE = "live"  # a folder with what each designer is writing right now
HOST = "host"  # speaks with the client before the designers start
ANSWERS = "answers.json"
DETAILS = "details.txt"  # the client's own correction of who and what the poster is for
CLIENT = "client.json"  # what the host found out, for changes after the run
CHAT = "chat.jsonl"
STUDIO = "studio"  # answers in the chat when no designer is addressed
ANSWER_LIMIT = 300  # seconds the host waits for answers
PAUSE_LIMIT = 180  # seconds a stopped designer waits before carrying on
POLISH_ROUNDS = 2
FIX_ROUNDS = 2
SMALL = 800  # px, the longest side of a picture that a model looks at


def _texts(description: str = "") -> dict:
    return {"type": "array", "items": {"type": "string"}, "description": description}


def _object(**properties: dict) -> dict:
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


TEXT = {"type": "string"}
INTAKE = _object(
    audience=TEXT,
    questions={
        "type": "array",
        "items": _object(
            topic={"type": "string", "enum": ["audience", "fact", "direction"]},
            question=TEXT,
            options=_texts(),
        ),
    },
)
WHO_FOR = {"topic": "audience", "question": "Who is this poster for?", "options": []}
RESEARCH = _object(
    facts=_texts(),
    missing=_texts(),
    tone=TEXT,
    language=_texts(),
    visual_links=_texts(),
    cliches=_texts(),
    personas={
        "type": "array",
        "minItems": 3,
        "maxItems": 3,
        "items": _object(name={"type": "string", "enum": PERSONAS}, reason=TEXT),
    },
)
PAGE = _object(heading=TEXT, text=TEXT)


def _pages(count: int) -> dict:
    return {"type": "array", "minItems": count, "maxItems": count, "items": PAGE}


BRIEF = _object(
    considered=_texts("the ideas you weighed, one line each"),
    title={"type": "string", "description": "a short name for the idea"},
    idea=TEXT,
    visual=TEXT,
    composition=TEXT,
    color=_texts("hex value and its job"),
    type=TEXT,
    text=_texts("one entry per line on the poster, only the words themselves"),
    on_purpose=_texts(),
    leave_out=_texts(),
    notebook=_pages(3),
)
PROBLEMS = _object(problems=_texts())
REVIEW = _object(
    approve={"type": "boolean"},
    better={
        "type": "string",
        "enum": ["latest", "previous"],
        "description": "the stronger poster overall. If there is only one image, say latest",
    },
    fixes=_texts(),
    page=PAGE,
)
EDITS = _object(
    edits={
        "type": "array",
        "items": _object(find=TEXT, replace=TEXT, every={"type": "boolean"}),
    }
)
WISH = _object(page=PAGE, **EDITS["properties"], text=_texts(), color=_texts())
TALK = _object(change={"type": "boolean"}, note=TEXT, redraw={"type": "boolean"}, reply=TEXT)
LOOK = _object(
    **{key: TEXT for key in assets.WORDS} | {"kind": {"type": "string", "enum": [*assets.KINDS]}}
)
ROLE = {"type": "string", "enum": ["use", "inspire"]}


def fill(name: str, /, **values: str) -> str:
    template = (PROMPTS / f"{name}.md").read_text()
    # One pass, so braces inside a value are never treated as another placeholder.
    return re.sub(r"\{(\w+)\}", lambda m: values.get(m[1], m[0]), template)


def card(kind: str, name: str) -> tuple[dict[str, str], str]:
    """A persona or style: what it suits, and its text."""
    _, head, body = (PROMPTS / kind / f"{name}.md").read_text().split("---\n", 2)
    return dict(line.split(": ", 1) for line in head.strip().splitlines()), body.strip()


def voice(persona: str) -> str:
    about = card("personas", persona)[0]
    return fill("voice", name=about["called"], voice=about["voice"])


def style_text(styles: list[str]) -> str:
    bodies = [card("styles", name)[1] for name in styles]
    return bodies[0] if len(bodies) == 1 else fill("fusion", first=bodies[0], second=bodies[1])


def brief_schema(count: int, allowed: list[str]) -> dict:
    """The model picks its styles only when the user hasn't."""
    picked = {
        "type": "array",
        "minItems": count,
        "maxItems": count,
        "items": {"type": "string", "enum": allowed},
        "description": "the way of drawing. If there are two, the first leads",
    }
    return _object(styles=picked, **BRIEF["properties"])


def _picture_ids(ids: list[str]) -> dict:
    return {"type": "array", "items": {"type": "string", "enum": ids}}


def _picture_roles(ids: list[str]) -> dict:
    """What each picture is for: to be placed, or only to inspire."""
    return {"type": "array", "items": _object(id={"type": "string", "enum": ids}, role=ROLE)}


def intake_schema(undecided: list[str]) -> dict:
    """The host also decides what a picture is for, if the client hasn't said."""
    if not undecided:
        return INTAKE
    question = dict(INTAKE["properties"]["questions"]["items"]["properties"])
    question["topic"] = {"type": "string", "enum": [*question["topic"]["enum"], "picture"]}
    question |= {
        "pictures": _picture_ids(undecided),
        "roles": {"type": "array", "items": ROLE, "description": "one for each option"},
    }
    return _object(
        audience=TEXT,
        pictures=_picture_roles(undecided),
        questions={"type": "array", "items": _object(**question)},
    )


def planned(schema: dict, ids: list[str]) -> dict:
    """The same schema, with a plan for the pictures that may be on the poster, if any."""
    if not ids:
        return schema
    plan = {
        "type": "array",
        "items": _object(
            id={"type": "string", "enum": ids},
            edit={"type": "string", "description": "how the picture is changed, or empty"},
            role={"type": "string", "description": "what it does in the composition, and where"},
        ),
    }
    known = schema["properties"]
    # The plan comes before the idea, because the idea grows out of the pictures.
    first = {key: known[key] for key in ("redraw", "styles", "considered") if key in known}
    return _object(**{**first, "assets": plan, **known})


def bullets(items: list[str]) -> str:
    return "\n".join(f"- {item}" for item in items) or "None."


def about_picture(card: dict) -> str:
    """What a model needs to know about one of the client's pictures."""
    width, height = card["width"], card["height"]
    shape = "wide" if width > 1.1 * height else "tall" if height > 1.1 * width else "square"
    role = {"use": "for the poster", "inspire": "only inspiration", "auto": "undecided"}
    colors = ", ".join(f"{color['hex']} {color['share']:.0%}" for color in card["colors"])
    parts = [
        f"{card['id']} ({role[card['role']]}): {card['kind'] or 'picture'}, "
        + f"file name {json.dumps(card['name'], ensure_ascii=False)}, "
        + f"{width} x {height} px, {shape}.",
        f"Colors: {colors}." if colors else "",
        "It has a see-through background." if card["alpha"] else "",
        f"Calm sides: {', '.join(card['quiet'])}." if card["quiet"] else "No calm side.",
        f"Shows: {card['subject']}. {card['description']}" if card["description"] else "",
        f"Mood: {card['mood']}." if card["mood"] else "",
        f"Suits: {card['suits']}" if card["suits"] else "",
        f"Words in it: {json.dumps(card['text'], ensure_ascii=False)}." if card["text"] else "",
    ]
    return " ".join(filter(None, parts))


def picture_part(name: str, cards: list[dict], **values: str) -> str:
    """The part of a prompt about the client's pictures. Without any, the prompt stays short."""
    return fill(name, cards=bullets([about_picture(c) for c in cards]), **values) if cards else ""


def picture_words(cards: list[dict]) -> str:
    words = [json.dumps(card["text"], ensure_ascii=False) for card in cards if card["text"]]
    return fill("picture-facts", words=bullets(words)) if words else ""


def usable(cards: list[dict]) -> list[str]:
    return [card["id"] for card in cards if card["role"] == "use"]


def small(out: Path, card: dict) -> Path:
    """A light copy for a model to look at, on a color that shows what is see-through."""
    folder = assets.folder_of(out, card["id"])
    path = folder / "small.jpg"
    if path.exists():
        return path
    with Image.open(folder / card["file"]) as image:
        image.thumbnail((SMALL, SMALL))
        if card["alpha"]:
            alpha = image.getchannel("A")
            light = ImageStat.Stat(image.convert("L"), alpha)
            dark_back = light.sum[0] > 140 * light.count[0]
            back = Image.new("RGB", image.size, "#333333" if dark_back else "#FFFFFF")
            back.paste(image, mask=alpha)
            image = back
        data = io.BytesIO()
        image.convert("RGB").save(data, "JPEG", quality=85)
    part = folder / f"{uuid.uuid4().hex}.part"  # designers may ask for the same one at once
    part.write_bytes(data.getvalue())
    part.replace(path)
    return path


def told(line: dict) -> str:
    """What the client said in one line, and the pictures they sent with it."""
    if not (ids := line.get("asset_ids")):
        return line["text"]
    return f"{line['text']} (With this the client sent: {', '.join(ids)}.)".strip()


def logo_changes(picture: dict) -> list[str]:
    """What was done to a logo that nobody may do to a logo."""
    try:
        edits = set(assets.clean_edit(json.loads(picture["edit"]))) - {"cutout"}
    except ValueError:  # place() has already said what is wrong with it
        edits = set()
    found = [f"the edit {name}" for name in sorted(edits)] + picture.get("styled", [])
    if abs(picture.get("tilt", 0)) > 1:
        found.append("a tilt")
    if picture.get("mirrored"):
        found.append("mirrored")
    if picture.get("cut"):
        found.append("partly cut off")
    return found


def picture_issues(cards: list[dict], plan: list[dict], html: str, shown: list[dict]) -> list[str]:
    """What is wrong with the client's pictures that only their cards and the plan can tell."""
    issues, used, wanted = [], assets.used(html), {entry["id"] for entry in plan}
    for card in cards:
        name = f"The picture {card['id']}"
        if card["id"] in wanted and card["id"] not in used:
            issues.append(
                f"{name} is missing. Place it the way the brief says, with "
                f'data-asset="{card["id"]}"'
            )
        if card["role"] == "inspire" and card["id"] in used:
            issues.append(f"{name} is only for inspiration. Take it off the poster")
        for picture in shown if card["kind"] == "logo" else []:
            if picture["id"] == card["id"] and (changes := logo_changes(picture)):
                issues.append(
                    f"{name} is a logo and must stay as it is, but it has: {', '.join(changes)}. "
                    "Undo that, unless the client asked for exactly this"
                )
    return issues


def picture_plan(brief: dict) -> list[str]:
    return [
        f"{entry['id']}: {entry['role']} Edit: {entry['edit'] or 'none'}"
        for entry in brief.get("assets", [])  # posters without pictures have no plan for them
    ]


def brief_text(brief: dict) -> str:
    pictures = picture_plan(brief)
    return "\n\n".join(
        [
            f"**Idea:** {brief['idea']}",
            *([f"**Pictures:**\n{bullets(pictures)}"] if pictures else []),
            f"**Visual:** {brief['visual']}",
            f"**Composition:** {brief['composition']}",
            f"**Color:**\n{bullets(brief['color'])}",
            f"**Type:** {brief['type']}",
            f"**Text, exactly:**\n{bullets(brief['text'])}",
            f"**On purpose:**\n{bullets(brief['on_purpose'])}",
            f"**Leave out:**\n{bullets(brief['leave_out'])}",
        ]
    )


def html_from(reply: str) -> str | None:
    block = re.search(r"```html\s*\n(.*?)```", reply, re.DOTALL)
    text = block[1] if block else reply
    start = re.search(r"<!doctype html|<html", text, re.IGNORECASE)
    if not start or "</html>" not in text.lower():
        return None
    return poster.split_font_weights(text[start.start() :].strip() + "\n")


def _sound(html: str) -> bool:
    from .editor import validate_poster_html

    try:
        validate_poster_html(html)
    except ValueError:
        return False
    return True


def apply_edits(html: str, edits: list[dict], run_dir: Path | None = None) -> tuple[str, str]:
    """The edited file and nothing, or the old file and why an edit can't be used."""
    text = html
    for number, edit in enumerate(edits, 1):
        find = edit["find"]
        if not find.strip():
            return html, f'Edit {number} has an empty "find".'
        count = text.count(find)
        if not count:  # models often get only the line breaks wrong
            loose = re.compile(r"\s+".join(map(re.escape, find.split())))
            matches = list(loose.finditer(text))
            count = len(matches)
            find = matches[0][0] if len({match[0] for match in matches}) == 1 else find
        if not count or find not in text:
            return html, f'The "find" of edit {number} is not in the file: {edit["find"][:80]}'
        if count > 1 and not edit["every"]:
            return html, f'The "find" of edit {number} occurs {count} times: {edit["find"][:80]}'
        text = text.replace(find, edit["replace"])
    if run_dir:  # the poster may show the client's pictures
        text, problems = assets.place(text, run_dir)
        if problems and (new := [p for p in problems if p not in assets.place(html, run_dir)[1]]):
            return html, " ".join(f"{problem}." for problem in new)
    if _sound(html) and not _sound(text):
        return html, "The edits break the file: a tag is missing or something isn't allowed."
    return poster.split_font_weights(text), ""


def json_lines(path: Path) -> list[dict]:
    """The complete lines of a file that another process may be adding to."""
    try:
        text = path.read_text()
    except FileNotFoundError:
        return []
    return [json.loads(line) for line in text[: text.rfind("\n") + 1].splitlines()]


class Live:
    """Keeps the newest model output of one designer in a small file for the studio page."""

    EVERY = 0.3  # seconds between writes

    def __init__(self, path: Path, step: str, size: int) -> None:
        self.path = path
        self.state = {"step": step, "size": size, "since": time.time(), "text": "", "searches": []}
        self.written = 0.0
        self.write()

    def watch(self, kind: str, text: str) -> None:
        if kind == "text":
            self.state["text"] += text
        elif kind == "restart":
            self.state["text"] = ""
        elif text:
            self.state["searches"].append(text)
        if time.monotonic() - self.written >= self.EVERY:
            self.write()

    def write(self) -> None:
        self.written = time.monotonic()
        self.path.parent.mkdir(exist_ok=True)
        # Replaced in one move, so a reader never sees half a file.
        part = self.path.with_suffix(".part")
        part.write_text(json.dumps(self.state, ensure_ascii=False))
        part.replace(self.path)


class Steered(Exception):
    """The client stopped a designer and asked for something else."""

    def __init__(self, notes: list[str], version: int = 0, redraw: bool = True) -> None:
        super().__init__("; ".join(notes))
        self.notes = notes
        self.redraw = redraw  # the wish needs a new plan, not just an edit
        self.version = version  # the draft the client was looking at


def record(out: Path, kind: str, persona: str = "", **data) -> None:
    """Adds one step to the history of a run."""
    line = json.dumps({"kind": kind, "persona": persona, **data}, ensure_ascii=False)
    with (out / EVENTS).open("a") as file:
        file.write(line + "\n")


def chat(out: Path, who: str, text: str, to: str = "", **data) -> str:
    """Adds one line to a conversation: with one designer, or with the studio if to is empty."""
    line = {"id": uuid.uuid4().hex, "who": who, "to": to, "text": text, **data}
    with (out / CHAT).open("a") as file:
        file.write(json.dumps(line, ensure_ascii=False) + "\n")
    return line["id"]


@dataclass
class Run:
    request: str
    out: Path
    fixes: int = FIX_ROUNDS
    style: str = ""
    audience: str = ""
    answers: list[dict] = field(default_factory=list)
    cost: float = 0.0
    started: float = field(default_factory=time.monotonic)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _notes: dict[str, list[str]] = field(default_factory=dict)
    _read: dict[str, int] = field(default_factory=dict)
    _sent: dict[str, list[str]] = field(default_factory=dict)  # pictures in the newest wish
    _first: set[str] = field(default_factory=set)  # pictures that every designer gets
    _looking: threading.Lock = field(default_factory=threading.Lock)
    handed_over: bool = False  # the posters were finished, and the client may have edited them

    def __post_init__(self) -> None:
        self._first = {card["id"] for card in assets.cards(self.out)}

    def log(self, message: str) -> None:
        minutes, seconds = divmod(int(time.monotonic() - self.started), 60)
        print(f"[{self.out.name} {minutes}:{seconds:02}] {message}", flush=True)

    def tell(self, kind: str, persona: str = "", **data) -> None:
        """Records a step for anyone watching the run."""
        with self._lock:
            record(self.out, kind, persona, **data)

    def quiet(self, who: str) -> None:
        """Clears a designer's live output."""
        (self.out / LIVE / f"{who}.json").unlink(missing_ok=True)

    def ask(
        self, prompt: str, model: str, who: str = "", step: str = "", size: int = 0, **options
    ) -> llm.Reply:
        """Asks a model on behalf of a designer, whom the client can watch and stop."""
        if who:
            options["stop"] = lambda: self._pending(who)
        retried = False
        while True:
            self.heed(who)
            if who:
                live = Live(self.out / LIVE / f"{who}.json", step, size)
                options["watch"] = live.watch
            try:
                reply = llm.ask(prompt, model, **options)
                break
            except llm.Stopped:
                continue
            except llm.ModelError as error:
                if retried:
                    raise
                retried = True
                self.log(f"retrying after: {error}")
        with self._lock:
            self.cost += reply.cost
        return reply

    def cards(self, who: str) -> list[dict]:
        """The client's pictures for this designer, with those for the poster first."""
        known = assets.cards(self.out)
        if not known:
            return []
        mine = set(self._first)
        for line in json_lines(self.out / STEERING):
            if {who, TEAM} & set(line["personas"]):
                mine.update(line.get("asset_ids", []))
        return sorted(
            (card for card in known if card["id"] in mine), key=lambda card: card["role"] != "use"
        )

    def small(self, cards: list[dict]) -> tuple[Path, ...]:
        return tuple(small(self.out, card) for card in cards)

    def sent(self, who: str) -> list[str]:
        """The pictures that the newest wish wants on the poster."""
        return [name for name in usable(self.cards(who)) if name in self._sent.get(who, [])]

    def look(self, ids: list[str] | None = None) -> None:
        """Describes the pictures nobody has looked at yet, once for everyone who needs them."""
        with self._looking:
            new = [
                card
                for card in assets.cards(self.out)
                if not card["described"] and (ids is None or card["id"] in ids)
            ]
            if not new:
                return
            library = os.environ.get("SLOPPYPIC_LIBRARY")

            def describe(card: dict) -> None:
                name = json.dumps(card["name"], ensure_ascii=False)
                try:
                    words = self.ask(
                        fill("look", name=name),
                        llm.SONNET,
                        schema=LOOK,
                        images=self.small([card]),
                    ).data
                except llm.ModelError as error:  # what code measured is enough to go on
                    self.log(f"picture {card['id']} has no description: {error}")
                    return
                # Without a description the same file would be looked at again.
                words["description"] = words["description"].strip() or words["subject"] or "Unclear"
                assets.describe(self.out, card["id"], words, Path(library) if library else None)

            self.tell("looking", HOST, assets=[card["id"] for card in new])
            Live(self.out / LIVE / f"{HOST}.json", "look", 0)
            with ThreadPoolExecutor(len(new)) as pool:
                list(pool.map(describe, new))
            self.quiet(HOST)
            self.tell("looked", HOST)

    def decide(self, roles: dict[str, str], ids: list[str] | None = None) -> None:
        """Gives every undecided picture a role. The client's own choice always stays."""
        with self._looking:
            for card in assets.cards(self.out):
                if card["role"] == "auto" and (ids is None or card["id"] in ids):
                    assets.set_role(self.out, card["id"], roles.get(card["id"], "use"))

    def wish(self, who: str) -> str:
        """The request, with its audience and everything the client added for this designer."""
        parts = [self.request]
        if self.audience:
            parts.append(
                f"Target audience: {self.audience}\nChoose the idea, language, references, tone "
                "and type size for these readers. This is guidance, not text for the poster."
            )
        if self.answers:
            told = [f"{answer['question']} {answer['answer']}" for answer in self.answers]
            parts.append(f"The client answered these questions:\n{bullets(told)}")
        if (details := self.out / DETAILS).exists():
            parts.append(
                "The client corrected these details. They override anything above:\n"
                f"{details.read_text().strip()}"
            )
        names = dict.fromkeys([TEAM, who])
        if notes := [note for name in names for note in self._notes.get(name, [])]:
            parts.append(
                "The client added this later. "
                f"It overrides anything it conflicts with:\n{bullets(notes)}"
            )
        return "\n\n".join(parts)

    def heed(self, who: str) -> None:
        """Waits while this designer is stopped. Raises Steered if the client left a note."""
        if not who or not self._pending(who):
            return
        notes, sent, paused, waiting, version, redraw = [], [], False, False, 0, False
        deadline = time.monotonic() + PAUSE_LIMIT
        while True:
            for line in self._unread(who, mark=True):
                paused = line["action"] == "pause"
                if line["action"] == "say":
                    notes.append(told(line))
                    sent += line.get("asset_ids", [])
                    version = line.get("version", 0)
                    redraw = redraw or line.get("redraw", True)
            late = time.monotonic() > deadline
            if not paused or late:
                break
            if not waiting:
                self.quiet(who)
                self.tell("paused", who)
                waiting = True
            time.sleep(0.3)
        if notes:
            self._notes.setdefault(who, []).extend(notes)
            self._sent[who] = sent
            if sent:
                self.look(sent)
                if who != HOST:  # the host decides with the client
                    self.decide({}, sent)
            raise Steered(notes, version, redraw)
        if waiting:
            self.tell("resumed", who, late=late)

    def pass_on(self, who: str, to: str) -> None:
        """Gives the client's notes, and the place in the steering file, to someone else."""
        self._notes[to] = self._notes.pop(who, [])
        self._read[to] = self._read.get(who, 0)

    def _unread(self, who: str, mark: bool = False) -> list[dict]:
        lines = json_lines(self.out / STEERING)
        # What the team was told during research is already part of its findings.
        start = self._read.get(who, self._read.get(TEAM, 0))
        if mark:
            self._read[who] = len(lines)
        return [line for line in lines[start:] if {who, TEAM} & set(line["personas"])]

    def _pending(self, who: str) -> bool:
        return bool(self._unread(who))

    def saved(self, name: str, make: Callable[[], dict]) -> dict:
        """Reuses a finished step, so an interrupted run continues where it stopped."""
        path = self.out / name
        if path.exists():
            return json.loads(path.read_text())
        data = make()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
        return data


def intake(run: Run) -> None:
    """Asks the client what the request leaves open, and waits for the answers."""
    chosen = [f"Audience: {run.audience or 'not given'}", f"Style: {run.style or 'any'}"]

    def ask() -> dict:
        while True:
            cards = run.cards(HOST)
            prompt = fill(
                "intake",
                request=run.wish(HOST),
                chosen=bullets(chosen),
                pictures=picture_part("picture-roles", cards),
            )
            schema = intake_schema([card["id"] for card in cards if card["role"] == "auto"])
            try:
                return run.ask(prompt, llm.SONNET, who=HOST, step="intake", schema=schema).data
            except Steered:
                continue

    found = run.saved("intake.json", ask)
    run.quiet(HOST)
    questions = found["questions"]
    run.audience = run.audience or found["audience"].strip()
    if run.audience:
        questions = [q for q in questions if q["topic"] != "audience"]
    elif not any(q["topic"] == "audience" for q in questions):
        questions = [WHO_FOR, *questions]
    questions = questions[:3]
    shown = [{key: q[key] for key in q if key != "roles"} for q in questions]
    run.tell("asked", HOST, questions=shown, audience=run.audience)
    roles = {picture["id"]: picture["role"] for picture in found.get("pictures", [])}
    if questions:
        how = wait_for_answers(run, questions)
        run.tell("answered", HOST, how=how, answers=run.answers)
        chosen_roles = roles_from_answers(run, questions)
        undecided = any(card["role"] == "auto" for card in run.cards(HOST))
        if undecided and (how == "note" or chosen_roles is None):
            # The client answered in their own words, so the host has to read it.
            again = ask()
            run.quiet(HOST)
            chosen_roles = {p["id"]: p["role"] for p in again.get("pictures", [])}
        roles |= chosen_roles or {}
    run.decide(roles)
    run.pass_on(HOST, TEAM)


def roles_from_answers(run: Run, questions: list[dict]) -> dict[str, str] | None:
    """What the client's answers make of their pictures. None if an answer has to be read."""
    given, roles = {a["question"]: a["answer"] for a in run.answers}, {}
    for question in questions:
        answer = given.get(question["question"])
        if question["topic"] != "picture" or not answer:
            continue
        role = dict(zip(question["options"], question["roles"], strict=False)).get(answer)
        if role is None:
            return None
        roles |= dict.fromkeys(question["pictures"], role)
    return roles


def wait_for_answers(run: Run, questions: list[dict]) -> str:
    path, deadline = run.out / ANSWERS, time.monotonic() + ANSWER_LIMIT
    while not path.exists():
        if time.monotonic() > deadline:
            return "late"
        try:
            run.heed(HOST)
        except Steered:
            return "note"  # the client said something else instead; it is part of the request now
        time.sleep(0.3)
    given = json.loads(path.read_text())
    for number, question in enumerate(questions):
        if not (answer := given.get(str(number), "")):
            continue
        if question["topic"] == "audience":
            run.audience = answer
        run.answers.append({"question": question["question"], "answer": answer})
    return "answered" if run.answers else "skipped"


def research(run: Run) -> dict:
    while True:
        try:
            return find_out(run)
        except Steered:
            run.tell("researching", again=True)


def find_out(run: Run) -> dict:
    people = []
    for name in PERSONAS:
        about, _ = card("personas", name)
        people.append(f"{name}: suits {about['suits']}. Avoid for {about['avoid']}.")
    prompt = fill(
        "research",
        request=run.wish(TEAM),
        persona_list=bullets(people),
        pictures=picture_part("picture-research", run.cards(TEAM)),
    )
    if run.style:
        prompt += (
            f"\n# Client's chosen style\nThe client explicitly chose {run.style}. "
            "Every designer must use this style; only their ideas should differ.\n"
        )
    found = run.ask(prompt, llm.OPUS, who=TEAM, step="research", schema=RESEARCH, web=True).data
    run.quiet(TEAM)
    return found


def style_catalog(names: list[str]) -> str:
    catalog = []
    for name in names:
        about, body = card("styles", name)
        catalog.append(
            f"{name}: {body.split(chr(10))[0]} Suits {about['suits']}. Avoid for {about['avoid']}."
        )
    return bullets(catalog)


def write_brief(run: Run, name: str, findings: dict, taken: list[dict], fuse: bool) -> dict:
    ideas = [
        f"{b['title']}: {b['idea']} Shows: {b['visual']} Colors: {', '.join(b['color'])}. "
        f"Type: {b['type']}" + "".join(f" Picture {plan}" for plan in picture_plan(b))
        for b in taken
    ]
    shared = {key: value for key, value in findings.items() if key != "personas"}
    used = {style for b in taken for style in b["styles"]}
    free = [run.style] if run.style else [style for style in STYLES if style not in used]
    count = "the client's chosen style"
    if fuse and not run.style:
        count = "two styles to fuse (the first leads, the second does one job the first can't)"
    elif not run.style:
        count = "one style"
    while True:
        try:
            brief = checked_brief(
                run,
                name,
                "taste",
                brief_schema(1 if run.style else 2 if fuse else 1, free),
                persona=card("personas", name)[1],
                voice=voice(name),
                research=json.dumps(shared, indent=2, ensure_ascii=False),
                taken=bullets(ideas),
                styles=style_catalog(free),
                count=count,
            )
            break
        except Steered:
            continue  # the note is now part of the request
    if run.style:
        brief["styles"] = [run.style]
    return {"persona": name, **brief}


def checked_brief(
    run: Run,
    label: str,
    prompt_name: str,
    schema: dict,
    needed: list[str] | None = None,
    **values: str,
) -> dict:
    """Asks for a brief, and once more if its text gets the client's facts wrong, or if it leaves
    out a picture. Without a list of needed pictures, every one for the poster is needed."""
    cards = run.cards(label)
    ids, must = usable(cards), fill("picture-taste")
    if needed is None:
        needed = ids
    else:
        must = keep_pictures(needed)
    pictures = picture_part("picture-design", cards, must=must)
    problems = ""
    for _ in range(2):
        prompt = fill(
            prompt_name,
            request=run.wish(label),
            problems=problems,
            pictures=pictures,
            photo=" that the client didn't provide" if ids else "",
            **values,
        )
        step = "revise" if prompt_name == "revise" else "idea"
        brief = run.ask(
            prompt,
            llm.OPUS,
            who=label,
            step=step,
            schema=planned(schema, ids),
            images=run.small(cards),
        ).data
        found = fact_problems(run, label, brief["text"])
        wrong, forgotten = found, []
        if ids:
            brief["assets"] = [entry for entry in brief["assets"] if entry["id"] in ids]
            placed = {entry["id"] for entry in brief["assets"]}
            forgotten = [name for name in needed if name not in placed]
            wrong = found + [f'"assets" has no plan for the picture {name}' for name in forgotten]
        if not wrong:
            break
        run.log(f"{label}: brief has problems: {'; '.join(wrong)}")
        about = "the facts and the pictures" if forgotten else "the facts"
        problems = (
            f"\n# Your last brief had problems with {about}\n{bullets(wrong)}\n"
            f"Fix them and keep the idea if you can:\n{brief_text(brief)}\n"
        )
    for name in forgotten:  # the client insists, so the builder has to find a place
        brief["assets"].append({"id": name, "edit": "", "role": "Large and easy to recognize."})
    return {"fact_problems": found, **brief}


def fact_problems(run: Run, name: str, text: list[str]) -> list[str]:
    facts = fill(
        "facts",
        request=run.wish(name),
        text=bullets(text),
        pictures=picture_words(run.cards(name)),
    )
    return run.ask(facts, llm.SONNET, who=name, step="facts", schema=PROBLEMS).data["problems"]


def keep_pictures(needed: list[str]) -> str:
    text = (
        "Pictures that are on the poster stay, unless the client wants one gone or replaced. "
        "Don't add others that nobody asked for."
    )
    if needed:
        text += f" The client sent these for this change, so they must appear: {', '.join(needed)}."
    return text


def tell_brief(run: Run, name: str, brief: dict) -> None:
    shown = ("notebook", "title", "color", "styles")
    run.tell("briefed", name, **{key: brief[key] for key in shown})


def revise(
    run: Run, brief: dict, folder: Path, notes: list[str], version: int
) -> tuple[dict, Path | None]:
    """Changes the brief to what the client said. Also returns the drawing to adapt, if any."""
    schema = brief_schema(len(brief["styles"]), STYLES)["properties"]
    changed = checked_brief(
        run,
        folder.name,
        "revise",
        _object(redraw={"type": "boolean"}, **schema | {"notebook": _pages(1)}),
        needed=run.sent(folder.name),
        persona=card("personas", brief["persona"])[1],
        voice=voice(brief["persona"]),
        brief=brief_text(brief),
        notes=bullets(notes),
        current=" + ".join(brief["styles"]),
        styles=style_catalog(STYLES),
    )
    fresh = changed.pop("redraw")
    brief = {"persona": brief["persona"], **changed}
    (folder / "brief.json").write_text(json.dumps(brief, indent=2, ensure_ascii=False) + "\n")
    tell_brief(run, folder.name, brief)
    return brief, None if fresh else seen(folder, version)


def seen(folder: Path, version: int) -> Path | None:
    """The draft the client was looking at, or else the newest one."""
    if version and (path := folder / f"v{version}.html").exists():
        return path
    return newest(folder)


def newest(folder: Path) -> Path | None:
    return max(folder.glob("v*.html"), key=lambda path: int(path.stem[1:]), default=None)


def build(
    run: Run,
    brief: dict,
    folder: Path,
    notes: list[str] | None = None,
    version: int = 0,
    redraw: bool = True,
) -> dict:
    """Makes the poster. With notes, changes a finished one, starting from that version."""
    notes, draft, finished = notes or [], None, bool(notes)
    while True:
        try:
            done = None
            if notes:
                base = None if redraw else seen(folder, version)
                done = adjust(run, brief, folder, notes, base) if base else None
                if done:
                    brief, draft, notes = done[0], done[2], []
                else:
                    brief, draft = revise(run, brief, folder, notes, version)
            # The client judges a wish. Our own review rarely improved one and took minutes.
            if done and finished:
                result, final = done[1:]
            else:
                said, notes = notes, []
                result, final = produce(run, brief, folder, draft, said, review=not finished)
            run.heed(folder.name)
            break
        except Steered as steered:
            redraw = bool(notes) and redraw or steered.redraw
            notes, version = notes + steered.notes, steered.version or version
    hang(folder, final.stem)
    return result


def hang(folder: Path, version: str) -> None:
    """Makes one draft the finished poster."""
    for suffix in (".html", ".png", ".pdf"):
        shutil.copyfile(folder / f"{version}{suffix}", folder / f"poster{suffix}")


class Easel:
    """Draws one poster and keeps every version of it."""

    def __init__(self, run: Run, brief: dict, folder: Path) -> None:
        self.run, self.brief, self.folder, self.name = run, brief, folder, folder.name
        last = newest(folder)
        self.count = int(last.stem[1:]) if last else 0
        style = style_text(brief["styles"])
        self.system = f"{(PROMPTS / 'builder.md').read_text()}\n# How you must draw it\n{style}\n"
        self.cards = run.cards(self.name)
        self.system += picture_part("picture-build", self.cards)
        self.pictures_from = run.out if self.cards else None
        self.accepted: set[str] = set()

    def show(self, path: Path, html: str) -> poster.Render:
        """Saves a version with the client's pictures in it, renders it and checks it."""
        problems = []
        if self.cards:
            html, problems = assets.place(html, self.run.out)
        path.write_text(html)
        shot = poster.render(path, self.brief["text"])
        if self.cards:
            plan = self.brief.get("assets", [])
            found = problems + picture_issues(self.cards, plan, html, shot.pictures)
            shot.issues = [i for i in shot.issues + found if i not in self.accepted]
        return shot

    def accept(self, base: Path) -> None:
        """Clients may do what they like with their pictures, so nobody undoes it for them."""
        html = base.read_text()
        if self.run.handed_over and assets.used(html):
            shot = poster.render(base, self.brief["text"])
            issues = shot.issues + picture_issues(self.cards, [], html, shot.pictures)
            self.accepted = {issue for issue in issues if issue.startswith("The picture")}

    def keep(self, html: str, **about) -> tuple[Path, poster.Render]:
        self.count += 1
        path = self.folder / f"v{self.count}.html"
        shot = self.show(path, html)
        issues = f", issues: {shot.issues}" if shot.issues else ""
        self.run.log(f"{self.name}: v{self.count}{issues}")
        self.run.tell("drafted", self.name, version=self.count, **about)
        return path, shot

    def draw(self, prompt: str, *images: Path, step: str = "draw", size: int = 0, **about):
        """Asks for a whole file."""
        reply = self.run.ask(
            prompt,
            llm.SONNET,
            who=self.name,
            step=step,
            size=size,
            system=self.system,
            images=images,
        ).text
        html = html_from(reply)
        if html is None:
            raise llm.ModelError(f"no HTML in the builder's reply: {reply[:200]}")
        return self.keep(html, **about)

    def rework(
        self, task: str, old: Path, *images: Path, about: dict | None = None, **values: str
    ) -> tuple[Path, poster.Render] | None:
        """Changes parts of a file. Nothing comes back if it can stay as it is."""
        html, problem = old.read_text(), ""
        values |= {"brief": brief_text(self.brief), "html": html}
        for _ in range(2):
            prompt = fill(task, answer=fill("edits", problem=problem), **values)
            edits = self.run.ask(
                prompt,
                llm.SONNET,
                who=self.name,
                step="change",
                system=self.system,
                images=images,
                schema=EDITS,
            ).data["edits"]
            if not edits:
                return None
            text, problem = apply_edits(html, edits, self.pictures_from)
            if not problem:
                return self.keep(text, **(about or {})) if text != html else None
            self.run.log(f"{self.name}: edits don't fit. {problem}")
            problem = f"\nYour last edits could not be used. {problem}"
        whole = "Reply with the complete corrected file in one ```html block and nothing else."
        return self.draw(
            fill(task, answer=whole, **values),
            *images,
            step="change",
            size=len(html.encode()),
            **(about or {}),
        )


def adjust(
    run: Run, brief: dict, folder: Path, notes: list[str], base: Path
) -> tuple[dict, dict, Path] | None:
    """Makes a small change directly in the file. Nothing comes back if it needs a new plan."""
    about, character = card("personas", brief["persona"])
    name, html, problem = folder.name, base.read_text(), ""
    easel = Easel(run, brief, folder)
    easel.accept(base)
    ids, needed = usable(easel.cards), run.sent(name)
    for _ in range(2):
        prompt = fill(
            "wish",
            name=about["called"],
            persona=character,
            voice=voice(brief["persona"]),
            request=run.wish(name),
            brief=brief_text(brief),
            notes=bullets(notes),
            html=html,
            answer=fill("edits", problem=problem),
            pictures=fill("picture-wish", must=keep_pictures(needed)) if ids else "",
        )
        data = run.ask(
            prompt,
            llm.SONNET,
            who=name,
            step="wish",
            system=easel.system,
            images=(base.with_suffix(".png"), *run.small(easel.cards)),
            schema=planned(WISH, ids),
        ).data
        text, problem = apply_edits(html, data["edits"], easel.pictures_from)
        if not problem and text == html:
            problem = "They change nothing."
        if not problem and sorted(data["text"]) != sorted(brief["text"]):
            problem = " ".join(fact_problems(run, name, data["text"]))
        if not problem and ids:
            data["assets"] = [entry for entry in data["assets"] if entry["id"] in ids]
            placed = {entry["id"] for entry in data["assets"]} & set(assets.used(text))
            if forgotten := [picture for picture in needed if picture not in placed]:
                problem = f"The client sent these pictures to be placed: {', '.join(forgotten)}."
        if not problem:
            break
        run.log(f"{name}: change not used. {problem}")
        problem = f"\nYour last answer could not be used. {problem}"
    else:
        return None

    asked = [f"The client asked for this: {note}" for note in notes]
    changed = ("text", "color", "assets") if ids else ("text", "color")
    brief = brief | {key: data[key] for key in changed}
    brief["on_purpose"] = [*brief["on_purpose"], *asked]
    easel.brief = brief
    path, shot = easel.keep(text, base=int(base.stem[1:]))
    run.tell("reviewed", name, page=data["page"])
    before = base.with_suffix(".png")
    for _ in range(2):
        better = easel.rework(
            "glance", path, before, shot.png, notes=bullets(notes), issues=bullets(shot.issues)
        )
        if better and len(better[1].issues) <= len(shot.issues):
            path, shot = better
        if not better or not shot.issues:
            break
    (folder / "brief.json").write_text(json.dumps(brief, indent=2, ensure_ascii=False) + "\n")
    result = {
        "title": brief["title"],
        "styles": brief["styles"],
        "final": path.stem,
        "versions": easel.count,
        "issues": shot.issues,
        "reviews": [],
    }
    return brief, result, path


def produce(
    run: Run,
    brief: dict,
    folder: Path,
    draft: Path | None,
    notes: list[str],
    review: bool = True,
) -> tuple[dict, Path]:
    """Draws and reviews one poster, starting from a draft if the client's notes allow it."""
    name, text = folder.name, brief_text(brief)
    _, character = card("personas", brief["persona"])
    style = style_text(brief["styles"])
    (folder / "brief.md").write_text(
        f"# {brief['title']}\n\n**Style:** {' + '.join(brief['styles'])}\n\n{text}\n"
    )
    easel = Easel(run, brief, folder)
    # The client's wish becomes a draft of its own.
    asked = {"base": int(draft.stem[1:]) if draft else 0} if notes else {}
    pictures = run.small(easel.cards)

    if draft:
        easel.accept(draft)
        changed = notes and easel.rework(
            "fix", draft, draft.with_suffix(".png"), *pictures, about=asked, fixes=bullets(notes)
        )
        path, shot = changed or (draft, easel.show(draft, draft.read_text()))
    else:
        path, shot = easel.draw(f"# Brief\n{text}", *pictures, **asked)
    # An adapted poster was judged before, so it needs less checking than a new one.
    rounds = min(run.fixes, 1) if draft else run.fixes
    for _ in range(int(not review) if draft else POLISH_ROUNDS):
        better = easel.rework("polish", path, shot.png, issues=bullets(shot.issues))
        if better is None:
            break
        path, shot = better

    previous, reviews = None, []
    for round_ in range(rounds + 1 if review else 0):
        run.tell("reviewing", name)
        look = fill("stranger")
        stranger = run.ask(look, llm.SONNET, who=name, step="stranger", images=(shot.png,)).text
        images = "The only image is the poster."
        if previous:
            images = "The first image is the previous version. The second is the latest."
        prompt = fill(
            "review",
            persona=character,
            voice=voice(brief["persona"]),
            request=run.wish(name),
            brief=text,
            style=style,
            stranger=stranger,
            images=images,
            pictures=picture_part("picture-review", easel.cards),
            next="If you ask for fixes, they are made and you see the poster again."
            if round_ < rounds
            else "This is the last round. The better image becomes the final poster as it is.",
        )
        shots = (previous[1].png, shot.png) if previous else (shot.png,)
        verdict = run.ask(
            prompt, llm.OPUS, who=name, step="review", images=shots, schema=REVIEW
        ).data
        reviews.append({"version": path.stem, "stranger": stranger, **verdict})
        run.log(f"{name}: {path.stem} {'approved' if verdict['approve'] else 'needs fixes'}")
        run.tell("reviewed", name, page=verdict["page"])
        if previous:
            broke = bool(shot.issues) and not previous[1].issues
            repaired = bool(previous[1].issues) and not shot.issues
            if broke or (verdict["better"] == "previous" and not repaired):
                path, shot = previous
                run.log(f"{name}: kept {path.stem}, the change made it worse")
                break
        if round_ == rounds or (verdict["approve"] and not shot.issues):
            break
        fixes = bullets(shot.issues + verdict["fixes"])
        changed = easel.rework("fix", path, shot.png, fixes=fixes)
        if changed is None:
            break
        previous, (path, shot) = (path, shot), changed

    result = {
        "title": brief["title"],
        "styles": brief["styles"],
        "final": path.stem,
        "versions": easel.count,
        "issues": shot.issues,
        "reviews": reviews,
    }
    return result, path


def make(
    request: str,
    out: Path,
    fuse: bool = False,
    fixes: int = FIX_ROUNDS,
    style: str = "",
    audience: str = "",
    ask_client: bool = False,
) -> list[dict]:
    if style and style not in STYLES:
        raise ValueError(f"Unknown style: {style}")
    out.mkdir(parents=True, exist_ok=True)
    run = Run(request.strip(), out, fixes, style=style, audience=audience)
    (out / "request.txt").write_text(run.request + "\n")
    (out / EVENTS).unlink(missing_ok=True)
    run.look()
    if ask_client:
        intake(run)
        run.look()  # the client may have added pictures in the meantime
    run.decide({})
    run._first = {card["id"] for card in assets.cards(out)}
    run.log("researching")
    run.tell("researching")
    findings = run.saved("research.json", lambda: research(run))
    client = {"audience": run.audience, "answers": run.answers}
    (out / CLIENT).write_text(json.dumps(client, ensure_ascii=False) + "\n")
    run.tell("researched", personas=[person["name"] for person in findings["personas"]])

    def finish(brief: dict) -> dict:
        name = brief["persona"]
        try:
            result = run.saved(f"{name}/result.json", lambda: build(run, brief, out / name))
            run.tell("finished", name, version=int(result["final"][1:]))
            return result
        except Exception as error:  # noqa: BLE001 - one failed poster must not lose the other two
            run.log(f"{name}: failed: {error}")
            run.tell("failed", name)
            return {"title": brief["title"], "error": str(error)}
        finally:
            run.quiet(name)

    # Each designer must know the ideas before it, but drawing can start at once.
    briefs, posters = [], []
    with ThreadPoolExecutor(len(findings["personas"])) as pool:
        for person in findings["personas"]:
            name = person["name"]
            if any(b["persona"] == name for b in briefs):
                continue
            run.tell("thinking", name)
            brief = run.saved(
                f"{name}/brief.json", lambda n=name: write_brief(run, n, findings, briefs, fuse)
            )
            tell_brief(run, name, brief)
            run.log(f"{name} ({' + '.join(brief['styles'])}): {brief['title']}. {brief['idea']}")
            briefs.append(brief)
            posters.append(pool.submit(finish, brief))
        results = [done.result() for done in posters]
    write_page(run)
    run.log(f"done, ${run.cost:.2f} at API prices: {out / 'index.html'}")
    return results


def keep_edits(folder: Path) -> dict:
    """Saves the client's own edits as a draft, before another draft takes the poster's place."""
    path = folder / "result.json"
    result = json.loads(path.read_text())
    if (folder / "poster.html").read_bytes() == (folder / f"{result['final']}.html").read_bytes():
        return result
    number = int(newest(folder).stem[1:]) + 1
    for suffix in (".html", ".png", ".pdf"):
        shutil.copyfile(folder / f"poster{suffix}", folder / f"v{number}{suffix}")
    result |= {"final": f"v{number}", "versions": number}
    path.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n")
    record(folder.parent, "edited", folder.name, version=number)
    return result


def choose(folder: Path, version: int) -> None:
    """The client prefers another draft."""
    result = keep_edits(folder)
    hang(folder, f"v{version}")
    result["final"] = f"v{version}"
    (folder / "result.json").write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n")
    record(folder.parent, "chosen", folder.name, version=version)


def reopen(out: Path) -> Run:
    """A finished run, with everything the client said about it."""
    run = Run((out / "request.txt").read_text().strip(), out, handed_over=True)
    if (path := out / CLIENT).exists():
        client = json.loads(path.read_text())
        run.audience, run.answers = client["audience"], client["answers"]
    return run


def change(out: Path, wish_id: str) -> bool:
    """Makes new drafts of finished posters from one line of the steering file."""
    run, lines = reopen(out), json_lines(out / STEERING)
    at = next(i for i, line in enumerate(lines) if line["id"] == wish_id)
    wish = lines[at]
    for line in lines[: at + 1]:
        for name in line["personas"] if line["action"] in {"say", "change"} else []:
            run._notes.setdefault(name, []).append(told(line))
    run.look()
    run.decide({})
    posters = [out / name / "poster.html" for name in wish["personas"]]
    placed = {i for path in posters if path.exists() for i in assets.used(path.read_text())}
    for card_ in assets.cards(out):
        if card_["role"] == "inspire" and card_["id"] in placed:  # only the client places these
            assets.set_role(out, card_["id"], "use")

    def work(name: str) -> bool:
        folder = out / name
        run._read[name] = at + 1
        run._sent[name] = wish.get("asset_ids", [])
        old = (folder / "brief.json").read_text()
        final = 0
        try:
            edited = keep_edits(folder)
            final = int(edited["final"][1:])
            # Someone who looked at the finished poster saw their own edits on it.
            version = final if wish.get("version", 0) in {0, wish.get("final")} else wish["version"]
            redraw = wish.get("redraw", True)
            brief = json.loads(old)
            if brief.get("assets"):  # the client may have taken a picture off by hand
                left = assets.used((folder / f"v{version}.html").read_text())
                brief["assets"] = [entry for entry in brief["assets"] if entry["id"] in left]
            result = build(run, brief, folder, [told(wish)], version, redraw)
            (folder / "result.json").write_text(
                json.dumps(result, indent=2, ensure_ascii=False) + "\n"
            )
            run.tell("finished", name, version=int(result["final"][1:]))
            return True
        except Exception as error:  # noqa: BLE001 - the poster stays as it was, and the client is told
            run.log(f"{name}: change failed: {error}")
            (folder / "brief.json").write_text(old)
            run.tell("finished", name, **({"version": final} if final else {}))
            chat(out, STUDIO, "That change did not work. Your poster is as it was.", to=name)
            return False
        finally:
            run.quiet(name)

    with ThreadPoolExecutor(len(wish["personas"])) as pool:
        return all(pool.map(work, wish["personas"]))


def converse(out: Path, message_id: str) -> None:
    """Answers one chat message, and says if it asks for a change."""
    lines = json_lines(out / CHAT)
    at = next(i for i, line in enumerate(lines) if line["id"] == message_id)
    message, who = lines[at], lines[at]["to"]
    run, poster_now, images = reopen(out), "Not started yet.", ()
    run.look(message.get("asset_ids", []))
    cards = run.cards(who)
    sent = [card for card in cards if card["id"] in message.get("asset_ids", [])]
    if who:
        about, character = card("personas", who)
        character = f"Your name is {about['called']}. {character}"
        tone = about["voice"]
        acting = "say what you are about to do. It isn't done yet."
        if (path := out / who / "brief.json").exists():
            brief = json.loads(path.read_text())
            pages = [f"{page['heading']}: {page['text']}" for page in brief.get("notebook", [])]
            poster_now = f"{brief_text(brief)}\n\nWhat you told the client:\n{bullets(pages)}"
        shot = out / who / f"v{message.get('about', 0)}.png"
        if shot.exists():
            images = (shot,)
            poster_now += "\n\nThe image is the draft the client is looking at."
    else:
        character = "You run a small poster studio. Three designers each make a poster."
        tone = "friendly, brief and practical."
        acting = "ask whose poster should change. Buttons with the names appear below your reply."
        titles = [
            f"{path.parent.name}: {json.loads(path.read_text())['idea']}"
            for path in sorted(out.glob("*/brief.json"))
        ]
        poster_now = f"The posters:\n{bullets(titles)}"
    earlier = [line for line in lines[:at] if line["to"] == who][-10:]
    said = [f"{'Client' if x['who'] == 'you' else 'You'}: {told(x)}" for x in earlier]
    with_it = "The client sent no picture with this message."
    if sent:
        with_it = (
            f"With this message the client sent: {', '.join(card['id'] for card in sent)}. "
            "You see them attached in this order, after any draft of the poster."
        )
    prompt = fill(
        "talk",
        persona=character,
        request=run.wish(who),
        poster=poster_now,
        thread="\n".join(said) or "Nothing yet.",
        message=message["text"] or "(Only pictures, no words.)",
        voice=tone,
        acting=acting,
        pictures=picture_part("picture-talk", cards, sent=with_it),
    )
    roles = _picture_roles([card["id"] for card in cards])
    schema = _object(pictures=roles, **TALK["properties"]) if cards else TALK
    data = run.ask(prompt, llm.SONNET, schema=schema, images=(*images, *run.small(sent))).data
    wanted = data["change"] and bool(data["note"].strip())
    about_pictures = {}
    if wanted and cards:
        known = {card["id"]: card["role"] for card in cards}
        about_pictures = {p["id"]: p["role"] for p in data["pictures"] if p["id"] in known}
        for name, role in about_pictures.items():
            if role != known[name]:
                assets.set_role(out, name, role)
        # The designers get what came with the wish, also if the answer forgot to list it.
        about_pictures = dict.fromkeys(card["id"] for card in sent) | about_pictures
    chat(
        out,
        who or STUDIO,
        data["reply"],
        to=who,
        re=message_id,
        change=wanted,
        note=data["note"] if wanted else "",
        redraw=data["redraw"],
        **({"asset_ids": list(about_pictures)} if about_pictures else {}),
    )


def remix(
    source: Path, styles: list[str], other: Path | None = None, fixes: int = FIX_ROUNDS
) -> dict:
    """Makes a new poster next to an existing one: restyled, fused, or crossed with another."""
    parents = [source.resolve()] + ([other.resolve()] if other else [])
    folder = parents[0].parent
    if any(parent.parent != folder for parent in parents):
        raise ValueError("Both posters must come from the same request.")
    run = Run((folder / "request.txt").read_text().strip(), folder, fixes)
    briefs = [json.loads((parent / "brief.json").read_text()) for parent in parents]

    task = "Keep the idea of this poster and make it again in a new way of drawing."
    if other:
        task = (
            "Cross these two posters. Find the one new idea that neither could have had alone, "
            "with something essential from each. Don't place their pictures side by side."
        )
    if styles:
        style, schema = style_text(styles), brief_schema(len(styles), styles)
    else:
        both = list(dict.fromkeys(style for brief in briefs for style in brief["styles"]))[:2]
        styles, style, schema = both, style_text(both), brief_schema(len(both), both)
    planned_before = {entry["id"] for brief in briefs for entry in brief.get("assets", [])}
    name = "-x-".join(parent.name for parent in parents) + "--" + "+".join(styles)

    def direct() -> dict:
        brief = checked_brief(
            run,
            name,
            "remix",
            schema,
            needed=[i for i in usable(run.cards(name)) if i in planned_before],
            persona=card("personas", briefs[0]["persona"])[1],
            sources="\n\n".join(f"## {b['title']}\n{brief_text(b)}" for b in briefs),
            task=task,
            style=style,
        )
        # The order matters in a fusion, and the user chose it.
        return {"persona": briefs[0]["persona"], **brief, "styles": styles}

    brief = run.saved(f"{name}/brief.json", direct)
    run.log(f"{name}: {brief['title']}. {brief['idea']}")
    result = run.saved(f"{name}/result.json", lambda: build(run, brief, folder / name))
    write_page(run)
    run.log(f"{name}: done, ${run.cost:.2f} at API prices")
    return result


def write_page(run: Run) -> None:
    """Shows every finished poster for this request, remixes included."""
    cards = ""
    for path in sorted(run.out.glob("*/result.json"), key=lambda p: p.stat().st_mtime):
        result, name = json.loads(path.read_text()), escape(path.parent.name)
        links = " ".join(
            f"<a href='{name}/poster.{kind}'>{kind.upper()}</a>" for kind in ("html", "pdf", "png")
        )
        cards += (
            f"<figure><img src='{name}/poster.png' alt=''><figcaption>{escape(result['title'])}"
            f"<br>{' + '.join(result['styles'])}<br>{links}</figcaption></figure>"
        )
    (run.out / "index.html").write_text(
        "<!doctype html><meta charset=utf-8><title>sloppypic</title><style>"
        "body{margin:32px;background:#777;color:#fff;font:16px/1.5 sans-serif}a{color:#fff}"
        "main{display:grid;grid-template-columns:repeat(3,1fr);gap:24px}figure{margin:0}"
        "img{width:100%;display:block}"
        f"</style><p>{escape(run.request)}</p><main>{cards}</main>\n"
    )
