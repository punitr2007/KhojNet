// KhojNet web app. No framework, no build. Archived text is untrusted: everything goes in as text nodes, never as HTML.
const $ = (s, el = document) => el.querySelector(s);
const main = $("#main");

function h(tag, props = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k in el && typeof v !== "string") el[k] = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  el.append(...kids.flat(3).filter(k => k != null && k !== false).map(k => (k instanceof Node ? k : String(k))));
  return el;
}

// The GitHub Pages site is this same app over recorded answers (demo/*.json): nothing can run there.
const DEMO = "demo" in document.documentElement.dataset;
const REPO = "https://github.com/punitr2007/KhojNet";
async function demoApi(path) {
  const [name, query] = path.split("?");
  if (name === "search") {
    const words = new URLSearchParams(query).get("q").toLowerCase().split(/\s+/), docs = await demoApi("documents");
    const found = (await Promise.all(docs.map(async d => (await demoApi(`documents/${d.id}`)).items.map(p =>
      ({ doc_id: d.id, title: d.title, page: p.page, url: d.url, tag: "official_record", text: p.text }))))).flat();
    return found.filter(p => words.every(w => p.text.toLowerCase().includes(w))).slice(0, 20);
  }
  const r = await fetch(`demo/${name.replaceAll("/", "-")}.json`);
  if (!r.ok) throw new Error("That is not part of this demo.");
  return r.json();
}

async function api(path, opts = {}) {
  if (DEMO) return demoApi(path);
  let r;
  try {
    r = await fetch("/api/" + path, { ...opts, headers: { "X-KhojNet": "1", ...(opts.json ? { "Content-Type": "application/json" } : {}) },
      body: opts.json ? JSON.stringify(opts.json) : opts.body });
  } catch { throw new Error("KhojNet is not answering. Check that `khojnet serve` is still running."); }
  const data = r.status === 204 ? null : await r.json().catch(() => null);
  if (!r.ok) throw new Error(data?.error || `Something went wrong (${r.status}).`);
  return data;
}

const plural = (n, one, many = one + "s") => `${n.toLocaleString("en-IN")} ${n === 1 ? one : many}`;
const day = iso => new Date(iso).toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" });
const say = t => { $("#live").textContent = t; };
const KIND = { official_record: "Official record", press_report: "Press report", allegation: "Allegation", foreign_reference: "Foreign source" };
const TIER = { IN_OFFICIAL: "official_record", IN_NEWS: "press_report", GLOBAL_FALLBACK: "foreign_reference" };
const kind = k => h("span", { class: "kind " + k }, KIND[k]);
const failed = e => h("p", { class: "notice error", role: "alert" }, e.message);

function copyBtn(text, label = "Copy", cls = "btn") {
  const b = h("button", { class: cls, type: "button", onclick: async () => {
    const value = typeof text === "function" ? text() : text;
    try { await navigator.clipboard.writeText(value); b.textContent = "Copied"; say("Copied"); }
    catch { b.textContent = "Press Ctrl+C to copy"; getSelection().selectAllChildren(b.closest(".panel") || b); }
    setTimeout(() => { b.textContent = label; }, 1600);
  } }, label);
  return b;
}

