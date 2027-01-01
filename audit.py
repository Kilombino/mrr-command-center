"""Rental audit: does the hashrate you pay for on MRR actually reach your gateway?

The dashboard already polls the DATUM gateway's client list every few seconds.
This module keeps those samples in a small SQLite file and, for every active
MRR rental, compares three numbers:

  * what you paid for (advertised TH/s),
  * what MRR says the rig delivered (its own average),
  * what your gateway actually accepted from that rental's worker.

How the work is counted
-----------------------
Each stratum connection has its own cumulative "shares accepted" counter.
Connections come and go (MRR's proxies reconnect every few tens of seconds),
so the work of a rental is the sum of the *increments* of every connection
that carried its worker: a connection born inside the window counts from
zero, one that already existed counts only from its first sample.

Work is counted as accepted shares x the share difficulty (vardiff) and not
from the cumulative difficulty column, because recent gateways print that
column with an SI prefix and three significant digits ("2.10E"); on a
connection that lives for days it does not move for hours.

The verdict
-----------
Share counting is a Poisson process. The test is made against the number of
shares the *contracted* hashrate should have produced in the window
(expected = TH/s x 1e12 x seconds / (vardiff x 2^32), sigma = sqrt(expected)),
never against the error of what was measured: with one share the measured
error is 100 % and would swallow any shortfall. A rental is "short" only when
it is more than 3 sigmas below the expectation.

One worker per rental
---------------------
Rented rigs all arrive through MRR's proxies, from a handful of IPs and with
changing user agents, so neither IP nor user agent tells two rentals apart.
The worker name (the part of the stratum user after the first dot) does. If
`audit.assign_workers` is on, every active rental that shares its worker with
another one gets its pool user rewritten through the MRR API to
`<address>.<worker_prefix><rental id>`. That call changes the pool of a rental
that is already paid for; it never rents or extends anything. Work recorded
before a rental got its own worker cannot be separated, so it is judged only
from that moment on.

Without that rewrite (an API key without the "rent" permission), the pool
profile can say `<address>.mrr{#rnid}`: MRR's proxy puts the rental id there,
so every rental already has its own worker (see resolve_user).
"""
import contextlib
import sys
import math
import os
import re
import sqlite3
import threading
import time

HASHES_PER_DIFF = 2 ** 32
SI = {"": 1.0, "k": 1e3, "K": 1e3, "M": 1e6, "G": 1e9, "T": 1e12, "P": 1e15, "E": 1e18, "Z": 1e21}

DEFAULTS = {
    "enabled": True,
    "db": "audit.db",            # relative to the repo directory
    "retention_days": 7,
    "assign_workers": False,     # rewrite each rental's pool user to a worker of its own
    "worker_prefix": "mrr",
    "sync_seconds": 120,
    "pool_refresh_seconds": 900,  # a known rental's pool is read again after this (new ones at once)
    "sigma": 3.0,
    "offline_after_s": 120,
    "series_hours": 6,
    "series_bucket_s": 600,
    "history_days": 7,           # finished rentals kept in the history
    "favorite_pct": 95,          # a finished rental at or above this % of what was paid...
                                 # ...with an ok/over verdict makes its rig a favourite
    "blacklist_pct": 95,         # a finished rental below this % of what was paid (the sad face)
                                 # puts its rig on the blacklist; so does a ticket opened for it
}

_lock = threading.Lock()
_status = {"ok": None, "at": 0, "error": None, "hint": None, "renamed": []}


def settings(cfg):
    out = dict(DEFAULTS)
    out.update(cfg.get("audit") or {})
    return out


def sample_key(c):
    """The name a gateway connection's work is stored under: its worker; for a rental
    connection that has none (only an address as stratum user), "@<source>:<address>",
    so a rental from another market can still be measured by its address."""
    w = c.get("worker") or None
    if w:
        return w
    lab, addr = str(c.get("label") or ""), str(c.get("address") or "")
    if addr and lab.endswith(" rental"):
        import re
        return "@%s:%s" % (re.sub(r"[^a-z0-9]+", "", lab[:-len(" rental")].lower()) or "x", addr)
    return None


def parse_diff(txt):
    """Share difficulty from a gateway cell: '4096' (plain) or '17.6T' (work, SI prefix)."""
    import re
    m = re.match(r"^\s*([0-9]+(?:\.[0-9]+)?)\s*([kKMGTPEZ]?)", str(txt or ""))
    if not m:
        return None
    v = float(m.group(1))
    return v * SI[m.group(2)] / HASHES_PER_DIFF if m.group(2) else v


def is_damaged(e):
    """A SQLite error that means the file itself is damaged (not a lock or a bad query)."""
    m = str(e).lower()
    return isinstance(e, sqlite3.DatabaseError) and ("not a database" in m or "malformed" in m)


def log(msg):
    print(f"[audit] {msg}", file=sys.stderr, flush=True)


def verdict_of(shares, expected, sigma=3.0):
    """ok / over / short / nothing / starting for `shares` received against `expected`."""
    if expected is None or expected < 10:
        return "starting"
    if not shares:
        return "nothing"
    z = (expected - shares) / math.sqrt(expected)
    return "short" if z > sigma else "over" if z < -sigma else "ok"


def mood_of(pct, verdict, sad_pct=95.0):
    """1.8.2: the face. 1 (happy) when at least what was paid reached the gateway, -1 (sad) when it
    is clearly short (beyond sigma: "short"/"nothing") AND below `sad_pct` %, 0 otherwise; None
    without figures to judge. The ticket is offered, and the rig blacklisted, only with the sad face."""
    if pct is None or verdict not in ("ok", "over", "short", "nothing"):
        return None
    if verdict in ("short", "nothing") and pct < sad_pct:
        return -1
    if verdict in ("ok", "over") and pct >= 100:
        return 1
    return 0


def judge(h, sigma=3.0, sad_pct=95.0):
    """1.8.2: one verdict for a finished rental, from which its face, its % and the ticket offer come.

    Rows saved before 1.8.2 judged the shares against the plain mean of the vardiff while the %
    came from the work (shares x their vardiff): with a vardiff that moved, a rental at 94.7 %
    could read "over". The expected shares are taken again from the % itself
    (shares / expected = pct / 100), so the verdict and the % can no longer disagree.
    Returns {"verdict", "expected_shares", "z", "mood"}."""
    v = h.get("verdict")
    exp = h.get("expected_shares")
    shares = h.get("shares") or 0
    pct = h.get("pct")
    if v in ("shared", "none", "waiting") or h.get("delivered_th") is None or pct is None:
        return {"verdict": v, "expected_shares": exp, "z": None, "mood": None}
    if shares > 0 and pct > 0:
        exp = shares * 100.0 / pct
    z = (exp - shares) / math.sqrt(exp) if exp and exp > 0 else None
    v = verdict_of(shares, exp, sigma)
    return {"verdict": v, "expected_shares": exp, "z": z, "mood": mood_of(pct, v, sad_pct)}


