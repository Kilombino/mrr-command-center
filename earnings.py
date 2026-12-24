"""What the hashrate reaching your gateway is expected to earn (1.7.0).

From a mempool.space-compatible API (default: https://mempool.kilombino.com, Bitcoin
BLAKE2b): the current difficulty and the average reward of the last 144 blocks (subsidy +
fees). One hash finds a block with probability 1 / (difficulty x 2^32), so

    sats per TH/s per day = 1e12 x 86400 / (difficulty x 2^32) x average block reward

an expected value: solo mining (DATUM without a pool) pays it only on average, with a
lot of luck either way; a pool pays it smoothed, minus its fee. Nothing here is a promise.

Rental costs are in MRR's coin; they are compared in sats of BTC through the panel's
optional second unit (config "alt_price", the same rate the market shows): without it
there is no comparison, only the sats.
"""
import json, math
import threading
import time
import urllib.request

DEFAULT_URL = "https://mempool.kilombino.com"
TTL = 900                     # 15 min: difficulty changes every 2016 blocks, rewards slowly
HASHES_PER_DIFF = 2 ** 32
WINDOW = 144                  # blocks of reward statistics


def settings(c):
    e = dict({"enabled": True, "mempool_url": DEFAULT_URL}, **(c.get("earnings") or {}))
    url = str(e.get("mempool_url") or "").strip().rstrip("/") or DEFAULT_URL
    e["mempool_url"] = url
    return e


def clean_url(v):
    """A mempool base URL as saved, or ValueError."""
    v = str(v or "").strip().rstrip("/")
    if not v:
        return DEFAULT_URL
    if not (v.startswith("https://") or v.startswith("http://")) or " " in v or len(v) > 200:
        raise ValueError("la API de mempool va como https://host (p. ej. https://mempool.kilombino.com)")
    return v


def _get(url, timeout=15):
    req = urllib.request.Request(url, headers={"User-Agent": "mrr-dashboard/1.7", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def sats_per_th_day(difficulty, reward_sats):
    """Expected sats a day for 1 TH/s at this difficulty and average block reward."""
    if not difficulty or difficulty <= 0 or not reward_sats or reward_sats <= 0:
        return None
    return 1e12 * 86400 / (float(difficulty) * HASHES_PER_DIFF) * float(reward_sats)


def difficulty_from_bits(bits):
    """Difficulty-1 units from the compact target (bits) of a block header."""
    bits = int(bits)
    exp, mant = bits >> 24, bits & 0xFFFFFF
    if not mant:
        return None
    target = mant * (1 << (8 * (exp - 3))) if exp >= 3 else mant >> (8 * (3 - exp))
    return (0xFFFF << 208) / target


def network_difficulty(base, hr, get=_get):
    """The difficulty in difficulty-1 units (one unit = 2^32 hashes per block).

    Some mempool builds for Bitcoin BLAKE2b (e.g. the Umbrel app) report currentDifficulty
    as expected hashes per block, 2^32 times larger. The tip header's bits are the same
    everywhere, so the difficulty is taken from them; the reported value is only a fallback,
    divided by 2^32 when it is clearly in hashes (it would not fit the network hashrate)."""
    try:
        d = difficulty_from_bits(get(f"{base}/api/v1/blocks")[0]["bits"])
        if d and d > 0:
            return d
    except Exception:
        pass
    diff = float(hr.get("currentDifficulty") or 0)
    hashrate = float(hr.get("currentHashrate") or 0)
    if diff > 0 and hashrate > 0:
        per_block = hashrate * 600          # hashes per 10-minute block
        if abs(math.log(diff / per_block)) < abs(math.log(diff * HASHES_PER_DIFF / per_block)):
            diff /= HASHES_PER_DIFF
    if diff > 1e18:                         # far above any difficulty-1 value: it is in hashes
        diff /= HASHES_PER_DIFF
    return diff


def fetch(base, get=_get):
    """The network figures from the API: {height, difficulty, network_hashrate (H/s),
    reward_avg (sats per block), fees_avg, blocks, sats_per_th_day, source, at}."""
    hr = get(f"{base}/api/v1/mining/hashrate/3d")
    rs = get(f"{base}/api/v1/mining/reward-stats/{WINDOW}")
    try:
        height = int(get(f"{base}/api/blocks/tip/height"))
    except Exception:
        height = int(rs.get("endBlock") or 0) or None
    diff = network_difficulty(base, hr, get)
    n = max(1, int(rs.get("endBlock") or 0) - int(rs.get("startBlock") or 0) + 1)
    reward = int(rs.get("totalReward") or 0) / n
    fees = int(rs.get("totalFee") or 0) / n
    spd = sats_per_th_day(diff, reward)
    if spd is None:
        raise ValueError("la API no ha dado dificultad o recompensa")
    return {"height": height, "difficulty": diff, "network_hashrate": float(hr.get("currentHashrate") or 0),
            "reward_avg": round(reward), "fees_avg": round(fees), "blocks": n,
            "sats_per_th_day": spd, "source": base, "at": time.time()}


class Earnings:
    """The API figures, read at most every TTL seconds (after a failure, every 2 min). The
    dashboard asks with background=True: the read runs in its own thread and the overview
    answers at once with what is cached."""

    def __init__(self, get=_get, ttl=TTL):
        self.get = get
        self.ttl = ttl
        self.data = None
        self.error = None
        self.at = 0
        self.base = None
        self._busy = threading.Lock()

    def refresh(self, base, now=None):
        if not self._busy.acquire(blocking=False):
            return
        try:
            try:
                data, err = fetch(base, self.get), None
            except Exception as e:
                data, err = None, str(e)[:160]
            if data or self.base != base:
                self.data = data
            self.error = err
            self.at = now or time.time()
            self.base = base
        finally:
            self._busy.release()

    def view(self, c, now=None, background=False):
        s = settings(c)
        if not s.get("enabled", True):
            return {"enabled": False, "mempool_url": s["mempool_url"]}
        now = now or time.time()
        stale = now - self.at > (self.ttl if self.data else 120)
        if self.base != s["mempool_url"] or stale:
            if background:
                threading.Thread(target=self.refresh, args=(s["mempool_url"],), daemon=True).start()
            else:
                self.refresh(s["mempool_url"], now)
        data = self.data if self.base == s["mempool_url"] else None
        return {"enabled": True, "mempool_url": s["mempool_url"], "network": data,
                "error": self.error if self.base == s["mempool_url"] else None}


def expected_sats(th, hours, spd):
    """Expected sats for `th` TH/s during `hours` hours."""
    if not spd or not th or th <= 0 or not hours or hours <= 0:
        return 0
    return th * spd * hours / 24


def rental(th, hours, paid_coin, fee_rate, alt_rate, spd):
    """A rental's estimate: {expected_sats, cost_sats (None without a conversion),
    ratio (expected / cost)}. paid_coin is what MRR lists as paid (without its fee)."""
    exp = expected_sats(th, hours, spd)
    cost = None
    if alt_rate and paid_coin:
        cost = float(paid_coin) * (1 + float(fee_rate or 0)) * float(alt_rate) * 1e8
    return {"expected_sats": round(exp), "cost_sats": round(cost) if cost else None,
            "ratio": (exp / cost) if cost else None}
