/* The SEO and readability checks shown beside the editor. Plain, actionable, no jargon. */

function syllables(word) {
  let w = word.toLowerCase().replace(/[^a-z]/g, "");
  if (!w) return 0;
  if (w.length <= 3) return 1;
  w = w.replace(/(?:[^laeiouy]es|ed|[^laeiouy]e)$/, "").replace(/^y/, "");
  const m = w.match(/[aeiouy]{1,2}/g);
  return Math.max(1, m ? m.length : 1);
}

function sentencesOf(text) {
  return text.replace(/\s+/g, " ").split(/(?<=[.!?])\s+(?=[A-Z0-9"“(])/).map((s) => s.trim()).filter((s) => s.split(" ").length > 2);
}

function count(hay, needle) {
  if (!needle) return 0;
  const re = new RegExp("(^|[^\\p{L}\\p{N}])" + needle.replace(/[.*+?^${}()|[\]\\]/g, "\\$&") + "(?=$|[^\\p{L}\\p{N}])", "giu");
  return (hay.match(re) || []).length;
}

export function readability(text) {
  const words = (text.match(/[\p{L}\p{N}'’-]+/gu) || []);
  const sents = sentencesOf(text);
  const nW = words.length, nS = Math.max(1, sents.length);
  const syl = words.reduce((a, w) => a + syllables(w), 0);
  const flesch = nW ? Math.round(206.835 - 1.015 * (nW / nS) - 84.6 * (syl / nW)) : 0;
  const long = sents.filter((s) => s.split(/\s+/).length > 25).length;
  const passive = sents.filter((s) => /\b(am|is|are|was|were|be|been|being)\s+(\w+ed|\w+en|made|done|built|sold|given|taken|seen|known)\b/i.test(s)).length;
  const grade = flesch >= 80 ? "Very easy" : flesch >= 60 ? "Easy" : flesch >= 50 ? "Fairly hard" : flesch >= 30 ? "Hard" : "Very hard";
  return { words: nW, sentences: sents.length, flesch, grade, avgSentence: nW ? Math.round(nW / nS) : 0,
           longPct: sents.length ? Math.round(100 * long / sents.length) : 0, passivePct: sents.length ? Math.round(100 * passive / sents.length) : 0 };
}

/* d: {kind, title, metaTitle, metaDesc, slug, keyword, html, siteUrl, featured, excerpt} */
export function analyze(d) {
  const doc = new DOMParser().parseFromString("<div>" + (d.html || "") + "</div>", "text/html");
  const root = doc.body.firstChild;
  const text = root.textContent || "";
  const kw = (d.keyword || "").trim().toLowerCase();
  const r = readability(text);
  const checks = [];
  const add = (state, msg, weight) => checks.push({ state, msg, weight: weight || 1 });
  const seoTitle = (d.metaTitle || d.title || "").trim();
  const desc = (d.metaDesc || "").trim();
  const isPost = d.kind === "blog";
  const minWords = isPost ? 600 : d.kind === "page" ? 300 : 0;

  // Focus keyword
  if (!kw) add("bad", "Set a focus keyword: the main phrase someone would search to find this.", 3);
  else {
    const inTitle = count(seoTitle.toLowerCase(), kw) > 0;
    add(inTitle ? "good" : "bad", inTitle ? "The focus keyword is in the SEO title." : "Put the focus keyword in the SEO title, ideally near the start.", 3);
    const slugHas = (d.slug || "").toLowerCase().includes(kw.replace(/\s+/g, "-"));
    add(slugHas ? "good" : "warn", slugHas ? "The keyword is in the web address." : "Put the keyword in the web address (slug).", 1);
    const inDesc = count(desc.toLowerCase(), kw) > 0;
    add(inDesc ? "good" : "warn", inDesc ? "The keyword is in the meta description." : "Use the keyword in the meta description.", 1);
    const first = (root.querySelector("p") || { textContent: "" }).textContent.toLowerCase();
    const early = count(text.toLowerCase().split(/\s+/).slice(0, 100).join(" "), kw) > 0 || count(first, kw) > 0;
    add(early ? "good" : "warn", early ? "The keyword appears in the opening." : "Mention the keyword in the first paragraph.", 2);
    const subs = Array.from(root.querySelectorAll("h2,h3")).some((h) => count(h.textContent.toLowerCase(), kw) > 0);
    add(subs ? "good" : "warn", subs ? "A subheading uses the keyword." : "Use the keyword (or a close variation) in at least one subheading.", 1);
    const n = count(text.toLowerCase(), kw);
    const density = r.words ? (100 * n * kw.split(/\s+/).length) / r.words : 0;
    if (r.words >= 150) {
      if (density > 3) add("bad", `The keyword appears ${n} times (${density.toFixed(1)}%). That reads as stuffing; use variations instead.`, 2);
      else if (n < 2) add("warn", `The keyword appears ${n} time${n === 1 ? "" : "s"}. Use it naturally a few more times.`, 1);
      else add("good", `The keyword appears ${n} times (${density.toFixed(1)}%): natural.`, 1);
    }
  }

  // Title and description
  const tl = seoTitle.length;
  if (!tl) add("bad", "Add a title.", 2);
  else if (tl > 60) add("warn", `The SEO title is ${tl} characters; Google cuts it around 60.`, 1);
  else if (tl < 30) add("warn", `The SEO title is short (${tl} characters). Aim for 40 to 60.`, 1);
  else add("good", `The SEO title length is good (${tl} characters).`, 1);
  const dl = desc.length;
  if (!dl) add("bad", "Write a meta description: the two lines under the title in Google.", 2);
  else if (dl > 158) add("warn", `The meta description is ${dl} characters; Google cuts it around 155.`, 1);
  else if (dl < 110) add("warn", `The meta description is short (${dl} characters). Aim for 120 to 155.`, 1);
  else add("good", `The meta description length is good (${dl} characters).`, 1);

  // Content
  if (minWords) {
    if (r.words < minWords) add(r.words < minWords / 2 ? "bad" : "warn", `${r.words} words. ${isPost ? "Posts that rank usually run 600 words or more" : "Pages need at least 300 words to stand a chance"}.`, 2);
    else add("good", `${r.words} words: enough depth.`, 2);
  }
  const hs = Array.from(root.querySelectorAll("h2,h3,h4"));
  const h2s = root.querySelectorAll("h2").length;
  if (r.words > 300 && !h2s) add("warn", "Break the text up with subheadings (Heading 2). People scan before they read.", 2);
  else if (h2s) add("good", `${h2s} section heading${h2s === 1 ? "" : "s"}.`, 1);
  let prev = 1, skipped = false;
  hs.forEach((h) => { const l = +h.tagName[1]; if (l > prev + 1) skipped = true; prev = l; });
  if (skipped) add("warn", "A heading level is skipped (e.g. Heading 2 straight to Heading 4). Keep them in order.", 1);
  const imgs = Array.from(root.querySelectorAll("img"));
  if (isPost && !imgs.length) add("warn", "Add at least one image. Posts with images get read and shared more.", 1);
  const noAlt = imgs.filter((i) => !(i.getAttribute("alt") || "").trim()).length;
  if (noAlt) add("bad", `${noAlt} image${noAlt === 1 ? " has" : "s have"} no description (alt text).`, 2);
  else if (imgs.length) add("good", "Every image has a description.", 1);
  if (kw && imgs.length && !imgs.some((i) => (i.getAttribute("alt") || "").toLowerCase().includes(kw))) add("warn", "Use the keyword in one image's description, where it fits.", 1);
  let host = "";
  try { host = new URL(d.siteUrl).hostname.replace(/^www\./, ""); } catch (e) { host = ""; }
  const links = Array.from(root.querySelectorAll("a[href]")).map((a) => a.getAttribute("href"));
  const internal = links.filter((h) => h.startsWith("/") || (host && h.includes(host))).length;
  const external = links.length - internal;
  if (r.words > 200) {
    add(internal ? "good" : "warn", internal ? `${internal} link${internal === 1 ? "" : "s"} to the site's own pages.` : "Link to at least one of the site's own pages (a service page, a related post).", 2);
    add(external ? "good" : "warn", external ? `${external} link${external === 1 ? "" : "s"} to other sites.` : "Link to one trustworthy outside source, if you cite a fact.", 1);
  }
  const longParas = Array.from(root.querySelectorAll("p")).filter((p) => (p.textContent.match(/\S+/g) || []).length > 150).length;
  if (longParas) add("warn", `${longParas} paragraph${longParas === 1 ? " is" : "s are"} over 150 words. Split long paragraphs.`, 1);
  if (isPost && !d.featured) add("warn", "Choose a featured image. It shows when the post is shared and on the blog page.", 1);
  if (isPost && !(d.excerpt || "").trim()) add("warn", "Write a short excerpt for the blog listing.", 1);
  if (d.slug && d.slug.length > 75) add("warn", "The web address is long. Keep slugs to a few words.", 1);

  // Readability
  if (r.words >= 100) {
    add(r.flesch >= 60 ? "good" : r.flesch >= 45 ? "warn" : "bad", `Reading ease ${r.flesch} (${r.grade.toLowerCase()}). ${r.flesch >= 60 ? "Easy for most people." : "Use shorter sentences and everyday words."}`, 2);
    if (r.longPct > 25) add("warn", `${r.longPct}% of sentences are over 25 words. Aim for under 25%.`, 1);
    if (r.passivePct > 15) add("warn", `${r.passivePct}% of sentences look passive ("was fixed by us"). Say who did what.`, 1);
  }

  const total = checks.reduce((a, c) => a + c.weight, 0) || 1;
  const got = checks.reduce((a, c) => a + c.weight * (c.state === "good" ? 1 : c.state === "warn" ? 0.5 : 0), 0);
  const order = { bad: 0, warn: 1, good: 2 };
  checks.sort((a, b) => order[a.state] - order[b.state] || b.weight - a.weight);
  return { score: Math.round(100 * got / total), checks, readability: r };
}
