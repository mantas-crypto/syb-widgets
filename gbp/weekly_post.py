#!/usr/bin/env python3
"""One post a week on SYB's Google profile: the next open dates of one trip, with a real trip photo.

Runs in GitHub Actions (.github/workflows/google-profile-post.yml). No computer and no Zapier.

Where the dates come from: our site's security check turns GitHub's machines away ("are you human?"), and this job
does not go around that. Once a week the SYB Ops run opens surfyogabeer.com/calendar in a browser like any visitor,
copies the dates and starts this job with them (the "calendar" box of the workflow). What the copy looks like:

    Read 2027-01-05
    Who comes: median age 35, most guests 26 to 44, 95% come without a plus-one, 21 and up.
    2027-02-18 | 2027-02-23 | Surf Yoga Beer | $1,950 | 10 spots left
    2027-03-24 | 2027-03-29 | Surf Yoga Beer | $1,950 | singles only
    2027-03-13 | 2027-03-18 | Northern Delights | $3,650 | Join Waitlist

What the job does with it:
  1. asks Google when the newest post went up. Less than six days ago: stop, nothing to do.
  2. picks the trip with the next open date. Left out: places that were in the last few posts, trips without an
     unused photo, dates that start in less than four weeks (a post stays up for months), dates with one or two
     spots left (gone before people read it).
  3. checks every date and price against Easol's own product list, so a typing mistake can't go live.
  4. fills the dates, the price and who comes into the text Mantas approved (trips.json) and checks it.
  5. writes down the photo first (posted.json), then posts. So a photo never comes back, even if a run breaks.
When something is off it posts nothing and says why in status.json. The SYB Ops run reads that.

  python gbp/weekly_post.py --calendar FILE             rehearsal: shows the next post, changes nothing
  python gbp/weekly_post.py --calendar FILE --post      posts, if "on" is true in trips.json
  python gbp/weekly_post.py --calendar FILE --plan 12   the next 12 weeks with today's calendar
  python gbp/weekly_post.py --check-list                only reads Easol's product list and counts it
In GitHub the calendar comes in the environment variable CALENDAR instead of a file.

Files (in gbp/, or the folder given with --data):
  trips.json    the switch ("on"), the texts and the photo list for each trip
  photos/       the photos, 4:3, no camera data inside
  posted.json   what went up, with which photo
  status.json   the last result in one line
"""
import argparse
import csv
import datetime
import io
import json
import os
import re
import sys
import time
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
sys.path.insert(0, HERE)
import run_in_actions as base  # noqa: E402

SITE = "https://www.surfyogabeer.com"
# The product list Easol makes for shopping ads, and our own Google Sheet that holds the same list (for the Meta ads).
EASOL_LISTS = ("https://surfyogabeer.myeasol.com/ads/facebook.csv",
               "https://docs.google.com/spreadsheets/d/1cCrb9B_bCLhKjPvLoVZ0ELC2i1-3kAdTPwo3ZTmQmVA"
               "/gviz/tq?tqx=out:csv&sheet=raw")
PHOTO_URLS = ("https://raw.githubusercontent.com/mantas-crypto/syb-widgets/main/gbp/photos/",
              "https://cdn.jsdelivr.net/gh/mantas-crypto/syb-widgets@main/gbp/photos/")
V4 = "https://mybusiness.googleapis.com/v4/"
DAYS_BETWEEN = 6        # the newest post has to be this old
MIN_LEAD_DAYS = 28      # dates that start sooner are left out
MIN_SPOTS = 3           # fewer spots left than this: left out
MAX_DATES = 6           # dates in one post
REST = 5                # a place rests for this many posts
MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
NOT_OPEN = ("waitlist", "sold out", "launching", "opening soon", "coming soon")


class Stop(Exception):
    """Nothing is posted today. The text says why, in plain words."""


# ---------- the calendar that came in ----------
WHO = re.compile(r"who comes:\s*median age (\d+), most guests (\d+) to (\d+), (\d+)% come without a plus-one, "
                 r"(\d+) and up", re.I)


def name_key(text):
    return re.sub(r"[^a-z0-9]+", " ", text.lower().replace("&", " and ")).strip()


