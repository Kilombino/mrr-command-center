#!/usr/bin/env python3
"""MRR Command Center: local web dashboard for the rental bot and the DATUM gateway.

Serves www/index.html plus a JSON API on the LAN (HTTP Basic auth, password in
config.json "dashboard_password"). Reads the gateway's admin pages (digest auth),
the MRR API (through mrr_bot.py) and controls the systemd timer.
"""
import base64
import hashlib
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import mrr_bot  # noqa: E402
import audit as audit_mod  # noqa: E402
import pyblock as pyb_mod  # noqa: E402
import tickets as tickets_mod  # noqa: E402
import p2hash as p2h_mod  # noqa: E402
import alerts as alerts_mod  # noqa: E402
import autorent as autorent_mod  # noqa: E402
import gateways as gw_mod  # noqa: E402
import detect as detect_mod  # noqa: E402
import earnings as earn_mod  # noqa: E402
import tidehash as tide_mod  # noqa: E402
import webhooks as wh_mod  # noqa: E402

WWW = os.path.join(HERE, "www")
DATA = mrr_bot.DATA_DIR
HISTORY_PATH = os.path.join(DATA, "history.json")
# Packaged for Umbrel or StartOS (MRR_PACKAGED=1): no systemd to read or drive, the
# dashboard password and the DATUM gateway come from the platform (env below), and
# the MRR API key is linked from the dashboard itself after signing in.
PACKAGED = os.environ.get("MRR_PACKAGED", "") not in ("", "0", "false")
NO_KEY = "aún no hay clave API de MRR: vincúlala en la tarjeta Clave API de MRR"
# 1.7.0: MRR_PASSWORD_HINT may name the platform; the sign-in page translates these
PASSWORD_HINTS = {
    "umbrel": "La contraseña está en umbrelOS: clic derecho en el icono de la app, Mostrar credenciales.",
    "startos": "La contraseña está en StartOS: Acciones, Mostrar contraseña.",
}
GATEWAY = {"url": "http://127.0.0.1:7158", "user": "oracle", "password": ""}
DASH_DEFAULTS = {
    "dashboard_port": 7160,
    "dashboard_password": "",
    "own_addresses": [],
    "gateway": GATEWAY,
    "datum_service": "datum-convoy.service",   # unit whose journal is shown in the dashboard
    "datum_service_scope": "user",             # "user" (systemctl --user) or "system"
    "read_only": False,                        # true: the dashboard never spends or touches the bot
    "bot_ui": False,                           # true: show the upstream bot's controls, history and log
    "rent_address": "",                        # payout address for rentals made here ("" = the profile's)
    "coin_label": "BTC",                       # how the dashboard names MRR's currency...
    "unit_label": "sats",                      # ...and its hundred-millionth
    # optional second unit for prices: {"label": "...", "url": "...", "path": "a.b", "invert": false}
    # the JSON value at `path` is how many of that coin one MRR coin buys (invert: the reverse)
    "alt_price": {},
    # rentals that reach the gateway from other markets, told apart by a substring of the
    # worker, user agent, reverse DNS or stratum user (case-insensitive). Shown as "detected".
    # your own miners, never shown as a rental even when they arrive through a market's proxy
    # (a rig you list on PyBLØCK market comes back to your gateway when nobody rents it):
    # "worker" or "address.worker" (exact), and user agent substrings
    "own_workers": [],
    "own_user_agents": [],
    "other_sources": [
        {"name": "p2phash", "match": ["p2phash"]},
        {"name": "TideHash", "match": ["tidehash"]},
        {"name": "RouteHash", "match": ["routehash"]},
    ],
}
EDITABLE_KNOBS = {
    "reserve_btc": float, "max_spend_per_run_btc": float, "max_concurrent_rentals": int,
    "max_hours": float, "min_hours": float, "min_rpi": float, "min_perf_ratio": float,
    "max_price_premium": float, "price_tolerance": float, "extend_window_hours": float,
    "fee_rate": float, "allow_new_rigs": bool, "excluded_regions": list, "excluded_rigs": list,
}
MRR_CACHE_TTL = 30
GATEWAY_POLL = 10
HISTORY_MAX = 24 * 3600 // GATEWAY_POLL

lock = threading.Lock()
SESSIONS = {}
AUDIT = [None]            # audit.Audit instance when enabled
AUDIT_PREFIX = ["mrr"]
PYB = [None]              # pyblock.PyBlock instance when enabled
PYB_PREFIX = ["pyb"]
P2H = [None]              # p2hash.P2Hash instance when enabled
P2H_PREFIX = ["p2h"]
ALERT = [None]            # alerts.PriceAlert (price alerts by Nostr DM)
AUTORENT = [None]         # autorent.AutoRent (automatic rentals, 1.6.5)
WEBHOOKS = [None]         # webhooks.Webhooks (1.7.8): every notice also to the webhooks set up
MARKET_FRESH = threading.Event()   # set on every fresh MRR listing; the automatic rentals wake on it
LOGIN_HTML = """<!doctype html><html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>MRR Command Center</title><link rel="icon" href="/favicon.png"><script src="/i18n.js"></script>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Orbitron:wght@700;900&family=Rajdhani:wght@500;600&family=JetBrains+Mono&display=swap">
<style>body{margin:0;min-height:100vh;display:grid;place-items:center;color:#dfe7f5;font:16px Rajdhani,system-ui,sans-serif;background:#05070d;
background-image:radial-gradient(900px 500px at 15% -10%,rgba(247,147,26,.18),transparent 60%),radial-gradient(800px 500px at 90% 10%,rgba(25,215,255,.15),transparent 60%),linear-gradient(rgba(25,215,255,.05) 1px,transparent 1px),linear-gradient(90deg,rgba(25,215,255,.05) 1px,transparent 1px);background-size:auto,auto,42px 42px,42px 42px}
form{position:relative;background:rgba(12,17,30,.9);border:1px solid #2a3b5e;padding:30px 32px;width:min(380px,92vw);clip-path:polygon(16px 0,100% 0,100% calc(100% - 16px),calc(100% - 16px) 100%,0 100%,0 16px);box-shadow:0 0 40px rgba(25,215,255,.12)}
form::before{content:"";position:absolute;left:0;top:0;width:100%;height:1px;background:linear-gradient(90deg,#f7931a,transparent 60%)}
h1{font:700 16px Orbitron,sans-serif;letter-spacing:2.5px;text-transform:uppercase;margin:0 0 6px}h1 span{color:#f7931a;text-shadow:0 0 14px rgba(247,147,26,.6)}
p{color:#7f8db0;margin:0 0 18px;font-size:12px;letter-spacing:2px;text-transform:uppercase}
input{width:100%;box-sizing:border-box;padding:11px;border:1px solid #2a3b5e;background:#080c15;color:#dfe7f5;font:15px "JetBrains Mono",monospace;margin-bottom:14px;outline:none}input:focus{border-color:#19d7ff;box-shadow:0 0 10px rgba(25,215,255,.3)}
button{width:100%;padding:11px;border:0;background:linear-gradient(135deg,#f7931a,#d9780e);color:#140a00;font:700 13px Rajdhani,sans-serif;letter-spacing:2px;text-transform:uppercase;cursor:pointer;clip-path:polygon(8px 0,100% 0,calc(100% - 8px) 100%,0 100%)}button:hover{box-shadow:0 0 18px rgba(247,147,26,.55)}
.err{color:#ff3b5c;font-size:13px;margin-bottom:10px;min-height:1em}
.cover{display:block;width:72%;margin:0 auto 18px;border-radius:50%;box-shadow:0 0 40px rgba(25,215,255,.35),0 0 60px rgba(247,147,26,.25)}</style></head>
<body><form method="post" action="/login"><img class="cover" src="/img/cover.jpg" alt=""><h1>MRR <span>Command Center</span></h1><p>Blake2B &middot; DATUM gateway &middot; alquileres</p>
<div class="err">{{msg}}</div><input type="password" name="password" placeholder="contrase&ntilde;a del dashboard" autofocus autocomplete="current-password"><button type="submit">Entrar</button></form><script>I18N.start()</script></body></html>"""
I18N_RE = re.compile(r"^/i18n/([a-z]{2})\.(js|json)$")
STATIC = {"/i18n.js": ("i18n.js", "application/javascript; charset=utf-8"),
          "/img/cover.jpg": ("img/cover.jpg", "image/jpeg"), "/img/logo-96.png": ("img/logo-96.png", "image/png"),
          "/img/logo-192.png": ("img/logo-192.png", "image/png"), "/favicon.png": ("img/favicon.png", "image/png")}
cache = {"mrr": {"at": 0, "data": None, "error": None}, "gateway": {"at": 0, "data": None, "error": None},
         "gw": {}}     # the other gateways (1.6.0): {key: {"at", "data", "error"}}
history = []           # [{"t": epoch, "th": total_th, "clients": n}]
xhistory = {}          # the other gateways' history, by gateway key (same shape, same "t" as history)
rdns_cache = {}


# ----------------------------------------------------------------------------- config
def datum_conf_gateway():
    """The DATUM gateway's API from its own config file (MRR_DATUM_CONFIG), as the
    packaged apps mount it read-only: its port and admin password, so nobody has to
    copy them across. None when there is no such file."""
    path = os.environ.get("MRR_DATUM_CONFIG")
    if not path or not os.path.isfile(path):
        return None
    try:
        with open(path) as f:
            api = (json.load(f).get("api") or {})
    except (OSError, ValueError):
        return None
    host = os.environ.get("MRR_GATEWAY_HOST") or "127.0.0.1"
    return {"url": f"http://{host}:{int(api.get('listen_port') or 7152)}", "user": "admin",
            "password": str(api.get("admin_password") or "")}


def cfg():
    c = mrr_bot.load_config()
    for k, v in DASH_DEFAULTS.items():
        c.setdefault(k, v)
    # The platform's settings win over the file: the password Umbrel/StartOS show the
    # user, and the gateway the app is wired to.
    if os.environ.get("MRR_DASHBOARD_PASSWORD"):
        c["dashboard_password"] = os.environ["MRR_DASHBOARD_PASSWORD"]
    if os.environ.get("MRR_PORT"):
        c["dashboard_port"] = int(os.environ["MRR_PORT"])
    g = datum_conf_gateway()
    if os.environ.get("MRR_GATEWAY_URL"):
        g = dict(g or {"user": "admin", "password": ""}, url=os.environ["MRR_GATEWAY_URL"])
    if os.environ.get("MRR_GATEWAY_PASSWORD"):
        g = dict(g or {"url": GATEWAY["url"], "user": "admin"}, password=os.environ["MRR_GATEWAY_PASSWORD"])
    if g:
        c["gateway"] = g
    # PyBLØCK: the public stratum of the user's DATUM and an optional payout address,
    # set from the dashboard (config.json) or, as defaults, by the platform.
    pyb = dict(c.get("pyblock") or {})
    gw_env = parse_hostport(os.environ.get("MRR_PYBLOCK_GATEWAY", ""))
    if gw_env and not (pyb.get("gateway") or {}).get("host"):
        pyb["gateway"] = gw_env
    if os.environ.get("MRR_PYBLOCK_ADDRESS", "").strip() and not (pyb.get("address") or "").strip():
        pyb["address"] = os.environ["MRR_PYBLOCK_ADDRESS"].strip()
    if pyb:
        c["pyblock"] = pyb
    if PACKAGED:
        c["bot_ui"] = False
        c["datum_service"] = ""
    return c


parse_hostport = pyb_mod.parse_hostport     # 'host:port' -> {"host", "port"} or None


def set_pyblock(gateway, address):
    """Save PyBLØCK's payout address ("" = default) and, when `gateway` is given, make that
    host:port the active stratum, keeping it with the saved ones ("" clears the active one;
    the saved list stays). The dropdown of saved stratums uses /api/pyblock/gateways."""
    address = (address or "").strip()
    if address and not pyb_mod.ADDRESS_RE.match(address):
        raise RuntimeError("esa dirección de cobro no parece una dirección bitcoin válida")
    if gateway is not None and (gateway or "").strip():
        try:
            pyb_mod.check_gateway(gateway)
        except ValueError as e:
            raise RuntimeError(str(e))
    def upd(raw):
        p = raw.setdefault("pyblock", {})
        if gateway is not None:
            g = (gateway or "").strip()
            if g:
                pyb_mod.edit_gateways(raw, "add", g)
                pyb_mod.edit_gateways(raw, "use", g)
            else:
                p["gateway"] = {"host": "", "port": 0}
        p["address"] = address
    write_raw(upd)
    return setup_view()


def write_raw(update):
    """Apply update(raw) to config.json and write it back, private to this user."""
    with open(mrr_bot.CONFIG_PATH) as f:
        raw = json.load(f)
    update(raw)
    tmp = mrr_bot.CONFIG_PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(raw, f, indent=1)
    os.chmod(tmp, 0o600)
    os.replace(tmp, mrr_bot.CONFIG_PATH)
    return raw


def ensure_dashboard_config():
    if not os.path.exists(mrr_bot.CONFIG_PATH):
        # First start of a packaged app: an empty config. The API key is linked from
        # the dashboard, the rest are the defaults until the user changes them.
        os.makedirs(os.path.dirname(mrr_bot.CONFIG_PATH), exist_ok=True)
        with open(mrr_bot.CONFIG_PATH, "w") as f:
            json.dump({"api_key": "", "api_secret": "", "read_only": False, "bot_ui": False,
                       "audit": {"enabled": True, "assign_workers": True}}, f, indent=1)
        os.chmod(mrr_bot.CONFIG_PATH, 0o600)
    with open(mrr_bot.CONFIG_PATH) as f:
        raw = json.load(f)
    changed = False
    if not raw.get("dashboard_password"):
        raw["dashboard_password"] = secrets.token_urlsafe(12)
        changed = True
    raw.setdefault("dashboard_port", 7160)
    raw.setdefault("own_addresses", [])
    raw.setdefault("gateway", dict(GATEWAY))
    raw.setdefault("datum_service", DASH_DEFAULTS["datum_service"])
    if changed or "dashboard_port" not in raw:
        with open(mrr_bot.CONFIG_PATH, "w") as f:
            json.dump(raw, f, indent=1)
    return raw


def write_knobs(updates):
    with open(mrr_bot.CONFIG_PATH) as f:
        raw = json.load(f)
    applied = {}
    for k, v in updates.items():
        if k not in EDITABLE_KNOBS:
            continue
        typ = EDITABLE_KNOBS[k]
        try:
            if typ is bool:
                v = bool(v) if not isinstance(v, str) else v.lower() in ("1", "true", "yes", "on")
            elif typ is list:
                v = [str(x).strip() for x in (v if isinstance(v, list) else str(v).split(",")) if str(x).strip()]
            else:
                v = typ(v)
        except (TypeError, ValueError):
            continue
        if typ is float and v < 0:
            continue
        raw[k] = v
        applied[k] = v
    with open(mrr_bot.CONFIG_PATH, "w") as f:
        json.dump(raw, f, indent=1)
    return applied


