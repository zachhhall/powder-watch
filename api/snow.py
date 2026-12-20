"""
Powder Watch 3D - Vercel serverless function: GET /api/snow?elev=base|mid|summit

Fetches live snowfall from Open-Meteo for 14 ski areas (Wasatch + Cascades), works out
season / 7d / 3d / 24h totals, the 3- and 7-day forecast, and a "how it skis" estimate.
Responses are cached on Vercel's edge for 5 minutes. Standard library only.
"""
import datetime
import json
import ssl
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler

RESORTS = [
    # id, name, region, lat, lon, base ft, summit ft
    dict(id="alta", n="Alta", r="ut", lat=40.5884, lon=-111.6386, b=8530, s=11068),
    dict(id="snowbird", n="Snowbird", r="ut", lat=40.5810, lon=-111.6570, b=7760, s=11000),
    dict(id="brighton", n="Brighton", r="ut", lat=40.5980, lon=-111.5832, b=8755, s=10500),
    dict(id="solitude", n="Solitude", r="ut", lat=40.6199, lon=-111.5919, b=7988, s=10488),
    dict(id="parkcity", n="Park City", r="ut", lat=40.6514, lon=-111.5080, b=6800, s=10026),
    dict(id="deervalley", n="Deer Valley", r="ut", lat=40.6375, lon=-111.4783, b=6570, s=9570),
    dict(id="snowbasin", n="Snowbasin", r="ut", lat=41.2160, lon=-111.8569, b=6391, s=9350),
    dict(id="powmow", n="Powder Mountain", r="ut", lat=41.3790, lon=-111.7807, b=6900, s=9422),
    dict(id="sundance", n="Sundance", r="ut", lat=40.3934, lon=-111.5884, b=6100, s=8250),
    dict(id="snoqualmie", n="Summit at Snoqualmie", r="wa", lat=47.4245, lon=-121.4136, b=3000, s=5400),
    dict(id="alpental", n="Alpental", r="wa", lat=47.4430, lon=-121.4290, b=3140, s=5420),
    dict(id="baker", n="Mt. Baker", r="wa", lat=48.8570, lon=-121.6650, b=3500, s=5089),
    dict(id="crystal", n="Crystal Mountain", r="wa", lat=46.9350, lon=-121.4745, b=4400, s=7012),
    dict(id="stevens", n="Stevens Pass", r="wa", lat=47.7448, lon=-121.0890, b=4061, s=5845),
]
FORECAST_API = "https://api.open-meteo.com/v1/forecast"
HISTORY_API = "https://historical-forecast-api.open-meteo.com/v1/forecast"
DATA_TTL = 5 * 60  # seconds between live fetches
UA = "PowderWatch3D/1.0 (personal snow dashboard)"


def _ssl_context():
    try:
        import certifi  # optional, fixes missing certificates on some Python installs
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


SSL_CTX = _ssl_context()


def http_get(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=SSL_CTX) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        body = e.read()[:300].decode("utf-8", "replace")
        try:
            body = json.loads(body).get("reason", body)
        except Exception:
            pass
        raise RuntimeError(f"HTTP {e.code} from {urllib.parse.urlparse(url).netloc}: {body}")
    except urllib.error.URLError as e:
        if isinstance(e.reason, ssl.SSLError):
            raise RuntimeError(
                "SSL certificate problem. On a Mac with Python from python.org, run "
                "'Install Certificates.command' in your Python folder (or 'pip3 install certifi'), then try again.")
        raise RuntimeError(f"Network error reaching {urllib.parse.urlparse(url).netloc}: {e.reason}")


def elev_ft(r, mode):
    return r["b"] if mode == "base" else r["s"] if mode == "summit" else round((r["b"] + r["s"]) / 2)


def unit_k(u):
    u = (u or "").lower()
    if u == "m":
        return 39.3701
    if "cm" in u:
        return 1 / 2.54
    if "mm" in u:
        return 1 / 25.4
    if "ft" in u:
        return 12.0
    return 1.0


