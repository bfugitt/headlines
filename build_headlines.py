#!/usr/bin/env python3
"""
Builds site/headlines.json for the Cardputer news ticker.

GitHub runs this every 20 minutes (see .github/workflows/headlines.yml) and
publishes the result on GitHub Pages, so the Cardputer only has to download
one small file. It borrows the feed-reading, story-picking and weather code
from newsticker.py, so it picks stories the same way the desktop ticker does.

You can also run it on your computer to check it:   python3 build_headlines.py
"""

import concurrent.futures
import datetime as dt
import html as htmlmod
import json
import os
import re
import sys
import types
import unicodedata

from zoneinfo import ZoneInfo

import astro
import newsticker as n

# ============================================================================
# SETTINGS
# ============================================================================

FEEDS_FILE = "feeds.txt"
MAX_STORIES = 90          # most stories sent to the Cardputer (keeps the file small)
SUMMARY_CHARS = 140       # length of each one-line summary

WEATHER_LOCATION = "San Diego, CA"   # "City, ST", "City, Country", or "lat,lon"
UNITS = "F"                          # "F" or "C"
TIDE_STATION = "auto"                # "auto" = nearest NOAA station, a station id
                                     # like "9410170" (San Diego), or "off"
WORLD_CITIES = ["New York", "London", "Rome", "Jerusalem", "Tokyo", "Sydney",
                "Mexico City", "Chicago", "Paris", "Honolulu", "Manila",
                "Rio de Janeiro", "Cairo", "Anchorage"]

# Every [Category] in feeds.txt is included. Change one from newsticker.py's
# defaults here, for example:
#   CATEGORY_CHANGES = {"music": {"days": 3, "per_feed": 3},
#                       "fuji": {"enabled": False},
#                       "retro": {"label": "RETRO", "color": "#ad1457"}}
CATEGORY_CHANGES = {}

OUT_DIR = "site"

# ============================================================================

FOLD = {"‘": "'", "’": "'", "“": '"', "”": '"', "–": "-",
        "—": " - ", "…": "...", "•": "-", "·": "-", " ": " ",
        "′": "'", "″": '"'}


def plain(text):
    """Plain ASCII, so the Cardputer's built-in fonts can draw every character."""
    if not text:
        return ""
    text = re.sub(r"(-?\d+|--)°", r"\g<1>" + UNITS, text)
    for a, b in FOLD.items():
        text = text.replace(a, b)
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    text = re.sub(r"\s{2,}", "  ", text)   # keep wide gaps as two spaces
    return re.sub(r"\s", " ", text).strip()


def category_settings(key, name):
    s = n.default_category(key, name)
    s["enabled"] = True
    s.update(CATEGORY_CHANGES.get(key, {}))
    return s


def build_news():
    feeds = n.load_txt(FEEDS_FILE)
    names = dict((f[0], f[1]) for f in feeds)
    settings = {k: category_settings(k, v) for k, v in names.items()}
    feeds = [f for f in feeds if settings[f[0]]["enabled"]]

    stories, failed = [], []
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        for feed, res in zip(feeds, pool.map(n.Ticker.safe_fetch, feeds)):
            if res is None:
                failed.append(feed[2] or feed[3])
                continue
            limit = int(settings[feed[0]]["per_feed"])
            stories.extend(res[:limit] if limit else res)

    playlist = n.build_playlist(stories, lambda k: settings[k])[:MAX_STORIES]

    cat_keys = list(dict.fromkeys(s["cat"] for s in playlist))
    cats = [{"label": plain(settings[k]["label"]), "color": settings[k]["color"]}
            for k in cat_keys]
    out = []
    for s in playlist:
        out.append({"c": cat_keys.index(s["cat"]), "t": plain(s["title"]),
                    "s": plain(s["summary"]), "src": plain(s["source"]),
                    "u": s["link"] or "", "d": int(s["date"].timestamp()) if s["date"] else 0})
    print(f"{len(out)} stories from {len(feeds) - len(failed)} of {len(feeds)} feeds")
    for name in failed:
        print(f"  could not read: {name}")
    return cats, out


