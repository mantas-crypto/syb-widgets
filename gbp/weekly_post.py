#!/usr/bin/env python3
"""One post a week on SYB's Google profile: the next open dates of one trip, with a real trip photo.

Runs in GitHub Actions (.github/workflows/google-profile-post.yml), so it needs no computer and no Zapier.

On a day it may post:
  1. asks Google when the newest post went up. Less than six days ago: stop, nothing to do.
  2. reads the live calendar (surfyogabeer.com/calendar): dates, prices and what is still open.
  3. picks the trip with the next open date. Left out: places that were in the last few posts, trips without an
     unused photo, dates that start in less than four weeks (a post stays up for months), dates with one or two
     spots left (gone before people read it).
  4. reads who comes (ages, how many come alone, group size) from that trip's booking page.
  5. fills the dates, the price and who comes into the text Mantas approved (trips.json) and checks it.
  6. writes down the photo first (posted.json), then posts. So a photo never comes back, even if a run breaks.

If the site can't be read, a price looks wrong or a check fails, it posts nothing, says why in status.json and
tries again on the next day of the timer.

  python gbp/weekly_post.py              rehearsal: shows the next post, changes nothing
  python gbp/weekly_post.py --facts      only the trip, the dates and the price it would use, no text
  python gbp/weekly_post.py --post       posts, if "on" is true in trips.json and the last post is old enough
  python gbp/weekly_post.py --plan 12    rehearsal of the next 12 weeks with today's calendar

Files (in gbp/, or the folder given with --data):
  trips.json    the switch ("on"), the texts and the photo list for each trip
  photos/       the photos, 4:3, no camera data inside
  posted.json   what went up, with which photo
  status.json   the last result in one line, read by the SYB Ops run
"""
import argparse
import datetime
import html
import json
import os
import re
import sys
import time
from html.parser import HTMLParser

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
sys.path.insert(0, HERE)
import run_in_actions as base  # noqa: E402

SITE = "https://www.surfyogabeer.com"
PHOTO_URLS = ("https://raw.githubusercontent.com/mantas-crypto/syb-widgets/main/gbp/photos/",
              "https://cdn.jsdelivr.net/gh/mantas-crypto/syb-widgets@main/gbp/photos/")
BROWSER = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
                         "Chrome/129.0.0.0 Safari/537.36 (SYB Google profile job)",
           "Accept": "text/html,application/xhtml+xml", "Accept-Language": "en-US,en;q=0.9"}
DAYS_BETWEEN = 6        # the timer runs Tuesday to Friday, so six days brings a late week back to Tuesday
MIN_LEAD_DAYS = 28      # dates that start sooner are left out
MIN_SPOTS = 3           # fewer spots left than this: left out
MAX_DATES = 6           # dates in one post
REST = 5                # a place rests for this many posts
MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()


class Stop(Exception):
    """Nothing is posted today. The text says why, in plain words."""


# ---------- the live site ----------
class _Cards(HTMLParser):
    def __init__(self):
        super().__init__()
        self.cards = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "article" and "sc-card" in (a.get("class") or "").split():
            self.cards.append(a)


def read_page(url, must_have):
    """One page of our site as HTML. Stops if the site sends something else (an error, a human check)."""
    try:
        r = base._request("GET", url, headers=BROWSER)
    except RuntimeError as e:
        raise Stop("could not read %s: %s" % (url, str(e)[:120]))
    if r.status_code != 200 or not re.search(must_have, r.text):
        raise Stop("could not read %s: HTTP %s, %d characters, the part we need is not in it"
                   % (url, r.status_code, len(r.text)))
    return r.text


def read_calendar(text):
    """Every departure on /calendar, as a list of dicts."""
    p = _Cards()
    p.feed(text)
    rows = []
    for a in p.cards:
        try:
            start, end = (datetime.date.fromisoformat(a.get(k) or "") for k in ("data-s", "data-e"))
        except ValueError:
            continue
        left = (a.get("data-left") or "").strip()
        nights = re.match(r"\s*(\d+)\s+night", a.get("data-dur") or "")
        rows.append({
            "trip": "/" + (a.get("data-trip") or "").replace(SITE, "").strip().strip("/"),
            "name": (a.get("data-name") or "").strip(),
            "start": start, "end": end,
            "nights": int(nights.group(1)) if nights else (end - start).days,
            "price": (a.get("data-price") or "").strip(),
            "left": int(left) if left.isdigit() and int(left) > 0 else None,      # None: the site shows no number
            "open": a.get("data-st") != "out" and (a.get("data-enq") or "").lower() != "true",
            "singles": "singles only" in (a.get("data-tags") or "").lower(),
            "url": SITE + "/" + (a.get("data-url") or "").replace(SITE, "").strip().strip("/"),
        })
    if len(rows) < 8:
        raise Stop("the calendar shows only %d dates, that can't be right" % len(rows))
    return rows