class Audit:
    KEEP_DAMAGED = 3        # damaged copies kept aside (audit.db.corrupt-<stamp>); older ones are deleted
    HEAL_EVERY = 60         # s: at most one runtime recovery per minute

    def __init__(self, here, cfg):
        self.s = settings(cfg)
        path = self.s["db"]
        self.path = path if os.path.isabs(path) else os.path.join(here, path)
        self.poll = 10
        self._last_prune = 0
        self._pools = {}             # rental id -> (read at, its first-priority pool): saves MRR calls
        self._put_retry = {}         # 1.7.8: rental id -> (not before, reason) after MRR refused a rewrite
        # 1.7.8: what the dashboard knows of the API key: rent_permission() -> True (Rent: Yes),
        # False (Read / No: rewrites are not even tried) or None (unknown: try, back off an hour);
        # has_switch False when audit.assign_workers cannot be turned off (the packaged app)
        self.rent_permission = lambda: None
        self.has_switch = True
        # 1.6.5: connections are opened per operation by many threads; a runtime recovery has to
        # wait until none is open (and hold new ones back) before it moves the files away.
        self._gate = threading.Condition()
        self._users = 0
        self._healing = False
        self._gen = 0
        self._healed_at = 0.0
        self.recoveries = []    # [(unix time, reason)] of this run, for the dashboard
        try:
            new_bl = self._init()
        except sqlite3.DatabaseError as e:
            # 1.6.3: a damaged audit.db ("file is not a database", "malformed", after a power cut
            # or a full disk) used to stop the dashboard from starting at all. The audit is a
            # history that rebuilds itself: keep the damaged file aside and start a new one.
            where = self._move_aside()
            log(f"{self.path} was damaged ({e}); moved aside to {where}, starting a new audit database")
            self.recoveries.append((int(time.time()), str(e)))
            new_bl = self._init()
        if new_bl:
            self._blacklist_backfill()
        try:
            self.repair_lost_workers()
        except Exception as e:
            log(f"repairing finished rentals without a worker failed: {e}")

    # ------------------------------------------------------------------ storage
    @contextlib.contextmanager
    def _connect(self):
        conn = sqlite3.connect(self.path, timeout=15)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()   # `with conn` alone commits but does not close

    @contextlib.contextmanager
    def db(self):
        """One connection for one operation. If SQLite says the file is damaged, the database is
        moved aside and recreated once (1.6.5) instead of failing every few seconds until a
        restart; the operation that found it still raises."""
        with self._gate:
            while self._healing:
                self._gate.wait()
            self._users += 1
            gen = self._gen
        damaged = None
        try:
            with self._connect() as conn:
                yield conn
        except sqlite3.DatabaseError as e:
            if is_damaged(e):
                damaged = e
            raise
        finally:
            with self._gate:
                self._users -= 1
                self._gate.notify_all()
            if damaged is not None:
                self._heal(gen, damaged)

    def _heal(self, gen, err):
        with self._gate:
            if gen != self._gen or self._healing:
                return              # another thread already did it (or is doing it)
            if time.time() - self._healed_at < self.HEAL_EVERY:
                return
            self._healing = True
            # every other connection finishes (or fails) first; a nested one in this same
            # thread would never close, so do not wait for ever
            self._gate.wait_for(lambda: self._users == 0, timeout=15)
        try:
            where = self._move_aside()
            self._init()
            log(f"{self.path} became damaged while running ({err}); moved aside to {where}, "
                "started a new audit database")
            self.recoveries.append((int(time.time()), str(err)))
        except Exception as e:      # noqa: BLE001 - never leave the gate closed
            log(f"could not recreate {self.path}: {e}")
        finally:
            with self._gate:
                self._gen += 1
                self._healed_at = time.time()
                self._healing = False
                self._gate.notify_all()

    def _move_aside(self):
        """Move audit.db and its -wal/-shm to audit.db.corrupt-<stamp>[-wal|-shm] (a stale -wal
        left next to a new file would be replayed into it) and keep only the last few."""
        stamp = time.strftime("%Y%m%d-%H%M%S")
        dest = f"{self.path}.corrupt-{stamp}"
        n = 1
        while os.path.exists(dest):
            n += 1
            dest = f"{self.path}.corrupt-{stamp}-{n}"
        for suffix in ("", "-wal", "-shm"):
            if os.path.exists(self.path + suffix):
                os.replace(self.path + suffix, dest + suffix)
        try:
            d, base = os.path.split(self.path)
            mains = sorted(f for f in os.listdir(d or ".")
                           if f.startswith(base + ".corrupt-") and not f.endswith(("-wal", "-shm")))
            for old in mains[:-self.KEEP_DAMAGED]:
                for suffix in ("", "-wal", "-shm"):
                    with contextlib.suppress(OSError):
                        os.remove(os.path.join(d, old + suffix))
        except OSError:
            pass
        return dest

    def _init(self):
        """Create/upgrade the tables. Returns True when the blacklist table is new (backfill it)."""
        with self._connect() as c:
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("""CREATE TABLE IF NOT EXISTS samples (
                ts INTEGER NOT NULL, skey TEXT NOT NULL, session_start INTEGER NOT NULL,
                worker TEXT, shares INTEGER NOT NULL, vdiff REAL)""")
            c.execute("CREATE INDEX IF NOT EXISTS i_samples_ts ON samples(ts)")
            c.execute("CREATE INDEX IF NOT EXISTS i_samples_worker ON samples(worker, ts)")
            c.execute("""CREATE TABLE IF NOT EXISTS rental_worker (
                rental_id TEXT PRIMARY KEY, worker TEXT, observe_from INTEGER, updated INTEGER)""")
            c.execute("""CREATE TABLE IF NOT EXISTS active (
                rental_id TEXT PRIMARY KEY, data TEXT NOT NULL, seen INTEGER NOT NULL)""")
            c.execute("""CREATE TABLE IF NOT EXISTS history (
                rental_id TEXT PRIMARY KEY, rig_id TEXT, rig_name TEXT, start_unix INTEGER, end_unix INTEGER,
                advertised_th REAL, mrr_average_th REAL, delivered_th REAL, pct REAL, verdict TEXT,
                shares INTEGER, expected_shares REAL, paid TEXT, currency TEXT, address TEXT, worker TEXT,
                finished INTEGER NOT NULL)""")
            c.execute("""CREATE TABLE IF NOT EXISTS favorites (
                rig_id TEXT PRIMARY KEY, rig_name TEXT, rentals INTEGER NOT NULL, avg_pct REAL, last_pct REAL,
                last_at INTEGER)""")
            cols = [r[1] for r in c.execute("PRAGMA table_info(rental_worker)")]
            if "address" not in cols:   # the payout address of the rental's pool user
                c.execute("ALTER TABLE rental_worker ADD COLUMN address TEXT")
            if "pool_host" not in cols:  # where the rental's first pool points (which gateway gets it)
                c.execute("ALTER TABLE rental_worker ADD COLUMN pool_host TEXT")
                c.execute("ALTER TABLE rental_worker ADD COLUMN pool_port INTEGER")
            hcols = [r[1] for r in c.execute("PRAGMA table_info(history)")]
            if "source" not in hcols:   # "mrr" (default), "pyblock"
                c.execute("ALTER TABLE history ADD COLUMN source TEXT")
            if "refund_amount" not in hcols:   # what MRR gave back (Credit/Refund), in the rental's currency
                c.execute("ALTER TABLE history ADD COLUMN refund_amount REAL")
                c.execute("ALTER TABLE history ADD COLUMN refund_at INTEGER")
            # tickets opened for a rental: from the panel's button ("panel") or ticked by hand ("manual",
            # for the ones opened on MRR's site). MRR has no ticket API, so this is our own record.
            c.execute("""CREATE TABLE IF NOT EXISTS ticket_marks (
                rental_id TEXT PRIMARY KEY, at INTEGER NOT NULL, how TEXT)""")
            # rigs that did not give what was paid (sad face at the end) or got a ticket: shown marked in
            # the market. Taken off by hand; "cleared" remembers when, so the same rentals don't put it back.
            new_bl = not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='blacklist'").fetchone()
            c.execute("""CREATE TABLE IF NOT EXISTS blacklist (
                rig_id TEXT PRIMARY KEY, rig_name TEXT, reasons TEXT, rental_id TEXT, pct REAL, at INTEGER NOT NULL)""")
            c.execute("CREATE TABLE IF NOT EXISTS blacklist_cleared (rig_id TEXT PRIMARY KEY, at INTEGER NOT NULL)")
            # small key/value store for settings changed from the dashboard (auto-ticket toggle)
            c.execute("CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT)")
            # one row per rental the auto-ticket acted on: never twice for the same rental
            c.execute("""CREATE TABLE IF NOT EXISTS tickets (
                rental_id TEXT PRIMARY KEY, at INTEGER NOT NULL, verdict TEXT, pct REAL, mrr_pct REAL,
                evidence TEXT, message_sent INTEGER, error TEXT)""")
        return new_bl

    def record(self, clients, poll_seconds):
        """Store one gateway poll (the parsed client list of dashboard.py)."""
        self.poll = poll_seconds
        now = int(time.time())
        rows = []
        for c in clients:
            if not c.get("subscribed") or not c.get("skey"):
                continue
            rows.append((now, c["skey"], int(now - (c.get("subbed_s") or 0)), sample_key(c),
                         int(c.get("shares_accepted") or 0), parse_diff(c.get("vdiff"))))
        with self.db() as conn:
            conn.executemany("INSERT INTO samples VALUES (?,?,?,?,?,?)", rows)
            if now - self._last_prune > 3600:
                conn.execute("DELETE FROM samples WHERE ts < ?", (now - int(self.s["retention_days"] * 86400),))
                self._last_prune = now

    # ------------------------------------------------------------------ work
    def _work(self, worker, start, end):
        """Accepted work of `worker` in [start, end]: (difficulty, shares, connections, avg vdiff, last seen).
        `worker` may also be a list of workers, measured together."""
        names = list(worker) if isinstance(worker, (list, tuple, set)) else [worker]
        cond = "worker IN (%s)" % ",".join("?" * len(names))
        with self.db() as conn:
            rows = conn.execute(
                "SELECT ts, skey, session_start, shares, vdiff FROM samples"
                f" WHERE {cond} AND ts >= ? AND ts <= ? ORDER BY skey, ts",
                (*names, int(start - 2 * self.poll), int(end + self.poll))).fetchall()
            last = conn.execute(f"SELECT MAX(ts) FROM samples WHERE {cond}", names).fetchone()[0]
        work = 0.0
        shares = 0
        prev = {}
        vd = []
        for r in rows:
            k = r["skey"]
            if k not in prev:
                # Born inside the window: count from zero. Otherwise only the increment.
                base = 0 if r["session_start"] >= start - self.poll else r["shares"]
            else:
                base = prev[k]
            prev[k] = r["shares"]
            inc = max(r["shares"] - base, 0)
            shares += inc
            work += inc * (r["vdiff"] or 0.0)
            if r["vdiff"]:
                vd.append(r["vdiff"])
        # 1.8.2: the vardiff weighted by the shares (work / shares), so that shares / expected is
        # exactly the delivered % (a plain mean of the samples' vardiff could call a rental at
        # 94.7 % "over": 105 % of the shares it should have sent at the mean difficulty)
        avg = work / shares if shares and work > 0 else (sum(vd) / len(vd) if vd else None)
        return work, shares, len(prev), avg, last

    def first_seen(self, worker, since):
        names = list(worker) if isinstance(worker, (list, tuple, set)) else [worker]
        if not names:
            return None
        with self.db() as conn:
            return conn.execute("SELECT MIN(ts) FROM samples WHERE worker IN (%s) AND ts >= ?" % ",".join("?" * len(names)),
                                (*names, int(since))).fetchone()[0]

    def expand(self, worker, since=0):
        """1.7.8: the names a pattern worker ("mrr123-{#tnid}") was seen under since `since`; a
        plain worker is itself."""
        if not is_pattern(worker):
            return [worker]
        head = worker.split("{#", 1)[0]
        rx = pattern_re(worker)
        with self.db() as conn:
            rows = conn.execute("SELECT DISTINCT worker FROM samples WHERE ts >= ? AND substr(worker, 1, ?) = ?",
                                (int(since), len(head), head)).fetchall()
        return sorted(r[0] for r in rows if r[0] and rx.match(r[0])) or [worker]

    def analyse(self, rental, worker, observe_from, shared):
        now = time.time()
        start = rental["start_unix"]
        end = rental["end_unix"]
        with self.db() as conn:
            oldest = conn.execute("SELECT MIN(ts) FROM samples").fetchone()[0] or now
        label = worker
        if is_pattern(worker):
            worker = self.expand(worker, start)
        obs = observe_from or 0
        if obs:
            # After a worker change the rig needs a moment to reconnect under the new name.
            seen = self.first_seen(worker, obs)
            if seen and seen - obs < 900:
                obs = seen - self.poll
        win_start = max(start, oldest, obs)
        win_end = min(end, now)
        elapsed = max(win_end - win_start, 1.0)
        work, shares, conns, avg_vd, last = self._work(worker, win_start, win_end)
        delivered = work * HASHES_PER_DIFF / elapsed / 1e12
        promised = rental["advertised_th"]
        vdiff = avg_vd or 4096.0
        expected = promised * 1e12 * elapsed / (HASHES_PER_DIFF * vdiff)
        sigma = math.sqrt(expected) if expected > 0 else 0.0
        z = (expected - shares) / sigma if sigma else None
        if shared:
            verdict = "shared"
        elif not last:
            verdict = "waiting"
        else:
            verdict = verdict_of(shares, expected, self.s["sigma"])
        pct = delivered / promised * 100 if promised else None
        return {
            "worker": label if isinstance(label, str) or label is None else ",".join(label), "shared": shared,
            "observed_from": int(win_start), "partial": win_start > start + 2 * self.poll,
            "elapsed_h": elapsed / 3600, "delivered_th": delivered,
            "pct": pct,
            "shares": shares, "expected_shares": expected, "z": z,
            "rel_err_pct": 100 / math.sqrt(shares) if shares else None,
            "connections": conns, "last_seen": last,
            "connected": bool(last and now - last < self.s["offline_after_s"]),
            "verdict": verdict,
            "mood": mood_of(pct, verdict, self.s["blacklist_pct"]),
        }

    def series(self, workers):
        """TH/s per worker in buckets, last `series_hours` hours (complete buckets only)."""
        bucket = int(self.s["series_bucket_s"])
        now = int(time.time())
        t0 = now - int(self.s["series_hours"] * 3600)
        t0 -= t0 % bucket
        n = (now - t0) // bucket            # the running bucket is left out: it is still filling
        out = {}
        if not workers or n < 1:
            return {"t0": t0, "bucket": bucket, "series": out}
        q = ",".join("?" * len(workers))
        with self.db() as conn:
            rows = conn.execute(
                "SELECT ts, skey, session_start, worker, shares, vdiff FROM samples"
                " WHERE ts >= ? AND worker IN (%s) ORDER BY skey, ts" % q,
                [t0 - 2 * self.poll] + list(workers)).fetchall()
        prev = {}
        for r in rows:
            k = r["skey"]
            base = prev.get(k)
            if base is None:
                base = 0 if r["session_start"] >= t0 - self.poll else None
            prev[k] = r["shares"]
            if base is None or r["ts"] < t0:
                continue
            i = (r["ts"] - t0) // bucket
            if i >= n:
                continue
            arr = out.setdefault(r["worker"], [0.0] * n)
            arr[i] += max(r["shares"] - base, 0) * (r["vdiff"] or 0.0)
        for w, arr in out.items():
            out[w] = [round(v * HASHES_PER_DIFF / bucket / 1e12, 3) for v in arr]
        return {"t0": t0, "bucket": bucket, "series": out}

    # ------------------------------------------------------------------ MRR side
    def workers(self):
        with self.db() as conn:
            return {r["rental_id"]: dict(r) for r in conn.execute("SELECT * FROM rental_worker")}

    def sync(self, api, rentals):
        """Read each active rental's pool worker; give rentals that share one a worker of their own.

        1.7.8: one rental whose pool cannot be read or rewritten no longer stops the pass. Every
        rental is remembered with the worker it really has (the old one when the rewrite failed),
        so a worker shared by several rentals is never taken for one rental's own; the error goes
        to the status, and a rental whose rewrite MRR refused for lack of permission (an API key
        without "rent") is tried again at most once an hour."""
        pools = {}
        errors = []                 # (rental id, message, permission refused)
        t = time.time()
        live = {str(r["id"]) for r in rentals}
        for rid in [k for k in self._pools if k not in live]:
            self._pools.pop(rid, None)
        for rid in [k for k in self._put_retry if k not in live]:
            self._put_retry.pop(rid, None)
        for r in rentals:
            rid = str(r["id"])
            hit = self._pools.get(rid)
            if hit and hit[1] and t - hit[0] < self.s["pool_refresh_seconds"]:
                pools[rid] = hit[1]
                continue
            try:
                p = api.call("GET", f"/rental/{r['id']}/pool")
            except Exception as e:      # noqa: BLE001 - the others are still read
                pools[rid] = hit[1] if hit else None     # what we read last, if anything
                errors.append((rid, error_text(e), False))
                continue
            top = sorted(p.get("pools") or [], key=lambda x: int(x.get("priority") or 0))
            pools[rid] = top[0] if top else None
            self._pools[rid] = (t, pools[rid])

        rigs = {str(r["id"]): (r.get("rig") or {}).get("id") if isinstance(r.get("rig"), dict) else r.get("rig_id")
                for r in rentals}

        def worker_of(rid, pool):
            return split_user((pool or {}).get("user"), rid, rigs.get(rid))[1]

        count = {}
        for rid, pool in pools.items():
            w = worker_of(rid, pool)
            count[w] = count.get(w, 0) + 1
        known = self.workers()
        now = int(time.time())
        renamed, rows, moved = [], [], set()
        try:
            can_rent = self.rent_permission()
        except Exception:       # noqa: BLE001
            can_rent = None
        read_only = 0               # rentals left on a shared worker because the key cannot rent
        for rid, pool in pools.items():
            w = worker_of(rid, pool)
            addr = split_user((pool or {}).get("user"), rid, rigs.get(rid))[0]
            obs = (known.get(rid) or {}).get("observe_from")
            if not pool and (known.get(rid) or {}).get("worker"):
                # 1.6.7: MRR stops giving a rental's pool around its end; that is not "no worker":
                # keep the one we know, or the finished rental is judged without it ("sin worker").
                continue
            kept = False
            if self.s["assign_workers"] and pool and (not w or count.get(w, 0) > 1):
                want = f"{self.s['worker_prefix']}{rid}"
                retry = self._put_retry.get(rid)
                if can_rent is False:
                    read_only += 1          # a read-only key: MRR would refuse, do not even ask
                    kept = True
                elif retry and t < retry[0]:
                    errors.append((rid, retry[1], True))         # refused before: wait for the hour
                    kept = True
                else:
                    try:
                        set_pool_user(api, rid, pool, addr, want)
                    except Exception as e:  # noqa: BLE001 - keep its worker, go on with the others
                        msg, perm = error_text(e), is_permission_error(e)
                        if perm:
                            self._put_retry[rid] = (t + PERMISSION_RETRY_S, msg)
                        errors.append((rid, msg, perm))
                        kept = True
                    else:
                        self._put_retry.pop(rid, None)
                        self._pools[rid] = (t, dict(pool, user=f"{addr}.{want}"))
                        renamed.append({"rental": rid, "from": w, "to": want, "at": now})
                        moved.add(w)
                        w, obs = want, now
            rows.append([rid, w, obs, addr, pool, kept])
        for row in rows:
            rid, w, obs, addr, pool, kept = row
            if kept and w in moved and count.get(w, 0) > 1:
                # the others left this worker just now: until their rigs reconnect under their new
                # names its shares are still mixed, so judge it from a little later
                obs = now + RECONNECT_S
            self.remember(rid, w, obs, addr, now, pool)
        self.track(api, rentals, now)
        with _lock:
            _status.update(ok=True, at=now, error=sync_error(errors, self.s["worker_prefix"], self.has_switch),
                           hint=read_only_hint(self.s["worker_prefix"]) if read_only else None,
                           renamed=(_status["renamed"] + renamed)[-20:])
        return renamed

    # ------------------------------------------------------------------ history and favourites
    def track(self, api, rentals, now):
        """Remember active rentals; when one is no longer active, judge it whole and keep the result."""
        import json
        import mrr_bot
        live = {}
        for r in rentals:
            if r.get("ended"):
                continue
            try:
                live[str(r["id"])] = {
                    "id": str(r["id"]), "rig_id": str(r["rig"]["id"]), "rig_name": r["rig"].get("name"),
                    "advertised_th": mrr_bot.to_th(r["hashrate"]["advertised"]),
                    "start_unix": int(mrr_bot.parse_mrr_time(r["start"]).timestamp()),
                    "end_unix": int(mrr_bot.parse_mrr_time(r["end"]).timestamp()),
                }
            except (KeyError, TypeError, ValueError):
                continue
        with self.db() as conn:
            gone = [dict(json.loads(row["data"])) for row in conn.execute("SELECT rental_id, data FROM active")
                    if row["rental_id"] not in live]
            for rid, d in live.items():
                conn.execute("INSERT INTO active VALUES (?,?,?) ON CONFLICT(rental_id) DO UPDATE"
                             " SET data=excluded.data, seen=excluded.seen", (rid, json.dumps(d), now))
            if live:
                # A rental that MRR's list left out once (a glitch, the rate limit) was taken
                # for finished: drop it from the history as soon as it shows up running again.
                conn.execute("DELETE FROM history WHERE rental_id IN (%s)" % ",".join("?" * len(live)), list(live))
        workers = self.workers()
        live_w = {}
        for rid in live:
            w = (workers.get(rid) or {}).get("worker")
            if w:
                live_w[w] = live_w.get(w, 0) + 1
        for d in gone:
            try:
                # 1.7.8: still sharing its worker with a running rental = it cannot be judged alone
                self.finish(api, d, now, shared=bool(live_w.get((workers.get(d["id"]) or {}).get("worker"))))
            except Exception:
                continue        # try again on the next pass
            with self.db() as conn:
                conn.execute("DELETE FROM active WHERE rental_id=?", (d["id"],))
        with self.db() as conn:
            conn.execute("DELETE FROM history WHERE finished < ?", (now - int(self.s["history_days"] * 86400),))
            conn.execute("DELETE FROM ticket_marks WHERE at < ?", (now - int((self.s["history_days"] + 2) * 86400),))

    def finish(self, api, d, now, shared=False):
        import mrr_bot
        full = api.call("GET", f"/rental/{d['id']}", priority="low")   # finished: no hurry, retried next pass
        if not full.get("ended") and int(d.get("end_unix") or 0) > now + 300:
            # not in the active list but MRR does not say it ended and its end is ahead:
            # a missing entry, not a finished rental (judge it when it really ends)
            raise RuntimeError(f"rental {d['id']} is not over yet")
        avg = (full.get("hashrate") or {}).get("average") or {}
        rig = full.get("rig") or {}
        d["rig_id"] = str(rig.get("id") or d["rig_id"])
        d["rig_name"] = rig.get("name") or d["rig_name"]
        try:
            d["end_unix"] = int(mrr_bot.parse_mrr_time(full["end"]).timestamp())
        except (KeyError, TypeError, ValueError):
            pass
        k = self.workers().get(d["id"]) or {}
        w = k.get("worker")
        a = self.analyse(d, w, k.get("observe_from"), shared) if w else None
        price = full.get("price") or {}
        row = (d["id"], d["rig_id"], d["rig_name"], d["start_unix"], d["end_unix"], d["advertised_th"],
               mrr_bot.to_th(avg) if avg else None, a and a["delivered_th"], a and a["pct"],
               a["verdict"] if a else "none", a and a["shares"], a and a["expected_shares"],
               str(price.get("paid") or ""), price.get("currency"), k.get("address"), w, now, "mrr")
        with self.db() as conn:
            conn.execute(HISTORY_INSERT, row)
            if a and a["pct"] is not None and a["verdict"] in ("ok", "over") and a["pct"] >= self.s["favorite_pct"]:
                f = conn.execute("SELECT * FROM favorites WHERE rig_id=?", (d["rig_id"],)).fetchone()
                n = (f["rentals"] if f else 0) + 1
                avg_pct = ((f["avg_pct"] or 0) * (n - 1) + a["pct"]) / n if f else a["pct"]
                conn.execute("INSERT OR REPLACE INTO favorites VALUES (?,?,?,?,?,?)",
                             (d["rig_id"], d["rig_name"], n, avg_pct, a["pct"], now))
            if a and self._sad(a):
                self._blacklist_put(conn, d["rig_id"], d["rig_name"], "sad", d["id"], a["pct"], d["end_unix"])

    # ------------------------------------------------------------------ blacklist

    def _blacklist_put(self, conn, rig_id, name, reason, rental_id, pct, when):
        """Put a rig on the blacklist for [reason] ("sad" or "ticket"), unless it was taken off after [when]."""
        rig = str(rig_id or "").strip()
        if not rig or rig == "None":
            return False
        cl = conn.execute("SELECT at FROM blacklist_cleared WHERE rig_id=?", (rig,)).fetchone()
        if cl and int(when or 0) <= cl["at"]:
            return False
        old = conn.execute("SELECT * FROM blacklist WHERE rig_id=?", (rig,)).fetchone()
        reasons = sorted(set(((old["reasons"] or "").split(",") if old else []) + [reason]) - {""})
        worst = min([x for x in (pct, old["pct"] if old else None) if x is not None], default=None)
        conn.execute("INSERT OR REPLACE INTO blacklist VALUES (?,?,?,?,?,?)",
                     (rig, name or (old["rig_name"] if old else None), ",".join(reasons),
                      str(rental_id) if rental_id is not None else (old["rental_id"] if old else None),
                      worst, int(old["at"]) if old else int(time.time())))
        return True

    def _sad(self, h):
        """The sad face of a finished rental (1.8.2: the same judgement as the face, the % and the
        ticket): clearly short (beyond sigma) and below blacklist_pct of what was paid."""
        if h.get("delivered_th") is None:
            return False
        return judge(h, self.s["sigma"], self.s["blacklist_pct"])["mood"] == -1

    def repair_lost_workers(self, workers=None):
        """1.6.7: finished MRR rentals kept as "sin worker" because their worker was forgotten when
        MRR stopped giving the rental's pool at its end. Judge them again with the worker the panel
        names (<worker_prefix><rental id>) when the gateway has its shares; `workers` can map
        other rental ids to a worker by hand. Returns the rental ids repaired."""
        workers = dict(workers or {})
        with self.db() as conn:
            rows = [dict(r) for r in conn.execute(
                "SELECT * FROM history WHERE worker IS NULL AND verdict='none' AND COALESCE(source,'mrr')='mrr'")]
        done = []
        for h in rows:
            w = workers.get(h["rental_id"]) or f"{self.s['worker_prefix']}{h['rental_id']}"
            with self.db() as conn:
                seen = conn.execute("SELECT 1 FROM samples WHERE worker=? AND ts BETWEEN ? AND ? LIMIT 1",
                                    (w, h["start_unix"], h["end_unix"] + 600)).fetchone()
            if not seen:
                continue
            a = self.analyse({"start_unix": h["start_unix"], "end_unix": h["end_unix"],
                              "advertised_th": h["advertised_th"]}, w, None, False)
            if not a:
                continue
            with self.db() as conn:
                conn.execute("UPDATE history SET worker=?, delivered_th=?, pct=?, verdict=?, shares=?, expected_shares=?"
                             " WHERE rental_id=?", (w, a["delivered_th"], a["pct"], a["verdict"], a["shares"],
                                                    a["expected_shares"], h["rental_id"]))
                if self._sad(a):
                    self._blacklist_put(conn, h["rig_id"], h["rig_name"], "sad", h["rental_id"], a["pct"], h["end_unix"])
            done.append(h["rental_id"])
        return done

    def _blacklist_backfill(self):
        """Once, when the table is new: the finished rentals and tickets already in the database."""
        with self.db() as conn:
            for h in conn.execute("SELECT * FROM history"):
                h = dict(h)
                if self._sad(h):
                    self._blacklist_put(conn, h["rig_id"], h["rig_name"], "sad", h["rental_id"], h["pct"], h["end_unix"])
            for t in conn.execute("SELECT m.rental_id, m.at, h.rig_id, h.rig_name, h.pct FROM ticket_marks m"
                                  " JOIN history h ON h.rental_id = m.rental_id"):
                self._blacklist_put(conn, t["rig_id"], t["rig_name"], "ticket", t["rental_id"], t["pct"], t["at"])

    def _rig_of(self, conn, rental_id):
        """(rig_id, rig_name, pct) of a rental, from the history or the active list."""
        h = conn.execute("SELECT rig_id, rig_name, pct FROM history WHERE rental_id=?", (str(rental_id),)).fetchone()
        if h:
            return h["rig_id"], h["rig_name"], h["pct"]
        a = conn.execute("SELECT data FROM active WHERE rental_id=?", (str(rental_id),)).fetchone()
        if a:
            d = json.loads(a["data"])
            return d.get("rig_id"), d.get("rig_name"), None
        return None, None, None

    def blacklist_ticket(self, rental_id, now=None):
        """A ticket was opened for a rental (by hand, from the panel or the automatic one): its rig goes on the list."""
        now = int(now or time.time())
        with self.db() as conn:
            rig, name, pct = self._rig_of(conn, rental_id)
            return self._blacklist_put(conn, rig, name, "ticket", rental_id, pct, now)

    def blacklist(self):
        with self.db() as conn:
            return [dict(r) for r in conn.execute("SELECT * FROM blacklist ORDER BY at DESC")]

    def blacklist_set(self, rig_id, name=None, on=True, now=None):
        """By hand: put a rig on the list ("manual") or take it off (it stays off until a new bad rental or ticket)."""
        rig = str(rig_id or "").strip()
        if not rig:
            raise ValueError("falta el rig")
        now = int(now or time.time())
        with self.db() as conn:
            if on:
                conn.execute("DELETE FROM blacklist_cleared WHERE rig_id=?", (rig,))
                self._blacklist_put(conn, rig, name, "manual", None, None, now)
            else:
                conn.execute("DELETE FROM blacklist WHERE rig_id=?", (rig,))
                conn.execute("INSERT OR REPLACE INTO blacklist_cleared VALUES (?,?)", (rig, now))

    def blacklist_import(self, text, replace=False, dry_run=False, now=None):
        """1.7.4: rigs by id from a pasted or uploaded list (see parse_rig_ids). Adds them as "import"
        and never takes anything off, unless [replace]: then every rig not in the list leaves it (as
        a manual removal would). [dry_run] only counts. Returns what it did (or would do)."""
        ids, invalid = parse_rig_ids(text)
        if not ids:
            raise ValueError("no hay ningún ID de rig válido en la lista")
        now = int(now or time.time())
        with self.db() as conn:
            have = {r["rig_id"] for r in conn.execute("SELECT rig_id FROM blacklist")}
            new = [r for r in ids if r not in have]
            gone = sorted(have - set(ids), key=int) if replace else []
            if not dry_run:
                for rig in new:
                    conn.execute("DELETE FROM blacklist_cleared WHERE rig_id=?", (rig,))
                    self._blacklist_put(conn, rig, None, "import", None, None, now)
                for rig in gone:
                    conn.execute("DELETE FROM blacklist WHERE rig_id=?", (rig,))
                    conn.execute("INSERT OR REPLACE INTO blacklist_cleared VALUES (?,?)", (rig, now))
        return {"valid": len(ids), "added": len(new), "present": len(ids) - len(new), "invalid": invalid[:20],
                "invalid_count": len(invalid), "removed": len(gone), "total": len(have) + len(new) - len(gone),
                "saved": not dry_run}

    def add_history(self, row):
        """Store a finished rental from another source (PyBLØCK): a dict with the history columns."""
        cols = ("rental_id", "rig_id", "rig_name", "start_unix", "end_unix", "advertised_th", "mrr_average_th",
                "delivered_th", "pct", "verdict", "shares", "expected_shares", "paid", "currency", "address",
                "worker", "finished", "source")
        with self.db() as conn:
            conn.execute(HISTORY_INSERT, tuple(row.get(k) for k in cols))

    def delete_history(self, rental_id):
        """Drop one finished rental from the history by hand (the favourites are kept)."""
        with self.db() as conn:
            return conn.execute("DELETE FROM history WHERE rental_id=?", (str(rental_id),)).rowcount

    # ------------------------------------------------------------------ settings and the ticket log
    def kv_get(self, k, default=None):
        import json
        with self.db() as conn:
            r = conn.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
        try:
            return json.loads(r["v"]) if r else default
        except ValueError:
            return default

    def kv_set(self, k, v):
        import json
        with self.db() as conn:
            conn.execute("INSERT OR REPLACE INTO kv VALUES (?,?)", (k, json.dumps(v)))

    def ticket_claim(self, rental_id, now, verdict, pct, mrr_pct, evidence):
        """Reserve the one ticket a rental may get. False if it already had one."""
        with self.db() as conn:
            cur = conn.execute("INSERT OR IGNORE INTO tickets (rental_id, at, verdict, pct, mrr_pct, evidence)"
                               " VALUES (?,?,?,?,?,?)", (str(rental_id), int(now), verdict, pct, mrr_pct, evidence))
            return cur.rowcount == 1

    def ticket_seen(self, rental_id):
        with self.db() as conn:
            return conn.execute("SELECT 1 FROM tickets WHERE rental_id=?", (str(rental_id),)).fetchone() is not None

    def ticket_update(self, rental_id, message_sent=None, error=None):
        with self.db() as conn:
            conn.execute("UPDATE tickets SET message_sent=?, error=? WHERE rental_id=?",
                         (None if message_sent is None else int(bool(message_sent)), error, str(rental_id)))

    def tickets(self, limit=50):
        with self.db() as conn:
            return [dict(r) for r in conn.execute("SELECT * FROM tickets ORDER BY at DESC LIMIT ?", (int(limit),))]

    def ticket_mark(self, rental_id, on=True, how="manual", now=None):
        """Record (or clear) that a ticket was opened for a rental. The first time is kept."""
        rid = str(rental_id or "").strip()
        if not rid:
            raise ValueError("falta el alquiler")
        with self.db() as conn:
            if on:
                conn.execute("INSERT OR IGNORE INTO ticket_marks VALUES (?,?,?)",
                             (rid, int(now or time.time()), how if how in ("panel", "manual") else "manual"))
                rig, name, pct = self._rig_of(conn, rid)
                self._blacklist_put(conn, rig, name, "ticket", rid, pct, int(now or time.time()))
            else:
                conn.execute("DELETE FROM ticket_marks WHERE rental_id=?", (rid,))

    def ticket_marks(self):
        with self.db() as conn:
            return {r["rental_id"]: {"at": r["at"], "how": r["how"]}
                    for r in conn.execute("SELECT * FROM ticket_marks")}

    def set_refunds(self, refunds):
        """Write MRR's refunds ({rental_id: {"amount", "at"}}) on the history rows. Returns rows changed."""
        n = 0
        with self.db() as conn:
            for rid, r in (refunds or {}).items():
                n += conn.execute("UPDATE history SET refund_amount=?, refund_at=? WHERE rental_id=?"
                                  " AND (refund_amount IS NOT ? OR refund_at IS NOT ?)",
                                  (r["amount"], r.get("at"), str(rid), r["amount"], r.get("at"))).rowcount
        return n

    def history(self):
        with self.db() as conn:
            hist = [dict(r) for r in conn.execute("SELECT * FROM history ORDER BY finished DESC")]
            favs = [dict(r) for r in conn.execute("SELECT * FROM favorites ORDER BY avg_pct DESC")]
        for h in hist:      # 1.8.2: verdict, face and ticket offer from the one judgement
            h.update(judge(h, self.s["sigma"], self.s["blacklist_pct"]))
        return {"history": hist, "favorites": favs, "history_days": self.s["history_days"],
                "favorite_pct": self.s["favorite_pct"], "ticket_marks": self.ticket_marks(),
                "blacklist": self.blacklist(), "blacklist_pct": self.s["blacklist_pct"]}

    def favorite(self, rig_id, name=None, on=True):
        with self.db() as conn:
            if on:
                conn.execute("INSERT OR IGNORE INTO favorites VALUES (?,?,0,NULL,NULL,?)",
                             (str(rig_id), name, int(time.time())))
            else:
                conn.execute("DELETE FROM favorites WHERE rig_id=?", (str(rig_id),))

    def remember(self, rid, worker, observe_from, address, now=None, pool=None):
        """Keep a rental's worker and payout address and, when `pool` (MRR's first pool of the
        rental) is given, the host and port it mines to: the gateway it belongs to."""
        host, port = None, None
        if pool:
            host = str(pool.get("host") or "") or None
            try:
                port = int(pool.get("port") or 0) or None
            except (TypeError, ValueError):
                port = None
        with self.db() as conn:
            conn.execute("INSERT INTO rental_worker (rental_id, worker, observe_from, updated, address, pool_host, pool_port)"
                         " VALUES (?,?,?,?,?,?,?)"
                         " ON CONFLICT(rental_id) DO UPDATE SET worker=excluded.worker, observe_from=excluded.observe_from,"
                         " updated=excluded.updated, address=excluded.address,"
                         " pool_host=COALESCE(excluded.pool_host, rental_worker.pool_host),"
                         " pool_port=COALESCE(excluded.pool_port, rental_worker.pool_port)",
                         (str(rid), worker, observe_from, int(now or time.time()), address, host, port))

    def pools(self):
        """{rental id: (host, port)} for the rentals whose pool is known."""
        with self.db() as conn:
            return {r["rental_id"]: (r["pool_host"], r["pool_port"]) for r in conn.execute(
                "SELECT rental_id, pool_host, pool_port FROM rental_worker WHERE pool_port IS NOT NULL")}

    def view(self, rentals):
        known = self.workers()
        active = [r for r in rentals if not r.get("ended")]
        count = {}
        for r in active:
            w = (known.get(str(r["id"])) or {}).get("worker")
            count[w] = count.get(w, 0) + 1
        out = []
        for r in active:
            k = known.get(str(r["id"])) or {}
            w = k.get("worker")
            a = self.analyse(r, w, k.get("observe_from"), count.get(w, 0) > 1) if w else None
            out.append({"id": r["id"], "rig_id": r.get("rig_id"), "rig_name": r.get("rig_name"), "advertised_th": r["advertised_th"],
                        "mrr_average_th": r.get("average_th"), "mrr_average_pct": r.get("average_pct"),
                        "left_h": r.get("left_h"), "address": k.get("address"), "analysis": a,
                        "length_h": r.get("length_h"), "max_h": r.get("maxhours"), "extensions": r.get("extensions")})
        workers = sorted({x["analysis"]["worker"] for x in out if x["analysis"]})
        names = {w: self.expand(w, time.time() - self.s["series_hours"] * 3600) for w in workers}
        ser = self.series(sorted({n for ns in names.values() for n in ns}))
        for w, ns in names.items():
            if is_pattern(w):       # one line per rental: its connections added up
                parts = [ser["series"][n] for n in ns if n in ser["series"]]
                if parts:
                    ser["series"][w] = [round(sum(v), 3) for v in zip(*parts)]
        with _lock:
            st = dict(_status)
        return {"rentals": out, "series": ser, "sync": st,
                "assign_workers": bool(self.s["assign_workers"]), "sigma": self.s["sigma"]}


