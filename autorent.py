"""Automatic rentals on MRR (1.6.5): rent the rigs of the market that fall inside YOUR ranges.

This spends real money, so it is fenced in:

  * Master switch OFF by default, and a "simulate" mode (on by default) that only shows
    what it would rent. Renting for real needs the switch on, simulate off, and the three
    limits set: daily budget, maximum per rental and price ceiling (and hours).
  * Daily budget over a rolling 24 h, maximum per rental (the hours are cut to fit it, or
    the rig is skipped), maximum number of automatic rentals running at once.
  * Never in a read-only dashboard; never a rig on the blacklist; never a rig you already
    have rented (by hand or automatically).
  * The rent itself is the manual one of the dashboard (same worker name address.mrr<id>,
    same payout address, same balance check), which re-reads the rig's price just before
    renting and refuses if it no longer fits the maximum per rental.
  * A notice (Telegram and/or Nostr DM, as the price alerts) for every automatic rental,
    and a log of them in autorent.json. An error after the rent was sent (timeout, an
    unexpected answer) switches the automatic rentals off and tells you.

Prices are in the dashboard's unit (sats of MRR's coin): per TH per day as the market
column (MRR's price, without its fee) and per hour with the fee, like the market table.

Settings: "autorent" in config.json (edited from the dashboard). State: autorent.json.
"""
import json
import os
import threading
import time

DEFAULTS = {
    "enabled": False,         # master switch
    "simulate": True,         # dry run: show what it would rent, rent nothing
    "regions": [],            # MRR region codes; empty = any
    "th_min": 0.0, "th_max": 0.0,              # advertised TH/s (0 = no limit)
    "last24_min_pct": 0.0,    # worst stretch of the last 24 h (MRR's graph) vs advertised, %
    "rpi_min": 0.0,
    "allow_new": False,       # rigs with no RPI yet
    "perf24_min_pct": 0.0,    # average of the last 24 h vs advertised, %
    "perf30_min_pct": 0.0,    # last 30 min vs advertised, %
    "price_min": 0.0, "price_max": 0.0,        # unit/TH/day (MRR's price, as the market column)
    "hour_max": 0.0,          # unit per hour, MRR's fee included (as the market column)
    "hours_min": 0.0, "hours_max": 0.0,        # how long to rent
    "daily_budget": 0.0,      # unit, rolling 24 h
    "max_per_rental": 0.0,    # unit, fee included
    "max_concurrent": 1,
    "interval_min": 1,
    # re-rent on the fly (19 Dec 2026): a rig whose last finished rental delivered at least
    # rerent_min_pct of what was paid skips the quality filters (regions, TH/s, minimum price,
    # RPI, new rigs, perf 30 min / 24 h) and goes first; the money limits (price and hour maximum,
    # hours, daily budget, per rental, at once) and the blacklist still apply
    "rerent_enabled": False,
    "rerent_min_pct": 100.0,
}
NUMS = ("th_min", "th_max", "last24_min_pct", "rpi_min", "perf24_min_pct", "perf30_min_pct", "price_min",
        "price_max", "hour_max", "hours_min", "hours_max", "daily_budget", "max_per_rental")
GRAPH_LOOKUPS = 8            # MRR graph calls per pass at most (only when a 24 h filter is set)
RECENT_S = 600               # a rental just made holds its slot this long even before MRR lists it
WAKE_MIN_GAP_S = 10         # a fresh listing wakes the automatic rentals, at most once every this long
SIM_REPEAT_S = 6 * 3600      # a simulated pick of the same rig is logged again only after this
LOG_MAX = 300


def settings(raw_cfg):
    s = dict(DEFAULTS)
    s.update({k: v for k, v in ((raw_cfg or {}).get("autorent") or {}).items() if k in DEFAULTS})
    return s


def _num(v, name, lo=0.0, hi=None):
    try:
        x = float(v if v not in ("", None) else 0)
    except (TypeError, ValueError):
        raise ValueError(f"{name}: no es un número")
    if x != x or x < lo or (hi is not None and x > hi):
        raise ValueError(f"{name}: fuera de rango")
    return x


def _bool(v):
    return v.strip().lower() in ("1", "true", "yes", "on", "sí", "si") if isinstance(v, str) else bool(v)


