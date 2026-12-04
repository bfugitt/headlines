#!/usr/bin/env python3
"""
News Ticker - a CNN / Weather Channel style headline crawl for the Linux desktop.

Reads your feeds from feeds.txt (or feeds.opml exported from your phone's
RSS reader), pulls the recent stories, and scrolls them along the screen.
The feeds file is re-read at every refresh, so edits show up without a restart.

  - To turn a phone OPML export into a clean feeds.txt:
        python3 newsticker.py --convert

  - Hover over the crawl to pause it.
  - Click a headline to open the story in your browser.
  - Right-click for the menu: Settings window, categories on/off, speed,
    hide, refresh, quit. Settings saved there override the defaults below
    (they live in ~/.config/newsticker/settings.json).
  - Run  `python3 newsticker.py --toggle`  (or a keyboard shortcut that runs it)
    to hide/show the ticker instantly, e.g. before presenting to the class.

Needs only Python 3 and Tk:   sudo apt install python3-tk
"""

import concurrent.futures
import datetime as dt
import email.utils
import fcntl
import html
import json
import os
import random
import re
import signal
import sys
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
import xml.etree.ElementTree as ET
try:
    import tkinter as tk
    from tkinter import colorchooser, messagebox, ttk
    from tkinter import font as tkfont
except ImportError:  # fine for build_headlines.py, which only borrows the feed code
    tk = None

# ============================================================================
# DEFAULT SETTINGS - change anything in this section.
# Most of these can also be changed from right-click > Settings, which
# saves your choices on top of these defaults.
# ============================================================================

FEEDS_FILE       = "feeds.txt"    # your feed list, next to this script...
OPML_FILE        = "feeds.opml"   # ...or, if there's no feeds.txt, this
POSITION         = "bottom"       # "bottom" or "top"
BAR_HEIGHT       = 40             # pixels
FONT_FAMILY      = "Ubuntu"       # any installed font; "DejaVu Sans" also works
FONT_SIZE        = 13
SPEED            = 90             # pixels per second
REFRESH_MINUTES  = 15             # how often to re-check the feeds
MAX_AGE_DAYS     = 5              # default: stories from the past N days (1.5 = 36 hours)
MAX_PER_FEED     = 5              # default: newest N stories per feed (0 = no limit)
SUMMARY_CHARS    = 150            # how much of the summary to show (0 = headlines only)
JUST_IN_MINUTES  = 60             # stories newer than this get a "JUST IN" flag
SHOW_CLOCK       = True           # clock box at the left end of the bar
STARTUP_DELAY    = 10             # seconds to wait at login so the network is up

# Optional: limit the bar to one monitor. None = span the whole desktop.
# Example for a 1920-wide left monitor:  MONITOR_X = 0, MONITOR_WIDTH = 1920
MONITOR_X        = None
MONITOR_WIDTH    = None

# Label and color for each OPML folder. Folder names must match the OPML
# (capitals don't matter). Folders not listed here get a gray tag.
CATEGORY_STYLE = {
    "news":       ("NEWS",      "#c62828"),
    "catholic":   ("FAITH",     "#b8860b"),
    "education":  ("EDUCATION", "#1565c0"),
    "music":      ("MUSIC",     "#6a1b9a"),
    "fuji":       ("PHOTO",     "#00838f"),
    "fun":        ("FUN",       "#ef6c00"),
    "linux":      ("LINUX",     "#2e7d32"),
    "opensource": ("MAKERS",    "#2e7d32"),
    "rpi":        ("MAKERS",    "#558b2f"),
    "rpg":        ("GAMES",     "#ad1457"),
}

# Categories whose limits differ from MAX_AGE_DAYS / MAX_PER_FEED above.
CATEGORY_LIMITS = {
    "news": {"days": 1, "per_feed": 4},   # keep breaking news fresh
}

# Folders that start switched OFF. The right-click menu or Settings
# window can switch them on, and remembers your choice.
START_DISABLED = {"fuji", "fun", "linux", "opensource", "rpg", "rpi"}

# Colors for the bar itself
BG_COLOR       = "#0d1b2a"
TEXT_COLOR     = "#ffffff"
SUMMARY_COLOR  = "#c9d6e3"
SOURCE_COLOR   = "#8aa1b8"
CLOCK_BG       = "#c62828"
JUST_IN_COLOR  = "#ffd600"

# --- Weather crawl (a second bar below the news) ----------------------------
SHOW_WEATHER       = True
WEATHER_LOCATION   = "San Diego, CA"  # "City, ST", "City, Country", or "lat,lon"
UNITS              = "F"             # "F" (°F, mph) or "C" (°C, km/h)
WEATHER_HEIGHT     = 32              # pixels
WEATHER_SPEED      = 70              # pixels per second
WEATHER_REFRESH_MINUTES = 15
WORLD_PER_ROUND    = 4               # world cities after each pass of local weather (0 = none)
WORLD_CITIES       = ["New York", "London", "Rome", "Jerusalem", "Tokyo", "Sydney",
                      "Mexico City", "Chicago", "Paris", "Honolulu", "Manila",
                      "Rio de Janeiro", "Cairo", "Anchorage"]
WEATHER_BG         = "#0a2a5c"
WEATHER_ACCENT     = "#1e6fd9"
WORLD_COLOR        = "#00897b"
ALERT_COLOR        = "#d32f2f"

# ============================================================================

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_DIR = os.path.expanduser("~/.config/newsticker")
STATE_FILE = os.path.join(CONFIG_DIR, "settings.json")
LOCK_FILE = os.path.join(CONFIG_DIR, "running.lock")
USER_AGENT = ("Mozilla/5.0 (X11; Ubuntu; Linux x86_64) "
              "NewsTicker/1.0 (+personal RSS ticker)")
FRAME_MS = 16  # ~60 frames per second

# Settings the Settings window can change, and their defaults from above.
GENERAL_KEYS = ["POSITION", "BAR_HEIGHT", "FONT_FAMILY", "FONT_SIZE", "SPEED",
                "REFRESH_MINUTES", "SUMMARY_CHARS", "JUST_IN_MINUTES", "SHOW_CLOCK",
                "STARTUP_DELAY", "MONITOR_X", "MONITOR_WIDTH", "BG_COLOR", "CLOCK_BG",
                "SHOW_WEATHER", "WEATHER_LOCATION", "UNITS", "WEATHER_HEIGHT",
                "WEATHER_SPEED", "WEATHER_REFRESH_MINUTES", "WORLD_PER_ROUND",
                "WORLD_CITIES", "WEATHER_BG", "WEATHER_ACCENT"]
DEFAULTS = {k: globals()[k] for k in GENERAL_KEYS}


# ---------------------------------------------------------------- feeds -----

def load_txt(path):
    """Read feeds.txt. Format:
         [Category]                      starts a category
         Name | https://example.com/rss  a feed (the name is optional)
         # anything                      a comment / switched-off line
    """
    feeds = []
    category = "News"
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("[") and line.endswith("]"):
                category = line[1:-1].strip() or "News"
                continue
            if "|" in line:
                name, url = (part.strip() for part in line.rsplit("|", 1))
            else:
                name, url = "", line
            if url.startswith(("http://", "https://")):
                feeds.append((category.lower(), category, name, url))
            else:
                print(f"[ticker] skipping line in {os.path.basename(path)}: {line}",
                      file=sys.stderr)
    return feeds


def find_feeds_file():
    for name in (FEEDS_FILE, OPML_FILE):
        path = name if os.path.isabs(name) else os.path.join(HERE, name)
        if os.path.exists(path):
            return path
    return None


def load_feeds():
    path = find_feeds_file()
    if not path:
        return []
    if path.lower().endswith((".opml", ".xml")):
        return load_opml(path)
    return load_txt(path)


