/* Markdown pasted as plain text (from ChatGPT, notes apps…) becomes real formatting. */
const esc = (s) => s.replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

function inline(t) {
  t = esc(t);
  t = t.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2">$1</a>');
  t = t.replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>").replace(/__(.+?)__/g, "<strong>$1</strong>");
  t = t.replace(/(^|[^*\w])\*(?!\*)(.+?)\*(?!\w)/g, "$1<em>$2</em>");
  return t.replace(/`([^`]+)`/g, "<code>$1</code>");
}

export function looksLikeMarkdown(text) {
  const lines = text.split(/\r?\n/);
  const hits = lines.filter((l) => /^(#{1,6}\s|[-*+]\s|\d+[.)]\s|>\s|- \[[ x]\]\s)/i.test(l.trim()) || /\*\*[^*]+\*\*|\[[^\]]+\]\(https?:/.test(l)).length;
  return lines.length > 1 && hits >= 2;
}

export function mdToHtml(md) {
  const out = [];
  let para = [], list = null, items = [];
  const flush = () => {
    if (para.length) { out.push("<p>" + inline(para.join(" ")) + "</p>"); para = []; }
    if (list) {
      if (list === "task") out.push('<ul data-type="taskList">' + items.map((i) => '<li data-type="taskItem" data-checked="' + i.done + '"><p>' + inline(i.text) + "</p></li>").join("") + "</ul>");
      else out.push("<" + list + ">" + items.map((i) => "<li><p>" + inline(i.text) + "</p></li>").join("") + "</" + list + ">");
      list = null; items = [];
    }
  };
  for (const raw of md.split(/\r?\n/)) {
    const s = raw.trim();
    if (!s) { flush(); continue; }
    let m;
    if ((m = s.match(/^(#{1,6})\s+(.*)/))) { flush(); const lv = Math.min(4, Math.max(2, m[1].length === 1 ? 2 : m[1].length)); out.push("<h" + lv + ">" + inline(m[2]) + "</h" + lv + ">"); }
    else if ((m = s.match(/^[-*+]\s+\[( |x)\]\s+(.*)/i))) { if (list !== "task") flush(); list = "task"; items.push({ text: m[2], done: m[1].toLowerCase() === "x" }); }
    else if ((m = s.match(/^[-*+•]\s+(.*)/))) { if (list !== "ul") flush(); list = "ul"; items.push({ text: m[1] }); }
    else if ((m = s.match(/^\d+[.)]\s+(.*)/))) { if (list !== "ol") flush(); list = "ol"; items.push({ text: m[1] }); }
    else if ((m = s.match(/^>\s?(.*)/))) { flush(); out.push("<blockquote><p>" + inline(m[1]) + "</p></blockquote>"); }
    else if (/^(-{3,}|\*{3,})$/.test(s)) { flush(); out.push("<hr>"); }
    else { if (list) flush(); para.push(s); }
  }
  flush();
  return out.join("");
}
