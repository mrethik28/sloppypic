"""Request in, three finished posters out."""

import json
import re
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from . import llm, poster

PROMPTS = Path(__file__).parent.parent / "prompts"
PERSONAS = sorted(path.stem for path in (PROMPTS / "personas").glob("*.md"))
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
    considered=_texts("the eight ideas, one line each"),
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


def persona(name: str) -> tuple[dict[str, str], str]:
    _, head, body = (PROMPTS / "personas" / f"{name}.md").read_text().split("---\n", 2)
    return dict(line.split(": ", 1) for line in head.strip().splitlines()), body.strip()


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


@dataclass
class Run:
    request: str
    out: Path
    cost: float = 0.0
    started: float = field(default_factory=time.monotonic)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def log(self, message: str) -> None:
        minutes, seconds = divmod(int(time.monotonic() - self.started), 60)
        print(f"[{self.out.name} {minutes}:{seconds:02}] {message}", flush=True)

    def ask(self, prompt: str, model: str, **options) -> llm.Reply:
        try:
            reply = llm.ask(prompt, model, **options)
        except llm.ModelError as error:
            self.log(f"retrying after: {error}")
            reply = llm.ask(prompt, model, **options)
        with self._lock:
            self.cost += reply.cost
        return reply

    def saved(self, name: str, make: Callable[[], dict]) -> dict:
        """Reuses a finished step, so an interrupted run continues where it stopped."""
        path = self.out / name
        if path.exists():
            return json.loads(path.read_text())
        data = make()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
        return data


def research(run: Run) -> dict:
    people = []
    for name in PERSONAS:
        about, _ = persona(name)
        people.append(f"{name}: suits {about['suits']}. Avoid for {about['avoid']}.")
    prompt = fill("research", request=run.request, persona_list=bullets(people))
    return run.ask(prompt, llm.OPUS, schema=RESEARCH, web=True).data


def write_brief(run: Run, name: str, findings: dict, taken: list[dict]) -> dict:
    ideas = [
        f"{b['title']}: {b['idea']} Shows: {b['visual']} Colors: {', '.join(b['color'])}. "
        f"Type: {b['type']}"
        for b in taken
    ]
    shared = {key: value for key, value in findings.items() if key != "personas"}
    problems = ""
    for _ in range(2):
        prompt = fill(
            "taste",
            persona=persona(name)[1],
            request=run.request,
            research=json.dumps(shared, indent=2, ensure_ascii=False),
            taken=bullets(ideas),
            problems=problems,
        )
        brief = run.ask(prompt, llm.OPUS, schema=BRIEF).data
        facts = fill("facts", request=run.request, text=bullets(brief["text"]))
        found = run.ask(facts, llm.SONNET, schema=PROBLEMS).data["problems"]
        if not found:
            break
        run.log(f"{name}: brief has fact problems: {'; '.join(found)}")
        problems = (
            f"\n# Your last brief had problems with the facts\n{bullets(found)}\n"
            f"Fix them and keep the idea if you can:\n{brief_text(brief)}\n"
        )
    return {"persona": name, "fact_problems": found, **brief}


