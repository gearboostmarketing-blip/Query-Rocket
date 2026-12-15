/* The email builder: rows of 1–3 columns holding blocks, edited on a live canvas with drag and drop.
   The server (mailrocket/doc.py) cleans everything it receives; this file only has to be pleasant to use. */
import { Editor } from "@tiptap/core";
import StarterKit from "@tiptap/starter-kit";
import { Placeholder } from "@tiptap/extensions";

const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const uid = () => Math.random().toString(36).slice(2, 12);
const clone = (o) => JSON.parse(JSON.stringify(o));
const LAYOUTS = { "1": [100], "1-1": [50, 50], "1-2": [33.33, 66.67], "2-1": [66.67, 33.33], "1-1-1": [33.33, 33.33, 33.34] };
const FONTS = { helvetica: "Helvetica, Arial, sans-serif", georgia: "Georgia, 'Times New Roman', serif", verdana: "Verdana, Geneva, sans-serif",
  trebuchet: "'Trebuchet MS', Helvetica, sans-serif", system: "-apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif" };
const NETWORKS = [["facebook", "Facebook"], ["instagram", "Instagram"], ["linkedin", "LinkedIn"], ["youtube", "YouTube"], ["tiktok", "TikTok"], ["x", "X"], ["google", "Google reviews"], ["website", "Website"]];
const BLOCKS = [
  ["heading", "Heading", "H"], ["text", "Text", "¶"], ["button", "Button", "▭"], ["image", "Image", "🖼"],
  ["divider", "Divider", "—"], ["spacer", "Space", "↕"], ["social", "Social links", "@"], ["video", "Video", "▶"], ["quote", "Quote", "❝"],
];
const DEFAULT_STYLE = { bg: "#f4f4f2", body: "#ffffff", width: 600, font: "helvetica", text: "#333333", heading: "#1a1a1a", link: "#B4471F", button: "#B4471F", button_text: "#ffffff", radius: 6, size: 16 };

function newBlock(type, brand) {
  const b = { id: uid(), type };
  if (type === "heading") Object.assign(b, { html: "Heading", level: 2, align: "left" });
  if (type === "text") Object.assign(b, { html: "<p>Write something useful.</p>", align: "left" });
  if (type === "button") Object.assign(b, { label: "Book now", url: (brand && brand.website) || "", align: "center", full: false });
  if (type === "image") Object.assign(b, { src: "", alt: "", url: "", width: 100, align: "center" });
  if (type === "divider") Object.assign(b, { color: "#e6e6e6", thickness: 1 });
  if (type === "spacer") Object.assign(b, { height: 24 });
  if (type === "social") Object.assign(b, { links: clone((brand && brand.social) || []), align: "center" });
  if (type === "video") Object.assign(b, { url: "", alt: "Watch the video", align: "center" });
  if (type === "quote") Object.assign(b, { html: "What a happy customer said.", author: "", align: "left" });
  return b;
}
const newRow = (layout, blocks) => ({ id: uid(), layout, bg: "", pad: 12, hide_mobile: false, cols: LAYOUTS[layout].map((_, i) => ({ blocks: i === 0 && blocks ? blocks : [] })) });
const ytId = (u) => ((String(u || "").match(/(?:youtu\.be\/|youtube(?:-nocookie)?\.com\/(?:watch\?(?:.*&)?v=|embed\/|shorts\/|live\/))([\w-]{11})/) || [])[1] || "");

