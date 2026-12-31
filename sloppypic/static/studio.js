(() => {
  "use strict";

  const POLL = 2000;
  const PAUSE = 2200; // time to read one message before the next appears
  const STEPS = ["idea", "draw", "review"];
  const NOTES = {
    waiting: "Waiting for a turn",
    idea: "Thinking of ideas",
    draw: "Drawing",
    review: "Checking the draft",
    failed: "This poster did not finish",
  };
  const $ = (id) => document.getElementById(id);
  const root = $("studio");
  const thread = $("thread");
  const typing = $("typing");
  const status = $("status");
  const notice = $("notice");
  const crew = new Map(
    [...document.querySelectorAll("template[data-designer]")].map((template) => [
      template.dataset.designer,
      { name: template.dataset.name, face: () => template.content.firstElementChild.cloneNode(true) },
    ]),
  );
  const easels = new Map();
  let project = null;
  let shown = 0;
  let first = true;
  let revealing = false;
  let timer = 0;

  // Steering controls
  const csrf = document.querySelector('meta[name="csrf-token"]').content;
  const steer = $("steer");
  const note = $("note");
  const target = $("target");
  const pause = $("pause");
  const steerError = $("steer-error");
  const asked = new Map(); // designers told to stop or go, until the pipeline confirms it

  const isRunning = () => ["queued", "running"].includes(project.status);

  function make(tag, className, text) {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text) element.textContent = text;
    return element;
  }

  // Conversation

  function bubble(line) {
    if (line.who === "you") {
      const box = make("div", "bubble you");
      const to = crew.get(line.to)?.name || "everyone";
      box.append(make("small", "", `To ${to}`), make("p", "", line.text));
      return box;
    }
    const person = crew.get(line.who);
    const row = make("div", `line ${person ? line.who : "note"}`);
    if (person) row.append(person.face());
    const box = make("div", "bubble");
    if (person) box.append(make("p", "speaker", person.name));
    if (line.title) box.append(make("p", "idea-title", line.title));
    box.append(make("p", "", line.text));
    if (line.items) {
      const list = make("ul");
      for (const item of line.items) list.append(make("li", "", item));
      box.append(list);
    }
    if (line.colors) {
      const list = make("ul", "swatches");
      for (const color of line.colors) {
        const item = make("li");
        const chip = make("span", "chip");
        chip.style.background = color.hex;
        item.append(chip, make("span", "", color.job || color.hex));
        list.append(item);
      }
      box.append(list);
    }
    if (line.draft) {
      const image = make("img", "draft");
      image.src = `${root.dataset.files}${line.who}/v${line.draft}.png`;
      image.alt = `Draft ${line.draft} by ${person.name}`;
      image.loading = "lazy";
      box.append(image);
    }
    row.append(box);
    return row;
  }

  function add(line, animate) {
    const talk = thread.parentElement;
    const atEnd = talk.scrollHeight - talk.scrollTop - talk.clientHeight < 160;
    const row = bubble(line);
    if (thread.lastElementChild?.classList.contains(line.who)) row.classList.add("follow");
    if (animate) row.classList.add("enter");
    thread.append(row);
    if (atEnd) talk.scrollTop = talk.scrollHeight;
  }

  // New messages arrive in groups. They appear one by one, at reading speed.
  function reveal() {
    // The client's own note, and a designer's stop, must not wait behind older messages.
    const urgent = project.messages.findLastIndex((line) => line.who === "you" || line.now);
    while (shown <= urgent) {
      add(project.messages[shown], true);
      shown += 1;
    }
    if (shown >= project.messages.length) {
      revealing = false;
      showTyping();
      return;
    }
    revealing = true;
    add(project.messages[shown], true);
    shown += 1;
    showTyping();
    window.setTimeout(reveal, PAUSE);
  }

  function working() {
    if (!isRunning() || project.paused) return [];
    const next = project.messages[shown];
    if (next) return crew.has(next.who) ? [next.who] : [];
    if (!project.team.length) return [...crew.keys()];
    return project.team.filter((p) => STEPS.includes(p.stage) && !p.paused).map((p) => p.id);
  }

  function showTyping() {
    const people = working();
    const key = people.join();
    typing.hidden = !people.length;
    if (typing.dataset.key === key) return;
    typing.dataset.key = key;
    typing.replaceChildren(...people.map((id) => crew.get(id).face()));
    const dots = make("span", "dots");
    dots.append(make("i"), make("i"), make("i"));
    const names = people.map((id) => crew.get(id).name);
    const text = project.team.length
      ? `${new Intl.ListFormat("en").format(names)} ${names.length > 1 ? "are" : "is"} thinking`
      : "The designers are reading your request";
    typing.append(dots, make("span", "typing-text", text));
  }

  // Posters

  function easelFor(id) {
    if (easels.has(id)) return easels.get(id);
    const element = $("easel").content.firstElementChild.cloneNode(true);
    const person = crew.get(id);
    element.classList.add(id);
    element.querySelector(".easel-top").prepend(person.face());
    element.querySelector("h2").textContent = person.name;
    element.querySelector(".stop").addEventListener("click", () => {
      target.value = id;
      if (!isPaused(id)) command("pause");
      else showSteer();
      note.focus();
    });
    $("easels").append(element);
    easels.set(id, element);
    return element;
  }

  function hang(sheet, url, alt, href) {
    const old = sheet.querySelector("img");
    if (old?.getAttribute("src") === url) return;
    const image = make("img");
    image.src = url;
    image.alt = alt;
    if (href) {
      const link = make("a");
      link.href = href;
      link.append(image);
      sheet.replaceChildren(link);
    } else sheet.replaceChildren(image);
  }

  function drawEasel(member) {
    const element = easelFor(member.id);
    const poster = project.posters.find((p) => p.name === member.id);
    const done = Boolean(poster);
    const running = isRunning();
    const stage = done ? "done" : running || member.stage === "failed" ? member.stage : "failed";
    element.dataset.stage = stage;
    element.classList.toggle("paused", running && isPaused(member.id));
    const stop = element.querySelector(".stop");
    stop.hidden = !running || !STEPS.includes(stage);
    stop.textContent = isPaused(member.id) ? "Stopped. Tell me more" : "Stop and steer";
    const title = poster?.title || member.title || "";
    const styles = poster?.styles || member.styles || [];
    element.querySelector(".easel-title strong").textContent = title;
    element.querySelector(".easel-title span").textContent = styles.join(" + ");
    const at = STEPS.indexOf(stage);
    [...element.querySelectorAll(".steps li")].forEach((step, index) => {
      step.classList.toggle("past", done || index < at);
      if (index === at) step.setAttribute("aria-current", "step");
      else step.removeAttribute("aria-current");
    });
    const sheet = element.querySelector(".sheet");
    if (poster?.files.png) hang(sheet, poster.files.png, title, poster.files.png);
    else if (member.draft) {
      const url = `${root.dataset.files}${member.id}/v${member.draft}.png`;
      hang(sheet, url, `Draft ${member.draft}: ${title}`);
    } else sheet.querySelector(".sheet-note").textContent = NOTES[stage] || "";
    const links = element.querySelector(".easel-links");
    if (!poster || links.childElementCount) return;
    const edit = make("a", "button", "Edit");
    edit.href = poster.edit_url;
    links.append(edit);
    for (const kind of ["png", "pdf", "html"]) {
      if (!poster.files[kind]) continue;
      const link = make("a", "", kind.toUpperCase());
      link.href = poster.files[kind];
      link.download = `${title}.${kind}`;
      links.append(link);
    }
  }

  // Steering

  const said = (id) => (id === "team" ? project.paused : project.team.find((p) => p.id === id)?.paused);

  // "Everyone" counts as stopped when nobody is working.
  function isPaused(id) {
    if (asked.has(id)) return asked.get(id);
    if (id !== "team" || !project.team.length) return Boolean(said(id));
    const working = project.team.filter((p) => STEPS.includes(p.stage));
    return working.length > 0 && working.every((p) => isPaused(p.id));
  }

  function showSteer() {
    steer.hidden = !isRunning();
    if (steer.hidden) return;
    const working = project.team.filter((p) => !["done", "failed"].includes(p.stage));
    const ids = ["team", ...working.map((p) => p.id)];
    if ([...target.options].map((option) => option.value).join() !== ids.join()) {
      const before = target.value;
      target.replaceChildren(
        ...ids.map((id) => new Option(crew.get(id)?.name || "Everyone", id)),
      );
      target.value = ids.includes(before) ? before : "team";
    }
    const stopped = isPaused(target.value);
    pause.textContent = stopped ? "Carry on" : "Stop";
    note.placeholder = stopped ? "What should change?" : "Change their course…";
    $("say").disabled = !note.value.trim();
  }

  async function command(action, text = "") {
    const persona = target.value;
    steerError.hidden = true;
    if (persona === "team") project.team.forEach((p) => asked.set(p.id, action === "pause"));
    asked.set(persona, action === "pause");
    project.team.forEach(drawEasel);
    showSteer();
    try {
      const response = await fetch(`${root.dataset.url}/steer`, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf },
        body: JSON.stringify({ persona, action, text }),
      });
      if (!response.ok) {
        const body = await response.json().catch(() => ({}));
        throw new Error(typeof body.detail === "string" ? body.detail : "The note was not sent.");
      }
      window.clearTimeout(timer);
      timer = window.setTimeout(load, 1000);
      return true;
    } catch (error) {
      asked.clear();
      steerError.textContent = error.message;
      steerError.hidden = false;
      return false;
    }
  }

  function settle() {
    // Once the pipeline reports the same state, its word counts again.
    for (const [id, paused] of asked) {
      const member = project.team.find((p) => p.id === id);
      const over = member && ["done", "failed"].includes(member.stage);
      if (over || (id === "team" && project.team.length) || Boolean(said(id)) === paused) {
        asked.delete(id);
      }
    }
  }

  steer.addEventListener("submit", async (event) => {
    event.preventDefault();
    const text = note.value.trim();
    if (!text) return;
    note.value = "";
    if (!(await command("say", text))) note.value = text;
    showSteer();
  });
  pause.addEventListener("click", () => {
    const stopped = isPaused(target.value);
    command(stopped ? "resume" : "pause");
    if (!stopped) note.focus();
  });
  target.addEventListener("change", showSteer);
  note.addEventListener("input", () => {
    note.style.height = "auto";
    note.style.height = `${note.scrollHeight}px`;
    showSteer();
  });
  note.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" || event.shiftKey || matchMedia("(pointer: coarse)").matches) return;
    if (event.isComposing || event.keyCode === 229) return;
    event.preventDefault();
    if (!event.repeat) steer.requestSubmit();
  });

  function render() {
    const running = isRunning();
    settle();
    showSteer();
    root.dataset.status = project.status;
    // Posters made before the designers could talk have no team record.
    const team = project.team.length
      ? project.team
      : project.posters.map((p) => ({ id: p.name, stage: "done" })).filter((p) => crew.has(p.id));
    if (team.length || !running) {
      document.querySelectorAll(".blank-easel").forEach((blank) => blank.remove());
    }
    team.forEach(drawEasel);
    const ready = project.posters.length;
    if (project.status === "queued") status.textContent = "In the queue. Work starts soon.";
    else if (!running) status.textContent = ready ? `${ready} of ${team.length} posters ready` : "";
    else if (!team.length) status.textContent = "Research comes first: wordplay, symbols and clichés.";
    else status.textContent = `${ready} of ${team.length} posters ready. You can leave and come back.`;
    const problem =
      project.error || (!running && !ready ? "The job finished without a complete poster." : "");
    notice.hidden = !problem;
    notice.textContent = problem;
    if (first) {
      first = false;
      for (const line of project.messages) add(line, false);
      shown = project.messages.length;
    }
    if (!revealing) reveal();
    return running;
  }

  async function load() {
    let wait = POLL;
    try {
      const response = await fetch(root.dataset.url, { headers: { Accept: "application/json" } });
      if (!response.ok) throw new Error("status");
      project = await response.json();
      if (!render()) return;
    } catch {
      status.textContent = "Connection lost. Trying again.";
      wait = POLL * 2;
    }
    window.clearTimeout(timer);
    timer = window.setTimeout(load, wait);
  }

  load();
})();