// ---------- shell ----------
let status = { states: [], activity: [] }, recorded = [];
async function refreshShell() {
  const [s, list] = await Promise.all([api("status"), api("investigations")]);
  status = s; recorded = list;
  $("#scope").textContent = `${plural(s.records, "record")} archived`;
  $("#lookup-count").textContent = s.open_lookups || "";
  $("#engine").textContent = DEMO ? "Demo: recorded answers from official records." : [s.model ? `Findings written by ${s.model}.` : "No language model set: findings are key passages.",
    ...s.problems].join(" ");
  const id = location.hash.match(/^#\/i\/(\d+)/)?.[1];
  $("#recent-label").hidden = !list.length;
  $("#recent").replaceChildren(...list.map(i => h("a", { class: "nav-item", href: `#/i/${i.id}`, title: i.query,
    "aria-current": String(i.id) === id ? "page" : null }, h("span", {}, i.query), i.status === "running" && h("span", { class: "count" }, "running"))));
}

const menu = open => { $("#sidebar").classList.toggle("open", open); $("#menu").setAttribute("aria-expanded", open); };
$("#menu").onclick = () => menu(!$("#sidebar").classList.contains("open"));
addEventListener("keydown", e => { if (e.key === "Escape") menu(false); });

let visit = 0; // a newer navigation cancels older renders and polls
async function route() {
  const mine = ++visit, live = () => mine === visit;
  const [, page = "", a, b, c] = location.hash.split("/");
  menu(false);
  const nav = { "": "new", archive: "archive", lookups: "lookups" }[page];
  document.querySelectorAll("[data-nav]").forEach(n => n.dataset.nav === nav ? n.setAttribute("aria-current", "page") : n.removeAttribute("aria-current"));
  $("#topbar-title").textContent = { new: "New investigation", archive: "Archive", lookups: "Lookups to do" }[nav] || "Investigation";
  try {
    if (page === "i") await investigation(+a, +b || 0, c || "findings", live);
    else if (page === "archive") await (a ? record(+a, live) : archive(live));
    else if (page === "lookups") await lookups(a, live);
    else compose();
  } catch (e) { if (live()) main.replaceChildren(failed(e)); }
  if (live()) refreshShell().catch(() => {});
}
let lastPage;
addEventListener("hashchange", () => {
  const p = location.hash.split("/").slice(0, 3).join("/");
  if (p !== lastPage) { scrollTo(0, 0); main.focus({ preventScroll: true }); }
  lastPage = p;
  route();
});

// ---------- new investigation ----------
const EXAMPLES = [
  ["A case and the rules around it", "2019 Kotwali PS accident case involving a DTC bus, plus driver licence and training rules for concessionaire e-buses"],
  ["A rule", "What licence experience and PSV badge must a bus driver hold under the Delhi permit conditions?"],
  ["A contract", "What penalties apply to the operator after a fatal accident under the DTC e-bus concession agreement?"],
];
function compose(draft = {}) {
  const err = h("div");
  const q = h("textarea", { class: "input", id: "q", rows: 4, maxLength: 2000, required: true,
    placeholder: "Name the person, police station, year or contract. Join two questions with “plus”." });
  q.value = draft.query || "";
  const state = h("select", { class: "input", id: "state" }, h("option", { value: "" }, "Any state"), status.states.map(s => h("option", {}, s)));
  state.value = draft.state ?? localStorage.state ?? "";
  const online = h("input", { type: "checkbox", checked: !!draft.online });
  const llm = h("input", { type: "checkbox", checked: draft.use_llm ?? true });
  const go = h("button", { class: "btn primary" }, "Investigate");
  const form = h("form", { class: "panel pad compose", onsubmit: async e => {
    e.preventDefault(); go.disabled = true; err.replaceChildren();
    localStorage.state = state.value;
    try {
      const { id } = await api("investigations", { method: "POST", json: { query: q.value, state: state.value, online: online.checked, use_llm: llm.checked } });
      location.hash = `#/i/${id}`;
    } catch (x) { err.replaceChildren(failed(x)); go.disabled = false; }
  } },
    h("label", { class: "lab", for: "q" }, "What do you need to establish?"), q,
    h("div", { class: "row" },
      h("div", {}, h("label", { class: "lab", for: "state" }, "State"), state),
      h("label", { class: "check" }, online, h("span", {}, "Search the web too", h("small", {}, "Official portals first, then press. Runs only if the archive is thin. Can take several minutes."))),
      h("label", { class: "check" }, llm, h("span", {}, "Write findings", h("small", {}, "Sends the matching passages to the language model. Off keeps everything on this machine.")))),
    err, go);
  q.addEventListener("keydown", e => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) form.requestSubmit(); });
  if (DEMO) { q.disabled = state.disabled = online.disabled = llm.disabled = go.disabled = true; }
  main.replaceChildren(
    DEMO ? h("p", { class: "notice" }, "This is a demo with recorded answers, so new questions are switched off. Open one of the examples, or ",
      h("a", { class: "link", href: REPO }, "run KhojNet on your own computer"), " to ask your own.") : "",
    h("div", { class: "title-row" }, h("div", {}, h("h1", {}, "New investigation"),
      h("p", { class: "sub" }, "Every finding cites an archived record. People who only share a name are set aside, with the reason."))),
    h("div", { class: "split" }, form,
    h("section", { class: "examples" }, h("h2", {}, DEMO ? "Recorded examples" : "Ways to ask"), h("ul", {}, DEMO ? recorded.map(i =>
      h("li", {}, h("a", { class: "example", href: `#/i/${i.id}` }, i.query))) : EXAMPLES.map(([t, x]) =>
      h("li", {}, h("button", { type: "button", onclick: () => { q.value = x; q.focus(); } }, x, h("small", {}, t))))))));
  if (matchMedia("(min-width: 861px)").matches && !DEMO) q.focus();
}

// ---------- investigation ----------
function sectionName(s) {
  const a = s.sub_query.anchors;
  if (s.sub_query.kind === "rules") return "Rules and contracts";
  return [a.police_stations.length ? `${a.police_stations.join(", ")} police station` : a.persons.join(", ") || "Case", a.years.join(", ")].filter(Boolean).join(", ");
}
function verdict(s, link) {
  const n = k => s.claims.filter(c => c.tag === k).length, official = n("official_record"), total = s.claims.length;
  const aside = s.excluded_false_positives.length;
  const lead = !total ? "Nothing in the archive answers this part yet."
    : !official ? "No official record backs this yet: everything found is press reporting."
    : official === total ? `All ${total === 1 ? "of it rests" : total + " findings rest"} on official records.`
    : `${official} of ${total} findings rest on official records.`;
  return h("p", { class: "sub" }, h("strong", {}, lead), aside > 0 && [" ", h("a", { class: "link", href: link }, `${plural(aside, "record")} set aside`), " as a different matter."]);
}

