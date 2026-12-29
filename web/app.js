"use strict";
const $ = (s) => document.querySelector(s);
let bases = [], current = null, tab = "ask", timer = null;

// Start.cmd opens the page with #key=...; keep it for this browser and take it out of the address.
function takeKey() {
  const given = new URLSearchParams(location.hash.slice(1)).get("key");
  if (!given) return false;
  localStorage.setItem("rag-key", given);
  history.replaceState(null, "", location.pathname);
  return true;
}
takeKey();

// All page content is built with textContent, so document text can never run as code.
function el(tag, text, attrs = {}) {
  const node = document.createElement(tag);
  if (text !== undefined && text !== null) node.textContent = text;
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "onclick") node.onclick = v; else node.setAttribute(k, v);
  }
  return node;
}

function say(text, bad = false) {
  $("#message").textContent = text || "";
  $("#message").classList.toggle("bad", bad);
}

async function api(path, method = "GET", body) {
  const options = { method, headers: { Authorization: `Bearer ${localStorage.getItem("rag-key") || ""}` } };
  if (body instanceof Blob) options.body = body;
  else if (body) { options.body = JSON.stringify(body); options.headers["Content-Type"] = "application/json"; }
  const response = await fetch("/api" + path, options);
  const data = await response.json().catch(() => ({}));
  if (response.status === 401) throw new Error("This browser does not have the access key. Stop AskShelf, then start it again with Start.cmd.");
  if (!response.ok) throw new Error(data.error || "The server could not do that.");
  return data;
}

async function run(work, busy) {
  say(busy || "");
  try { await work(); } catch (e) { say(e.message, true); }
}

const path = (rest = "") => `/bases/${current}${rest}`;
const base = () => bases.find((b) => b.id === current);

async function loadBases(select) {
  bases = (await api("/bases")).bases;
  current = select ?? (base() ? current : bases[0]?.id ?? null);
  $("#bases").replaceChildren(...bases.map((b) => {
    const item = el("li");
    item.append(el("button", b.name, { class: b.id === current ? "active" : "", onclick: () => run(() => open(b.id)) }));
    return item;
  }));
  $("#empty").hidden = current !== null;
  $("#workspace").hidden = current === null;
  if (current !== null) { $("#title").textContent = base().name; }
}

async function open(id) {
  current = id;
  $("#answer").replaceChildren();
  await loadBases(id);
  await show(tab);
}

async function show(name) {
  tab = name;
  clearTimeout(timer);
  for (const p of document.querySelectorAll("[data-panel]")) p.hidden = p.dataset.panel !== name;
  for (const b of document.querySelectorAll("[data-tab]")) b.classList.toggle("active", b.dataset.tab === name);
  if (current === null) return;
  if (name === "sources") { await loadServers(); await loadSources(); }
  if (name === "settings") await loadSettings();
}

// Passages of a document, thirty at a time.
async function showPassages(url, total, into, offset = 0) {
  const { passages } = await api(`${url}?offset=${offset}`);
  const nodes = passages.map(([loc, text]) => passage(loc, text));
  if (offset) into.lastChild.remove(); else into.replaceChildren();
  into.append(...nodes);
  const next = offset + passages.length;
  if (passages.length && next < total) {
    into.append(el("button", `Show more (${total - next} left)`, { onclick: () => run(() => showPassages(url, total, into, next)) }));
  }
}

// A source that failed to add or refresh is still listed, with the reason, so reload even then.
async function thenReload(work) {
  try { await work(); } finally { await loadSources(); }
}