# ---------------------------------------------------------------- snow feel (how it skis)
COND = {  # class -> label
    "deep": "Deep powder", "powder": "Powder", "wind": "Wind-affected powder", "light": "Light fresh snow",
    "dust": "Fresh dusting on firm snow", "packed": "Packed powder", "firm": "Firm", "icy": "Icy / hardpack",
    "spring": "Soft spring snow", "wet": "Wet / rain on snow",
}


def _density_factor(t):
    """Cold snow is light and skis deeper than its depth; warm snow is dense and skis shallower."""
    return 1.35 if t <= 10 else 1.2 if t <= 18 else 1.05 if t <= 24 else 0.9 if t <= 28 else 0.75 if t <= 31 else 0.55


def _quality(t):
    return ("very light, blower snow" if t < 12 else "light, dry snow" if t < 22 else
            "medium-density snow" if t < 28 else "dense, heavy snow" if t < 32 else "wet snow")


def snow_feel(i, sf, T, W, rain):
    """Estimate how the snow skis right now from the last few days of hourly weather."""
    n = len(sf)

    def rng(a, b):
        return range(max(0, a), min(b, n - 1) + 1)

    feel, wsum, tsum = 0.0, 0.0, 0.0
    for k in rng(i - 71, i):
        if sf[k] <= 0:
            continue
        after = rng(k, i)
        mx_t = max(T[j] for j in after)
        mx_w = max(W[j] for j in after)
        rn = sum(rain[j] for j in after)
        age_f = 1 - 0.45 * (i - k) / 72                      # settles as it ages
        thaw_f = 0.35 if mx_t >= 36 else 0.6 if mx_t >= 33 else 1.0
        wind_f = 1.0 if mx_w < 15 else 0.85 if mx_w < 25 else 0.65 if mx_w < 35 else 0.45
        rain_f = 0.3 if rn > 0.02 else 1.0
        feel += sf[k] * _density_factor(T[k]) * age_f * thaw_f * wind_f * rain_f
        wsum += sf[k]
        tsum += sf[k] * T[k]
    new72 = sum(sf[j] for j in rng(i - 71, i))
    snow_t = tsum / wsum if wsum else None
    t_now = T[i]
    max_t72 = max(T[j] for j in rng(i - 71, i))
    max_w24 = max(W[j] for j in rng(i - 23, i))
    rain96 = sum(rain[j] for j in rng(i - 95, i))
    freeze_thaw, thawed = False, False
    for j in rng(i - 95, i):
        if T[j] >= 34:
            thawed = True
        elif thawed and T[j] <= 28:
            freeze_thaw = True
    since = None  # days since a 24 h period with 2"+ of snow
    for back in range(0, min(i, 24 * 30), 3):
        if sum(sf[j] for j in rng(i - back - 23, i - back)) >= 2:
            since = back / 24
            break
    raining = sum(rain[j] for j in rng(i - 1, i)) > 0.01

    ice = 0.0
    if freeze_thaw:
        ice += 45
    if rain96 >= 0.05:
        ice += 35 + (15 if t_now <= 31 else 0)
    if since is None:
        ice += 25
    elif since > 3:
        ice += min(25, (since - 3) * 4)
    if max_w24 >= 30:
        ice += 15
    ice -= min(60, feel * 6)
    if t_now >= 36:
        ice -= 30
    ice = int(max(0, min(100, round(ice))))

    if raining and t_now > 33:
        cls = "wet"
    elif feel >= 10:
        cls = "deep"
    elif new72 >= 3 and max_w24 >= 30:
        cls = "wind"
    elif feel >= 4:
        cls = "powder"
    elif t_now >= 36:
        cls = "spring"
    elif feel >= 1.5:
        cls = "dust" if ice >= 35 else "light"
    elif ice >= 60:
        cls = "icy"
    elif ice >= 35:
        cls = "firm"
    else:
        cls = "packed"

    why = []
    if new72 >= 0.5:
        why.append(f'{fmt(new72)}" new in the last 72 h, falling at about {round(snow_t)}°F: {_quality(snow_t)}')
    else:
        why.append("Little or no new snow in 72 h" +
                   (f" (last 2\"+ day was {since:.0f} days ago)" if since is not None and since >= 1 else
                    " and none in the last month" if since is None else ""))
    if max_t72 >= 34:
        why.append(f"Warmed to {round(max_t72)}°F in the last 3 days" +
                   (", then refroze: expect a crust" if freeze_thaw and t_now <= 30 else ""))
    else:
        why.append(f"Stayed below freezing (high {round(max_t72)}°F), so the snow stays dry")
    if rain96 >= 0.05:
        why.append(f'{rain96:.2f}" of rain in the last 4 days')
    if max_w24 >= 25:
        why.append(f"Wind up to {round(max_w24)} mph in 24 h: wind-packed or scoured in exposed spots")
    else:
        why.append(f"Light winds (max {round(max_w24)} mph in 24 h)")
    why.append(f"{round(t_now)}°F right now" + (", so the surface is softening" if t_now >= 36 else ""))
    return dict(feel=round(feel, 1), cls=cls, label=COND[cls], ice=ice, why=why)


