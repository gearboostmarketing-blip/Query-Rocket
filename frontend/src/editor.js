/* Query Rocket's writing editor (blog posts, pages, lead magnets, scripts). Built on Tiptap.
   Bundled to core/static/core/js/qr-editor.js with `npm run build`. Exposes window.QREditorLib. */
import { Editor, Node, Extension, mergeAttributes } from "@tiptap/core";
import StarterKit from "@tiptap/starter-kit";
import { Table, TableRow, TableHeader, TableCell } from "@tiptap/extension-table";
import { TaskList, TaskItem } from "@tiptap/extension-list";
import TextAlign from "@tiptap/extension-text-align";
import { Placeholder, CharacterCount } from "@tiptap/extensions";
import Youtube from "@tiptap/extension-youtube";
import Typography from "@tiptap/extension-typography";
import Highlight from "@tiptap/extension-highlight";
import BubbleMenu from "@tiptap/extension-bubble-menu";
import Suggestion from "@tiptap/suggestion";
import TurndownService from "turndown";
import { analyze } from "./seo.js";
import { mdToHtml, looksLikeMarkdown } from "./md.js";

const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const ICON = {
  bold: "B", italic: "<i>I</i>", underline: "<u>U</u>", strike: "<s>S</s>", highlight: "<mark>H</mark>", code: "&lt;/&gt;",
  link: "🔗", bullet: "•≡", ordered: "1≡", task: "☑", quote: "❝", hr: "—", image: "🖼", table: "▦", video: "▶",
  undo: "↶", redo: "↷", clear: "T̸", left: "⇤", center: "↔", right: "⇥",
};

/* ------------------------------------------------------------------ figure: image + caption, from WordPress */
const Figure = Node.create({
  name: "figure",
  group: "block",
  content: "inline*",
  draggable: true,
  isolating: true,
  addAttributes() {
    return {
      src: { default: null },
      alt: { default: "" },
      wpId: { default: null },
      width: { default: null },
      height: { default: null },
    };
  },
  parseHTML() {
    const fromImg = (img) => ({
      src: img.getAttribute("src"), alt: img.getAttribute("alt") || "",
      wpId: img.getAttribute("data-wp-id") || ((img.className || "").match(/wp-image-(\d+)/) || [])[1] || null,
      width: img.getAttribute("width"), height: img.getAttribute("height"),
    });
    return [
      { tag: "figure", contentElement: "figcaption", getAttrs: (el) => { const img = el.querySelector("img"); return img ? fromImg(img) : false; } },
      { tag: "img[src]", getAttrs: (img) => fromImg(img) },
    ];
  },
  renderHTML({ node }) {
    const a = node.attrs;
    const img = { src: a.src, alt: a.alt || "", loading: "lazy" };
    if (a.wpId) { img["data-wp-id"] = a.wpId; img.class = "wp-image-" + a.wpId; }
    if (a.width) img.width = a.width;
    if (a.height) img.height = a.height;
    return ["figure", { class: "qr-figure" }, ["img", img], ["figcaption", 0]];
  },
  addCommands() {
    return {
      insertFigure: (attrs) => ({ commands }) => commands.insertContent({ type: this.name, attrs }),
    };
  },
});

/* ------------------------------------------------------------------ slash menu */
function slashItems(api) {
  return [
    { title: "Heading 2", hint: "Section", keys: "h2 heading title", run: (c) => c.setNode("heading", { level: 2 }) },
    { title: "Heading 3", hint: "Sub-section", keys: "h3 heading", run: (c) => c.setNode("heading", { level: 3 }) },
    { title: "Heading 4", hint: "Small heading", keys: "h4 heading", run: (c) => c.setNode("heading", { level: 4 }) },
    { title: "Bulleted list", hint: "• Items", keys: "bullet list ul", run: (c) => c.toggleBulletList() },
    { title: "Numbered list", hint: "1. Steps", keys: "numbered ordered list ol steps", run: (c) => c.toggleOrderedList() },
    { title: "Checklist", hint: "☐ Boxes to tick", keys: "checklist todo task checkbox", run: (c) => c.toggleTaskList() },
    { title: "Quote", hint: "A quote or testimonial", keys: "quote blockquote testimonial", run: (c) => c.toggleBlockquote() },
    { title: "Table", hint: "Rows and columns", keys: "table grid", run: (c) => c.insertTable({ rows: 3, cols: 3, withHeaderRow: true }) },
    { title: "Image", hint: "From the WordPress media library", keys: "image picture photo", run: (c) => { c.run(); api.image(); return null; } },
    { title: "YouTube video", hint: "Embed a video", keys: "youtube video embed", run: (c) => { c.run(); api.video(); return null; } },
    { title: "Divider", hint: "A line across", keys: "divider hr line rule", run: (c) => c.setHorizontalRule() },
    { title: "Code", hint: "Code block", keys: "code pre", run: (c) => c.toggleCodeBlock() },
  ];
}