async function loadSources() {
  clearTimeout(timer);
  const id = current;
  const [{ sources }, { documents }] = await Promise.all([api(path("/sources")), api(path("/documents"))]);
  await loadBases();
  if (id !== current) return;  // the person moved to another knowledge base while this loaded
  $("#index-error").textContent = base().index_error ? "Meaning search is paused: " + base().index_error : "";

  $("#sources").replaceChildren(...(sources.length ? [el("h3", "Kept up to date with Refresh")] : []), ...sources.map((s) => {
    const row = el("div", null, { class: "row" });
    row.append(el("span", s.location, { class: "grow" }));
    if (s.last_error) row.append(el("span", s.last_error, { class: "bad" }));
    row.append(el("button", "Refresh", { onclick: () => run(() => thenReload(async () => report(await api(path(`/sources/${s.id}/refresh`), "POST"))), "Refreshing...") }));
    row.append(el("button", "Remove", { class: "danger", onclick: () => run(async () => {
      if (!confirm("Remove this source and its text from the knowledge base? Your files are not touched.")) return;
      await api(path(`/sources/${s.id}`), "DELETE"); await loadSources();
    }) }));
    return row;
  }));

  // What the person has opened stays open when the list redraws.
  const opened = new Map([...$("#documents").querySelectorAll(".preview")]
    .filter((p) => p.childNodes.length).map((p) => [p.dataset.doc, p]));
  $("#documents").replaceChildren(el("h3", `Documents (${documents.length})`), ...documents.map((d) => {
    const box = el("div", null, { class: "doc" });
    const row = el("div", null, { class: "row" });
    row.append(el("span", d.name, { class: "grow", title: d.location }));
    row.append(el("span", d.status === "ready" ? `Ready, ${d.indexed} of ${d.passages} indexed` : "Unreadable: " + d.reason,
      { class: d.status === "ready" ? "muted" : "bad" }));
    const preview = opened.get(String(d.id)) || el("div", null, { class: "preview", "data-doc": d.id });
    if (d.passages) row.append(el("button", "View", { onclick: () => run(() => showPassages(path(`/documents/${d.id}/passages`), d.passages, preview)) }));
    row.append(el("button", "Delete", { class: "danger", onclick: () => run(async () => {
      const stays = d.source_id ? " Refresh will not bring it back; remove the source and add it again for that." : "";
      if (!confirm(`Delete "${d.name}" from the knowledge base? Your original file is not touched.${stays}`)) return;
      await api(path(`/documents/${d.id}`), "DELETE"); await loadSources();
    }) }));
    box.append(row);
    if (d.notes) box.append(el("p", d.notes, { class: "muted" }));
    box.append(preview);
    return box;
  }));

  if (documents.some((d) => d.indexed < d.passages) && !base().index_error) {
    timer = setTimeout(() => { if (tab === "sources" && current === id) run(loadSources); }, 3000);
  }
}

// Servers are drawn apart from the documents list, which redraws itself while files are being indexed.
async function loadServers() {
  const id = current;
  const { servers } = await api(path("/servers"));
  if (id === current) $("#servers").replaceChildren(...servers.map((s) => serverBox(`/bases/${id}/servers/${s.id}`, s)));
}

function serverBox(url, s) {
  const box = el("div", null, { class: "doc" });
  const row = el("div", null, { class: "row" });
  const offers = el("div", null, { class: "offers" });
  row.append(el("strong", s.name), el("span", s.target, { class: "grow muted" }));
  if (s.kind) row.append(el("button", "Browse", { onclick: () => run(async () => { await browse(url, offers); say(""); }, "Asking the server what it has...") }));
  row.append(el("button", "Remove", { class: "danger", onclick: () => run(async () => {
    if (!confirm(`Remove "${s.name}" and the text taken from it?`)) return;
    await api(url, "DELETE"); await loadServers(); await loadSources();
  }) }));
  box.append(row, offers);
  return box;
}

async function browse(url, into) {
  const { resources, tools, added } = await api(url + "/offers");
  const parts = [];
  if (resources.length) {
    const list = el("div");
    for (const r of resources) {
      const label = el("label", null, { class: "pick" });
      const tick = el("input", null, { type: "checkbox", value: r.uri });
      const have = added.includes(r.uri);
      tick.checked = tick.disabled = have;
      label.append(tick, el("span", (r.name || r.uri) + (have ? " (added)" : ""), { title: r.uri }),
        el("span", r.description, { class: "muted" }));
      list.append(label);
    }
    const button = el("button", "Add chosen", { onclick: () => {
      const uris = [...list.querySelectorAll("input:checked:not(:disabled)")].map((t) => t.value);
      if (!uris.length) return say("Tick at least one resource.", true);
      button.disabled = true;
      run(async () => {
        report(await api(url + "/resources", "POST", { uris })); await browse(url, into); await loadSources();
      }, "Reading the resources...").finally(() => { button.disabled = false; });
    } });
    parts.push(el("h4", "Resources"), list, button);
  }
  if (tools.length) {
    parts.push(el("h4", "Tools"), el("p", "Use only tools that read data. AskShelf calls a tool only after you allow it.", { class: "muted" }));
    parts.push(...tools.map((t) => toolForm(url, t)));
  }
  if (!parts.length) parts.push(el("p", "This server offers no resources or tools.", { class: "muted" }));
  into.replaceChildren(...parts);
}

