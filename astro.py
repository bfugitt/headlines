"""
Sun, moon and tide information for the Cardputer weather screen.

The moon math is a Python port of SunCalc by Vladimir Agafonkin
(https://github.com/mourner/suncalc, BSD license). It's accurate to a few
minutes for moonrise/moonset, which is plenty for a ticker. Tides come from
NOAA's free predictions service (US coasts only).
"""

import datetime as dt
import json
import math
import urllib.parse
import urllib.request

RAD = math.pi / 180
E = RAD * 23.4397          # tilt of the Earth's axis
J1970, J2000 = 2440588, 2451545


def _days(t):  # days since J2000 for a datetime
    return t.timestamp() / 86400 - 0.5 + J1970 - J2000


def _ra(l, b):
    return math.atan2(math.sin(l) * math.cos(E) - math.tan(b) * math.sin(E), math.cos(l))


def _dec(l, b):
    return math.asin(math.sin(b) * math.cos(E) + math.cos(b) * math.sin(E) * math.sin(l))


def _sun_coords(d):
    m = RAD * (357.5291 + 0.98560028 * d)
    c = RAD * (1.9148 * math.sin(m) + 0.02 * math.sin(2 * m) + 0.0003 * math.sin(3 * m))
    lon = m + c + RAD * 102.9372 + math.pi
    return _dec(lon, 0), _ra(lon, 0)


def _moon_coords(d):
    L = RAD * (218.316 + 13.176396 * d)
    M = RAD * (134.963 + 13.064993 * d)
    F = RAD * (93.272 + 13.229350 * d)
    lon = L + RAD * 6.289 * math.sin(M)
    lat = RAD * 5.128 * math.sin(F)
    dist = 385001 - 20905 * math.cos(M)
    return _dec(lon, lat), _ra(lon, lat), dist


def _moon_altitude(t, lat, lng):
    d = _days(t)
    dec, ra, _ = _moon_coords(d)
    H = RAD * (280.16 + 360.9856235 * d) - RAD * -lng - ra
    phi = RAD * lat
    h = math.asin(math.sin(phi) * math.sin(dec) + math.cos(phi) * math.cos(dec) * math.cos(H))
    hr = max(h, 0)
    return h + 0.0002967 / math.tan(hr + 0.00312536 / (hr + 0.08901179))  # refraction


def moon_illumination(t):
    """(fraction lit 0-1, phase 0-1 where 0 = new, 0.5 = full)"""
    d = _days(t)
    s_dec, s_ra = _sun_coords(d)
    m_dec, m_ra, m_dist = _moon_coords(d)
    sdist = 149598000
    phi = math.acos(math.sin(s_dec) * math.sin(m_dec) +
                    math.cos(s_dec) * math.cos(m_dec) * math.cos(s_ra - m_ra))
    inc = math.atan2(sdist * math.sin(phi), m_dist - sdist * math.cos(phi))
    angle = math.atan2(math.cos(s_dec) * math.sin(s_ra - m_ra),
                       math.sin(s_dec) * math.cos(m_dec) -
                       math.cos(s_dec) * math.sin(m_dec) * math.cos(s_ra - m_ra))
    return (1 + math.cos(inc)) / 2, 0.5 + 0.5 * inc * (-1 if angle < 0 else 1) / math.pi


def moon_times(day_start, lat, lng):
    """Moonrise and moonset during the 24 hours after day_start (an aware
    datetime at local midnight). Either can be None: some days have no
    moonrise or no moonset."""
    hc = 0.133 * RAD
    at = lambda hours: _moon_altitude(day_start + dt.timedelta(hours=hours), lat, lng) - hc  # noqa
    h0 = at(0)
    rise = sett = None
    for i in range(1, 25, 2):
        h1, h2 = at(i), at(i + 1)
        a = (h0 + h2) / 2 - h1
        b = (h2 - h0) / 2
        if a == 0:
            h0 = h2
            continue
        xe = -b / (2 * a)
        ye = (a * xe + b) * xe + h1
        disc = b * b - 4 * a * h1
        roots, x1, x2 = 0, 0, 0
        if disc >= 0:
            dx = math.sqrt(disc) / (abs(a) * 2)
            x1, x2 = xe - dx, xe + dx
            if abs(x1) <= 1:
                roots += 1
            if abs(x2) <= 1:
                roots += 1
            if x1 < -1:
                x1 = x2
        if roots == 1:
            if h0 < 0:
                rise = i + x1
            else:
                sett = i + x1
        elif roots == 2:
            rise = i + (x2 if ye < 0 else x1)
            sett = i + (x1 if ye < 0 else x2)
        if rise is not None and sett is not None:
            break
        h0 = h2
    conv = lambda h: None if h is None else day_start + dt.timedelta(hours=h)  # noqa
    return conv(rise), conv(sett)