def clean(updates):
    """Validated settings from the dashboard (only the keys given). ValueError with the reason."""
    out = {}
    for k, v in (updates or {}).items():
        if k not in DEFAULTS:
            continue
        if k in ("enabled", "simulate", "allow_new", "rerent_enabled"):
            out[k] = _bool(v)
        elif k == "regions":
            items = v if isinstance(v, list) else str(v or "").replace(",", " ").split()
            regs = []
            for r in (str(x).strip() for x in items):
                if r and len(r) <= 40 and r not in regs:
                    regs.append(r)
            out[k] = regs[:40]
        elif k in ("last24_min_pct", "perf24_min_pct", "perf30_min_pct"):
            out[k] = _num(v, k, 0, 200)
        elif k == "rerent_min_pct":
            out[k] = _num(v, "re-alquilar desde %", 1, 500)
        elif k == "max_concurrent":
            out[k] = int(_num(v, "alquileres a la vez", 1, 1000))
        elif k == "interval_min":
            out[k] = int(_num(v, "intervalo", 1, 1440))
        elif k in NUMS:
            out[k] = _num(v, k)
    for lo, hi, name in (("th_min", "th_max", "TH/s"), ("price_min", "price_max", "precio"), ("hours_min", "hours_max", "horas")):
        if out.get(hi) and out.get(lo, 0) > out[hi]:
            raise ValueError(f"{name}: el mínimo es mayor que el máximo")
    return out


def check_ready(s):
    """Why it cannot rent for real with these settings ("" = it can)."""
    if not s.get("price_max") or s["price_max"] <= 0:
        return "falta el precio máximo por TH/día"
    if not s.get("hours_max") or s["hours_max"] <= 0:
        return "faltan las horas (máximo)"
    if not s.get("daily_budget") or s["daily_budget"] <= 0:
        return "falta el presupuesto diario"
    if not s.get("max_per_rental") or s["max_per_rental"] <= 0:
        return "falta el máximo por alquiler"
    if s["max_per_rental"] > s["daily_budget"]:
        return "el máximo por alquiler es mayor que el presupuesto diario"
    if int(s.get("max_concurrent") or 0) < 1:
        return "falta cuántos a la vez"
    return ""


# ----------------------------------------------------------------------------- the market
def _th(h):
    """MRR hashrate dict {"hash": x, "type": "th"} -> TH/s (as mrr_bot.to_th)."""
    units = {"hash": 1e-12, "h": 1e-12, "kh": 1e-9, "mh": 1e-6, "gh": 1e-3, "th": 1.0, "ph": 1e3, "eh": 1e6}
    try:
        return float(h.get("hash") or 0) * units.get(str(h.get("type") or "th").lower(), 1.0)
    except (AttributeError, TypeError, ValueError):
        return 0.0


def rig_info(r, currency, fee_rate, units):
    """The numbers of one rig of MRR's listing, in sats of the coin (the dashboard's unit), or None
    when it cannot be rented at all (disabled price, not available, offline)."""
    p = (r.get("price") or {}).get(currency) or {}
    st = r.get("status") or {}
    if not p.get("enabled") or st.get("status") != "available" or not r.get("online"):
        return None
    return rig_numbers(r, currency, fee_rate, units)


def rig_numbers(r, currency, fee_rate, units):
    """rig_info() without the "can it be rented now" test (the price alerts use it too, 1.6.9).
    None when the rig has no usable price."""
    p = (r.get("price") or {}).get(currency) or {}
    hr = r.get("hashrate") or {}
    adv = _th(hr.get("advertised") or {})
    try:
        price = float(p.get("price") or 0)
    except (TypeError, ValueError):
        return None
    unit = str((r.get("price") or {}).get("type") or "th").lower()
    price_th_day = price / units.get(unit, 1.0)
    try:
        hour = float(p["hour"]) if p.get("hour") else (price * float(hr["advertised"]["hash"]) / 24)
    except (KeyError, TypeError, ValueError):
        hour = 0.0
    try:
        rpi = float(r.get("rpi"))
    except (TypeError, ValueError):
        rpi = None                    # "new": no rental history
    recent = _th(hr.get("last_30min") or {})
    minh = max(float(r.get("minhours") or 0), float(p.get("min_rental_length") or 0))
    maxh = float(r.get("maxhours") or 0) or 1e9
    return {"id": str(r.get("id")), "name": str(r.get("name") or ""), "region": r.get("region") or "",
            "th": adv, "rpi": rpi, "perf30": recent / adv * 100 if adv > 0 and recent > 0 else None,
            "price": price_th_day * 1e8, "hour_fee": hour * (1 + float(fee_rate or 0)) * 1e8,
            "minh": minh, "maxh": maxh}


