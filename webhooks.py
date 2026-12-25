"""Webhooks (1.7.8): the panel's notices also to any URL you give, optional like Telegram and Nostr.

Each webhook is {id, label, url, enabled, format, events} in config.json "webhooks" (a list, at
most MAX_HOOKS). Every notice the panel sends (price alerts, automatic rentals, manual rentals
and extensions, the automatic ticket, PyBLØCK and P2Hash) goes to every enabled webhook; one set
to events "price" only gets the price alerts and the tests.

Formats (format "auto" = detected from the URL, or chosen by hand):
  * ntfy (ntfy.sh or your own server): POST of the plain text, with Title, Tags, Priority and,
    when the notice has a rig or rental link, Click headers;
  * discord: POST {"content": text} (cut at Discord's 2000 characters), mentions disabled;
  * json, for anything else: POST {"event", "title", "text", "offers": [...], "at", "source"}.

Sending: a short timeout, no retries, no redirects followed (the URL, which often carries a
secret like an ntfy topic or a Discord token, only ever goes to its own host; no proxy from the
environment either), every webhook in its own thread so a slow or failing one holds back
nothing else. The last result of each webhook is kept in webhooks.json (600, gitignored),
without the URL. URLs are masked (mask_url) in logs, results and every API answer.
"""
import base64
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

FORMATS = ("auto", "ntfy", "discord", "json")
EVENTS = ("all", "price")
PRICE_EVENTS = ("price_alert", "test")      # what a webhook set to "price" gets
MAX_HOOKS = 10
MAX_URL = 600
MAX_LABEL = 40
TIMEOUT = 8
DISCORD_MAX = 2000
NTFY_MAX = 4000                             # bytes; ntfy turns longer bodies into an attachment
DISCORD_HOSTS = ("discord.com", "discordapp.com", "ptb.discord.com", "canary.discord.com")
USER_AGENT = "mrr-command-center/1.7.8"
SOURCE = "mrr-command-center"
TITLES = {
    "price_alert": "Aviso de precio MRR",
    "test": "Prueba del MRR Command Center",
    "autorent": "Alquiler automático MRR",
    "rent": "Alquiler MRR",
    "extend": "Extensión MRR",
    "ticket": "Ticket MRR",
    "pyblock": "PyBLØCK",
    "p2hash": "P2Hash",
}
TAGS = {"price_alert": "moneybag", "test": "test_tube", "autorent": "robot", "rent": "white_check_mark",
        "extend": "white_check_mark", "ticket": "ticket", "pyblock": "pick", "p2hash": "pick"}
URL_IN_TEXT = re.compile(r"https://[^\s<>\"']+")


# ----------------------------------------------------------------------------- URLs
def check_url(url):
    """The URL as it will be used, or ValueError: only http(s), a host, no spaces."""
    url = str(url or "").strip()
    if not url:
        raise ValueError("falta la URL del webhook")
    if len(url) > MAX_URL or re.search(r"[\s\x00-\x1f\x7f]", url):
        raise ValueError("esa URL de webhook no es válida")
    try:
        p = urllib.parse.urlsplit(url)
        port = p.port
    except ValueError:
        raise ValueError("esa URL de webhook no es válida")
    if p.scheme.lower() not in ("http", "https"):
        raise ValueError("el webhook tiene que ser una URL http:// o https://")
    if not p.hostname or (port is not None and not 0 < port < 65536):
        raise ValueError("a la URL del webhook le falta el host")
    return urllib.parse.urlunsplit((p.scheme.lower(), p.netloc, p.path, p.query, ""))


def mask_url(url):
    """scheme://host[:port]/…tail: enough to tell webhooks apart, not the secret part."""
    try:
        p = urllib.parse.urlsplit(str(url or ""))
        host = p.hostname or "?"
        if p.port:
            host += f":{p.port}"
    except ValueError:
        return "(URL no válida)"
    path = p.path.strip("/")
    tail = ("…" + path[-4:]) if len(path) > 8 else ("…" if path else "")
    return f"{p.scheme or 'https'}://{host}/{tail}"


