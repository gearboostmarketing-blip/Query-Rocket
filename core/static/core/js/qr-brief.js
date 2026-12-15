/* Copy Rocket brief: builds the brief and scores the draft against it as you type. qr-writer.js calls QRBrief.update(). */
(function () {
  "use strict";
  const box = document.getElementById("brief");
  if (!box) return;
  const form = document.getElementById("writer");
  const csrf = form.querySelector("[name=csrfmiddlewaretoken]").value;
  const url = box.dataset.url;
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  let brief = null, lastText = "", lastHeads = [], polling = null;

  function count(text, term) {
    const re = new RegExp("(^|[^a-z0-9])" + term.replace(/[.*+?^${}()|[\]\\]/g, "\\$&").replace(/ /g, "[\\s-]+") + "s?(?=[^a-z0-9]|$)", "g");
    return (text.match(re) || []).length;
  }

  function render() {
    if (!brief || brief.status !== "ready") return;
    $("b-out").hidden = false;
    const text = " " + lastText.toLowerCase() + " ";
    const words = lastText.trim() ? lastText.trim().split(/\s+/).length : 0;
    const w = brief.words || {};
    const lo = w.low || 0, hi = w.high || 0, med = w.median || 0;
    $("b-words").textContent = words.toLocaleString() + (med ? " / about " + med.toLocaleString() : "");
    $("b-bar").style.width = Math.min(100, med ? Math.round(100 * words / med) : 0) + "%";
    $("b-bar").className = words >= lo && (!hi || words <= hi * 1.3) ? "good" : words < lo ? "warn" : "over";
    $("b-target").textContent = med ? "Top pages run " + lo.toLocaleString() + "–" + hi.toLocaleString() + " words. Cover the topic well; length follows." : "";
    let used = 0, lenOk = med ? Math.min(1, words / Math.max(1, lo)) : 1;
    $("b-terms").innerHTML = brief.terms.map((t) => {
      const n = count(text, t.term);
      const state = n === 0 ? "none" : n < t.low ? "low" : n > t.high * 2 ? "over" : "good";
      if (n > 0) used += n >= t.low ? 1 : 0.5;
      return '<span class="b-term b-' + state + '" title="Top pages use it ' + t.low + "–" + t.high + " times (" + t.pages + ' of them)">' + esc(t.term) + " <b>" + n + "/" + t.low + (t.high > t.low ? "–" + t.high : "") + "</b></span>";
    }).join("") || '<p class="muted small">Not enough in common between the top pages to suggest words.</p>';
    $("b-tcount").textContent = brief.terms.length ? "You use " + Math.round(used) + " of " + brief.terms.length + ". Hover a word for how often top pages use it." : "";
    const headText = lastHeads.map((h) => (h.text || "").toLowerCase()).join(" ") + " " + text;
    $("b-qs").innerHTML = brief.questions.map((q) => {
      const key = q.toLowerCase().replace(/[^a-z0-9 ]/g, "").split(" ").filter((x) => x.length > 3);
      const hit = key.length && key.filter((k) => headText.includes(k)).length / key.length >= 0.6;
      return '<li class="' + (hit ? "b-hit" : "") + '">' + esc(q) + "</li>";
    }).join("") || '<li class="muted">No common questions found.</li>';
    const qHit = brief.questions.length ? $("b-qs").querySelectorAll(".b-hit").length / brief.questions.length : 1;
    const termScore = brief.terms.length ? used / brief.terms.length : 1;
    const score = Math.round(100 * (0.6 * termScore + 0.25 * lenOk + 0.15 * qHit));
    const sc = $("b-score");
    sc.textContent = score;
    sc.className = "w-score " + (score >= 75 ? "good" : score >= 50 ? "warn" : "bad");
  }

  function show(d) {
    brief = d;
    const st = $("b-state");
    if (d.status === "queued" || d.status === "running") {
      st.textContent = "Reading the top pages… (about a minute)";
      if (!polling) polling = setInterval(load, 4000);
      return;
    }
    clearInterval(polling); polling = null;
    st.textContent = d.status === "failed" ? d.error : "";
    st.classList.toggle("err", d.status === "failed");
    if (d.need_urls || d.can_search === false) $("b-urls-box").open = true;
    if (d.status !== "ready") return;
    $("b-go").textContent = "Rebuild brief";
    $("b-made").textContent = "For “" + d.keyword + "”, made " + d.made + ".";
    $("b-results").innerHTML = d.results.map((r) => '<details class="b-res' + (r.ok ? "" : " b-skip") + '"><summary><span class="muted">' + r.pos + ".</span> " +
      '<a href="' + esc(r.url) + '" target="_blank" rel="noopener">' + esc(r.title || r.url) + "</a>" + (r.ours ? ' <span class="badge-soft accent">This site</span>' : "") +
      (r.ok ? ' <span class="muted">' + (r.words || 0).toLocaleString() + " words</span>" : ' <span class="muted">' + esc(r.skip || "") + "</span>") + "</summary>" +
      (r.headings && r.headings.length ? "<ul>" + r.headings.filter((h) => h[0] > 1).map((h) => '<li class="lv' + h[0] + '">' + esc(h[1]) + "</li>").join("") + "</ul>" : "") + "</details>").join("");
    render();
  }

  async function load() {
    try { show(await (await fetch(url, { credentials: "same-origin" })).json()); } catch (e) { /* offline: try later */ }
  }

  $("b-go").onclick = async () => {
    const kw = (form.querySelector("[name=focus_keyword]") || {}).value || "";
    if (!kw.trim()) { $("b-state").textContent = "Add a focus keyword in the SEO tab first."; return; }
    const f = new FormData();
    f.append("keyword", kw); f.append("location", $("b-loc").value); f.append("urls", $("b-urls").value);
    $("b-state").textContent = "Starting…";
    const r = await fetch(url, { method: "POST", body: f, headers: { "X-CSRFToken": csrf }, credentials: "same-origin" });
    show(await r.json());
  };

  window.QRBrief = { update(text, heads) { lastText = text || ""; lastHeads = heads || []; render(); } };
  load();
})();