def price_number(text):
    """1950 from "$1,950". Stops on anything else, for example a price shown in another currency."""
    m = re.fullmatch(r"\$(\d{1,2},\d{3}|\d{3,5})", text.strip())
    n = int(m.group(1).replace(",", "")) if m else 0
    if not 900 <= n <= 12000:
        raise Stop("a price on the calendar copy reads %r, that can't be right" % text[:20])
    return n


def read_calendar(text, today):
    """(who comes as numbers, list of open dates). Stops on a copy that is not from today or has an odd line."""
    read_on = re.search(r"^\s*read (\d{4}-\d{2}-\d{2})\s*$", text, re.I | re.M)
    if not read_on or read_on.group(1) != today.isoformat():
        raise Stop("the calendar copy is not from today")
    who = WHO.search(text)
    if not who:
        raise Stop("the line about who comes is missing from the calendar copy")
    seen, rows = 0, []
    for line in text.splitlines():
        if line.count("|") < 3:
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")] + ["", ""]
        try:
            start, end = (datetime.date.fromisoformat(c) for c in cells[:2])
        except ValueError:
            raise Stop("a line of the calendar copy has no clear dates: %s" % line.strip()[:80])
        if not 1 <= (end - start).days <= 21:
            raise Stop("a trip on the calendar copy lasts %d nights, that can't be right" % (end - start).days)
        seen += 1
        label = cells[4].lower()
        if any(word in label for word in NOT_OPEN):
            continue
        left = re.search(r"(\d+) spots? left", label)
        rows.append({"name": cells[2], "start": start, "end": end, "price": price_number(cells[3]),
                     "left": int(left.group(1)) if left else None, "singles": "singles only" in label})
    if seen < 8:
        raise Stop("the calendar copy has only %d dates in it, so something is missing" % seen)
    return who.groups(), rows


def rooms(text):
    """{(start date, price): booking page} of every room in Easol's list. Rows without a group are add-ons."""
    out = {}
    for row in csv.DictReader(io.StringIO(text)):
        m = re.search(r"/products/[^?#]*?/(\d{4}-\d{2}-\d{2})", row.get("link") or "")
        p = re.match(r"(\d+)(?:\.\d+)? USD", row.get("price") or "")
        if m and p and (row.get("item_group_id") or "").strip():
            out[(m.group(1), int(p.group(1)))] = SITE + m.group(0)
    return out


def easol_list():
    error = ""
    for url in EASOL_LISTS:
        try:
            r = base._request("GET", url, tries=2, headers={"User-Agent": "SYB Google profile job (GitHub Actions)"})
            found = rooms(r.content.decode("utf-8", "replace")) if r.status_code == 200 else {}
            if len(found) >= 20:
                print("Easol's product list: %d dates and prices, from %s" % (len(found), url.split("/")[2]))
                return found
            error += " %s: HTTP %s, %d rooms." % (url.split("/")[2], r.status_code, len(found))
        except RuntimeError as e:
            error += " %s: %s." % (url.split("/")[2], str(e)[:100])
    raise Stop("could not read Easol's product list." + error)


def check_prices(dates, listed):
    """Every date with its price has to be in Easol's list. Returns the booking page of the first date."""
    for d in dates:
        if (d["start"].isoformat(), d["price"]) not in listed:
            raise Stop("%s, %s from $%s is not in Easol's product list, so one of the two is wrong"
                       % (d["name"], date_range(d), format(d["price"], ",")))
    return listed[(dates[0]["start"].isoformat(), dates[0]["price"])]