RIG_URL = re.compile(r"/rigs?/(\d+)")
MAX_IMPORT = 5000


def parse_rig_ids(text):
    """1.7.4: rig ids from a list as people paste it: separated by commas, semicolons, spaces or
    new lines; a rig's MRR link counts as its id; anything after # on a line is a comment (the
    export puts the name and reasons there). Returns (ids in order without repeats, invalid tokens)."""
    ids, seen, invalid = [], set(), []
    for line in str(text or "").splitlines():
        line = line.split("#", 1)[0]
        for tok in re.split(r"[\s,;]+", line):
            tok = tok.strip()
            if not tok:
                continue
            m = RIG_URL.search(tok)
            rig = m.group(1) if m else tok
            if not rig.isdigit() or len(rig) > 12 or int(rig) == 0:
                invalid.append(tok[:40])
                continue
            rig = str(int(rig))
            if rig not in seen:
                seen.add(rig)
                ids.append(rig)
    if len(ids) > MAX_IMPORT:
        raise ValueError(f"demasiados rigs en la lista (máximo {MAX_IMPORT})")
    return ids, invalid


HISTORY_INSERT = ("INSERT OR REPLACE INTO history (rental_id, rig_id, rig_name, start_unix, end_unix, advertised_th,"
                  " mrr_average_th, delivered_th, pct, verdict, shares, expected_shares, paid, currency, address, worker,"
                  " finished, source) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)")


