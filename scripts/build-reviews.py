#!/usr/bin/env python3
"""
Build small per-trip review files from data/google-reviews.json.

  python3 scripts/build-reviews.py

Writes dist/reviews/<trip>.json and dist/reviews/all.json.
Review photos saved in the repo are stored as paths relative to dist/reviews/ (photos/<id>.jpg).
Each file: {"meta": {...}, "reviews": [...]} with 5-star, text-bearing reviews only,
newest first, capped so a trip page never downloads more than it shows.
Trip keyword lists mirror the filters the Elfsight widgets used (e.g. Morocco = "morocco", "sybmorocco").
"""
import json, os, sys, datetime

CAP = 40  # max reviews per trip file

# Reviews written by people who are now on the SYB team stay on the site, but never lead a list.
# Mantas, Dec 4 2026: "Move Eli's review down a little bit." Then: "Sara Balaban is on the team,
# so move her down as well." Same rule for everyone on the team (surfyogabeer.com/squad).
# Each one is placed at position TEAM_SLOT (1 = first card) or lower in every file.
# Every file is written in the order the widget shows (photos first, then newest, team reviews
# lower) and says so with meta.order = "file". Widget builds from Dec 4 2026 keep that order;
# the older build (f1c60df9) re-sorts by photos and date and only keeps it between same-day reviews.
# Names as they appear on Google, lowercase.
TEAM_REVIEWERS = {
    "elijah elmore", "sara balaban", "sarah catenac", "kaia hollerback", "steph currie",
    "mantas zvinas", "bradford rahmlow", "santiago aranguren", "danielle kaplan", "mike shriner",
    "carri bresnahan", "christian labertew", "savanna cyr", "lizzie allcock", "lauren smith",
    "meag donnelly", "jill mercer", "adam frater", "adam turner", "cezary wojcik", "erin macleod",
    "darryl corley", "nikki rosado", "courtney cochran", "jenny eisenberg", "brianna funk",
    "jess bieda", "sam knollmeyer", "brycen metzger", "sarah mangelson",
}
TEAM_SLOT = 5

TRIPS = {
    "morocco":     ["morocco", "sybmorocco", "sahara", "marrakech"],
    "croatia":     ["croatia", "sybcroatia", "hvar", "split", "dubrovnik", "lopud"],
    "bali":        ["bali", "sybali", "ubud", "canggu"],
    "egypt":       ["egypt", "sybegypt", "cairo", "nile", "pyramid"],
    "nicaragua":   ["nicaragua", "sybnicaragua", "nica", "maderas", "san juan del sur"],
    "nye":         ["nye", "new year"],
    "philippines": ["philippines", "palawan", "el nido", "coron", "sybpalawan"],
    "iceland":     ["iceland", "sybiceland", "reykjavik", "fire and ice", "fire & ice"],
    "kenya":       ["kenya", "sybkenya", "safari", "masai", "nairobi"],
    "amalfi":      ["amalfi", "sybamalfi", "positano", "capri", "sorrento"],
    "dolomites":   ["dolomites", "sybdolomites", "yolo-mites", "cortina"],
    "turkey":      ["turkey", "sybturkey", "cappadocia", "istanbul", "fethiye"],
    "japan":       ["japan", "sybjapan", "tokyo", "kyoto"],
    "belize":      ["belize", "sybelize"],
    "chamonix":    ["chamonix", "sybchamonix"],
    "greece":      ["greece", "sybgreece", "athens", "hydra", "saronic"],
    "ibiza":       ["ibiza", "sybibiza", "eivissa"],
    "riviera":     ["riviera", "cote d'azur", "côte d'azur", "nice", "cannes", "south of france"],
    "ireland":     ["ireland", "sybireland", "galway", "killarney", "dingle", "carrauntoohil", "cliffs of moher", "lahinch"],
}


def keep(r):
    return r.get("rating") == 5 and len((r.get("text") or "").strip()) >= 40


def team_down(items):
    """Move team reviews that would sit above TEAM_SLOT down to TEAM_SLOT; everyone else keeps their order."""
    late = [r for r in items[:TEAM_SLOT - 1] if (r.get("name") or "").strip().lower() in TEAM_REVIEWERS]
    if not late:
        return items
    rest = [r for r in items if not any(r is t for t in late)]
    i = min(TEAM_SLOT - 1, len(rest))
    return rest[:i] + late + rest[i:]


def slim(r):
    return {
        "name": r["name"],
        "avatar": r.get("avatar", ""),
        "rating": r["rating"],
        "date": r["date"],
        "text": r["text"].strip(),
        "images": [i for i in (r.get("images") or []) if i][:2],
    }


def build(reviews, updated=None):
    """Return {file name: JSON text} for dist/reviews/. Pure function, used by scripts/refresh.py too."""
    # The number on the site has to match the one people see on Google, so only reviews read from Google itself
    # count (they carry a Google id). Reviews saved in the Elfsight era that Google does not list stay in the data
    # but do not count. Dec 21 2026: all 349 saved reviews gave 4.9 while Google showed 5.0; the 331 from Google give 5.0.
    counted = [r for r in reviews if r.get("gid")] or reviews
    total = len(counted)
    rating = round(sum(r["rating"] for r in counted) / total, 1)
    meta = {"total": total, "rating": f"{rating:.1f}", "updated": updated or datetime.date.today().isoformat(),
            "order": "file"}
    good = sorted([r for r in reviews if keep(r)], key=lambda r: r["date"], reverse=True)
    out = {}

    def pack(items):
        return json.dumps({"meta": meta, "reviews": [slim(r) for r in items]}, ensure_ascii=False, separators=(",", ":"))

    def shown(items):
        """The order the widget shows: reviews with photos first, newest first in each group, team reviews lower."""
        photo = [r for r in items if any(i for i in (r.get("images") or []))]
        return team_down(photo + [r for r in items if not any(i for i in (r.get("images") or []))])

    # homepage / generic: newest with photos first
    out["all.json"] = pack(shown(good)[:CAP])

    for trip, kws in TRIPS.items():
        hits = [r for r in good if any(k in r["text"].lower() for k in kws)]
        # " nice" as a word only, so "nice people" doesn't count as the city of Nice
        if trip == "riviera":
            hits = [r for r in hits if any(k in r["text"].lower() for k in kws if k != "nice")
                    or " in nice" in r["text"].lower()]
        # same 40 newest as before, shown photos first
        out[trip + ".json"] = pack(shown(hits[:CAP]))
    return out


def main():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    reviews = json.load(open(os.path.join(root, "data", "google-reviews.json"), encoding="utf-8"))
    out_dir = os.path.join(root, "dist", "reviews")
    os.makedirs(out_dir, exist_ok=True)
    for name, text in build(reviews).items():
        with open(os.path.join(out_dir, name), "w", encoding="utf-8") as f:
            f.write(text)
        print(f"{name:<18} {len(json.loads(text)['reviews']):>3} reviews  {len(text.encode())/1024:6.1f} KB")
    print(f"\nsource: {len(reviews)} reviews")


if __name__ == "__main__":
    sys.exit(main())
