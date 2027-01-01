#!/usr/bin/env python3
"""Reads SYB's Google Business Profile and changes nothing.

It saves what is there now (description, categories, services, hours, photos, old posts) to gbp/backup/, so there is
always an "old text" to go back to, and it says which parts of Google's API this sign-in can use.
Only things anybody can already see on Google go in the file. Left out on purpose: the business address,
account numbers and visitor numbers (this repo is public).

Uses the same one-time Google sign-in as the reviews job: repo secrets GOOGLE_CLIENT_SECRET and
GOOGLE_REFRESH_TOKEN (see scripts/run_in_actions.py).
"""
import datetime
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
import run_in_actions as base  # noqa: E402

ACCOUNTS = "https://mybusinessaccountmanagement.googleapis.com/v1/accounts"
INFO = "https://mybusinessbusinessinformation.googleapis.com/v1/"
V4 = "https://mybusiness.googleapis.com/v4/"
PERF = "https://businessprofileperformance.googleapis.com/v1/"
PLACE = "ChIJyTABhtFZwokRR1ZQGo0WF7Y"  # SYB on Google Maps


def find_location():
    """(accounts/<a>, locations/<l>) of the profile with our Maps place id."""
    for acct in base.google_api("GET", ACCOUNTS).get("accounts") or []:
        token = None
        while True:
            q = {"readMask": "name,metadata", "pageSize": 100}
            if token:
                q["pageToken"] = token
            j = base.google_api("GET", INFO + acct["name"] + "/locations", q)
            for loc in j.get("locations") or []:
                if (loc.get("metadata") or {}).get("placeId") == PLACE:
                    return acct["name"], loc["name"]
            token = j.get("nextPageToken")
            if not token:
                break
    raise RuntimeError("this Google sign-in sees no Business Profile with our place id")


def read_all(where, what, rows_key, size=100):
    """Every row of a v4 list (posts, photos)."""
    rows, token = [], None
    while True:
        q = {"pageSize": size}
        if token:
            q["pageToken"] = token
        j = base.google_api("GET", V4 + where + "/" + what, q)
        rows += j.get(rows_key) or []
        token = j.get("nextPageToken")
        if not token:
            return rows


def old_posts(where):
    return read_all(where, "localPosts", "localPosts")


def save_pictures(rows, name):
    """Small copies (up to 800 px) of the pictures, because Google's own links stop working after a while."""
    folder = os.path.join(HERE, "backup", "pictures")
    os.makedirs(folder, exist_ok=True)
    n = 0
    for i, url in enumerate(rows, 1):
        if not url:
            continue
        small = re.sub(r"=[swh][0-9][^/]*$", "", url) + "=w800"
        r = base._request("GET", small)
        if r.status_code == 200 and r.headers.get("Content-Type", "").startswith("image/"):
            ext = {"image/png": "png", "image/webp": "webp"}.get(r.headers["Content-Type"].split(";")[0], "jpg")
            with open(os.path.join(folder, "%s-%02d.%s" % (name, i, ext)), "wb") as f:
                f.write(r.content)
            n += 1
    return n


def no_ids(text):
    return re.sub(r"(accounts|locations)/\d+", r"\1/<id>", str(text))


def main():
    acct, loc = find_location()
    out, can = {"read_on": datetime.date.today().isoformat()}, {}
    mask = "title,categories,profile,serviceArea,regularHours,specialHours,moreHours,openInfo,websiteUri,phoneNumbers,serviceItems"
    try:
        out["profile"] = base.google_api("GET", INFO + loc, {"readMask": mask})
        can["read the profile"] = True
    except RuntimeError as e:
        can["read the profile"] = no_ids(e)[:200]
    try:
        out["attributes"] = base.google_api("GET", INFO + loc + "/attributes").get("attributes")
        can["read the attributes"] = True
    except RuntimeError as e:
        can["read the attributes"] = no_ids(e)[:200]
    try:
        posts = old_posts(acct + "/" + loc)
        out["posts"] = [{k: p.get(k) for k in ("createTime", "updateTime", "state", "topicType", "summary",
                                               "callToAction", "event", "offer", "searchUrl")}
                        | {"media": [{"format": m.get("mediaFormat"), "url": m.get("googleUrl")} for m in p.get("media") or []]}
                        for p in posts]
        can["read the posts"] = len(posts)
    except RuntimeError as e:
        can["read the posts"] = no_ids(e)[:200]
    try:
        photos = read_all(acct + "/" + loc, "media", "mediaItems")
        out["photos"] = [{"format": m.get("mediaFormat"), "place": (m.get("locationAssociation") or {}).get("category"),
                          "added": m.get("createTime"), "size": m.get("dimensions"), "url": m.get("googleUrl")}
                         for m in photos]
        can["read the photos"] = len(photos)
        can["saved small copies"] = {
            "photos": save_pictures([m["url"] for m in out["photos"]], "photo"),
            "post pictures": save_pictures([(p["media"] or [{}])[0].get("url") for p in out.get("posts") or []], "post")}
    except RuntimeError as e:
        can["read the photos"] = no_ids(e)[:200]
    try:
        d = datetime.date.today() - datetime.timedelta(days=10)
        j = base.google_api("GET", PERF + loc + ":fetchMultiDailyMetricsTimeSeries", {
            "dailyMetrics": "WEBSITE_CLICKS", "dailyRange.start_date.year": d.year, "dailyRange.start_date.month": d.month,
            "dailyRange.start_date.day": d.day, "dailyRange.end_date.year": d.year, "dailyRange.end_date.month": d.month,
            "dailyRange.end_date.day": d.day})
        can["read views and clicks"] = bool(j.get("multiDailyMetricTimeSeries"))   # yes or no, never the numbers
    except RuntimeError as e:
        can["read views and clicks"] = no_ids(e)[:300]
    text = no_ids(json.dumps(out, indent=1, ensure_ascii=False))
    os.makedirs(os.path.join(HERE, "backup"), exist_ok=True)
    path = os.path.join(HERE, "backup", "profile-%s.json" % out["read_on"])
    with open(path, "w", encoding="utf-8") as f:
        f.write(text + "\n")
    print(json.dumps(can, indent=1))
    print("saved", os.path.relpath(path), len(text), "characters")


if __name__ == "__main__":
    main()