def top_pool(api, rid):
    """The rental's first-priority pool, as MRR returns it."""
    p = api.call("GET", f"/rental/{rid}/pool")
    top = sorted(p.get("pools") or [], key=lambda x: int(x.get("priority") or 0))
    return top[0] if top else None


# 1.7.8: MRR's variables in a pool's worker name, password or user ("Worker name variables" in
# its help center): its proxy replaces them before it logs in to your pool. {#rnid} (the rental
# id) and {#rgid} (the rig id) are the same on every connection of a rental, so they are replaced
# here too; GET /rental/<id>/pool may give the template or the value. The others change from one
# connection to the next ({#tnid} thread 1..n, {#sidx} MRR server, {#ccid}/{#ssid} connection,
# {#wname} the owner's name for the rig), so a worker with them is a pattern that the gateway
# sees under several names, measured together.
MRR_VAR = re.compile(r"\{\s*#\s*([a-z]+)\s*\}", re.I)
CONN_VARS = {"tnid": r"\d+", "sidx": r"\d+", "ccid": r"\d+", "ssid": r"[0-9A-Za-z_-]+", "wname": r"[^\s.]*"}


def resolve_user(user, rental_id=None, rig_id=None):
    """A rental's pool user with {#rnid} and {#rgid} replaced (any case, spaces inside the braces
    allowed) and the per-connection variables written the one way ("{#tnid}")."""
    def sub(m):
        k = m.group(1).lower()
        if k == "rnid" and rental_id not in (None, ""):
            return str(rental_id)
        if k == "rgid" and rig_id not in (None, ""):
            return str(rig_id)
        if k in CONN_VARS:
            return "{#" + k + "}"
        return m.group(0)
    return MRR_VAR.sub(sub, str(user or "")).strip()