async function investigation(id, si, tab, live) {
  const inv = await api(`investigations/${id}`);
  if (!live()) return;
  if (inv.status === "running") return running(inv, live, () => investigation(id, si, tab, live));
  const again = h("button", { class: "btn", type: "button", onclick: () => { history.pushState(null, "", "#/"); visit++; compose(inv); refreshShell(); } }, "Edit and rerun");
  const del = h("button", { class: "btn ghost", type: "button", onclick: async () => {
    if (!confirm("Delete this investigation? The archived records stay.")) return;
    await api(`investigations/${id}`, { method: "DELETE" }); location.hash = "#/";
  } }, "Delete");
  if (inv.status === "failed") return main.replaceChildren(
    h("div", { class: "title-row" }, h("h1", { class: "long" }, inv.query), h("div", { class: "actions" }, again, del)),
    failed(new Error(`This investigation did not finish. ${inv.error}`)));

  const secs = inv.result.sections, s = secs[si] || secs[0], to = (i, t) => `#/i/${id}/${i}/${t}`;
  const records = [...(s.records_used || []).map(r => ({ ...r, used: true, cited: s.claims.some(c => c.citation_ids.some(id => s.evidence.find(e => e.id === id)?.doc_id === r.doc_id)) })).sort((a, b) => b.cited - a.cited), ...s.excluded_false_positives];
  const tabs = [["findings", "Findings", s.claims.length], ["records", "Records checked", records.length],
    ["lookups", "Lookups to do", s.hitl_cards.length], ["rti", "RTI questions", s.rti.length]].filter(t => t[2] || t[0] === "findings");
  if (!tabs.some(t => t[0] === tab)) tab = "findings";
  const body = { findings, records: s => checksTable(s, records), lookups: lookupLinks, rti }[tab];
  main.replaceChildren(
    h("div", { class: "title-row" }, h("div", {}, h("h1", { class: inv.query.length > 60 ? "long" : null }, inv.query), verdict(s, to(secs.indexOf(s), "records"))),
      h("div", { class: "actions" }, !DEMO && [del, again], copyBtn(() => brief(inv), "Copy brief", "btn primary"))),
    secs.length > 1 && h("nav", { class: "segmented", "aria-label": "Parts of the question" }, secs.map((x, i) =>
      h("a", { href: to(i, "findings"), "aria-current": x === s ? "true" : null }, sectionName(x)))) || "",
    h("nav", { class: "tabs", "aria-label": "Views" }, tabs.map(([k, t, n]) =>
      h("a", { href: to(secs.indexOf(s), k), "aria-current": k === tab ? "page" : null }, t, h("span", { class: "num" }, n)))),
    body(s));
}

function running(inv, live, done) {
  const stage = h("strong", {}), t = h("span", { class: "num" });
  main.replaceChildren(
    h("div", { class: "title-row" }, h("div", {}, h("h1", { class: inv.query.length > 60 ? "long" : null }, inv.query), h("p", { class: "sub" }, stage, " ", t))),
    h("div", { class: "panel", "aria-hidden": "true" }, h("ol", { class: "notings" }, [1, 2, 3].map(() => h("li", { class: "noting" }, h("span", { class: "margin" }),
      h("div", { class: "body" }, h("div", { class: "bar w9" }), h("div", { class: "bar w7" }), h("div", { class: "bar w4" })))))),
    inv.online ? h("p", { class: "sub" }, "You can leave this page. New records are read, scanned and archived as they are found, which can take minutes for long PDFs.") : "");
  const tick = async () => {
    if (!live()) return;
    stage.textContent = `${inv.stage || "Working"}.`;
    t.textContent = `${Math.max(0, Math.round((Date.now() - new Date(inv.created_at)) / 1000))} s`;
    await new Promise(r => setTimeout(r, 1000));
    if (!live()) return;
    inv = await api(`investigations/${inv.id}`).catch(() => inv);
    if (inv.status === "running") return tick();
    if (live()) { say("Investigation finished"); await done(); refreshShell(); }
  };
  return tick();
}