def price_number(text):
    """1950 from "$1,950". Stops on anything else, for example a price shown in another currency."""
    m = re.fullmatch(r"\$(\d{1,2},\d{3}|\d{3,4})", text)
    n = int(m.group(1).replace(",", "")) if m else 0
    if not 900 <= n <= 12000:
        raise Stop("the price on the calendar reads %r, that can't be right" % text[:20])
    return n


WHO = re.compile(r"(Singles only group trip|Group trip for solo travelers)\. Median age (\d+), most guests (\d+) to (\d+), "
                 r"(\d+)% come without a plus-one, (\d+) and up\."
                 r"(?: (?:Groups of (\d+) to (\d+)|Up to (\d+)) people\.)?")


def who_comes(page):
    """The "who comes" line every booking page carries since Dec 31 2026, as the sentence for the post."""
    text = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", page)))
    m = WHO.search(text)
    if not m:
        raise Stop("the booking page has no line about who comes")
    _, median, low, high, alone, minimum, g1, g2, upto = m.groups()
    group = "Groups of %s to %s with our own leaders." % (g1, g2) if g1 else \
        "Up to %s people with our own leaders." % upto if upto else "Our own leaders are there from start to finish."
    return "Who comes: median age %s, most guests %s to %s, %s%% come without a plus-one, all %s and up. %s" \
        % (median, low, high, alone, minimum, group)


# ---------- which trip ----------
def open_dates(rows, trip, today):
    return sorted((d for d in rows if d["trip"] == trip and d["open"] and (d["start"] - today).days >= MIN_LEAD_DAYS
                   and (d["left"] is None or d["left"] >= MIN_SPOTS)), key=lambda d: d["start"])


def went_up(posted):
    """Without the ones Google never took. A post that may or may not have arrived counts as up."""
    return [p for p in posted if p.get("state") != "not sent"]


def next_photo(trip, posted):
    used = {p["photo"] for p in posted}
    return next((f for f in trip["photos"] if f not in used), None)


def pick(config, rows, posted, today):
    """(trip key, its open dates, photo). First the trips Mantas approved one by one ("first" in trips.json), in that
    order. After that the trip with the next open date, if its place was not in the last few posts."""
    trips, posted, ready = config["trips"], went_up(posted), {}
    for key, t in trips.items():
        dates, photo = open_dates(rows, key, today), next_photo(t, posted)
        if dates and photo:
            ready[key] = (dates, photo)
    done = [p["trip"] for p in posted]
    for key in config.get("first", []):
        if key not in done and key in ready:
            return (key,) + ready[key]
    if not ready:
        raise Stop("no trip has both an open date and an unused photo")
    for rest in range(REST, -1, -1):      # few trips open: let a place come back sooner
        resting = {p["place"] for p in posted[-rest:]} if rest else set()
        free = [k for k in ready if trips[k]["place_name"] not in resting]
        if free:
            best = min(free, key=lambda k: (ready[k][0][0]["start"], -sum(d["left"] or 20 for d in ready[k][0])))
            return (best,) + ready[best]
    raise Stop("no trip to post")         # not reached: with rest 0 every ready trip is free


# ---------- the text ----------
def day(d):
    return "%s %d" % (MONTHS[d.month - 1], d.day)


def date_range(d):
    end = "%d" % d["end"].day if d["end"].month == d["start"].month else day(d["end"])
    return "%s to %s%s" % (day(d["start"]), end, " (singles only)" if d["singles"] else "")


def date_line(dates):
    """"2027: Feb 18 to 23, Mar 14 to 19". The year is said once."""
    years = []
    for d in dates:
        y = d["start"].year
        if not years or years[-1][0] != y:
            years.append((y, []))
        years[-1][1].append(date_range(d))
    return ". ".join("%d: %s" % (y, ", ".join(rows)) for y, rows in years)