function toolInput(spec) {
  const type = [spec.type ?? (spec.anyOf || []).find((x) => x.type !== "null")?.type].flat()[0];
  const choices = Array.isArray(spec.enum) ? spec.enum : type === "boolean" ? [true, false] : null;
  if (choices) {
    const select = el("select");
    select.append(el("option", "", { value: "" }), ...choices.map((v, i) => el("option", String(v), { value: i })));
    return [select, (text) => choices[Number(text)]];
  }
  if (type === "integer" || type === "number") return [el("input", null, { type: "number", step: "any" }), Number];
  if (type === "object" || type === "array") return [el("input", null, { placeholder: "JSON" }), JSON.parse];
  return [el("input"), String];
}

function toolForm(url, t) {
  const box = el("details");
  const claim = t.readOnly ? "says it only reads" : t.destructive ? "says it may delete data" : "does not say what it changes";
  const form = el("form", null, { class: "stack" });
  const required = t.inputSchema.required || [];
  const fields = Object.entries(t.inputSchema.properties || {}).map(([name, spec]) => {
    const [input, convert] = toolInput(spec || {});
    input.required = required.includes(name);
    const label = el("label", input.required ? name : `${name} (optional)`);
    label.append(input);
    if (spec?.description) label.append(el("small", spec.description, { class: "muted" }));
    form.append(label);
    return { name, input, convert };
  });
  const button = el("button", "Run and save");
  form.append(button);
  form.onsubmit = (e) => { e.preventDefault(); button.disabled = true; run(async () => {
    const args = {};
    for (const f of fields) {
      if (f.input.value === "") continue;
      try { args[f.name] = f.convert(f.input.value); } catch { throw new Error(`${f.name} must be written as JSON.`); }
    }
    report(await api(url + "/tools", "POST", { tool: t.name, arguments: args })); await loadSources();
  }, "Waiting for you to allow it in the Windows window...").finally(() => { button.disabled = false; }); };
  box.append(el("summary", `${t.name} (${claim})`), el("p", t.description, { class: "muted" }), form);
  return box;
}

function showKind() {
  const kind = $("#add-server").elements.kind.value;
  for (const label of document.querySelectorAll("#add-server [data-kind]")) label.hidden = label.dataset.kind !== kind;
}

function report(r) {
  say(`Added ${r.added}, updated ${r.updated}, removed ${r.removed}, unreadable ${r.unreadable}.`);
}

function passage(title, text) {
  const node = el("blockquote");
  node.append(el("strong", title), el("p", text));
  return node;
}

function modelOptions(select, chosen, models) {
  const names = [...new Set([chosen, ...(models || [])])];
  select.replaceChildren(...names.map((m) => el("option", models && !models.includes(m) ? `${m} (not installed)` : m, { value: m })));
  select.value = chosen;
}

async function loadSettings() {
  const form = $("#settings"), b = base();
  // Fill the form at once: the model list can take a while, and another base's values must never linger.
  for (const key of ["name", "language", "tone", "instructions"]) form.elements[key].value = b[key];
  form.elements.ai_access.checked = b.ai_access;
  form.elements.cag.checked = b.cag;
  form.elements.refresh_hours.value = b.refresh_hours;
  for (const key of ["chat_model", "embed_model"]) modelOptions(form.elements[key], b[key], null);
  let models = [], problem = "";
  try { models = (await api("/models")).models; } catch (e) { problem = e.message; }
  if (current !== b.id) return;
  if (problem) say(problem, true);
  for (const key of ["chat_model", "embed_model"]) modelOptions(form.elements[key], form.elements[key].value, models);
}

function renderAnswer(a) {
  const out = [];
  if (a.status === "not_found") out.push(el("p", "Not found in these documents.", { class: "answer" }));
  if (a.status === "answered") out.push(el("p", a.text, { class: "answer" }));
  if (a.status === "passages") out.push(el("p", "No checked answer. These are the closest passages.", { class: "answer" }));
  if (a.note) out.push(el("p", a.note, { class: "muted" }));
  if (a.mode === "cag") out.push(el("p", "Read the whole knowledge base (CAG).", { class: "muted" }));
  // A checked answer lists only the passages it cites, keeping their numbers.
  const shown = a.sources.map((s, i) => [s, i + 1]).filter(([, n]) => a.status !== "answered" || a.text.includes(`[${n}]`));
  if (shown.length) out.push(el("h3", "Sources"));
  for (const [s, n] of shown) out.push(passage(`[${n}] ${s.name} - ${s.location}`, s.text));
  $("#answer").replaceChildren(...out);
}

