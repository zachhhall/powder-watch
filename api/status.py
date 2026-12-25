"""
Powder Watch 3D - Vercel serverless function: GET /api/status

Live lift status for the resorts that Liftie (https://liftie.info, open source) tracks.
Liftie reads each resort's own lift report about once a minute; this caches its answer
on Vercel's edge for 2 minutes. Standard library only.
"""
import datetime
import json
import ssl
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler

# our resort id -> Liftie resort id
LIFTIE = {
    "alta": "alta", "snowbird": "snowbird", "brighton": "brighton", "solitude": "solitude",
    "parkcity": "parkcity", "deervalley": "deer-valley", "snowbasin": "snowbasin",
    "crystal": "crystal-mountain", "stevens": "stevens",
}
UA = "PowderWatch3D/1.0 (personal snow dashboard)"
STATES = ("open", "hold", "scheduled", "closed")


def _ssl_context():
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


SSL_CTX = _ssl_context()


def fetch(slug):
    req = urllib.request.Request(f"https://liftie.info/api/resort/{slug}",
                                 headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=12, context=SSL_CTX) as r:
        d = json.loads(r.read())
    lifts = (d.get("lifts") or {}).get("status") or {}
    counts = {s: 0 for s in STATES}
    for v in lifts.values():
        counts[v if v in counts else "closed"] += 1
    return dict(lifts=lifts, total=len(lifts), **counts)


def get_status():
    out, errors = {}, []
    with ThreadPoolExecutor(len(LIFTIE)) as ex:
        futs = {rid: ex.submit(fetch, slug) for rid, slug in LIFTIE.items()}
    for rid, fu in futs.items():
        try:
            out[rid] = fu.result()
        except Exception as e:
            errors.append(f"{rid}: {e}")
    return dict(fetched=datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
                resorts=out, errors=errors, source="liftie.info")


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        try:
            p = get_status()
            body = json.dumps(p).encode()
            code = 200 if p["resorts"] else 502
            cache = "public, s-maxage=120, stale-while-revalidate=300" if p["resorts"] else "no-store"
        except Exception as e:
            body, code, cache = json.dumps({"error": str(e)}).encode(), 502, "no-store"
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", cache)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