def phase_name(p):
    for limit, name in ((0.03, "New moon"), (0.22, "Waxing crescent"), (0.28, "First quarter"),
                        (0.47, "Waxing gibbous"), (0.53, "Full moon"), (0.72, "Waning gibbous"),
                        (0.78, "Last quarter"), (0.97, "Waning crescent")):
        if p < limit:
            return name
    return "New moon"


def next_phase(now, target):
    """Next time the phase passes target (0.5 = full, 1.0 = new)."""
    prev = moon_illumination(now)[1]
    for k in range(1, 35 * 8):
        t = now + dt.timedelta(hours=3 * k)
        p = moon_illumination(t)[1]
        crossed = (prev < target <= p) if target < 1 else (p < prev)  # new moon: phase wraps 1 -> 0
        if crossed:
            return t
        prev = p
    return None


def clock(t):
    return t.strftime("%-I:%M %p") if t else ""


def sun_moon(lat, lng, tz, sunrise_iso, sunset_iso):
    now = dt.datetime.now(tz)
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    lit, phase = moon_illumination(now)
    rise, sett = moon_times(midnight, lat, lng)
    full, new = next_phase(now, 0.5), next_phase(now, 1.0)
    out = {"moonName": phase_name(phase), "moonPhase": round(phase, 3), "moonLit": round(lit * 100),
           "moonRise": clock(rise), "moonSet": clock(sett),
           "nextFull": full.astimezone(tz).strftime("%b %-d") if full else "",
           "nextNew": new.astimezone(tz).strftime("%b %-d") if new else ""}
    try:  # sunrise/sunset as minutes after midnight, for working out day or night
        r = dt.datetime.fromisoformat(sunrise_iso)
        s = dt.datetime.fromisoformat(sunset_iso)
        out["riseMin"], out["setMin"] = r.hour * 60 + r.minute, s.hour * 60 + s.minute
        mins = int((s - r).total_seconds() // 60)
        out["dayLen"] = f"{mins // 60}h {mins % 60:02d}m"
    except (TypeError, ValueError):
        pass
    return out


# ------------------------------------------------------------------ tides ----

NOAA = "https://api.tidesandcurrents.noaa.gov"


def _get(url, params):
    full = url + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(full, headers={"User-Agent": "NewsTicker/1.0 (personal ticker)"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def nearest_station(lat, lng, max_km):
    data = _get(NOAA + "/mdapi/prod/webapi/stations.json", {"type": "tidepredictions"})
    best, best_km = None, max_km
    for s in data.get("stations", []):
        try:
            slat, slng = float(s["lat"]), float(s["lng"])
        except (KeyError, TypeError, ValueError):
            continue
        # distance on a sphere, in km
        a = (math.sin(math.radians(slat - lat) / 2) ** 2 +
             math.cos(math.radians(lat)) * math.cos(math.radians(slat)) *
             math.sin(math.radians(slng - lng) / 2) ** 2)
        km = 6371 * 2 * math.asin(math.sqrt(a))
        if km < best_km:
            best, best_km = s, km
    return (best["id"], best["name"]) if best else (None, None)


def tides(lat, lng, tz, station, units, max_km=60):
    """Next few days of high and low tides, or None (inland, or outside the US)."""
    name = ""
    if station == "auto":
        station, name = nearest_station(lat, lng, max_km)
        if not station:
            return None
    start = dt.datetime.now(tz) - dt.timedelta(hours=12)
    data = _get(NOAA + "/api/prod/datagetter", {
        "product": "predictions", "datum": "MLLW", "station": station, "interval": "hilo",
        "time_zone": "gmt", "units": "metric" if units == "C" else "english", "format": "json",
        "begin_date": start.astimezone(dt.timezone.utc).strftime("%Y%m%d %H:%M"), "range": 72,
        "application": "newsticker"})
    out = []
    for p in data.get("predictions", []):
        t = dt.datetime.strptime(p["t"], "%Y-%m-%d %H:%M").replace(tzinfo=dt.timezone.utc)
        out.append({"t": int(t.timestamp()), "v": round(float(p["v"]), 1),
                    "h": 1 if p.get("type") == "H" else 0})
    if not out:
        return None
    return {"station": name or str(station), "units": "m" if units == "C" else "ft", "list": out}