export function mountMail(opts) {
  const host = opts.el;
  let doc = clone(opts.doc && opts.doc.rows ? opts.doc : { v: 2, style: DEFAULT_STYLE, rows: [] });
  doc.style = Object.assign({}, DEFAULT_STYLE, doc.style || {});
  let sel = null;               // {kind: "row"|"block", id}
  let inline = null;            // the Tiptap editor in the selected text block
  let tab = "add";
  const past = [], future = [];
  let lastPush = 0;

  host.innerHTML =
    '<div class="mb">' +
    '<div class="mb-main"><div class="mb-top"><button type="button" class="btn btn-sm btn-quiet" data-a="undo" title="Undo (Ctrl+Z)">↶ Undo</button>' +
    '<button type="button" class="btn btn-sm btn-quiet" data-a="redo" title="Redo (Ctrl+Shift+Z)">↷ Redo</button><span class="mb-gap"></span>' +
    '<span class="muted small mb-hint">Drag blocks from the right, or click one to add it. Click anything to change it.</span></div>' +
    '<div class="mb-canvas"><div class="mb-body"></div></div></div>' +
    '<aside class="mb-side"><div class="mb-tabs"><button type="button" data-tab="add">Add</button><button type="button" data-tab="style">Style</button><button type="button" data-tab="sel">Selected</button></div><div class="mb-pane"></div></aside>' +
    "</div>";
  const canvas = host.querySelector(".mb-canvas"), body = host.querySelector(".mb-body"), pane = host.querySelector(".mb-pane");

  /* ------------------------------------------------------------ finding things */
  function find(id) {
    for (let ri = 0; ri < doc.rows.length; ri++) {
      const r = doc.rows[ri];
      if (r.id === id) return { row: r, ri };
      for (let ci = 0; ci < r.cols.length; ci++) {
        const bi = r.cols[ci].blocks.findIndex((b) => b.id === id);
        if (bi >= 0) return { row: r, ri, ci, bi, block: r.cols[ci].blocks[bi], list: r.cols[ci].blocks };
      }
    }
    return null;
  }

  /* ------------------------------------------------------------ history */
  function push(force) {
    const now = Date.now();
    if (!force && now - lastPush < 700 && past.length) return;
    past.push(JSON.stringify(doc));
    if (past.length > 150) past.shift();
    future.length = 0;
    lastPush = now;
  }
  function changed(redraw) {
    if (redraw !== false) draw();
    if (opts.onChange) opts.onChange(doc);
    host.querySelector('[data-a="undo"]').disabled = !past.length;
    host.querySelector('[data-a="redo"]').disabled = !future.length;
  }
  function undo() { if (!past.length) return; closeInline(); future.push(JSON.stringify(doc)); doc = JSON.parse(past.pop()); changed(); panel(); }
  function redo() { if (!future.length) return; closeInline(); past.push(JSON.stringify(doc)); doc = JSON.parse(future.pop()); changed(); panel(); }
  host.querySelector('[data-a="undo"]').onclick = undo;
  host.querySelector('[data-a="redo"]').onclick = redo;
  document.addEventListener("keydown", (e) => {
    if (!host.isConnected) return;
    const mod = e.metaKey || e.ctrlKey;
    const inField = e.target.closest("input,textarea,select,[contenteditable=true]");
    if (mod && e.key.toLowerCase() === "z" && !inField) { e.preventDefault(); e.shiftKey ? redo() : undo(); }
    if (mod && e.key.toLowerCase() === "y" && !inField) { e.preventDefault(); redo(); }
    if ((e.key === "Delete" || e.key === "Backspace") && !inField && sel) { e.preventDefault(); remove(sel.id); }
  });

  /* ------------------------------------------------------------ canvas */
  function blockHtml(b) {
    const st = doc.style;
    const t = b.type;
    if (t === "heading") return '<div class="mb-h mb-edit" style="font-size:' + (b.level === 1 ? 28 : 21) + "px;color:" + (b.color || st.heading) + ";text-align:" + b.align + '">' + (b.html || "") + "</div>";
    if (t === "text") return '<div class="mb-t mb-edit" style="font-size:' + (b.size || st.size) + "px;color:" + (b.color || st.text) + ";text-align:" + b.align + '">' + (b.html || "") + "</div>";
    if (t === "quote") return '<div style="text-align:' + b.align + '"><div class="mb-q mb-edit" style="border-left-color:' + st.link + '">' + (b.html || "") + "</div>" + (b.author ? '<div class="mb-qa">— ' + esc(b.author) + "</div>" : "") + "</div>";
    if (t === "button") return '<div style="text-align:' + b.align + '"><span class="mb-btn" style="background:' + (b.color || st.button) + ";color:" + (b.text_color || st.button_text) + ";border-radius:" + st.radius + "px;" + (b.full ? "display:block;" : "") + '">' + esc(b.label || "Learn more") + "</span>" + (b.url ? "" : '<div class="mb-warn">Add the button\'s link</div>') + "</div>";
    if (t === "image") return b.src ? '<div style="text-align:' + b.align + '"><img src="' + esc(b.src) + '" alt="' + esc(b.alt) + '" style="width:' + b.width + "%;border-radius:" + st.radius + 'px">' + (b.alt ? "" : '<div class="mb-warn">No description (alt text)</div>') + "</div>"
      : '<div class="mb-ph"><button type="button" class="btn btn-sm" data-pick="' + b.id + '">Choose an image</button><span class="muted small">from the WordPress media library</span></div>';
    if (t === "divider") return '<hr style="border:0;border-top:' + b.thickness + "px solid " + b.color + ';margin:6px 0">';
    if (t === "spacer") return '<div class="mb-sp" style="height:' + b.height + 'px"></div>';
    if (t === "social") {
      const names = Object.fromEntries(NETWORKS);
      return '<div style="text-align:' + b.align + ';font-size:14px">' + ((b.links || []).filter((l) => l.url).map((l) => '<span style="color:' + st.link + ';font-weight:600">' + names[l.net] + "</span>").join(" &nbsp;·&nbsp; ") || '<span class="muted small">Add social links</span>') + "</div>";
    }
    if (t === "video") {
      const id = ytId(b.url);
      return id ? '<div style="text-align:' + b.align + '"><div class="mb-vid"><img src="https://img.youtube.com/vi/' + id + '/hqdefault.jpg" alt="" style="border-radius:' + st.radius + 'px"><span>▶</span></div><div style="color:' + st.link + ';font-weight:600;font-size:14px">▶ ' + esc(b.alt) + "</div></div>"
        : '<div class="mb-ph"><span class="muted small">Paste a YouTube link in the settings</span></div>';
    }
    return "";
  }

  function draw() {
    const st = doc.style;
    canvas.style.background = st.bg;
    body.style.width = st.width + "px";
    body.style.fontFamily = FONTS[st.font] || FONTS.helvetica;
    body.style.setProperty("--mb-link", st.link);
    const rows = doc.rows.map((r, ri) => {
      const cols = r.cols.map((c, ci) =>
        '<div class="mb-col" data-row="' + r.id + '" data-col="' + ci + '" style="width:' + LAYOUTS[r.layout][ci] + '%">' +
        (c.blocks.length ? c.blocks.map((b) =>
          '<div class="mb-block' + (sel && sel.id === b.id ? " on" : "") + '" data-block="' + b.id + '">' + blockHtml(b) +
          '<div class="mb-tools" aria-label="Block tools"><span class="mb-drag" draggable="true" data-drag-block="' + b.id + '" title="Drag to move">⠿</span>' +
          '<button type="button" data-t="up" title="Move up">↑</button><button type="button" data-t="down" title="Move down">↓</button>' +
          '<button type="button" data-t="dup" title="Duplicate">⧉</button><button type="button" data-t="del" title="Delete">✕</button></div></div>').join("")
          : '<div class="mb-empty">Drop a block here</div>') + "</div>").join("");
      return '<div class="mb-row' + (sel && sel.id === r.id ? " on" : "") + (r.hide_mobile ? " mb-hm" : "") + '" data-rowid="' + r.id + '" style="background:' + (r.bg || st.body) + ";padding:" + r.pad + 'px 16px">' +
        '<div class="mb-rtools"><span class="mb-drag" draggable="true" data-drag-row="' + r.id + '" title="Drag to move the section">⠿</span><span class="mb-rlabel">Section</span>' +
        '<button type="button" data-r="up" title="Move up">↑</button><button type="button" data-r="down" title="Move down">↓</button><button type="button" data-r="dup" title="Duplicate">⧉</button>' +
        '<button type="button" data-r="save" title="Save to reuse in other emails">Save</button><button type="button" data-r="del" title="Delete">✕</button></div>' +
        '<div class="mb-cols">' + cols + "</div></div>";
    }).join("");
    body.innerHTML = (rows || '<div class="mb-start">Drag a layout or a block here to begin, or pick one on the right.</div>') +
      '<div class="mb-foot">' + esc(opts.footer || "Business name · postal address · Unsubscribe") + "<br><span>Added to every email automatically</span></div>";
    if (sel && sel.kind === "block") openInline(sel.id);
  }

  /* ------------------------------------------------------------ inline text editing */
  function closeInline() {
    if (inline) { inline.destroy(); inline = null; }
    host.querySelectorAll(".mb-ibar").forEach((b) => b.remove());
    const hint = host.querySelector(".mb-hint"); if (hint) hint.hidden = false;
  }
  function openInline(id) {
    closeInline();
    const f = find(id);
    if (!f || !["heading", "text", "quote"].includes(f.block.type)) return;
    const el = body.querySelector('[data-block="' + id + '"] .mb-edit');
    if (!el) return;
    const b = f.block, rich = b.type === "text";
    const content = rich ? b.html : "<p>" + (b.html || "") + "</p>";
    el.innerHTML = "";
    inline = new Editor({
      element: el,
      content,
      extensions: [
        StarterKit.configure({ heading: false, codeBlock: false, code: false, blockquote: false, horizontalRule: false,
          bulletList: rich ? {} : false, orderedList: rich ? {} : false, listItem: rich ? {} : false, listKeymap: rich ? {} : false,
          link: { openOnClick: false, autolink: true, defaultProtocol: "https" }, undoRedo: { depth: 100 } }),
        Placeholder.configure({ placeholder: b.type === "heading" ? "Heading" : "Write here" }),
      ],
      editorProps: { attributes: { class: "mb-pm", spellcheck: "true" } },
      onUpdate: ({ editor }) => {
        let html = editor.isEmpty ? "" : editor.getHTML();
        if (!rich) html = html.replace(/^<p>/, "").replace(/<\/p>$/, "").replace(/<\/p><p>/g, "<br>");
        if (html !== b.html) { push(); b.html = html; changed(false); }
      },
    });
    const bar = document.createElement("div");
    bar.className = "mb-ibar";
    const hint = host.querySelector(".mb-hint"); if (hint) hint.hidden = true;
    bar.innerHTML = '<button type="button" data-i="bold"><b>B</b></button><button type="button" data-i="italic"><i>I</i></button><button type="button" data-i="underline"><u>U</u></button><button type="button" data-i="link">Link</button>' +
      (rich ? '<button type="button" data-i="bullet">• List</button><button type="button" data-i="ordered">1. List</button>' : "") +
      '<select data-i="merge" aria-label="Insert personal detail"><option value="">Personalize</option>' + (opts.mergeTags || []).map(([k, l]) => '<option value="' + k + '">' + esc(l) + "</option>").join("") + "</select>";
    host.querySelector(".mb-top").appendChild(bar);  // in the builder's own toolbar, never covering the email
    bar.addEventListener("mousedown", (e) => { if (e.target.tagName === "BUTTON" || e.target.closest("button")) e.preventDefault(); });
    bar.addEventListener("click", (e) => {
      const k = (e.target.closest("button") || {}).dataset; if (!k || !k.i) return;
      const c = inline.chain().focus();
      if (k.i === "bold") c.toggleBold().run();
      if (k.i === "italic") c.toggleItalic().run();
      if (k.i === "underline") c.toggleUnderline().run();
      if (k.i === "bullet") c.toggleBulletList().run();
      if (k.i === "ordered") c.toggleOrderedList().run();
      if (k.i === "link") {
        const prev = inline.getAttributes("link").href || "";
        const url = window.prompt("Link address (leave empty to remove the link)", prev || "https://");
        if (url === null) return;
        if (!url.trim()) inline.chain().focus().extendMarkRange("link").unsetLink().run();
        else {
          let u = url.trim();
          if (!/^(https?:|mailto:|tel:|\{\{)/i.test(u)) u = "https://" + u;
          if (inline.state.selection.empty) inline.chain().focus().insertContent({ type: "text", text: u, marks: [{ type: "link", attrs: { href: u } }] }).run();
          else inline.chain().focus().extendMarkRange("link").setLink({ href: u }).run();
        }
      }
    });
    bar.querySelector("select").addEventListener("change", (e) => {
      const k = e.target.value; e.target.value = "";
      if (!k) return;
      const fallback = k === "first_name" ? "|there" : "";
      inline.chain().focus().insertContent("{{" + k + fallback + "}}").run();
    });
  }

  /* ------------------------------------------------------------ structure changes */
  function select(kind, id) {
    sel = id ? { kind, id } : null;
    closeInline();
    body.querySelectorAll(".on").forEach((x) => x.classList.remove("on"));
    if (sel) {
      const el = body.querySelector(kind === "row" ? '[data-rowid="' + id + '"]' : '[data-block="' + id + '"]');
      if (el) el.classList.add("on");
      if (kind === "block") openInline(id);
      tab = "sel";
    }
    panel();
  }
  function remove(id) {
    const f = find(id); if (!f) return;
    push(true);
    if (f.block) f.list.splice(f.bi, 1); else doc.rows.splice(f.ri, 1);
    sel = null; closeInline(); changed(); tab = "add"; panel();
  }
  function move(id, dir) {
    const f = find(id); if (!f) return;
    push(true);
    if (f.block) {
      const to = f.bi + dir;
      if (to >= 0 && to < f.list.length) { f.list.splice(f.bi, 1); f.list.splice(to, 0, f.block); }
      else {  // past the end of its column: hop to the row above/below
        const r2 = doc.rows[f.ri + dir];
        if (!r2) return;
        f.list.splice(f.bi, 1);
        const col = r2.cols[Math.min(f.ci, r2.cols.length - 1)].blocks;
        dir < 0 ? col.push(f.block) : col.unshift(f.block);
      }
    } else {
      const to = f.ri + dir;
      if (to < 0 || to >= doc.rows.length) return;
      doc.rows.splice(f.ri, 1); doc.rows.splice(to, 0, f.row);
    }
    changed(); select(f.block ? "block" : "row", id);
  }
  function duplicate(id) {
    const f = find(id); if (!f) return;
    push(true);
    if (f.block) { const c = clone(f.block); c.id = uid(); f.list.splice(f.bi + 1, 0, c); changed(); select("block", c.id); }
    else { const c = clone(f.row); c.id = uid(); c.cols.forEach((col) => col.blocks.forEach((b) => { b.id = uid(); })); doc.rows.splice(f.ri + 1, 0, c); changed(); select("row", c.id); }
  }
  function addBlock(type, at) {
    push(true);
    const b = newBlock(type, opts.brand);
    if (at && at.row) {
      const f = find(at.row); f.row.cols[at.col].blocks.splice(at.index, 0, b);
    } else if (at && at.rowIndex != null) {
      doc.rows.splice(at.rowIndex, 0, newRow("1", [b]));
    } else if (sel) {
      const f = find(sel.id);
      if (f && f.block) f.list.splice(f.bi + 1, 0, b);
      else if (f) f.row.cols[0].blocks.push(b);
      else doc.rows.push(newRow("1", [b]));
    } else doc.rows.push(newRow("1", [b]));
    changed(); select("block", b.id);
    if (type === "image") pickImage(b.id);
  }
  function addRow(layout, index, row) {
    push(true);
    const r = row ? Object.assign(clone(row), { id: uid() }) : newRow(layout);
    if (row) r.cols.forEach((c) => c.blocks.forEach((b) => { b.id = uid(); }));
    const i = index != null ? index : sel ? (find(sel.id) || { ri: doc.rows.length - 1 }).ri + 1 : doc.rows.length;
    doc.rows.splice(i, 0, r);
    changed(); select("row", r.id);
  }
  async function pickImage(id) {
    if (!window.QRMedia || !opts.site) { opts.notify && opts.notify("Images come from the site's WordPress media library: connect the plugin (1.6.0+).", true); return; }
    const it = await window.QRMedia.pick({ site: opts.site });
    if (!it) return;
    const f = find(id); if (!f) return;
    push(true);
    Object.assign(f.block, { src: it.url, alt: it.alt || f.block.alt || "", wp_id: it.id });
    changed(); panel();
  }

  /* ------------------------------------------------------------ canvas clicks */
  body.addEventListener("click", (e) => {
    const pick = e.target.closest("[data-pick]");
    if (pick) { pickImage(pick.dataset.pick); return; }
    const bt = e.target.closest(".mb-tools button");
    if (bt) { const id = bt.closest(".mb-block").dataset.block; ({ up: () => move(id, -1), down: () => move(id, 1), dup: () => duplicate(id), del: () => remove(id) })[bt.dataset.t](); return; }
    const rt = e.target.closest(".mb-rtools button");
    if (rt) {
      const id = rt.closest(".mb-row").dataset.rowid;
      if (rt.dataset.r === "save") { saveSection(id); return; }
      ({ up: () => move(id, -1), down: () => move(id, 1), dup: () => duplicate(id), del: () => remove(id) })[rt.dataset.r]();
      return;
    }
    if (e.target.closest(".mb-ibar") || e.target.closest(".mb-pm")) return;
    const blk = e.target.closest(".mb-block");
    if (blk) { if (!sel || sel.id !== blk.dataset.block) select("block", blk.dataset.block); return; }
    const row = e.target.closest(".mb-row");
    if (row) { select("row", row.dataset.rowid); return; }
    if (e.target.closest(".mb-empty")) { tab = "add"; panel(); return; }
    select(null);
  });
  body.addEventListener("click", (e) => { if (e.target.closest(".mb-btn")) e.preventDefault(); });

  async function saveSection(id) {
    const f = find(id); if (!f || !opts.saveSection) return;
    const name = window.prompt("Name this section so you can find it later (e.g. “Footer with hours”)");
    if (!name) return;
    try { const s = await opts.saveSection(name, f.row); opts.sections = (opts.sections || []).concat([s]); tab = "add"; panel(); opts.notify && opts.notify("Saved. It's under Add → Saved sections."); }
    catch (err) { opts.notify && opts.notify(err.message, true); }
  }

  /* ------------------------------------------------------------ drag and drop */
  let drag = null;
  const marker = document.createElement("div");
  marker.className = "mb-drop";
  host.addEventListener("dragstart", (e) => {
    const t = e.target;
    if (t.dataset.dragBlock) drag = { move: "block", id: t.dataset.dragBlock };
    else if (t.dataset.dragRow) drag = { move: "row", id: t.dataset.dragRow };
    else if (t.dataset.addBlock) drag = { add: "block", type: t.dataset.addBlock };
    else if (t.dataset.addLayout) drag = { add: "layout", layout: t.dataset.addLayout };
    else if (t.dataset.addSection) drag = { add: "section", id: +t.dataset.addSection };
    else return;
    e.dataTransfer.effectAllowed = "move";
    e.dataTransfer.setData("text/plain", "qr");
    closeInline();
  });
  host.addEventListener("dragend", () => { drag = null; marker.remove(); });
  function target(e) {
    const blockish = drag && (drag.add === "block" || drag.move === "block");
    const col = e.target.closest(".mb-col");
    if (blockish && col) {
      const kids = Array.from(col.querySelectorAll(":scope > .mb-block"));
      let index = kids.length;
      for (let i = 0; i < kids.length; i++) { const r = kids[i].getBoundingClientRect(); if (e.clientY < r.top + r.height / 2) { index = i; break; } }
      return { row: col.dataset.row, col: +col.dataset.col, index, el: col, before: kids[index] || null };
    }
    const rows = Array.from(body.querySelectorAll(":scope > .mb-row"));
    let rowIndex = rows.length;
    for (let i = 0; i < rows.length; i++) { const r = rows[i].getBoundingClientRect(); if (e.clientY < r.top + r.height / 2) { rowIndex = i; break; } }
    return { rowIndex, el: body, before: rows[rowIndex] || body.querySelector(".mb-foot") };
  }
  canvas.addEventListener("dragover", (e) => {
    if (!drag) return;
    e.preventDefault();
    const t = target(e);
    if (t.before) t.el.insertBefore(marker, t.before); else t.el.appendChild(marker);
  });
  canvas.addEventListener("drop", (e) => {
    if (!drag) return;
    e.preventDefault();
    const t = target(e);
    marker.remove();
    const d = drag; drag = null;
    if (d.add === "block") addBlock(d.type, t.row ? t : { rowIndex: t.rowIndex });
    else if (d.add === "layout") addRow(d.layout, t.rowIndex != null ? t.rowIndex : undefined);
    else if (d.add === "section") { const s = (opts.sections || []).find((x) => x.id === d.id); if (s) addRow(null, t.rowIndex != null ? t.rowIndex : undefined, s.row); }
    else if (d.move === "block") {
      const f = find(d.id); if (!f) return;
      push(true);
      f.list.splice(f.bi, 1);
      if (t.row) {
        const dest = find(t.row).row.cols[t.col].blocks;
        let idx = t.index;
        if (dest === f.list && f.bi < idx) idx -= 1;
        dest.splice(idx, 0, f.block);
      } else doc.rows.splice(t.rowIndex, 0, newRow("1", [f.block]));
      changed(); select("block", d.id);
    } else if (d.move === "row") {
      const f = find(d.id); if (!f || t.rowIndex == null) return;
      push(true);
      doc.rows.splice(f.ri, 1);
      doc.rows.splice(t.rowIndex > f.ri ? t.rowIndex - 1 : t.rowIndex, 0, f.row);
      changed(); select("row", d.id);
    }
  });

  /* ------------------------------------------------------------ side panel */
  const field = (label, html) => '<div class="field"><label>' + label + "</label>" + html + "</div>";
  const colorField = (label, key, val, allowEmpty) => field(label, '<div class="mb-color"><input type="color" data-k="' + key + '" value="' + (val || "#ffffff") + '"><input type="text" data-k="' + key + '" value="' + esc(val || "") + '" maxlength="7" placeholder="' + (allowEmpty ? "Default" : "#000000") + '">' + (allowEmpty ? '<button type="button" class="btn btn-sm btn-quiet" data-clear="' + key + '">Default</button>' : "") + "</div>");
  const alignField = (v) => field("Align", '<div class="mb-seg" data-seg="align">' + ["left", "center", "right"].map((a) => '<button type="button" data-v="' + a + '" class="' + (v === a ? "on" : "") + '">' + a[0].toUpperCase() + a.slice(1) + "</button>").join("") + "</div>");

  function panel() {
    host.querySelectorAll(".mb-tabs button").forEach((b) => b.classList.toggle("on", b.dataset.tab === tab));
    host.querySelector('.mb-tabs [data-tab="sel"]').disabled = !sel;
    if (tab === "add") {
      pane.innerHTML = '<h4>Blocks</h4><div class="mb-palette">' + BLOCKS.map(([k, l, i]) => '<button type="button" draggable="true" data-add-block="' + k + '"><span>' + i + "</span>" + l + "</button>").join("") + "</div>" +
        '<h4>Sections</h4><div class="mb-layouts">' + Object.keys(LAYOUTS).map((k) => '<button type="button" draggable="true" data-add-layout="' + k + '" title="' + LAYOUTS[k].length + ' column' + (k === "1" ? "" : "s") + '">' + LAYOUTS[k].map((w) => '<i style="flex:' + w + '"></i>').join("") + "</button>").join("") + "</div>" +
        '<h4>Saved sections</h4>' + ((opts.sections || []).length ? '<div class="mb-saved">' + opts.sections.map((s) => '<button type="button" draggable="true" data-add-section="' + s.id + '">' + esc(s.name) + (s.shared ? ' <span class="muted small">all clients</span>' : "") + "</button>").join("") + "</div>" : '<p class="muted small">Select a section in the email and press Save on it to reuse it.</p>');
      return;
    }
    if (tab === "style") {
      const st = doc.style;
      pane.innerHTML = (opts.brand && opts.brand.style ? '<button type="button" class="btn btn-sm" data-brand>Use ' + esc(opts.brand.name || "the brand") + "'s style</button>" : "") +
        colorField("Background", "bg", st.bg) + colorField("Email body", "body", st.body) + colorField("Text", "text", st.text) + colorField("Headings", "heading", st.heading) +
        colorField("Links", "link", st.link) + colorField("Buttons", "button", st.button) + colorField("Button text", "button_text", st.button_text) +
        field("Font", '<select data-k="font">' + Object.keys(FONTS).map((f) => '<option value="' + f + '"' + (st.font === f ? " selected" : "") + ">" + f[0].toUpperCase() + f.slice(1) + "</option>").join("") + "</select>") +
        field("Text size", '<input type="range" min="13" max="20" data-k="size" value="' + st.size + '"><span class="muted small">' + st.size + "px</span>") +
        field("Rounded corners", '<input type="range" min="0" max="30" data-k="radius" value="' + st.radius + '"><span class="muted small">' + st.radius + "px</span>") +
        field("Width", '<input type="range" min="480" max="700" step="10" data-k="width" value="' + st.width + '"><span class="muted small">' + st.width + "px</span>");
      pane.querySelectorAll("[data-k]").forEach((inp) => inp.addEventListener(inp.type === "range" || inp.tagName === "SELECT" || inp.type === "color" ? "input" : "change", () => {
        let v = inp.value;
        if (inp.type === "range") v = +v;
        if (inp.type === "text" && !/^#[0-9a-fA-F]{6}$/.test(v)) return;
        push(); doc.style[inp.dataset.k] = v; changed(); if (inp.type !== "color" && inp.type !== "range") panel();
        else { const span = inp.parentNode.querySelector(".muted"); if (span) span.textContent = v + "px"; }
      }));
      const brandBtn = pane.querySelector("[data-brand]");
      if (brandBtn) brandBtn.onclick = () => { push(true); doc.style = Object.assign({}, doc.style, opts.brand.style); changed(); panel(); };
      return;
    }
    if (!sel) { tab = "add"; panel(); return; }
    const f = find(sel.id);
    if (!f) { sel = null; tab = "add"; panel(); return; }
    if (!f.block) {
      const r = f.row;
      pane.innerHTML = "<h4>Section</h4>" + field("Columns", '<div class="mb-layouts">' + Object.keys(LAYOUTS).map((k) => '<button type="button" data-layout="' + k + '" class="' + (r.layout === k ? "on" : "") + '">' + LAYOUTS[k].map((w) => '<i style="flex:' + w + '"></i>').join("") + "</button>").join("") + "</div>") +
        colorField("Background", "bg", r.bg, true) +
        field("Space above and below", '<input type="range" min="0" max="64" data-k="pad" value="' + r.pad + '"><span class="muted small">' + r.pad + "px</span>") +
        '<label class="check"><input type="checkbox" data-k="hide_mobile"' + (r.hide_mobile ? " checked" : "") + "> Hide on phones</label>";
      pane.querySelectorAll("[data-layout]").forEach((b) => b.onclick = () => {
        push(true);
        const n = LAYOUTS[b.dataset.layout].length, old = r.cols;
        const cols = LAYOUTS[b.dataset.layout].map((_, i) => ({ blocks: (old[i] && old[i].blocks) || [] }));
        old.slice(n).forEach((c) => { cols[n - 1].blocks = cols[n - 1].blocks.concat(c.blocks); });  // nothing is lost
        r.layout = b.dataset.layout; r.cols = cols; changed(); panel();
      });
      bindFields(r);
      return;
    }
    const b = f.block, t = b.type;
    let h = "<h4>" + (BLOCKS.find((x) => x[0] === t) || ["", "Block"])[1] + "</h4>";
    if (t === "heading") h += field("Size", '<div class="mb-seg" data-seg="level"><button type="button" data-v="1" class="' + (b.level === 1 ? "on" : "") + '">Large</button><button type="button" data-v="2" class="' + (b.level !== 1 ? "on" : "") + '">Medium</button></div>') + alignField(b.align) + colorField("Colour", "color", b.color, true) + '<p class="muted small">Type straight into the heading in the email.</p>';
    if (t === "text") h += alignField(b.align) + field("Size", '<input type="range" min="12" max="22" data-k="size" value="' + (b.size || doc.style.size) + '"><span class="muted small">' + (b.size || doc.style.size) + "px</span>") + colorField("Colour", "color", b.color, true) + '<p class="muted small">Type straight into the text. Select words for bold, links and lists; “Personalize” adds their first name.</p>';
    if (t === "quote") h += field("Who said it", '<input type="text" data-k="author" maxlength="120" value="' + esc(b.author) + '">') + alignField(b.align);
    if (t === "button") h += field("Button words", '<input type="text" data-k="label" maxlength="80" value="' + esc(b.label) + '">') + field("Link", '<input type="text" data-k="url" value="' + esc(b.url) + '" placeholder="https://">') + alignField(b.align) +
      '<label class="check"><input type="checkbox" data-k="full"' + (b.full ? " checked" : "") + "> Full width</label>" + colorField("Button colour", "color", b.color, true) + colorField("Text colour", "text_color", b.text_color, true);
    if (t === "image") h += '<div class="mb-imgprev">' + (b.src ? '<img src="' + esc(b.src) + '" alt="">' : "") + '</div><button type="button" class="btn btn-sm" data-pickimg>' + (b.src ? "Replace image" : "Choose an image") + "</button>" +
      field("Description (alt text)", '<input type="text" data-k="alt" maxlength="300" value="' + esc(b.alt) + '" placeholder="What the picture shows">') + field("Link (optional)", '<input type="text" data-k="url" value="' + esc(b.url) + '" placeholder="https://">') +
      field("Width", '<input type="range" min="10" max="100" step="5" data-k="width" value="' + b.width + '"><span class="muted small">' + b.width + "%</span>") + alignField(b.align);
    if (t === "divider") h += colorField("Colour", "color", b.color) + field("Thickness", '<input type="range" min="1" max="6" data-k="thickness" value="' + b.thickness + '"><span class="muted small">' + b.thickness + "px</span>");
    if (t === "spacer") h += field("Height", '<input type="range" min="4" max="120" step="4" data-k="height" value="' + b.height + '"><span class="muted small">' + b.height + "px</span>");
    if (t === "video") h += field("YouTube link", '<input type="text" data-k="url" value="' + esc(b.url) + '" placeholder="https://www.youtube.com/watch?v=…">') + field("Words under the picture", '<input type="text" data-k="alt" maxlength="200" value="' + esc(b.alt) + '">') + alignField(b.align) + '<p class="muted small">Email can\'t play video, so this shows the video\'s picture with a play button, linking to YouTube.</p>';
    if (t === "social") {
      h += '<div class="mb-social">' + (b.links || []).map((l, i) => '<div class="mb-srow"><select data-s="' + i + '">' + NETWORKS.map(([k, n]) => '<option value="' + k + '"' + (l.net === k ? " selected" : "") + ">" + n + "</option>").join("") + '</select><input type="text" data-su="' + i + '" value="' + esc(l.url) + '" placeholder="https://"><button type="button" class="btn btn-sm btn-quiet" data-sdel="' + i + '">✕</button></div>').join("") + "</div>" +
        '<button type="button" class="btn btn-sm btn-quiet" data-sadd>+ Add a link</button>' + (opts.brand && (opts.brand.social || []).length ? ' <button type="button" class="btn btn-sm btn-quiet" data-sbrand>Use the brand\'s links</button>' : "") + alignField(b.align);
    }
    h += '<div class="mb-actions"><button type="button" class="btn btn-sm btn-quiet" data-bact="dup">Duplicate</button><button type="button" class="btn btn-sm btn-quiet btn-danger" data-bact="del">Delete</button></div>';
    pane.innerHTML = h;
    bindFields(b);
    const pi = pane.querySelector("[data-pickimg]"); if (pi) pi.onclick = () => pickImage(b.id);
    pane.querySelectorAll("[data-bact]").forEach((x) => x.onclick = () => (x.dataset.bact === "dup" ? duplicate(b.id) : remove(b.id)));
    if (t === "social") {
      pane.querySelectorAll("[data-s]").forEach((s) => s.onchange = () => { push(true); b.links[+s.dataset.s].net = s.value; changed(); });
      pane.querySelectorAll("[data-su]").forEach((s) => s.oninput = () => { push(); b.links[+s.dataset.su].url = s.value.trim(); changed(); });
      pane.querySelectorAll("[data-sdel]").forEach((s) => s.onclick = () => { push(true); b.links.splice(+s.dataset.sdel, 1); changed(); panel(); });
      const add = pane.querySelector("[data-sadd]"); if (add) add.onclick = () => { push(true); b.links.push({ net: "facebook", url: "" }); changed(); panel(); };
      const sb = pane.querySelector("[data-sbrand]"); if (sb) sb.onclick = () => { push(true); b.links = clone(opts.brand.social); changed(); panel(); };
    }
  }

  function bindFields(obj) {
    pane.querySelectorAll("[data-seg]").forEach((seg) => seg.querySelectorAll("button").forEach((btn) => btn.onclick = () => {
      push(true);
      obj[seg.dataset.seg] = seg.dataset.seg === "level" ? +btn.dataset.v : btn.dataset.v;
      changed(); panel();
    }));
    pane.querySelectorAll("[data-clear]").forEach((btn) => btn.onclick = () => { push(true); obj[btn.dataset.clear] = ""; changed(); panel(); });
    pane.querySelectorAll("[data-k]").forEach((inp) => {
      const ev = inp.type === "checkbox" || inp.type === "color" || inp.type === "range" ? "input" : "input";
      inp.addEventListener(ev, () => {
        const k = inp.dataset.k;
        let v = inp.type === "checkbox" ? inp.checked : inp.type === "range" ? +inp.value : inp.value;
        if (inp.type === "text" && inp.parentNode.classList.contains("mb-color")) { if (v && !/^#[0-9a-fA-F]{6}$/.test(v)) return; }
        push();
        obj[k] = v;
        changed();
        if (inp.type === "range") { const span = inp.parentNode.querySelector(".muted"); if (span) span.textContent = v + (k === "width" && obj.type ? "%" : "px"); }
        if (inp.type === "color") { const tx = inp.parentNode.querySelector("input[type=text]"); if (tx) tx.value = v; }
      });
    });
  }

  host.querySelectorAll(".mb-tabs button").forEach((b) => b.onclick = () => { tab = b.dataset.tab; panel(); });
  pane.addEventListener("click", (e) => {
    const a = e.target.closest("[data-add-block]"); if (a) { addBlock(a.dataset.addBlock); return; }
    const l = e.target.closest("[data-add-layout]"); if (l) { addRow(l.dataset.addLayout); return; }
    const s = e.target.closest("[data-add-section]"); if (s) { const sec = (opts.sections || []).find((x) => x.id === +s.dataset.addSection); if (sec) addRow(null, undefined, sec.row); }
  });

  draw(); panel(); changed(false);
  return {
    get: () => clone(doc),
    set: (d) => { push(true); doc = clone(d); doc.style = Object.assign({}, DEFAULT_STYLE, doc.style || {}); sel = null; closeInline(); changed(); panel(); },
    destroy: () => { closeInline(); host.innerHTML = ""; },
  };
}
