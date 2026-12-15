/* The writing page: editor + autosave + SEO panel + outline + history. Uses QREditorLib (qr-editor.js) and QRMedia. */
(function () {
  "use strict";
  const form = document.getElementById("writer");
  if (!form || !window.QREditorLib) return;
  const $ = (s) => form.querySelector(s);
  const D = form.dataset;
  const csrf = form.querySelector("[name=csrfmiddlewaretoken]").value;
  const bodyInput = $("textarea[name=body]");
  const versionInput = $("input[name=version]");
  const featuredInput = $("input[name=featured]");
  const state = document.getElementById("w-state");
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  let dirty = false, saving = false, timer = null, conflict = false, submitting = false;

  function say(text, bad) { state.textContent = text; state.classList.toggle("err", !!bad); }

  async function rewrite(action, text) {
    const f = new FormData();
    f.append("action", action); f.append("text", text);
    const r = await fetch(D.rewrite, { method: "POST", body: f, headers: { "X-CSRFToken": csrf }, credentials: "same-origin" });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(d.error || "The AI didn't answer. Try again.");
    return d.text;
  }

  const ed = QREditorLib.mount({
    el: document.getElementById("w-editor"),
    content: bodyInput.value,
    site: D.site || null,
    siteUrl: D.siteUrl,
    placeholder: D.kind === "magnet" ? "Start writing, or type / for a checklist, headings, tables…" : null,
    ai: D.rewrite ? rewrite : null,
    notify: (t, bad) => say(t, bad),
    onChange: () => changed(),
    onSave: () => { form.querySelector("button[value=save]").click(); },
  });

  /* ---------- autosave ---------- */
  function changed() {
    dirty = true;
    say("Unsaved changes");
    clearTimeout(timer);
    timer = setTimeout(autosave, 2500);
    refresh();
  }
  async function autosave() {
    if (!dirty || saving || conflict || submitting) return;
    saving = true;
    say("Saving…");
    bodyInput.value = ed.getHTML();
    const f = new FormData();
    ["title", "slug", "excerpt", "meta_title", "meta_description", "focus_keyword", "categories", "tags"].forEach((n) => {
      const el = form.querySelector("[name=" + n + "]");
      if (el) f.append(n, el.value);
    });
    f.append("body", bodyInput.value);
    f.append("featured", featuredInput.value);
    f.append("version", versionInput.value);
    dirty = false;
    try {
      const r = await fetch(D.autosave, { method: "POST", body: f, headers: { "X-CSRFToken": csrf }, credentials: "same-origin" });
      const d = await r.json().catch(() => ({}));
      if (r.status === 409) {
        conflict = true; dirty = true;
        say(d.by + " saved this at " + d.at + ". Press Save: your version will be kept in History.", true);
      } else if (!r.ok) {
        dirty = true;
        say("Couldn't save (" + r.status + "). Still trying…", true);
        timer = setTimeout(autosave, 10000);
      } else {
        versionInput.value = d.version;
        say("Saved " + d.saved_at);
        if (!document.querySelector('[data-pane="history"]').hidden) loadHistory();
      }
    } catch (e) {
      dirty = true;
      say("Offline. Your changes are safe on this page; saving when the connection is back…", true);
      timer = setTimeout(autosave, 8000);
    }
    saving = false;
  }
  form.addEventListener("input", (e) => { if (e.target.closest(".qe")) return; if (e.target.name && e.target.name !== "do") changed(); });
  form.addEventListener("submit", () => { submitting = true; bodyInput.value = ed.getHTML(); });
  window.addEventListener("beforeunload", (e) => { if (dirty && !submitting) { e.preventDefault(); e.returnValue = ""; } });
  window.addEventListener("online", () => { if (dirty) autosave(); });

  /* ---------- tabs ---------- */
  form.querySelectorAll(".w-tabs button").forEach((b) => b.addEventListener("click", () => {
    form.querySelectorAll(".w-tabs button").forEach((x) => x.classList.toggle("on", x === b));
    form.querySelectorAll(".w-pane").forEach((p) => { p.hidden = p.dataset.pane !== b.dataset.tab; });
    if (b.dataset.tab === "history") loadHistory();
  }));

  /* ---------- stats, outline, SEO ---------- */
  const titleEl = $("input[name=title]");
  const slugEl = $("#w-slug");
  let slugTouched = slugEl && !!slugEl.value;
  if (slugEl) slugEl.addEventListener("input", () => { slugTouched = true; });
  const slugify = (s) => s.toLowerCase().normalize("NFKD").replace(/[̀-ͯ]/g, "").replace(/['’]/g, "").replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 80);
  titleEl.addEventListener("input", () => { if (slugEl && !slugTouched) slugEl.value = slugify(titleEl.value); });
  if (slugEl && !slugEl.value && titleEl.value) slugEl.value = slugify(titleEl.value);

  function cut(s, n) { return s.length > n ? s.slice(0, n - 1).trimEnd() + "…" : s; }

  function refresh() {
    const words = ed.words();
    document.getElementById("w-words").textContent = words.toLocaleString() + " word" + (words === 1 ? "" : "s");
    document.getElementById("w-read").textContent = Math.max(1, Math.round(words / 238)) + " min read";
    document.getElementById("w-chars").textContent = ed.characters().toLocaleString() + " characters";
    const hs = ed.headings();
    document.getElementById("w-outline").innerHTML = hs.length
      ? hs.map((h, i) => '<button type="button" class="lv' + h.level + '" data-i="' + i + '">' + esc(h.text || "(empty heading)") + "</button>").join("")
      : '<p class="muted small">Headings show here as you add them. Type ## and a space to start one.</p>';
    document.getElementById("w-outline").onclick = (e) => { const b = e.target.closest("button"); if (b) ed.goTo(hs[+b.dataset.i].pos); };

    const kwEl = $("#w-kw");
    if (!kwEl) return;
    const mt = $("#w-mt"), md = $("#w-md");
    const seoTitle = mt.value.trim() || titleEl.value.trim();
    const desc = md.value.trim();
    document.getElementById("w-mt-n").textContent = seoTitle.length + " / 60";
    document.getElementById("w-md-n").textContent = desc.length + " / 155";
    let host = D.siteUrl;
    try { host = new URL(D.siteUrl).hostname; } catch (e) { /* keep */ }
    document.getElementById("serp-url").textContent = host + (slugEl && slugEl.value ? " › " + slugEl.value.replace(/-/g, " ") : "");
    document.getElementById("serp-title").textContent = cut(seoTitle || "Your title shows here", 60);
    const html = ed.getHTML();
    const tmp = document.createElement("div"); tmp.innerHTML = html.replace(/<\/(p|h\d|li|td|th|figcaption|blockquote)>/g, " $&");
    if (window.QRBrief) window.QRBrief.update((tmp.textContent || "").replace(/\s+/g, " "), hs);
    document.getElementById("serp-desc").textContent = cut(desc || (tmp.textContent || "").replace(/\s+/g, " ").trim() || "Your meta description shows here.", 158);
    let featured = {};
    try { featured = JSON.parse(featuredInput.value || "{}"); } catch (e) { featured = {}; }
    const res = QREditorLib.analyze({
      kind: D.kind, title: titleEl.value, metaTitle: mt.value, metaDesc: desc, slug: slugEl ? slugEl.value : "",
      keyword: kwEl.value, html, siteUrl: D.siteUrl, featured: featured.id, excerpt: ($("textarea[name=excerpt]") || {}).value,
    });
    const sc = document.getElementById("w-score");
    sc.textContent = res.score;
    sc.className = "w-score " + (res.score >= 80 ? "good" : res.score >= 55 ? "warn" : "bad");
    document.getElementById("w-checks").innerHTML = res.checks.map((c) => '<div class="w-check ' + c.state + '"><span class="dot ' + (c.state === "good" ? "good" : c.state === "warn" ? "warning" : "critical") + '"></span>' + esc(c.msg) + "</div>").join("");
    const r = res.readability;
    document.getElementById("w-readability").innerHTML = r.words >= 100
      ? '<div class="kv"><span>Reading ease</span><span>' + r.flesch + " · " + r.grade + '</span></div><div class="kv"><span>Average sentence</span><span>' + r.avgSentence + ' words</span></div><div class="kv"><span>Long sentences</span><span>' + r.longPct + '%</span></div><div class="kv"><span>Passive voice</span><span>' + r.passivePct + "%</span></div>"
      : "";
  }
  ["#w-kw", "#w-mt", "#w-md", "#w-slug"].forEach((s) => { const el = $(s); if (el) el.addEventListener("input", refresh); });
  titleEl.addEventListener("input", refresh);
  refresh();

  /* ---------- featured image ---------- */
  const feat = document.getElementById("w-feat");
  function showFeatured() {
    let f = {};
    try { f = JSON.parse(featuredInput.value || "{}"); } catch (e) { f = {}; }
    if (feat) feat.innerHTML = f.url ? '<img src="' + esc(f.url) + '" alt="' + esc(f.alt) + '">' : '<span class="muted small">None yet</span>';
  }
  const pickBtn = document.getElementById("w-feat-pick");
  if (pickBtn) pickBtn.onclick = async () => {
    const it = await QRMedia.pick({ site: D.site });
    if (it) { featuredInput.value = JSON.stringify({ id: it.id, url: it.url, alt: it.alt }); showFeatured(); changed(); }
  };
  const clearBtn = document.getElementById("w-feat-clear");
  if (clearBtn) clearBtn.onclick = () => { featuredInput.value = "{}"; showFeatured(); changed(); };
  showFeatured();

  /* ---------- history ---------- */
  const prev = document.getElementById("w-preview");
  let prevRev = null;
  async function loadHistory() {
    const box = document.getElementById("w-history");
    try {
      const d = await (await fetch(D.revisions, { credentials: "same-origin" })).json();
      box.innerHTML = d.revisions.length ? d.revisions.map((r) => '<button type="button" data-id="' + r.id + '"><b>' + esc(r.at) + '</b><span class="muted small">' + esc(r.note) + (r.by ? " · " + esc(r.by) : "") + " · " + r.words + " words</span></button>").join("")
        : '<p class="muted small">No saved versions yet.</p>';
    } catch (e) { box.innerHTML = '<p class="err small">Couldn\'t load the history.</p>'; }
  }
  document.getElementById("w-history").addEventListener("click", async (e) => {
    const b = e.target.closest("button"); if (!b) return;
    const d = await (await fetch(D.revisions + "?id=" + b.dataset.id, { credentials: "same-origin" })).json();
    prevRev = d;
    document.getElementById("w-prev-title").textContent = d.title || "Untitled";
    document.getElementById("w-prev-meta").textContent = d.at + (d.by ? " · " + d.by : "");
    document.getElementById("w-prev-body").innerHTML = d.body;  // already cleaned on the server
    prev.hidden = false;
  });
  document.getElementById("w-prev-close").onclick = () => { prev.hidden = true; };
  document.getElementById("w-prev-restore").onclick = () => {
    if (!prevRev) return;
    titleEl.value = prevRev.title;
    ed.setHTML(prevRev.body);
    prev.hidden = true;
    changed();
    say("Restored the version from " + prevRev.at + ". Undo (Ctrl+Z) to go back.");
  };

  /* ---------- more menu, focus mode, exports ---------- */
  const menu = form.querySelector(".w-menu");
  document.getElementById("w-more-btn").onclick = () => { menu.hidden = !menu.hidden; };
  document.addEventListener("mousedown", (e) => { if (!e.target.closest(".w-more")) menu.hidden = true; });
  function download(name, type, text) {
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([text], { type }));
    a.download = name; a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  }
  const fileBase = () => (slugify(titleEl.value) || "draft");
  menu.addEventListener("click", async (e) => {
    const x = e.target.dataset.x; if (!x) return;
    menu.hidden = true;
    const html = ed.getHTML();
    if (x === "copy") { await navigator.clipboard.writeText(html); say("Copied the HTML."); }
    else if (x === "html") download(fileBase() + ".html", "text/html", "<h1>" + esc(titleEl.value) + "</h1>\n" + html);
    else if (x === "md") download(fileBase() + ".md", "text/markdown", "# " + titleEl.value + "\n\n" + QREditorLib.toMarkdown(html));
    else if (x === "keys") document.getElementById("w-keys").hidden = false;
  });
  document.querySelectorAll("[data-close]").forEach((b) => b.addEventListener("click", () => { b.closest(".qr-modal").hidden = true; }));
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") document.querySelectorAll(".qr-modal").forEach((m) => { if (m.id) m.hidden = true; }); });
  document.getElementById("w-focus").onclick = () => {
    document.body.classList.toggle("writing-focus");
    document.getElementById("w-focus").classList.toggle("on");
  };
  const aiBtn = document.getElementById("w-ai");
  if (aiBtn && ed.words() > 0) aiBtn.addEventListener("click", (e) => {
    if (!confirm("Replace the current text with a new AI draft? The current version is kept in History.")) e.preventDefault();
  });
})();