function makeSlash(api) {
  return Extension.create({
    name: "slash",
    addProseMirrorPlugins() {
      const editor = this.editor;
      return [Suggestion({
        editor,
        char: "/",
        startOfLine: false,
        allow: ({ state, range }) => !state.doc.resolve(range.from).parent.type.spec.code,
        items: ({ query }) => {
          const q = query.toLowerCase();
          return slashItems(api).filter((i) => !q || i.title.toLowerCase().includes(q) || i.keys.includes(q)).slice(0, 12);
        },
        command: ({ editor, range, props }) => {
          const chain = editor.chain().focus().deleteRange(range);
          const r = props.run(chain);
          if (r) r.run();
        },
        render: () => {
          let el, items = [], index = 0, command = null;
          const draw = () => {
            el.innerHTML = items.length ? items.map((it, i) => '<button type="button" class="qe-slash-item' + (i === index ? " on" : "") + '" data-i="' + i + '"><b>' + esc(it.title) + "</b><span>" + esc(it.hint) + "</span></button>").join("")
              : '<div class="qe-slash-empty">No match</div>';
          };
          const place = (rect) => { if (!rect) return; const r = rect(); el.style.left = (r.left + window.scrollX) + "px"; el.style.top = (r.bottom + window.scrollY + 6) + "px"; };
          return {
            onStart: (props) => {
              el = document.createElement("div");
              el.className = "qe-slash";
              el.setAttribute("role", "listbox");
              document.body.appendChild(el);
              items = props.items; index = 0; command = props.command;
              el.addEventListener("mousedown", (e) => { const b = e.target.closest(".qe-slash-item"); if (b) { e.preventDefault(); command(items[+b.dataset.i]); } });
              draw(); place(props.clientRect);
            },
            onUpdate: (props) => { items = props.items; index = 0; command = props.command; draw(); place(props.clientRect); },
            onKeyDown: ({ event }) => {
              if (!items.length) return false;
              if (event.key === "ArrowDown") { index = (index + 1) % items.length; draw(); return true; }
              if (event.key === "ArrowUp") { index = (index + items.length - 1) % items.length; draw(); return true; }
              if (event.key === "Enter" || event.key === "Tab") { command(items[index]); return true; }
              if (event.key === "Escape") { el.remove(); return true; }
              return false;
            },
            onExit: () => { if (el) el.remove(); },
          };
        },
      })];
    },
  });
}

/* ------------------------------------------------------------------ small popovers (link, alt text, video) */
function popover(anchor, html, onReady) {
  closePopovers();
  const box = document.createElement("div");
  box.className = "qe-pop";
  box.innerHTML = html;
  document.body.appendChild(box);
  const r = anchor.getBoundingClientRect ? anchor.getBoundingClientRect() : anchor;
  box.style.left = Math.max(8, Math.min(window.innerWidth - box.offsetWidth - 8, r.left + window.scrollX)) + "px";
  box.style.top = (r.bottom + window.scrollY + 8) + "px";
  const off = (e) => { if (!box.contains(e.target)) close(); };
  const key = (e) => { if (e.key === "Escape") close(); };
  function close() { box.remove(); document.removeEventListener("mousedown", off, true); document.removeEventListener("keydown", key, true); }
  setTimeout(() => { document.addEventListener("mousedown", off, true); document.addEventListener("keydown", key, true); });
  box._close = close;
  onReady(box, close);
  return box;
}
function closePopovers() { document.querySelectorAll(".qe-pop").forEach((b) => (b._close ? b._close() : b.remove())); }