def convert_opml_to_txt():
    """--convert: write feeds.txt from feeds.opml."""
    src = OPML_FILE if os.path.isabs(OPML_FILE) else os.path.join(HERE, OPML_FILE)
    dst = FEEDS_FILE if os.path.isabs(FEEDS_FILE) else os.path.join(HERE, FEEDS_FILE)
    if not os.path.exists(src):
        sys.exit(f"Can't find {src}")
    if os.path.exists(dst):
        os.replace(dst, dst + ".bak")
        print(f"Saved your old list as {os.path.basename(dst)}.bak")
    feeds = load_opml(src)
    lines = [
        "# News Ticker feed list",
        "#",
        "#   [Category]                 starts a category (set its label, color, days",
        "#                              back, etc. in right-click > Settings > Categories)",
        "#   Name | https://...feed     one feed per line; the name is optional",
        "#   # at the start of a line   switches that line off",
        "#",
        "# Changes are picked up at the next refresh, no restart needed.",
    ]
    current = None
    for cat_key, cat_name, title, url in feeds:
        if cat_name != current:
            lines += ["", f"[{cat_name}]"]
            current = cat_name
        lines.append(f"{shorten_source(title)} | {url}")
    with open(dst, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print(f"Wrote {len(feeds)} feeds to {dst}")


def load_opml(path):
    """Return a list of (category_key, category_name, feed_title, url)."""
    tree = ET.parse(path)
    feeds = []

    def walk(node, category):
        for child in node.findall("outline"):
            url = child.get("xmlUrl")
            if url:
                title = child.get("title") or child.get("text") or url
                cat = category or "news"
                feeds.append((cat.lower(), cat, shorten_source(title.strip()), url.strip()))
            else:
                name = (child.get("title") or child.get("text") or "").strip()
                walk(child, name)

    body = tree.getroot().find("body")
    if body is not None:
        walk(body, None)
    return feeds


def local(tag):
    """Strip an XML namespace: '{http://...}title' -> 'title'."""
    return tag.rsplit("}", 1)[-1].lower()


def child_text(el, *names):
    for c in el:
        if local(c.tag) in names and (c.text or "").strip():
            return c.text.strip()
    return ""


def parse_date(text):
    if not text:
        return None
    try:
        d = email.utils.parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError):
        try:
            d = dt.datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=dt.timezone.utc)
    return d


TAG_RE = re.compile(r"<[^>]+>")
SPACE_RE = re.compile(r"\s+")
BOILERPLATE_RE = re.compile(
    r"(The post .* appeared first on .*|Continue reading.*|Read more.*|"
    r"\[(?:…|\.\.\.)\]|\(more…\))$", re.I)


def clean_summary(raw, headline):
    if not raw or SUMMARY_CHARS <= 0:
        return ""
    text = html.unescape(TAG_RE.sub(" ", html.unescape(raw)))
    text = SPACE_RE.sub(" ", text).strip()
    text = BOILERPLATE_RE.sub("", text).strip()
    if not text or text.lower().startswith(headline.lower()[:40]):
        return ""
    if len(text) <= SUMMARY_CHARS:
        return text
    # Cut at the end of a sentence if one ends in range, else at a word.
    cut = text[:SUMMARY_CHARS]
    end = max(cut.rfind(". "), cut.rfind("? "), cut.rfind("! "))
    if end > SUMMARY_CHARS * 0.5:
        return cut[:end + 1]
    return cut.rsplit(" ", 1)[0].rstrip(",;:-") + "…"


def fetch_feed(feed):
    cat_key, cat_name, feed_title, url = feed
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=15) as resp:
        data = resp.read()
    root = ET.fromstring(data)

    channel_title = ""
    entries = []
    for el in root.iter():
        name = local(el.tag)
        if name in ("channel", "feed") and not channel_title:
            channel_title = child_text(el, "title")
        if name in ("item", "entry"):
            entries.append(el)

    source = feed_title if feed_title else shorten_source(channel_title or url)
    stories = []
    for e in entries:
        title = html.unescape(TAG_RE.sub("", child_text(e, "title")))
        title = SPACE_RE.sub(" ", title).strip()
        if not title:
            continue
        link = child_text(e, "link")
        if not link:  # Atom: <link href="..."/>
            for c in e:
                if local(c.tag) == "link" and c.get("href"):
                    if c.get("rel", "alternate") == "alternate":
                        link = c.get("href")
                        break
        date = parse_date(child_text(e, "pubdate", "published", "updated", "date"))
        summary = clean_summary(child_text(e, "description", "summary", "content"), title)
        stories.append({
            "cat": cat_key, "cat_name": cat_name, "source": source, "feed": url,
            "title": title, "summary": summary, "link": link, "date": date,
        })
    stories.sort(key=lambda s: s["date"] or dt.datetime.min.replace(tzinfo=dt.timezone.utc),
                 reverse=True)
    return stories


def shorten_source(title):
    """'Synths – gearnews.com' -> 'Synths', 'NYT > Top Stories' -> 'NYT'."""
    t = html.unescape(title)
    for sep in (" – ", " - ", " | ", " > ", " » ", ": "):
        if sep in t:
            head = t.split(sep, 1)[0].strip()
            if len(head) >= 3:
                t = head
                break
    return t[:40]


def build_playlist(all_stories, settings_for):
    """Build the order stories scroll in.
    Within a category, feeds take turns (each feed's newest story, then each
    feed's second newest, ...), so one busy feed can't crowd out the others.
    Then categories take turns: NEWS / FAITH / EDUCATION / MUSIC ...
    settings_for(category) gives that category's "days" limit."""
    now = dt.datetime.now(dt.timezone.utc)
    oldest = dt.datetime.min.replace(tzinfo=dt.timezone.utc)
    cutoffs = {}
    seen = set()
    by_cat = {}
    for s in all_stories:
        if s["cat"] not in cutoffs:
            days = float(settings_for(s["cat"])["days"])
            cutoffs[s["cat"]] = now - dt.timedelta(days=days)
        if s["date"] and s["date"] < cutoffs[s["cat"]]:
            continue
        key = (s["link"] or s["title"]).lower()
        if key in seen:
            continue
        seen.add(key)
        by_cat.setdefault(s["cat"], {}).setdefault(s.get("feed", s["source"]), []).append(s)

    newest = lambda s: s["date"] or oldest  # noqa: E731
    for cat, feeds in by_cat.items():
        for lst in feeds.values():
            lst.sort(key=newest, reverse=True)
        # the feed with the freshest story goes first in each round
        order = sorted(feeds.values(), key=lambda lst: newest(lst[0]), reverse=True)
        merged = []
        while any(order):
            for lst in order:
                if lst:
                    merged.append(lst.pop(0))
        by_cat[cat] = merged

    cats = list(by_cat)
    random.shuffle(cats)
    if "news" in cats:  # lead with the news
        cats.remove("news")
        cats.insert(0, "news")
    playlist = []
    while any(by_cat.values()):
        for c in cats:
            if by_cat[c]:
                playlist.append(by_cat[c].pop(0))
    return playlist


# -------------------------------------------------------------- weather -----
# Weather comes from Open-Meteo (free, no account or key needed), air quality
# from Open-Meteo's air-quality service, and alerts from the US National
# Weather Service (US locations only).

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
AIR_URL = "https://air-quality-api.open-meteo.com/v1/air-quality"
ALERTS_URL = "https://api.weather.gov/alerts/active"
PLACES_FILE = os.path.join(CONFIG_DIR, "places.json")

# Built-in coordinates, so the default cities never need looking up.
KNOWN_PLACES = {
    "san diego, ca": ("San Diego", 32.7157, -117.1647, "US"),
    "san diego": ("San Diego", 32.7157, -117.1647, "US"),
    "new york": ("New York", 40.7128, -74.0060, "US"),
    "chicago": ("Chicago", 41.8781, -87.6298, "US"),
    "honolulu": ("Honolulu", 21.3069, -157.8583, "US"),
    "anchorage": ("Anchorage", 61.2181, -149.9003, "US"),
    "london": ("London", 51.5074, -0.1278, "GB"),
    "paris": ("Paris", 48.8566, 2.3522, "FR"),
    "rome": ("Rome", 41.8933, 12.4829, "IT"),
    "jerusalem": ("Jerusalem", 31.7683, 35.2137, "IL"),
    "cairo": ("Cairo", 30.0444, 31.2357, "EG"),
    "tokyo": ("Tokyo", 35.6895, 139.6917, "JP"),
    "manila": ("Manila", 14.5995, 120.9842, "PH"),
    "sydney": ("Sydney", -33.8688, 151.2093, "AU"),
    "mexico city": ("Mexico City", 19.4326, -99.1332, "MX"),
    "rio de janeiro": ("Rio de Janeiro", -22.9068, -43.1729, "BR"),
    "reykjavik": ("Reykjavik", 64.1466, -21.9426, "IS"),
    "dublin": ("Dublin", 53.3498, -6.2603, "IE"),
}