def scrub(text, url):
    """`text` (an error message, a log line) with every secret-looking piece of `url` masked."""
    text = str(text or "")
    if not url:
        return text
    try:
        p = urllib.parse.urlsplit(url)
    except ValueError:
        return text.replace(url, mask_url(url))
    pieces = [url, url.rstrip("/"), p.path, p.query, p.netloc.rpartition("@")[0]]
    pieces += [seg for seg in p.path.split("/") if len(seg) >= 6]
    pieces += [v for _, v in urllib.parse.parse_qsl(p.query) if len(v) >= 4]
    for piece in sorted({x for x in pieces if x and len(x) >= 4}, key=len, reverse=True):
        text = text.replace(piece, mask_url(url) if piece.startswith(("http://", "https://")) else "•••")
    return text


def detect_format(url):
    """ntfy, discord or json from the URL alone."""
    try:
        p = urllib.parse.urlsplit(str(url or ""))
        host = (p.hostname or "").lower()
    except ValueError:
        return "json"
    if (host in DISCORD_HOSTS or host.endswith(".discord.com")) and "/api/webhooks/" in p.path:
        return "discord"
    if "ntfy" in host.split(".")[0] or host == "ntfy.sh" or host.endswith(".ntfy.sh"):
        return "ntfy"
    return "json"


def format_of(hook):
    f = (hook or {}).get("format") or "auto"
    return detect_format(hook.get("url")) if f == "auto" else f


# ----------------------------------------------------------------------------- settings
def _bool(v):
    return v.strip().lower() in ("1", "true", "yes", "on", "sí", "si") if isinstance(v, str) else bool(v)


def hooks(raw_cfg):
    """The webhooks of a config dict, each with every key (bad entries left out)."""
    out = []
    for h in ((raw_cfg or {}).get("webhooks") or [])[:MAX_HOOKS]:
        if not isinstance(h, dict) or not h.get("id") or not h.get("url"):
            continue
        out.append({"id": str(h["id"]), "label": str(h.get("label") or "")[:MAX_LABEL],
                    "url": str(h["url"]), "enabled": bool(h.get("enabled", True)),
                    "format": h.get("format") if h.get("format") in FORMATS else "auto",
                    "events": h.get("events") if h.get("events") in EVENTS else "all"})
    return out


def wants(hook, event):
    return hook["enabled"] and (hook["events"] == "all" or event in PRICE_EVENTS)


def clean(items, old):
    """The list from the dashboard form, validated against the saved one (`old` = hooks()). A row
    with the id of a saved webhook and no URL keeps the saved URL (the form never gets it back).
    ValueError with the reason."""
    if not isinstance(items, list):
        raise ValueError("lista de webhooks no válida")
    if len(items) > MAX_HOOKS:
        raise ValueError(f"como mucho {MAX_HOOKS} webhooks")
    saved = {h["id"]: h for h in old}
    out, urls = [], set()
    for it in items:
        if not isinstance(it, dict):
            raise ValueError("lista de webhooks no válida")
        hid = str(it.get("id") or "")
        url = str(it.get("url") or "").strip()
        if not url and hid in saved:
            url = saved[hid]["url"]
        url = check_url(url)
        if url in urls:
            raise ValueError("ese webhook ya está en la lista")
        urls.add(url)
        fmt = it.get("format") or "auto"
        if fmt not in FORMATS:
            raise ValueError("formato de webhook no válido")
        ev = it.get("events") or "all"
        if ev not in EVENTS:
            raise ValueError("avisos del webhook no válidos")
        label = " ".join(str(it.get("label") or "").split())[:MAX_LABEL]
        out.append({"id": hid if hid in saved else secrets.token_hex(4), "label": label, "url": url,
                    "enabled": _bool(it.get("enabled", True)), "format": fmt, "events": ev})
    return out


def name(hook):
    return hook.get("label") or mask_url(hook.get("url"))