def graph_stats(graph, adv):
    """(worst stretch %, average %) of a rig's last 24 h from rig_graph() buckets."""
    vals = [v for v in ((graph or {}).get("th") or []) if v is not None]
    if not vals or not adv:
        return None, None
    return min(vals) / adv * 100, sum(vals) / len(vals) / adv * 100


def proven_rigs(history, min_pct):
    """{rig id: pct} of the rigs whose LAST finished rental (the dashboard's history) delivered at
    least min_pct of what was paid. Shared rentals (several on one worker) are not measured apart."""
    last = {}
    for h in history or []:
        rid = str(h.get("rig_id") or "")
        if not rid or h.get("pct") is None or h.get("verdict") == "shared":
            continue
        if rid not in last or (h.get("finished") or 0) > (last[rid].get("finished") or 0):
            last[rid] = h
    return {rid: float(h["pct"]) for rid, h in last.items() if float(h["pct"]) >= float(min_pct)}


def evaluate(s, rigs, ctx, graph=None, busy=(), black=(), spent=0.0, running=0, proven=None):
    """What the automatic rentals would rent now.

    rigs: MRR's raw listing; ctx: {"currency", "fee_rate", "units"}; graph(rig_id) -> rig_graph();
    busy: rig ids rented already (any way); black: blacklisted rig ids; spent: unit spent by
    automatic rentals in the last 24 h; running: automatic rentals still running; proven: {rig id:
    pct} from proven_rigs() (only with rerent_enabled): those skip the quality filters and go first.
    Returns {"plan": [rigs to rent with "hours" and "cost"], "skipped": [{id, name, why}], "slots", "left"}."""
    busy, black = {str(x) for x in busy}, {str(x) for x in black}
    proven = {str(k): v for k, v in (proven or {}).items()} if s.get("rerent_enabled") else {}
    regions = set(s.get("regions") or [])
    cands, skipped = [], []

    def skip(i, why):
        skipped.append({"id": i["id"], "name": i["name"], "why": why})

    for r in rigs or []:
        i = rig_info(r, ctx["currency"], ctx["fee_rate"], ctx["units"])
        if not i or i["th"] <= 0 or i["hour_fee"] <= 0:
            continue
        good = i["id"] in proven
        if good:
            i["proven"] = round(proven[i["id"]], 1)
        if regions and i["region"] not in regions and not good:
            continue                  # outside the regions: not even listed as skipped
        if s["th_min"] and i["th"] < s["th_min"] and not good:
            skip(i, "pocos TH/s")
        elif s["th_max"] and i["th"] > s["th_max"] and not good:
            skip(i, "demasiados TH/s")
        elif s["price_max"] and i["price"] > s["price_max"]:
            skip(i, "caro")
        elif s["price_min"] and i["price"] < s["price_min"] and not good:
            skip(i, "por debajo del precio mínimo")
        elif s["hour_max"] and i["hour_fee"] > s["hour_max"]:
            skip(i, "caro por hora")
        elif i["rpi"] is None and not s["allow_new"] and not good:
            skip(i, "rig nuevo (sin RPI)")
        elif i["rpi"] is not None and s["rpi_min"] and i["rpi"] < s["rpi_min"] and not good:
            skip(i, f"RPI {i['rpi']:.0f}")
        elif s["perf30_min_pct"] and not good and (i["perf30"] is None or i["perf30"] < s["perf30_min_pct"]):
            skip(i, "perf 30 min baja")
        elif i["id"] in black:
            skip(i, "lista negra")
        elif i["id"] in busy:
            skip(i, "ya lo tienes alquilado")
        else:
            lo = max(i["minh"], s["hours_min"] or 0)
            hours = min(i["maxh"], s["hours_max"] or i["minh"])
            if s["max_per_rental"]:
                hours = min(hours, s["max_per_rental"] / i["hour_fee"])
            hours = int(hours * 4) / 4.0      # quarter hours, rounded down
            if hours < lo or hours <= 0:
                skip(i, "las horas no encajan" if min(i["maxh"], s["hours_max"] or i["maxh"]) < lo
                     else "no cabe en el máximo por alquiler")
                continue
            i["hours"] = hours
            i["cost"] = hours * i["hour_fee"]
            cands.append(i)
    # rigs that already delivered go first (re-rent on the fly); then price, then RPI
    cands.sort(key=lambda i: (0 if i.get("proven") is not None else 1, i["price"],
                              -(i["rpi"] if i["rpi"] is not None else -1)))
    need_graph = bool(s["last24_min_pct"] or s["perf24_min_pct"])
    plan, lookups = [], 0
    slots = max(0, int(s["max_concurrent"] or 0) - int(running))
    left = (s["daily_budget"] - spent) if s["daily_budget"] else None
    for i in cands:
        if len(plan) >= slots:
            break
        if need_graph and i.get("proven") is None:
            if not graph or lookups >= GRAPH_LOOKUPS:
                skip(i, "sin datos de 24 h (más tarde)")
                continue
            lookups += 1
            try:
                worst, avg = graph_stats(graph(i["id"]), i["th"])
            except Exception as e:      # noqa: BLE001 - one rig's graph must not stop the pass
                skip(i, f"gráfica de MRR: {str(e)[:60]}")
                continue
            i["last24"], i["perf24"] = worst, avg
            if s["last24_min_pct"] and (worst is None or worst < s["last24_min_pct"]):
                skip(i, "bajó en las últimas 24 h")
                continue
            if s["perf24_min_pct"] and (avg is None or avg < s["perf24_min_pct"]):
                skip(i, "perf 24 h baja")
                continue
        if left is not None and i["cost"] > left:
            skip(i, "no cabe en el presupuesto de hoy")
            continue
        plan.append(i)
        if left is not None:
            left -= i["cost"]
    return {"plan": plan, "skipped": skipped[:60], "slots": slots, "left": left, "candidates": len(cands)}