US_STATES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California",
    "CO": "Colorado", "CT": "Connecticut", "DE": "Delaware", "FL": "Florida", "GA": "Georgia",
    "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois", "IN": "Indiana", "IA": "Iowa",
    "KS": "Kansas", "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine", "MD": "Maryland",
    "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota", "MS": "Mississippi",
    "MO": "Missouri", "MT": "Montana", "NE": "Nebraska", "NV": "Nevada",
    "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York",
    "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma",
    "OR": "Oregon", "PA": "Pennsylvania", "RI": "Rhode Island", "SC": "South Carolina",
    "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas", "UT": "Utah", "VT": "Vermont",
    "VA": "Virginia", "WA": "Washington", "WV": "West Virginia", "WI": "Wisconsin",
    "WY": "Wyoming", "DC": "District of Columbia",
}


def _wx(day, night, glyph_day, glyph_night=None):
    return (day, night, glyph_day, glyph_night or glyph_day)


# WMO weather codes -> (day text, night text, day symbol, night symbol)
WEATHER_CODES = {
    0: _wx("Sunny", "Clear", "☀", "☾"),
    1: _wx("Mostly sunny", "Mostly clear", "☀", "☾"),
    2: _wx("Partly cloudy", "Partly cloudy", "⛅", "☁"),
    3: _wx("Cloudy", "Cloudy", "☁"),
    45: _wx("Fog", "Fog", "≡"),
    48: _wx("Freezing fog", "Freezing fog", "≡"),
    51: _wx("Light drizzle", "Light drizzle", "☂"),
    53: _wx("Drizzle", "Drizzle", "☂"),
    55: _wx("Heavy drizzle", "Heavy drizzle", "☂"),
    56: _wx("Freezing drizzle", "Freezing drizzle", "☂"),
    57: _wx("Freezing drizzle", "Freezing drizzle", "☂"),
    61: _wx("Light rain", "Light rain", "☂"),
    63: _wx("Rain", "Rain", "☂"),
    65: _wx("Heavy rain", "Heavy rain", "☂"),
    66: _wx("Freezing rain", "Freezing rain", "☂"),
    67: _wx("Heavy freezing rain", "Heavy freezing rain", "☂"),
    71: _wx("Light snow", "Light snow", "❄"),
    73: _wx("Snow", "Snow", "❄"),
    75: _wx("Heavy snow", "Heavy snow", "❄"),
    77: _wx("Snow grains", "Snow grains", "❄"),
    80: _wx("Light showers", "Light showers", "☂"),
    81: _wx("Showers", "Showers", "☂"),
    82: _wx("Heavy showers", "Heavy showers", "☂"),
    85: _wx("Snow showers", "Snow showers", "❄"),
    86: _wx("Heavy snow showers", "Heavy snow showers", "❄"),
    95: _wx("Thunderstorms", "Thunderstorms", "⚡"),
    96: _wx("Thunderstorms with hail", "Thunderstorms with hail", "⚡"),
    99: _wx("Severe thunderstorms", "Severe thunderstorms", "⚡"),
}
SNOW_CODES = {71, 73, 75, 77, 85, 86}


def describe(code, is_day=1):
    """(text, symbol) for a weather code."""
    try:
        d, n, gd, gn = WEATHER_CODES[int(code)]
    except (KeyError, TypeError, ValueError):
        return ("", "")
    return (d, gd) if is_day else (n, gn)


def compass(deg):
    names = ("N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE",
             "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW")
    return names[int((float(deg) % 360) / 22.5 + 0.5) % 16]


def deg(value):
    return "--°" if value is None else f"{round(value)}°"


def uv_word(uv):
    return ("Low" if uv < 3 else "Moderate" if uv < 6 else "High" if uv < 8
            else "Very high" if uv < 11 else "Extreme")


def aqi_info(aqi):
    """US AQI -> (word, tag color)."""
    for limit, word, color in ((50, "Good", "#2e7d32"), (100, "Moderate", "#b08a00"),
                               (150, "Unhealthy for sensitive groups", "#e65100"),
                               (200, "Unhealthy", "#c62828"), (300, "Very unhealthy", "#6a1b9a")):
        if aqi <= limit:
            return word, color
    return "Hazardous", "#5d0f1f"


def clock_text(iso_local):
    """'2026-12-03T06:43' -> '6:43 AM'"""
    try:
        return dt.datetime.fromisoformat(iso_local).strftime("%-I:%M %p")
    except (TypeError, ValueError):
        return ""


def http_json(url, params, headers=None):
    full = url + "?" + urllib.parse.urlencode(params, safe=",")
    h = {"User-Agent": USER_AGENT}
    h.update(headers or {})
    with urllib.request.urlopen(urllib.request.Request(full, headers=h), timeout=20) as r:
        return json.load(r)


def geocode(query):
    """Find a place: 'San Diego, CA', 'Dublin, Ireland', 'Tokyo' or '32.72,-117.16'."""
    q = " ".join(query.split())
    m = re.fullmatch(r"(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)", q)
    if m:
        return {"name": q, "lat": float(m.group(1)), "lon": float(m.group(2)), "cc": ""}
    key = q.lower()
    if key in KNOWN_PLACES:
        name, lat, lon, cc = KNOWN_PLACES[key]
        return {"name": name, "lat": lat, "lon": lon, "cc": cc}
    try:
        with open(PLACES_FILE) as f:
            cache = json.load(f)
    except (OSError, ValueError):
        cache = {}
    if key in cache:
        return cache[key]

    name, _, region = q.partition(",")
    data = http_json(GEOCODE_URL, {"name": name.strip(), "count": 10,
                                   "language": "en", "format": "json"})
    results = data.get("results") or []
    region = region.strip()
    if region:
        wanted = {region.lower(), US_STATES.get(region.upper(), "").lower()} - {""}
        results = [r for r in results
                   if wanted & {str(r.get(k, "")).lower()
                                for k in ("admin1", "country", "country_code")}]
    if not results:
        raise LookupError(q)
    r = results[0]
    place = {"name": r["name"], "lat": r["latitude"], "lon": r["longitude"],
             "cc": r.get("country_code", "")}
    cache[key] = place
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        with open(PLACES_FILE, "w") as f:
            json.dump(cache, f, indent=2)
    except OSError:
        pass
    return place