# ----------------------------------------------------------------------------- payloads
def offers_json(offers, unit="sats", fee_rate=0.0):
    """The price alert's offers (alerts.offer() dicts) as plain fields for the JSON format."""
    out = []
    for o in offers or []:
        try:
            out.append({"rig_id": o["id"], "name": o.get("name"),
                        "price": round(float(o["price_fee"]), 2), "price_no_fee": round(float(o["price"]), 2),
                        "fee_rate": float(fee_rate or 0), "unit": f"{unit}/TH/day",
                        "th": round(float(o.get("th") or 0), 3),
                        "min_hours": o.get("min_len") or o.get("minh"), "max_hours": o.get("maxh"),
                        "hour_price": round(float(o["hour_fee"]), 2) if o.get("hour_fee") else None,
                        "region": o.get("region") or None, "rpi": o.get("rpi"),
                        "perf30": o.get("perf30"), "last24": o.get("last24"), "perf24": o.get("perf24"),
                        "online": o.get("online"), "favorite": bool(o.get("fav")),
                        "url": f"https://www.miningrigrentals.com/rigs/{o['id']}"})
        except (KeyError, TypeError, ValueError):
            continue
    return out


def _header(value):
    """A header value: as is when ASCII, else RFC 2047 (ntfy decodes it)."""
    value = " ".join(str(value).split())
    try:
        value.encode("ascii")
        return value
    except UnicodeEncodeError:
        return "=?UTF-8?B?" + base64.b64encode(value.encode()).decode() + "?="


def _cut(text, limit):
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _cut_bytes(text, limit):
    b = text.encode()
    if len(b) <= limit:
        return b
    return b[:limit - 3].decode(errors="ignore").rstrip().encode() + "…".encode()


def payload(fmt, event, text, offers=None, at=None, title=None, click=None):
    """(body bytes, headers) of one notice in a webhook's format. `offers` = offers_json()."""
    text = str(text or "")
    title = title or TITLES.get(event, "MRR Command Center")
    if click is None:
        click = (offers or [{}])[0].get("url") if offers else None
        if not click:
            m = URL_IN_TEXT.search(text)
            click = m.group(0) if m else None
    headers = {"User-Agent": USER_AGENT}
    if fmt == "ntfy":
        warn = text.lstrip().startswith(("⚠", "✖", "❌"))
        headers.update({"Content-Type": "text/plain; charset=utf-8", "Title": _header(title),
                        "Tags": "warning" if warn else TAGS.get(event, "bell"),
                        "Priority": "4" if event == "price_alert" or warn else "3"})
        if click:
            headers["Click"] = click
        return _cut_bytes(text, NTFY_MAX), headers
    headers["Content-Type"] = "application/json"
    if fmt == "discord":
        body = {"content": _cut(text, DISCORD_MAX), "username": "MRR Command Center",
                "allowed_mentions": {"parse": []}}
    else:
        body = {"event": event, "title": title, "text": text, "offers": offers or [],
                "at": int(at or time.time()), "source": SOURCE}
        if click:
            body["url"] = click
    return json.dumps(body, ensure_ascii=False).encode(), headers


# ----------------------------------------------------------------------------- sending
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None             # the 3xx comes back as an HTTPError: the URL never leaves its host


OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)


def post(url, body, headers, timeout=TIMEOUT):
    """POST once. (ok, http status or None, short message)."""
    p = urllib.parse.urlsplit(url)
    if "@" in p.netloc:         # user:password@host -> basic auth (self-hosted ntfy)
        cred, _, hostport = p.netloc.rpartition("@")
        url = urllib.parse.urlunsplit((p.scheme, hostport, p.path, p.query, ""))
        headers = dict(headers, Authorization="Basic " + base64.b64encode(
            urllib.parse.unquote(cred).encode()).decode())
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with OPENER.open(req, timeout=timeout) as r:
            r.read(2048)
            return 200 <= r.status < 300, r.status, f"HTTP {r.status}"
    except urllib.error.HTTPError as e:
        try:
            e.close()
        except Exception:       # noqa: BLE001
            pass
        if 300 <= e.code < 400:
            return False, e.code, f"HTTP {e.code}: redirección no seguida"
        return False, e.code, f"HTTP {e.code}"
    except urllib.error.URLError as e:
        return False, None, str(getattr(e, "reason", e))[:120]
    except Exception as e:      # noqa: BLE001 - timeouts, resets, TLS...
        return False, None, (str(e) or type(e).__name__)[:120]