def _n(v):
    return f"{round(v):,}".replace(",", ".")


def rent_notice(i, res, rid, unit, again, spent, budget):
    """1.8.2: the automatic rental's notice (Telegram, webhooks). It starts with what it cost and
    the MRR balance left after paying it; then the rig and the day's spending. `res` is what the
    rent returned: "cost" (in the coin, fee included, from the rig's price read just before renting)
    and "balance_after" (MRR's balance read again after renting, or before - cost when MRR did not
    show the payment yet: "balance_source" "estimate", marked ≈)."""
    res = res or {}
    c = res.get("cost")
    cost = _n(c * 1e8 if isinstance(c, (int, float)) else i["cost"])
    text = f"🤖 Alquiler automático: pagaste {cost} {unit} (fee incluida)"
    b = res.get("balance_after")
    if isinstance(b, (int, float)):
        left = ("≈ " if res.get("balance_source") == "estimate" else "") + _n(b * 1e8)
        text += f" · te quedan {left} {unit} en MRR"
    rig, name, th, hours, price = i["id"], i["name"][:60], f"{i['th']:.2f}", f"{i['hours']:g}", _n(i["price"])
    spent, budget = _n(spent), _n(budget)
    return text + "\n" + (f"rig {rig} \"{name}\" · {th} TH/s × {hours} h · {price} {unit}/TH/día · alquiler {rid}{again}."
                          f" Hoy llevas ≈ {spent} de {budget} {unit}.")


