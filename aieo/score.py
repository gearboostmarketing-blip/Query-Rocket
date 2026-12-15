"""The AIEO score and the gap report, worked out from AI visibility scans."""
from collections import Counter
from urllib.parse import urlparse

from core.models import AIScan

# Sources that are the engines themselves or too general to act on.
IGNORE = {"google.com", "bing.com", "openai.com", "chatgpt.com", "perplexity.ai", "wikipedia.org", "youtube.com",
          "gemini.google.com", "anthropic.com", "claude.ai", "duckduckgo.com"}


def _domain(c):
    c = (c or "").strip().lower()
    host = urlparse(c).hostname if "://" in c else c.split("/")[0]
    return (host or "").removeprefix("www.")


def score(scan):
    """0-100 from one scan: mentioned 50, cited 30, named early 20. None when the scan has no usable answers."""
    answers = [a for a in scan.answers.all() if not a.error] if scan else []
    if not answers:
        return None
    n = len(answers)
    mentioned = [a for a in answers if a.mentioned]
    cited = sum(1 for a in answers if a.cited)
    pos = [max(0.0, 1 - (a.position - 1) * 0.25) for a in mentioned if a.position]
    position_part = (sum(pos) / n) if pos else 0
    return {"score": round(50 * len(mentioned) / n + 30 * cited / n + 20 * position_part),
            "mention_rate": round(100 * len(mentioned) / n), "cite_rate": round(100 * cited / n), "answers": n}


def latest_two(site):
    done = list(AIScan.objects.filter(site=site, status=AIScan.DONE).order_by("-created_at")[:2])
    return (done[0] if done else None), (done[1] if len(done) > 1 else None)


def gaps(scan, own_domains):
    """What the scan says is missing: sources trusted instead, wrong facts, questions where the business never appears."""
    own = {d.lower().removeprefix("www.") for d in own_domains}
    sources, facts, competitors = Counter(), Counter(), Counter()
    by_prompt = {}
    for a in scan.answers.all():
        if a.error:
            continue
        p = by_prompt.setdefault(a.prompt_text, {"mentioned": 0, "cited": 0, "n": 0})
        p["n"] += 1
        p["mentioned"] += int(a.mentioned)
        p["cited"] += int(a.cited)
        for c in a.citations or []:
            d = _domain(c)
            if d and d not in own and not any(d == i or d.endswith("." + i) for i in IGNORE):
                sources[d] += 1
        for f in a.wrong_facts or []:
            if str(f).strip():
                facts[str(f).strip()[:280]] += 1
        if not a.mentioned:
            for b in (a.businesses or [])[:3]:
                competitors[str(b)[:120]] += 1
    missing = [q for q, p in by_prompt.items() if p["mentioned"] == 0]
    never_cited = [q for q, p in by_prompt.items() if p["cited"] == 0]
    return {"sources": sources.most_common(15), "facts": facts.most_common(10), "competitors": competitors.most_common(8),
            "missing": missing, "never_cited": never_cited}
