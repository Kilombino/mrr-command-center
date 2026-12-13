"""Find the DATUM gateways installed next to the panel (1.7.0).

A packaged panel (Umbrel, StartOS) used to read one DATUM app only, wired in by the
platform. Here it looks for every DATUM it can reach, with its stratum port and its status
page, so the "Tus gateways" card can offer them and a single one is used without asking.

Where the facts come from:

- hints: what the platform tells the panel, a JSON list in the file MRR_DATUM_HINTS (the
  Umbrel app's pre-start hook writes it from each DATUM app's datum_gateway_config.json:
  stratum.listen_port, api.listen_port, api.admin_password, and the container the app's
  proxy points at) or in the variable MRR_DATUM_HINTS_JSON (the StartOS package, from its
  optional dependencies). The stratum port is only known this way: DATUM's status page
  and its /config page do not show it.
- KNOWN: the DATUM apps of the Umbrel stores we know, with their container names, API
  port and stratum port, for when there is no hint (an older hook, a moved file).
- probes: the status page must answer with DATUM's page ("DATUM Gateway"), and the
  stratum port must answer a mining.subscribe, so a stale hint is never offered as live.

Nothing here writes anything; the dashboard decides what to adopt.
"""
import concurrent.futures
import json
import os
import re
import socket
import time
import urllib.request

# Umbrel apps that run a DATUM gateway: app id -> what its docker-compose.yml and default
# datum_gateway_config.json say. "hosts" are what the app's proxy points at (container
# name or fixed IP on umbrel_main_network). "chain": blake2b (Bitcoin BLAKE2b, BTC) or
# sha256 (the old chain: shown with a warning, never adopted on its own).
KNOWN = {
    "kilombino-datum-convoy": {"name": "DATUM CONVOY", "store": "Kilombino",
                               "hosts": ["10.21.21.94", "kilombino-datum-convoy_gateway_1"],
                               "api_port": 7152, "stratum_port": 23338, "chain": "blake2b"},
    "btc-datum": {"name": "DATUM (blake2b)", "store": "Horizon",
                  "hosts": ["btc-datum_datum_1"], "api_port": 21009, "stratum_port": 23339, "chain": "blake2b"},
    "paulscode-datum-gateway-blake2b": {"name": "Datum (BLAKE2b)", "store": "paulscode",
                                        "hosts": ["10.21.21.69", "paulscode-datum-gateway-blake2b_gateway_1"],
                                        "api_port": 7152, "stratum_port": 23342, "chain": "blake2b"},
    "paulscode-datum-blake2b": {"name": "Datum (BLAKE2b) Companion", "store": "paulscode",
                                "hosts": ["10.21.21.63", "paulscode-datum-blake2b_gateway_1"],
                                "api_port": 7152, "stratum_port": 23336, "chain": "blake2b"},
    "pyblock-datum-carousel": {"name": "CAROUSEL", "store": "PyBLØCK",
                               "hosts": ["pyblock-datum-carousel_datum_1"], "api_port": 21008,
                               "stratum_port": 23338, "chain": "blake2b"},
    "pyblock-datum-carousel-fallback": {"name": "CAROUSEL Fallback", "store": "PyBLØCK",
                                        "hosts": ["pyblock-datum-carousel-fallback_datum_1"], "api_port": 21013,
                                        "stratum_port": 23343, "chain": "blake2b"},
    "pyblock-datum-chirp": {"name": "CHIRP", "store": "PyBLØCK",
                            "hosts": ["pyblock-datum-chirp_datum_1"], "api_port": 21011,
                            "stratum_port": 23341, "chain": "blake2b"},
    "pyblock-datum-chirp-fallback": {"name": "CHIRP Fallback", "store": "PyBLØCK",
                                     "hosts": ["pyblock-datum-chirp-fallback_datum_1"], "api_port": 21014,
                                     "stratum_port": 23344, "chain": "blake2b"},
    "pyblock-datum-wavicles": {"name": "WAVICLES", "store": "PyBLØCK",
                               "hosts": ["pyblock-datum-wavicles_datum_1"], "api_port": 21012,
                               "stratum_port": 23342, "chain": "blake2b"},
    "pyblock-datum-wavicles-fallback": {"name": "WAVICLES Fallback", "store": "PyBLØCK",
                                        "hosts": ["pyblock-datum-wavicles-fallback_datum_1"], "api_port": 21015,
                                        "stratum_port": 23345, "chain": "blake2b"},
    "datum": {"name": "DATUM", "store": "Umbrel",
              "hosts": ["datum_datum_1"], "api_port": 21000, "stratum_port": 23334, "chain": "sha256"},
    "paulscode-datum-gateway-sha256": {"name": "Datum (SHA256)", "store": "paulscode",
                                       "hosts": ["10.21.21.67", "paulscode-datum-gateway-sha256_gateway_1"],
                                       "api_port": 7152, "stratum_port": 23340, "chain": "sha256"},
    "paulscode-datum-sha256": {"name": "Datum (SHA256) Companion", "store": "paulscode",
                               "hosts": ["10.21.21.65", "paulscode-datum-sha256_gateway_1"],
                               "api_port": 7152, "stratum_port": 23338, "chain": "sha256"},
}

HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,120}$")
URL_RE = re.compile(r"^https?://[A-Za-z0-9.\-\[\]:]+(:[0-9]{1,5})?/?$")


def _port(v):
    try:
        v = int(v)
    except (TypeError, ValueError):
        return 0
    return v if 0 < v < 65536 else 0


def clean_hint(h):
    """One hint as the panel keeps it, or None when it says nothing usable.
    {"id", "name", "store", "version", "chain", "stratum_port", "api_url" or hosts+api_port,
    "user", "password"}."""
    if not isinstance(h, dict):
        return None
    hid = str(h.get("id") or "").strip()[:80]
    if not hid:
        return None
    known = KNOWN.get(hid) or {}
    out = {"id": hid, "name": str(h.get("name") or known.get("name") or hid).strip()[:60],
           "store": str(h.get("store") or known.get("store") or "").strip()[:30],
           "version": str(h.get("version") or "").strip().strip('"')[:30],
           "chain": h.get("chain") if h.get("chain") in ("blake2b", "sha256") else known.get("chain") or "",
           "stratum_port": _port(h.get("stratum_port")) or _port(known.get("stratum_port")),
           "user": str(h.get("user") or "admin")[:64] or "admin",
           "password": str(h.get("password") or "")}
    urls = []
    if h.get("api_url") and URL_RE.match(str(h["api_url"]).strip()):
        urls.append(str(h["api_url"]).strip().rstrip("/"))
    api_port = _port(h.get("api_port")) or _port(known.get("api_port"))
    hosts = [x for x in ([h.get("host")] if h.get("host") else []) + list(h.get("hosts") or [])
             + list(known.get("hosts") or []) if isinstance(x, str) and HOST_RE.match(x)]
    if api_port:
        urls += [f"http://{x}:{api_port}" for x in hosts]
    out["api_urls"] = list(dict.fromkeys(urls))
    return out


def load_hints(env=None):
    """The platform's hints (file MRR_DATUM_HINTS and/or MRR_DATUM_HINTS_JSON), cleaned."""
    env = os.environ if env is None else env
    raw = []
    path = env.get("MRR_DATUM_HINTS") or ""
    if path and os.path.isfile(path):
        try:
            with open(path) as f:
                v = json.load(f)
            raw += v if isinstance(v, list) else (v.get("gateways") or [])
        except (OSError, ValueError, AttributeError):
            pass
    if env.get("MRR_DATUM_HINTS_JSON"):
        try:
            v = json.loads(env["MRR_DATUM_HINTS_JSON"])
            raw += v if isinstance(v, list) else []
        except ValueError:
            pass
    out, seen = [], set()
    for h in raw:
        c = clean_hint(h)
        if c and c["id"] not in seen:
            seen.add(c["id"])
            out.append(c)
    return out


def candidates(hints, probe_known=False):
    """The hints, plus (probe_known) every KNOWN app no hint names, to be probed."""
    out = list(hints)
    if probe_known:
        have = {h["id"] for h in hints}
        out += [clean_hint({"id": k}) for k in KNOWN if k not in have]
    return out


def page_info(html):
    """What a DATUM status page says about its miners: {"subscriptions", "hashrate_th"}."""
    text = re.sub(r"<[^>]+>", "\n", html)
    lines = [x.strip() for x in text.splitlines() if x.strip()]
    out = {"subscriptions": 0, "hashrate_th": 0.0}
    for i, l in enumerate(lines[:-1]):
        nxt = lines[i + 1]
        if l.startswith("Total Work Subscriptions"):
            m = re.match(r"(\d+)", nxt)
            out["subscriptions"] = int(m.group(1)) if m else 0
        elif l.startswith("Estimated Hashrate"):
            m = re.match(r"([0-9.]+)\s*([kMGTPE]?)h", nxt, re.I)
            if m:
                mult = {"": 1e-12, "k": 1e-9, "m": 1e-6, "g": 1e-3, "t": 1.0, "p": 1e3, "e": 1e6}[m.group(2).lower()]
                out["hashrate_th"] = round(float(m.group(1)) * mult, 3)
    return out


