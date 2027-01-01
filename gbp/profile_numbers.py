#!/usr/bin/env python3
"""Reads how many people see SYB's Google profile and click through to our site. It changes nothing on Google.

This repo and the logs of its jobs are public, and these numbers are not. So the job never prints them: it seals
them with a key that was made a minute earlier by whoever asked, and only that person can open the result.

How to ask (GitHub: .github/workflows/google-profile-numbers.yml, needs pynacl on your side):
  python gbp/profile_numbers.py --make-key my.key                 writes my.key, prints the public half
  gh workflow run google-profile-numbers.yml -f key=<public half> -f from=2026-12-01 -f to=2027-01-04
  gh run view <run> --log | python gbp/profile_numbers.py --open my.key
Delete my.key afterwards. Never put it in this repo.

What comes back: views per day (Search and Maps, phone and computer), clicks to our site, chats, calls, bookings,
the words people searched (per month), and the state of the newest posts. Google is about four days behind.

It needs "Business Profile Performance API" switched on in Google Cloud project syb-website-widgets, and the same
two secrets as the reviews job.
"""
import argparse
import base64
import datetime
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
METRICS = ["BUSINESS_IMPRESSIONS_MOBILE_SEARCH", "BUSINESS_IMPRESSIONS_DESKTOP_SEARCH",
           "BUSINESS_IMPRESSIONS_MOBILE_MAPS", "BUSINESS_IMPRESSIONS_DESKTOP_MAPS", "WEBSITE_CLICKS",
           "BUSINESS_CONVERSATIONS", "CALL_CLICKS", "BUSINESS_BOOKINGS", "BUSINESS_DIRECTION_REQUESTS"]


def make_key(path):
    from nacl.public import PrivateKey
    key = PrivateKey.generate()
    with open(path, "w") as f:
        f.write(base64.b64encode(bytes(key)).decode())
    os.chmod(path, 0o600)
    print(base64.b64encode(bytes(key.public_key)).decode())


def seal(text, public):
    from nacl.public import PublicKey, SealedBox
    return base64.b64encode(SealedBox(PublicKey(base64.b64decode(public))).encrypt(text.encode())).decode()


def open_sealed(path, log):
    from nacl.public import PrivateKey, SealedBox
    with open(path) as f:
        key = PrivateKey(base64.b64decode(f.read()))
    found = re.findall(r"SEALED ([A-Za-z0-9+/=]{80,})", log)
    if not found:
        raise SystemExit("no sealed numbers in this log")
    print(SealedBox(key).decrypt(base64.b64decode(found[-1])).decode())


def read(first, last):
    import read_profile
    base = read_profile.base
    account, place = read_profile.find_location()
    q = [("dailyMetrics", m) for m in METRICS]
    for name, d in (("start_date", first), ("end_date", last)):
        q += [("dailyRange.%s.%s" % (name, part), getattr(d, part)) for part in ("year", "month", "day")]
    answer = base.google_api("GET", read_profile.PERF + place + ":fetchMultiDailyMetricsTimeSeries", q)
    days = {}
    for group in answer.get("multiDailyMetricTimeSeries") or []:
        for series in group.get("dailyMetricTimeSeries") or []:
            for row in (series.get("timeSeries") or {}).get("datedValues") or []:
                d = row["date"]
                days.setdefault("%04d-%02d-%02d" % (d["year"], d["month"], d["day"]), {})[series["dailyMetric"]] = \
                    int(row.get("value") or 0)
    words = {}
    month = first.replace(day=1)
    while month <= last:
        q = [("monthlyRange.%s_month.%s" % (e, part), getattr(month, part)) for e in ("start", "end")
             for part in ("year", "month")] + [("pageSize", 100)]
        try:
            j = base.google_api("GET", read_profile.PERF + place + "/searchkeywords/impressions/monthly", q)
            words[month.strftime("%Y-%m")] = {w["searchKeyword"]: (w.get("insightsValue") or {})
                                              for w in j.get("searchKeywordsCounts") or []}
        except RuntimeError as e:
            words[month.strftime("%Y-%m")] = "not read: " + read_profile.no_ids(e)[:150]
        month = (month + datetime.timedelta(days=32)).replace(day=1)
    posts = [{k: p.get(k) for k in ("createTime", "state", "summary")} for p in
             read_profile.old_posts(account + "/" + place)[:10]]
    return {"read": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="minutes"),
            "days": days, "words": words, "posts": posts}


def main():
    a = argparse.ArgumentParser()
    a.add_argument("--make-key")
    a.add_argument("--open")
    a = a.parse_args()
    if a.make_key:
        return make_key(a.make_key)
    if a.open:
        return open_sealed(a.open, sys.stdin.read())
    sys.path.insert(0, HERE)
    public = (os.environ.get("KEY") or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9+/]{43}=", public):
        raise SystemExit("the key is missing or not complete, so nothing was read")
    first, last = (datetime.date.fromisoformat(os.environ[n].strip()) for n in ("FROM", "TO"))
    try:
        out = read(first, last)
    except RuntimeError as e:
        raise SystemExit(re.sub(r"(accounts|locations)/\d+", r"\1/<id>", str(e))[:500])
    print("read %d days" % len(out["days"]))
    print("SEALED", seal(json.dumps(out, ensure_ascii=False), public))


if __name__ == "__main__":
    main()
