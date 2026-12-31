"""Request in, three finished posters out. Then remix any of them."""

import json
import re
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from html import escape
from pathlib import Path

from . import llm, poster

PROMPTS = Path(__file__).parent.parent / "prompts"
PERSONAS = sorted(path.stem for path in (PROMPTS / "personas").glob("*.md"))
STYLES = sorted(path.stem for path in (PROMPTS / "styles").glob("*.md"))
EVENTS = "events.jsonl"
STEERING = "steering.jsonl"
TEAM = "team"  # a steering line for every designer
LIVE = "live"  # a folder with what each designer is writing right now
HOST = "host"  # speaks with the client before the designers start
ANSWERS = "answers.json"
ANSWER_LIMIT = 300  # seconds the host waits for answers
PAUSE_LIMIT = 180  # seconds a stopped designer waits before carrying on
POLISH_ROUNDS = 2
FIX_ROUNDS = 2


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
)


def fill(name: str, **values: str) -> str:
    template = (PROMPTS / f"{name}.md").read_text()
    # One pass, so braces inside a value are never treated as another placeholder.
    return re.sub(r"\{(\w+)\}", lambda m: values.get(m[1], m[0]), template)


def card(kind: str, name: str) -> tuple[dict[str, str], str]:
    """A persona or style: what it suits, and its text."""
    _, head, body = (PROMPTS / kind / f"{name}.md").read_text().split("---\n", 2)
    return dict(line.split(": ", 1) for line in head.strip().splitlines()), body.strip()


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


def bullets(items: list[str]) -> str:
    return "\n".join(f"- {item}" for item in items) or "None."