class Webhooks:
    """Sending and the last result of each webhook. `get_hooks()` gives hooks(config)."""

    def __init__(self, get_hooks, path=None, log=None, poster=None, timeout=TIMEOUT):
        self.get_hooks = get_hooks
        self.path = path
        self.log = log or (lambda m: print(f"[webhooks] {m}", flush=True))
        self._post = poster or post
        self.timeout = timeout
        self.lock = threading.Lock()
        self.last = self._load()

    def _load(self):
        try:
            with open(self.path) as f:
                d = json.load(f)
            return d if isinstance(d, dict) else {}
        except (OSError, TypeError, ValueError):
            return {}

    def _save(self):
        if not self.path:
            return
        tmp = self.path + ".tmp"
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump(self.last, f, indent=1)
            os.replace(tmp, self.path)
        except OSError as e:
            self.log(f"could not save the last results: {e}")

    def targets(self, event):
        return [h for h in self.get_hooks() if wants(h, event)]

    def one(self, hook, event, text, offers=None, at=None):
        """Send to one webhook now: {"id", "name", "ok", "status", "msg", "at", "event"}, never raises."""
        fmt = format_of(hook)
        try:
            body, headers = payload(fmt, event, text, offers, at)
            ok, status, msg = self._post(hook["url"], body, headers, timeout=self.timeout)
        except Exception as e:      # noqa: BLE001 - one webhook never breaks the others
            ok, status, msg = False, None, str(e)[:120] or type(e).__name__
        msg = scrub(msg, hook["url"])
        res = {"id": hook.get("id") or "", "name": name(hook), "format": fmt, "ok": bool(ok),
               "status": status, "msg": "ok" if ok else msg, "at": int(time.time()), "event": event}
        self.log(f"{event} -> {mask_url(hook['url'])} ({fmt}): {'ok' if ok else msg}")
        return res

    def send(self, event, text, offers=None, hooks_=None, wait=True, at=None):
        """Send one notice to every webhook that wants it (or `hooks_`), each in its own thread.
        wait=False returns [] at once (the notices of a click must not wait for a slow webhook)."""
        targets = self.targets(event) if hooks_ is None else list(hooks_)
        if not targets:
            return []
        if not wait:
            threading.Thread(target=self.send, args=(event, text, offers, targets, True, at), daemon=True,
                             name="webhooks").start()
            return []
        results = [None] * len(targets)

        def run(i, h):
            results[i] = self.one(h, event, text, offers, at)
        threads = [threading.Thread(target=run, args=(i, h), daemon=True) for i, h in enumerate(targets)]
        for t in threads:
            t.start()
        end = time.time() + self.timeout + 2
        for t in threads:
            t.join(max(0.0, end - time.time()))
        for i, h in enumerate(targets):
            if results[i] is None:
                results[i] = {"id": h.get("id") or "", "name": name(h), "format": format_of(h), "ok": False,
                              "status": None, "msg": "sin respuesta", "at": int(time.time()), "event": event}
        self.remember(results)
        return results

    def remember(self, results):
        with self.lock:
            for r in results:
                if r.get("id"):
                    self.last[r["id"]] = r
            known = {h["id"] for h in self.get_hooks()}
            for k in [k for k in self.last if k not in known]:
                del self.last[k]
            self._save()

    def test(self, hook, text):
        """A test message to one webhook (saved or as typed in the form)."""
        res = self.send("test", text, hooks_=[hook])[0]
        return res

    def view(self):
        """For the dashboard: everything but the URL, which is masked."""
        with self.lock:
            last = dict(self.last)
        return [{"id": h["id"], "label": h["label"], "enabled": h["enabled"], "format": h["format"],
                 "detected": detect_format(h["url"]), "events": h["events"], "url_masked": mask_url(h["url"]),
                 "last": last.get(h["id"])} for h in self.get_hooks()]