def build(run: Run, brief: dict, folder: Path) -> dict:
    name, text = brief["persona"], brief_text(brief)
    _, character = persona(name)
    (folder / "brief.md").write_text(f"# {brief['title']}\n\n{text}\n")
    system = (PROMPTS / "builder.md").read_text()
    count = 0

    def draw(prompt: str, *images: Path) -> tuple[Path, poster.Render] | None:
        nonlocal count
        reply = run.ask(prompt, llm.SONNET, system=system, images=images).text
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
        return path, shot

    path, shot = draw(f"# Brief\n{text}")
    for _ in range(POLISH_ROUNDS):
        prompt = fill("polish", brief=text, issues=bullets(shot.issues), html=path.read_text())
        better = draw(prompt, shot.png)
        if better is None:
            break
        path, shot = better

    previous, reviews = None, []
    for round_ in range(FIX_ROUNDS + 1):
        stranger = run.ask(fill("stranger"), llm.SONNET, images=(shot.png,)).text
        images = "The only image is the poster."
        if previous:
            images = "The first image is the previous version. The second is the latest."
        prompt = fill(
            "review",
            persona=character,
            request=run.request,
            brief=text,
            stranger=stranger,
            images=images,
        )
        shots = (previous[1].png, shot.png) if previous else (shot.png,)
        verdict = run.ask(prompt, llm.OPUS, images=shots, schema=REVIEW).data
        reviews.append({"version": path.stem, "stranger": stranger, **verdict})
        run.log(f"{name}: {path.stem} {'approved' if verdict['approve'] else 'needs fixes'}")
        if previous:
            broke = bool(shot.issues) and not previous[1].issues
            repaired = bool(previous[1].issues) and not shot.issues
            if broke or (verdict["better"] == "previous" and not repaired):
                path, shot = previous
                run.log(f"{name}: kept {path.stem}, the change made it worse")
                break
        if round_ == FIX_ROUNDS or (verdict["approve"] and not shot.issues):
            break
        fixes = bullets(shot.issues + verdict["fixes"])
        changed = draw(fill("fix", brief=text, fixes=fixes, html=path.read_text()), shot.png)
        if changed is None:
            break
        previous, (path, shot) = (path, shot), changed

    for suffix in (".html", ".png", ".pdf"):
        (folder / f"poster{suffix}").write_bytes(path.with_suffix(suffix).read_bytes())
    return {
        "persona": name,
        "title": brief["title"],
        "final": path.stem,
        "versions": count,
        "issues": shot.issues,
        "reviews": reviews,
    }


def make(request: str, out: Path) -> list[dict]:
    out.mkdir(parents=True, exist_ok=True)
    run = Run(request.strip(), out)
    run.log("researching")
    findings = run.saved("research.json", lambda: research(run))

    briefs = []
    for person in findings["personas"]:
        name = person["name"]
        if any(b["persona"] == name for b in briefs):
            continue
        brief = run.saved(
            f"{name}/brief.json", lambda n=name: write_brief(run, n, findings, briefs)
        )
        run.log(f"{name}: {brief['title']}. {brief['idea']}")
        briefs.append(brief)

    def finish(brief: dict) -> dict:
        name = brief["persona"]
        try:
            return run.saved(f"{name}/result.json", lambda: build(run, brief, out / name))
        except Exception as error:  # noqa: BLE001 - one failed poster must not lose the other two
            run.log(f"{name}: failed: {error}")
            return {"persona": name, "title": brief["title"], "error": str(error)}

    with ThreadPoolExecutor(len(briefs)) as pool:
        results = list(pool.map(finish, briefs))
    write_page(run, results)
    run.log(f"done, ${run.cost:.2f} at API prices: {out / 'index.html'}")
    return results


def write_page(run: Run, results: list[dict]) -> None:
    from html import escape

    cards = "".join(
        f"<figure><img src='{r['persona']}/poster.png' alt=''><figcaption>{escape(r['title'])}"
        f"<br><a href='{r['persona']}/poster.html'>HTML</a> "
        f"<a href='{r['persona']}/poster.pdf'>PDF</a> <a href='{r['persona']}/poster.png'>PNG</a>"
        "</figcaption></figure>"
        for r in results
        if "error" not in r
    )
    (run.out / "index.html").write_text(
        "<!doctype html><meta charset=utf-8><title>sloppypic</title><style>"
        "body{margin:32px;background:#777;color:#fff;font:16px/1.5 sans-serif}a{color:#fff}"
        "main{display:flex;gap:24px}figure{margin:0;flex:1}img{width:100%;display:block}"
        f"</style><p>{escape(run.request)}</p><main>{cards}</main>\n"
    )