def brief_text(brief: dict) -> str:
    return "\n\n".join(
        [
            f"**Idea:** {brief['idea']}",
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

    def __init__(self, notes: list[str]) -> None:
        super().__init__("; ".join(notes))
        self.notes = notes


@dataclass
class Run:
    request: str
    out: Path
    fixes: int = FIX_ROUNDS
    images: list[Path] = field(default_factory=list)
    style: str = ""
    audience: str = ""
    answers: list[dict] = field(default_factory=list)
    cost: float = 0.0
    started: float = field(default_factory=time.monotonic)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _notes: dict[str, list[str]] = field(default_factory=dict)
    _read: dict[str, int] = field(default_factory=dict)

    def log(self, message: str) -> None:
        minutes, seconds = divmod(int(time.monotonic() - self.started), 60)
        print(f"[{self.out.name} {minutes}:{seconds:02}] {message}", flush=True)

    def tell(self, kind: str, persona: str = "", **data) -> None:
        """Records a step for anyone watching the run."""
        line = json.dumps({"kind": kind, "persona": persona, **data}, ensure_ascii=False)
        with self._lock, (self.out / EVENTS).open("a") as file:
            file.write(line + "\n")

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
        notes, paused, told = [], False, False
        deadline = time.monotonic() + PAUSE_LIMIT
        while True:
            for line in self._unread(who, mark=True):
                paused = line["action"] == "pause"
                if line["action"] == "say":
                    notes.append(line["text"])
                    self.tell("steered", who, id=line["id"], text=line["text"], to=line["personas"])
            late = time.monotonic() > deadline
            if not paused or late:
                break
            if not told:
                self.quiet(who)
                self.tell("paused", who)
                told = True
            time.sleep(0.3)
        if notes:
            self._notes.setdefault(who, []).extend(notes)
            raise Steered(notes)
        if told:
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
    if run.images:
        chosen.append("The attached images are the client's references.")

    def ask() -> dict:
        while True:
            prompt = fill("intake", request=run.wish(HOST), chosen=bullets(chosen))
            images = tuple(run.images)
            try:
                return run.ask(
                    prompt, llm.SONNET, who=HOST, step="intake", schema=INTAKE, images=images
                ).data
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
    run.tell("asked", HOST, questions=questions, audience=run.audience)
    if questions:
        how = wait_for_answers(run, questions)
        run.tell("answered", HOST, how=how, answers=run.answers)
    run.pass_on(HOST, TEAM)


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
    prompt = fill("research", request=run.wish(TEAM), persona_list=bullets(people))
    if run.style:
        prompt += (
            f"\n# Client's chosen style\nThe client explicitly chose {run.style}. "
            "Every designer must use this style; only their ideas should differ.\n"
        )
    if run.images:
        prompt += (
            "\n# Reference images\nThe attached images are client references. "
            "Describe useful visual facts from them; do not assume they are layouts to copy.\n"
        )
    images = tuple(run.images)
    found = run.ask(
        prompt, llm.OPUS, who=TEAM, step="research", schema=RESEARCH, web=True, images=images
    ).data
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
        f"Type: {b['type']}"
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


def checked_brief(run: Run, label: str, prompt_name: str, schema: dict, **values: str) -> dict:
    """Asks for a brief, and once more if its text gets the client's facts wrong."""
    problems = ""
    for _ in range(2):
        prompt = fill(prompt_name, request=run.wish(label), problems=problems, **values)
        step = "revise" if prompt_name == "revise" else "idea"
        brief = run.ask(prompt, llm.OPUS, who=label, step=step, schema=schema).data
        facts = fill("facts", request=run.wish(label), text=bullets(brief["text"]))
        found = run.ask(facts, llm.SONNET, who=label, step="facts", schema=PROBLEMS).data[
            "problems"
        ]
        if not found:
            break
        run.log(f"{label}: brief has fact problems: {'; '.join(found)}")
        problems = (
            f"\n# Your last brief had problems with the facts\n{bullets(found)}\n"
            f"Fix them and keep the idea if you can:\n{brief_text(brief)}\n"
        )
    return {"fact_problems": found, **brief}


def tell_brief(run: Run, name: str, brief: dict, revised: bool = False) -> None:
    shown = ("considered", "title", "idea", "color", "type", "styles")
    run.tell("briefed", name, revised=revised, **{key: brief[key] for key in shown})


def revise(run: Run, brief: dict, folder: Path, notes: list[str]) -> tuple[dict, Path | None]:
    """Changes the brief to what the client said. Also returns the drawing to adapt, if any."""
    schema = brief_schema(len(brief["styles"]), STYLES)["properties"]
    changed = checked_brief(
        run,
        folder.name,
        "revise",
        _object(redraw={"type": "boolean"}, **schema),
        persona=card("personas", brief["persona"])[1],
        brief=brief_text(brief),
        notes=bullets(notes),
        current=" + ".join(brief["styles"]),
        styles=style_catalog(STYLES),
    )
    redraw = changed.pop("redraw")
    brief = {"persona": brief["persona"], **changed}
    (folder / "brief.json").write_text(json.dumps(brief, indent=2, ensure_ascii=False) + "\n")
    tell_brief(run, folder.name, brief, revised=True)
    # The client was looking at the newest draft.
    drafts = sorted(folder.glob("v*.html"), key=lambda path: int(path.stem[1:]))
    return brief, None if redraw or not drafts else drafts[-1]


def build(run: Run, brief: dict, folder: Path) -> dict:
    notes: list[str] = []
    draft = None
    while True:
        try:
            if notes:
                brief, draft = revise(run, brief, folder, notes)
            said, notes = notes, []
            result, final = produce(run, brief, folder, draft, said)
            run.heed(folder.name)
            break
        except Steered as steered:
            notes = notes + steered.notes
    for suffix in (".html", ".png", ".pdf"):
        (folder / f"poster{suffix}").write_bytes(final.with_suffix(suffix).read_bytes())
    return result


def produce(
    run: Run, brief: dict, folder: Path, draft: Path | None, notes: list[str]
) -> tuple[dict, Path]:
    """Draws and reviews one poster, starting from a draft if the client's notes allow it."""
    name, text = folder.name, brief_text(brief)
    _, character = card("personas", brief["persona"])
    style = style_text(brief["styles"])
    (folder / "brief.md").write_text(
        f"# {brief['title']}\n\n**Style:** {' + '.join(brief['styles'])}\n\n{text}\n"
    )
    system = f"{(PROMPTS / 'builder.md').read_text()}\n# How you must draw it\n{style}\n"
    count = len(list(folder.glob("v*.html")))

    def draw(
        prompt: str, *images: Path, old: Path | None = None
    ) -> tuple[Path, poster.Render] | None:
        nonlocal count
        step, size = ("change", old.stat().st_size) if old else ("draw", 0)
        reply = run.ask(
            prompt, llm.SONNET, who=name, step=step, size=size, system=system, images=images
        ).text
        html = html_from(reply)
        if html is None:
            if reply.strip().strip(".").upper() == "DONE":
                return None
            raise llm.ModelError(f"no HTML in the builder's reply: {reply[:200]}")
        count += 1
        path = folder / f"v{count}.html"
        path.write_text(html)
        shot = poster.render(path, brief["text"])
        run.log(f"{name}: v{count}" + (f", issues: {shot.issues}" if shot.issues else ""))
        run.tell("drafted", name, version=count)
        return path, shot

    if draft:
        fixes = fill("fix", brief=text, fixes=bullets(notes), html=draft.read_text())
        path, shot = draw(fixes, draft.with_suffix(".png"), old=draft) or (
            draft,
            poster.render(draft, brief["text"]),
        )
    else:
        path, shot = draw(f"# Brief\n{text}")
    for _ in range(1 if draft else POLISH_ROUNDS):
        prompt = fill("polish", brief=text, issues=bullets(shot.issues), html=path.read_text())
        better = draw(prompt, shot.png, old=path)
        if better is None:
            break
        path, shot = better

    previous, reviews = None, []
    for round_ in range(run.fixes + 1):
        run.tell("reviewing", name)
        look = fill("stranger")
        stranger = run.ask(look, llm.SONNET, who=name, step="stranger", images=(shot.png,)).text
        images = "The only image is the poster."
        if previous:
            images = "The first image is the previous version. The second is the latest."
        prompt = fill(
            "review",
            persona=character,
            request=run.wish(name),
            brief=text,
            style=style,
            stranger=stranger,
            images=images,
        )
        shots = (previous[1].png, shot.png) if previous else (shot.png,)
        verdict = run.ask(
            prompt, llm.OPUS, who=name, step="review", images=shots, schema=REVIEW
        ).data
        reviews.append({"version": path.stem, "stranger": stranger, **verdict})
        run.log(f"{name}: {path.stem} {'approved' if verdict['approve'] else 'needs fixes'}")
        run.tell("reviewed", name, approve=verdict["approve"], fixes=verdict["fixes"])
        if previous:
            broke = bool(shot.issues) and not previous[1].issues
            repaired = bool(previous[1].issues) and not shot.issues
            if broke or (verdict["better"] == "previous" and not repaired):
                path, shot = previous
                run.log(f"{name}: kept {path.stem}, the change made it worse")
                run.tell("kept", name, version=int(path.stem[1:]))
                break
        if round_ == run.fixes or (verdict["approve"] and not shot.issues):
            break
        fixes = bullets(shot.issues + verdict["fixes"])
        changed = draw(
            fill("fix", brief=text, fixes=fixes, html=path.read_text()), shot.png, old=path
        )
        if changed is None:
            break
        previous, (path, shot) = (path, shot), changed

    result = {
        "title": brief["title"],
        "styles": brief["styles"],
        "final": path.stem,
        "versions": count,
        "issues": shot.issues,
        "reviews": reviews,
    }
    return result, path


def make(
    request: str,
    out: Path,
    fuse: bool = False,
    fixes: int = FIX_ROUNDS,
    images: list[Path] | None = None,
    style: str = "",
    audience: str = "",
    ask_client: bool = False,
) -> list[dict]:
    if style and style not in STYLES:
        raise ValueError(f"Unknown style: {style}")
    out.mkdir(parents=True, exist_ok=True)
    run = Run(
        request.strip(), out, fixes, images=list(images or []), style=style, audience=audience
    )
    (out / "request.txt").write_text(run.request + "\n")
    (out / EVENTS).unlink(missing_ok=True)
    if ask_client:
        intake(run)
    run.log("researching")
    run.tell("researching")
    findings = run.saved("research.json", lambda: research(run))
    run.tell("researched", personas=findings["personas"], cliches=findings["cliches"][:3])

    def finish(brief: dict) -> dict:
        name = brief["persona"]
        try:
            result = run.saved(f"{name}/result.json", lambda: build(run, brief, out / name))
            run.tell("finished", name)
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
    name = "-x-".join(parent.name for parent in parents) + "--" + "+".join(styles)

    def direct() -> dict:
        brief = checked_brief(
            run,
            name,
            "remix",
            schema,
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