const warn = c => c.unverified?.length ? `Check the source: “${c.unverified.join("”, “")}” does not appear on the cited page.` : "";
function findings(s) {
  const ev = Object.fromEntries(s.evidence.map(e => [e.id, e]));
  const reader = h("aside", { class: "panel reader", "aria-label": "Source passage" });
  const kinds = Object.keys(KIND).filter(k => s.claims.some(c => c.tag === k));
  const list = h("ol", { class: "notings" });
  let filter = null;
  const open = (id, btn, claim) => {
    const e = ev[id];
    main.querySelectorAll(".cite").forEach(b => b.setAttribute("aria-pressed", b === btn));
    reader.replaceChildren(
      h("div", { class: "top" }, kind(e.tag), h("h2", {}, e.title), h("p", { class: "meta" }, [e.page && `Page ${e.page}`, host(e.url)].filter(Boolean).join(", "))),
      passage(e.text, claim),
      h("div", { class: "foot" }, copyLink(e.doc_id, e.page, e.url),
        h("a", { class: "link", href: `#/archive/${e.doc_id}` }, "About this record")));
    if (matchMedia("(max-width: 1100px)").matches) btn.closest(".body").append(reader);
  };
  const draw = () => list.replaceChildren(...s.claims.map((c, i) => (!filter || c.tag === filter) && h("li", { class: "noting" },
    h("span", { class: "margin" }, i + 1),
    h("div", { class: "body" }, h("p", {}, c.text), warn(c) && h("p", { class: "warn" }, warn(c)), h("div", { class: "sources" }, kind(c.tag),
      c.citation_ids.map(id => h("button", { class: "cite", type: "button", title: ev[id].title, "aria-pressed": "false", onclick: e => open(id, e.currentTarget, c.text) },
        c.tag !== "official_record" && host(ev[id].url) || short(ev[id].title), ev[id].page ? `, p. ${ev[id].page}` : "")))))).filter(Boolean));
  const chips = h("div", { class: "filters", role: "group", "aria-label": "Show only" }, kinds.map(k => {
    const b = h("button", { type: "button", "aria-pressed": "false", onclick: () => {
      filter = filter === k ? null : k;
      chips.querySelectorAll("button").forEach(x => x.setAttribute("aria-pressed", x === b && !!filter));
      draw();
    } }, kind(k), h("span", { class: "num" }, s.claims.filter(c => c.tag === k).length));
    return b;
  }));
  draw();
  if (!s.claims.length) return h("div", { class: "panel" }, h("div", { class: "empty" }, h("strong", {}, "No record in the archive matches"),
    s.hitl_cards.length ? "The official record is behind a CAPTCHA. Do the lookups in the next tab, or rerun with web search on." : "Rerun with web search on, or add records to the archive."), searched(s));
  const wide = matchMedia("(min-width: 1101px)").matches;
  const view = h("div", { class: "split" }, h("section", { class: "panel" },
    h("header", {}, h("h2", {}, "Findings"), kinds.length > 1 && chips),
    s.mode.startsWith("extractive") && h("p", { class: "unknown" }, s.mode === "extractive" ? "Key passages, quoted without a language model." : "The language model was unavailable, so these are key passages quoted as they stand. Rerun to try again."),
    list,
    s.gaps.length > 0 && h("div", { class: "unknown" }, h("h2", {}, "Still unknown"), h("ul", {}, s.gaps.map(g => h("li", {}, g)))), searched(s)), wide && reader);
  if (wide) queueMicrotask(() => $(".cite", list)?.click());
  return view;
}

const FETCHED = { ok: "Read", ok_rendered: "Read", not_found: "Page not found", blocked: "Refused automated access", captcha: "Asks for a CAPTCHA",
  js_shell: "Only works interactively", unreadable: "Empty or damaged file", error: "Did not answer" };
function searched(s) {
  if (!s.fetched?.length) return s.stages.length > 1 && h("p", { class: "unknown" }, "The web search found no pages to open.");
  return h("details", { class: "unknown" }, h("summary", {}, `Web search opened ${plural(s.fetched.length, "page")}, ${s.fetched.filter(f => f.state.startsWith("ok")).length} readable`),
    h("ul", {}, s.fetched.map(f => h("li", {}, h("a", { class: "link", href: f.url, target: "_blank", rel: "noreferrer noopener" }, short(f.url.replace(/^https?:\/\/(www\.)?/, ""))),
      ` ${FETCHED[f.snapshot?.doc_id ? "ok" : f.state] || f.state}`))));
}

// The whole page is shown for context. The lines that share the most words with the finding are marked and scrolled to.
function passage(text, claim) {
  const words = t => new Set(t.toLowerCase().match(/[\p{L}\p{M}]{4,}|\d[\d,.]*\d|\d/gu) || []);
  const want = words(claim), lines = text.split("\n"), span = Math.min(4, lines.length);
  let best = 0, at = 0;
  for (let i = 0; i + span <= lines.length; i++) {
    const n = [...words(lines.slice(i, i + span).join(" "))].filter(w => want.has(w)).length;
    if (n > best) [best, at] = [n, i];
  }
  const cut = (a, b) => lines.slice(a, b).join("\n");
  const mark = best > 2 && lines.length > span && h("mark", {}, cut(at, at + span));
  const box = h("div", { class: "passage", tabIndex: 0 }, mark ? [at ? cut(0, at) + "\n" : "", mark, "\n" + cut(at + span)] : text);
  if (mark) requestAnimationFrame(() => { box.scrollTop = mark.offsetTop - box.offsetTop - 60; });
  return box;
}

const host = u => { try { return new URL(u).hostname.replace(/^www\./, ""); } catch { return ""; } };
const short = t => (t.length > 58 ? t.slice(0, 56).trimEnd() + "…" : t);
const fileHref = (id, page, url) => (DEMO ? url : `/api/documents/${id}/file`) + (page ? `#page=${page}` : "");
const copyLink = (id, page, url, cls = "link") => (!DEMO || url) && h("a", { class: cls, href: fileHref(id, page, url), target: "_blank", rel: "noreferrer noopener" }, DEMO ? "Open the original" : "Open archived copy");