# ----------------------------------------------------------------------------- gateway
def _digest_header(g, method, path, challenge, nc):
    """RFC 7616 digest Authorization for the gateway (MD5 or SHA-256, qop=auth).

    Hand-rolled instead of urllib's HTTPDigestAuthHandler: some DATUM builds
    announce algorithm=sha-256 in lower case, which urllib rejects, and even
    with the name upper-cased its handler is refused by those builds while
    this exact computation (and curl --digest) is accepted.
    """
    ch = {k: (a or b) for k, a, b in re.findall(r'(\w+)=(?:"([^"]*)"|([^,\s]+))', challenge)}
    alg = (ch.get("algorithm") or "MD5").upper()
    if alg == "SHA-256":
        H = lambda x: hashlib.sha256(x.encode()).hexdigest()
    elif alg == "MD5":
        H = lambda x: hashlib.md5(x.encode()).hexdigest()
    else:
        raise RuntimeError(f"unsupported digest algorithm {alg!r}")
    cnonce = secrets.token_hex(8)
    ncv = f"{nc:08x}"
    ha1 = H(f"{g['user']}:{ch.get('realm', '')}:{g['password']}")
    ha2 = H(f"{method}:{path}")
    resp = H(f"{ha1}:{ch.get('nonce', '')}:{ncv}:{cnonce}:auth:{ha2}")
    hdr = (f'Digest username="{g["user"]}", realm="{ch.get("realm", "")}", '
           f'nonce="{ch.get("nonce", "")}", uri="{path}", response="{resp}", '
           f'algorithm={alg}, qop=auth, nc={ncv}, cnonce="{cnonce}"')
    if "opaque" in ch:
        hdr += f', opaque="{ch["opaque"]}"'
    return hdr


def gateway_request(c, path, data=None, headers=None):
    """GET (or POST with data) on the gateway with digest auth; returns (status, body)."""
    g = c["gateway"]
    url = g["url"] + path
    method = "POST" if data is not None else "GET"
    hdrs = dict(headers or {})
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=hdrs, method=method),
                                    timeout=8) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        challenge = e.headers.get("WWW-Authenticate", "")
        if e.code != 401 or not challenge.lower().startswith("digest"):
            raise
    hdrs["Authorization"] = _digest_header(g, method, urllib.parse.urlsplit(url).path or "/", challenge, 1)
    with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=hdrs, method=method),
                                timeout=8) as r:
        return r.status, r.read()


def gateway_get(c, path):
    return gateway_request(c, path)[1].decode(errors="replace")


def gateway_post_cmd(c, payload):
    page = gateway_get(c, "/clients")
    m = re.search(r"data\.csrf = '([0-9a-f]+)'", page)
    if not m:
        raise RuntimeError("csrf token not found on gateway page")
    payload = dict(payload, csrf=m.group(1))
    return gateway_request(c, "/cmd", data=json.dumps(payload).encode(),
                           headers={"Content-Type": "application/json"})[0]


def strip_tags(s):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", s)).strip()


HASH_UNITS = {"h": 1e-12, "kh": 1e-9, "mh": 1e-6, "gh": 1e-3, "th": 1.0, "ph": 1e3, "eh": 1e6}


def parse_hashrate_th(s):
    m = re.match(r"([\d.]+)\s*([KMGTPE]?)h/s", s.strip(), re.I)
    if not m:
        return 0.0
    return float(m.group(1)) * HASH_UNITS.get((m.group(2) + "h").lower(), 1.0)


def rdns(ip):
    if ip in rdns_cache:
        return rdns_cache[ip]
    try:
        name = socket.gethostbyaddr(ip)[0]
    except (socket.herror, socket.gaierror, OSError):
        name = ""
    rdns_cache[ip] = name
    return name


def classify_source(entry, sources):
    """Label of the first configured other source whose substring is in the connection's
    worker, user agent, reverse DNS or stratum user ("" if none)."""
    hay = " ".join(str(entry.get(k) or "") for k in ("worker", "useragent", "host", "user")).lower()
    for src in sources or []:
        for m in src.get("match") or []:
            if m and str(m).lower() in hay:
                return f"{src.get('name') or m} rental"
    return ""


def is_own_miner(entry, own_workers, own_uas):
    user, worker = str(entry.get("user") or ""), str(entry.get("worker") or "")
    for w in own_workers or []:
        w = str(w).strip()
        if w and ((("." in w) and user == w) or (("." not in w) and worker == w)):
            return True
    ua = str(entry.get("useragent") or "").lower()
    return any(u and str(u).lower() in ua for u in own_uas or [])


def classify_host(name, ip):
    if "miningrigrentals" in name:
        return "MRR proxy"
    if "pyblock" in name or "anteldata" in name:
        return "PyBLOCK rental"
    if ip.startswith(("192.168.", "10.", "127.")):
        return "LAN"
    return ""


def parse_clients(html, own_addresses, sources=None, own_workers=None, own_uas=None):
    rows = re.findall(r"<TR>(.*?)</TR>", html, re.S)
    clients = []
    for row in rows:
        cells = re.findall(r"<TD>(.*?)</TD>", row, re.S)
        if len(cells) < 2 or "TID/CID" in cells[0]:
            continue
        tid_cid, rem = strip_tags(cells[0]), strip_tags(cells[1]).replace("::ffff:", "")
        kick = re.search(r"tid:(\d+),cid:(\d+),t:(\d+),id:(\d+)", row)
        entry = {"tid_cid": tid_cid, "ip": rem, "host": rdns(rem), "subscribed": False,
                 "kick": {"tid": int(kick.group(1)), "cid": int(kick.group(2))} if kick else None,
                 # unique per connection (thread, client slot, connect time, id): tells reconnections apart
                 "skey": "_".join(kick.groups()) if kick else None}
        entry["label"] = classify_host(entry["host"], rem)
        if len(cells) < 9 or "Not Subscribed" in cells[2]:
            clients.append(entry)
            continue
        user = strip_tags(cells[2])
        addr, _, worker = user.partition(".")
        subbed = strip_tags(cells[3])
        sid = re.search(r"([0-9a-f]{8})", subbed)
        acc = re.match(r"([\d.]+[KMGTPE]?)\s*\((\d+)\)", strip_tags(cells[6]))
        rej = re.match(r"([\d.]+[KMGTPE]?)\s*\((\d+)\)\s*([\d.]+)%", strip_tags(cells[7]))
        hr = strip_tags(cells[8])
        hr_m = re.match(r"(.*?h/s)\s*\(([\d.]+)s\)", hr, re.I)
        # (1.7.8: also mrr<id>-<thread> and the like, from MRR's {#rnid}-{#tnid} worker variables)
        if not entry["label"] and re.fullmatch(re.escape(AUDIT_PREFIX[0]) + r"\d+(?:[-_][0-9A-Za-z_-]*)?", worker or ""):
            entry["label"] = "MRR proxy"   # worker given by the audit; the proxies' rDNS is not always set
        if not entry["label"] and re.fullmatch(re.escape(PYB_PREFIX[0]) + r"[0-9a-f]{6}", worker or ""):
            entry["label"] = "PyBLOCK rental"   # worker given to PyBLØCK orders made here
        if re.fullmatch(re.escape(P2H_PREFIX[0]) + r"[0-9a-f]{6}", worker or ""):
            entry["label"] = "P2Hash rental"    # worker given to P2Hash rentals made here
        entry.update({
            "subscribed": True, "user": user, "address": addr, "worker": worker,
            "own": (addr in own_addresses) if own_addresses else None,
            "session": sid.group(1) if sid else "", "subbed_s": float(re.search(r"([\d.]+)s", subbed).group(1)) if re.search(r"([\d.]+)s", subbed) else None,
            "last_accepted": strip_tags(cells[4]), "vdiff": strip_tags(cells[5]),
            "diff_accepted": acc.group(1) if acc else "", "shares_accepted": int(acc.group(2)) if acc else 0,
            "diff_rejected": rej.group(1) if rej else "", "shares_rejected": int(rej.group(2)) if rej else 0,
            "reject_pct": float(rej.group(3)) if rej else 0.0,
            "hashrate": hr_m.group(1) if hr_m else hr, "hashrate_th": parse_hashrate_th(hr_m.group(1) if hr_m else hr),
            "hashrate_age_s": float(hr_m.group(2)) if hr_m else None,
            "coinbase": strip_tags(cells[9]) if len(cells) > 9 else "",
            "useragent": strip_tags(cells[10]) if len(cells) > 10 else "",
        })
        if is_own_miner(entry, own_workers, own_uas):
            entry.update(own_miner=True, own=True, label="tu minero")   # never a rental
            clients.append(entry)
            continue
        if not entry["label"] or entry["label"] == "LAN":
            entry["label"] = classify_source(entry, sources) or entry["label"]
        if not entry["label"] and "pyblock" in entry["useragent"].lower():
            entry["label"] = "PyBLOCK rental"   # PyBLØCK market's proxy (user agent pyblock-market/…)
        clients.append(entry)
    return clients


def parse_status(html):
    text = re.sub(r"<[^>]+>", "\n", html)
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    out = {}
    for i, l in enumerate(lines):
        if l.endswith(":") and i + 1 < len(lines) and not lines[i + 1].endswith(":"):
            out[l[:-1]] = lines[i + 1]
    wanted = {
        "Status": "status", "Pool Host": "pool_host", "Pool Tag": "pool_tag", "Pool Current MinDiff": "pool_mindiff",
        "Pool Shares Accepted": "pool_shares_accepted", "Pool Shares Rejected": "pool_shares_rejected",
        "Local Shares Accepted": "local_shares_accepted", "Local Shares Rejected": "local_shares_rejected",
        "Process uptime": "uptime", "Total Connections": "connections", "Total Work Subscriptions": "subscriptions",
        "Estimated Hashrate": "hashrate", "Block Height": "block_height", "Block Value": "block_value",
        "Job ID": "job_id", "Txn Count": "txn_count",
    }
    return {v: out.get(k, "") for k, v in wanted.items()}


def read_gateway(c, key=gw_mod.MAIN):
    """One read of a gateway's status page: its clients (each tagged with the gateway's key)
    and status. Raises when the page does not answer."""
    clients = parse_clients(gateway_get(c, "/clients"), c["own_addresses"], c.get("other_sources"),
                            c.get("own_workers"), c.get("own_user_agents"))
    for cl in clients:
        cl["gw"] = key
    status = parse_status(gateway_get(c, "/"))
    total = sum(x.get("hashrate_th", 0) for x in clients)
    subs = [x for x in clients if x["subscribed"]]
    return {"ok": True, "status": status, "clients": clients, "total_th": total,
            "subscribed": len(subs), "foreign": sum(1 for x in subs if x.get("own") is False),
            "at": time.time()}


def audit_rows(clients, key):
    """The clients as the audit stores them: another gateway's connections get its key in front
    of theirs, so two gateways' connection ids never mix. Workers stay as they are, so a
    rental is measured on whichever gateway its miners reach."""
    if key == gw_mod.MAIN:
        return clients
    return [dict(cl, skey=f"{key}|{cl['skey']}") if cl.get("skey") else cl for cl in clients]


def poll_gateway():
    c = cfg()
    t = int(time.time())
    try:
        data = read_gateway(c)
        err = None
    except Exception as e:
        data, err = None, str(e)
    if data and AUDIT[0]:
        try:
            AUDIT[0].record(data["clients"], GATEWAY_POLL)
        except Exception as e:
            mrr_bot.log_once("audit record failed", e)
    with lock:
        cache["gateway"] = {"at": time.time(), "data": data, "error": err}
        if data:
            history.append({"t": t, "th": round(data["total_th"], 3), "clients": data["subscribed"]})
            del history[:-HISTORY_MAX]


def poll_others(c, t):
    """Read the other gateways that have a status page (a second DATUM, PATUM's gateways)."""
    try:
        lst = gw_mod.extra(gw_mod.listing(c))
    except Exception as e:
        mrr_bot.log_once("gateways listing failed", e)
        return
    for g in lst:
        k = g["key"]
        try:
            data = read_gateway(gw_mod.with_api(c, g), k)
            err = None
        except Exception as e:
            data, err = None, str(e)
        if data and AUDIT[0]:
            try:
                AUDIT[0].record(audit_rows(data["clients"], k), GATEWAY_POLL)
            except Exception as e:
                mrr_bot.log_once(f"audit record failed ({k})", e)
        with lock:
            cache["gw"][k] = {"at": time.time(), "data": data, "error": err}
            if data:
                h = xhistory.setdefault(k, [])
                h.append({"t": t, "th": round(data["total_th"], 3), "clients": data["subscribed"]})
                del h[:-HISTORY_MAX]
    keep = {g["key"] for g in lst}
    with lock:
        for k in [k for k in cache["gw"] if k not in keep]:
            del cache["gw"][k]           # removed, or its status page taken off


def others_loop():
    """The other gateways, read in their own loop: one whose page does not answer (two reads
    of up to 8 s each) never slows down the main gateway's reads or the audit's samples."""
    while True:
        try:
            poll_others(cfg(), int(time.time()))
        except Exception as e:      # never take the dashboard down
            mrr_bot.log_once("other gateways failed", e)
        time.sleep(GATEWAY_POLL)


def gateway_loop():
    n = 0
    while True:
        poll_gateway()
        n += 1
        if n % 30 == 0:
            save_history()
        time.sleep(GATEWAY_POLL)


def xhistory_path():
    return os.path.join(os.path.dirname(HISTORY_PATH), "history_gw.json")


def save_history():
    with lock:
        snap = list(history)
        xsnap = {k: list(v) for k, v in xhistory.items()}
    for path, obj in ((HISTORY_PATH, snap), (xhistory_path(), xsnap)):
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(obj, f)
        os.replace(tmp, path)


def load_history():
    if os.path.exists(HISTORY_PATH):
        try:
            with open(HISTORY_PATH) as f:
                history.extend(json.load(f)[-HISTORY_MAX:])
        except (ValueError, OSError):
            pass
    if os.path.exists(xhistory_path()):
        try:
            with open(xhistory_path()) as f:
                for k, v in (json.load(f) or {}).items():
                    xhistory[str(k)] = list(v)[-HISTORY_MAX:]
        except (ValueError, OSError, AttributeError):
            pass


# ----------------------------------------------------------------------------- MRR
def mrr_api(c):
    if not (c.get("api_key") and c.get("api_secret")):
        raise RuntimeError(NO_KEY)
    return mrr_bot.MRR(c, mrr_bot.load_state())


# ----------------------------------------------------------------------------- MRR API key
def key_hint(key):
    key = key or ""
    return f"{key[:4]}…{key[-4:]}" if len(key) > 8 else ""


def setup_view():
    c = cfg()
    perms = c.get("api_permissions") or {}
    with lock:
        gw = cache["gateway"]
    return {"linked": bool(c.get("api_key") and c.get("api_secret")), "key_hint": key_hint(c.get("api_key")),
            "username": c.get("api_username") or "", "permissions": perms,
            "can_rent": str(perms.get("rent", "")).lower() == "yes",
            "profile_id": c.get("profile_id"), "packaged": PACKAGED,
            "gateway": {"url": c["gateway"]["url"], "ok": bool(gw.get("data")), "error": gw.get("error")},
            "pyblock": pyblock_setup(c)}


def pyblock_setup(c):
    p = pyb_mod.settings(c)
    g = p["gateway"]
    return {"enabled": bool(p.get("enabled", True)),
            "gateway": f"{g['host']}:{int(g['port'] or 0)}" if g.get("host") else "",
            "backup": pyb_mod.hostport(p.get("backup") or {}),
            "gateways": pyb_mod.public_gateways(p["gateways"]),
            "address": (p.get("address") or "").strip()}


