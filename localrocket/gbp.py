"""Google Business Profile over HTTPS, with the agency's Google sign-in (needs the business.manage permission and
Google's Business Profile API access approval for the Google Cloud project)."""
from datetime import date, timedelta

from core import google

ACCOUNTS = "https://mybusinessaccountmanagement.googleapis.com/v1/accounts"
INFO = "https://mybusinessbusinessinformation.googleapis.com/v1"
PERF = "https://businessprofileperformance.googleapis.com/v1"
V4 = "https://mybusiness.googleapis.com/v4"
SCOPE = "https://www.googleapis.com/auth/business.manage"
METRICS = {"BUSINESS_IMPRESSIONS_DESKTOP_MAPS": "views", "BUSINESS_IMPRESSIONS_MOBILE_MAPS": "views",
           "BUSINESS_IMPRESSIONS_DESKTOP_SEARCH": "views", "BUSINESS_IMPRESSIONS_MOBILE_SEARCH": "views",
           "CALL_CLICKS": "calls", "BUSINESS_DIRECTION_REQUESTS": "directions", "WEBSITE_CLICKS": "website",
           "BUSINESS_CONVERSATIONS": "messages"}


def locations(account):
    """[(account_name, location_name, title, address)] for every profile this sign-in manages."""
    out = []
    for acct in google._call(account, "GET", ACCOUNTS).get("accounts", []):
        token = ""
        while True:
            d = google._call(account, "GET", f"{INFO}/{acct['name']}/locations",
                             params={"readMask": "name,title,storefrontAddress,metadata", "pageSize": 100, "pageToken": token})
            for loc in d.get("locations", []):
                addr = loc.get("storefrontAddress") or {}
                line = ", ".join(x for x in [" ".join(addr.get("addressLines", [])), addr.get("locality", "")] if x)
                out.append((acct["name"], loc["name"], loc.get("title", ""), line, (loc.get("metadata") or {}).get("newReviewUri", "")))
            token = d.get("nextPageToken", "")
            if not token:
                break
    return out


def daily(account, location_name, start, end):
    """{date: {"views": n, "calls": n, ...}} between two dates."""
    params = [("dailyMetrics", m) for m in METRICS]
    params += [("dailyRange.start_date.year", start.year), ("dailyRange.start_date.month", start.month), ("dailyRange.start_date.day", start.day),
               ("dailyRange.end_date.year", end.year), ("dailyRange.end_date.month", end.month), ("dailyRange.end_date.day", end.day)]
    d = google._call(account, "GET", f"{PERF}/{location_name}:fetchMultiDailyMetricsTimeSeries", params=params)
    out = {}
    for multi in d.get("multiDailyMetricTimeSeries", []):
        for series in multi.get("dailyMetricTimeSeries", []):
            field = METRICS.get(series.get("dailyMetric"))
            for dv in (series.get("timeSeries") or {}).get("datedValues", []):
                dt = dv.get("date") or {}
                try:
                    day = date(dt["year"], dt["month"], dt["day"])
                except (KeyError, ValueError):
                    continue
                if field:
                    row = out.setdefault(day, {})
                    row[field] = row.get(field, 0) + int(dv.get("value") or 0)
    return out


def reviews(account, account_name, location_name, pages=5):
    """(reviews, average, total). Newest first."""
    url = f"{V4}/{account_name}/{location_name}/reviews"
    items, token, avg, total = [], "", None, None
    for _ in range(pages):
        d = google._call(account, "GET", url, params={"pageSize": 50, "pageToken": token})
        items += d.get("reviews", [])
        avg, total = d.get("averageRating", avg), d.get("totalReviewCount", total)
        token = d.get("nextPageToken", "")
        if not token:
            break
    return items, avg, total


def reply(account, account_name, location_name, review_id, text):
    return google._call(account, "PUT", f"{V4}/{account_name}/{location_name}/reviews/{review_id}/reply", json={"comment": text[:4000]})


DETAIL_MASK = "name,title,storefrontAddress,phoneNumbers,websiteUri,regularHours,categories,profile"


def location_details(account, location_name):
    """The profile's own name, address, phone, website and hours."""
    return google._call(account, "GET", f"{INFO}/{location_name}", params={"readMask": DETAIL_MASK})


def update_location(account, location_name, fields):
    """Change the profile. `fields` uses the API's own shape; only the keys given are changed (updateMask)."""
    mask = ",".join(fields)
    return google._call(account, "PATCH", f"{INFO}/{location_name}", params={"updateMask": mask}, json=fields)