// The signature view: what you asked for beside what each record says.
function checksTable(s, records) {
  const cols = [...new Map(records.flatMap(r => r.checks).map(c => [c.anchor, c.asked]))];
  const brief = (anchor, v) => anchor === "section" && v.length > 2 ? `${v.length} sections` : anchor === "year" && v.length > 2 ? `${v[0]} to ${v.at(-1)}` : v.slice(0, 2).join(", ") + (v.length > 2 ? ` +${v.length - 2}` : "");
  const cap = t => t[0].toUpperCase() + t.slice(1);
  return h("section", { class: "panel" },
    h("header", {}, h("h2", {}, "Records checked"), h("p", { class: "meta" }, "A shared name is never enough. A record is used only if nothing contradicts your question.")),
    h("div", { class: "scroll", tabIndex: 0, role: "region", "aria-label": "Records checked" }, h("table", { class: "checks" },
      h("thead", {}, h("tr", {}, h("th", {}, "Record"), cols.map(([c]) => h("th", {}, cap(c))), h("th", {}, "Result"))),
      h("tbody", {},
        h("tr", { class: "asked" }, h("td", {}, "Your question"), cols.map(([c, v]) => h("td", { title: v.join(", ") }, brief(c, v))), h("td")),
        records.map(r => h("tr", {},
          h("td", { class: "rec" }, h("a", { href: `#/archive/${r.doc_id}` }, r.title), h("span", { class: "meta" }, kind(r.tag))),
          cols.map(([c]) => {
            const x = r.checks.find(y => y.anchor === c);
            if (!x || x.match === null) return h("td", { class: "dash", title: "The record does not say" }, "–");
            return x.match ? h("td", { class: "same", title: x.found.join(", ") }, "Same") : h("td", { class: "differs", title: x.found.join(", ") }, brief(c, x.found));
          }),
          h("td", { class: r.cited ? "used" : "aside" }, r.cited ? "Used" : r.used ? "Not cited" : "Set aside", r.reason?.startsWith("name-only") && h("span", { class: "meta" }, "Only the name matches"))))))));
}

function lookupLinks(s) {
  return h("section", { class: "panel" }, h("header", {}, h("h2", {}, "Lookups to do"),
    h("p", { class: "meta" }, "These portals need a person. The exact values to enter are ready.")),
    h("ul", { class: "activity" }, s.hitl_cards.map(id => {
      const li = h("li", {}, h("a", { class: "link", href: `#/lookups/${id}` }, "Open lookup"));
      api("cards").then(cs => { const c = cs.find(x => x.id === id); if (c) li.replaceChildren(h("span", { class: "what" }, h("strong", {}, c.portal)),
        h("a", { class: "link how", href: `#/lookups/${id}` }, c.open ? "Start" : "Done")); });
      return li;
    })));
}

function rti(s) {
  const offices = [...new Set(s.rti.map(q => q.to))];
  let office = offices[0];
  const on = new Set(s.rti), box = h("div", { class: "split" });
  const name = o => ({ "DTC PIO": "Delhi Transport Corporation", "Transport Dept / STA PIO": "Transport Department (State Transport Authority), Government of NCT of Delhi" }[o] || o.replace(/ PIO$/, ""));
  const letter = () => {
    const qs = s.rti.filter(q => q.to === office && on.has(q));
    return `To\nThe Public Information Officer\n${name(office)}\n\nSubject: Application under Section 6(1) of the Right to Information Act, 2005\n\nPlease provide the following information:\n\n${qs.map((q, i) => `${i + 1}. ${q.question}`).join("\n\n")}\n\nIf any part is exempt, please provide the rest under Section 10 and cite the exemption relied on. If another public authority holds the information, please transfer this application under Section 6(3) and tell me.\n\nI am a citizen of India. The prescribed application fee is enclosed.\n\nName:\nAddress:\nDate:`;
  };
  const draw = () => {
    const out = h("div", { class: "letter" }, letter());
    box.replaceChildren(
      h("section", { class: "panel" }, h("header", {}, h("h2", {}, "Questions"), h("p", { class: "meta" }, "They ask about process, not people, to avoid refusal under Section 8(1)(h) or (j).")),
        h("div", { class: "ask" }, offices.length > 1 && h("div", { class: "segmented", role: "group", "aria-label": "Authority" }, offices.map(o =>
          h("button", { type: "button", "aria-pressed": String(o === office), onclick: () => { office = o; draw(); } }, o.replace(/ PIO$/, "")))),
          s.rti.filter(q => q.to === office).map(q => h("label", { class: "check" },
            h("input", { type: "checkbox", checked: on.has(q), onchange: e => { e.target.checked ? on.add(q) : on.delete(q); out.textContent = letter(); } }), h("span", {}, q.question))))),
      h("section", { class: "panel" }, h("header", {}, h("h2", {}, "Application"), copyBtn(letter, "Copy application", "btn primary")), out));
  };
  draw();
  return box;
}