def fetch_weather():
    """Everything the weather crawl shows. Raises LookupError if the home
    location can't be found; other parts fail quietly on their own."""
    if UNITS == "C":
        units = {"wind_speed_unit": "kmh"}
    else:
        units = {"temperature_unit": "fahrenheit", "wind_speed_unit": "mph"}
    home = geocode(WEATHER_LOCATION)
    out = {"home": home, "aqi": None, "alerts": [], "world": []}

    out["local"] = http_json(FORECAST_URL, dict(
        latitude=home["lat"], longitude=home["lon"], timezone="auto", forecast_days=6,
        current=("temperature_2m,relative_humidity_2m,apparent_temperature,is_day,"
                 "weather_code,wind_speed_10m,wind_direction_10m,wind_gusts_10m"),
        daily=("weather_code,temperature_2m_max,temperature_2m_min,"
               "precipitation_probability_max,sunrise,sunset,uv_index_max"),
        **units))

    try:
        aq = http_json(AIR_URL, {"latitude": home["lat"], "longitude": home["lon"],
                                 "current": "us_aqi"})
        out["aqi"] = aq["current"]["us_aqi"]
    except Exception as e:
        print(f"[weather] air quality: {e}", file=sys.stderr)

    if home.get("cc", "US") in ("US", ""):
        try:
            data = http_json(ALERTS_URL, {"point": f"{home['lat']:.4f},{home['lon']:.4f}"},
                             headers={"Accept": "application/geo+json"})
            out["alerts"] = [f["properties"] for f in data.get("features", [])]
        except Exception as e:
            print(f"[weather] alerts: {e}", file=sys.stderr)

    places = []
    for q in WORLD_CITIES:
        try:
            places.append(geocode(q))
        except Exception as e:
            print(f"[weather] couldn't find city “{q}”: {e}", file=sys.stderr)
    if places:
        params = dict(latitude=",".join(f"{p['lat']:.4f}" for p in places),
                      longitude=",".join(f"{p['lon']:.4f}" for p in places),
                      current="temperature_2m,weather_code,is_day",
                      timezone=",".join(["auto"] * len(places)), **units)
        try:
            try:
                data = http_json(FORECAST_URL, params)
            except Exception:
                params["timezone"] = "auto"
                data = http_json(FORECAST_URL, params)
            if isinstance(data, dict):
                data = [data]
            for p, d in zip(places, data):
                c = d["current"]
                out["world"].append({"name": p["name"], "temp": c["temperature_2m"],
                                     "code": c["weather_code"], "is_day": c.get("is_day", 1),
                                     "offset": d.get("utc_offset_seconds", 0)})
        except Exception as e:
            print(f"[weather] world cities: {e}", file=sys.stderr)
    return out


class Lane:
    """One scrolling row: a canvas, where its next item goes, and how to draw one."""

    def __init__(self, canvas, speed, draw, fallback_width):
        self.canvas = canvas
        self.speed = speed            # function returning pixels/second
        self.draw = draw              # draw(x) -> right edge of what it drew
        self.fallback_width = fallback_width
        self.tail = None
        self.offset = 0.0
        self.paused = False
        canvas.bind("<Enter>", lambda e: setattr(self, "paused", True))
        canvas.bind("<Leave>", lambda e: setattr(self, "paused", False))

    def clear(self):
        self.canvas.delete("crawl")
        self.tail = None

    def step(self, dtime, running):
        c = self.canvas
        if running and not self.paused:
            self.offset += self.speed() * min(dtime, 0.1)
            step = int(self.offset)
            if step:
                self.offset -= step
                c.move("crawl", -step, 0)
                if self.tail is not None:
                    self.tail -= step
        for it in c.find_withtag("crawl"):
            bb = c.bbox(it)
            if bb and bb[2] < -50:
                c.delete(it)
        width = c.winfo_width()
        if width <= 1:
            width = self.fallback_width
        if self.tail is None:
            self.tail = width
        guard = 0
        while self.tail < width + 200 and guard < 5:
            self.tail = self.draw(self.tail)
            guard += 1


# ---------------------------------------------------------------- state -----

def load_state():
    """Saved choices: {"general": {SETTING: value}, "categories": {key: {...}}}.
    Only values that differ from the defaults in this file are stored."""
    state = {"general": {}, "categories": {}}
    try:
        with open(STATE_FILE) as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {}
    state["general"].update(data.get("general", {}))
    state["categories"].update(data.get("categories", {}))
    # settings saved by the first version of the ticker
    if "speed" in data:
        state["general"].setdefault("SPEED", data["speed"])
    for key in data.get("disabled", []):
        state["categories"].setdefault(key, {}).setdefault("enabled", False)
    return state


def apply_general(state):
    """Put saved general settings on top of the defaults in this file."""
    g = globals()
    for k in GENERAL_KEYS:
        g[k] = state["general"].get(k, DEFAULTS[k])


def default_category(key, name=None):
    label, color = CATEGORY_STYLE.get(key, ((name or key).upper()[:10], "#546e7a"))
    s = {"enabled": key not in START_DISABLED, "days": MAX_AGE_DAYS,
         "per_feed": MAX_PER_FEED, "label": label, "color": color}
    s.update(CATEGORY_LIMITS.get(key, {}))
    return s


def category_settings(state, key, name=None):
    s = default_category(key, name)
    s.update(state["categories"].get(key, {}))
    return s


def save_state(state):
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        with open(STATE_FILE, "w") as f:
            json.dump(state, f, indent=2)
    except OSError:
        pass


# ------------------------------------------------------------------- UI -----

