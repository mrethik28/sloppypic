(() => {
  "use strict";

  const PAUSE = 500; // between two messages that arrive together
  const CANVAS = 1080; // width of a poster in its own pixels
  const STEPS = ["idea", "draw", "review"];
  const NOTES = {
    waiting: "Waiting for a turn",
    idea: "Thinking of ideas",
    draw: "Drawing",
    review: "Checking the draft",
    failed: "This poster did not finish",
  };
  const DOING = {
    intake: "Reading your request",
    research: "Researching",
    idea: "Thinking of ideas",
    facts: "Checking the facts",
    draw: "Drawing",
    change: "Improving the draft",
    stranger: "Asking what a passer-by would see",
    review: "Checking the draft",
    revise: "Changing the plan for you",
  };
  const $ = (id) => document.getElementById(id);
  const root = $("studio");
  const thread = $("thread");
  const livePanel = $("live");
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
  const live = new Map(); // what each designer is writing at this moment
  const rows = new Map(); // their rows under the conversation

  // Steering controls
  const csrf = document.querySelector('meta[name="csrf-token"]').content;
  const steer = $("steer");
  const note = $("note");
  const target = $("target");
  let chosen = new Set(); // empty means everyone
  let chosenByHand = false;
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

  function names(ids) {
    const known = ids.filter((id) => crew.has(id)).map((id) => crew.get(id).name);
    return known.length ? new Intl.ListFormat("en").format(known) : "everyone";
  }

  // Conversation

  function bubble(line) {
    if (line.who === "you") {
      const box = make("div", "bubble you");
      box.append(make("small", "", `To ${names([line.to].flat())}`));
      if (line.text) box.append(make("p", "", line.text));
      for (const item of line.items || []) box.append(make("p", "", item));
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
      return;
    }
    revealing = true;
    add(project.messages[shown], true);
    shown += 1;
    window.setTimeout(reveal, PAUSE);
  }

  // Live output: one row for each designer at work, rewritten as the model writes

  function follow(change) {
    const talk = thread.parentElement;
    const atEnd = talk.scrollHeight - talk.scrollTop - talk.clientHeight < 160;
    change();
    if (atEnd) talk.scrollTop = talk.scrollHeight;
  }

  function liveRow(id) {
    if (rows.has(id)) return rows.get(id);
    const row = make("div", `line live-line ${id === "team" ? "note" : id}`);
    if (id !== "team") row.append(crew.get(id).face());
    const box = make("div", "bubble");
    const head = make("p", "speaker");
    const dots = make("span", "dots");
    dots.append(make("i"), make("i"), make("i"));
    head.append(make("span", "doing"), dots);
    box.append(head, make("div", "live-text"));
    row.append(box);
    livePanel.append(row);
    rows.set(id, row);
    return row;
  }

  function showLive(id) {
    const now = live.get(id);
    if (!now) {
      rows.get(id)?.remove();
      rows.delete(id);
      return;
    }
    const text = liveRow(id).querySelector(".live-text");
    const parts = [];
    for (const query of now.searches || []) parts.push(make("p", "search", `Looked up: ${query}`));
    if (now.items?.length) {
      const list = make("ul");
      for (const item of now.items) list.append(make("li", "", item));
      parts.push(list);
    }
    if (now.title) parts.push(make("p", "idea-title", now.title));
    if (now.text) parts.push(make("p", "", now.text));
    text.replaceChildren(...parts);
  }

  function clock(now) {
    const seconds = Math.max(0, Math.round((Date.now() - now.started) / 1000));
    return seconds < 60 ? `${seconds} s` : `${Math.floor(seconds / 60)} min ${seconds % 60} s`;
  }

  function tick() {
    for (const [id, now] of live) {
      const step = now.planning ? "Planning the drawing" : DOING[now.step];
      const percent = now.percent ? `, about ${now.percent}%` : "";
      const doing = `${step}${percent} · ${clock(now)}`;
      const who = crew.get(id)?.name;
      liveRow(id).querySelector(".doing").textContent = who ? `${who}: ${doing}` : doing;
      const easel = easels.get(id);
      if (easel) easel.querySelector(".easel-now").textContent = doing;
    }
    for (const [id, easel] of easels) {
      if (!live.has(id)) easel.querySelector(".easel-now").textContent = "";
    }
  }

  function takeLive(changes) {
    follow(() => {
      for (const [id, now] of Object.entries(changes)) {
        if (!now) live.delete(id);
        else {
          const same = live.get(id)?.since === now.since;
          // The page may have been opened in the middle of a step, so use its real start.
          const started = same ? live.get(id).started : Math.min(Date.now(), now.since * 1000);
          live.set(id, { ...now, started });
        }
        showLive(id);
        preview(id);
      }
      tick();
    });
  }

  // A drawing appears while its code is still being written. The frame runs no scripts. The
  // next look loads behind the current one, so the picture does not flash.
  function preview(id) {
    const sheet = easels.get(id)?.querySelector(".sheet");
    if (!sheet) return;
    const html = live.get(id)?.html;
    if (!html) {
      if (live.get(id)?.step !== "draw") delete sheet.dataset.live;
      return;
    }
    if (sheet.querySelector("iframe.next")) return;
    sheet.dataset.live = "true";
    const frame = make("iframe", "next");
    frame.setAttribute("sandbox", "");
    frame.setAttribute("aria-hidden", "true");
    frame.tabIndex = -1;
    frame.style.transform = `scale(${sheet.clientWidth / CANVAS})`;
    frame.srcdoc = html;
    frame.addEventListener("load", () => {
      frame.classList.remove("next");
      for (const old of [...sheet.children]) if (old !== frame) old.remove();
    });
    sheet.append(frame);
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
      chosen = new Set([id]);
      chosenByHand = true;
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
    else if (sheet.dataset.live && member.draft === Number(sheet.dataset.draft || 0)) return;
    else if (member.draft) {
      sheet.dataset.draft = member.draft;
      delete sheet.dataset.live;
      const url = `${root.dataset.files}${member.id}/v${member.draft}.png`;
      hang(sheet, url, `Draft ${member.draft}: ${title}`);
    } else {
      const words = sheet.querySelector(".sheet-note");
      if (words) words.textContent = NOTES[stage] || "";
      if (words && member.colors?.length && !sheet.querySelector(".palette")) {
        // The plan is ready before the drawing: show its real title and colors.
        const palette = make("div", "palette");
        for (const color of member.colors) {
          const stripe = make("i");
          stripe.style.background = color;
          palette.append(stripe);
        }
        sheet.append(palette);
      }
    }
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
  const isPaused = (id) => (asked.has(id) ? asked.get(id) : Boolean(said(id)));
  const reachable = () =>
    project.team.filter((p) => !["done", "failed"].includes(p.stage)).map((p) => p.id);

  // Before the team is chosen, a note can only go to everyone.
  function receivers() {
    const ids = reachable();
    if (!project.team.length) return ["team"];
    const picked = ids.filter((id) => chosen.has(id));
    return picked.length ? picked : ids;
  }

  // "Storyteller, make it bigger" goes to the Storyteller only. A choice by hand wins.
  function readNames() {
    if (chosenByHand) return;
    const text = note.value.toLowerCase();
    const unclear = /\b(everyone|everybody|all of you|except|but not|other than)\b/.test(text);
    const named = reachable().filter((id) => new RegExp(`\\b${id}(s|'s|’s)?\\b`).test(text));
    chosen = new Set(unclear ? [] : named);
  }

  function pick(id) {
    const ids = reachable();
    const all = receivers().length === ids.length;
    if (all && ids.length > 1) chosen = new Set([id]);
    else if (chosen.has(id)) chosen.delete(id);
    else chosen.add(id);
    chosenByHand = chosen.size > 0;
    showSteer();
    note.focus();
  }

  function showSteer() {
    steer.hidden = !isRunning() || project.questions.length > 0;
    if (steer.hidden) return;
    const ids = reachable();
    if ([...target.children].map((face) => face.dataset.id).join() !== ids.join()) {
      target.replaceChildren(
        ...ids.map((id) => {
          const face = make("button", `face ${id}`);
          face.type = "button";
          face.dataset.id = id;
          face.title = crew.get(id).name;
          face.setAttribute("aria-label", crew.get(id).name);
          face.append(crew.get(id).face());
          face.addEventListener("click", () => pick(id));
          return face;
        }),
      );
    }
    const to = receivers();
    const everyone = to[0] === "team" || (to.length === ids.length && to.length > 1);
    for (const face of target.children) {
      face.setAttribute("aria-pressed", String(to.includes(face.dataset.id)));
    }
    $("to").textContent = `To ${everyone ? "everyone" : names(to)}`;
    const stopped = to.every(isPaused);
    pause.textContent = stopped ? "Carry on" : "Stop";
    note.placeholder = stopped ? "What should change?" : "Name a designer, or tell everyone";
    $("say").disabled = !note.value.trim() || !to.length;
  }

  async function command(action, text = "") {
    const personas = receivers();
    steerError.hidden = true;
    for (const id of personas) asked.set(id, action === "pause");
    project.team.forEach(drawEasel);
    showSteer();
    try {
      const response = await fetch(`${root.dataset.url}/steer`, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf },
        body: JSON.stringify({ personas, action, text }),
      });
      if (!response.ok) {
        const body = await response.json().catch(() => ({}));
        throw new Error(typeof body.detail === "string" ? body.detail : "The note was not sent.");
      }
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
    else if (!chosenByHand) chosen = new Set();
    showSteer();
  });
  pause.addEventListener("click", () => {
    const stopped = receivers().every(isPaused);
    command(stopped ? "resume" : "pause");
    if (!stopped) note.focus();
  });
  note.addEventListener("input", () => {
    note.style.height = "auto";
    note.style.height = `${note.scrollHeight}px`;
    readNames();
    showSteer();
  });
  note.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" || event.shiftKey || matchMedia("(pointer: coarse)").matches) return;
    if (event.isComposing || event.keyCode === 229) return;
    event.preventDefault();
    if (!event.repeat) steer.requestSubmit();
  });

  // Questions from the host

  const form = $("questions");
  const title = document.title;

  function showQuestions() {
    const open = isRunning() ? project.questions : [];
    const key = JSON.stringify(open);
    if (form.dataset.key === key) return;
    form.dataset.key = key;
    form.hidden = !open.length;
    document.title = open.length ? `Question for you · ${title}` : title;
    if (!open.length) {
      form.replaceChildren();
      return;
    }
    const parts = open.map((question, number) => {
      const group = make("fieldset");
      group.append(make("legend", "", question.question));
      const other = make("input");
      other.type = "text";
      other.name = `text-${number}`;
      other.maxLength = 300;
      other.autocomplete = "off";
      other.placeholder = question.options.length ? "Or write your own" : "Write your answer";
      other.setAttribute("aria-label", question.question);
      const options = make("div", "options");
      for (const option of question.options) {
        const label = make("label");
        const radio = make("input");
        radio.type = "radio";
        radio.name = `option-${number}`;
        radio.value = option;
        radio.addEventListener("change", () => (other.value = ""));
        label.append(radio, make("span", "", option));
        options.append(label);
      }
      other.addEventListener("input", () => {
        const picked = group.querySelector("input:checked");
        if (picked && other.value) picked.checked = false;
      });
      group.append(options, other);
      return group;
    });
    const go = make("button", "button", "Start the posters");
    const skip = make("button", "skip", "Skip and start");
    skip.type = "button";
    skip.addEventListener("click", () => sendAnswers({}));
    const actions = make("div", "question-actions");
    actions.append(go, skip);
    const wait = make("p", "hint", "Without an answer, the designers start after 5 minutes.");
    form.replaceChildren(...parts, actions, wait);
  }

  async function sendAnswers(answers) {
    const buttons = form.querySelectorAll("button");
    buttons.forEach((button) => (button.disabled = true));
    form.querySelector(".notice")?.remove();
    try {
      const response = await fetch(`${root.dataset.url}/answers`, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf },
        body: JSON.stringify({ answers }),
      });
      if (response.ok) return;
      const body = await response.json().catch(() => ({}));
      throw new Error(typeof body.detail === "string" ? body.detail : "Your answers were not sent.");
    } catch (error) {
      const problem = make("p", "notice", error.message);
      problem.setAttribute("role", "alert");
      form.append(problem);
      buttons.forEach((button) => (button.disabled = false));
    }
  }

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const data = new FormData(form);
    const answers = {};
    project.questions.forEach((_, number) => {
      const answer = (data.get(`text-${number}`) || data.get(`option-${number}`) || "").trim();
      if (answer) answers[number] = answer;
    });
    sendAnswers(answers);
  });

  function render() {
    const running = isRunning();
    showQuestions();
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
    if (project.status === "queued") status.textContent = "The designers are coming in…";
    else if (!running) status.textContent = ready ? `${ready} of ${team.length} posters ready` : "";
    else if (project.questions.length) status.textContent = "The Host has a question for you.";
    else if (!project.messages.length) status.textContent = "The Host is reading your request.";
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
    if (running) return;
    live.clear();
    [...rows.keys()].forEach(showLive);
    tick();
  }

  // The browser reconnects by itself after a lost connection. The server then starts over,
  // so old live rows go away first.
  const stream = new EventSource(`${root.dataset.url}/stream`);
  stream.addEventListener("open", () => {
    for (const id of [...live.keys()]) {
      live.delete(id);
      showLive(id);
    }
  });
  stream.addEventListener("project", (event) => {
    project = JSON.parse(event.data);
    follow(render);
    if (!isRunning()) stream.close();
  });
  stream.addEventListener("live", (event) => takeLive(JSON.parse(event.data)));
  stream.addEventListener("error", () => {
    if (!project || isRunning()) status.textContent = "Connection lost. Trying again.";
  });
  window.setInterval(tick, 1000);
})();