function brief(inv) {
  return [`# ${inv.query}`, `KhojNet, ${day(inv.finished_at)}`, ...inv.result.sections.flatMap(s => ["", `## ${sectionName(s)}`,
    ...(s.claims.length ? s.claims.map((c, i) => `${i + 1}. ${c.text} (${KIND[c.tag]}) ${c.cites.join(" ")}${warn(c) && ` [${warn(c)}]`}`) : ["No matching record in the archive."]),
    ...(s.gaps.length ? ["", "### Still unknown", ...s.gaps.map(g => `- ${g}`)] : []),
    ...(s.excluded_false_positives.length ? ["", "### Set aside", ...s.excluded_false_positives.map(x => `- ${x.title || x.cite}: ${x.reason}`)] : []),
    ...(s.rti.length ? ["", "### RTI questions", ...s.rti.map(q => `- (${q.to}) ${q.question}`)] : [])])].join("\n");
}

// ---------- archive ----------
function addDialog() {
  const err = h("div"), done = () => { d.close(); location.hash === "#/archive" ? route() : (location.hash = "#/archive"); };
  const url = h("input", { class: "input", id: "url", type: "url", required: true, placeholder: "https://" });
  const folder = h("select", { class: "input", id: "folder" }, [["official", "Official record"], ["court", "Court record or FIR"], ["news", "Press report"]].map(([v, t]) => h("option", { value: v }, t)));
  const d = h("dialog", { "aria-labelledby": "add-h", onclose: () => d.remove() }, h("h2", { id: "add-h" }, "Add a record"), err,
    h("form", { onsubmit: async e => { e.preventDefault(); try { await api("fetch", { method: "POST", json: { url: url.value } }); done(); } catch (x) { err.replaceChildren(failed(x)); } } },
      h("label", { class: "lab", for: "url" }, "From a web address"), h("div", { class: "searchbar" }, url, h("button", { class: "btn primary" }, "Archive page"))),
    h("hr"), h("label", { class: "lab", for: "folder" }, "Or a file from this computer"), h("div", { class: "stack" }, folder,
      dropZone(f => send(f, folder.value).then(done, x => err.replaceChildren(failed(x))))),
    h("hr"), h("button", { class: "btn", type: "button", onclick: () => d.close() }, "Cancel"));
  document.body.append(d); d.showModal(); url.focus();
}
const send = (file, folder, card = "") => api(`upload?${new URLSearchParams({ folder, card, name: file.name })}`, { method: "POST", body: file });
function dropZone(onfile) {
  const input = h("input", { type: "file", class: "sr", accept: ".pdf,.html,.htm,.md", onchange: () => input.files[0] && onfile(input.files[0]) });
  const z = h("label", { class: "drop",
    ondragover: e => { e.preventDefault(); z.classList.add("over"); }, ondragleave: () => z.classList.remove("over"),
    ondrop: e => { e.preventDefault(); z.classList.remove("over"); if (e.dataTransfer.files[0]) onfile(e.dataTransfer.files[0]); } },
    input, h("strong", {}, "Choose a file or drop it here"), h("span", {}, "PDF, HTML or Markdown, up to 200 MB. Scans are read in English and Hindi."));
  return z;
}