def _ffill(a, default):
    out, last = [], default
    for v in a:
        last = v if v is not None else last
        out.append(last)
    return out


# ---------------------------------------------------------------- live snow data
_hist_cache = {}


def fetch_region(region, mode):
    lst = [r for r in RESORTS if r["r"] == region]
    elevs = [round(elev_ft(r, mode) * 0.3048) for r in lst]
    coords = dict(latitude=",".join(str(r["lat"]) for r in lst),
                  longitude=",".join(str(r["lon"]) for r in lst),
                  elevation=",".join(str(e) for e in elevs))
    q = dict(coords, hourly="snowfall,snow_depth,temperature_2m,wind_speed_10m,rain", current="temperature_2m,wind_speed_10m,weather_code",
             past_days=92, forecast_days=8, timezone="auto", precipitation_unit="inch",
             temperature_unit="fahrenheit", wind_speed_unit="mph")
    js = json.loads(http_get(FORECAST_API + "?" + urllib.parse.urlencode(q)))
    if isinstance(js, dict):
        js = [js]
    out, hist_need = {}, None
    for r, L in zip(lst, js):
        h = L["hourly"]
        t = h["time"]
        k = unit_k(L.get("hourly_units", {}).get("snowfall"))
        sf = [(v or 0) * k for v in h["snowfall"]]
        cur = (L.get("current", {}).get("time") or t[0])[:13] + ":00"
        if cur in t:
            i = t.index(cur)
        else:
            i = max([j for j, x in enumerate(t) if x <= cur] or [0])

        def s(a, b):
            a, b = max(0, a), min(b, len(sf) - 1)
            return sum(sf[a:b + 1]) if b >= a else 0.0

        y, m = int(t[i][:4]), int(t[i][5:7])
        season_start = f"{y if m >= 8 else y - 1}-10-01"
        si = next((j for j, x in enumerate(t) if x >= season_start), None)
        season = s(si, i) if si is not None and si <= i else 0.0
        if t[0][:10] > season_start:
            end = (datetime.date.fromisoformat(t[0][:10]) - datetime.timedelta(days=1)).isoformat()
            hist_need = (season_start, end)
        days = {}
        for j, x in enumerate(t):
            days[x[:10]] = days.get(x[:10], 0.0) + sf[j]
        keys, today = sorted(days), t[i][:10]
        ti = keys.index(today)
        daily = [dict(d=d, v=round(days[d], 2), f=d > today, t=d == today) for d in keys[max(0, ti - 10):ti + 8]]
        sd = h.get("snow_depth")
        depth = sd[i] * unit_k(L.get("hourly_units", {}).get("snow_depth")) if sd and sd[i] is not None else None
        c = L.get("current", {})
        temps = _ffill(h.get("temperature_2m") or [], 30.0) or [30.0] * len(sf)
        winds = _ffill(h.get("wind_speed_10m") or [], 0.0) or [0.0] * len(sf)
        rk = unit_k(L.get("hourly_units", {}).get("rain"))
        rains = [(v or 0) * rk for v in (h.get("rain") or [0.0] * len(sf))]
        feel = snow_feel(i, sf, temps, winds, rains)
        out[r["id"]] = dict(**feel, season=season, d7=s(i - 167, i), d3=s(i - 71, i), d1=s(i - 23, i),
                            n3=s(i + 1, i + 72), n7=s(i + 1, i + 168), temp=c.get("temperature_2m"),
                            wind=c.get("wind_speed_10m"), wx=c.get("weather_code"), depth=depth, daily=daily,
                            elevFt=elev_ft(r, mode), local=c.get("time"), tz=L.get("timezone_abbreviation"),
                            seasonStart=season_start)
    if hist_need:  # season began more than 92 days ago: add the earlier part from the archive
        key = (region, mode) + hist_need
        try:
            if key not in _hist_cache:
                hq = dict(coords, start_date=hist_need[0], end_date=hist_need[1], daily="snowfall_sum",
                          timezone="auto", precipitation_unit="inch")
                hj = json.loads(http_get(HISTORY_API + "?" + urllib.parse.urlencode(hq)))
                if isinstance(hj, dict):
                    hj = [hj]
                _hist_cache[key] = [sum((v or 0) * unit_k(L.get("daily_units", {}).get("snowfall_sum"))
                                        for v in L["daily"]["snowfall_sum"]) for L in hj]
            for r, extra in zip(lst, _hist_cache[key]):
                out[r["id"]]["season"] += extra
        except Exception as e:
            for r in lst:
                out[r["id"]]["partial"] = True
            print("  (season-total archive unavailable:", e, ")")
    for d in out.values():
        for kk in ("season", "d7", "d3", "d1", "n3", "n7"):
            d[kk] = round(d[kk], 2)
    return out


