// Makes the story form easy: examples, one-click checks, a draft from Gemini and a readiness list.
// Without this file the form is still a plain form that works.
(() => {
  const form = document.getElementById("story-form");
  const help = JSON.parse(document.getElementById("form-help").textContent);
  const field = (name) => form.elements[name];
  const title = field("title"), description = field("description");
  const criteria = field("acceptance_criteria"), environment = field("test_environment");
  const el = (tag, className, text) => {
    const node = document.createElement(tag);
    node.className = className;
    if (text) node.textContent = text;
    return node;
  };

  // ---------- Checks: one row each, kept in the original text box so the server sees no difference ----------
  const rows = document.getElementById("rows");
  const checks = () => [...rows.querySelectorAll("input")].map((i) => i.value.trim()).filter(Boolean);
  function save() {
    criteria.value = checks().join("\n");
    refresh();
  }
  function addRow(text = "", after = null) {
    const row = el("div", "crit-row");
    const input = el("input", "field");
    input.value = text;
    input.placeholder = "For example: A wrong password returns status 401";
    input.setAttribute("aria-label", "Check");
    const remove = el("button", "", "×");
    remove.type = "button";
    remove.setAttribute("aria-label", "Remove this check");
    remove.addEventListener("click", () => {
      const next = row.nextElementSibling || row.previousElementSibling;
      row.remove();
      if (!rows.children.length) addRow();
      (next?.isConnected ? next : rows.firstElementChild).querySelector("input").focus();
      save();
    });
    input.addEventListener("input", save);
    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter") { e.preventDefault(); addRow("", row).focus(); }
    });
    input.addEventListener("paste", (e) => {
      const lines = e.clipboardData.getData("text").split(/\r?\n/).map((l) => l.replace(/^\s*([-*•]|\d+[.)])\s+/, "").trim()).filter(Boolean);
      if (lines.length < 2) return;
      e.preventDefault();
      let last = row;
      lines.forEach((line) => { last = addRow(line, last).parentElement; });
      if (!input.value.trim()) row.remove();
      save();
    });
    row.append(input, remove);
    after ? after.after(row) : rows.append(row);
    return input;
  }
  function setRows(list) {
    rows.replaceChildren();
    (list.length ? list : [""]).forEach((text) => addRow(text));
    save();
  }
  document.getElementById("add-row").addEventListener("click", () => addRow().focus());

  // ---------- Suggested checks: they follow what the story is about ----------
  const chips = document.getElementById("check-chips");
  function suggest() {
    const about = `${title.value} ${description.value}`.toLowerCase();
    const matching = about.trim() ? help.starters.filter((s) => s.words.some((w) => about.includes(w))) : [];
    const have = new Set(checks().map((c) => c.toLowerCase()));
    const offers = [...new Set([...matching.flatMap((s) => s.checks), ...help.common])].filter((c) => !have.has(c.toLowerCase()));
    chips.replaceChildren(...offers.slice(0, 7).map((text) => {
      const chip = el("button", "chip", `+ ${text}`);
      chip.type = "button";
      chip.addEventListener("click", () => {
        const empty = [...rows.querySelectorAll("input")].find((i) => !i.value.trim());
        empty ? (empty.value = text) : addRow(text);
        save();
      });
      return chip;
    }));
    document.getElementById("chips-box").hidden = !offers.length;
  }

  // ---------- Sentences with blanks for the test environment ----------
  document.getElementById("environment-chips").append(...help.hints.map(({ label, text }) => {
    const chip = el("button", "chip", `+ ${label}`);
    chip.type = "button";
    chip.addEventListener("click", () => {
      const start = environment.value ? environment.value.trimEnd().length + 1 : 0;
      environment.value = (environment.value.trimEnd() + "\n" + text).trimStart();
      const blank = environment.value.indexOf("____", start);
      environment.focus();
      environment.setSelectionRange(blank, blank + 4);
      refresh();
    });
    return chip;
  }));

  // ---------- Ready-made examples and the Gemini draft both fill the whole form ----------
  const undo = document.getElementById("undo");
  let before = null;
  const read = () => ({ title: title.value, description: description.value, checks: checks(), environment: environment.value });
  function fill(story, remember = true) {
    const now = read();
    if (remember) before = now.title || now.description || now.checks.length || now.environment ? now : null;
    title.value = story.title;
    description.value = story.description;
    environment.value = story.environment;
    setRows(story.checks);
    undo.hidden = !before;
  }
  undo.addEventListener("click", () => { fill(before, false); before = null; undo.hidden = true; pressed(null); });

  const starters = [...document.querySelectorAll(".starter")];
  const pressed = (active) => starters.forEach((s) => s.setAttribute("aria-pressed", s === active));
  const notes = document.getElementById("draft-notes");
  const status = document.getElementById("draft-status");
  starters.forEach((button, i) => button.addEventListener("click", () => {
    fill(help.starters[i]);
    pressed(button);
    notes.hidden = true;
    status.textContent = `Filled in the ${help.starters[i].name} example below. Change anything you like.`;
  }));

  const idea = document.getElementById("idea"), write = document.getElementById("write");
  async function draft() {
    if (!idea.value.trim()) { idea.focus(); status.textContent = "Type a few words about your feature first."; return; }
    write.disabled = true;
    write.textContent = "Writing…";
    status.textContent = "Gemini is writing your story. This can take a minute.";
    try {
      const response = await fetch(form.dataset.draftUrl, {
        method: "POST",
        headers: { "X-CSRFToken": form.elements.csrfmiddlewaretoken.value },
        body: new URLSearchParams({ idea: idea.value }),
      });
      const reply = await response.json();
      if (!response.ok) throw new Error(reply.error);
      fill(reply);
      pressed(null);
      notes.querySelector("ul").replaceChildren(...reply.please_check.map((q) => el("li", "", q)));
      notes.hidden = !reply.please_check.length;
      status.textContent = "Done. Read it through and change what does not fit.";
    } catch (error) {
      status.textContent = error instanceof SyntaxError || error instanceof TypeError
        ? "Something went wrong. Please try again, or start from an example." : error.message;
    } finally {
      write.disabled = false;
      write.textContent = "Write it for me";
    }
  }
  write.addEventListener("click", draft);
  idea.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); draft(); } });

  // ---------- What is still missing. It only advises; saving is always possible. ----------
  const ready = {
    title: () => title.value.trim().length > 2,
    story: () => description.value.trim().length > 30,
    address: () => /(^|\s)\/[\w-]+/.test(description.value + "\n" + environment.value),
    checks: () => checks().length >= 3,
    status: () => checks().some((c) => /\b[1-5]\d\d\b/.test(c)),
    environment: () => environment.value.trim() && !environment.value.includes("____"),
  };
  function refresh() {
    let done = 0;
    for (const [name, test] of Object.entries(ready)) {
      const ok = Boolean(test());
      done += ok;
      document.querySelector(`[data-check="${name}"]`).classList.toggle("ok", ok);
    }
    const total = Object.keys(ready).length;
    document.getElementById("ready-bar").style.width = `${(100 * done) / total}%`;
    document.getElementById("ready-text").textContent =
      done === total ? "Ready. Your tests should come out well." : done >= 4 ? "Good. A little more makes better tests." : `${done} of ${total} filled in`;
    suggest();
  }

  criteria.hidden = true;
  document.querySelectorAll("[data-needs-js]").forEach((node) => { node.hidden = false; });
  [title, description, environment].forEach((input) => input.addEventListener("input", refresh));
  setRows(criteria.value.split("\n").map((l) => l.trim()).filter(Boolean));
})();