def link_key(key, secret):
    """Check a key with MRR before keeping it: it must sign in, and it must not be able
    to withdraw. Kept only in config.json (mode 600), never shown again in full."""
    key, secret = (key or "").strip(), (secret or "").strip()
    if not re.fullmatch(r"[0-9a-fA-F]{32,128}", key) or not re.fullmatch(r"[0-9a-fA-F]{32,128}", secret):
        raise RuntimeError("pega la Key y el Secret tal como los muestra MRR (letras a-f y números)")
    api = mrr_bot.MRR({"api_key": key, "api_secret": secret}, mrr_bot.load_state())
    who = api.call("GET", "/whoami")
    mrr_bot.save_state(api.state)
    if not who.get("authed"):
        raise RuntimeError("MRR no ha aceptado esta Key y este Secret")
    perms = {k: str(v).lower() for k, v in (who.get("permissions") or {}).items()}
    if perms.get("withdraw") == "yes":
        raise RuntimeError("esta clave puede RETIRAR tu saldo de MRR: crea una con Withdraw en No o Read."
                           " El panel nunca retira, así que no guarda una clave que pueda")
    def upd(raw):
        raw.update(api_key=key, api_secret=secret, api_permissions=perms, api_username=who.get("username") or "")
    write_raw(upd)
    with lock:
        cache["mrr"] = {"at": 0, "data": None, "error": None}
    with _slow_lock:
        _slow.clear()
    return setup_view()


def unlink_key():
    def upd(raw):
        for k in ("api_key", "api_secret", "api_permissions", "api_username"):
            raw.pop(k, None)
        raw["api_key"] = raw["api_secret"] = ""
    write_raw(upd)
    with lock:
        cache["mrr"] = {"at": 0, "data": None, "error": None}
    with _slow_lock:
        _slow.clear()
    return setup_view()


def pool_profiles():
    """The account's pool profiles, each with where it mines ("pool" host:port) and which of
    your gateways that is ("gw"; None when its port matches no saved gateway)."""
    c = cfg()
    api = mrr_api(c)
    lst = gw_mod.listing(c)
    try:
        rows = api.call("GET", "/account/profile")
        out = []
        for p in rows or []:
            algo = (p.get("algo") or {}).get("name") if isinstance(p.get("algo"), dict) else p.get("algo")
            ok = (algo or "").lower() == c["algo"].lower()
            out.append(dict({"id": int(p["id"]), "name": p.get("name") or "", "algo": algo or "", "matches": ok},
                            **(profile_gateway(api, p, lst) if ok else {"pool": "", "gw": None})))
    finally:
        mrr_bot.save_state(api.state)
    return {"profiles": out, "profile_id": c.get("profile_id")}


def set_profile(pid):
    """Rentals made here go to this profile. Its gateway becomes the one PyBLØCK and P2Hash
    orders use too, when it is a saved one: choosing the PATUM profile moves everything there."""
    pid = int(pid)
    prof = next((p for p in pool_profiles()["profiles"] if p["id"] == pid), None)
    if not prof:
        raise RuntimeError("ese perfil de pool no está en tu cuenta de MRR")
    lst = gw_mod.listing(cfg())
    g = next((x for x in lst if x["key"] == prof.get("gw") and x["hostport"]), None)

    def upd(raw):
        raw["profile_id"] = pid
        if g:
            pyb_mod.edit_gateways(raw, "use", g["hostport"])
    write_raw(upd)
    return dict(setup_view(), profile_pool=prof.get("pool") or "", profile_gw=prof.get("gw"),
                profile_warn=prof.get("warn"))


BALANCE_TTL = 300        # s: the balance only changes when we rent, extend or deposit (those force a read)
ALGO_TTL = 120           # s: MRR's market summary (last_10 price, free rigs)
_slow = {}
_slow_lock = threading.Lock()


def slow_read(name, ttl, fn, force=False):
    """`fn()` at most every `ttl` seconds; on an error the last good value is kept (if any)."""
    with _slow_lock:
        hit = _slow.get(name)
    if hit and not force and time.time() - hit[0] < ttl:
        return hit[1]
    try:
        v = fn()
    except Exception:
        if hit:
            return hit[1]
        raise
    with _slow_lock:
        _slow[name] = (time.time(), v)
    return v


def mrr_balance(api, c, force=False):
    return slow_read("balance", BALANCE_TTL, lambda: api.balance(c["currency"]), force)


def mrr_algo_stats(api, c):
    return slow_read("algo", ALGO_TTL, lambda: api.algo_stats(c["algo"])["stats"])


def rental_complete(r):
    """True when an entry of MRR's rental list already has what the overview shows (since 2.0:
    the list carries the same rig, hashrate, price and times as /rental/<id>)."""
    return (isinstance(r.get("rig"), dict) and isinstance(r.get("hashrate"), dict)
            and isinstance(r.get("price"), dict) and bool(r.get("start")) and bool(r.get("end"))
            and "advertised" in r["hashrate"])


def mrr_overview(force=False):
    with lock:
        ent = cache["mrr"]
        if not force and ent["data"] and time.time() - ent["at"] < MRR_CACHE_TTL:
            return ent["data"], ent["error"]
    c = cfg()
    try:
        api = mrr_api(c)
        confirmed, unconfirmed = mrr_balance(api, c, force)
        stats = mrr_algo_stats(api, c)
        rentals = []
        for r in api.active_rentals():
            d = r
            if not rental_complete(r):      # one call per rental only when the list falls short
                try:
                    d = api.rental(r["id"])
                except RuntimeError:
                    d = r
            left = mrr_bot.rental_remaining_hours(d)
            length = float(d.get("length") or 0)
            avg = (d.get("hashrate") or {}).get("average") or {}
            rentals.append({
                "id": d["id"], "rig_id": d["rig"]["id"], "rig_name": d["rig"]["name"], "region": d["rig"].get("region"),
                "rpi": d["rig"].get("rpi"), "advertised": d["hashrate"]["advertised"]["nice"],
                "advertised_th": mrr_bot.to_th(d["hashrate"]["advertised"]),
                "average": avg.get("nice"), "average_pct": avg.get("percent"),
                "average_th": mrr_bot.to_th(avg) if avg else None,
                "start_unix": int(mrr_bot.parse_mrr_time(d["start"]).timestamp()),
                "end_unix": int(mrr_bot.parse_mrr_time(d["end"]).timestamp()),
                "start": d.get("start"), "end": d.get("end"), "length_h": length, "left_h": max(0.0, left),
                "progress": max(0.0, min(1.0, 1 - left / length)) if length else 0,
                "paid": d["price"].get("paid"), "currency": d["price"].get("currency"),
                "maxhours": d["rig"].get("maxhours"), "ended": d.get("ended"),
                "extensions": bool(d["rig"].get("extensions")),
                # MRR's own online flag for the rig (the auto-ticket only acts while it is online)
                "rig_online": (bool((d["rig"].get("status") or {}).get("online"))
                               if isinstance(d["rig"].get("status"), dict) else None),
                "was_refunded": d.get("was_refunded"),
                "paid_sat_th_day": paid_sat_th_day(d["price"].get("paid"), mrr_bot.to_th(d["hashrate"]["advertised"]),
                                                   length, c.get("fee_rate")),
            })
        try:
            prices = rig_prices([r["rig_id"] for r in rentals], c)
        except Exception as e:    # the renewal price is a nicety: never lose the overview over it
            prices = dict(_rig_prices["data"])   # keep the last known ones (MRR limits to 100 calls/min)
            mrr_bot.log_once("rig prices failed", e)
        for r in rentals:
            r["renew_sat_th_day"] = prices.get(str(r["rig_id"]))
        data = {"balance": {"confirmed": confirmed, "unconfirmed": unconfirmed, "currency": c["currency"]},
                "market": {"last_10": float(stats["prices"]["last_10"]["amount"]),
                           "lowest": float(stats["prices"]["lowest"]["amount"]),
                           "last": float(stats["prices"]["last"]["amount"]),
                           "available_rigs": int(stats["available"]["rigs"]),
                           "available_hash": stats["available"]["hash"]["nice"],
                           "rented_rigs": int(stats["rented"]["rigs"]), "rented_hash": stats["rented"]["hash"]["nice"]},
                "rentals": rentals, "at": time.time()}
        err = None
        api.state and mrr_bot.save_state(api.state)
    except Exception as e:
        data, err = None, str(e)
    with lock:
        if data or not cache["mrr"]["data"]:
            cache["mrr"] = {"at": time.time(), "data": data, "error": err}
        else:
            cache["mrr"]["error"] = err
        return cache["mrr"]["data"], cache["mrr"]["error"]


def paid_sat_th_day(paid_btc, adv_th, length_h, fee_rate):
    """What a rental cost in sats/TH/day: MRR's `paid` (BTC, without its fee, which it
    charges apart as "Rental Fee") plus that fee, over the advertised TH/s and its length."""
    try:
        paid, th, hours = float(paid_btc), float(adv_th), float(length_h)
    except (TypeError, ValueError):
        return None
    if paid <= 0 or th <= 0 or hours <= 0:
        return None
    return paid * 1e8 * (1 + float(fee_rate or 0)) / th / (hours / 24.0)


def rig_price_sat_th_day(rig, currency, fee_rate):
    """A rig's current price in sats/TH/day with MRR's fee: what extending it costs now
    (the same as /rental/<id>/extend with getcost, which also adds the fee)."""
    p = ((rig or {}).get("price") or {}).get(currency) or {}
    try:
        price = float(p.get("price") or 0)
    except (TypeError, ValueError):
        return None
    unit = (rig["price"].get("type") or "th").lower()
    if price <= 0 or unit not in mrr_bot.UNIT:
        return None
    return price / mrr_bot.UNIT[unit] * 1e8 * (1 + float(fee_rate or 0))


RIG_PRICE_TTL = 900
_rig_prices = {"at": 0, "ids": frozenset(), "data": {}}


def rig_prices(rig_ids, c):
    """{rig_id: sats/TH/day to extend now}, one batched MRR call (GET /rig/a;b;c), cached 10 min."""
    ids = frozenset(str(i) for i in rig_ids if i)
    if not ids:
        return {}
    if ids <= _rig_prices["ids"] and time.time() - _rig_prices["at"] < RIG_PRICE_TTL:
        return _rig_prices["data"]
    api = mrr_api(c)
    try:
        res = api.call("GET", "/rig/" + ";".join(sorted(ids)))
    finally:
        mrr_bot.save_state(api.state)
    rigs = res if isinstance(res, list) else [res]
    data = {str(r.get("id")): rig_price_sat_th_day(r, c["currency"], c.get("fee_rate")) for r in rigs}
    _rig_prices.update(at=time.time(), ids=ids, data=data)
    return data


GRAPH_TTL = 1800
_alt = {"at": 0, "rate": None, "error": None}
_graphs = {}


def alt_rate():
    """How many coins of the optional second unit one MRR coin buys, cached 10 min (None if unset)."""
    a = cfg().get("alt_price") or {}
    if not a.get("url"):
        return None, None
    if time.time() - _alt["at"] < 600:
        return _alt["rate"], _alt["error"]
    try:
        req = urllib.request.Request(a["url"], headers={"User-Agent": "mrr-dashboard/1.0"})
        with urllib.request.urlopen(req, timeout=15) as r:
            v = json.load(r)
        for k in (a.get("path") or "").split("."):
            if k:
                v = v[k]
        v = float(v)
        rate = (1 / v) if a.get("invert") else v
        _alt.update(at=time.time(), rate=rate if rate > 0 else None, error=None)
    except Exception as e:
        _alt.update(at=time.time(), error=str(e)[:120])
    return _alt["rate"], _alt["error"]


def rig_graph(rig_id, hours=24, points=48, priority=None):
    """A rig's recent hashrate from MRR (TH/s), averaged into `points` buckets, cached 30 min
    (a low-priority call: it waits behind everything else and is skipped when the budget is short;
    the automatic rentals ask with "normal", a rig they may rent now should not wait for charts)."""
    key = (int(rig_id), int(hours))
    hit = _graphs.get(key)
    if hit and time.time() - hit[0] < GRAPH_TTL:
        return hit[1]
    api = mrr_api(cfg())
    g = api.call("GET", f"/rig/{key[0]}/graph", {"hours": key[1], "deflation": "true"}, priority=priority)
    mrr_bot.save_state(api.state)
    cd = g.get("chartdata") or {}
    bars = json.loads("[" + (cd.get("bars") or "") + "]")
    t0, t1 = int(cd.get("timestamp_start") or 0), int(cd.get("timestamp_end") or 0)
    out = []
    if bars and t1 > t0:
        step = (t1 - t0) / points
        sums = [[0.0, 0] for _ in range(points)]
        for ms, h in bars:
            i = min(points - 1, max(0, int((ms / 1000 - t0) / step)))
            sums[i][0] += float(h)
            sums[i][1] += 1
        out = [round(s / n / 1e12, 3) if n else None for s, n in sums]
    res = {"rig": key[0], "hours": key[1], "t0": t0, "t1": t1, "th": out,
           "advertised_th": None, "at": time.time()}
    _graphs[key] = (time.time(), res)
    if len(_graphs) > 300:
        for k in sorted(_graphs, key=lambda k: _graphs[k][0])[:100]:
            _graphs.pop(k, None)
    return res


_market_rigs = {"at": 0, "rigs": None, "error": None, "error_at": 0}
_market_lock = threading.Lock()
MARKET_FORCE_MIN = 15      # s: "Actualizar mercado" reads MRR again unless the listing is this fresh


def market_stop_price(c, market):
    """The highest price (BTC/TH/day, without fee) any user of the listing can care about: the
    market card's filter (last_10 × max_price_premium), the price alert threshold and the
    automatic rentals' price_max. MRR lists cheapest first, so pages past it are not read."""
    if not market:
        return None
    cut = market * float(c.get("max_price_premium") or 1.25)
    try:
        a = alerts_mod.settings(c)
        if a.get("enabled") and a.get("threshold"):
            cut = max(cut, float(a["threshold"]) / 1e8)
    except Exception:   # noqa: BLE001
        pass
    try:
        r = autorent_mod.settings(c)
        if r.get("enabled") and r.get("price_max"):
            cut = max(cut, float(r["price_max"]) / 1e8)
    except Exception:   # noqa: BLE001
        pass
    return cut


def market_rigs(max_age, api=None, stale_ok=False):
    """MRR's listing of rigs for our algorithm (cheapest first, it stops at market_stop_price),
    shared by the market card, the price alerts and automatic rentals: whoever asks within
    `max_age` seconds of the last fetch gets that one. Returns (rigs, error). On an error rigs is
    None, except with `stale_ok` (the market card, which says how old it is): then the last good
    listing comes back with the error. Automatic rentals and alerts never get a stale one."""
    with _market_lock:
        if _market_rigs["rigs"] is not None and time.time() - _market_rigs["at"] < max_age:
            return _market_rigs["rigs"], None
        c = cfg()
        own = api is None
        api = api or mrr_api(c)
        try:
            try:
                market = float(mrr_algo_stats(api, c)["prices"]["last_10"]["amount"])
            except Exception:   # noqa: BLE001  (no summary: read the whole listing)
                market = None
            rigs = api.rigs(c["algo"], stop_price=market_stop_price(c, market), currency=c.get("currency") or "BTC")
            _market_rigs.update(at=time.time(), rigs=rigs, error=None)
            MARKET_FRESH.set()      # wakes the automatic rentals (autorent.AutoRent.loop)
            return rigs, None
        except Exception as e:
            _market_rigs.update(error=str(e)[:200], error_at=time.time())
            return (_market_rigs["rigs"] if stale_ok else None), _market_rigs["error"]
        finally:
            if own:
                mrr_bot.save_state(api.state)


