"""Google Business Profile numbers into Data Rocket's hub."""
from datetime import datetime, time, timedelta

from django.db.models import Avg
from django.utils import timezone

from data import metrics


@metrics.collector
def local(client, day):
    from .models import GbpDaily, Review
    out = []
    row = GbpDaily.objects.filter(client=client, date=day).first()
    if row:
        out += [("local", "views", "", row.views), ("local", "calls", "", row.calls), ("local", "directions", "", row.directions),
                ("local", "website", "", row.website)]
    start = timezone.make_aware(datetime.combine(day, time.min))
    new = Review.objects.filter(client=client, created_at__gte=start, created_at__lt=start + timedelta(days=1))
    if new.exists():
        out += [("local", "reviews", "", new.count()), ("local", "review_rating", "", new.aggregate(a=Avg("rating"))["a"])]
    return out
local.source = "local"
metrics.LABELS.update({("local", "views"): "Google Business Profile views", ("local", "calls"): "Calls from the Google profile",
                       ("local", "directions"): "Direction requests", ("local", "website"): "Website clicks from Google profile",
                       ("local", "reviews"): "New reviews", ("local", "review_rating"): "New review rating"})
metrics.AVERAGED.add("review_rating")
