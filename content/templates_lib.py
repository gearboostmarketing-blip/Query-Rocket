"""Content frameworks. Each gives the AI an outline to follow and the person a starting point."""

TEMPLATES = {
    "comparison": ("Comparison", "blog", "X vs Y for [audience]: what each is, side-by-side table (cost, lifespan, upkeep, best for), "
                   "who should pick which, our honest recommendation, FAQ."),
    "cost_guide": ("Cost guide", "blog", "How much does X cost in [area]: the short answer with a real range up front, what changes the "
                   "price, example jobs with prices, how to save, red flags in cheap quotes, FAQ, call to action."),
    "best_of": ("Best / rating roundup", "blog", "The best X for Y: how we judged, the picks with one-line verdicts and pros/cons, "
                "a comparison table, who each suits, FAQ. Honest: include options the business doesn't sell where fair."),
    "how_to": ("How-to guide", "blog", "How to X: who it's for, what you need, numbered steps, common mistakes, when to call a pro."),
    "signs": ("Signs you need…", "blog", "N signs you need X: each sign with why it matters and what to do, cost of waiting, next step."),
    "local_guide": ("Local guide", "blog", "A useful guide to [town] for the business's customers (seasonal, events, routes, tips), "
                    "with the business's genuine role in it."),
    "faq": ("FAQ page", "page", "The questions customers actually ask, each answered in 2 to 4 direct sentences, answer first."),
    "service_page": ("Service page", "page", "Answer-first summary, what's included, prices or ranges, areas served, process, proof "
                     "(reviews, years, guarantees), FAQ, clear call to action with phone."),
    "case_study": ("Case study", "blog", "The customer and problem, what we did, the result with numbers, a quote, what it means for readers."),
    "seasonal": ("Seasonal post", "blog", "Why this season matters for X, a timely checklist, an offer or booking nudge."),
    "gbp_update": ("Google profile update", "gbp", "Under 1,500 characters: one timely point, one concrete detail, a clear action."),
    "gbp_offer": ("Google profile offer", "gbp", "The offer in one line, terms, dates, how to redeem."),
    "social_tip": ("Social tip", "social", "One useful tip in 2 to 4 short lines, a question to invite replies, no more than 2 hashtags."),
    "social_proof": ("Social: customer win", "social", "A short customer story or review quote, what we did, a light call to action."),
    "linkedin_insight": ("LinkedIn insight", "social", "A first-person lesson from the business's work: the hook, the story, the lesson, a question."),
    "newsletter": ("Newsletter", "email", "Subject line options, a friendly opener, 2 or 3 short sections, one main call to action."),
    "promo_email": ("Promo email", "email", "Subject line options, the offer up top, why now, details, a single button."),
    "checklist_magnet": ("Checklist lead magnet", "magnet", "A printable checklist: a title, a one-paragraph intro, 10 to 20 tick-box "
                         "items in sections, a closing tip, and a note on how the business can help."),
    "guide_magnet": ("Guide lead magnet", "magnet", "A short guide (3 to 6 pages): intro, 4 to 6 sections with headings, practical "
                     "tips, a summary, and how to get in touch."),
}


def for_kind(kind):
    return [(k, v[0]) for k, v in TEMPLATES.items() if v[1] == kind] or [(k, v[0]) for k, v in TEMPLATES.items()]