def market_view(budget=None, force=False):
    c = cfg()
    api = mrr_api(c)
    confirmed, _ = mrr_balance(api, c)
    market = float(mrr_algo_stats(api, c)["prices"]["last_10"]["amount"])
    rejected = []
    rigs, err = market_rigs(MARKET_FORCE_MIN if force else MRR_CACHE_TTL, api, stale_ok=True)
    if rigs is None:
        raise RuntimeError(err or "no se pudo leer el mercado de MRR")
    cands = mrr_bot.candidate_rigs(c, rigs, market, rejected)
    budget = budget if budget is not None else max(0.0, confirmed - c["reserve_btc"])
    fee = 1 + c["fee_rate"]
    rows = []
    for x in cands[:40]:
        hours = min(x["maxh"], budget / (x["hour_cost"] * fee)) if budget > 0 else 0
        rows.append(dict(x, afford_h=round(hours, 1), afford_thh=round(hours * x["adv_th"]),
                         sat_th_day=round(x["price_th_day"] * 1e8),
                         affordable=hours >= x["minh"], hour_cost_total=x["hour_cost"] * fee))
    choice = mrr_bot.pick(c, cands, budget)
    best = None
    if choice:
        b, hours, thh, cost = choice
        best = {"rig": b["id"], "name": b["name"], "adv_th": b["adv_th"], "hours": hours, "th_hours": thh, "cost": cost}
        # The table lists the 40 cheapest; the best buy can be further down (a big
        # rig at a higher price), so make sure it is always in the table.
        if not any(r["id"] == b["id"] for r in rows):
            h = min(b["maxh"], budget / (b["hour_cost"] * fee)) if budget > 0 else 0
            rows.append(dict(b, afford_h=round(h, 1), afford_thh=round(h * b["adv_th"]),
                             sat_th_day=round(b["price_th_day"] * 1e8),
                             affordable=h >= b["minh"], hour_cost_total=b["hour_cost"] * fee))
    rej = []
    for x in rejected[:40]:
        hours = min(x["maxh"], budget / (x["hour_cost"] * fee)) if budget > 0 else 0
        rej.append(dict(x, afford_h=round(hours, 1), afford_thh=round(hours * x["adv_th"]),
                        sat_th_day=round(x["price_th_day"] * 1e8),
                        affordable=hours >= x["minh"], hour_cost_total=x["hour_cost"] * fee))
    mrr_bot.save_state(api.state)
    return {"budget": budget, "market": market, "rigs": rows, "rejected": rej, "best": best, "at": time.time(),
            "listing_at": _market_rigs["at"], "listed": len(rigs), "error": err}


def plan_view():
    c = cfg()
    api = mrr_api(c)
    import io, contextlib
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        actions, ctx = mrr_bot.decide(c, api)
    mrr_bot.save_state(api.state)
    return {"actions": actions, "descriptions": [mrr_bot.describe(a) for a in actions],
            "budget_left": ctx["budget_left"], "log": buf.getvalue()}


ADDRESS_RE = re.compile(r"^(bc1[02-9ac-hj-np-z]{11,87}|[13][1-9A-HJ-NP-Za-km-z]{25,34})$")


def api_of(body):
    """A gateway's status page from a request ({"api_url", "api_user", "api_password"}), or
    None when the request does not touch it (then the saved one stays)."""
    if "api_url" not in body:
        return None
    return {"url": str(body.get("api_url") or ""), "user": str(body.get("api_user") or ""),
            "password": str(body.get("api_password") or "")}


def gateway_cfg(c, key):
    """The config to talk to gateway `key` with (its status page as config "gateway")."""
    if key == gw_mod.MAIN:
        return c
    g = next((x for x in gw_mod.listing(c) if x["key"] == key), None)
    if not g or not g.get("api"):
        raise RuntimeError("ese gateway no tiene página de estado configurada")
    return gw_mod.with_api(c, g)


def rental_pools(rentals):
    """{rental id: (host, port)}: where each rental mines. From the audit, which reads every
    rental's pool on its passes anyway; without the audit, read here, at most 10 per call and
    each again after 30 min (MRR allows 100 calls a minute)."""
    if AUDIT[0]:
        try:
            return AUDIT[0].pools()
        except Exception as e:
            mrr_bot.log_once("rental pools failed", e)
            return {}
    now = time.time()
    with lock:
        pc = dict(_pool_cache)
    due = [str(r["id"]) for r in rentals if str(r["id"]) not in pc or now - pc[str(r["id"])][2] > 1800][:10]
    if due:
        try:
            api = mrr_api(cfg())
            try:
                for rid in due:
                    try:
                        top = audit_mod.top_pool(api, rid) or {}
                        pc[rid] = (top.get("host"), int(top.get("port") or 0) or None, now)
                    except Exception:
                        pc[rid] = (None, None, now)
            finally:
                mrr_bot.save_state(api.state)
        except Exception as e:
            mrr_bot.log_once("rental pools failed", e)
        with lock:
            _pool_cache.update(pc)
    return {k: (v[0], v[1]) for k, v in pc.items() if v[1]}


_pool_cache = {}


def tag_rentals(rows, lst, pools):
    """Copies of the rentals with where they mine: "pool" (host:port) and "gw" (gateway key)."""
    out = []
    for r in rows or []:
        host, port = pools.get(str(r["id"]), (None, None))
        out.append(dict(r, pool=f"{host}:{port}" if port else "",
                        gw=gw_mod.match(lst, host, port) if (port or len(lst) == 1) else None))
    return out