function selectionRect(editor) {
  const { from, to } = editor.state.selection;
  const a = editor.view.coordsAtPos(from), b = editor.view.coordsAtPos(to);
  return { left: Math.min(a.left, b.left), right: Math.max(a.right, b.right), top: Math.min(a.top, b.top), bottom: Math.max(a.bottom, b.bottom) };
}

function normalizeUrl(raw, siteUrl) {
  let u = (raw || "").trim();
  if (!u) return "";
  if (/^(mailto:|tel:|#)/i.test(u)) return u;
  if (u.startsWith("/") && siteUrl) return siteUrl.replace(/\/$/, "") + u;
  if (!/^https?:\/\//i.test(u)) u = "https://" + u;
  try { return new URL(u).href; } catch (e) { return ""; }
}

/* ------------------------------------------------------------------ paste cleanup (Word, Google Docs, web pages) */
function cleanPastedHtml(html) {
  return html
    .replace(/<!--[\s\S]*?-->/g, "")
    .replace(/<\/?o:p[^>]*>/gi, "")
    .replace(/<(meta|link|style|script)[^>]*>[\s\S]*?(<\/\1>)?/gi, "")
    .replace(/\s(class|style|lang|id|dir|data-[\w-]+)="[^"]*"/gi, (m, a) => (/^data-(wp-id|type|checked|youtube)/i.test(a) ? m : ""))
    .replace(/<span>\s*<\/span>/gi, "");
}

/* ------------------------------------------------------------------ markdown export */
function makeTurndown() {
  const td = new TurndownService({ headingStyle: "atx", bulletListMarker: "-", codeBlockStyle: "fenced" });
  td.addRule("taskItem", {
    filter: (n) => n.nodeName === "LI" && n.getAttribute("data-type") === "taskItem",
    replacement: (content, n) => "- [" + (n.getAttribute("data-checked") === "true" ? "x" : " ") + "] " + content.trim().replace(/\n+/g, " ") + "\n",
  });
  td.addRule("figure", {
    filter: "figure",
    replacement: (content, n) => { const img = n.querySelector("img"); const cap = n.querySelector("figcaption"); return img ? "\n\n![" + (img.alt || "") + "](" + img.src + ")" + (cap && cap.textContent.trim() ? "\n*" + cap.textContent.trim() + "*" : "") + "\n\n" : ""; },
  });
  td.addRule("youtube", {
    filter: (n) => n.nodeName === "DIV" && n.hasAttribute("data-youtube-video"),
    replacement: (c, n) => { const f = n.querySelector("iframe"); return f ? "\n\n" + f.src + "\n\n" : ""; },
  });
  return td;
}
const toMarkdown = (html) => makeTurndown().turndown(html || "");

/* ------------------------------------------------------------------ the editor */
function mount(opts) {
  const host = opts.el;
  const site = opts.site;
  const api = {};
  host.innerHTML =
    '<div class="qe-toolbar" role="toolbar" aria-label="Formatting"></div>' +
    '<div class="qe-table-bar" hidden></div><div class="qe-figure-bar" hidden></div>' +
    '<div class="qe-doc"></div><div class="qe-bubble" role="toolbar" aria-label="Selection"></div>';
  const bar = host.querySelector(".qe-toolbar"), tableBar = host.querySelector(".qe-table-bar"), figBar = host.querySelector(".qe-figure-bar");
  const bubble = host.querySelector(".qe-bubble");

  const editor = new Editor({
    element: host.querySelector(".qe-doc"),
    content: opts.content || "",
    extensions: [
      StarterKit.configure({
        heading: { levels: [2, 3, 4] },
        link: { openOnClick: false, autolink: true, defaultProtocol: "https", HTMLAttributes: { rel: "noopener", target: null } },
        undoRedo: { depth: 300 },
      }),
      Figure,
      Table.configure({ resizable: false }), TableRow, TableHeader, TableCell,
      TaskList, TaskItem.configure({ nested: true }),
      TextAlign.configure({ types: ["heading", "paragraph"] }),
      Highlight,
      Typography,
      Youtube.configure({ nocookie: true, controls: true, width: 640, height: 360, HTMLAttributes: { class: "qr-video" } }),
      CharacterCount,
      Placeholder.configure({
        placeholder: ({ node, pos }) => (node.type.name === "heading" ? "Heading" : pos === 0 ? (opts.placeholder || "Start writing, or type / for headings, images, tables…") : "Type / for blocks"),
        includeChildren: false,
      }),
      BubbleMenu.configure({
        element: bubble,
        shouldShow: ({ editor, state }) => {
          const { from, to, empty } = state.selection;
          if (empty || editor.isActive("figure") || editor.isActive("codeBlock")) return false;
          return state.doc.textBetween(from, to, " ").trim().length > 0;
        },
      }),
      makeSlash(api),
    ],
    editorProps: {
      attributes: { class: "qr-prose", spellcheck: "true", "aria-label": "Content", role: "textbox", "aria-multiline": "true" },
      transformPastedHTML: cleanPastedHtml,
      handlePaste: (view, event) => {
        const files = Array.from((event.clipboardData && event.clipboardData.files) || []).filter((f) => f.type.startsWith("image/"));
        if (files.length) { uploadAndInsert(files); return true; }
        const html = event.clipboardData && event.clipboardData.getData("text/html");
        const text = event.clipboardData && event.clipboardData.getData("text/plain");
        if (!html && text && looksLikeMarkdown(text)) { editor.commands.insertContent(mdToHtml(text)); return true; }
        return false;
      },
      handleDrop: (view, event, slice, moved) => {
        if (moved) return false;
        const files = Array.from((event.dataTransfer && event.dataTransfer.files) || []).filter((f) => f.type.startsWith("image/"));
        if (!files.length) return false;
        event.preventDefault();
        const pos = view.posAtCoords({ left: event.clientX, top: event.clientY });
        if (pos) editor.commands.setTextSelection(pos.pos);
        uploadAndInsert(files);
        return true;
      },
    },
    onUpdate: () => { if (opts.onChange) opts.onChange(); },
    onSelectionUpdate: () => refreshBars(),
    onTransaction: () => refreshBars(),
  });

  /* ---------- actions shared by toolbar, bubble menu and slash menu ---------- */
  api.link = () => {
    const prev = editor.getAttributes("link");
    const anchor = selectionRect(editor);
    popover(anchor, '<label class="qe-pop-l">Link address</label><input class="qe-pop-in" type="text" placeholder="https://… or /page-on-this-site" value="' + esc(prev.href || "") + '">' +
      '<label class="qe-pop-check"><input type="checkbox" class="qe-pop-new"' + (prev.target === "_blank" ? " checked" : "") + "> Open in a new tab</label>" +
      '<div class="qe-pop-actions">' + (prev.href ? '<button type="button" class="btn btn-sm btn-quiet qe-unlink">Remove link</button>' : "") + '<button type="button" class="btn btn-sm btn-primary qe-ok">Apply</button></div><div class="qe-pop-err"></div>',
    (box, close) => {
      const input = box.querySelector(".qe-pop-in");
      input.focus(); input.select();
      const apply = () => {
        const href = normalizeUrl(input.value, opts.siteUrl);
        if (!href) { box.querySelector(".qe-pop-err").textContent = "That doesn't look like a web address."; return; }
        const attrs = { href, target: box.querySelector(".qe-pop-new").checked ? "_blank" : null };
        const chain = editor.chain().focus().extendMarkRange("link");
        if (editor.state.selection.empty && !prev.href) chain.insertContent({ type: "text", text: input.value.trim(), marks: [{ type: "link", attrs }] }).run();
        else chain.setLink(attrs).run();
        close();
      };
      box.querySelector(".qe-ok").onclick = apply;
      input.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); apply(); } });
      const un = box.querySelector(".qe-unlink");
      if (un) un.onclick = () => { editor.chain().focus().extendMarkRange("link").unsetLink().run(); close(); };
    });
  };

  async function uploadAndInsert(files) {
    if (!window.QRMedia || !site) { opts.notify && opts.notify("Images need the site connected to WordPress.", true); return; }
    for (const f of files) {
      opts.notify && opts.notify("Uploading " + f.name + " to WordPress…");
      try {
        const it = await window.QRMedia.upload(f, site);
        editor.chain().focus().insertFigure({ src: it.url, alt: it.alt || "", wpId: it.id, width: it.width || null, height: it.height || null }).run();
        opts.notify && opts.notify(it.alt ? "Image added." : "Image added. Give it a description (click it, then Alt text).");
      } catch (e) { opts.notify && opts.notify(f.name + ": " + e.message, true); }
    }
  }

  api.image = async () => {
    if (!window.QRMedia || !site) { opts.notify && opts.notify("Connect the site's WordPress plugin to add images.", true); return; }
    const it = await window.QRMedia.pick({ site });
    if (it) editor.chain().focus().insertFigure({ src: it.url, alt: it.alt || "", wpId: it.id, width: it.width || null, height: it.height || null }).run();
  };

  api.video = () => {
    popover(selectionRect(editor), '<label class="qe-pop-l">YouTube link</label><input class="qe-pop-in" type="url" placeholder="https://www.youtube.com/watch?v=…"><div class="qe-pop-actions"><button type="button" class="btn btn-sm btn-primary qe-ok">Embed</button></div><div class="qe-pop-err"></div>',
      (box, close) => {
        const input = box.querySelector(".qe-pop-in");
        input.focus();
        const go = () => {
          const ok = /^(https?:\/\/)?(www\.|m\.)?(youtube\.com|youtu\.be|youtube-nocookie\.com)\//i.test(input.value.trim());
          if (!ok) { box.querySelector(".qe-pop-err").textContent = "Paste a YouTube video link."; return; }
          editor.chain().focus().setYoutubeVideo({ src: input.value.trim() }).run();
          close();
        };
        box.querySelector(".qe-ok").onclick = go;
        input.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); go(); } });
      });
  };

  api.alt = () => {
    const attrs = editor.getAttributes("figure");
    popover(selectionRect(editor), '<label class="qe-pop-l">Describe the image (alt text)</label><input class="qe-pop-in" maxlength="300" value="' + esc(attrs.alt || "") + '" placeholder="What the picture shows, for screen readers and Google">' +
      '<div class="qe-pop-actions"><button type="button" class="btn btn-sm btn-primary qe-ok">Save</button></div>', (box, close) => {
      const input = box.querySelector(".qe-pop-in");
      input.focus();
      const save = () => {
        const alt = input.value.trim();
        editor.chain().focus().updateAttributes("figure", { alt }).run();
        if (attrs.wpId && window.QRMedia) window.QRMedia.saveAlt({ id: attrs.wpId }, site, alt).catch(() => {});
        close();
      };
      box.querySelector(".qe-ok").onclick = save;
      input.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); save(); } });
    });
  };

  api.replaceImage = async () => {
    if (!window.QRMedia || !site) return;
    const it = await window.QRMedia.pick({ site });
    if (it) editor.chain().focus().updateAttributes("figure", { src: it.url, alt: it.alt || editor.getAttributes("figure").alt, wpId: it.id, width: it.width || null, height: it.height || null }).run();
  };

  api.removeFigure = () => {
    const { $from } = editor.state.selection;
    for (let d = $from.depth; d >= 0; d--) {
      if ($from.node(d).type.name === "figure") {
        editor.chain().focus().deleteRange({ from: $from.before(d), to: $from.after(d) }).run();
        return;
      }
    }
    editor.chain().focus().deleteSelection().run();
  };

  api.ai = async (action) => {
    if (!opts.ai) return;
    const { from, to } = editor.state.selection;
    const text = editor.state.doc.textBetween(from, to, "\n");
    if (!text.trim()) return;
    opts.notify && opts.notify("Rewriting…");
    try {
      const out = await opts.ai(action, text);
      if (out) {
        editor.chain().focus().insertContentAt({ from, to }, out).run();
        opts.notify && opts.notify("Rewritten. Undo (Ctrl+Z) brings the original back.");
      }
    } catch (e) { opts.notify && opts.notify(e.message, true); }
  };

  /* ---------- toolbar ---------- */
  const TOOLS = [
    { k: "block", type: "select" },
    "|",
    { k: "bold", title: "Bold (Ctrl+B)", run: () => editor.chain().focus().toggleBold().run(), on: () => editor.isActive("bold") },
    { k: "italic", title: "Italic (Ctrl+I)", run: () => editor.chain().focus().toggleItalic().run(), on: () => editor.isActive("italic") },
    { k: "underline", title: "Underline (Ctrl+U)", run: () => editor.chain().focus().toggleUnderline().run(), on: () => editor.isActive("underline") },
    { k: "strike", title: "Strikethrough", run: () => editor.chain().focus().toggleStrike().run(), on: () => editor.isActive("strike") },
    { k: "highlight", title: "Highlight", run: () => editor.chain().focus().toggleHighlight().run(), on: () => editor.isActive("highlight") },
    { k: "link", title: "Link (Ctrl+K)", run: api.link, on: () => editor.isActive("link") },
    "|",
    { k: "bullet", title: "Bulleted list", run: () => editor.chain().focus().toggleBulletList().run(), on: () => editor.isActive("bulletList") },
    { k: "ordered", title: "Numbered list", run: () => editor.chain().focus().toggleOrderedList().run(), on: () => editor.isActive("orderedList") },
    { k: "task", title: "Checklist", run: () => editor.chain().focus().toggleTaskList().run(), on: () => editor.isActive("taskList") },
    { k: "quote", title: "Quote", run: () => editor.chain().focus().toggleBlockquote().run(), on: () => editor.isActive("blockquote") },
    { k: "left", title: "Align left", run: () => editor.chain().focus().setTextAlign("left").run(), on: () => editor.isActive({ textAlign: "left" }) },
    { k: "center", title: "Center", run: () => editor.chain().focus().setTextAlign("center").run(), on: () => editor.isActive({ textAlign: "center" }) },
    { k: "right", title: "Align right", run: () => editor.chain().focus().setTextAlign("right").run(), on: () => editor.isActive({ textAlign: "right" }) },
    "|",
    { k: "image", title: "Image from WordPress", run: api.image },
    { k: "table", title: "Table", run: () => editor.chain().focus().insertTable({ rows: 3, cols: 3, withHeaderRow: true }).run() },
    { k: "video", title: "YouTube video", run: api.video },
    { k: "hr", title: "Divider", run: () => editor.chain().focus().setHorizontalRule().run() },
    { k: "code", title: "Code block", run: () => editor.chain().focus().toggleCodeBlock().run(), on: () => editor.isActive("codeBlock") },
    "|",
    { k: "clear", title: "Clear formatting", run: () => editor.chain().focus().unsetAllMarks().clearNodes().run() },
    { k: "undo", title: "Undo (Ctrl+Z)", run: () => editor.chain().focus().undo().run(), off: () => !editor.can().undo() },
    { k: "redo", title: "Redo (Ctrl+Shift+Z)", run: () => editor.chain().focus().redo().run(), off: () => !editor.can().redo() },
  ];
  bar.innerHTML = TOOLS.map((t) => t === "|" ? '<span class="qe-sep"></span>'
    : t.type === "select" ? '<select class="qe-block" aria-label="Text style"><option value="p">Paragraph</option><option value="2">Heading 2</option><option value="3">Heading 3</option><option value="4">Heading 4</option></select>'
    : '<button type="button" class="qe-btn" data-k="' + t.k + '" title="' + esc(t.title) + '" aria-label="' + esc(t.title) + '">' + ICON[t.k] + "</button>").join("");
  const byKey = Object.fromEntries(TOOLS.filter((t) => t.k).map((t) => [t.k, t]));
  bar.addEventListener("mousedown", (e) => { if (e.target.closest(".qe-btn")) e.preventDefault(); });
  bar.addEventListener("click", (e) => { const b = e.target.closest(".qe-btn"); if (b) byKey[b.dataset.k].run(); });
  const blockSel = bar.querySelector(".qe-block");
  blockSel.addEventListener("change", () => {
    const v = blockSel.value;
    if (v === "p") editor.chain().focus().setParagraph().run();
    else editor.chain().focus().setHeading({ level: +v }).run();
  });

  /* ---------- bubble menu on selected text ---------- */
  bubble.innerHTML =
    '<button type="button" data-b="bold" title="Bold"><b>B</b></button><button type="button" data-b="italic" title="Italic"><i>I</i></button>' +
    '<button type="button" data-b="link" title="Link">Link</button><button type="button" data-b="h2" title="Heading 2">H2</button><button type="button" data-b="h3" title="Heading 3">H3</button>' +
    (opts.ai ? '<span class="qe-sep"></span><select data-b="ai" aria-label="Rewrite with AI"><option value="">AI ✦</option><option value="clearer">Make clearer</option><option value="shorter">Make shorter</option><option value="longer">Expand</option><option value="grammar">Fix spelling and grammar</option><option value="friendlier">Friendlier</option><option value="professional">More professional</option><option value="simpler">Simpler words</option></select>' : "");
  bubble.addEventListener("mousedown", (e) => { if (e.target.tagName === "BUTTON") e.preventDefault(); });
  bubble.addEventListener("click", (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    const k = b.dataset.b;
    if (k === "bold") editor.chain().focus().toggleBold().run();
    else if (k === "italic") editor.chain().focus().toggleItalic().run();
    else if (k === "link") api.link();
    else if (k === "h2") editor.chain().focus().toggleHeading({ level: 2 }).run();
    else if (k === "h3") editor.chain().focus().toggleHeading({ level: 3 }).run();
  });
  const aiSel = bubble.querySelector("select");
  if (aiSel) aiSel.addEventListener("change", () => { const v = aiSel.value; aiSel.value = ""; if (v) api.ai(v); });

  /* ---------- table and image bars ---------- */
  tableBar.innerHTML = '<span class="muted small">Table:</span>' + [
    ["Row above", "addRowBefore"], ["Row below", "addRowAfter"], ["Column left", "addColumnBefore"], ["Column right", "addColumnAfter"],
    ["Delete row", "deleteRow"], ["Delete column", "deleteColumn"], ["Header row", "toggleHeaderRow"], ["Delete table", "deleteTable"],
  ].map(([l, c]) => '<button type="button" class="btn btn-sm btn-quiet" data-c="' + c + '">' + l + "</button>").join("");
  tableBar.addEventListener("mousedown", (e) => e.preventDefault());
  tableBar.addEventListener("click", (e) => { const b = e.target.closest("button"); if (b) editor.chain().focus()[b.dataset.c]().run(); });
  figBar.innerHTML = '<span class="muted small">Image:</span><button type="button" class="btn btn-sm btn-quiet" data-f="alt">Alt text</button><button type="button" class="btn btn-sm btn-quiet" data-f="replace">Replace</button><button type="button" class="btn btn-sm btn-quiet" data-f="remove">Remove</button><span class="qe-fig-warn"></span>';
  figBar.addEventListener("mousedown", (e) => e.preventDefault());
  figBar.addEventListener("click", (e) => {
    const b = e.target.closest("button"); if (!b) return;
    ({ alt: api.alt, replace: api.replaceImage, remove: api.removeFigure })[b.dataset.f]();
  });

  function refreshBars() {
    bar.querySelectorAll(".qe-btn").forEach((b) => {
      const t = byKey[b.dataset.k];
      b.classList.toggle("on", !!(t.on && t.on()));
      b.disabled = !!(t.off && t.off());
    });
    const h = [2, 3, 4].find((l) => editor.isActive("heading", { level: l }));
    blockSel.value = h ? String(h) : "p";
    tableBar.hidden = !editor.isActive("table");
    const inFig = editor.isActive("figure");
    figBar.hidden = !inFig;
    if (inFig) figBar.querySelector(".qe-fig-warn").textContent = editor.getAttributes("figure").alt ? "" : "No description yet";
  }

  /* ---------- keyboard: Ctrl+K link, Ctrl+S save ---------- */
  editor.view.dom.addEventListener("keydown", (e) => {
    const mod = e.metaKey || e.ctrlKey;
    if (mod && e.key.toLowerCase() === "k") { e.preventDefault(); api.link(); }
    if (mod && e.key.toLowerCase() === "s") { e.preventDefault(); opts.onSave && opts.onSave(); }
  });

  refreshBars();
  return {
    editor,
    api,
    getHTML: () => (editor.isEmpty ? "" : editor.getHTML()),
    setHTML: (html) => editor.commands.setContent(html || "", { emitUpdate: true }),
    words: () => editor.storage.characterCount.words(),
    characters: () => editor.storage.characterCount.characters(),
    headings: () => {
      const out = [];
      editor.state.doc.descendants((node, pos) => { if (node.type.name === "heading") out.push({ level: node.attrs.level, text: node.textContent, pos }); });
      return out;
    },
    goTo: (pos) => { editor.chain().focus().setTextSelection(pos + 1).scrollIntoView().run(); },
    focus: () => editor.commands.focus(),
    destroy: () => editor.destroy(),
  };
}

export { mount, analyze, toMarkdown, mdToHtml };
export { mountMail } from "./mail.js";