def build_weather():
    n.WEATHER_LOCATION, n.UNITS, n.WORLD_CITIES = WEATHER_LOCATION, UNITS, WORLD_CITIES
    try:
        data = n.fetch_weather()
    except Exception as e:
        print(f"weather failed: {e}")
        return None

    # the same crawl items the desktop shows, minus world cities (the
    # Cardputer adds those itself so their local times stay current)
    n.WORLD_PER_ROUND = 0
    items = n.Ticker.weather_round(types.SimpleNamespace(wx_data=data, world_i=0))
    items = [{"tag": plain(tag), "color": color, "text": plain("".join(t for t, _ in parts))}
             for tag, color, parts in items]

    cur = data["local"].get("current", {})
    daily = data["local"].get("daily", {})

    def day(key, i):
        try:
            return daily[key][i]
        except (KeyError, IndexError, TypeError):
            return None

    def num(v):
        return None if v is None else round(v)

    text, _ = n.describe(cur.get("weather_code"), cur.get("is_day", 1))
    aqi = data.get("aqi")
    days = []
    for i in range(1, 6):
        if day("time", i) is None:
            continue
        days.append({"d": dt.date.fromisoformat(day("time", i)).strftime("%a"),
                     "code": day("weather_code", i),
                     "hi": num(day("temperature_2m_max", i)),
                     "lo": num(day("temperature_2m_min", i))})
    world = []
    for c in data.get("world", []):
        t, _ = n.describe(c["code"], c["is_day"])
        world.append({"name": plain(c["name"]), "temp": num(c["temp"]), "cond": t,
                      "code": c["code"], "day": c["is_day"], "off": c["offset"]})
    home = data["home"]
    try:
        tz = ZoneInfo(data["local"].get("timezone") or "UTC")
    except Exception:
        tz = dt.timezone.utc
    try:
        sky = astro.sun_moon(home["lat"], home["lon"], tz, day("sunrise", 0), day("sunset", 0))
    except Exception as e:
        print(f"sun and moon failed: {e}")
        sky = {}
    tide = None
    if TIDE_STATION != "off":
        try:
            tide = astro.tides(home["lat"], home["lon"], tz, TIDE_STATION, UNITS)
            if tide:
                tide["station"] = plain(tide["station"])
        except Exception as e:
            print(f"tides failed: {e}")

    return {
        "sky": sky, "tides": tide,
        "place": plain(data["home"]["name"]), "units": UNITS,
        "temp": num(cur.get("temperature_2m")), "feels": num(cur.get("apparent_temperature")),
        "cond": text, "code": cur.get("weather_code"), "day": cur.get("is_day", 1),
        "hi": num(day("temperature_2m_max", 0)), "lo": num(day("temperature_2m_min", 0)),
        "pop": day("precipitation_probability_max", 0),
        "aqi": num(aqi), "aqiWord": n.aqi_info(aqi)[0] if aqi is not None else "",
        "rise": n.clock_text(day("sunrise", 0)), "set": n.clock_text(day("sunset", 0)),
        "alerts": [plain(a.get("event", "")) for a in data.get("alerts", [])[:3]],
        "items": items, "days": days, "world": world,
    }


def write_page(doc):
    """A plain page at the same address, handy for checking from a browser."""
    rows = []
    for s in doc["stories"]:
        cat = doc["cats"][s["c"]]
        rows.append(f'<li><b style="color:{cat["color"]}">{htmlmod.escape(cat["label"])}</b> '
                    f'<a href="{htmlmod.escape(s["u"])}">{htmlmod.escape(s["t"])}</a> '
                    f'<i>{htmlmod.escape(s["src"])}</i></li>')
    wx = doc.get("wx")
    weather = ("<p>" + htmlmod.escape(f'{wx["place"]}: {wx["temp"]}{wx["units"]} {wx["cond"]}')
               + "</p>") if wx else "<p>No weather this time.</p>"
    updated = dt.datetime.fromtimestamp(doc["updated"], dt.timezone.utc)
    page = f"""<!doctype html><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Headlines</title>
<style>body{{font-family:system-ui,sans-serif;max-width:900px;margin:2em auto;padding:0 16px;
line-height:1.5}} li{{margin:.3em 0}} a{{color:inherit}}</style>
<h1>Headlines</h1><p>Updated {updated:%Y-%m-%d %H:%M} UTC ·
<a href="headlines.json">headlines.json</a></p>{weather}<ol>{''.join(rows)}</ol>"""
    with open(os.path.join(OUT_DIR, "index.html"), "w", encoding="utf-8") as f:
        f.write(page)


def main():
    n.SUMMARY_CHARS = SUMMARY_CHARS
    cats, stories = build_news()
    doc = {"updated": int(dt.datetime.now(dt.timezone.utc).timestamp()),
           "cats": cats, "stories": stories, "wx": build_weather()}
    os.makedirs(OUT_DIR, exist_ok=True)
    with open(os.path.join(OUT_DIR, "headlines.json"), "w", encoding="ascii") as f:
        json.dump(doc, f, separators=(",", ":"))
    write_page(doc)
    size = os.path.getsize(os.path.join(OUT_DIR, "headlines.json"))
    print(f"wrote {OUT_DIR}/headlines.json ({size // 1024} KB)")
    if not stories:
        sys.exit("No stories at all - not publishing an empty file.")


if __name__ == "__main__":
    main()