def gateways_view(c):
    """The gateways for the overview: the list (no passwords) and each other gateway's data."""
    lst = gw_mod.listing(c)
    with lock:
        status = {gw_mod.MAIN: dict(cache["gateway"])}
        status.update({k: dict(v) for k, v in cache["gw"].items()})
        xh = {k: list(v) for k, v in xhistory.items()}
    views = {}
    for g in lst:
        if g["primary"]:
            continue
        st = status.get(g["key"]) or {}
        views[g["key"]] = {"gateway": st.get("data"),
                           "error": st.get("error") if g.get("api") else "sin página de estado",
                           "history": xh.get(g["key"], [])[-(6 * 3600 // GATEWAY_POLL):] if g.get("api") else []}
    return lst, {"gateways": gw_mod.public(lst, status), "gw_views": views}


# ----------------------------------------------------------------------------- detected DATUMs (1.7.0)
DETECTED = {"at": 0, "found": [], "error": None}
DETECT_EVERY = 600
_detect_lock = threading.Lock()


def _is_packaged():
    return os.environ.get("MRR_PACKAGED", "") not in ("", "0", "false")


def env_gateway():
    """True when the platform wires the main gateway in by itself (MRR_GATEWAY_URL, or a
    DATUM config file mounted at MRR_DATUM_CONFIG): then detection only shows, never adopts."""
    path = os.environ.get("MRR_DATUM_CONFIG") or ""
    return bool(os.environ.get("MRR_GATEWAY_URL") or (path and os.path.isfile(path)))


def is_default_gateway(g):
    """No gateway set yet: none, or the built-in placeholder a first start writes."""
    g = g or {}
    return not g.get("url") or (g.get("url") == GATEWAY["url"] and not g.get("password") and not g.get("detected"))


def detect_gateways(adopt=True):
    """Look for the DATUM gateways next to the panel (detect.py) and, when the platform does
    not wire one in, adopt the only usable one as the main gateway. Packaged panels also probe
    the known Umbrel apps; a panel installed by hand only reads hints it is given."""
    with _detect_lock:
        try:
            found = detect_mod.detect(detect_mod.load_hints(),
                                      probe_known=_is_packaged() or bool(cfg().get("datum_detect")))
            err = None
        except Exception as e:
            found, err = [], str(e)[:160]
        with lock:
            DETECTED.update(at=time.time(), found=found, error=err)
        if adopt and found and not env_gateway():
            try:
                with open(mrr_bot.CONFIG_PATH) as f:
                    cur = json.load(f).get("gateway")
                g = detect_mod.choose(found, None if is_default_gateway(cur) else cur)
                if g:
                    write_config_key("gateway", detect_mod.api_of(g))
                    print(f"[gateway: using the detected DATUM {g['id']} at {g['api_url']}]", flush=True)
                    threading.Thread(target=poll_gateway, daemon=True).start()
            except Exception as e:
                mrr_bot.log_once("adopting a detected gateway failed", e)
        return found


def detect_loop():
    while True:
        detect_gateways()
        time.sleep(DETECT_EVERY)


def detected_view(c):
    """The detected gateways for the browser (no passwords), which one is the main gateway,
    and a host to suggest for their public stratum (the one your other gateways use)."""
    with lock:
        found = list(DETECTED["found"])
        at, err = DETECTED["at"], DETECTED["error"]
    main = c.get("gateway") or {}
    saved = pyb_mod.settings(c)["gateways"]
    host = next((g["host"] for g in saved if g.get("host")), "")
    return {"detected": detect_mod.public(found, main.get("detected")), "detect_at": at, "detect_error": err,
            "detect_host": host, "detect_locked": env_gateway(),
            "main_gateway": {"name": main.get("name") or "", "stratum_port": int(main.get("stratum_port") or 0),
                             "detected": main.get("detected") or "", "url": main.get("url") or ""}}


def use_detected(gid, host=""):
    """"use": make a detected gateway the main one (the panel reads its status page).
    "save": keep it among your gateways too, with its public stratum host:port."""
    with lock:
        g = next((x for x in DETECTED["found"] if x["id"] == gid), None)
    if not g:
        raise RuntimeError("ese gateway ya no aparece: busca otra vez")
    if not g["page_ok"]:
        raise RuntimeError("su página de estado no contesta desde aquí")
    if host is None:
        if env_gateway():
            raise RuntimeError("el gateway principal lo fija la plataforma (StartOS o la app de Umbrel)")
        write_config_key("gateway", detect_mod.api_of(g))
        threading.Thread(target=poll_gateway, daemon=True).start()
        return {"ok": True}
    if not g["stratum_port"]:
        raise RuntimeError("no se sabe su puerto stratum: guárdalo a mano")
    api = {"url": g["api_url"], "user": g.get("user") or "admin", "password": g.get("password") or ""}
    main = cfg().get("gateway") or {}
    r = edit_pyblock_gateways("add", f"{host.strip()}:{g['stratum_port']}", g["name"],
                              None if main.get("detected") == g["id"] else api)
    if main.get("detected") == g["id"]:
        r = edit_pyblock_gateways("primary", f"{host.strip()}:{g['stratum_port']}")
    return dict(r, ok=True)


EARN = earn_mod.Earnings()
TIDE = tide_mod.TideHash(lambda: cfg())     # read-only TideHash box in the market card


def earnings_view(c):
    return EARN.view(c, background=True)


def rental_estimates(rows, c):
    """{rental id: estimate} for the audited rentals: expected sats over the whole rental for
    the TH/s that reach the gateway (what was paid for while nothing is measured yet), and
    its cost in sats of BTC when the panel has a second unit (alt_price) to convert MRR's coin."""
    spd = ((earnings_view(c) or {}).get("network") or {}).get("sats_per_th_day")
    if not spd:
        return {}
    rate = alt_rate()[0]
    by_id = {str(r["id"]): r for r in (((mrr_overview()[0] or {}).get("rentals")) or [])}
    out = {}
    for r in rows:
        m = by_id.get(str(r["id"])) or {}
        a = r.get("analysis") or {}
        measured = a.get("delivered_th") is not None
        th = a["delivered_th"] if measured else r.get("advertised_th")
        hours = m.get("length_h") or r.get("length_h")
        out[str(r["id"])] = dict(earn_mod.rental(th, hours, m.get("paid"), c.get("fee_rate"), rate, spd),
                                 basis="measured" if measured else "advertised", th=th, hours=hours)
    return out


def set_earnings(body):
    url = earn_mod.clean_url(body.get("mempool_url"))
    write_config_key("earnings.mempool_url", url)
    if "enabled" in body:
        write_config_key("earnings.enabled", bool(body.get("enabled")))
    return earnings_view(cfg())


_profile_pools = {}      # MRR pool profile id -> (read at, (host, port) of its first pool)
PROFILE_POOL_TTL = 600


def profile_pool(api, p):
    """(host, port) a pool profile mines to (its first pool): from MRR's list when it carries
    the pools, else /account/profile/<id>, kept 10 min. (None, None) when it has none."""
    pid = int(p["id"])
    pools = p.get("pools")
    if pools is None:
        ent = _profile_pools.get(pid)
        if ent and time.time() - ent[0] < PROFILE_POOL_TTL:
            return ent[1]
        pools = (api.call("GET", f"/account/profile/{pid}") or {}).get("pools") or []
    top = sorted(pools or [], key=lambda x: int(x.get("priority") or 0))
    hp = (str(top[0].get("host") or "") or None, int(top[0].get("port") or 0) or None) if top else (None, None)
    _profile_pools[pid] = (time.time(), hp)
    return hp


def profile_gateway(api, p, lst):
    """Where a pool profile mines: {"pool": "host:port", "gw": gateway key or None}."""
    try:
        host, port = profile_pool(api, p)
    except Exception as e:
        mrr_bot.log_once("profile pool failed", e)
        return {"pool": "", "gw": None}
    if not port:
        return {"pool": "", "gw": None}
    warn = gw_mod.pool_warning(host, port)
    if warn:
        return {"pool": f"{host}:{port}", "gw": None, "warn": warn}
    if len(lst) > 1:
        gw = gw_mod.match(lst, host, port)
    else:
        # one gateway: it is this profile's only if its stratum is unknown or the same port;
        # a profile pointing elsewhere (another gateway not saved yet) is not it
        only = lst[0] if lst else {"key": gw_mod.MAIN, "port": 0}
        gw = only["key"] if not only.get("port") or int(port) == int(only["port"]) else None
    return {"pool": f"{host}:{port}", "gw": gw}


def edit_pyblock_gateways(action, gateway, name="", api=None):
    """Saved gateways (pyb_mod.edit_gateways), written to config.json: their public stratum
    (PyBLØCK / P2Hash orders mine to the active one) and, for the ones other than the main
    gateway, the status page the panel reads them from."""
    with open(mrr_bot.CONFIG_PATH) as f:
        raw = json.load(f)
    try:
        lst = pyb_mod.edit_gateways(raw, action, gateway, name, api)
    except ValueError as e:
        raise RuntimeError(str(e))
    tmp = mrr_bot.CONFIG_PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(raw, f, indent=1)
    os.chmod(tmp, 0o600)
    os.replace(tmp, mrr_bot.CONFIG_PATH)
    return {"gateways": pyb_mod.public_gateways(lst),
            "gateway": pyb_mod.hostport(raw["pyblock"].get("gateway") or {}),
            "backup": pyb_mod.hostport(raw["pyblock"].get("backup") or {})}


def set_rent_address(address):
    address = (address or "").strip()
    if address and not ADDRESS_RE.match(address):
        raise RuntimeError("that does not look like a mainnet address (bc1… / 1… / 3…)")
    with open(mrr_bot.CONFIG_PATH) as f:
        raw = json.load(f)
    raw["rent_address"] = address
    tmp = mrr_bot.CONFIG_PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(raw, f, indent=1)
    os.chmod(tmp, 0o600)
    os.replace(tmp, mrr_bot.CONFIG_PATH)
    return address


class PrecheckError(RuntimeError):
    """A rent refused before anything was sent to MRR (nothing rented, nothing spent)."""


class RentRefused(RuntimeError):
    """MRR answered the rent with a clear refusal of its own (the rig is rented by someone else,
    the price, the balance...): nothing was rented, nothing spent."""


def manual_rent(rig_id, hours, max_cost=None, source="manual"):
    """Rent one rig for the given hours: when the user presses Rent and confirms, or (1.6.5)
    an automatic rental inside the user's limits (source="auto", max_cost in the coin).

    The rental mines to the pool profile, then its pool user is rewritten to
    <rent_address>.<worker_prefix><rental id>: a worker of its own (so the audit can
    tell it apart from the start) paying to the address fixed on the dashboard."""
    c = cfg()
    if c.get("read_only"):
        raise PrecheckError("read-only dashboard")
    api = mrr_api(c)
    try:
        # high priority: someone (or the automatic rentals) is renting now; as a low-priority
        # "/rig/<id>" read it waited behind the charts and was skipped when renting two in a row
        rig = api.call("GET", f"/rig/{int(rig_id)}", priority="high")
    except Exception as e:
        raise PrecheckError(f"could not read the rig: {e}")
    rig = rig[0] if isinstance(rig, list) else rig
    p = rig["price"][c["currency"]]
    hours = float(hours)
    minh = max(float(rig.get("minhours") or 0), float(p.get("min_rental_length") or 0))
    maxh = float(rig.get("maxhours") or c["max_hours"])
    if not (minh <= hours <= maxh):
        raise PrecheckError(f"hours must be between {minh} and {maxh} for this rig")
    if source == "auto" and (rig.get("status") or {}).get("status") not in (None, "available"):
        raise PrecheckError("the rig is no longer available")
    cost = float(p["hour"]) * hours * (1 + c["fee_rate"])
    if max_cost is not None and cost > float(max_cost):
        raise PrecheckError(f"the rig's price went up: {cost:.8f} > {float(max_cost):.8f} allowed")
    try:
        confirmed, _ = api.balance(c["currency"])
    except Exception as e:
        raise PrecheckError(f"could not read the balance: {e}")
    if cost > confirmed:
        raise PrecheckError(f"insufficient confirmed balance: need {cost:.8f}, have {confirmed:.8f}")
    try:
        res = api.rent(rig["id"], hours, c["profile_id"], c["currency"], rig["price"]["type"], float(p["price"]))
    except mrr_bot.MRRError as e:
        msg = mrr_bot.rent_refusal(e)
        if msg:     # MRR said no in its own words ("This rig is presently unavailable"): nothing rented
            raise RentRefused(f"MRR refused the rental: {msg}") from e
        raise
    rid = res.get("id")
    worker = address = None
    note = ""
    if rid:
        prefix = audit_mod.settings(c)["worker_prefix"]
        worker = f"{prefix}{rid}"
        try:
            pool = audit_mod.top_pool(api, rid)
            address = (c.get("rent_address") or "").strip() or (pool or {}).get("user", "").split(".", 1)[0]
            if pool and address:
                audit_mod.set_pool_user(api, rid, pool, address, worker)
                if AUDIT[0]:
                    AUDIT[0].remember(rid, worker, None, address, pool=pool)
        except Exception as e:   # the rental exists and mines to the profile either way
            note = f" (pool user not changed: {e})"
            worker = None
    summary = (f"{'AUTO' if source == 'auto' else 'MANUAL'} RENT rig {rig['id']} \"{rig['name']}\" {rig['hashrate']['advertised']['nice']} for {hours:.2f} h"
               f" -> rental {rid} paid {res.get('price', {}).get('paid')} ends {res.get('end')}"
               + (f", worker {worker} paying to {address}" if worker else "") + note)
    st = api.state
    st["actions"].append({"at": mrr_bot.now_utc().strftime("%Y-%m-%d %H:%M:%S UTC"), "ok": True, "summary": summary,
                          "action": {"type": f"{source}_rent", "rig": rig["id"], "hours": hours}})
    mrr_bot.save_state(st)
    if source != "auto":            # the automatic rentals send their own notice
        notice(c, "✅ MRR dashboard: " + summary, "rent")
    fresh, ferr = mrr_overview(force=True)      # also reads the balance again (forced, after paying)
    after, src = balance_after_rent(confirmed, cost, fresh, ferr)
    return {"summary": summary, "rental": res, "worker": worker, "address": address,
            "cost": cost, "currency": c["currency"], "balance_before": confirmed,
            "balance_after": after, "balance_source": src}


def balance_after_rent(before, cost, fresh, error=None):
    """1.8.2: MRR's confirmed balance once a rental is paid, for the automatic notice.
    (balance, "mrr") when the balance read again right after renting (the overview forces it) already
    shows the payment; otherwise (balance before - cost, "estimate"): the read failed or MRR had
    not taken the payment yet."""
    try:
        b = float(((fresh or {}).get("balance") or {}).get("confirmed"))
    except (TypeError, ValueError):
        b = None
    if not error and b is not None and b <= before - cost * 0.5:
        return b, "mrr"
    return max(before - cost, 0.0), "estimate"


def extend_rental(rental_id, hours, quote_only):
    c = cfg()
    api = mrr_api(c)
    if quote_only:
        # Estimated from the rig's current price (cached), NOT with MRR's getcost: MRR counts a
        # getcost as an extension request and then refuses the real one right after with "Extension
        # request too soon after the previous" (15 nov 2026).
        data, _ = mrr_overview()
        r = next((x for x in ((data or {}).get("rentals") or []) if str(x.get("id")) == str(rental_id)), None)
        if not r:
            raise ValueError(f"rental {rental_id} not found")
        h = float(hours)
        price = r.get("renew_sat_th_day")
        room = (float(r["maxhours"]) - float(r["length_h"])) if r.get("maxhours") else None
        return {"quote": {
            "estimated": True,
            "cost_sats": round(price * float(r["advertised_th"] or 0) * h / 24) if price else None,
            "sat_th_day": round(price) if price else None,
            "new_hrs": round(float(r["length_h"]) + h, 2),
            "room_h": room, "extensions": r.get("extensions")}}
    res = api.extend(rental_id, float(hours))
    if isinstance(res, list):        # MRR answers a list, one entry per rental
        res = res[0] if res else {}
    if isinstance(res, dict) and res.get("success") is False:
        raise RuntimeError("MRR: " + str(res.get("message") or "extension refused"))
    summary = f"MANUAL EXTEND rental {rental_id} by {float(hours):.2f} h -> cost {res.get('cost')} new_hrs {res.get('new_hrs')}"
    st = api.state
    st["actions"].append({"at": mrr_bot.now_utc().strftime("%Y-%m-%d %H:%M:%S UTC"), "ok": True, "summary": summary,
                          "action": {"type": "manual_extend", "rental": rental_id, "hours": float(hours)}})
    mrr_bot.save_state(st)
    notice(c, "✅ MRR dashboard: " + summary, "extend")
    mrr_overview(force=True)
    return {"summary": summary, "result": res}


# ----------------------------------------------------------------------------- PyBLØCK
def mrr_ref_sats():
    """MRR's market price (last 10 rentals) in sats/TH/day with MRR's fee: what PyBLØCK is compared with."""
    with lock:
        m = (cache["mrr"]["data"] or {}).get("market") or {}
    if not m.get("last_10"):
        return None
    return float(m["last_10"]) * 1e8 * (1 + float(cfg().get("fee_rate") or 0))


def profile_address():
    """Payout address of the MRR pool profile (the user of its first pool, before the worker)."""
    c = cfg()
    api = mrr_api(c)
    p = api.profile(c["profile_id"])
    mrr_bot.save_state(api.state)
    pools = sorted(p.get("pools") or [], key=lambda x: int(x.get("priority") or 0))
    return (pools[0].get("user") or "").split(".", 1)[0] if pools else ""


def pyb_analyse(worker, start, end, th):
    """The audit's measure (shares x vdiff since the start) for a PyBLØCK order's worker."""
    if not AUDIT[0] or not worker or not start or not th:
        return None
    return AUDIT[0].analyse({"start_unix": start, "end_unix": end, "advertised_th": th}, worker, None, False)


def gateway_clients():
    """Every gateway's clients (the main one's and the others'), each tagged with its gateway."""
    with lock:
        out = list((cache["gateway"]["data"] or {}).get("clients") or [])
        for ent in cache["gw"].values():
            out += list((ent.get("data") or {}).get("clients") or [])
    return out


def pyb_finished(rec):
    """A paid PyBLØCK order ended: judge it whole and keep it in the history next to MRR's."""
    if not AUDIT[0]:
        return
    ends, hours, th = rec.get("ends_at"), rec.get("hours"), rec.get("th")
    if not ends or not hours or not th:
        return
    start = rec.get("started_at") or (ends - float(hours) * 3600)
    who = rec.get("worker") or rec.get("seen_workers") or None
    a = pyb_analyse(who, start, min(ends, time.time()), th) if who else None
    name = pyb_mod.PyBlock.display_name(rec)
    AUDIT[0].add_history({
        "rental_id": "pyb-" + str(rec.get("ref")), "rig_id": None, "rig_name": f"PyBLØCK {name}".strip(),
        "start_unix": int(start), "end_unix": int(ends), "advertised_th": float(th),
        "mrr_average_th": rec.get("live_ths"),                # what PyBLØCK said
        "delivered_th": a and a["delivered_th"], "pct": a and a["pct"],
        "verdict": a["verdict"] if a else "none", "shares": a and a["shares"], "expected_shares": a and a["expected_shares"],
        "paid": str(rec.get("total_sats") or ""), "currency": "sats", "address": None,
        "worker": a and a["worker"], "finished": int(time.time()), "source": "pyblock"})


# ----------------------------------------------------------------------------- P2Hash
def p2h_measure(worker, start, end):
    """Accepted work (difficulty-1 units) of a worker on the gateway: what P2Hash pays against."""
    if not AUDIT[0]:
        return 0.0
    return AUDIT[0]._work(worker, start, end)[0]


def p2h_address():
    if PYB[0]:
        return PYB[0].address()
    a = (cfg().get("rent_address") or "").strip()
    return (a, "config") if a else ("", "")


def p2h_finished(s):
    """A P2Hash rental that mined ended: keep it in the history next to MRR's."""
    if not AUDIT[0] or not s.get("started"):
        return
    a = s.get("analysis") or {}
    AUDIT[0].add_history({
        "rental_id": "p2h-" + str(s.get("rental_id") or s.get("worker")), "rig_id": None,
        "rig_name": f"P2Hash {s.get('title') or ''}".strip(), "start_unix": int(s["started"]),
        "end_unix": int(s.get("ended") or time.time()), "advertised_th": float(s.get("ths") or 0),
        "mrr_average_th": None, "delivered_th": a.get("delivered_th"), "pct": a.get("pct"),
        "verdict": a.get("verdict") or "none", "shares": a.get("shares"), "expected_shares": a.get("expected_shares"),
        "paid": str(s.get("sats") or ""), "currency": "sats", "address": None, "worker": s.get("worker"),
        "finished": int(time.time()), "source": "p2hash"})


def write_config_key(path, value):
    """Set one (dotted) key of config.json, keeping its 600 mode."""
    with open(mrr_bot.CONFIG_PATH) as f:
        raw = json.load(f)
    d = raw
    keys = path.split(".")
    for k in keys[:-1]:
        d = d.setdefault(k, {})
    d[keys[-1]] = value
    tmp = mrr_bot.CONFIG_PATH + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(raw, f, indent=1)
    os.chmod(tmp, 0o600)
    os.replace(tmp, mrr_bot.CONFIG_PATH)


def p2h_view():
    v = P2H[0].view()
    a = v.get("active")
    if a and a.get("worker"):
        a["gateway_th"] = sum(c.get("hashrate_th") or 0 for c in gateway_clients() if c.get("worker") == a["worker"])
    return v


def mask_address(a):
    a = str(a or "")
    return a if len(a) < 14 else a[:6] + "…" + a[-4:]


def other_rentals():
    """Hashrate that reaches the gateway from rental markets the panel has no order for:
    PyBLØCK market connections (their proxy) that are not one of our PyBLØCK orders, and the
    configured other sources (p2phash, TideHash, RouteHash…). Grouped by source and worker,
    with what the gateway gets now and, by shares, over the last hour."""
    clients = gateway_clients()
    mrr_re = re.compile(re.escape(AUDIT_PREFIX[0]) + r"\d+$")
    known, pats = set(), []
    if AUDIT[0]:
        known |= {w.get("worker") for w in AUDIT[0].workers().values() if w.get("worker")}
        pats = [audit_mod.pattern_re(w) for w in known if audit_mod.is_pattern(w)]   # 1.7.8: {#tnid} & co.
    if PYB[0]:
        with PYB[0].lock:
            for o in PYB[0].state["orders"]:
                if o.get("worker"):
                    known.add(o["worker"])
                known |= set(o.get("seen_workers") or [])
    groups = {}
    for cl in clients:
        lab = cl.get("label") or ""
        if not cl.get("subscribed") or not (lab.endswith(" rental") or cl.get("own_miner")):
            continue
        w = cl.get("worker") or ""
        if (w and (w in known or mrr_re.match(w) or any(p.match(w) for p in pats))) or re.fullmatch(re.escape(PYB_PREFIX[0]) + r"[0-9a-f]{6}", w):
            continue
        if re.fullmatch(re.escape(P2H_PREFIX[0]) + r"[0-9a-f]{6}", w) or audit_mod.sample_key(cl) in known:
            continue      # a P2Hash rental of the panel, or a PyBLØCK order measured by its address
        src = ("own" if cl.get("own_miner") else "PyBLØCK market" if lab == "PyBLOCK rental"
               else lab[:-len(" rental")])
        g = groups.setdefault((src, w, cl.get("address") or ""), {
            "source": src, "worker": w, "address": mask_address(cl.get("address")), "th_now": 0.0,
            "connections": 0, "useragents": set(), "hosts": set(), "own": cl.get("own"),
            "own_miner": bool(cl.get("own_miner")), "user": cl.get("user") or "",
            # what its work is stored under: the worker, or "@source:address" when it has none
            "key": audit_mod.sample_key(cl)})
        g["th_now"] += cl.get("hashrate_th") or 0
        g["connections"] += 1
        if cl.get("useragent"):
            g["useragents"].add(cl["useragent"])
        if cl.get("host"):
            g["hosts"].add(cl["host"])
    now = time.time()
    out = []
    for g in groups.values():
        g["useragents"] = sorted(g["useragents"])
        g["hosts"] = sorted(g["hosts"])
        g["th_1h"] = g["first_seen"] = None
        key = g.pop("key")
        g["by_address"] = bool(key and not g["worker"])
        if AUDIT[0] and key:
            try:
                # since it was first seen when that is less than an hour ago (else it would read low)
                first = AUDIT[0].first_seen(key, now - 7 * 86400)
                since = max(now - 3600, first or now - 3600)
                work, shares, _, _, _ = AUDIT[0]._work(key, since, now)
                span = max(now - since, AUDIT[0].poll)
                g["th_1h"] = work * audit_mod.HASHES_PER_DIFF / span / 1e12
                g["shares_1h"] = shares
                g["window_s"] = int(span)
                g["first_seen"] = first
            except Exception as e:
                mrr_bot.log_once("other rentals measure failed", e)
        out.append(g)
    return sorted(out, key=lambda g: -(g["th_1h"] or g["th_now"]))


def _others_split():
    """Detected rentals and your own miners (shown apart, never as a rental)."""
    allg = other_rentals()
    return {"others": [g for g in allg if not g["own_miner"]], "own_miners": [g for g in allg if g["own_miner"]]}


def ticket_draft(rental_id):
    """The evidence text for MRR's ticket, for an active rental or one in the history."""
    rid = str(rental_id)
    data, _ = mrr_overview()
    r = next((x for x in ((data or {}).get("rentals") or []) if str(x.get("id")) == rid), None)
    if r and AUDIT[0]:
        # 1.7.8: the whole list, so a worker shared with another rental shows as shared
        v = AUDIT[0].view((data or {}).get("rentals") or [r])
        a = next((x for x in v["rentals"] if str(x["id"]) == rid), {}).get("analysis")
        return {"active": True, "text": tickets_mod.evidence(r, a), "url": f"{tickets_mod.MRR}/rental/{rid}",
                "end_unix": r.get("end_unix")}
    h = next((x for x in (AUDIT[0].history()["history"] if AUDIT[0] else []) if str(x["rental_id"]) == rid), None)
    if not h or (h.get("source") or "mrr") != "mrr":
        raise ValueError(f"rental {rid} not found")
    r, a = tickets_mod.from_history(h)
    try:
        api = mrr_api(cfg())
        try:
            was, why = tickets_mod.refunded(api, rid)
        finally:
            mrr_bot.save_state(api.state)
    except Exception:
        was, why = None, ""
    return {"active": False, "text": tickets_mod.evidence(r, a, finished=True), "url": f"{tickets_mod.MRR}/rental/{rid}",
            "end_unix": h["end_unix"], "refunded": was, "refund_info": why}


def set_own_worker(user, on=True):
    """Add (or remove) "address.worker" to own_workers: one of your miners, never a rental."""
    user = str(user or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9]{1,90}(\.[A-Za-z0-9_\-.]{1,64})?", user):
        raise ValueError("worker no válido")
    with open(mrr_bot.CONFIG_PATH) as f:
        raw = json.load(f)
    cur = [w for w in (raw.get("own_workers") or []) if w != user]
    if on:
        cur.append(user)
    raw["own_workers"] = cur
    tmp = mrr_bot.CONFIG_PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(raw, f, indent=1)
    os.chmod(tmp, 0o600)
    os.replace(tmp, mrr_bot.CONFIG_PATH)
    return cur


REFUND_EVERY = 900      # seconds between reads of MRR's refunds (one /account/transactions call)
_refunds_at = [0.0]


def refresh_refunds(force=False):
    """Copy MRR's Credit/Refund amounts onto the history rows (every 10 min, or now with force)."""
    if not AUDIT[0] or (not force and time.time() - _refunds_at[0] < REFUND_EVERY):
        return 0
    _refunds_at[0] = time.time()
    api = mrr_api(cfg())
    try:
        return AUDIT[0].set_refunds(tickets_mod.fetch_refunds(api))
    finally:
        mrr_bot.save_state(api.state)


def ticket_loop():
    """Auto-ticket pass every 2 min (does nothing while its switch is off), and MRR's refunds."""
    first = True
    while True:
        time.sleep(20 if first else 120)
        first = False
        try:
            if not AUDIT[0]:
                continue
            try:
                n = refresh_refunds()
                if n:
                    print(f"[refunds] {n} history row(s) updated from MRR", file=sys.stderr, flush=True)
            except Exception as e:
                mrr_bot.log_once("refunds failed", e)
            c = cfg()
            data, _ = mrr_overview()
            rentals = (data or {}).get("rentals") or []
            done = tickets_mod.check(AUDIT[0], rentals, lambda: mrr_api(cfg()), lambda c_, t: notice(c_, t, "ticket"), c,
                                     log=lambda m: print(m, file=sys.stderr, flush=True))
            if done:
                st = mrr_bot.load_state()
                st.setdefault("actions", []).extend({
                    "at": mrr_bot.now_utc().strftime("%Y-%m-%d %H:%M:%S UTC"), "ok": True,
                    "summary": f"AUTO-TICKET rental {rid}: evidence kept, notice sent",
                    "action": {"type": "autoticket", "rental": rid}} for rid in done)
                mrr_bot.save_state(st)
        except Exception as e:     # never take the dashboard down
            mrr_bot.log_once("autoticket failed", e)


# ----------------------------------------------------------------------------- systemd
def sysctl(*args, timeout=20):
    r = subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True, timeout=timeout)
    return r.returncode, (r.stdout + r.stderr).strip()


def bot_state():
    if PACKAGED:
        return {"timer_enabled": False, "timer_active": False, "service_running": False, "next_run": "", "last_run": ""}
    _, enabled = sysctl("is-enabled", "mrr-bot.timer")
    _, active = sysctl("is-active", "mrr-bot.timer")
    _, svc = sysctl("is-active", "mrr-bot.service")
    _, props = sysctl("show", "mrr-bot.timer", "-p", "NextElapseUSecRealtime", "-p", "LastTriggerUSec")
    nxt = last = ""
    for line in props.splitlines():
        k, _, v = line.partition("=")
        if k == "NextElapseUSecRealtime":
            nxt = v
        elif k == "LastTriggerUSec":
            last = v
    return {"timer_enabled": enabled == "enabled", "timer_active": active == "active",
            "service_running": svc in ("active", "activating"), "next_run": nxt, "last_run": last}


def bot_log(lines=80):
    r = subprocess.run(["journalctl", "--user", "-u", "mrr-bot.service", "-n", str(lines), "--no-pager", "-o", "short-iso"],
                       capture_output=True, text=True, timeout=20)
    return r.stdout.strip().splitlines()


def gateway_log(lines=40):
    if PACKAGED or not cfg().get("datum_service"):
        return []   # the gateway runs in its own app; its log is there
    unit = cfg().get("datum_service") or DASH_DEFAULTS["datum_service"]
    scope = ["--user"] if (cfg().get("datum_service_scope") or "user") == "user" else []
    r = subprocess.run(["journalctl", *scope, "-u", unit, "-n", "400", "--no-pager", "-o", "short-iso"],
                       capture_output=True, text=True, timeout=20)
    keep = [l for l in r.stdout.splitlines()
            if re.search(r"INFO|WARN|ERROR|FATAL|New client \(|Kicking client|closed\.", l) and "datum_api_answer" not in l]
    return keep[-lines:]


# ----------------------------------------------------------------------------- http
# ----------------------------------------------------------------------------- price alerts (Nostr DM)
def c_ro():
    return bool(cfg().get("read_only"))


def alert_settings():
    return alerts_mod.settings(cfg())


def alert_market():
    """The listing for the alerts: the market card's if it is fresh enough, else one fetch."""
    s = alert_settings()
    rigs, err = market_rigs(max(60, int(s["interval_min"]) * 60 - 5))
    if rigs is not None and _market_rigs["at"] and time.time() - _market_rigs["at"] > 3 * 3600:
        return None, "el listado de MRR tiene más de 3 h"
    return rigs, err


def alert_lists():
    if not AUDIT[0]:
        return [], []
    h = AUDIT[0].history()
    return [f["rig_id"] for f in h["favorites"]], [b["rig_id"] for b in h["blacklist"]]


def alert_ctx():
    c = cfg()
    return {"currency": c["currency"], "fee_rate": float(c.get("fee_rate") or 0),
            "unit": c.get("unit_label") or "sats", "units": mrr_bot.UNIT}


def edit_alerts(updates):
    """Save the alert settings given (validated) into config.json "price_alert"."""
    try:
        clean = alerts_mod.clean(updates)
    except ValueError as e:
        raise RuntimeError(str(e))
    with open(mrr_bot.CONFIG_PATH) as f:
        raw = json.load(f)
    pa = dict(raw.get("price_alert") or {})
    pa.update(clean)
    merged = alerts_mod.settings({"price_alert": pa, "telegram": raw.get("telegram"), "webhooks": raw.get("webhooks")})
    if merged["enabled"]:
        why = alerts_mod.check_ready(merged)
        if why:
            raise RuntimeError(f"no se puede activar: {why}")
    raw["price_alert"] = pa
    tmp = mrr_bot.CONFIG_PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(raw, f, indent=1)
    os.chmod(tmp, 0o600)
    os.replace(tmp, mrr_bot.CONFIG_PATH)
    if merged["enabled"] and ALERT[0]:
        ALERT[0].key(create=True)      # the panel's npub exists as soon as alerts are on
    return merged


# ----------------------------------------------------------------------------- automatic rentals
def autorent_settings():
    return autorent_mod.settings(cfg())


def autorent_busy():
    """Rig ids of every MRR rental running now; raises when MRR's list can't be read (then no
    automatic rental: it could rent a rig that is already ours)."""
    data, err = mrr_overview()
    if data is None or data.get("rentals") is None:
        raise RuntimeError(f"no se pudo leer tus alquileres de MRR: {err}")
    return {str(r.get("rig_id")) for r in data["rentals"] if not r.get("ended") and r.get("rig_id")}


def notice(c, text, event="notice"):
    """A notice of the panel (rentals, extensions, the automatic ticket, PyBLØCK, P2Hash, the
    automatic rentals): the Telegram bot as always and, 1.7.8, every webhook that wants it, in
    the background (a slow webhook never holds back the click or the loop that sent it)."""
    mrr_bot.telegram(c, text)
    if WEBHOOKS[0]:
        try:
            WEBHOOKS[0].send(event, text, wait=False)
        except Exception as e:      # noqa: BLE001
            mrr_bot.log_once("webhook notice failed", e)


def autorent_notify(text):
    c = cfg()
    notice(c, text, "autorent")
    if ALERT[0]:
        s = alert_settings()
        if s["recipient_hex"]:
            try:
                ALERT[0].send(text, dict(s, telegram=False, webhooks_on=0))
            except Exception as e:      # noqa: BLE001
                mrr_bot.log_once("autorent nostr notice failed", e)


def autorent_market():
    s = autorent_settings()
    return market_rigs(min(55, max(20, int(s["interval_min"]) * 60 - 5)))


def autorent_regions():
    rigs = _market_rigs.get("rigs") or []
    return sorted({str(r.get("region")) for r in rigs if r.get("region")})


def edit_autorent(updates):
    """Save the automatic-rental settings (validated). Turning on renting for real (switch on and
    simulate off) needs the limits and "confirm": true (the dashboard asks first)."""
    try:
        clean = autorent_mod.clean(updates)
    except ValueError as e:
        raise RuntimeError(str(e))
    with open(mrr_bot.CONFIG_PATH) as f:
        raw = json.load(f)
    before = autorent_mod.settings(raw)
    ar = dict(raw.get("autorent") or {})
    ar.update(clean)
    merged = autorent_mod.settings({"autorent": ar})
    real_before = before["enabled"] and not before["simulate"]
    if merged["enabled"] and not merged["simulate"]:
        why = autorent_mod.check_ready(merged)
        if why:
            raise RuntimeError(f"no se puede alquilar de verdad: {why}")
        if not real_before and updates.get("confirm") is not True:
            raise RuntimeError("hace falta confirmar antes de alquilar de verdad")
    write_config_key("autorent", ar)
    if merged["enabled"] != before["enabled"] or merged["simulate"] != before["simulate"]:
        mode = "off" if not merged["enabled"] else "on, simulating" if merged["simulate"] else "on, RENTING FOR REAL"
        print(f"[autorent] now {mode}", file=sys.stderr, flush=True)
    return merged


def autorent_form_settings(form):
    """The saved automatic-rental settings with the form's values on top (validated, NOT saved),
    for "Simulate now" with what is on screen. The switch, the mode and "confirm" are not taken
    from the form: this only ever simulates."""
    form = {k: v for k, v in (form or {}).items() if k not in ("enabled", "simulate", "confirm")}
    try:
        clean = autorent_mod.clean(form)
    except ValueError as e:
        raise RuntimeError(str(e))
    with open(mrr_bot.CONFIG_PATH) as f:
        raw = json.load(f)
    ar = dict(raw.get("autorent") or {})
    ar.update(clean)
    return autorent_mod.settings({"autorent": ar})


def autorent_view():
    v = AUTORENT[0].view()
    v.update(regions_seen=autorent_regions(), unit=cfg().get("unit_label") or "sats")
    return v


TG_TOKEN_RE = re.compile(r"^[0-9]{5,12}:[A-Za-z0-9_-]{30,64}$")
TG_CHAT_RE = re.compile(r"^(-?[0-9]{1,20}|@[A-Za-z0-9_]{5,32})$")


def set_telegram(token, chat_id):
    """The Telegram bot that gets the notices (1.6.5: settable from the alerts card). An empty
    token keeps the saved one; both empty remove it. The token is never shown back."""
    token, chat_id = str(token or "").strip(), str(chat_id or "").strip()
    with open(mrr_bot.CONFIG_PATH) as f:
        old = (json.load(f).get("telegram") or {})
    if not token and not chat_id:
        write_config_key("telegram", {"token": "", "chat_id": ""})
        return False
    if token and not TG_TOKEN_RE.match(token):
        raise RuntimeError("ese token no parece de un bot de Telegram (número:letras, lo da @BotFather)")
    if not TG_CHAT_RE.match(chat_id):
        raise RuntimeError("el chat id es un número (puede empezar por -) o @canal")
    token = token or old.get("token") or ""
    if not token:
        raise RuntimeError("falta el token del bot")
    write_config_key("telegram", {"token": token, "chat_id": chat_id})
    return True


def webhook_hooks():
    return wh_mod.hooks(cfg())


def edit_webhooks(items):
    """1.7.8: save the webhook list of the alerts card (validated; a saved one sent back without a
    URL keeps its URL). Turning the last channel off while the alerts are on is refused."""
    with open(mrr_bot.CONFIG_PATH) as f:
        raw = json.load(f)
    try:
        new = wh_mod.clean(items, wh_mod.hooks(raw))
    except ValueError as e:
        raise RuntimeError(str(e))
    merged = alerts_mod.settings({"price_alert": raw.get("price_alert"), "telegram": raw.get("telegram"),
                                  "webhooks": new})
    if merged["enabled"]:
        why = alerts_mod.check_ready(merged)
        if why:
            raise RuntimeError(f"los avisos están encendidos y se quedarían sin canal: {why}")
    write_config_key("webhooks", new)
    if WEBHOOKS[0]:
        WEBHOOKS[0].remember([])        # forget the results of webhooks just removed
    return new


def test_webhook(body):
    """1.7.8: "Probar" of one webhook: the saved one (`id`) or the URL typed in its row."""
    hid, url = str(body.get("id") or ""), str(body.get("url") or "").strip()
    fmt = body.get("format") or "auto"
    if fmt not in wh_mod.FORMATS:
        raise RuntimeError("formato de webhook no válido")
    saved = next((h for h in webhook_hooks() if h["id"] == hid), None) if hid else None
    if url:
        try:
            url = wh_mod.check_url(url)
        except ValueError as e:
            raise RuntimeError(str(e))
        hook = {"id": hid if saved else "", "label": str(body.get("label") or "")[:wh_mod.MAX_LABEL], "url": url}
    elif saved:
        hook = dict(saved)
    else:
        raise RuntimeError("pega la URL del webhook para probarlo")
    hook.update(format=fmt, enabled=True, events="all")
    return ALERT[0].test_webhook(hook)


def telegram_view(c=None):
    tg = (c or cfg()).get("telegram") or {}
    cid = str(tg.get("chat_id") or "")
    return {"configured": bool(tg.get("token") and cid), "chat_id": cid}


class Handler(BaseHTTPRequestHandler):
    server_version = "mrr-dashboard/1.8.2"

    def log_message(self, fmt, *args):
        # 1.6.6: args[0] is an HTTPStatus (not a str) when the server logs an error, e.g. a HEAD
        # or another method the panel doesn't serve; "in" on it raised TypeError.
        if "/api/" not in (str(args[0]) if args else ""):
            return

    def _has_session(self):
        cookie = self.headers.get("Cookie", "")
        for part in cookie.split(";"):
            k, _, v = part.strip().partition("=")
            if k == "mrr_session" and v in SESSIONS:
                return True
        return False

    def _auth_ok(self):
        pw = cfg().get("dashboard_password") or ""
        if not pw or self._has_session():
            return True
        hdr = self.headers.get("Authorization", "")
        if hdr.startswith("Basic "):
            try:
                user, _, got = base64.b64decode(hdr[6:]).decode().partition(":")
                if secrets.compare_digest(got, pw):
                    return True
            except Exception:
                pass
        if self.path.startswith("/api/"):
            self.send_response(401)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"error":"auth required"}')
        else:
            self._login_page()
        return False

    def _login_page(self, wrong=False):
        hint = os.environ.get("MRR_PASSWORD_HINT") or ""
        msg = "Contraseña incorrecta" if wrong else PASSWORD_HINTS.get(hint, hint)
        body = LOGIN_HTML.replace("{{msg}}", msg.replace("&", "&amp;").replace("<", "&lt;")).encode()
        self.send_response(401 if not wrong else 403)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _login(self):
        n = int(self.headers.get("Content-Length") or 0)
        form = urllib.parse.parse_qs(self.rfile.read(n).decode())
        got = (form.get("password") or [""])[0]
        pw = cfg().get("dashboard_password") or ""
        if not secrets.compare_digest(got, pw):
            time.sleep(1)
            return self._login_page(wrong=True)
        tok = secrets.token_urlsafe(24)
        SESSIONS[tok] = time.time()
        self.send_response(303)
        self.send_header("Set-Cookie", f"mrr_session={tok}; Path=/; HttpOnly; SameSite=Strict; Max-Age=2592000")
        self.send_header("Location", "/")
        self.end_headers()

    def _json(self, obj, status=200):
        body = json.dumps(obj, default=str).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _i18n(self, lang, ext):
        path = os.path.join(WWW, "i18n", lang + ".json")
        if not os.path.isfile(path):
            return self._json({"error": "not found"}, 404)
        with open(path, "rb") as f:
            raw = f.read()
        if ext == "js":
            body = b"window.I18N_DICT=window.I18N_DICT||{};window.I18N_DICT[" + json.dumps(lang).encode() + b"]=" + raw + b";\n"
            ctype = "application/javascript; charset=utf-8"
        else:
            body, ctype = raw, "application/json; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(body)

    def _file(self, name, ctype):
        path = os.path.join(WWW, name)
        if not os.path.isfile(path):
            return self._json({"error": "not found"}, 404)
        with open(path, "rb") as f:
            body = f.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        url = urllib.parse.urlparse(self.path)
        if url.path in STATIC:
            return self._file(*STATIC[url.path])
        m = I18N_RE.match(url.path)
        if m:
            # 1.7.0: translations, before signing in too (the sign-in page uses them)
            return self._i18n(m.group(1), m.group(2))
        if url.path == "/login":
            # 1.6.6: a bookmark or password manager opening /login while already logged in got
            # {"error": "not found"}: go to the panel if there is a session, else the login page.
            if self._has_session() or not (cfg().get("dashboard_password") or ""):
                self.send_response(302)
                self.send_header("Location", "/")
                self.end_headers()
                return
            return self._login_page()
        if not self._auth_ok():
            return
        q = urllib.parse.parse_qs(url.query)
        try:
            if url.path in ("/", "/index.html"):
                return self._file("index.html", "text/html; charset=utf-8")
            if url.path == "/api/overview":
                c = cfg()
                mrr, mrr_err = mrr_overview(force="force" in q)
                with lock:
                    gw = dict(cache["gateway"])
                    hist = list(history)
                st = mrr_bot.load_state()
                lst, gviews = gateways_view(c)
                if mrr:
                    mrr = dict(mrr, rentals=tag_rentals(mrr.get("rentals"), lst, rental_pools(mrr.get("rentals") or [])))
                return self._json({
                    **gviews,
                    "now": time.time(), "mrr": mrr, "mrr_error": mrr_err,
                    "gateway": gw["data"], "gateway_error": gw["error"],
                    "history": hist[-(6 * 3600 // GATEWAY_POLL):] if "full" not in q else hist,
                    "bot": dict(bot_state(), actions=st.get("actions", [])[-15:]),
                    "config": {k: c.get(k) for k in EDITABLE_KNOBS},
                    "profile_id": c.get("profile_id"), "own_addresses": c.get("own_addresses"),
                    "datum_service": c.get("datum_service"),
                    "read_only": bool(c.get("read_only")), "bot_ui": bool(c.get("bot_ui")),
                    "rent_address": c.get("rent_address") or "",
                    "labels": {"coin": c.get("coin_label") or "BTC", "unit": c.get("unit_label") or "sats",
                               "alt": (c.get("alt_price") or {}).get("label")},
                    "alt_rate": alt_rate()[0],
                    "earnings": earnings_view(c),
                    **detected_view(c),
                    "pyblock": PYB[0].view() if PYB[0] else {"enabled": False},
                    "p2hash": p2h_view() if P2H[0] else {"enabled": False},
                    **_others_split(),
                    "autoticket": (dict(tickets_mod.switches(AUDIT[0]), settings=tickets_mod.settings(c, AUDIT[0]),
                                        rentals=tickets_mod.rental_overrides(AUDIT[0]),
                                        log=AUDIT[0].tickets(100)) if AUDIT[0] else None),
                })
            if url.path == "/api/setup":
                return self._json(setup_view())
            if url.path == "/api/setup/profiles":
                return self._json(pool_profiles())
            if url.path == "/api/audit":
                if not AUDIT[0]:
                    return self._json({"enabled": False})
                mrr, mrr_err = mrr_overview()
                rows = (mrr or {}).get("rentals") or []
                v = AUDIT[0].view(rows)
                lst = gw_mod.listing(cfg())
                tagged = {str(r["id"]): r for r in tag_rentals(rows, lst, AUDIT[0].pools())}
                est = rental_estimates(v["rentals"], cfg())
                for r in v["rentals"]:
                    t = tagged.get(str(r["id"])) or {}
                    r["pool"], r["gw"] = t.get("pool", ""), t.get("gw")
                    r["estimate"] = est.get(str(r["id"]))
                return self._json(dict(v, enabled=True, mrr_error=mrr_err))
            if url.path == "/api/autorent":
                if not AUTORENT[0] or c_ro():
                    return self._json({"enabled": False})
                return self._json(dict(autorent_view(), enabled=True))
            if url.path == "/api/alerts":
                if not ALERT[0] or c_ro():
                    return self._json({"enabled": False})
                return self._json(dict(ALERT[0].view(), enabled=True, telegram=telegram_view(),
                                       webhooks=WEBHOOKS[0].view() if WEBHOOKS[0] else [],
                                       regions_seen=autorent_regions()))
            if url.path == "/api/tidehash":
                with lock:      # MRR's cheapest rig from the cached overview: no MRR call here
                    low = ((((cache["mrr"].get("data") or {}).get("market")) or {}).get("lowest"))
                return self._json(TIDE.view(force="force" in q, mrr_lowest=low,
                                            fee_rate=cfg().get("fee_rate")))
            if url.path == "/api/market":
                b = q.get("budget", [None])[0]
                return self._json(market_view(float(b) if b else None, force="force" in q))
            if url.path == "/api/history":
                if not AUDIT[0]:
                    return self._json({"history": [], "favorites": []})
                h = AUDIT[0].history()
                ts = tickets_mod.settings(cfg())
                for row in h["history"]:
                    row["notice_skip"] = tickets_mod.skip_reason(row, ts)
                h["notice_on"] = tickets_mod.switches(AUDIT[0])["enabled"]
                return self._json(h)
            if url.path == "/api/ticket-draft":
                return self._json(ticket_draft(q.get("id", [""])[0]))
            if url.path == "/api/tickets":
                if not AUDIT[0]:
                    return self._json({"enabled": False})
                return self._json(dict(tickets_mod.switches(AUDIT[0]), settings=tickets_mod.settings(cfg(), AUDIT[0]),
                                       rentals=tickets_mod.rental_overrides(AUDIT[0]), log=AUDIT[0].tickets(50)))
            if url.path == "/api/rig-graph":
                return self._json(rig_graph(int(q["id"][0]), int(q.get("hours", ["24"])[0])))
            if url.path == "/api/pyblock":
                return self._json(PYB[0].view(force="force" in q) if PYB[0] else {"enabled": False})
            if url.path == "/api/p2hash":
                return self._json(p2h_view() if P2H[0] else {"enabled": False})
            if url.path == "/api/p2hash/check" and P2H[0]:
                host, port = P2H[0].gateway()
                addr, _ = p2h_address()
                if not host or not addr:
                    return self._json({"ok": False, "why": "falta el gateway público o la address"})
                return self._json(p2h_mod.probe_gateway(host, port, f"{addr}.{P2H_PREFIX[0]}check"))
            if url.path == "/api/pyblock/gateway-test" and PYB[0]:
                return self._json(PYB[0].gateway_test(force="force" in q))
            if url.path == "/api/pyblock/open" and PYB[0]:
                link = PYB[0].link(q.get("ref", [""])[0])
                if not link:
                    return self._json({"error": "sin enlace para ese pedido"}, 404)
                self.send_response(302)
                self.send_header("Location", link)
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                return
            if url.path == "/api/plan" and cfg().get("bot_ui"):
                return self._json(plan_view())
            if url.path == "/api/log":
                return self._json({"bot": bot_log() if cfg().get("bot_ui") else [], "gateway": gateway_log()})
            if url.path == "/api/mrr-calls":
                mins = q.get("minutes", ["10"])[0]
                return self._json(mrr_bot.LIMITER.stats(max(1, min(60, int(mins) if mins.isdigit() else 10))))
            return self._json({"error": "not found"}, 404)
        except Exception as e:
            return self._json({"error": str(e)}, 500)

    def do_POST(self):
        if self.path == "/login":
            return self._login()
        if not self._auth_ok():
            return
        n = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            return self._json({"error": "bad json"}, 400)
        try:
            c = cfg()
            if self.path == "/api/setup/key":
                return self._json(dict(ok=True, **link_key(body.get("key"), body.get("secret"))))
            if self.path == "/api/setup/unlink":
                return self._json(dict(ok=True, **unlink_key()))
            if self.path == "/api/setup/pyblock":
                return self._json(dict(ok=True, **set_pyblock(body.get("gateway"), body.get("address"))))
            if self.path == "/api/setup/profile":
                return self._json(dict(ok=True, **set_profile(body.get("profile_id"))))
            perms = c.get("api_permissions") or {}
            if perms and perms.get("rent") != "yes" and (self.path == "/api/rent" or (
                    self.path == "/api/extend" and not body.get("quote_only"))):
                rent = perms.get("rent", "no")
                return self._json({"ok": False, "error": f"tu clave API de MRR tiene Rent en {rent}: vincula una"
                                   " con Rent: Yes para alquilar o extender desde aquí"}, 403)
            if c.get("read_only") and (self.path in ("/api/bot", "/api/config", "/api/rent", "/api/rent-address",
                                                     "/api/pyblock/order", "/api/pyblock/cancel", "/api/pyblock/gateways", "/api/gateways",
                                                     "/api/gateways/detected", "/api/earnings", "/api/tickets/settings", "/api/own-workers",
                                                     "/api/tickets/mark")
                                     or self.path.startswith(("/api/p2hash/", "/api/alerts", "/api/autorent")) or (
                    self.path == "/api/extend" and not body.get("quote_only"))):
                return self._json({"ok": False, "error": "read-only dashboard (read_only in config.json)"}, 403)
            if not c.get("bot_ui") and self.path in ("/api/bot", "/api/config"):
                return self._json({"ok": False, "error": "the bot is switched off here (bot_ui in config.json)"}, 403)
            if self.path.startswith("/api/alerts"):
                if not ALERT[0]:
                    return self._json({"ok": False, "error": "alerts are off"}, 400)
                try:
                    if self.path == "/api/alerts":
                        edit_alerts(body)
                    elif self.path == "/api/alerts/telegram":
                        set_telegram(body.get("token"), body.get("chat_id"))
                    elif self.path == "/api/alerts/webhooks":
                        edit_webhooks(body.get("webhooks"))
                    elif self.path == "/api/alerts/test" and body.get("channel") == "webhook":
                        # 1.7.8: one webhook on its own, saved or as typed in its row
                        res = test_webhook(body)
                        view = dict(ok=res["ok"], webhook=res, telegram=telegram_view(), regions_seen=autorent_regions(),
                                    webhooks=WEBHOOKS[0].view() if WEBHOOKS[0] else [], **ALERT[0].view())
                        if not res["ok"]:
                            view["error"] = f"el webhook no lo aceptó: {res['msg']}"
                        return self._json(view, 200 if res["ok"] else 502)
                    elif self.path == "/api/alerts/test":
                        # 1.6.8: each channel is tested on its own ("nostr" with the npub as typed,
                        # "telegram" with the bot), without saving or ticking anything first
                        ch = body.get("channel")
                        if ch not in ("nostr", "telegram"):
                            s_ = alert_settings()
                            if not s_["recipient_hex"] and not (s_["telegram"] and s_["telegram_ok"]) \
                                    and not s_["webhooks_on"]:
                                raise RuntimeError("primero guarda tu npub o marca Telegram con el bot configurado")
                            ch = None
                        out = ALERT[0].test(ch, (body.get("npub") or "").strip() or None)
                        if not out["ok"]:
                            why = "ningún relay aceptó el mensaje" if out["relays"] else "no se pudo enviar"
                            if out.get("telegram") and not out["telegram"]["ok"]:
                                why += " (Telegram: " + out["telegram"]["msg"] + ")"
                            return self._json({"ok": False, "error": why, "relays": out["relays"]}, 502)
                    elif self.path == "/api/alerts/regenerate":
                        ALERT[0].regenerate()
                    elif self.path == "/api/alerts/check":
                        return self._json(dict(ok=True, result=ALERT[0].check(), telegram=telegram_view(),
                                               webhooks=WEBHOOKS[0].view() if WEBHOOKS[0] else [],
                                               regions_seen=autorent_regions(), **ALERT[0].view()))
                    else:
                        return self._json({"error": "not found"}, 404)
                except (RuntimeError, ValueError) as e:
                    return self._json({"ok": False, "error": str(e)}, 400)
                return self._json(dict(ok=True, telegram=telegram_view(), regions_seen=autorent_regions(),
                                       webhooks=WEBHOOKS[0].view() if WEBHOOKS[0] else [], **ALERT[0].view()))
            if self.path.startswith("/api/autorent"):
                if not AUTORENT[0]:
                    return self._json({"ok": False, "error": "automatic rentals are off here"}, 400)
                try:
                    if self.path == "/api/autorent":
                        edit_autorent(body)
                    elif self.path == "/api/autorent/simulate":
                        # 1.7.5: with the values in the form (sent along, not saved); never rents
                        form = body.get("settings") if isinstance(body, dict) else None
                        res = AUTORENT[0].check(force_simulate=True,
                                                settings=autorent_form_settings(form) if form else None)
                        return self._json(dict(ok=True, result=res, **autorent_view()))
                    else:
                        return self._json({"error": "not found"}, 404)
                except (RuntimeError, ValueError) as e:
                    return self._json({"ok": False, "error": str(e)}, 400)
                return self._json(dict(ok=True, **autorent_view()))
            if self.path == "/api/favorite":
                if not AUDIT[0]:
                    return self._json({"error": "audit is off"}, 400)
                AUDIT[0].favorite(int(body["rig"]), body.get("name"), bool(body.get("on", True)))
                return self._json({"ok": True})
            if self.path == "/api/blacklist":
                if not AUDIT[0]:
                    return self._json({"error": "audit is off"}, 400)
                try:
                    AUDIT[0].blacklist_set(body.get("rig"), body.get("name"), bool(body.get("on", True)))
                except ValueError as e:
                    return self._json({"ok": False, "error": str(e)}, 400)
                return self._json({"ok": True, "blacklist": AUDIT[0].blacklist()})
            if self.path == "/api/blacklist/import":
                # 1.7.4: rig ids from a list; dry_run counts first, replace needs replace_confirm too
                if not AUDIT[0]:
                    return self._json({"error": "audit is off"}, 400)
                replace = bool(body.get("replace"))
                dry = bool(body.get("dry_run"))
                if replace and not dry and not body.get("replace_confirm"):
                    return self._json({"ok": False, "error": "reemplazar la lista entera necesita confirmación"}, 400)
                try:
                    r = AUDIT[0].blacklist_import(str(body.get("text") or "")[:400000], replace=replace, dry_run=dry)
                except ValueError as e:
                    return self._json({"ok": False, "error": str(e)}, 400)
                return self._json(dict(ok=True, **r))
            if self.path == "/api/history/delete":
                if not AUDIT[0]:
                    return self._json({"error": "audit is off"}, 400)
                n = AUDIT[0].delete_history(str(body.get("rental_id") or ""))
                return self._json({"ok": n > 0, "deleted": n} if n else {"ok": False, "error": "no está en el historial"},
                                  200 if n else 404)
            if self.path == "/api/tickets/mark":
                if not AUDIT[0]:
                    return self._json({"error": "audit is off"}, 400)
                AUDIT[0].ticket_mark(body.get("rental_id"), bool(body.get("on", True)), body.get("how") or "manual")
                return self._json({"ok": True, "ticket_marks": AUDIT[0].ticket_marks()})
            if self.path == "/api/tickets/settings":
                if not AUDIT[0]:
                    return self._json({"error": "audit is off"}, 400)
                if body.get("early_progress_pct") is not None or body.get("early_max_pct") is not None:
                    try:
                        tickets_mod.set_early(AUDIT[0], body.get("early_progress_pct"), body.get("early_max_pct"))
                    except ValueError as e:
                        return self._json({"error": str(e)}, 400)
                sw = tickets_mod.set_switches(AUDIT[0], enabled=body.get("enabled"), message_owner=body.get("message_owner"),
                                              warn_early=body.get("warn_early"))
                print(f"[autoticket] switches now {sw}", file=sys.stderr, flush=True)
                return self._json(dict(ok=True, settings=tickets_mod.settings(cfg(), AUDIT[0]), **sw))
            if self.path == "/api/tickets/rental":
                # 1.7.3: one running rental's own mid-rental warning (off, or its own point)
                if not AUDIT[0]:
                    return self._json({"error": "audit is off"}, 400)
                try:
                    ov = tickets_mod.set_rental_override(AUDIT[0], body.get("rental_id"), body.get("off"),
                                                         body.get("pct", "keep"))
                except ValueError as e:
                    return self._json({"error": str(e)}, 400)
                return self._json({"ok": True, "override": ov, "rentals": tickets_mod.rental_overrides(AUDIT[0])})
            if self.path == "/api/own-workers":
                return self._json({"ok": True, "own_workers": set_own_worker(body.get("user"), bool(body.get("on", True)))})
            if self.path == "/api/rent-address":
                return self._json({"ok": True, "rent_address": set_rent_address(body.get("address"))})
            if self.path == "/api/bot":
                action = body.get("action")
                if action == "enable":
                    rc, out = sysctl("enable", "--now", "mrr-bot.timer")
                elif action == "disable":
                    rc, out = sysctl("disable", "--now", "mrr-bot.timer")
                elif action == "run":
                    rc, out = sysctl("start", "--no-block", "mrr-bot.service")
                else:
                    return self._json({"error": "unknown action"}, 400)
                return self._json({"ok": rc == 0, "output": out, "bot": bot_state()})
            if self.path == "/api/config":
                return self._json({"ok": True, "applied": write_knobs(body)})
            if self.path == "/api/rent":
                return self._json(dict(ok=True, **manual_rent(body["rig"], body["hours"])))
            if self.path == "/api/extend":
                return self._json(dict(ok=True, **extend_rental(body["rental"], body["hours"], body.get("quote_only", False))))
            if self.path == "/api/gateways/detected":
                act = str(body.get("action") or "")
                if act == "rescan":
                    detect_gateways()
                    return self._json(dict(ok=True, **detected_view(cfg())))
                if act in ("use", "save"):
                    host = None
                    if act == "save":
                        host = str(body.get("host") or "").strip()
                        if not host:
                            raise RuntimeError("escribe tu IP pública o dominio (el host del stratum)")
                    r = use_detected(str(body.get("id") or ""), host)
                    return self._json(dict(r, **detected_view(cfg())))
                return self._json({"error": "unknown action"}, 400)
            if self.path == "/api/earnings":
                try:
                    return self._json({"ok": True, "earnings": set_earnings(body)})
                except ValueError as e:
                    return self._json({"ok": False, "error": str(e)}, 400)
            if self.path == "/api/gateways":
                return self._json(dict(ok=True, **edit_pyblock_gateways(
                    str(body.get("action") or ""), str(body.get("gateway") or ""), str(body.get("name") or ""),
                    api_of(body))))
            if self.path.startswith("/api/pyblock/"):
                if not PYB[0]:
                    return self._json({"ok": False, "error": "PyBLØCK está desactivado (pyblock.enabled)"}, 400)
                try:
                    if self.path == "/api/pyblock/order":
                        o = PYB[0].create(str(body.get("package") or ""), int(body.get("qty") or 1),
                                          str(body.get("pay") or "ln"), str(body.get("client_nonce") or ""))
                        return self._json({"ok": True, "order": o})
                    if self.path == "/api/pyblock/refresh":
                        rec = PYB[0]._find(ref=str(body.get("ref") or ""))
                        if not rec:
                            return self._json({"ok": False, "error": "no existe ese pedido"}, 404)
                        return self._json({"ok": True, "order": PYB[0].public(PYB[0].refresh(rec, force=True))})
                    if self.path == "/api/pyblock/add":
                        o = PYB[0].add_external(str(body.get("order") or ""), str(body.get("worker") or ""))
                        return self._json({"ok": True, "order": o})
                    if self.path == "/api/pyblock/gateways":
                        return self._json(dict(ok=True, **edit_pyblock_gateways(
                            str(body.get("action") or ""), str(body.get("gateway") or ""), str(body.get("name") or ""),
                            api_of(body))))
                    if self.path == "/api/pyblock/cancel":
                        return self._json({"ok": True, "order": PYB[0].cancel(str(body.get("ref") or ""))})
                    if self.path == "/api/pyblock/forget":
                        PYB[0].forget(str(body.get("ref") or ""))
                        return self._json({"ok": True})
                except pyb_mod.OrderError as e:
                    return self._json({"ok": False, "error": str(e), "retryable": e.retryable,
                                       "status": e.status}, 409 if not e.retryable else 503)
                return self._json({"error": "not found"}, 404)
            if self.path.startswith("/api/p2hash/"):
                if not P2H[0]:
                    return self._json({"ok": False, "error": "P2Hash está desactivado (p2hash.enabled)"}, 400)
                p = P2H[0]
                try:
                    if self.path == "/api/p2hash/quote":
                        L = next((x for x in p.market() if x["addr"] == body.get("addr")), None)
                        if not L:
                            return self._json({"ok": False, "error": "ese anuncio ya no está"}, 404)
                        p.budget()
                        return self._json(dict(ok=True, **p.quote(L, float(body.get("hours") or 0), bool(body.get("auto")))))
                    if self.path == "/api/p2hash/rent":
                        return self._json({"ok": True, "rental": p.rent(str(body.get("addr") or ""), float(body.get("hours") or 0),
                                                                       bool(body.get("auto")))})
                    if self.path == "/api/p2hash/pay":
                        return self._json(dict(p.confirm(int(body.get("n") or 0))))
                    if self.path == "/api/p2hash/stop":
                        return self._json({"ok": p.stop()})
                    if self.path == "/api/p2hash/wallet":
                        try:
                            info = p.set_wallet(body.get("uri") or "", lambda u: write_config_key("p2hash.nwc", u))
                        except ValueError as e:
                            return self._json({"ok": False, "error": str(e)}, 400)
                        return self._json({"ok": True, "wallet": {k: v for k, v in info.items() if k != "at"}})
                    if self.path == "/api/p2hash/caps":
                        return self._json({"ok": True, "caps": p.set_caps(body.get("rental_sats"), body.get("day_sats")),
                                           "autopay": p.state.get("autopay")})
                    if self.path == "/api/p2hash/autopay":
                        on = p.set_autopay(bool(body.get("on")))
                        print(f"[p2hash] autopay now {on}", file=sys.stderr, flush=True)
                        return self._json({"ok": True, "autopay": on})
                    if self.path == "/api/p2hash/forget":
                        p.forget(int(body.get("idx")))
                        return self._json({"ok": True})
                except p2h_mod.RentError as e:
                    return self._json({"ok": False, "error": str(e)}, 409)
                return self._json({"error": "not found"}, 404)
            if self.path == "/api/gateway/kick":
                status = gateway_post_cmd(gateway_cfg(cfg(), str(body.get("gw") or gw_mod.MAIN)),
                                          {"cmd": "kill_client", "tid": int(body["tid"]), "cid": int(body["cid"])})
                threading.Thread(target=poll_gateway, daemon=True).start()
                return self._json({"ok": status < 400, "status": status})
            return self._json({"error": "not found"}, 404)
        except Exception as e:
            return self._json({"ok": False, "error": str(e)}, 500)


# A client that goes away before its answer is written (a closed tab, a cancelled sparkline
# request) is normal: no traceback for it (1.6.5).
QUIET_NET_ERRORS = (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError)


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        if isinstance(sys.exc_info()[1], QUIET_NET_ERRORS):
            return
        super().handle_error(request, client_address)


_INSTANCE = [None]


def single_instance(path, wait=90, sleep=1.0):
    """Hold an exclusive lock on `path` for the life of the process (1.6.5): two dashboards on
    the same data (a platform restarting the app while the old process still runs) would
    share audit.db and the state files. Waits up to `wait` s for the other one to go, then
    gives up with an error."""
    import fcntl
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    f = open(path, "a+")
    t0, told = time.time(), False
    while True:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except (BlockingIOError, PermissionError):
            if time.time() - t0 >= wait:
                f.close()
                raise SystemExit(f"[startup] another MRR Command Center is still running on {os.path.dirname(path)}"
                                 f" (lock {path}); not starting a second one")
            if not told:
                print(f"[startup] another MRR Command Center holds {path}; waiting for it to stop", file=sys.stderr, flush=True)
                told = True
            time.sleep(sleep)
    f.seek(0)
    f.truncate()
    f.write(f"{os.getpid()}\n")
    f.flush()
    _INSTANCE[0] = f
    return f


def main():
    single_instance(os.path.join(os.path.dirname(mrr_bot.CONFIG_PATH), ".dashboard.lock"))
    raw = ensure_dashboard_config()
    load_history()
    c = cfg()
    a = audit_mod.settings(c)
    if a["enabled"]:
        AUDIT[0] = audit_mod.Audit(DATA, c)
        AUDIT[0].rent_permission = lambda: audit_mod.rent_permission(cfg())   # 1.7.8: no rewrites with a Read key
        AUDIT[0].has_switch = not PACKAGED     # assign_workers is always on in the packaged app
        AUDIT_PREFIX[0] = a["worker_prefix"]
        # Always started: with no key linked yet each pass just fails quietly, and it
        # picks the key up as soon as one is linked from the dashboard.
        threading.Thread(target=audit_mod.sync_loop, daemon=True,
                         args=(AUDIT[0], lambda: mrr_api(cfg()), lambda api: mrr_bot.save_state(api.state))).start()
    p = pyb_mod.settings(c)
    if p.get("enabled", True):
        PYB_PREFIX[0] = p.get("worker_prefix") or "pyb"
        PYB[0] = pyb_mod.PyBlock(DATA, cfg, notify=mrr_bot.telegram, gateway_clients=gateway_clients,
                                 mrr_ref=mrr_ref_sats, address_fallback=profile_address, analyse=pyb_analyse,
                                 on_finish=pyb_finished)
        threading.Thread(target=PYB[0].loop, daemon=True).start()
    h = p2h_mod.settings(c)
    if h.get("enabled", True):
        P2H_PREFIX[0] = h.get("worker_prefix") or "p2h"
        P2H[0] = p2h_mod.P2Hash(DATA, cfg, measure=p2h_measure, notify=mrr_bot.telegram, address_fn=p2h_address,
                                analyse=pyb_analyse, on_finish=p2h_finished)
        P2H[0].start()
    threading.Thread(target=detect_loop, daemon=True, name="detect gateways").start()
    threading.Thread(target=lambda: EARN.view(cfg()), daemon=True, name="earnings").start()   # first read now
    threading.Thread(target=gateway_loop, daemon=True).start()
    threading.Thread(target=others_loop, daemon=True, name="other gateways").start()
    # 1.7.8: webhooks get the same notices as the Telegram bot (last results next to config.json)
    WEBHOOKS[0] = wh_mod.Webhooks(webhook_hooks, path=os.path.join(os.path.dirname(mrr_bot.CONFIG_PATH), "webhooks.json"))
    for obj, ev in ((PYB[0], "pyblock"), (P2H[0], "p2hash")):
        if obj:
            obj.notify = (lambda e: lambda c_, t: notice(c_, t, e))(ev)
    if not c.get("read_only"):
        # next to config.json (MRR_DATA_DIR in the packaged app), so updates keep the key
        ALERT[0] = alerts_mod.PriceAlert(alert_settings, alert_market, alert_lists, alert_ctx,
                                         path=os.path.join(os.path.dirname(mrr_bot.CONFIG_PATH), "price_alert.json"),
                                         telegram=lambda text: mrr_bot.telegram_send(cfg(), text),
                                         graph=lambda rid: rig_graph(rid, 24, 48), webhooks=WEBHOOKS[0])
        threading.Thread(target=ALERT[0].loop, daemon=True, name="price alerts").start()
        AUTORENT[0] = autorent_mod.AutoRent(
            os.path.join(os.path.dirname(mrr_bot.CONFIG_PATH), "autorent.json"), autorent_settings, autorent_market,
            autorent_busy, lambda: alert_lists()[1], alert_ctx, lambda rid: rig_graph(rid, 24, 48, priority="normal"),
            lambda rid, hours, max_cost: manual_rent(rid, hours, max_cost=max_cost, source="auto"), autorent_notify,
            read_only=c_ro, switch_off=lambda why: write_config_key("autorent.enabled", False),
            precheck_error=PrecheckError, refused_error=RentRefused,
            get_history=lambda: AUDIT[0].history()["history"] if AUDIT[0] else [])
        threading.Thread(target=AUTORENT[0].loop, kwargs={"wake": MARKET_FRESH}, daemon=True,
                         name="automatic rentals").start()
    if AUDIT[0]:
        threading.Thread(target=ticket_loop, daemon=True).start()
    port = int(c.get("dashboard_port") or raw.get("dashboard_port") or 7160)
    srv = Server(("0.0.0.0", port), Handler)
    print(f"MRR Command Center on http://0.0.0.0:{port}/ (user: any, password in config.json)", flush=True)
    try:
        srv.serve_forever()
    finally:
        save_history()


if __name__ == "__main__":
    main()
