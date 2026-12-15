/* Image picker for the client's WordPress media library (through the Query Rocket Connector plugin).
   QRMedia.pick({site}) → Promise<item|null>; QRMedia.upload(file, site) → Promise<item>.
   item: {id, url, thumb, title, alt, width, height, mime, bytes} — url is on the client's own domain. */
(function () {
  "use strict";
  const csrf = () => (document.cookie.match(/(?:^|; )csrftoken=([^;]+)/) || [])[1] || (document.querySelector("[name=csrfmiddlewaretoken]") || {}).value || "";
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const kb = (n) => (!n ? "" : n > 1048576 ? (n / 1048576).toFixed(1) + " MB" : Math.round(n / 1024) + " KB");
  const root = (site) => "/images/sites/" + site + "/";

  async function asJson(r) {
    let d = {};
    try { d = await r.json(); } catch (e) { d = { error: "The server didn't answer properly. Try again." }; }
    if (!r.ok) throw new Error(d.error || "Something went wrong.");
    return d;
  }
  async function upload(file, site, alt) {
    const f = new FormData();
    f.append("file", file);
    if (alt) f.append("alt", alt);
    return asJson(await fetch(root(site) + "upload/", { method: "POST", body: f, headers: { "X-CSRFToken": csrf() }, credentials: "same-origin" }));
  }
  async function saveAlt(item, site, alt) {
    const f = new FormData();
    f.append("alt", alt);
    return asJson(await fetch(root(site) + "alt/" + item.id + "/", { method: "POST", body: f, headers: { "X-CSRFToken": csrf() }, credentials: "same-origin" }));
  }

  function pick(opts) {
    const site = opts.site;
    return new Promise((resolve) => {
      let items = [], chosen = null, page = 1, pages = 1, q = "", timer = null;
      const wrap = document.createElement("div");
      wrap.className = "qr-modal";
      wrap.innerHTML =
        '<div class="qr-modal-box" role="dialog" aria-modal="true" aria-label="WordPress media library">' +
        '<div class="qr-modal-head"><b>Media library</b><span class="muted small">from WordPress</span><input type="search" class="qm-search" placeholder="Search" aria-label="Search images"><button type="button" class="btn btn-quiet qm-close" aria-label="Close">✕</button></div>' +
        '<label class="qm-drop"><input type="file" accept="image/jpeg,image/png,image/webp,image/gif" multiple hidden><span>Drop images here or <u>choose files</u></span><small>They go into the site\'s WordPress media library. Big photos are resized and camera data (like GPS) is removed first.</small></label>' +
        '<div class="qm-msg" role="status" aria-live="polite"></div><div class="qm-grid"></div><div class="qm-more" hidden><button type="button" class="btn btn-sm btn-quiet">Load more</button></div>' +
        '<div class="qm-foot"><div class="qm-sel muted small">Pick an image</div><div class="field qm-altf" hidden><label>Describe the image (alt text)</label><input class="qm-alt" maxlength="300" placeholder="Technician checking brake pads on a pickup"></div>' +
        '<div class="qm-actions"><button type="button" class="btn btn-quiet qm-cancel">Cancel</button><button type="button" class="btn btn-primary qm-use" disabled>Use image</button></div></div></div>';
      document.body.appendChild(wrap);
      const $ = (s) => wrap.querySelector(s);
      const grid = $(".qm-grid"), msg = $(".qm-msg"), input = $("input[type=file]"), alt = $(".qm-alt");
      const prev = document.activeElement;
      const say = (t, bad) => { msg.textContent = t || ""; msg.className = "qm-msg" + (bad ? " bad" : ""); };

      function close(result) {
        document.removeEventListener("keydown", onKey);
        wrap.remove();
        if (prev && prev.focus) prev.focus();
        resolve(result);
      }
      function onKey(e) { if (e.key === "Escape") close(null); }
      document.addEventListener("keydown", onKey);

      function draw() {
        grid.innerHTML = items.length ? items.map((a) =>
          '<button type="button" class="qm-item' + (chosen && chosen.id === a.id ? " on" : "") + '" data-id="' + a.id + '" title="' + esc(a.title) + '">' +
          '<img src="' + esc(a.thumb) + '" alt="' + esc(a.alt) + '" loading="lazy"><span>' + (a.width ? a.width + "×" + a.height : "") + (a.bytes ? " · " + kb(a.bytes) : "") + (a.alt ? "" : " · <em>no description</em>") + "</span></button>").join("")
          : '<p class="muted small">Nothing here yet.</p>';
        $(".qm-more").hidden = page >= pages;
      }
      function select(a) {
        chosen = a;
        $(".qm-sel").textContent = (a.title || "Image") + (a.width ? " · " + a.width + "×" + a.height : "");
        $(".qm-altf").hidden = false;
        alt.value = a.alt || "";
        $(".qm-use").disabled = false;
        draw();
        alt.focus();
      }
      async function load(reset) {
        if (reset) { page = 1; items = []; }
        say("Loading…");
        try {
          const r = await fetch(root(site) + "library/?q=" + encodeURIComponent(q) + "&page=" + page, { credentials: "same-origin" });
          const d = await asJson(r);
          items = items.concat(d.items || []);
          pages = d.pages || 1;
          say("");
        } catch (e) { say(e.message, true); }
        draw();
      }
      async function files(list) {
        let last = null; const errs = [];
        for (const f of list) {
          say("Uploading " + f.name + "…");
          try { last = await upload(f, site); items = [last].concat(items.filter((x) => x.id !== last.id)); }
          catch (e) { errs.push(f.name + ": " + e.message); }
        }
        say(errs.join(" "), errs.length > 0);
        if (last) select(last); else draw();
      }
      grid.addEventListener("click", (e) => { const b = e.target.closest(".qm-item"); if (b) select(items.find((a) => String(a.id) === b.dataset.id)); });
      grid.addEventListener("dblclick", (e) => { if (e.target.closest(".qm-item")) $(".qm-use").click(); });
      input.addEventListener("change", () => files(input.files));
      const drop = $(".qm-drop");
      ["dragenter", "dragover"].forEach((t) => drop.addEventListener(t, (e) => { e.preventDefault(); drop.classList.add("over"); }));
      ["dragleave", "drop"].forEach((t) => drop.addEventListener(t, (e) => { e.preventDefault(); drop.classList.remove("over"); }));
      drop.addEventListener("drop", (e) => files(e.dataTransfer.files));
      $(".qm-search").addEventListener("input", (e) => { clearTimeout(timer); timer = setTimeout(() => { q = e.target.value.trim(); load(true); }, 300); });
      $(".qm-more button").onclick = () => { page += 1; load(false); };
      $(".qm-close").onclick = $(".qm-cancel").onclick = () => close(null);
      wrap.addEventListener("mousedown", (e) => { if (e.target === wrap) close(null); });
      alt.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); $(".qm-use").click(); } });
      $(".qm-use").onclick = async () => {
        if (!chosen) return;
        const a = alt.value.trim();
        if (a !== (chosen.alt || "")) {
          try { chosen = await saveAlt(chosen, site, a); } catch (e) { chosen = Object.assign({}, chosen, { alt: a }); }
        }
        close(chosen);
      };
      load(true);
      $(".qm-search").focus();
    });
  }

  window.QRMedia = { pick, upload, saveAlt };
})();