$("#new-base").onsubmit = (e) => { e.preventDefault(); run(async () => {
  const b = await api("/bases", "POST", { name: $("#new-name").value });
  $("#new-name").value = ""; tab = "sources"; await open(b.id);
}); };
$("#ask").onsubmit = (e) => { e.preventDefault(); const button = e.target.querySelector("button"); button.disabled = true; run(async () => {
  const id = current;
  $("#answer").replaceChildren();
  const a = await api(path("/ask"), "POST", { question: $("#question").value });
  if (id === current) { renderAnswer(a); say(""); }
}, base().cag ? "Reading your documents. The first time can take a few minutes on this PC..."
  : "Looking through your documents. This can take a while on this PC...").finally(() => { button.disabled = false; }); };
$("#add-files").onsubmit = (e) => { e.preventDefault(); run(async () => {
  const id = current, files = [...$("#files").files], failed = [];
  const here = new Set((await api(`/bases/${id}/documents`)).documents.map((d) => d.location));
  for (const [i, f] of files.entries()) {
    if (here.has(`upload:${f.name}`) && !confirm(`"${f.name}" is already here. Replace it with this file?`)) continue;
    say(`Adding ${i + 1} of ${files.length}: ${f.name}`);
    try { await api(`/bases/${id}/files?name=${encodeURIComponent(f.name)}`, "POST", f); } catch (err) { failed.push(`${f.name}: ${err.message}`); }
  }
  $("#files").value = ""; say(failed.join(" "), failed.length > 0); await loadSources();
}); };
$("#add-folder").onsubmit = (e) => { e.preventDefault(); run(async () => {
  await thenReload(async () => { report(await api(path("/folders"), "POST", { path: $("#folder").value })); $("#folder").value = ""; });
}, "Reading the folder..."); };
$("#add-page").onsubmit = (e) => { e.preventDefault(); run(async () => {
  await thenReload(async () => { report(await api(path("/pages"), "POST", { url: $("#url").value })); $("#url").value = ""; });
}, "Saving the page..."); };
$("#add-server").elements.kind.onchange = showKind;
$("#add-server").onsubmit = (e) => { e.preventDefault(); const form = e.target, button = form.querySelector("button"); button.disabled = true; run(async () => {
  const id = current, f = form.elements, body = { name: f.namedItem("name").value };
  if (f.kind.value === "url") { body.url = f.url.value; body.token = f.token.value; }
  else {
    body.command = f.command.value;
    body.env = Object.fromEntries(f.env.value.split("\n").map((line) => line.trim()).filter(Boolean).map((line) => {
      const at = line.indexOf("=");
      if (at < 1) throw new Error("Write each key as NAME=value.");
      return [line.slice(0, at).trim(), line.slice(at + 1)];
    }));
  }
  await api(`/bases/${id}/servers`, "POST", body);
  form.reset(); showKind(); say("Server added. Choose Browse to pick what to take from it."); await loadServers();
}, "Waiting for you to allow it in the Windows window...").finally(() => { button.disabled = false; }); };
$("#settings").onsubmit = (e) => { e.preventDefault(); run(async () => {
  const fields = { ...Object.fromEntries(new FormData(e.target)), ai_access: e.target.elements.ai_access.checked, cag: e.target.elements.cag.checked, refresh_hours: Number(e.target.elements.refresh_hours.value) };
  if (fields.embed_model !== base().embed_model && !confirm("Changing the search model re-indexes this knowledge base. Continue?")) return;
  await api(path(), "PATCH", fields); await loadBases(current); say("Saved.");
}); };
$("#delete-base").onclick = () => run(async () => {
  if (!confirm(`Delete "${base().name}" and its stored text? Your original files are not touched.`)) return;
  await api(path(), "DELETE"); current = null; await loadBases(); await show("ask");
});
for (const b of document.querySelectorAll("[data-tab]")) b.onclick = () => run(() => show(b.dataset.tab));

const start = () => run(async () => { await loadBases(); await show("ask"); });
window.onhashchange = () => { if (takeKey()) start(); };
start();
