"""Weekly opening hours, kept as {"mon": [["08:00", "17:00"], ...], ...} in the client's time zone."""
import re
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
DAY_NAMES = dict(zip(DAYS, ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]))
WEEKDAYS_8_5 = {d: [["08:00", "17:00"]] for d in DAYS[:5]}
HM = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
TIMEZONES = ["America/New_York", "America/Chicago", "America/Denver", "America/Phoenix", "America/Los_Angeles",
             "America/Anchorage", "Pacific/Honolulu", "America/Puerto_Rico", "Europe/London", "Asia/Baghdad"]


def zone(name):
    try:
        return ZoneInfo(name or "America/New_York")
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("America/New_York")


def clean(raw):
    """Keep well-formed ranges, in order, without overlaps."""
    out = {}
    for d in DAYS:
        ranges = []
        for r in (raw or {}).get(d) or []:
            if isinstance(r, (list, tuple)) and len(r) == 2 and HM.match(str(r[0])) and HM.match(str(r[1])) and str(r[0]) < str(r[1]):
                ranges.append([str(r[0]), str(r[1])])
        ranges.sort()
        merged = []
        for a, b in ranges:
            if merged and a <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], b)
            else:
                merged.append([a, b])
        if merged:
            out[d] = merged[:4]
    return out


def from_post(post, prefix="h"):
    """Form fields h_mon_open/h_mon_from/h_mon_to (one range a day from the settings page, plus an optional second)."""
    raw = {}
    for d in DAYS:
        if post.get(f"{prefix}_{d}_open"):
            raw[d] = [[post.get(f"{prefix}_{d}_from", ""), post.get(f"{prefix}_{d}_to", "")]]
            if post.get(f"{prefix}_{d}_from2") and post.get(f"{prefix}_{d}_to2"):
                raw[d].append([post.get(f"{prefix}_{d}_from2"), post.get(f"{prefix}_{d}_to2")])
    return clean(raw)


def rows(hours):
    """For the settings form: [(day, name, open, from, to, from2, to2)]."""
    out = []
    for d in DAYS:
        r = (hours or {}).get(d) or []
        out.append((d, DAY_NAMES[d], bool(r), r[0][0] if r else "08:00", r[0][1] if r else "17:00",
                    r[1][0] if len(r) > 1 else "", r[1][1] if len(r) > 1 else ""))
    return out


def ranges_on(hours, day, tz):
    """[(start, end)] aware datetimes for a calendar date."""
    out = []
    for a, b in (hours or {}).get(DAYS[day.weekday()]) or []:
        s = datetime.combine(day, time(*map(int, a.split(":"))), tzinfo=tz)
        e = datetime.combine(day, time(*map(int, b.split(":"))), tzinfo=tz)
        out.append((s, e))
    return out


def is_open(hours, tzname, now):
    """Always open when no hours are set."""
    if not hours:
        return True
    tz = zone(tzname)
    local = now.astimezone(tz)
    return any(s <= local < e for s, e in ranges_on(hours, local.date(), tz))


def quiet(now, tzname, start=8, end=20):
    """True between 8pm and 8am local time (no marketing texts then)."""
    h = now.astimezone(zone(tzname)).hour
    return not (start <= h < end)


def next_morning(now, tzname, hour=8):
    tz = zone(tzname)
    local = now.astimezone(tz)
    day = local.date() if local.hour < hour else local.date() + timedelta(days=1)
    return datetime.combine(day, time(hour, 5), tzinfo=tz)


def summary(hours):
    """'Mon–Fri 8:00–17:00, Sat 9:00–12:00'"""
    if not hours:
        return "Any time"
    groups = []
    for d in DAYS:
        val = (hours or {}).get(d)
        if groups and groups[-1][1] == val:
            groups[-1][0].append(d)
        else:
            groups.append(([d], val))
    out = []
    for ds, val in groups:
        if not val:
            continue
        name = ds[0].title() if len(ds) == 1 else f"{ds[0].title()}–{ds[-1].title()}"
        out.append(name + " " + ", ".join(f"{a}–{b}" for a, b in val))
    return "; ".join(out) or "Closed"
