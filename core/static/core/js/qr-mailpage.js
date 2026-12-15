/* The email page around the builder: subject fields, autosave, preview + checks, templates, custom audience rules. */
(function () {
  "use strict";
  const cfgEl = document.getElementById("mb-config");
  const form = document.getElementById("mb-form");
  if (!cfgEl || !form || !window.QREditorLib) return;
  const cfg = JSON.parse(cfgEl.textContent);
  const csrf = form.querySelector("[name=csrfmiddlewaretoken]").value;
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const $ = (id) => document.getElementById(id);
  const state = $("mb-state");
  const say = (t, bad) => { state.textContent = t; state.classList.toggle("err", !!bad); };
  let version = cfg.version, dirty = false, saving = false, timer = null, submitting = false;

  async function postJSON(url, data) {
    const r = await fetch(url, { method: "POST", body: JSON.stringify(data), credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-CSRFToken": csrf } });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) { const e = new Error(d.error || (d.conflict ? d.by + " saved this at " + d.at + "." : "Something went wrong (" + r.status + ").")); e.data = d; e.status = r.status; throw e; }
    return d;
  }

  const builder = QREditorLib.mountMail({
    el: $("mb-host"), doc: cfg.doc, site: cfg.site, brand: cfg.brand, sections: cfg.sections, mergeTags: cfg.mergeTags, footer: cfg.footer,
    notify: say,
    onChange: () => changed(),
    saveSection: async (name, row) => {
      const shared = window.confirm("Make this section available for every client? (OK = every client, Cancel = just this client)");
      return postJSON(cfg.urls.saveSection, { name, row, shared });
    },
  });
  if (!cfg.editable) $("mb-host").querySelectorAll("button,input,select").forEach((x) => { x.disabled = true; });

  /* ---------- autosave ---------- */
  const subj = $("mb-subject"), pre = $("mb-pre");
  function changed() {
    if (!cfg.editable) return;
    dirty = true; say("Unsaved changes");
    clearTimeout(timer); timer = setTimeout(save, 2000);
  }
  async function save() {
    if (!dirty || saving || submitting) return;
    saving = true; dirty = false; say("Saving…");
    try {
      const d = await postJSON(cfg.urls.save, { doc: builder.get(), subject: subj.value, preheader: pre.value, version });
      version = d.version; say("Saved " + d.saved_at);
    } catch (e) {
      dirty = true;
      if (e.status === 409) say(e.message + " Reload the page to see their changes (yours will be lost), or press Save to keep yours.", true);
      else { say("Couldn't save. Trying again…", true); timer = setTimeout(save, 8000); }
    }
    saving = false;
  }
  [subj, pre].forEach((el) => el && el.addEventListener("input", () => { counts(); changed(); }));
  function counts() { const n = subj.value.length; $("mb-subject-n").textContent = n ? n + " characters" + (n > 60 ? " (long)" : "") : ""; }
  counts();
  document.querySelectorAll(".mb-tag").forEach((sel) => sel.addEventListener("change", () => {
    const input = $(sel.dataset.for), k = sel.value; sel.value = "";
    if (!k) return;
    const tag = "{{" + k + (k === "first_name" ? "|there" : "") + "}}";
    const p = input.selectionStart == null ? input.value.length : input.selectionStart;
    input.value = input.value.slice(0, p) + tag + input.value.slice(input.selectionEnd || p);
    input.focus(); counts(); changed();
  }));
  form.addEventListener("submit", (e) => {
    const btn = e.submitter;
    if (btn && btn.dataset.confirm && !window.confirm(btn.dataset.confirm)) { e.preventDefault(); return; }
    submitting = true;
    form.querySelector("input[name=doc]").value = JSON.stringify(builder.get());
    syncRules();
  });
  window.addEventListener("beforeunload", (e) => { if (dirty && !submitting) { e.preventDefault(); e.returnValue = ""; } });

  /* ---------- preview and checks ---------- */
  const prev = $("mb-prev"), frame = $("mb-prev-iframe");
  let lastPreview = null;
  async function preview(links) {
    prev.hidden = false;
    $("mb-checks").innerHTML = '<p class="muted small">' + (links ? "Opening every link…" : "Checking…") + "</p>";
    try {
      const d = await postJSON(cfg.urls.preview, { doc: builder.get(), subject: subj.value, preheader: pre.value, links: !!links });
      lastPreview = d;
      frame.srcdoc = d.html;
      $("mb-prev-text").textContent = d.text;
      $("mb-prev-subject").textContent = d.subject || "(no subject)";
      $("mb-prev-pre").textContent = d.preheader ? " — " + d.preheader : "";
      $("mb-kb").textContent = "Size: " + d.kb + " KB (Gmail cuts emails over 102 KB).";
      $("mb-checks").innerHTML = d.checks.map((c) => '<div class="w-check ' + c.state + '"><span class="dot ' + (c.state === "good" ? "good" : c.state === "warn" ? "warning" : "critical") + '"></span>' + esc(c.msg) + "</div>").join("");
    } catch (e) { $("mb-checks").innerHTML = '<p class="err small">' + esc(e.message) + "</p>"; }
  }
  $("mb-preview").onclick = () => preview(false);
  $("mb-links").onclick = () => preview(true);
  $("mb-prev-size").addEventListener("click", (e) => {
    const b = e.target.closest("button"); if (!b) return;
    $("mb-prev-size").querySelectorAll("button").forEach((x) => x.classList.toggle("on", x === b));
    const w = b.dataset.w;
    frame.hidden = w === "text"; $("mb-prev-text").hidden = w !== "text";
    frame.style.width = w === "phone" ? "375px" : "100%";
  });
  document.querySelectorAll(".qr-modal [data-close]").forEach((b) => b.addEventListener("click", () => { b.closest(".qr-modal").hidden = true; }));
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") document.querySelectorAll(".qr-modal").forEach((m) => { if (m.id && m.id.startsWith("mb-")) m.hidden = true; }); });

  /* ---------- templates ---------- */
  const tpl = $("mb-tpl");
  async function showTemplates() {
    tpl.hidden = false;
    const list = $("mb-tpl-list");
    list.innerHTML = '<p class="muted small">Loading…</p>';
    const d = await (await fetch(cfg.urls.templates, { credentials: "same-origin" })).json();
    list.innerHTML = d.starters.map((s) => '<button type="button" data-starter="' + s.key + '"><b>' + esc(s.name) + "</b><span>" + esc(s.about) + "</span></button>").join("") +
      (d.saved.length ? '<h4 style="grid-column:1/-1">Saved</h4>' + d.saved.map((s) => '<button type="button" data-saved="' + s.id + '"><b>' + esc(s.name) + "</b><span>" + (s.shared ? "Every client" : "This client") + (s.by ? " · " + esc(s.by) : "") + "</span></button>").join("") : "");
  }
  $("mb-tpl-list") && $("mb-tpl-list").addEventListener("click", async (e) => {
    const b = e.target.closest("button"); if (!b) return;
    if (!window.confirm("Replace what's in the email now with this template? (Undo brings it back.)")) return;
    const d = await postJSON(cfg.urls.templates, b.dataset.starter ? { starter: b.dataset.starter } : { saved: +b.dataset.saved });
    builder.set(d.doc);
    if (d.subject && !subj.value) subj.value = d.subject;
    if (d.preheader && !pre.value) pre.value = d.preheader;
    tpl.hidden = true; changed();
  });
  if ($("mb-templates")) $("mb-templates").onclick = showTemplates;
  if ($("mb-save-template")) $("mb-save-template").onclick = async () => {
    const name = window.prompt("Name this template (e.g. “Monthly newsletter”)");
    if (!name) return;
    await save();
    const shared = window.confirm("Let every client use this template? (OK = every client, Cancel = just this client)");
    try { await postJSON(cfg.urls.saveTemplate, { name, shared }); say("Saved as a template."); } catch (e) { say(e.message, true); }
  };
  if (cfg.editable && cfg.fresh) showTemplates();

  /* ---------- custom audience rules ---------- */
  const rulesBox = $("mb-rules");
  const aud = $("mb-aud");
  const defsEl = $("mb-rules-def");
  let rules = [];
  function syncRules() { if (rulesBox) rulesBox.querySelector("input[name=rules]").value = JSON.stringify(rules); }
  if (rulesBox && defsEl) {
    const defs = JSON.parse(defsEl.textContent);
    const camps = JSON.parse(($("mb-campaigns") || { textContent: "[]" }).textContent);
    try { rules = JSON.parse(rulesBox.querySelector("input[name=rules]").value || "[]"); } catch (e) { rules = []; }
    const draw = () => {
      $("mb-rule-list").innerHTML = rules.map((r, i) => {
        const def = defs.find((d) => d[0] === r.field) || defs[0];
        const value = def[2] === "yesno" ? '<select data-v="' + i + '"><option value="yes"' + (r.value === "yes" ? " selected" : "") + '>Yes</option><option value="no"' + (r.value === "no" ? " selected" : "") + ">No</option></select>"
          : def[2] === "campaign" ? '<select data-v="' + i + '">' + camps.map((c) => '<option value="' + c.id + '"' + (+r.value === c.id ? " selected" : "") + ">" + esc(c.name) + "</option>").join("") + "</select>"
          : '<input data-v="' + i + '" type="' + (def[2] === "days" ? "number" : "text") + '" value="' + esc(r.value) + '" class="input-sm">';
        return '<div class="mb-rule"><select data-f="' + i + '">' + defs.map((d) => '<option value="' + d[0] + '"' + (d[0] === r.field ? " selected" : "") + ">" + esc(d[1]) + "</option>").join("") + "</select>" + value +
          '<button type="button" class="btn btn-sm btn-quiet" data-del="' + i + '" aria-label="Remove rule">✕</button></div>';
      }).join("") || '<p class="muted small">No rules yet.</p>';
      syncRules();
    };
    $("mb-rule-list").addEventListener("change", (e) => {
      const t = e.target;
      if (t.dataset.f) { rules[+t.dataset.f] = { field: t.value, value: "" }; draw(); }
      if (t.dataset.v) { rules[+t.dataset.v].value = t.value; syncRules(); }
    });
    $("mb-rule-list").addEventListener("input", (e) => { if (e.target.dataset.v) { rules[+e.target.dataset.v].value = e.target.value; syncRules(); } });
    $("mb-rule-list").addEventListener("click", (e) => { const d = e.target.closest("[data-del]"); if (d) { rules.splice(+d.dataset.del, 1); draw(); } });
    const add = $("mb-rule-add");
    if (add) add.onclick = () => { rules.push({ field: "tag", value: "" }); draw(); };
    const tagf = $("mb-tagf");
    const showAud = () => { rulesBox.hidden = aud.value !== "custom"; if (tagf) tagf.hidden = aud.value !== "tag"; };
    aud.addEventListener("change", showAud); showAud();
    draw();
  }
  const ab = form.querySelector("details.mb-ab");
  if (ab) ab.addEventListener("toggle", () => { $("mb-ab-on").value = ab.open ? "1" : "0"; });
})();
