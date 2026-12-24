"""TideHash (https://tidehash.com): a read-only look at its hashrate market (1.7.1).

Public API, no key. The panel reads three GET endpoints at most every few minutes
(TideHash asks for nothing faster than 5-10 s), through a budget of its own
(ratelimit.Limiter, low priority), and shows the minimum bid, free capacity, whether
orders are open and the top of its orderbook. Ordering is done on tidehash.com: their
order API is private, so the panel never creates anything there.

Config: "tidehash": {"enabled": true, "url": "https://tidehash.com", "refresh_s": 180}.
On errors the last good reading stays (with the error beside it); nothing is raised.
"""
import json
import threading
import time
import urllib.request

import ratelimit

DEFAULTS = {"enabled": True, "url": "https://tidehash.com", "refresh_s": 180, "top_bids": 8}
LIMITER = ratelimit.Limiter(per_min=6, waits={"high": 5.0, "normal": 5.0, "low": 2.0})


def settings(cfg):
    out = dict(DEFAULTS)
    raw = (cfg or {}).get("tidehash")
    if isinstance(raw, dict):
        out.update({k: v for k, v in raw.items() if k in DEFAULTS})
    out["enabled"] = bool(out["enabled"])
    try:
        out["refresh_s"] = max(60, int(out["refresh_s"]))
    except (TypeError, ValueError):
        out["refresh_s"] = DEFAULTS["refresh_s"]
    out["url"] = str(out["url"] or DEFAULTS["url"]).rstrip("/")
    return out


def _num(v):
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def http_get(url, timeout=15):
    req = urllib.request.Request(url, headers={"User-Agent": "mrr-dashboard/1.7.6", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def parse(pricing, stats, book, top=8):
    """The box's data from the three answers (each may be None if it failed)."""
    pricing, stats, book = pricing or {}, stats or {}, book or {}
    btc_usd = _num(pricing.get("btc_usd"))
    min_bid = _num(pricing.get("min_bid_usd_th_day"))
    if min_bid is None:
        min_bid = _num(book.get("base_price_usd_th_day"))

    def btc(usd):
        return usd / btc_usd if usd is not None and btc_usd else None

    bids = []
    for b in book.get("bids") or []:
        if not isinstance(b, dict):
            continue
        p = _num(b.get("price_usd_th_day"))
        if p is None:
            continue
        bids.append({"price_usd_th_day": p, "price_btc_th_day": btc(p), "speed_ths": _num(b.get("speed_ths")),
                     "current_ths": _num(b.get("current_ths")), "remaining_th_days": _num(b.get("remaining_th_days")),
                     "eta_hours": _num(b.get("eta_hours")), "state": str(b.get("state") or "")[:20]})
    bids.sort(key=lambda b: -b["price_usd_th_day"])
    avail = _num(stats.get("available_ths"))
    if avail is None:
        avail = _num(book.get("available_ths"))
    cap = _num(stats.get("capacity_ths"))
    if cap is None:
        cap = _num(book.get("capacity_ths"))
    return {
        "min_bid_usd_th_day": min_bid, "min_bid_btc_th_day": btc(min_bid),
        "min_order_usd": _num(pricing.get("min_order_usd")), "btc_usd": btc_usd,
        "orders_open": (bool(pricing["orders_open"]) if "orders_open" in pricing else None),
        "available_ths": avail, "capacity_ths": cap,
        "allocated_ths": _num(stats.get("allocated_ths")), "hashrate_ths": _num(stats.get("hashrate_ths")),
        "connected_miners": _num(stats.get("connected_miners")),
        "bids": bids[:max(1, int(top))], "bids_total": len(bids),
        "updated_at": pricing.get("updated_at") or stats.get("updated_at"),
    }


def compare(tide_btc_th_day, mrr_lowest_btc_th_day, fee_rate):
    """TideHash's minimum bid against the cheapest MRR rig with MRR's fee, both in BTC per TH per
    day (each is paid per TH-day delivered). pct > 0: TideHash is dearer. None if a side is missing."""
    try:
        tide, low, fee = float(tide_btc_th_day), float(mrr_lowest_btc_th_day), float(fee_rate or 0)
    except (TypeError, ValueError):
        return None
    if tide <= 0 or low <= 0:
        return None
    mrr = low * (1 + fee)
    return {"mrr_btc_th_day": low, "mrr_fee_btc_th_day": mrr, "fee_rate": fee,
            "tide_btc_th_day": tide, "pct": (tide / mrr - 1) * 100, "cheaper": tide < mrr}


class TideHash:
    def __init__(self, cfg_fn, get=http_get, clock=time.time, limiter=LIMITER):
        self.cfg_fn, self.get, self.clock, self.limiter = cfg_fn, get, clock, limiter
        self.lock = threading.Lock()
        self.data, self.at, self.error, self.tried = None, 0.0, None, 0.0
        self.raw = {}                 # last good answer of each endpoint

    def _read(self, base, path):
        key = f"GET {path}"
        self.limiter.acquire("low", key)
        try:
            out = self.get(base + path)
        except Exception:
            self.limiter.note(key, "low", "error")
            raise
        self.limiter.note(key, "low", "ok")
        return out

    def view(self, force=False, mrr_lowest=None, fee_rate=None):
        """The box; with MRR's cheapest price (BTC/TH/day, from the cached overview) and its fee
        rate, also the comparison."""
        v = self._view(force)
        if v.get("enabled") and v.get("data"):
            v["vs_mrr"] = compare(v["data"].get("min_bid_btc_th_day"), mrr_lowest, fee_rate)
        return v

    def _view(self, force=False):
        s = settings(self.cfg_fn())
        if not s["enabled"]:
            return {"enabled": False}
        with self.lock:
            now = self.clock()
            # never more often than refresh_s (force: the market button, still >= 60 s apart)
            wait = 60 if force else s["refresh_s"]
            if now - self.tried >= wait:
                self.tried = now
                answers, errs = {}, []
                for name, path in (("pricing", "/api/pricing"), ("stats", "/api/stats"),
                                   ("book", "/api/orderbook")):
                    try:
                        answers[name] = self._read(s["url"], path)
                    except Exception as e:      # noqa: BLE001 (quietly: the box says it)
                        answers[name] = None
                        errs.append(f"{path}: {str(e)[:80]}")
                if any(answers.values()):
                    for k, v in answers.items():
                        if v is not None:
                            self.raw[k] = v
                    self.data, self.at = parse(self.raw.get("pricing"), self.raw.get("stats"),
                                               self.raw.get("book"), s["top_bids"]), now
                self.error = "; ".join(errs) or None
            return {"enabled": True, "url": s["url"], "data": self.data, "at": self.at or None,
                    "error": self.error}