def split_user(user, rental_id=None, rig_id=None):
    """(address, worker) of a rental's pool user: the worker is what follows the first dot."""
    user = resolve_user(user, rental_id, rig_id)
    if "." not in user:
        return user or None, None
    addr, w = user.split(".", 1)
    return addr.strip() or None, w.strip() or None


def is_pattern(worker):
    return isinstance(worker, str) and "{#" in worker


def pattern_re(worker):
    """The regular expression of the worker names a pattern worker shows up under."""
    out, pos = [], 0
    for m in re.finditer(r"\{#([a-z]+)\}", worker):
        out.append(re.escape(worker[pos:m.start()]))
        out.append(CONN_VARS.get(m.group(1), re.escape(m.group(0))))
        pos = m.end()
    out.append(re.escape(worker[pos:]))
    return re.compile("^" + "".join(out) + "$")


PERMISSION_RETRY_S = 3600       # a rewrite refused for lack of permission is tried again after this
RECONNECT_S = 600               # how long rigs take to show up under a new worker


def error_text(e):
    """MRR's own words for an error when it gave them (MRRError.message()), else the exception."""
    msg = None
    try:
        msg = e.message() if callable(getattr(e, "message", None)) else None
    except Exception:       # noqa: BLE001
        msg = None
    return str(msg or e or type(e).__name__)[:160]