def compose(trip, dates, who):
    dates = dates[:MAX_DATES]
    prices = sorted({price_number(d["price"]) for d in dates})
    nights = sorted({d["nights"] for d in dates})
    stay = "%d nights" % nights[0] if len(nights) == 1 else "%d to %d nights" % (nights[0], nights[-1])
    lines = [trip["hook"], "",
             "📍 %s, %s" % (trip["place"], stay),
             "💵 From ${:,} per person".format(prices[0]) + (", " + trip["price_note"] if trip.get("price_note") else ""),
             "🗓️ " + date_line(dates), "",
             trip["what"], "", who]
    if trip.get("note"):
        lines += ["", trip["note"]]
    return "\n".join(lines)


def check_text(text):
    """Mantas's rules for these posts. Stops instead of posting something that breaks one."""
    bad = []
    if "&" in text:
        bad.append("an ampersand")
    if re.search("[\u2012-\u2015]", text):
        bad.append("a long dash")
    if re.search(r"https?://|www\.|\.com\b", text):
        bad.append("a link in the text")
    if re.search(r"\b(co-?)?hosts?\b|\bhosted\b", text, re.I):
        bad.append("the word host (they are leaders)")
    if re.search(r"\b\d[\d,]{2,}\+?\s+(guests|travell?ers|people|members)\b", text, re.I):
        bad.append("a guest total")
    if re.search(r"\(?\b\d{3}\)?[ .-]\d{3}[ .-]\d{4}\b", text):
        bad.append("a phone number")
    if "{" in text or "None" in text:
        bad.append("an empty spot in the text")
    if not 150 <= len(text) <= 1500:
        bad.append("a length of %d characters" % len(text))
    if bad:
        raise Stop("the text has " + ", ".join(bad))


def book_link(key, trip, dates):
    """One open date: its booking page. More: the trip page, which lists them all. The tags at the end show these
    visits apart in Google Analytics."""
    url = dates[0]["url"] if len(dates) == 1 else trip["link"]
    return "%s?utm_source=google&utm_medium=organic&utm_campaign=google-profile-post&utm_content=%s" \
        % (url, key.strip("/").replace("/", "-"))


# ---------- Google ----------
def newest_post_age(posts, now):
    """Days since the newest post, not counting the ones Google turned down. None when there is no post."""
    times = [datetime.datetime.fromisoformat(re.sub(r"(\.\d{1,6})\d*Z$|Z$", lambda m: (m.group(1) or "") + "+00:00", p["createTime"]))
             for p in posts if p.get("createTime") and p.get("state") != "REJECTED"]
    return (now - max(times)).total_seconds() / 86400 if times else None


def send(where, text, link, photo):
    """Puts the post up. Tries the second copy of the photo if Google can't load the first."""
    error = None
    for folder in PHOTO_URLS:
        body = {"languageCode": "en-US", "topicType": "STANDARD", "summary": text,
                "callToAction": {"actionType": "BOOK", "url": link},
                "media": [{"mediaFormat": "PHOTO", "sourceUrl": folder + photo}]}
        r = base._request("POST", "https://mybusiness.googleapis.com/v4/%s/localPosts" % where, tries=1, json=body,
                          headers={"Authorization": "Bearer " + base._google_token()})
        if r.status_code < 400:
            return r.json()
        error = "HTTP %s %s" % (r.status_code, r.text[:300])
        if "media" not in r.text.lower() and "image" not in r.text.lower() and "photo" not in r.text.lower():
            break
    raise Stop("Google did not take the post: " + re.sub(r"(accounts|locations)/\d+", r"\1/<id>", error))


# ---------- the run ----------
def load(folder, name, default):
    path = os.path.join(folder, name)
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def save(folder, name, data):
    with open(os.path.join(folder, name), "w", encoding="utf-8") as f:
        f.write(json.dumps(data, indent=1, ensure_ascii=False) + "\n")


def keep(message):
    """Commits what changed in gbp/ right away. Used before and after posting, see step 6 at the top."""
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return
    cmd = ('git add gbp/posted.json gbp/status.json && (git diff --cached --quiet || git commit -qm "%s") && '
           'for i in 1 2 3; do git pull -q --rebase && git push -q && exit 0; sleep 4; done; exit 1' % message)
    if os.system("bash -c '%s'" % cmd) != 0:
        raise Stop("could not save the list of used photos on GitHub")


def waiting_for_text(config, rows, today):
    """Open trips that are not in trips.json yet, so somebody can add a text and photos."""
    return sorted({d["name"] for d in rows if d["trip"] not in config["trips"] and open_dates(rows, d["trip"], today)})