async function archive(live) {
  let docs = await api("documents"), tier = null, results = null, q = "";
  if (!live()) return;
  const area = h("div"), act = h("div"), counts = h("div", { class: "counts", role: "group", "aria-label": "Kind of record" });
  const search = h("input", { class: "input", type: "search", placeholder: "Search inside every record", "aria-label": "Search inside every record" });
  const head = h("p", { class: "sub" });
  const draw = () => {
    head.textContent = `${plural(docs.length, "record")}, ${plural(docs.reduce((n, d) => n + d.passages, 0), "searchable passage")}. Each file is kept as fetched, with its fingerprint.`;
    counts.replaceChildren(...[[null, "All records"], ["IN_OFFICIAL", "Official records"], ["IN_NEWS", "Press reports"], ["GLOBAL_FALLBACK", "Foreign sources"]].map(([t, name]) =>
      h("button", { type: "button", "aria-pressed": String(tier === t), onclick: () => { tier = t; q ? find() : draw(); } }, h("span", { class: "meta" }, name),
        h("strong", {}, docs.filter(d => !t || d.tier === t).length))));
    const rows = docs.filter(d => !tier || d.tier === tier);
    area.replaceChildren(results ? h("section", { class: "panel" },
      h("header", {}, h("h2", {}, results.length ? `Best ${results.length} passages for “${q}”` : `Nothing matches “${q}”`), h("button", { class: "link", type: "button", onclick: () => { results = null; q = search.value = ""; draw(); } }, "Back to all records")),
      results.map(e => h("article", { class: "pass-item" }, h("a", { class: "link", href: `#/archive/${e.doc_id}` }, e.title), " ",
        h("span", { class: "meta" }, e.page ? `Page ${e.page} ` : ""), h("p", { class: "clamp" }, e.text), h("div", { class: "sources" }, kind(e.tag),
          copyLink(e.doc_id, e.page, e.url, "cite")))))
      : rows.length ? h("section", { class: "panel scroll" }, h("table", { class: "fold" },
        h("thead", {}, h("tr", {}, h("th", {}, "Record"), h("th", {}, "Kind"), h("th", { class: "n" }, "Pages"), h("th", { class: "n" }, "Passages"), h("th", { class: "n" }, "Archived"))),
        h("tbody", {}, rows.map(d => h("tr", {},
          h("td", { class: "rec" }, h("a", { href: `#/archive/${d.id}` }, d.title), h("span", { class: "meta" }, host(d.url) || "Local file")),
          h("td", {}, kind(TIER[d.tier])), h("td", { class: "n" }, d.pages ?? h("span", { class: "dash" }, "–")), h("td", { class: "n" }, d.passages), h("td", { class: "n" }, day(d.fetched_at)))))))
      : h("div", { class: "panel empty" }, h("strong", {}, docs.length ? "No records of this kind yet" : "The archive is empty"), "Add a web address or a file to start."));
  };
  const find = async () => {
    q = search.value.trim();
    if (!q) { results = null; return draw(); }
    try { results = await api(`search?${new URLSearchParams({ q, ...(tier ? { tier } : {}) })}`); draw(); } catch (e) { area.replaceChildren(failed(e)); }
  };
  main.replaceChildren(
    h("div", { class: "title-row" }, h("div", {}, h("h1", {}, "Archive"), head), !DEMO && h("button", { class: "btn primary", type: "button", onclick: addDialog }, "Add a record")),
    act, counts, h("form", { class: "searchbar", role: "search", onsubmit: e => { e.preventDefault(); find(); } }, search, h("button", { class: "btn" }, "Search")), area);
  draw();
  const poll = async (wait = 0) => {
    const s = await api("status").catch(() => null);
    if (!live()) return;
    if (s) {
      act.replaceChildren(s.activity.length ? h("section", { class: "panel notice-list" }, h("ul", { class: "activity" }, s.activity.slice(0, 4).map(a => h("li", {},
        h("span", { class: "what", title: a.label }, a.doc_id ? h("a", { class: "link", href: `#/archive/${a.doc_id}` }, a.label) : a.label),
        h("span", { class: "how " + a.status }, a.status === "running" ? "Reading…" : a.detail, a.card && a.status === "needs_you" ? h("a", { class: "link", href: `#/lookups/${a.card}` }, " Open lookup") : ""))))) : "");
      if (s.records !== docs.length) { docs = await api("documents"); if (!live()) return; if (!results) draw(); refreshShell(); }
      if (s.activity.some(a => a.status === "running")) wait = 0;
    }
    if (wait < 10) setTimeout(() => live() && poll(wait + 1), 2000); // keeps watching ~20 s after things settle
  };
  if (!DEMO) poll();
}

async function record(id, live) {
  const d = await api(`documents/${id}`);
  if (!live()) return;
  const out = h("div"), list = h("div");
  const add = items => list.append(...items.map(p => h("article", { class: "pass-item" }, h("span", { class: "meta" }, p.page ? `Page ${p.page}` : p.section === "top" ? "Start" : p.section, p.ocr ? ", read by OCR: check against the scan" : ""), h("p", {}, p.text))));
  add(d.items);
  let shown = d.items.length;
  const more = h("button", { class: "btn", type: "button", onclick: async () => { const r = await api(`documents/${id}?offset=${shown}`); add(r.items); shown += r.items.length; label(); } });
  const label = () => { more.textContent = `Show more (${shown} of ${d.passages})`; more.hidden = shown >= d.passages; };
  label();
  const extract = h("button", { class: "btn", type: "button", onclick: async () => {
    extract.disabled = true; extract.textContent = "Reading the contract…";
    try {
      const t = await api(`documents/${id}/tender`, { method: "POST" }), v = x => x ?? h("span", { class: "dash" }, "–");
      out.replaceChildren(h("section", { class: "panel pad" }, h("h2", {}, "Contract details"), h("p", { class: "sub" }, "Extracted by the language model. Check against the document before relying on it."),
        h("dl", { class: "facts spaced" }, [["Reference", t.tender_id], ["Title", t.title], ["Authority", t.authority], ["Operator", t.operator], ["Buses", t.bus_count?.toLocaleString("en-IN")],
          ...Object.entries(t.dates).filter(x => x[1]).map(([k, x]) => [k.replace(/_/g, " ").replace(/^./, c => c.toUpperCase()), x])].flatMap(([k, x]) => [h("dt", {}, k), h("dd", {}, v(x))])),
        t.driver_clauses.length > 0 && h("h2", {}, "Driver clauses"), t.driver_clauses.length > 0 && h("ol", { class: "notings" }, t.driver_clauses.map((c, i) => h("li", { class: "noting" }, h("span", { class: "margin" }, i + 1), h("div", { class: "body" }, h("p", {}, c)))))));
    } catch (e) { out.replaceChildren(failed(e)); }
    extract.disabled = false; extract.textContent = "Extract contract details";
  } }, "Extract contract details");
  main.replaceChildren(
    h("p", { class: "sub" }, h("a", { class: "link", href: "#/archive" }, "Archive")),
    h("div", { class: "title-row" }, h("div", {}, h("h1", { class: d.title.length > 60 ? "long" : null }, d.title), h("p", { class: "sub" }, kind(TIER[d.tier]))),
      h("div", { class: "actions" }, d.tier === "IN_OFFICIAL" && status.model && (!DEMO || d.tender) && extract, copyLink(id, null, d.url, "btn primary"))),
    h("div", { class: "stack" }, h("section", { class: "panel pad" }, h("dl", { class: "facts" },
      h("dt", {}, "Source"), h("dd", {}, d.url ? h("a", { class: "link", href: d.url, target: "_blank", rel: "noreferrer noopener" }, d.url) : d.label),
      h("dt", {}, "Archived"), h("dd", {}, day(d.fetched_at)),
      h("dt", {}, "Fingerprint"), h("dd", {}, `SHA-256 ${d.sha256}`),
      d.pages && [h("dt", {}, "Length"), h("dd", {}, plural(d.pages, "page"))])), out,
      h("section", { class: "panel" }, h("header", {}, h("h2", {}, "Text"), h("p", { class: "meta" }, DEMO ? "This demo includes only the pages its answers cite" : plural(d.passages, "passage"))), list), more));
}