def is_permission_error(e):
    """MRR refused because the API key lacks a permission:
    {"permission": "rent", "message": "No Permission - rental/471"} (or HTTP 403)."""
    data = getattr(e, "data", None)
    if isinstance(data, dict) and data.get("permission"):
        return True
    if getattr(e, "http", None) == 403:
        return True
    return "no permission" in error_text(e).lower()


def sync_error(errors, prefix="mrr", switch=True):
    """The status line of a pass that had errors (None = none), in Spanish like the panel.
    `switch` False: audit.assign_workers cannot be turned off here, so it is not suggested."""
    if not errors:
        return None
    n = len({rid for rid, _, _ in errors})
    if any(perm for _, _, perm in errors):
        if not switch:
            return (f"no se pudo asignar worker a {n} alquiler(es): la clave API no tiene permiso de alquiler;"
                    f" pon el worker en MRR como address.{prefix}{{#rnid}}")
        return (f"no se pudo asignar worker a {n} alquiler(es): la clave API no tiene permiso de alquiler;"
                f" desactiva «asignar workers» (audit.assign_workers) o pon el worker en MRR como address.{prefix}{{#rnid}}")
    first = errors[0][1]
    return f"no se pudo leer o asignar el worker de {n} alquiler(es): {first}"


def read_only_hint(prefix="mrr"):
    """1.7.8: the calm note when the key is read-only and some rentals share a worker."""
    return (f"Tu clave API es de solo lectura: para medir cada alquiler por separado,"
            f" pon en MRR el worker como address.{prefix}{{#rnid}}")


def rent_permission(cfg):
    """True / False from the key permissions MRR gave when the key was linked (config.json
    api_permissions, the packaged app), None when they are not known."""
    perms = (cfg or {}).get("api_permissions") or {}
    if not isinstance(perms, dict) or "rent" not in perms:
        return None
    return str(perms.get("rent")).lower() == "yes"


def set_pool_user(api, rid, pool, address, worker):
    """Point a rental's pool user at <address>.<worker> (same host, port and password)."""
    api.call("PUT", f"/rental/{rid}/pool/{pool.get('priority') or 0}", body={
        "host": pool["host"], "port": int(pool["port"]), "user": f"{address}.{worker}",
        "pass": pool.get("pass") or "x",   # MRR rejects an empty password
    })


def sync_loop(audit, make_api, save):
    while True:
        try:
            api = make_api()
            try:
                audit.sync(api, api.active_rentals())
            finally:
                save(api)
        except Exception as e:  # never take the dashboard down
            with _lock:
                _status.update(ok=False, at=int(time.time()), error=str(e)[:200])
        time.sleep(audit.s["sync_seconds"])
