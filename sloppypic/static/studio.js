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

  function make(tag, className, text) {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text) element.textContent = text;
    return element;
  }

  // Conversation

  function bubble(line) {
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
    if (!["queued", "running"].includes(project.status)) return [];
    const next = project.messages[shown];
    if (next) return crew.has(next.who) ? [next.who] : [];
    if (!project.team.length) return [...crew.keys()];
    return project.team.filter((p) => STEPS.includes(p.stage)).map((p) => p.id);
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
    const running = ["queued", "running"].includes(project.status);
    const stage = done ? "done" : running || member.stage === "failed" ? member.stage : "failed";
    element.dataset.stage = stage;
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

  function render() {
    const running = ["queued", "running"].includes(project.status);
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
    window.setTimeout(load, wait);
  }

  load();
})();
