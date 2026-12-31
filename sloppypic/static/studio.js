(() => {
  "use strict";

  const CANVAS = 1080; // width of a poster in its own pixels
  const DOING = {
    look: "Looking at your pictures",
    idea: "Thinking",
    facts: "Checking the facts",
    draw: "Drawing",
    change: "Touching it up",
    wish: "Making your change",
    stranger: "Squinting from across the street",
    review: "Taking a step back",
    revise: "Thinking about your note",
  };
  const STAGE = {
    waiting: "Sharpening a pencil",
    idea: "Thinking",
    draw: "Drawing",
    review: "Taking a step back",
    failed: "Could not finish this one",
  };
  const ICONS = {
    left: "M15 5l-7 7 7 7",
    right: "M9 5l7 7-7 7",
    down: "M6 9l6 6 6-6",
    grid: "M4 4h7v7H4zM13 4h7v7h-7zM4 13h7v7H4zM13 13h7v7h-7z",
    close: "M6 6l12 12M18 6L6 18",
  };
  const $ = (selector, root = document) => root.querySelector(selector);
  const esc = (text) => String(text).replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
  const icon = (name) => `<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="${ICONS[name]}"/></svg>`;
  const calm = () => matchMedia("(prefers-reduced-motion: reduce)").matches;

  const root = $("#studio");
  const wall = $("#wall");
  const side = $("#side-top");
  const thread = $("#thread");
  const bar = $("#bar");
  const note = $("#note");
  const csrf = $('meta[name="csrf-token"]').content;
  const title = document.title;
  const crew = new Map(
    [...document.querySelectorAll("template[data-designer]")].map((template) => [
      template.dataset.designer,
      { ...template.dataset, face: template.innerHTML },
    ]),
  );
  const face = (id) => crew.get(id).face;

  let project = null;
  let stream = null;
  let focus = null; // the poster the client is looking at
  let tagged = true; // the chat is about that poster
  const live = new Map(); // what each designer is doing at this moment
  const writing = new Map(); // pages that are not finished yet
  const page = {}; // the open page of each book
  const read = {}; // how many pages the client has seen
  const draft = {}; // the draft the client chose to look at
  let attached = []; // images for the next message
  const stopped = new Map(); // stops the pipeline has not confirmed yet

  // What the project says

  const team = () =>
    project.team.length
      ? project.team
      : // Runs made before the designers could talk have no team record.
        project.posters
          .filter((poster) => crew.has(poster.name))
          .map((poster) => ({ id: poster.name, stage: "done", pages: [], drafts: [], final: null }));
  const member = (id) => team().find((one) => one.id === id);
  const poster = (id) => project.posters.find((one) => one.name === id);
  const isActive = (id) => project.working && !["done", "failed"].includes(member(id).stage);
  const isStopped = (id) =>
    stopped.has(id) ? stopped.get(id) : Boolean(id === "team" ? project.paused : member(id)?.paused);

  function pagesOf(id) {
    const done = member(id).pages;
    const now = writing.get(id);
    return now && now.after === done.length ? done.concat(now.pages) : done;
  }

  const lastDraft = (id) => member(id).drafts.length - 1;
  const finalDraft = (id) => member(id).final ?? lastDraft(id);
  function draftOf(id) {
    return Math.min(draft[id] ?? (isActive(id) ? lastDraft(id) : finalDraft(id)), lastDraft(id));
  }

  function file(id, index, kind) {
    const finished = poster(id);
    if (finished && (index < 0 || index === finalDraft(id))) {
      return finished.files[kind] && `${finished.files[kind]}?${finished.stamp}`;
    }
    return index < 0 ? "" : `${root.dataset.files}${id}/v${member(id).drafts[index].version}.${kind}`;
  }

  function mood(id) {
    if (!isActive(id)) return poster(id)?.title || STAGE.failed;
    if (isStopped(id)) return "Stopped. Waiting for you.";
    return DOING[live.get(id)?.step] || STAGE[member(id).stage];
  }

  function time(id) {
    const now = live.get(id);
    if (!now || isStopped(id)) return "";
    const seconds = Math.max(0, Math.round((Date.now() - now.started) / 1000));
    const clock = seconds < 60 ? `${seconds} s` : `${Math.floor(seconds / 60)} min ${seconds % 60} s`;
    return `${now.percent ? `about ${now.percent}%, ` : ""}${clock}`;
  }

  // The wall

  let wallKey = "";

  function sheet(id, big) {
    const index = draftOf(id);
    const image = file(id, index, "png");
    const name = crew.get(id).name;
    const number = index < 0 ? "" : `, draft ${index + 1}`;
    const label = big ? `Chat about ${name}${number}` : `Look closer at ${name}'s poster`;
    const redrawing = isActive(id) && index >= 0 && ["idea", "draw"].includes(member(id).stage);
    const colors = (!image && member(id).colors) || [];
    return `<button class="paper${redrawing ? " busy" : ""}" type="button" data-open="${id}" aria-label="${esc(label)}" style="view-transition-name:poster-${id}">
      ${image ? `<img src="${esc(image)}" alt="${esc(member(id).title || name)}${number}">` : ""}
      ${colors.length ? `<span class="palette">${colors.map((color) => `<i style="background:${esc(color)}"></i>`).join("")}</span>` : ""}
    </button>`;
  }

  function card(id) {
    return `<article class="poster" data-card="${id}"><div class="peek">${face(id)}</div>${sheet(id)}
      <h2>${esc(crew.get(id).name)}</h2><p><span class="mood">${esc(mood(id))}</span> <span class="time"></span></p></article>`;
  }

  function drawWall() {
    const members = team();
    const blank = !members.length;
    const key = JSON.stringify([
      blank && [project.working, project.ready],
      focus,
      tagged,
      members.map(({ id, stage, drafts, colors, title: name }) => [
        id, stage, drafts, colors, name, draftOf(id), isActive(id), isStopped(id), poster(id)?.stamp, member(id).final, member(id).chosen,
      ]),
    ]);
    if (key === wallKey) return;
    wallKey = key;
    wall.dataset.view = blank ? "blank" : focus ? "focus" : "all";
    if (blank) {
      const line = project.working && project.ready;
      wall.innerHTML = `${line ? '<p class="slop-line"><span>No slop beyond this line</span></p>' : ""}
        <div class="row" aria-hidden="true">${'<div class="paper"></div>'.repeat(3)}</div>`;
      return;
    }
    if (!focus) {
      wall.innerHTML = `<div class="row">${members.map(({ id }) => card(id)).join("")}</div>`;
      preview();
      return;
    }
    const id = focus;
    const index = draftOf(id);
    const count = member(id).drafts.length;
    const from = member(id).drafts[index]?.from;
    let caption = count ? `Draft ${index + 1} of ${count}` : isActive(id) ? "No draft yet" : "";
    if (from) caption += `, made from draft ${from}`;
    else if (!isActive(id) && count > 1 && index === finalDraft(id)) {
      caption += member(id).chosen ? ", your choice" : ", the designer's choice";
    }
    const ready = poster(id) && !isActive(id);
    const files = ["png", "pdf", "html"].filter((kind) => file(id, index, kind));
    const name = member(id).title || poster(id)?.title || "poster";
    wall.innerHTML = `
      <section class="big" aria-label="${esc(crew.get(id).name)}'s poster">
        <div class="big-top"><button class="plain" type="button" data-all>${icon("grid")} All posters</button>
          <div class="actions">${ready ? `<a class="button" data-edit href="${esc(poster(id).edit_url)}">Edit</a>` : ""}
          ${index >= 0 || ready ? `<details class="menu"><summary class="tool-dark">Download ${icon("down")}</summary><div>
            ${files.map((kind) => `<a href="${esc(file(id, index, kind))}" download="${esc(name)}.${kind}">${kind.toUpperCase()}</a>`).join("")}</div></details>` : ""}</div></div>
        <div class="big-paper">${sheet(id, true)}</div>
        <div class="drafts">
          ${count > 1 ? `<button class="round" type="button" data-step="-1" aria-label="Previous draft"${index ? "" : " disabled"}>${icon("left")}</button>` : ""}
          <p>${esc(caption)}<span class="mood-line" data-card="${id}">${isActive(id) ? `<span class="mood">${esc(mood(id))}</span> <span class="time"></span>` : ""}</span></p>
          ${count > 1 ? `<button class="round" type="button" data-step="1" aria-label="Next draft"${index < count - 1 ? "" : " disabled"}>${icon("right")}</button>` : ""}
        </div>
      </section>
      <aside class="others" aria-label="The other posters">${members.filter((one) => one.id !== id).map((one) => card(one.id)).join("")}</aside>`;
    preview();
  }

  // A drawing appears while its code is still being written. The frame runs no scripts. The
  // next look loads behind the current one, so the picture does not flash.
  function preview() {
    for (const [id, now] of live) {
      const paper = wall.querySelector(`.paper[data-open="${id}"]`);
      if (!paper || !now.html || paper.querySelector("iframe.next")) continue;
      const frame = document.createElement("iframe");
      frame.className = "next";
      frame.setAttribute("sandbox", "");
      frame.setAttribute("aria-hidden", "true");
      frame.tabIndex = -1;
      frame.style.transform = `scale(${paper.clientWidth / CANVAS})`;
      frame.srcdoc = now.html;
      frame.addEventListener("load", () => {
        for (const old of paper.querySelectorAll("iframe")) if (old !== frame) old.remove();
        frame.classList.remove("next");
      });
      paper.append(frame);
    }
  }
  window.addEventListener("resize", () => {
    for (const frame of wall.querySelectorAll("iframe")) {
      frame.style.transform = `scale(${frame.parentElement.clientWidth / CANVAS})`;
    }
  });

  // The sidebar: the host, then the team, then one designer's book

  let sideKey = "";

  const words = (text) =>
    esc(text).replace(/\{(#[0-9a-f]{6})\}/gi, '<i class="swatch" style="background:$1"></i>');

  function leafHtml(id, index) {
    const one = pagesOf(id)[index];
    if (!one) {
      const { role, line } = crew.get(id);
      return `<h3>${esc(role)}</h3><p>${esc(line)}</p>`;
    }
    const text = one.text.split(/\n+/).filter(Boolean);
    return `<h3>${words(one.heading)}</h3>${text.map((part) => `<p>${words(part)}</p>`).join("")}`;
  }

  function shelf() {
    const people = team().length
      ? team().map(({ id }) => {
          const person = crew.get(id);
          return `<button class="cover ${id}" type="button" data-open="${id}">${face(id)}<span><strong>${esc(person.name)}</strong><small>${words(pagesOf(id).at(-1)?.heading ?? person.line)}</small></span>${icon("right")}</button>`;
        })
      : [...crew.keys()].filter((id) => id !== "host").map((id) => {
          const person = crew.get(id);
          return `<div class="cover ${id}">${face(id)}<span><strong>${esc(person.name)}, ${esc(person.role.replace(/^The/, "the"))}</strong><small>${esc(person.line)}</small></span></div>`;
        });
    return people.join("");
  }

  function pictures() {
    const old = project.references.map((url, index) => `<li><img src="${esc(url)}" alt="Your reference image ${index + 1}"></li>`);
    const now = project.assets.map(({ id, name, role, thumb }) => {
      const select = Images.roleSelect(name, role);
      select.dataset.asset = id;
      return `<li><img src="${esc(thumb)}" alt="${esc(name)}">${select.outerHTML}</li>`;
    });
    return [...old, ...now].join("");
  }

  // Leaves a part of the page alone if it did not change, so an open menu stays open.
  const filled = new WeakMap();
  function fill(element, html) {
    if (filled.get(element) === html) return;
    filled.set(element, html);
    element.innerHTML = html;
  }

  function drawOverview() {
    if (sideKey !== "all") {
      sideKey = "all";
      side.innerHTML = `<p class="asked">${esc(project.request)}</p><ul class="pictures" aria-label="Your images"></ul>
        <form id="details" class="facts"><label for="details-text">For</label><input id="details-text" maxlength="1000" autocomplete="off" placeholder="Who and what is this for?"></form>
        <div class="shelf"></div>`;
    }
    const details = $("#details-text");
    if (document.activeElement !== details) details.value = project.details;
    fill($(".pictures", side), pictures());
    fill($(".shelf", side), shelf());
  }

  async function chooseRole(select) {
    const asset = project.assets.find((one) => one.id === select.dataset.asset);
    const before = asset.role;
    asset.role = select.value;
    select.querySelector('[value="auto"]')?.remove();
    filled.set($(".pictures", side), pictures()); // the menu already shows it
    if (await post(`/assets/${asset.id}`, { role: asset.role }, "PATCH")) return;
    project.assets.find((one) => one.id === asset.id).role = before;
    render();
  }

  function drawSide() {
    if (project.working && !project.ready) {
      drawHost();
      return;
    }
    if (!focus) {
      drawOverview();
      return;
    }
    const id = focus;
    const count = pagesOf(id).length;
    const seen = read[id] ?? 0;
    // Follow new pages only while the reader is on the last one.
    if (count > seen && (page[id] ?? 0) >= seen - 1) {
      const from = page[id] ?? 0;
      page[id] = count - 1;
      read[id] = count;
      if (seen && sideKey.startsWith(`["book","${id}"`)) {
        turn(id, from, count - 1);
        return;
      }
    }
    const index = Math.max(0, Math.min(page[id] ?? count - 1, count - 1));
    const key = JSON.stringify(["book", id, index, count, leafHtml(id, index)]);
    if (key === sideKey) return;
    if (!sideKey.startsWith(`["book","${id}"`)) {
      const person = crew.get(id);
      side.innerHTML = `<section class="book ${id}" aria-label="${esc(person.name)}'s notebook">
        <header>${face(id)}<h2>${esc(person.name)}<small>${esc(person.role)}</small></h2><button class="round light" type="button" data-all aria-label="Close the book">${icon("close")}</button></header>
        <div class="leaves"><div class="leaf" tabindex="0"></div></div>
        <footer><button class="round light" type="button" data-turn="-1" aria-label="Previous page">${icon("left")}</button><span class="folio"></span><button class="round light" type="button" data-turn="1" aria-label="Next page">${icon("right")}</button></footer></section>`;
    }
    sideKey = key;
    $(".leaf:not(.turning)", side).innerHTML = leafHtml(id, index);
    const fresh = count > (read[id] ?? 0) ? ' <button class="fresh" type="button" data-turn="last">New page</button>' : "";
    $(".folio", side).innerHTML = count ? `${index + 1} of ${count}${fresh}` : "";
    // aria-disabled keeps the keyboard focus on the button at the first and last page.
    $('[data-turn="-1"]', side).setAttribute("aria-disabled", index <= 0);
    $('[data-turn="1"]', side).setAttribute("aria-disabled", index >= count - 1);
  }

  function turn(id, from, to) {
    page[id] = to;
    const leaves = $(".leaves", side);
    if (!leaves || calm()) {
      drawSide();
      return;
    }
    $(".turning", leaves)?.remove();
    const flying = document.createElement("div");
    const forward = to > from;
    flying.className = `leaf turning ${forward ? "forward" : "back"}`;
    flying.setAttribute("aria-hidden", "true");
    flying.innerHTML = leafHtml(id, forward ? from : to);
    const under = $(".leaf", leaves);
    const before = under.innerHTML;
    drawSide();
    if (!forward) under.innerHTML = before; // the earlier page falls back on top of this one
    flying.addEventListener("animationend", () => {
      flying.remove();
      if (!forward && focus === id) {
        sideKey = `["book","${id}"`;
        drawSide();
      }
    });
    leaves.append(flying);
  }

  function goToPage(to) {
    const id = focus;
    const pages = pagesOf(id);
    const from = page[id] ?? pages.length - 1;
    const next = Math.max(0, Math.min(pages.length - 1, to));
    if (next === from) return;
    if (next === pages.length - 1) read[id] = pages.length;
    if (Number.isInteger(pages[next].draft)) draft[id] = pages[next].draft;
    turn(id, from, next);
    render();
  }

  function goToDraft(index) {
    const id = focus;
    draft[id] = index;
    tagged = true;
    const pages = pagesOf(id);
    const from = page[id] ?? pages.length - 1;
    const to = pages.findLastIndex((one) => one.draft === index);
    if (to >= 0 && to !== from) {
      if (to === pages.length - 1) read[id] = pages.length;
      turn(id, from, to);
    }
    render();
  }

  function shots(ids) {
    const chosen = project.assets.filter((one) => ids.includes(one.id));
    const images = chosen.map((one) => `<img src="${esc(one.thumb)}" alt="${esc(one.name)}">`);
    return images.length ? `<span class="shots">${images.join("")}</span>` : "";
  }

  // Questions from the host

  function drawHost() {
    const looking = live.get("host")?.step === "look";
    const key = JSON.stringify(["host", project.questions, looking]);
    if (key === sideKey) return;
    sideKey = key;
    if (!project.questions.length) {
      side.innerHTML = `<div class="host-face">${face("host")}</div><p class="host-says">${looking ? DOING.look : "Reading your request"}</p>`;
      return;
    }
    const fields = project.questions.map(({ question, options, pictures = [] }, number) => `<fieldset><legend>${esc(question)}</legend>${shots(pictures)}
      <div class="options">${options.map((option) => `<label><input type="radio" name="option-${number}" value="${esc(option)}"><span>${esc(option)}</span></label>`).join("")}</div>
      <input type="text" name="text-${number}" maxlength="300" autocomplete="off" aria-label="${esc(question)}" placeholder="${options.length ? "Or write your own" : "Write your answer"}"></fieldset>`);
    side.innerHTML = `<div class="host-face">${face("host")}</div><form id="questions" class="questions">
      <h2>Before you get started</h2>${fields.join("")}
      <div class="question-actions"><button class="button">Start the posters</button><button class="skip" type="button" data-skip>Skip and start</button></div>
      <p class="hint">Without an answer, the designers start after 5 minutes.</p></form>`;
  }

  async function answer(form, skip) {
    const data = new FormData(form);
    const answers = {};
    project.questions.forEach((_, number) => {
      const text = (data.get(`text-${number}`) || data.get(`option-${number}`) || "").trim();
      if (text && !skip) answers[number] = text;
    });
    const buttons = form.querySelectorAll("button");
    buttons.forEach((button) => (button.disabled = true));
    if (!(await post("/answers", { answers }))) buttons.forEach((button) => (button.disabled = false));
  }

  // The chat

  let threadKey = "";
  const room = () => (focus && tagged ? focus : "");

  function drawChat() {
    const id = room();
    const open = !project.working || project.ready;
    bar.hidden = thread.hidden = !open;
    if (!open) return;
    const lines = project.chat.filter((line) => line.to === id);
    const waiting = project.answering && lines.at(-1)?.who === "you";
    const key = JSON.stringify([id, lines, waiting, team().length, project.assets.length]);
    if (key !== threadKey) {
      threadKey = key;
      const about = (line) => {
        const index = id ? member(id).drafts.findIndex((one) => one.version === line.about) : -1;
        return index < 0 ? "" : `<small>Draft ${index + 1}</small>`;
      };
      const choices = (line) => {
        const all = team().map((one) => one.id);
        const some = all.map((one) => [one, crew.get(one).name]);
        const everyone = [all.join(" ") || "team", all.length ? "Everyone" : "Tell the designers"];
        return `<div class="choices">${[...some, everyone, ["", "Nobody"]].map(([who, name]) => `<button type="button" data-ask="${esc(line.id)}" data-who="${who}">${esc(name)}</button>`).join("")}</div>`;
      };
      thread.innerHTML = lines
        .map((line) =>
          line.who === "you"
            ? `<p class="msg you">${about(line)}${shots(line.asset_ids)}${esc(line.text)}</p>`
            : `<div class="msg">${crew.has(line.who) ? face(line.who) : ""}<div><p>${esc(line.text)}</p>${line.offer ? choices(line) : ""}</div></div>`,
        )
        .join("");
      if (waiting) {
        thread.insertAdjacentHTML("beforeend", `<div class="msg">${id ? face(id) : ""}<span class="dots" role="img" aria-label="Writing an answer"><i></i><i></i><i></i></span></div>`);
      }
      thread.scrollTop = thread.scrollHeight;
    }
    const tag = $("#tag");
    tag.hidden = !id;
    if (id) {
      const index = draftOf(id);
      const image = file(id, index, "png");
      const picture = $("img", tag);
      picture.hidden = !image;
      if (image && picture.getAttribute("src") !== image) picture.src = image;
      $("#tag-text").textContent = `${crew.get(id).name}${index < 0 ? "" : `, draft ${index + 1}`}`;
    }
    if (attached.length) note.placeholder = "Say what to do with it";
    else note.placeholder = id ? `Ask ${crew.get(id).name}, or change this poster` : "Ask or say anything";
    const active = stoppable();
    const stop = $("#stop");
    stop.hidden = !active.length;
    stop.textContent = active.every(isStopped) ? "Carry on" : "Stop";
    $("#send").disabled = !canSend();
  }

  function stoppable() {
    if (!project.working) return [];
    if (!team().length) return ["team"];
    return (focus ? [focus] : team().map((one) => one.id)).filter(isActive);
  }

  function complain(text) {
    $("#notice").textContent = text;
    $("#notice").hidden = !text;
  }

  // Returns the answer, or null after telling the client what went wrong.
  async function post(path, body, method = "POST") {
    const form = body instanceof FormData;
    if (!form) complain(""); // the next upload must not hide what was wrong with the last one
    try {
      const response = await fetch(`${root.dataset.url}${path}`, {
        method,
        headers: { "X-CSRF-Token": csrf, ...(form ? {} : { "Content-Type": "application/json" }) },
        body: form ? body : JSON.stringify(body),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) {
        throw new Error(typeof data.detail === "string" ? data.detail : "That did not work. Please try again.");
      }
      connect();
      return data;
    } catch (error) {
      complain(error.message);
      return null;
    }
  }

  // Images for the next message. They go to the project at once, one after the other.

  const canSend = () =>
    Boolean(note.value.trim()) && !project?.answering && attached.every((item) => item.asset);
  let uploads = Promise.resolve();

  function attach(files) {
    complain("");
    for (const file of files) {
      const problem = Images.problem(file);
      const waiting = attached.filter((item) => !item.asset).length;
      if (project.assets.length + waiting >= Images.MAX) {
        complain(`A project can have ${Images.MAX} images at most.`);
        break;
      }
      if (problem) {
        complain(problem);
        continue;
      }
      const item = { file, asset: null, before: null, removed: false };
      item.element = Images.preview(file, () => detach(item));
      item.element.setAttribute("aria-busy", "true");
      $("#previews").append(item.element);
      attached.push(item);
      uploads = uploads.then(() => upload(item));
    }
    drawChat();
    note.focus();
  }

  async function upload(item) {
    if (item.removed) return;
    const known = new Map(project.assets.map((one) => [one.id, one.role]));
    const body = new FormData();
    body.append("file", item.file);
    const asset = await post("/assets", body);
    if (!asset) {
      drop(item);
      return;
    }
    // The client may have added the same picture before, for something else.
    const twin = attached.find((one) => one !== item && one.asset?.id === asset.id);
    item.before = twin ? twin.before : (known.get(asset.id) ?? null);
    item.asset = asset;
    item.element.removeAttribute("aria-busy");
    if (!project.assets.some((one) => one.id === asset.id)) project.assets.push(asset);
    if (item.removed) takeBack(item);
    render();
  }

  function drop(item) {
    item.removed = true;
    attached = attached.filter((one) => one !== item);
    Images.discard(item.element);
    drawChat();
  }

  function detach(item) {
    drop(item);
    note.focus();
    if (item.asset) takeBack(item);
  }

  /** Leaves the project as it was before this image was added to the message. */
  function takeBack({ asset, before }) {
    if (attached.some((one) => one.asset?.id === asset.id)) return;
    if (before) post(`/assets/${asset.id}`, { role: before }, "PATCH");
    else {
      project.assets = project.assets.filter((one) => one.id !== asset.id);
      post(`/assets/${asset.id}`, {}, "DELETE");
    }
    render();
  }

  async function send() {
    const text = note.value.trim();
    if (!canSend()) return;
    const sent = attached;
    const asset_ids = [...new Set(sent.map((item) => item.asset.id))];
    const to = room();
    const about = to ? member(to).drafts[draftOf(to)]?.version || 0 : 0;
    project.chat.push({ id: "", who: "you", to, text, about, asset_ids });
    project.answering = true;
    note.value = "";
    attached = [];
    $("#previews").replaceChildren();
    grow();
    drawChat();
    if (await post("/chat", { text, to, about, asset_ids })) {
      delete draft[to]; // show the new draft when it comes
      for (const item of sent) Images.discard(item.element);
      return;
    }
    project.chat.pop();
    project.answering = false;
    note.value = text;
    attached = sent;
    $("#previews").replaceChildren(...sent.map((item) => item.element));
    grow();
    drawChat();
  }

  function grow() {
    note.style.height = "auto";
    note.style.height = `${note.scrollHeight}px`;
    $("#send").disabled = !canSend();
  }

  // Actions

  function glide(change) {
    if (document.startViewTransition && !calm()) document.startViewTransition(change);
    else change();
  }

  function open(id) {
    glide(() => {
      if (focus !== id) {
        sideKey = "";
        focus = id;
        const count = pagesOf(id).length;
        if (page[id] === undefined || page[id] >= (read[id] ?? 0) - 1) {
          page[id] = Math.max(0, count - 1);
          read[id] = count;
        }
      }
      tagged = true;
      render();
    });
  }

  function close() {
    const id = focus;
    if (!id) return;
    glide(() => {
      focus = null;
      sideKey = "";
      render();
      wall.querySelector(`[data-open="${id}"]`)?.focus();
    });
  }

  async function stop() {
    const personas = stoppable();
    const pause = !personas.every(isStopped);
    for (const id of personas) stopped.set(id, pause);
    render();
    if (pause) note.focus();
    if (!(await post("/steer", { personas, action: pause ? "pause" : "resume" }))) {
      stopped.clear();
      render();
    }
  }

  root.addEventListener("click", async (event) => {
    const button = event.target.closest("button, a");
    if (!button) return;
    const { dataset } = button;
    if (dataset.open) open(dataset.open);
    else if ("all" in dataset) close();
    else if (dataset.step) {
      goToDraft(draftOf(focus) + Number(dataset.step));
      ($(`[data-step="${dataset.step}"]:not(:disabled)`) ?? $("[data-step]:not(:disabled)"))?.focus();
    } else if (dataset.turn) {
      goToPage(dataset.turn === "last" ? Infinity : (page[focus] ?? 0) + Number(dataset.turn));
    } else if (button.id === "untag") {
      tagged = false;
      render();
      note.focus();
    } else if (button.id === "stop") stop();
    else if ("skip" in dataset) answer($("#questions"), true);
    else if (dataset.ask) {
      const buttons = button.parentElement.querySelectorAll("button");
      buttons.forEach((one) => (one.disabled = true));
      const personas = dataset.who.split(" ").filter(Boolean);
      if (!(await post(`/chat/${dataset.ask}`, { personas }))) buttons.forEach((one) => (one.disabled = false));
    } else if ("edit" in dataset) {
      const index = draftOf(focus);
      if (index < 0 || index === finalDraft(focus)) return;
      // The editor opens the finished poster, so this draft has to become it first.
      event.preventDefault();
      const { version } = member(focus).drafts[index];
      if (await post(`/posters/${focus}/final`, { version })) location.href = button.href;
    }
  });
  root.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (event.target === bar) send();
    else if (event.target.id === "questions") answer(event.target, false);
    else if (event.target.id === "details") $("#details-text").blur();
  });
  root.addEventListener("change", async (event) => {
    if (event.target.matches("select.role")) chooseRole(event.target);
    if (event.target.id === "details-text") {
      project.details = event.target.value.trim();
      await post("/details", { text: project.details }, "PUT");
    }
  });
  root.addEventListener("input", (event) => {
    if (event.target === note) grow();
    const group = event.target.closest(".questions fieldset");
    if (!group) return;
    if (event.target.type === "radio") $('[type="text"]', group).value = "";
    else if (event.target.value) group.querySelectorAll(":checked").forEach((radio) => (radio.checked = false));
  });
  note.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" || event.shiftKey || matchMedia("(pointer: coarse)").matches) return;
    if (event.isComposing || event.keyCode === 229) return;
    event.preventDefault();
    if (!event.repeat) send();
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !$("details.menu[open]")) close();
    if (!focus || !/^Arrow(Left|Right)$/.test(event.key) || event.target.matches("input, textarea")) return;
    goToPage((page[focus] ?? 0) + (event.key === "ArrowRight" ? 1 : -1));
  });

  // Updates

  function tick() {
    if (!project) return;
    for (const element of root.querySelectorAll("[data-card]")) {
      const id = element.dataset.card;
      const words = $(".mood", element);
      if (!words) continue;
      const now = mood(id);
      if (words.textContent !== now) words.textContent = now;
      const clock = isActive(id) ? time(id) : "";
      $(".time", element).textContent = clock && `· ${clock}`;
    }
    const count = team().length;
    const ready = team().filter(({ id }) => poster(id) && !isActive(id)).length;
    let text = "";
    if (project.status === "queued") text = "The studio is opening";
    else if (project.working && project.questions.length) text = "The Host has a question";
    else if (live.get("host")?.step === "look") text = DOING.look;
    else if (project.working && !count) text = `Warming up${live.has("team") ? `, ${time("team")}` : ""}`;
    else if (count) text = `${ready} of ${count} ready`;
    const status = $("#status");
    if (status.textContent !== text) status.textContent = text;
    document.title = project.questions.length && project.working ? `Question for you · ${title}` : title;
  }

  function render() {
    if (focus && !member(focus)) focus = null;
    drawWall();
    drawSide();
    drawChat();
    tick();
    root.dataset.working = project.working;
    const problem = project.error || (!project.working && !project.posters.length ? "The job finished without a poster." : "");
    $("#problem").hidden = !problem;
    $("#problem").textContent = problem;
  }

  function takeLive(changes) {
    for (const [id, now] of Object.entries(changes)) {
      if (!now) {
        live.delete(id);
        continue;
      }
      const same = live.get(id)?.since === now.since;
      // The page may have been opened in the middle of a step, so use its real start.
      const started = same ? live.get(id).started : Math.min(Date.now(), now.since * 1000);
      live.set(id, { ...now, started });
      if (now.pages?.length && member(id)) writing.set(id, { after: member(id).pages.length, pages: now.pages });
    }
    if (project) render();
    preview();
  }

  function takeProject(next) {
    project = next;
    // Once the pipeline reports the same state, its word counts again.
    for (const [id, paused] of stopped) {
      const said = id === "team" ? project.paused : project.team.find((one) => one.id === id)?.paused;
      if (!project.working || (id === "team" && project.team.length) || Boolean(said) === paused) stopped.delete(id);
    }
    if (!project.working) {
      live.clear();
      writing.clear();
    }
    render();
  }

  // The server ends the connection when nothing is going on. A new message opens it again.
  function connect() {
    if (stream && stream.readyState !== EventSource.CLOSED) return;
    stream = new EventSource(`${root.dataset.url}/stream`);
    stream.addEventListener("open", () => live.clear());
    stream.addEventListener("project", (event) => {
      takeProject(JSON.parse(event.data));
      if (!project.working && !project.answering) stream.close();
    });
    stream.addEventListener("live", (event) => takeLive(JSON.parse(event.data)));
    stream.addEventListener("error", () => {
      $("#status").textContent = "Connection lost. Trying again.";
    });
  }

  Images.receive(bar, attach);
  connect();
  window.setInterval(tick, 1000);
})();
