from datetime import datetime, time, timedelta

from django.db.models import Count
from django.utils import timezone

from data import metrics


@metrics.collector
def social(client, day):
    from .models import Publication
    start = timezone.make_aware(datetime.combine(day, time.min))
    rows = (Publication.objects.filter(account__client=client, status=Publication.PUBLISHED, published_at__gte=start,
                                       published_at__lt=start + timedelta(days=1)).values("account__platform").annotate(n=Count("id")))
    out = [("social", "posts", r["account__platform"], r["n"]) for r in rows]
    if out:
        out.append(("social", "posts", "", sum(r[3] for r in out)))
    return out
social.source = "social"
metrics.LABELS[("social", "posts")] = "Posts published"