class Ticker:
    def __init__(self, root, feeds):
        self.root = root
        self.feeds = feeds
        self.categories = self.categories_of(feeds)
        self.state = load_state()
        self.speed = SPEED
        self.settings_window = None

        self.stories_raw = []      # everything fetched, all categories
        self.playlist = []
        self.index = 0
        self.hidden_until = 0      # time.time() value; 0 = visible
        self.toggle_request = False
        self.status = "Loading headlines…"
        self.last_tick = time.monotonic()
        self.lock = threading.Lock()

        self.wx_data = None        # latest weather from fetch_weather()
        self.wx_status = "Loading weather…"
        self.wx_queue = []         # weather items waiting to scroll
        self.world_i = 0           # which world city comes next

        self.f_tag = tkfont.Font(family=FONT_FAMILY, size=FONT_SIZE - 3, weight="bold")
        self.f_head = tkfont.Font(family=FONT_FAMILY, size=FONT_SIZE, weight="bold")
        self.f_sum = tkfont.Font(family=FONT_FAMILY, size=FONT_SIZE)
        self.f_src = tkfont.Font(family=FONT_FAMILY, size=FONT_SIZE - 3, slant="italic")
        self.f_clock = tkfont.Font(family=FONT_FAMILY, size=FONT_SIZE, weight="bold")
        ws = max(8, round(FONT_SIZE * WEATHER_HEIGHT / max(BAR_HEIGHT, 1)))
        self.f_wtag = tkfont.Font(family=FONT_FAMILY, size=ws - 3, weight="bold")
        self.f_wbold = tkfont.Font(family=FONT_FAMILY, size=ws, weight="bold")
        self.f_wnorm = tkfont.Font(family=FONT_FAMILY, size=ws)
        self.f_wdim = tkfont.Font(family=FONT_FAMILY, size=ws - 1)
        self.f_wbox = tkfont.Font(family=FONT_FAMILY, size=ws, weight="bold")

        self.setup_window()
        self.build_menu()

        self.refresh_async()
        if SHOW_WEATHER:
            self.refresh_weather_async()
            self.root.after(WEATHER_REFRESH_MINUTES * 60 * 1000, self.schedule_weather)
        self.root.after(FRAME_MS, self.animate)
        if SHOW_CLOCK:
            self.update_clock()

    # --- window -------------------------------------------------------------
    def setup_window(self):
        r = self.root
        r.title("News Ticker")
        r.overrideredirect(True)          # no title bar or border
        r.configure(bg=BG_COLOR)
        sw, sh = r.winfo_screenwidth(), r.winfo_screenheight()
        x = MONITOR_X if MONITOR_X is not None else 0
        w = MONITOR_WIDTH if MONITOR_WIDTH else sw
        total = BAR_HEIGHT + (WEATHER_HEIGHT if SHOW_WEATHER else 0)
        y = 0 if POSITION == "top" else sh - total
        r.geometry(f"{w}x{total}+{x}+{y}")
        r.attributes("-topmost", True)
        try:
            r.attributes("-type", "dock")  # keeps it out of alt-tab on most desktops
        except tk.TclError:
            pass

        # the boxes at the left end of each row share a width so the crawls line up
        box_w = 0
        if SHOW_CLOCK:
            box_w = self.f_clock.measure("12:00") + 28
        if SHOW_WEATHER:
            box_w = max(box_w, self.f_wbox.measure("100° ⛅") + 22)
        clickable = [r]

        # --- news row
        news_row = tk.Frame(r, bg=BG_COLOR, height=BAR_HEIGHT)
        news_row.pack(side="top", fill="x")
        news_row.pack_propagate(False)
        clickable.append(news_row)
        if SHOW_CLOCK:
            box = tk.Frame(news_row, bg=CLOCK_BG, width=box_w)
            box.pack(side="left", fill="y")
            box.pack_propagate(False)
            self.clock = tk.Label(box, text="", bg=CLOCK_BG, fg="white", font=self.f_clock)
            self.clock.pack(expand=True)
            clickable += [box, self.clock]
        self.canvas = tk.Canvas(news_row, bg=BG_COLOR, highlightthickness=0,
                                height=BAR_HEIGHT)
        self.canvas.pack(side="left", fill="both", expand=True)
        clickable.append(self.canvas)
        # thin accent line along the outer edge of the news row
        self.accent = tk.Frame(news_row, bg=CLOCK_BG, height=2)
        self.accent.place(x=0, y=0 if POSITION == "bottom" else BAR_HEIGHT - 2,
                          relwidth=1)
        self.width = w - (box_w if SHOW_CLOCK else 0)
        self.news = Lane(self.canvas, lambda: self.speed, self.add_story, self.width)
        self.lanes = [self.news]

        # --- weather row
        if SHOW_WEATHER:
            wx_row = tk.Frame(r, bg=WEATHER_BG, height=WEATHER_HEIGHT)
            wx_row.pack(side="top", fill="x")
            wx_row.pack_propagate(False)
            wbox = tk.Frame(wx_row, bg=WEATHER_ACCENT, width=box_w)
            wbox.pack(side="left", fill="y")
            wbox.pack_propagate(False)
            self.wx_box = tk.Label(wbox, text="--°", bg=WEATHER_ACCENT, fg="white",
                                   font=self.f_wbox)
            self.wx_box.pack(expand=True)
            self.wx_canvas = tk.Canvas(wx_row, bg=WEATHER_BG, highlightthickness=0,
                                       height=WEATHER_HEIGHT)
            self.wx_canvas.pack(side="left", fill="both", expand=True)
            tk.Frame(wx_row, bg=WEATHER_ACCENT, height=1).place(x=0, y=0, relwidth=1)
            self.weather = Lane(self.wx_canvas, lambda: WEATHER_SPEED,
                                self.add_weather_item, w - box_w)
            self.lanes.append(self.weather)
            clickable += [wx_row, wbox, self.wx_box, self.wx_canvas]

        for w_ in clickable:
            w_.bind("<Button-3>", self.show_menu)

    def update_clock(self):
        now = time.strftime("%-I:%M")
        self.clock.config(text=now)
        self.root.after(1000, self.update_clock)

    def cat(self, key):
        """Current settings for one category."""
        name = dict(self.categories).get(key, key)
        return category_settings(self.state, key, name)

    def set_cat(self, key, field, value):
        """Store one category value (only if it differs from the default)."""
        name = dict(self.categories).get(key, key)
        saved = self.state["categories"].setdefault(key, {})
        if default_category(key, name).get(field) == value:
            saved.pop(field, None)
        else:
            saved[field] = value
        if not saved:
            self.state["categories"].pop(key, None)

    @staticmethod
    def categories_of(feeds):
        cats = []
        for f in feeds:
            if f[0] not in [c[0] for c in cats]:
                cats.append((f[0], f[1]))
        return cats

    # --- menu ---------------------------------------------------------------
    def build_menu(self):
        m = tk.Menu(self.root, tearoff=False)
        m.add_command(label="Settings…", command=self.open_settings)
        m.add_separator()
        self.cat_vars = {}
        catmenu = tk.Menu(m, tearoff=False)
        for key, name in self.categories:
            v = tk.BooleanVar(value=self.cat(key)["enabled"])
            self.cat_vars[key] = v
            label = self.cat(key)["label"]
            catmenu.add_checkbutton(label=f"{name}  ({label})", variable=v,
                                    command=self.categories_changed)
        m.add_cascade(label="Categories", menu=catmenu)

        speedmenu = tk.Menu(m, tearoff=False)
        self.speed_var = tk.IntVar(value=self.speed)
        for label, val in (("Slow", 50), ("Medium", 90), ("Fast", 140), ("Very fast", 200)):
            speedmenu.add_radiobutton(label=label, value=val, variable=self.speed_var,
                                      command=self.speed_changed)
        m.add_cascade(label="Speed", menu=speedmenu)

        m.add_separator()
        m.add_command(label="Hide for 10 minutes", command=lambda: self.hide_for(10))
        m.add_command(label="Hide for 1 hour", command=lambda: self.hide_for(60))
        m.add_command(label="Hide until I bring it back", command=lambda: self.hide_for(None))
        m.add_separator()
        m.add_command(label="Reload feeds and refresh now", command=self.refresh_all)
        m.add_command(label="Quit ticker", command=self.root.destroy)
        self.menu = m

    def show_menu(self, event):
        try:
            self.menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.menu.grab_release()

    def categories_changed(self):
        for key, v in self.cat_vars.items():
            self.set_cat(key, "enabled", v.get())
        save_state(self.state)
        self.rebuild_playlist()
        self.refresh_async()  # fetch any newly enabled folders

    def speed_changed(self):
        self.speed = self.speed_var.get()
        if self.speed == DEFAULTS["SPEED"]:
            self.state["general"].pop("SPEED", None)
        else:
            self.state["general"]["SPEED"] = self.speed
        save_state(self.state)

    def open_settings(self):
        if self.settings_window and self.settings_window.win.winfo_exists():
            self.settings_window.win.lift()
            return
        self.settings_window = SettingsWindow(self)

    def restart(self):
        """Start a fresh copy of the ticker with the saved settings."""
        save_state(self.state)
        try:
            self.root.destroy()
        except tk.TclError:
            pass
        sys.stdout.flush()
        sys.stderr.flush()
        os.execv(sys.executable, [sys.executable, os.path.abspath(__file__), "--now"])

    def hide_for(self, minutes):
        self.root.withdraw()
        self.hidden_until = float("inf") if minutes is None else time.time() + minutes * 60

    def show_again(self):
        self.hidden_until = 0
        self.root.deiconify()
        self.root.attributes("-topmost", True)

    # --- data ---------------------------------------------------------------
    def enabled_feeds(self):
        return [f for f in self.feeds if self.cat(f[0])["enabled"]]

    def refresh_async(self):
        threading.Thread(target=self.refresh, daemon=True).start()

    def refresh_all(self):
        self.refresh_async()
        if SHOW_WEATHER:
            self.refresh_weather_async()

    def refresh(self):
        # Re-read the feeds file so edits take effect without a restart.
        try:
            new_feeds = load_feeds()
        except Exception as e:
            print(f"[ticker] couldn't read the feeds file, keeping the old list: {e}",
                  file=sys.stderr)
            new_feeds = []
        if new_feeds and new_feeds != self.feeds:
            self.feeds = new_feeds
            cats = self.categories_of(new_feeds)
            if cats != self.categories:
                self.categories = cats
                self.root.after(0, self.build_menu)
        feeds = self.enabled_feeds()
        results = []
        failed = 0
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            for feed, res in zip(feeds, pool.map(self.safe_fetch, feeds)):
                if res is None:
                    failed += 1
                else:
                    limit = int(self.cat(feed[0])["per_feed"])
                    results.extend(res[:limit] if limit else res)
        with self.lock:
            if results or not self.stories_raw:
                self.stories_raw = results
        if failed:
            print(f"[ticker] {failed} of {len(feeds)} feeds could not be read", file=sys.stderr)
        self.root.after(0, self.rebuild_playlist)

    @staticmethod
    def safe_fetch(feed):
        try:
            return fetch_feed(feed)
        except Exception as e:  # one broken feed shouldn't stop the rest
            print(f"[ticker] {feed[2]}: {e}", file=sys.stderr)
            return None

    def rebuild_playlist(self):
        with self.lock:
            stories = [s for s in self.stories_raw if self.cat(s["cat"])["enabled"]]
        was_empty = not self.playlist
        self.playlist = build_playlist(stories, self.cat)
        self.index = 0
        if was_empty and self.playlist:
            # first headlines arrived: clear the "Loading..." message
            self.news.clear()
        if not self.playlist:
            self.status = "No headlines right now - check the network or your feed list."

    # --- drawing ------------------------------------------------------------
    def add_story(self, x):
        """Draw the next story starting at x. Returns its right edge."""
        c = self.canvas
        mid = BAR_HEIGHT // 2 + (1 if POSITION == "bottom" else -1)

        if not self.playlist:
            gid = f"s{time.monotonic_ns()}"
            t = c.create_text(x, mid, text=self.status, anchor="w", fill=SUMMARY_COLOR,
                              font=self.f_sum, tags=("crawl", gid))
            return c.bbox(t)[2] + max(300, self.width // 2)

        s = self.playlist[self.index % len(self.playlist)]
        self.index += 1
        if self.index >= len(self.playlist):
            self.index = 0
        gid = f"s{time.monotonic_ns()}"
        tags = ("crawl", gid)

        cs = self.cat(s["cat"])
        label, color = cs["label"], cs["color"]
        pad = 8
        cur = x

        # category tag
        tt = c.create_text(cur + pad, mid, text=label, anchor="w", fill="white",
                           font=self.f_tag, tags=tags)
        bx = c.bbox(tt)
        rect = c.create_rectangle(cur, mid - 11, bx[2] + pad, mid + 11,
                                  fill=color, outline="", tags=tags)
        c.tag_raise(tt, rect)
        cur = bx[2] + pad + 10

        # JUST IN flag
        if s["date"]:
            age = dt.datetime.now(dt.timezone.utc) - s["date"]
            if age < dt.timedelta(minutes=JUST_IN_MINUTES):
                j = c.create_text(cur, mid, text="JUST IN", anchor="w",
                                  fill=JUST_IN_COLOR, font=self.f_tag, tags=tags)
                cur = c.bbox(j)[2] + 10

        h = c.create_text(cur, mid, text=s["title"], anchor="w", fill=TEXT_COLOR,
                          font=self.f_head, tags=tags)
        cur = c.bbox(h)[2]

        if s["summary"]:
            sm = c.create_text(cur + 12, mid, text="— " + s["summary"], anchor="w",
                               fill=SUMMARY_COLOR, font=self.f_sum, tags=tags)
            cur = c.bbox(sm)[2]

        src = c.create_text(cur + 12, mid + 1, text=s["source"], anchor="w",
                            fill=SOURCE_COLOR, font=self.f_src, tags=tags)
        cur = c.bbox(src)[2]

        dot = c.create_text(cur + 28, mid, text="◆", anchor="w", fill=color,
                            font=self.f_tag, tags=("crawl", "sep"))
        right = c.bbox(dot)[2] + 28

        if s["link"]:
            c.tag_bind(gid, "<Button-1>", lambda e, u=s["link"]: webbrowser.open(u))
            c.tag_bind(gid, "<Enter>", lambda e: c.config(cursor="hand2"))
            c.tag_bind(gid, "<Leave>", lambda e: c.config(cursor=""))
        return right

    def animate(self):
        now = time.monotonic()
        dtime = now - self.last_tick
        self.last_tick = now

        # keyboard-shortcut toggle (SIGUSR1) and timed hide
        if self.toggle_request:
            self.toggle_request = False
            if self.hidden_until:
                self.show_again()
            else:
                self.hide_for(None)
        if self.hidden_until and time.time() >= self.hidden_until:
            self.show_again()

        for lane in self.lanes:
            lane.step(dtime, running=not self.hidden_until)

        self.root.after(FRAME_MS, self.animate)

    def schedule_refresh(self):
        self.refresh_async()
        self.root.after(REFRESH_MINUTES * 60 * 1000, self.schedule_refresh)

    # --- weather ------------------------------------------------------------
    def schedule_weather(self):
        self.refresh_weather_async()
        self.root.after(WEATHER_REFRESH_MINUTES * 60 * 1000, self.schedule_weather)

    def refresh_weather_async(self):
        threading.Thread(target=self.refresh_weather, daemon=True).start()

    def refresh_weather(self):
        data, status = None, None
        try:
            data = fetch_weather()
        except LookupError:
            status = (f"Couldn't find “{WEATHER_LOCATION}” - right-click > Settings > Weather "
                      "to fix the location.")
        except Exception as e:
            print(f"[weather] {e}", file=sys.stderr)
            status = "Weather is unavailable right now - will try again shortly."
        self.root.after(0, self.weather_arrived, data, status)

    def weather_arrived(self, data, status):
        if data is None:
            if self.wx_data is None:
                self.wx_status = status
            return
        first = self.wx_data is None
        self.wx_data = data
        cur = data["local"].get("current", {})
        text, glyph = describe(cur.get("weather_code"), cur.get("is_day", 1))
        self.wx_box.config(text=f"{deg(cur.get('temperature_2m'))} {glyph}".strip())
        if first:
            self.wx_queue = []
            self.weather.clear()

    def weather_round(self):
        """One pass of the weather crawl: alerts, local conditions and
        forecast, then a few world cities."""
        d = self.wx_data
        if not d:
            return []
        items = []
        local = d["local"]
        cur = local.get("current", {})
        daily = local.get("daily", {})
        speed_unit = "km/h" if UNITS == "C" else "mph"

        for a in d.get("alerts", [])[:3]:
            parts = [(a.get("event") or "Weather alert", "bold")]
            end = a.get("ends") or a.get("expires")
            if end:
                try:
                    parts.append((f"  until {dt.datetime.fromisoformat(end):%a %-I:%M %p}",
                                  "norm"))
                except ValueError:
                    pass
            if a.get("areaDesc"):
                parts.append((f"  ·  {a['areaDesc'][:90]}", "dim"))
            items.append(("ALERT", ALERT_COLOR, parts))

        if cur:
            text, glyph = describe(cur.get("weather_code"), cur.get("is_day", 1))
            wind_speed = cur.get("wind_speed_10m") or 0
            if wind_speed < 1:
                wind = "Wind calm"
            else:
                wind = (f"Wind {compass(cur.get('wind_direction_10m') or 0)} "
                        f"{round(wind_speed)} {speed_unit}")
                gust = cur.get("wind_gusts_10m")
                if gust and gust >= wind_speed + 10:
                    wind += f", gusts {round(gust)}"
            items.append((d["home"]["name"].upper(), WEATHER_ACCENT, [
                ("Now  ", "dim"),
                (f"{deg(cur.get('temperature_2m'))} {glyph} {text}", "bold"),
                (f"   Feels like {deg(cur.get('apparent_temperature'))}  ·  "
                 f"Humidity {cur.get('relative_humidity_2m', '--')}%  ·  {wind}", "norm"),
            ]))

        def day_value(key, i):
            try:
                return daily[key][i]
            except (KeyError, IndexError, TypeError):
                return None

        for i, label in ((0, "TODAY"), (1, "TOMORROW")):
            code = day_value("weather_code", i)
            if code is None:
                continue
            text, glyph = describe(code, 1)
            parts = [(f"High {deg(day_value('temperature_2m_max', i))}   "
                      f"Low {deg(day_value('temperature_2m_min', i))}", "bold"),
                     (f"   {glyph} {text}", "norm")]
            pop = day_value("precipitation_probability_max", i)
            if pop:
                kind = "snow" if code in SNOW_CODES else "rain"
                parts.append((f"  ·  {pop}% chance of {kind}", "norm"))
            uv = day_value("uv_index_max", i)
            if i == 0 and uv is not None:
                parts.append((f"  ·  UV {round(uv)} {uv_word(uv)}", "norm"))
            items.append((label, WEATHER_ACCENT, parts))

        if d.get("aqi") is not None:
            word, color = aqi_info(d["aqi"])
            items.append(("AIR", color, [(f"Air quality {round(d['aqi'])}", "bold"),
                                         (f"   {word}", "norm")]))

        rise, sets = day_value("sunrise", 0), day_value("sunset", 0)
        if rise and sets:
            items.append(("SUN", "#e08e0b", [("Sunrise ", "dim"), (clock_text(rise), "bold"),
                                            ("     Sunset ", "dim"), (clock_text(sets), "bold")]))

        days = []
        for i in range(1, 6):
            date, code = day_value("time", i), day_value("weather_code", i)
            if date is None or code is None:
                continue
            _, glyph = describe(code, 1)
            name = dt.date.fromisoformat(date).strftime("%a")
            days += [(f"{name} ", "bold"),
                     (f"{glyph} {deg(day_value('temperature_2m_max', i))}/"
                      f"{deg(day_value('temperature_2m_min', i))}      ", "norm")]
        if days:
            items.append(("5-DAY", WEATHER_ACCENT, days))

        world = d.get("world") or []
        if WORLD_PER_ROUND and world:
            now_utc = dt.datetime.now(dt.timezone.utc)
            for _ in range(min(WORLD_PER_ROUND, len(world))):
                c = world[self.world_i % len(world)]
                self.world_i += 1
                text, glyph = describe(c["code"], c["is_day"])
                local_time = now_utc + dt.timedelta(seconds=c["offset"])
                items.append(("WORLD", WORLD_COLOR, [
                    (c["name"], "bold"),
                    (f"   {deg(c['temp'])} {glyph} {text}", "norm"),
                    (f"   {local_time:%-I:%M %p}", "dim"),
                ]))
        return items

    def add_weather_item(self, x):
        """Draw the next weather item at x. Returns its right edge."""
        c = self.wx_canvas
        mid = WEATHER_HEIGHT // 2 + 1
        if not self.wx_queue:
            self.wx_queue = self.weather_round()
        if not self.wx_queue:
            t = c.create_text(x, mid, text=self.wx_status, anchor="w", fill=SUMMARY_COLOR,
                              font=self.f_wnorm, tags=("crawl",))
            return c.bbox(t)[2] + max(300, self.width // 2)

        tag, color, parts = self.wx_queue.pop(0)
        tags = ("crawl",)
        pad = 7
        tt = c.create_text(x + pad, mid, text=tag, anchor="w", fill="white",
                           font=self.f_wtag, tags=tags)
        bx = c.bbox(tt)
        half = self.f_wtag.metrics("linespace") // 2 + 3
        rect = c.create_rectangle(x, mid - half, bx[2] + pad, mid + half,
                                  fill=color, outline="", tags=tags)
        c.tag_raise(tt, rect)
        cur = bx[2] + pad + 10
        styles = {"bold": (self.f_wbold, TEXT_COLOR), "norm": (self.f_wnorm, SUMMARY_COLOR),
                  "dim": (self.f_wdim, SOURCE_COLOR)}
        for text, kind in parts:
            if not text:
                continue
            font, fill = styles[kind]
            t = c.create_text(cur, mid, text=text, anchor="w", fill=fill, font=font, tags=tags)
            cur = c.bbox(t)[2]
        return cur + 70


# ------------------------------------------------------------- settings -----

class SettingsWindow:
    """Right-click > Settings. Save & Restart writes settings.json and
    relaunches the ticker so every change takes effect."""

    # (setting, label, kind, extra, hint)
    GENERAL_FIELDS = [
        ("POSITION", "Position", "choice", ("bottom", "top"), ""),
        ("BAR_HEIGHT", "Bar height", "int", (24, 100, 2), "pixels"),
        ("FONT_FAMILY", "Font", "font", None, ""),
        ("FONT_SIZE", "Font size", "int", (8, 32, 1), ""),
        ("SPEED", "Scroll speed", "int", (20, 400, 10), "pixels per second (90 = medium)"),
        ("REFRESH_MINUTES", "Check feeds every", "int", (1, 240, 5), "minutes"),
        ("SUMMARY_CHARS", "Summary length", "int", (0, 400, 10), "characters (0 = headlines only)"),
        ("JUST_IN_MINUTES", "JUST IN flag for stories under", "int", (0, 600, 15), "minutes old (0 = off)"),
        ("SHOW_CLOCK", "Show clock", "bool", None, ""),
        ("STARTUP_DELAY", "Wait at login", "int", (0, 120, 5), "seconds, so the network is up"),
        ("MONITOR_X", "Bar starts at x", "optint", None, "pixels; blank = left edge of desktop"),
        ("MONITOR_WIDTH", "Bar width", "optint", None, "pixels; blank = whole desktop"),
        ("BG_COLOR", "Bar color", "color", None, ""),
        ("CLOCK_BG", "Clock and accent color", "color", None, ""),
    ]
    WEATHER_FIELDS = [
        ("SHOW_WEATHER", "Show weather crawl", "bool", None, ""),
        ("WEATHER_LOCATION", "Home location", "text", None,
         "e.g. San Diego, CA  ·  Dublin, Ireland  ·  32.72,-117.16"),
        ("UNITS", "Units", "choice", ("F", "C"), "F = °F and mph,  C = °C and km/h"),
        ("WEATHER_HEIGHT", "Weather bar height", "int", (20, 80, 2), "pixels"),
        ("WEATHER_SPEED", "Weather scroll speed", "int", (20, 400, 10), "pixels per second"),
        ("WEATHER_REFRESH_MINUTES", "Update weather every", "int", (5, 240, 5), "minutes"),
        ("WORLD_PER_ROUND", "World cities per round", "int", (0, 20, 1),
         "after each pass of local weather (0 = local only)"),
        ("WEATHER_BG", "Weather bar color", "color", None, ""),
        ("WEATHER_ACCENT", "Weather accent color", "color", None, ""),
        ("WORLD_CITIES", "World cities", "lines", None,
         "one per line; add a state or\ncountry if needed, e.g.\nParis, France\nPortland, OR"),
    ]
    DAY_CHOICES = ("0.25", "0.5", "1", "2", "3", "5", "7", "10", "14", "30")

    def __init__(self, app):
        self.app = app
        w = self.win = tk.Toplevel(app.root)
        w.title("News Ticker Settings")
        w.attributes("-topmost", True)
        w.resizable(False, False)
        style = ttk.Style(w)
        if "clam" in style.theme_names():
            style.theme_use("clam")

        nb = ttk.Notebook(w)
        nb.pack(fill="both", expand=True, padx=10, pady=(10, 0))
        gen = ttk.Frame(nb, padding=14)
        cats = ttk.Frame(nb, padding=14)
        wx = ttk.Frame(nb, padding=14)
        nb.add(gen, text="  General  ")
        nb.add(cats, text="  Categories  ")
        nb.add(wx, text="  Weather  ")
        self.gvars = {}
        self.labels = {f[0]: f[1] for f in self.GENERAL_FIELDS + self.WEATHER_FIELDS}
        self.build_fields(gen, self.GENERAL_FIELDS)
        self.build_categories(cats)
        self.build_fields(wx, self.WEATHER_FIELDS)

        btns = ttk.Frame(w, padding=(10, 10))
        btns.pack(fill="x")
        ttk.Button(btns, text="Reset to defaults", command=self.reset).pack(side="left")
        ttk.Button(btns, text="Save & Restart", command=self.save).pack(side="right")
        ttk.Button(btns, text="Cancel", command=w.destroy).pack(side="right", padx=6)

        w.update_idletasks()
        x = (w.winfo_screenwidth() - w.winfo_reqwidth()) // 2
        y = (w.winfo_screenheight() - w.winfo_reqheight()) // 3
        w.geometry(f"+{x}+{y}")
        w.focus_force()

    # --- widgets ------------------------------------------------------------
    def color_button(self, parent, var):
        b = tk.Button(parent, width=4, relief="flat", bd=1, highlightthickness=1,
                      highlightbackground="#888888")

        def paint(*_):
            try:
                b.config(bg=var.get(), activebackground=var.get())
            except tk.TclError:
                pass

        def pick():
            _, hexcolor = colorchooser.askcolor(var.get(), parent=self.win)
            if hexcolor:
                var.set(hexcolor)

        b.config(command=pick)
        var.trace_add("write", paint)
        paint()
        return b

    def build_fields(self, f, fields):
        families = sorted({x for x in tkfont.families() if not x.startswith("@")})
        for row, (key, label, kind, extra, hint) in enumerate(fields):
            value = globals()[key]
            ttk.Label(f, text=label).grid(row=row, column=0, sticky="w", pady=3, padx=(0, 14))
            if kind == "bool":
                var = tk.BooleanVar(value=bool(value))
                wdg = ttk.Checkbutton(f, variable=var)
            elif kind == "choice":
                var = tk.StringVar(value=value)
                wdg = ttk.Combobox(f, textvariable=var, values=extra, state="readonly", width=12)
            elif kind == "font":
                var = tk.StringVar(value=value)
                wdg = ttk.Combobox(f, textvariable=var, values=families, width=22)
            elif kind == "int":
                var = tk.StringVar(value=str(value))
                lo, hi, step = extra
                wdg = ttk.Spinbox(f, textvariable=var, from_=lo, to=hi, increment=step, width=8)
            elif kind == "optint":
                var = tk.StringVar(value="" if value is None else str(value))
                wdg = ttk.Entry(f, textvariable=var, width=10)
            elif kind == "text":
                var = tk.StringVar(value=value)
                wdg = ttk.Entry(f, textvariable=var, width=26)
            elif kind == "lines":
                wdg = var = tk.Text(f, width=26, height=9, font="TkDefaultFont",
                                    relief="solid", bd=1, wrap="none")
                var.insert("1.0", "\n".join(value))
            else:  # color
                var = tk.StringVar(value=value)
                wdg = self.color_button(f, var)
            wdg.grid(row=row, column=1, sticky="w", pady=3)
            if hint:
                ttk.Label(f, text=hint, foreground="#666666", justify="left").grid(
                    row=row, column=2, sticky="nw" if kind == "lines" else "w",
                    padx=(10, 0), pady=3)
            self.gvars[key] = (kind, extra, var)

    def build_categories(self, f):
        heads = ("On", "Category", "Tag label", "Color", "Days back", "Max per feed")
        for col, h in enumerate(heads):
            ttk.Label(f, text=h, font=("TkDefaultFont", 10, "bold")).grid(
                row=0, column=col, sticky="w", padx=6, pady=(0, 6))
        self.cvars = {}
        for row, (key, name) in enumerate(self.app.categories, start=1):
            cs = self.app.cat(key)
            on = tk.BooleanVar(value=bool(cs["enabled"]))
            label = tk.StringVar(value=cs["label"])
            color = tk.StringVar(value=cs["color"])
            days = tk.StringVar(value=f"{float(cs['days']):g}")
            per = tk.StringVar(value=str(cs["per_feed"]))
            ttk.Checkbutton(f, variable=on).grid(row=row, column=0, padx=6, pady=2)
            ttk.Label(f, text=name).grid(row=row, column=1, sticky="w", padx=6)
            ttk.Entry(f, textvariable=label, width=12).grid(row=row, column=2, padx=6)
            self.color_button(f, color).grid(row=row, column=3, padx=6)
            ttk.Spinbox(f, textvariable=days, values=self.DAY_CHOICES, width=6).grid(
                row=row, column=4, padx=6)
            ttk.Spinbox(f, textvariable=per, from_=0, to=50, increment=1, width=6).grid(
                row=row, column=5, padx=6)
            self.cvars[key] = (name, on, label, color, days, per)
        note = ("Days back: how old a story can be (0.5 = 12 hours).   "
                "Max per feed: newest stories taken from each feed (0 = no limit).\n"
                "Categories come from the [Category] lines in feeds.txt.")
        ttk.Label(f, text=note, foreground="#666666", justify="left").grid(
            row=len(self.cvars) + 1, column=0, columnspan=6, sticky="w", pady=(12, 0))

    # --- actions ------------------------------------------------------------
    def error(self, msg):
        messagebox.showerror("News Ticker Settings", msg, parent=self.win)

    def save(self):
        general = {}
        for key, (kind, extra, var) in self.gvars.items():
            label = self.labels[key]
            raw = var.get("1.0", "end") if kind == "lines" else var.get()
            if kind == "lines":
                value = [ln.strip() for ln in raw.splitlines() if ln.strip()]
            elif kind == "int":
                try:
                    value = int(float(str(raw).strip()))
                except ValueError:
                    return self.error(f"“{label}” needs a whole number.")
                lo, hi, _ = extra
                if not lo <= value <= hi:
                    return self.error(f"“{label}” should be between {lo} and {hi}.")
            elif kind == "optint":
                raw = str(raw).strip()
                if raw == "":
                    value = None
                else:
                    try:
                        value = int(raw)
                    except ValueError:
                        return self.error(f"“{label}” needs a whole number, or leave it blank.")
            elif kind == "bool":
                value = bool(raw)
            else:
                value = str(raw).strip() or DEFAULTS[key]
            if value != DEFAULTS[key]:
                general[key] = value

        categories = {}
        for key, (name, on, label, color, days, per) in self.cvars.items():
            try:
                d = float(days.get())
                assert d > 0
            except (ValueError, AssertionError):
                return self.error(f"{name}: “Days back” needs a number above 0, like 1 or 0.5.")
            try:
                p = int(float(per.get()))
                assert p >= 0
            except (ValueError, AssertionError):
                return self.error(f"{name}: “Max per feed” needs a whole number (0 = no limit).")
            values = {"enabled": on.get(), "label": label.get().strip() or name.upper()[:10],
                      "color": color.get(), "days": d, "per_feed": p}
            default = default_category(key, name)
            diff = {k: v for k, v in values.items() if default.get(k) != v}
            if diff:
                categories[key] = diff

        # keep saved choices for categories not currently in feeds.txt
        for key, saved in self.app.state["categories"].items():
            if key not in self.cvars:
                categories[key] = saved
        self.app.state["general"] = general
        self.app.state["categories"] = categories
        self.app.restart()

    def reset(self):
        if messagebox.askyesno(
                "News Ticker Settings",
                "Go back to the defaults written in newsticker.py?\n\n"
                "This clears everything set here and in the right-click menu, "
                "then restarts the ticker.", parent=self.win):
            self.app.state = {"general": {}, "categories": {}}
            self.app.restart()


# ----------------------------------------------------------------- main -----

def single_instance():
    """Stop a second copy from starting (e.g. autostart + manual launch)."""
    os.makedirs(CONFIG_DIR, exist_ok=True)
    fh = open(LOCK_FILE, "a+")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("News ticker is already running.")
        sys.exit(0)
    fh.seek(0)
    fh.truncate()
    fh.write(str(os.getpid()))
    fh.flush()
    return fh


def send_toggle():
    """--toggle: tell the running ticker to hide or show itself."""
    try:
        with open(LOCK_FILE) as f:
            pid = int(f.read().strip())
        os.kill(pid, signal.SIGUSR1)
    except (OSError, ValueError):
        print("News ticker doesn't seem to be running.")


TOGGLE = {"app": None}


def main():
    if "--toggle" in sys.argv:
        send_toggle()
        return
    if "--convert" in sys.argv:
        convert_opml_to_txt()
        return

    def on_usr1(signum, frame):
        if TOGGLE["app"]:
            TOGGLE["app"].toggle_request = True
    signal.signal(signal.SIGUSR1, on_usr1)

    lock = single_instance()  # noqa: F841 (kept open for the life of the program)
    apply_general(load_state())

    if not find_feeds_file():
        sys.exit(f"Can't find {FEEDS_FILE} or {OPML_FILE} next to newsticker.py")
    feeds = load_feeds()
    if not feeds:
        sys.exit(f"No feeds found in {os.path.basename(find_feeds_file())}.")

    if "--now" not in sys.argv and STARTUP_DELAY:
        time.sleep(STARTUP_DELAY)

    root = tk.Tk()
    app = Ticker(root, feeds)
    root.after(REFRESH_MINUTES * 60 * 1000, app.schedule_refresh)
    TOGGLE["app"] = app

    root.mainloop()


if __name__ == "__main__":
    main()