def probe_page(url, timeout=3.0, opener=None):
    """DATUM's status page at `url` ("/", no password needed): page_info() of it, or None
    when nothing answers there or what answers is not DATUM."""
    try:
        req = urllib.request.Request(url.rstrip("/") + "/", headers={"User-Agent": "mrr-dashboard/1.7"})
        with (opener or urllib.request.urlopen)(req, timeout=timeout) as r:
            body = r.read(262144).decode(errors="replace")
    except Exception:
        return None
    if "DATUM Gateway" not in body and "DATUM GATEWAY" not in body:
        return None
    return page_info(body)


def probe_stratum(host, port, timeout=3.0):
    """True when host:port speaks stratum: a mining.subscribe gets a JSON-RPC reply with id 1.
    DATUM counts it as a connection for a moment; nothing is mined."""
    try:
        with socket.create_connection((host, int(port)), timeout=timeout) as s:
            s.settimeout(timeout)
            s.sendall(b'{"id":1,"method":"mining.subscribe","params":["mrr-command-center/probe"]}\n')
            buf = b""
            end = time.time() + timeout
            while b"\n" not in buf and time.time() < end and len(buf) < 65536:
                chunk = s.recv(4096)
                if not chunk:
                    break
                buf += chunk
        for line in buf.split(b"\n"):
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if isinstance(msg, dict) and msg.get("id") == 1 and ("result" in msg or "error" in msg):
                return True
        return False
    except (OSError, ValueError):
        return False


def host_of(url):
    m = re.match(r"^https?://\[?([^\]/]+?)\]?(?::[0-9]+)?/?$", url or "")
    return m.group(1) if m else ""


def detect(hints, probe_known=False, page=probe_page, stratum=probe_stratum):
    """[{id, name, store, version, chain, stratum_port, api_url, user, has_password, page_ok,
    stratum_ok, source}] for every candidate whose status page answers (or that a hint
    names). `api_url` is the first of its addresses that answered. Passwords stay inside:
    `password` is returned for the dashboard and never sent to the browser (see public())."""
    hinted = {h["id"] for h in hints}

    def one(c):
        url, info = "", None
        for u in c["api_urls"]:
            info = page(u)
            if info is not None:
                url = u
                break
        if not url and c["id"] not in hinted:
            return None                        # a known app that is not here
        st_ok = bool(url and c["stratum_port"] and stratum(host_of(url), c["stratum_port"]))
        return {"id": c["id"], "name": c["name"], "store": c["store"], "version": c["version"],
                "chain": c["chain"], "stratum_port": c["stratum_port"],
                "api_url": url or (c["api_urls"][0] if c["api_urls"] else ""),
                "user": c["user"], "password": c["password"], "has_password": bool(c["password"]),
                "page_ok": bool(url), "stratum_ok": st_ok,
                "subscriptions": (info or {}).get("subscriptions", 0),
                "hashrate_th": (info or {}).get("hashrate_th", 0.0),
                "source": "hint" if c["id"] in hinted else "probe"}

    # in parallel: a name that does not resolve or an address with nothing behind it takes
    # seconds, and there are a dozen known apps to try
    cands = candidates(hints, probe_known)
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        res = list(ex.map(one, cands))
    return [r for r in res if r]


def usable(found):
    """The detected gateways the panel may adopt on its own: a BLAKE2b (or unknown-chain)
    DATUM whose status page answers."""
    return [g for g in found if g["page_ok"] and g["chain"] != "sha256"]


def public(found, adopted_id=None):
    """The detected list for the browser: never the passwords."""
    return [dict({k: v for k, v in g.items() if k != "password"}, adopted=g["id"] == adopted_id)
            for g in found]


def api_of(g):
    """A detected gateway's status page as the panel's "gateway" config."""
    return {"url": g["api_url"], "user": g.get("user") or "admin", "password": g.get("password") or "",
            "stratum_port": int(g.get("stratum_port") or 0), "name": g.get("name") or "",
            "detected": g["id"]}


def choose(found, current):
    """Which detected gateway the panel should read as its main one, or None to leave things
    as they are. `current` is the "gateway" config in use: {"detected": id} when it came
    from a previous detection, {} or None when there is none.
    - a gateway the user set (no "detected") is never replaced;
    - a detected one that is still found stays (its address may have moved: take the new one);
    - otherwise, exactly one usable gateway is adopted; with several, the only one with
      miners on it; else the user picks."""
    current = current or {}
    if current.get("url") and not current.get("detected"):
        return None
    ok = usable(found)
    if current.get("detected"):
        same = next((g for g in ok if g["id"] == current["detected"]), None)
        if same:
            return same if (same["api_url"] != current.get("url") or same.get("password") != current.get("password")
                            or int(same.get("stratum_port") or 0) != int(current.get("stratum_port") or 0)) else None
    if len(ok) == 1:
        return ok[0]
    busy = [g for g in ok if g.get("subscriptions")]
    return busy[0] if len(busy) == 1 else None