# ---------- which trip ----------
def open_dates(rows, trip, today):
    want = name_key(trip["calendar_name"])
    return sorted((d for d in rows if name_key(d["name"]) == want and (d["start"] - today).days >= MIN_LEAD_DAYS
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
        dates, photo = open_dates(rows, t, today), next_photo(t, posted)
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


def who_line(who, group):
    median, low, high, alone, minimum = who
    return "Who comes: median age %s, most guests %s to %s, %s%% come without a plus-one, all %s and up. %s" \
        % (median, low, high, alone, minimum, group)


def compose(trip, dates, who):
    nights = sorted({(d["end"] - d["start"]).days for d in dates})
    stay = "%d nights" % nights[0] if len(nights) == 1 else "%d to %d nights" % (nights[0], nights[-1])
    price = "💵 From ${:,} per person".format(min(d["price"] for d in dates))
    lines = [trip["hook"], "", "📍 %s, %s" % (trip["place"], stay),
             price + (", " + trip["price_note"] if trip.get("price_note") else ""),
             "🗓️ " + date_line(dates), "", trip["what"], "", who_line(who, trip["group"])]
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


def book_link(key, trip, dates, booking_page):
    """One open date: its booking page. More: the trip page, which lists them all. The tags at the end show these
    visits apart in Google Analytics."""
    return "%s?utm_source=google&utm_medium=organic&utm_campaign=google-profile-post&utm_content=%s" \
        % (booking_page if len(dates) == 1 else trip["link"], key)


def make_post(config, who, rows, posted, today, listed):
    key, dates, photo = pick(config, rows, posted, today)
    trip, dates = config["trips"][key], dates[:MAX_DATES]
    booking_page = check_prices(dates, listed)
    text = compose(trip, dates, who)
    check_text(text)
    return {"date": today.isoformat(), "trip": key, "place": trip["place_name"], "photo": photo,
            "dates": [d["start"].isoformat() for d in dates], "from": min(d["price"] for d in dates),
            "link": book_link(key, trip, dates, booking_page), "text": text}


# ---------- Google ----------
def newest_post_age(posts, now):
    """Days since the newest post, not counting the ones Google turned down. None when there is no post."""
    times = []
    for p in posts:
        m = re.match(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})", p.get("createTime") or "")
        if m and p.get("state") != "REJECTED":
            times.append(datetime.datetime.fromisoformat(m.group(1) + "+00:00"))
    return (now - max(times)).total_seconds() / 86400 if times else None


def no_ids(text):
    return re.sub(r"(accounts|locations)/\d+", r"\1/<id>", str(text))


def send(where, post):
    """Puts the post up. Tries the second copy of the photo if Google can't load the first."""
    error = None
    for folder in PHOTO_URLS:
        body = {"languageCode": "en-US", "topicType": "STANDARD", "summary": post["text"],
                "callToAction": {"actionType": "BOOK", "url": post["link"]},
                "media": [{"mediaFormat": "PHOTO", "sourceUrl": folder + post["photo"]}]}
        r = base._request("POST", V4 + where + "/localPosts", tries=1, json=body,
                          headers={"Authorization": "Bearer " + base._google_token()})
        if r.status_code < 400:
            return r.json()
        error = "HTTP %s %s" % (r.status_code, no_ids(r.text)[:300])
        if not re.search("media|image|photo|sourceUrl", r.text, re.I):
            break
    raise Stop("Google did not take the post: " + error)


def state_of(answer):
    """LIVE, REJECTED, or PROCESSING when Google is still looking at it after two minutes."""
    state = answer.get("state") or "PROCESSING"
    for _ in range(6):
        if state in ("LIVE", "REJECTED"):
            break
        time.sleep(20)
        base._google["seen"].clear()
        state = base.google_api("GET", V4 + answer["name"]).get("state") or state
    return state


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
    """Commits posted.json and status.json right away: before posting and after."""
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return
    cmd = ('for f in posted status; do [ -f gbp/$f.json ] && git add gbp/$f.json; done; '
           'git diff --cached --quiet || git commit -qm "%s"; '
           'for i in 1 2 3; do git pull -q --rebase && git push -q && exit 0; sleep 4; done; exit 1' % message)
    if os.system("bash -c '%s'" % cmd) != 0:
        raise Stop("could not save the list of used photos on GitHub")


def without_text(config, rows, today):
    """Open trips that are not in trips.json yet, so somebody can add a text and photos."""
    known = {name_key(t["calendar_name"]) for t in config["trips"].values()}
    return sorted({d["name"] for d in rows if name_key(d["name"]) not in known
                   and (d["start"] - today).days >= MIN_LEAD_DAYS})


def arguments():
    a = argparse.ArgumentParser()
    a.add_argument("--data", default=HERE)
    a.add_argument("--calendar", help="a file with the calendar copy (in GitHub: the variable CALENDAR)")
    a.add_argument("--list", help="a saved copy of Easol's product list, for tests")
    a.add_argument("--today", help="pretend it is this day, for tests")
    a.add_argument("--post", action="store_true")
    a.add_argument("--check-list", action="store_true")
    a.add_argument("--plan", type=int, default=0)
    return a.parse_args()


def main():
    a = arguments()
    if a.check_list:
        easol_list()
        return 0
    today = datetime.date.fromisoformat(a.today) if a.today else datetime.datetime.now(ZoneInfo("America/New_York")).date()
    config, posted = load(a.data, "trips.json", {}), load(a.data, "posted.json", [])
    status, rows, sending = dict(load(a.data, "status.json", {}), checked=today.isoformat()), None, False
    try:
        if not config:
            raise Stop("there is no trips.json yet")
        if a.post:
            if not config.get("on"):
                raise Stop("the weekly post is switched off (\"on\" in trips.json)")
            import read_profile
            where = "/".join(read_profile.find_location())
            age = newest_post_age(read_profile.old_posts(where), datetime.datetime.now(datetime.timezone.utc))
            if age is not None and age < DAYS_BETWEEN:
                print("nothing to do: the newest post is %.1f days old" % age)
                return 0
        if a.calendar:
            with open(a.calendar, encoding="utf-8") as f:
                copy = f.read()
        else:
            copy = os.environ.get("CALENDAR", "")
        who, rows = read_calendar(copy, today)
        if a.plan:
            fake = list(posted)
            for week in range(a.plan):
                then = today + datetime.timedelta(days=7 * week)
                key, dates, photo = pick(config, rows, fake, then)
                print("%s  %-11s %-18s %s" % (then, key, photo, date_line(dates[:MAX_DATES])))
                fake.append({"trip": key, "place": config["trips"][key]["place_name"], "photo": photo})
            return 0
        if a.list:
            with open(a.list, encoding="utf-8") as f:
                listed = rooms(f.read())
        else:
            listed = easol_list()
        post = make_post(config, who, rows, posted, today, listed)
        print("\n%s\n\nphoto: %s\nbutton: Book, %s\n" % (post["text"], post["photo"], post["link"]))
        if not a.post:
            print("rehearsal only, nothing was posted")
            return 0
        posted.append(dict(post, state="sending"))
        save(a.data, "posted.json", posted)
        keep("Google post: photo %s is taken" % post["photo"])
        sending = True
        answer = send(where, post)
        posted[-1].update(state="PROCESSING", see=answer.get("searchUrl"))
        sending = False
        posted[-1]["state"] = state_of(answer)
        status.update(result="posted", last_post=post["date"], trip=post["trip"], state=posted[-1]["state"],
                      note="Google turned the post down" if posted[-1]["state"] == "REJECTED" else "")
        print("posted, Google says:", posted[-1]["state"])
    except (Stop, RuntimeError) as e:
        if posted and posted[-1].get("state") == "PROCESSING":      # it is up, only the last look failed
            status.update(result="posted", last_post=posted[-1]["date"], trip=posted[-1]["trip"], state="PROCESSING", note="")
        else:
            status.update(result="nothing posted", note=no_ids(e)[:300])
        print(status["result"] + ":", no_ids(e)[:300])
        if posted and posted[-1].get("state") == "sending":
            # Google said no, or it was never sent: the photo is free again. A broken line in the middle of sending:
            # it may have arrived, so the photo counts as used.
            posted[-1]["state"] = "unknown" if sending and not isinstance(e, Stop) else "not sent"
    if a.post and config.get("on"):
        used = {p["photo"] for p in went_up(posted)}
        status["photos_left"] = {k: len([f for f in t["photos"] if f not in used]) for k, t in config["trips"].items()}
        if rows is not None:
            status["open_trips_without_a_text"] = without_text(config, rows, today)
        save(a.data, "posted.json", posted)
        save(a.data, "status.json", status)
        keep("Google post: " + status["result"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
