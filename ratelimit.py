"""A budget for MRR's API, shared by everything in the dashboard process.

MRR allows 100 requests a minute per key and answers "API Limit Reached" past that.
The dashboard reads MRR from several places at once (the overview, the market card,
the sparklines, the worker audit, refunds, alerts, automatic rentals), so each call
first asks this limiter for a slot:

  * a sliding 60 s window, with a ceiling per priority: "high" (writes, the list of
    rentals) may use the whole budget, "normal" (market listing, balance, pools) less,
    and "low" (sparklines, rig prices, refunds) only what is left after that;
  * a call that finds no slot waits for one (up to 30 s high, 15 s normal, 20 s low: the
    sparklines come in a few at a time and should queue, not fail) and
    otherwise gives up with RateLimited, so a cache keeps its last good data;
  * when MRR says the limit was reached, everything pauses for a minute (backoff).

`log` keeps the last calls so /api/mrr-calls can show what was asked and what failed.
"""
import collections
import re
import threading
import time

WINDOW = 60.0


class RateLimited(RuntimeError):
    """No slot within the wait allowed for this priority (or MRR asked us to slow down)."""


def is_limit_error(err):
    s = str(err)
    return "API Limit Reached" in s or "HTTP 429" in s or "slow down" in s.lower()


_ID = re.compile(r"\d+(;\d+)*")


def endpoint_key(method, endpoint):
    """"GET /rental/{id}/pool" style key: ids folded so calls group by kind."""
    return f"{method} " + _ID.sub(lambda m: "{ids}" if ";" in m.group(0) else "{id}", endpoint.split("?")[0])


def classify(method, endpoint):
    """The priority of an MRR call by what it is."""
    if method != "GET":
        return "high"                       # rent, extend, pool changes, messages: someone is waiting
    path = endpoint.split("?")[0].rstrip("/")
    if path == "/rental":
        return "high"                       # our running rentals: automatic rentals depend on it
    if path.endswith("/graph") or path.startswith("/account/transactions"):
        return "low"
    if path.startswith("/rig/"):
        return "low"                        # one rig or a batch (renewal prices)
    return "normal"                         # /rig listing, /info/algos, balance, pools, one rental


class Limiter:
    def __init__(self, per_min=60, share=None, waits=None, pause_s=60.0, clock=time.monotonic,
                 sleep=time.sleep, wall=time.time, enforce=True):
        self.per_min = int(per_min)
        self.enforce = enforce                     # False: only count (to measure)
        share = share or {"high": 1.0, "normal": 0.8, "low": 0.6}
        self.cap = {k: max(1, int(self.per_min * v)) for k, v in share.items()}
        self.waits = waits or {"high": 30.0, "normal": 15.0, "low": 20.0}
        self.pause_s = float(pause_s)
        self.clock, self.sleep, self.wall = clock, sleep, wall
        self.lock = threading.Lock()
        self.window = collections.deque()          # monotonic times of the slots given
        self.paused_until = 0.0
        self.log = collections.deque(maxlen=2000)  # (wall time, key, priority, result)

    def _prune(self, now):
        while self.window and now - self.window[0] >= WINDOW:
            self.window.popleft()

    def _wait_needed(self, prio, now):
        """Seconds until `prio` may go (0 = now)."""
        if now < self.paused_until:
            return self.paused_until - now
        self._prune(now)
        cap = self.cap.get(prio, self.cap["normal"])
        if len(self.window) < cap:
            return 0.0
        # the window must drop to cap-1 slots: the (len-cap)-th oldest has to age out
        return WINDOW - (now - self.window[len(self.window) - cap]) + 0.01

    def acquire(self, prio="normal", key=""):
        if not self.enforce:
            with self.lock:
                self.window.append(self.clock())
                self._prune(self.clock())
            return
        deadline = self.clock() + self.waits.get(prio, 10.0)
        while True:
            with self.lock:
                now = self.clock()
                need = self._wait_needed(prio, now)
                if need <= 0:
                    self.window.append(now)
                    return
            if now + need > deadline:
                self.note(key, prio, "skipped")
                raise RateLimited(f"MRR API budget used up ({self.per_min}/min); {key or 'call'} postponed")
            self.sleep(min(need, max(0.05, deadline - now)))

    def note(self, key, prio, result):
        with self.lock:
            self.log.append((self.wall(), key, prio, result))

    def limited(self):
        """MRR said "API Limit Reached": nothing goes out for a while."""
        if not self.enforce:
            return
        with self.lock:
            self.paused_until = max(self.paused_until, self.clock() + self.pause_s)

    def stats(self, minutes=10):
        """Calls per endpoint kind over the last `minutes`, with errors, plus the last minute."""
        t = self.wall()
        with self.lock:
            rows = [r for r in self.log if t - r[0] <= minutes * 60]
            paused = max(0.0, self.paused_until - self.clock())
            in_window = len(self.window)
        by = {}
        for at, key, prio, res in rows:
            e = by.setdefault(key, {"key": key, "priority": prio, "calls": 0, "errors": 0, "limited": 0,
                                    "skipped": 0, "last_min": 0})
            if res == "skipped":
                e["skipped"] += 1
                continue
            e["calls"] += 1
            if res == "limited":
                e["limited"] += 1
            elif res != "ok":
                e["errors"] += 1
            if t - at <= 60:
                e["last_min"] += 1
        sent = [r for r in rows if r[3] != "skipped"]
        return {"minutes": minutes, "per_min_budget": self.per_min, "caps": self.cap,
                "calls": len(sent), "per_min_avg": round(len(sent) / float(minutes), 1),
                "last_min": sum(1 for r in sent if t - r[0] <= 60), "in_window": in_window,
                "limited": sum(1 for r in rows if r[3] == "limited"),
                "errors": sum(1 for r in rows if r[3] not in ("ok", "skipped")),
                "skipped": sum(1 for r in rows if r[3] == "skipped"),
                "paused_s": round(paused, 1),
                "endpoints": sorted(by.values(), key=lambda e: -e["calls"])}