_data = {}  # mode -> payload
_data_lock = threading.Lock()


def get_snow(mode, force=False, verbose=False):
    with _data_lock:
        cached = _data.get(mode)
        if cached and not force and time.time() - cached["_ts"] < DATA_TTL:
            return cached
        resorts, errors = {}, []
        with ThreadPoolExecutor(2) as ex:  # both regions at once
            futs = {region: ex.submit(fetch_region, region, mode) for region in ("ut", "wa")}
        for region, fu in futs.items():
            try:
                resorts.update(fu.result())
            except Exception as e:
                errors.append(f"{'Utah' if region == 'ut' else 'Washington'}: {e}")
        if not resorts and cached:  # keep showing the last good numbers if a refresh fails
            cached = dict(cached, errors=errors, stale=True)
            _data[mode] = cached
            return cached
        payload = dict(_ts=time.time(), fetched=datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
                       elev=mode, resorts=resorts, errors=errors, ttl=DATA_TTL)
        _data[mode] = payload
        if verbose:
            print_table(payload)
        return payload


def fmt(v):
    if v is None:
        return "-"
    return "0" if v < 0.05 else (f"{v:.1f}" if v < 10 else f"{round(v)}")


def print_table(p):
    print(f"\n  Live snowfall, inches ({p['elev']} elevation) - fetched {p['fetched'][11:16]}")
    print(f"  {'Resort':<22}{'Season':>8}{'7d':>7}{'3d':>7}{'24h':>7}  |{'Next3d':>8}{'Next7d':>8}  |  Feels like")
    for r in RESORTS:
        d = p["resorts"].get(r["id"])
        if not d:
            continue
        print(f"  {r['n']:<22}{fmt(d['season']):>8}{fmt(d['d7']):>7}{fmt(d['d3']):>7}{fmt(d['d1']):>7}  |"
              f"{fmt(d['n3']):>8}{fmt(d['n7']):>8}  |  {d['label']}, {fmt(d['feel'])}\" powder, ice {d['ice']}/100")
    for e in p["errors"]:
        print("  ERROR:", e)
    sys.stdout.flush()


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        mode = qs.get("elev", ["mid"])[0]
        mode = mode if mode in ("base", "mid", "summit") else "mid"
        try:
            p = get_snow(mode)
            body = json.dumps({k: v for k, v in p.items() if k != "_ts"}).encode()
            code = 200 if p["resorts"] else 502
            cache = "public, s-maxage=300, stale-while-revalidate=900" if p["resorts"] and not p["errors"] else "no-store"
        except Exception as e:
            body, code, cache = json.dumps({"error": str(e)}).encode(), 502, "no-store"
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", cache)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