def make_post(config, rows, posted, today, read=read_page):
    key, dates, photo = pick(config, rows, posted, today)
    trip = config["trips"][key]
    who = who_comes(read(dates[0]["url"], "Median age"))
    text = compose(trip, dates, who)
    check_text(text)
    return {"date": today.isoformat(), "trip": key, "place": trip["place_name"], "photo": photo,
            "dates": [d["start"].isoformat() for d in dates[:MAX_DATES]], "from": min(price_number(d["price"]) for d in dates[:MAX_DATES]),
            "link": book_link(key, trip, dates), "text": text}


def main():
    a = argparse.ArgumentParser()
    a.add_argument("--data", default=HERE)
    a.add_argument("--calendar", help="a saved copy of the calendar page, for tests")
    for flag in ("--post", "--facts"):
        a.add_argument(flag, action="store_true")
    a.add_argument("--plan", type=int, default=0)
    a = a.parse_args()
    today = datetime.datetime.now(datetime.timezone.utc).date()
    config, posted = load(a.data, "trips.json", None), load(a.data, "posted.json", [])
    status = {"checked": today.isoformat()}
    try:
        if a.calendar:
            with open(a.calendar, encoding="utf-8") as f:
                page = f.read()
        else:
            page = read_page(SITE + "/calendar", r'class="[^"]*sc-card')
        rows = read_calendar(page)
        if a.facts or config is None:
            free = [d for d in rows if open_dates([d], d["trip"], today)]
            print("calendar read: %d dates, %d open and at least four weeks away" % (len(rows), len(free)))
            for d in sorted(free, key=lambda d: d["start"]):
                print("  %-26s %s, %s nights, %s" % (d["trip"], date_range(d), d["nights"], d["price"]))
            who = who_comes(read_page(free[0]["url"], "Median age"))
            print(who)
            return 0
        if a.plan:
            fake = list(posted)
            for week in range(a.plan):
                day_then = today + datetime.timedelta(days=7 * week)
                key, dates, photo = pick(config, rows, fake, day_then)
                print("%s  %-24s %-18s %s" % (day_then, key, photo, date_line(dates[:MAX_DATES])))
                fake.append({"trip": key, "place": config["trips"][key]["place_name"], "photo": photo})
            return 0
        where = None
        if a.post:
            if not config.get("on"):
                raise Stop("the weekly post is switched off (\"on\" in trips.json)")
            import read_profile
            where = "/".join(read_profile.find_location())
            age = newest_post_age(read_profile.old_posts(where), datetime.datetime.now(datetime.timezone.utc))
            if age is not None and age < DAYS_BETWEEN:
                print("nothing to do: the newest post is %.1f days old" % age)
                return 0
        post = make_post(config, rows, posted, today)
        print("%s\nphoto: %s\nbutton: Book, %s\n" % (post["text"], post["photo"], post["link"]))
        if not a.post:
            print("rehearsal only, nothing was posted")
            return 0
        posted.append(dict(post, state="sending"))
        save(a.data, "posted.json", posted)
        keep("Google post: photo %s is taken" % post["photo"])
        answer = send(where, post["text"], post["link"], post["photo"])
        posted[-1]["state"] = answer.get("state") or "sent"
        for _ in range(6):
            if posted[-1]["state"] not in ("sent", "PROCESSING", "LOCAL_POST_STATE_UNSPECIFIED"):
                break
            time.sleep(20)
            base._google["seen"].clear()
            posted[-1]["state"] = base.google_api("GET", "https://mybusiness.googleapis.com/v4/" + answer["name"]).get("state") or "sent"
        posted[-1]["see"] = answer.get("searchUrl")
        status.update(result="posted", last_post=post["date"], trip=post["trip"], state=posted[-1]["state"],
                      note="Google turned the post down" if posted[-1]["state"] == "REJECTED" else "")
        print("posted, Google says:", posted[-1]["state"])
    except (Stop, RuntimeError) as e:
        status.update(result="nothing posted", note=re.sub(r"(accounts|locations)/\d+", r"\1/<id>", str(e))[:300])
        print("nothing posted:", status["note"])
        if posted and posted[-1].get("state") == "sending":
            # Stop: Google said no, the photo is free again. A broken line: it may have arrived, so the photo is gone.
            posted[-1]["state"] = "not sent" if isinstance(e, Stop) else "unknown"
    if a.post and config.get("on"):
        used = {p["photo"] for p in went_up(posted)}
        status["photos_left"] = {k: len([f for f in t["photos"] if f not in used]) for k, t in config["trips"].items()}
        if "rows" in locals():
            status["open_trips_without_a_text"] = waiting_for_text(config, rows, today)
        save(a.data, "posted.json", posted)
        save(a.data, "status.json", status)
        keep("Google post: " + status["result"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