// ---------- lookups ----------
async function lookups(id, live) {
  const cards = await api("cards");
  if (!live()) return;
  const open = cards.filter(c => c.open), c = cards.find(x => x.id === id) || (matchMedia("(min-width: 861px)").matches ? open[0] || cards[0] : null);
  const by = x => /^Open in/.test(x.portal) ? host(x.url) : x.portal.split("→")[0].trim();
  const about = x => /^Open in/.test(x.portal) ? why(x) : x.fields.filter(f => /police station|^year|fir year|fir no|url|search string/i.test(f.name) && !f.value.startsWith("(")).map(f => bare(f.value)).slice(0, 3).join(", ") || why(x);
  main.replaceChildren(
    h("div", { class: "title-row" }, h("div", {}, h("h1", {}, "Lookups to do"),
      h("p", { class: "sub" }, "KhojNet never solves CAPTCHAs. It prepares the search, you run it, and the result joins the archive."))),
    cards.length ? h("div", { class: "inbox" + (id && c ? " has-item" : "") },
      h("nav", { class: "panel inbox-list", "aria-label": "Lookups" }, cards.map(x => h("a", { href: `#/lookups/${x.id}`, "aria-current": x === c ? "true" : null },
        h("strong", {}, by(x)), h("span", { class: "meta" }, about(x), x.open ? "" : ". Done")))),
      c ? lookup(c, live) : "")
      : h("div", { class: "panel empty" }, h("strong", {}, "Nothing to look up"), "When an official record is behind a CAPTCHA, the prepared search appears here."));
}

const bare = v => v.replace(/\*\*/g, "").replace(/ \((IPC before|date of|or ).*\)$/, "");
const why = c => /^blocked/.test(c.reason) ? "The site refused automated access" : /^script shell/.test(c.reason) ? "The page only works interactively"
  : /^(captcha|gated)/i.test(c.reason) ? "The portal asks for a CAPTCHA or login" : c.reason[0].toUpperCase() + c.reason.slice(1);

function lookup(c, live) {
  const note = h("div");
  const wait = async () => {
    for (let i = 0; i < 400 && live(); i++) {
      await new Promise(r => setTimeout(r, 1500));
      const now = (await api("cards").catch(() => [])).find(x => x.id === c.id);
      const bad = (await api("status").catch(() => ({ activity: [] }))).activity.find(a => a.card === c.id && a.status === "failed");
      if (!live()) return;
      if (bad) return note.replaceChildren(failed(new Error(bad.detail)));
      if (now && !now.open) { say("Record added"); return route(); }
    }
  };
  return h("section", { class: "panel" },
    h("header", {}, h("div", {}, h("h2", {}, /^Open in/.test(c.portal) ? "Save this page by hand" : c.portal), h("p", { class: "meta" }, why(c))), h("a", { class: "link", href: "#/lookups" }, "All lookups")),
    !c.open && h("div", { class: "step" }, h("strong", {}, "Done."), " The record you saved is in the archive."),
    h("div", { class: "step" }, h("h2", {}, "Open the portal"), h("a", { class: "btn", href: c.url, target: "_blank", rel: "noreferrer noopener" }, `Open ${host(c.url)}`)),
    h("div", { class: "step" }, h("h2", {}, "Enter these values"), h("ul", { class: "values" }, c.fields.map(f => {
      const v = f.value.replace(/\*\*/g, ""), no = v.startsWith("(");
      return h("li", {}, h("span", { class: "k" }, f.name), h("span", { class: "v" + (no ? " no" : "") }, no ? v.slice(1, -1).replace(/^./, x => x.toUpperCase()) : v),
        no ? h("span") : copyBtn(bare(v), "Copy", "link"));
    }))),
    c.open && !DEMO && h("div", { class: "step" }, h("h2", {}, "Save what you find"), note, dropZone(f => {
      note.replaceChildren(h("p", { class: "notice" }, `Adding ${f.name}…`));
      send(f, c.folder, c.id).then(wait, e => note.replaceChildren(failed(e)));
    })));
}

refreshShell().catch(() => {}).then(() => { lastPage = location.hash.split("/").slice(0, 3).join("/"); route(); });