# ----------------------------------------------------------------------------- the runner
class AutoRent:
    """State (autorent.json, mode 600) and one pass of the automatic rentals.

    get_settings() -> settings(); get_market() -> (rigs, error); get_busy() -> rig ids rented now;
    get_black() -> blacklisted rig ids; ctx() -> {"currency", "fee_rate", "units", "unit"};
    graph(rig_id) -> rig_graph(); rent(rig_id, hours, max_cost_coin) -> manual rent result
    (raises PrecheckError when nothing was sent to MRR); notify(text); read_only() -> bool;
    switch_off(reason) turns the master switch off in config.json."""

    def __init__(self, path, get_settings, get_market, get_busy, get_black, ctx, graph, rent, notify,
                 read_only=lambda: False, switch_off=None, precheck_error=(), log=None, clock=time.time,
                 get_history=lambda: [], refused_error=()):
        self.path = path
        self.get_settings, self.get_market, self.get_busy, self.get_black = get_settings, get_market, get_busy, get_black
        self.ctx, self.graph, self.rent, self.notify = ctx, graph, rent, notify
        self.read_only, self.switch_off = read_only, switch_off or (lambda why: None)
        self.precheck_error = precheck_error
        self.refused_error = refused_error  # MRR's own clear "no" to the rent: nothing rented
        self.get_history = get_history      # the dashboard's finished rentals, for re-rent on the fly
        self.log = log or (lambda m: print(f"[autorent] {m}", flush=True))
        self.now = clock
        self.lock = threading.Lock()
        self.state = self._load()

    def _load(self):
        try:
            with open(self.path) as f:
                st = json.load(f)
        except (OSError, ValueError):
            st = {}
        st.setdefault("log", [])
        st.setdefault("last", None)
        return st

    def _save(self):
        tmp = self.path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(self.state, f, indent=1)
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)

    # --- bookkeeping
    def spent_24h(self, now=None):
        now = now or self.now()
        return sum(e.get("cost") or 0 for e in self.state["log"]
                   if e.get("mode") == "real" and e.get("counted") and now - e["at"] < 86400)

    def running(self, now=None):
        now = now or self.now()
        return [e for e in self.state["log"] if e.get("mode") == "real" and e.get("ok")
                and e["at"] + (e.get("hours") or 0) * 3600 > now]

    def view(self):
        s = self.get_settings()
        with self.lock:
            log = list(self.state["log"])[-60:]
            last = self.state["last"]
        return {"settings": {k: s[k] for k in DEFAULTS}, "ready": check_ready(s),
                "spent_24h": round(self.spent_24h()), "running": len(self.running()),
                "log": list(reversed(log)), "last": last, "read_only": bool(self.read_only())}

    def _entry(self, e):
        with self.lock:
            self.state["log"].append(e)
            del self.state["log"][:-LOG_MAX]
            self._save()

    # --- one pass
    def check(self, force_simulate=False, settings=None):
        """Look at the market once. Rents only with the switch on, simulate off and the limits
        set; `force_simulate` (the "Simulate now" button) never rents. `settings` (1.7.5: the
        values in the form, not saved yet) is only taken together with force_simulate."""
        if settings is not None and not force_simulate:
            raise ValueError("unsaved settings can only be simulated")
        s = dict(settings) if settings is not None else self.get_settings()
        now = self.now()
        real = bool(s["enabled"] and not s["simulate"] and not force_simulate)
        if not s["enabled"] and not force_simulate:
            return {"skipped": "apagado"}
        if self.read_only():
            return {"skipped": "panel de solo lectura"}
        if real:
            why = check_ready(s)
            if why:
                return {"skipped": why}
        rigs, err = self.get_market()
        if rigs is None:
            return {"skipped": f"sin mercado: {err}"}
        c = self.ctx()
        mrr_busy = {str(x) for x in self.get_busy()}
        with self.lock:
            # an automatic rental holds a slot while MRR still lists it as running (one that ended
            # or was cancelled early frees it), or for RECENT_S after renting, until MRR shows it
            running = [e for e in self.running(now) if str(e["rig"]) in mrr_busy or now - e["at"] < RECENT_S]
            busy = mrr_busy | {e["rig"] for e in running}
            spent = self.spent_24h(now)
        proven = {}
        if s.get("rerent_enabled"):
            try:
                proven = proven_rigs(self.get_history(), s.get("rerent_min_pct") or 100)
            except Exception as e:      # noqa: BLE001 - without the history the normal filters still work
                self.log(f"history for re-rent: {e}")
        ev = evaluate(s, rigs, c, self.graph, busy, self.get_black(), spent, len(running), proven)
        mode = "real" if real else "sim"
        summary = {"at": int(now), "mode": mode, "candidates": ev["candidates"], "slots": ev["slots"],
                   "left": None if ev["left"] is None else round(ev["left"]),
                   "plan": [{k: (round(v, 2) if isinstance(v, float) else v) for k, v in i.items()
                             if k in ("id", "name", "region", "th", "rpi", "price", "hour_fee", "hours", "cost",
                                      "perf30", "perf24", "last24", "proven")} for i in ev["plan"]],
                   "discarded": ev["skipped"][:25], "rented": []}
        if settings is not None:
            summary["form"] = True      # simulated with the form's values, not the saved ones
        unit = c.get("unit") or "sats"
        for i in ev["plan"]:
            base = {"at": int(now), "mode": mode, "rig": i["id"], "name": i["name"][:80], "th": round(i["th"], 3),
                    "hours": i["hours"], "price": round(i["price"]), "rpi": i["rpi"], "cost": round(i["cost"]),
                    "proven": i.get("proven")}
            if not real:
                with self.lock:
                    recent = any(e.get("mode") == "sim" and e["rig"] == i["id"] and now - e["at"] < SIM_REPEAT_S
                                 for e in self.state["log"])
                if not recent and not force_simulate:
                    self._entry(dict(base, ok=True, counted=False))
                continue
            try:
                res = self.rent(i["id"], i["hours"], i["cost"] * 1.0001 / 1e8)
            except self.precheck_error as e:
                # refused before anything was sent to MRR (price went up, balance): nothing spent
                self._entry(dict(base, ok=False, counted=False, error=str(e)[:200]))
                self.log(f"rig {i['id']} not rented: {e}")
                continue
            except self.refused_error as e:
                # MRR answered the rent with a clear refusal ("This rig is presently unavailable":
                # someone else took it): nothing rented, nothing spent; on to the next rig
                self._entry(dict(base, ok=False, counted=False, refused=True, error=str(e)[:200]))
                self.log(f"rig {i['id']} refused by MRR: {e}")
                continue
            except Exception as e:      # noqa: BLE001 - the rent may or may not exist: stop here
                self._entry(dict(base, ok=False, counted=True, error=str(e)[:200]))
                why = f"error al alquilar el rig {i['id']} ({str(e)[:120]}); puede que el alquiler exista: míralo en MRR"
                self.switch_off(why)
                self.notify(f"⚠️ Alquiler automático APAGADO: {why}.")
                self.log("switched off: " + why)
                summary["error"] = why
                break
            rid = (res.get("rental") or {}).get("id")
            self._entry(dict(base, ok=True, counted=True, rental=rid, worker=res.get("worker")))
            summary["rented"].append(i["id"])
            again = (f" · re-alquilado al vuelo: su último alquiler dio el {i['proven']:.0f} %"
                     if i.get("proven") is not None else "")
            self.notify(rent_notice(i, res, rid, unit, again, self.spent_24h(), s["daily_budget"]))
        with self.lock:
            self.state["last"] = summary
            self._save()
        return summary

    def loop(self, stop=None, wake=None, min_gap=WAKE_MIN_GAP_S, first_wait=30):
        """A pass every interval_min, and also as soon as `wake` is set: the dashboard sets it when
        a fresh MRR listing comes in (the market card, the price alerts), so a cheap rig the alerts
        just announced is looked at with that same listing instead of up to a minute later."""
        stop = stop or threading.Event()
        stop.wait(first_wait)
        while not stop.is_set():
            started = self.now()
            try:
                r = self.check()
                if r.get("rented"):
                    self.log(f"rented {len(r['rented'])} rig(s): {', '.join(r['rented'])}")
            except Exception as e:      # noqa: BLE001 - never kill the loop
                self.log(f"check failed: {e}")
            if wake is not None:
                wake.clear()            # our own listing fetch set it: that one was just looked at
            until = started + max(60, int(self.get_settings()["interval_min"]) * 60)
            while not stop.is_set():
                left = until - self.now()
                if left <= 0:
                    break
                if wake is not None and wake.is_set() and self.now() - started >= min_gap:
                    break
                stop.wait(min(left, 1.0) if wake is not None else left)
