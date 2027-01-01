<p align="center"><img src="www/img/logo-192.png" width="140" alt=""></p>

# MRR Command Center

**Does the hashrate you rent actually reach your gateway?** A local web dashboard for
renting Blake2B hashrate on [MiningRigRentals](https://www.miningrigrentals.com) (MRR)
into your own [DATUM](https://github.com/OCEAN-xyz/datum_gateway) gateway, and checking
every rental against what the gateway really receives.

> Fork of [MarcanoFilms/mrr-blake2b-bot](https://github.com/MarcanoFilms/mrr-blake2b-bot)
> by [Marcano Trades](https://github.com/MarcanoFilms): the MRR client, the gateway view and
> the look of the MRR Command Center are his work. This fork turns it into a rental
> auditor with manual renting. His automatic rental bot is still in the code, switched
> off; see [Upstream bot](#upstream-bot-optional).

![Overview](docs/img/overview.jpg)

- **Every rental judged**: what you paid for, what MRR says it delivered and what your
  gateway accepted, with a statistical verdict and a face that tells you at a glance.
- **One worker per rental**, so rentals that all arrive through MRR's proxies can be told
  apart, mining to a payout address you fix.
- **Manual renting** from the market, with each rig's last 24 h of hashrate, its region,
  prices per TH and day and per hour, and a confirmation before anything is spent.
- **History and favourites**: finished rentals (MRR and PyBLØCK) are kept for 7 days with
  their final verdict, can be deleted by hand, and rigs that delivered are starred
  automatically.
- **Tickets**: a rental that underdelivers gets an "Abrir ticket" button with the evidence
  (paid vs MRR vs gateway) ready to paste, and an optional automatic notice.
- **Other markets**: PyBLØCK packages and orders (also PyBLØCK market rentals made on
  their web), renting on **P2Hash** (PyBLØCK's market on Nostr, paid per tranche only while
  the hash arrives), and hashrate from other markets detected on the gateway.
- **Gateway**: every ASIC connected to your DATUM gateway (address, worker, hashrate,
  shares, kick button) and the gateway's log. Packaged for Umbrel or StartOS, the DATUM apps
  installed next to it are found and the only one is used.
- **Earnings estimate**: the sats a day the hashrate reaching your gateway is expected to
  earn, and each rental's expected sats against what it cost, from a mempool API.
- **Six languages**: English, Spanish, Portuguese, French, German and Italian, from the
  browser or chosen at the top.

No dependencies beyond Python 3.10+ and the standard library. Screenshots below have
addresses, IPs, rental numbers and balances masked.

| Rentals | History |
|---|---|
| ![Rentals](docs/img/rentals.jpg) | ![History](docs/img/history.jpg) |

![Market](docs/img/market.jpg)

![P2Hash](docs/img/p2hash.jpg)

| A P2Hash rental, a tranche waiting for the click | A detected rental without a worker, measured by address |
|---|---|
| ![P2Hash rental](docs/img/p2hash-rental.jpg) | ![Detected](docs/img/detected.jpg) |

<sub>The P2Hash pictures show sample data (no P2Hash hashmaker was listed when they were taken).</sub>

<p align="center"><img src="docs/img/ticket.jpg" width="540" alt="Ticket text"> <img src="docs/img/login.jpg" width="420" alt="Login"></p>

## How it works

### Several gateways (PATUM)

If you run more than one DATUM gateway (a second one, or a [PyBLØCK PATUM](https://b.pyblock.xyz:8443/patum.php)
install, which runs one gateway per pool: stratum 23334, 23335…, status page 7152, 7153…),
save each in the card **Tus gateways** with its public stratum and its status page. The
panel then reads them all, tells which gateway each MRR rental mines to by the port its pool
points at, and a selector at the top shows one gateway at a time (rentals, chart, ASICs and
audit) or all of them together. With a single gateway nothing changes.

### Rental audit

MRR shows how much hashrate *it* measured for each rental. The audit checks that
against what your own gateway accepted, so you can tell a weak rig, a lossy path or
a wrong number apart. For every active rental the dashboard shows three figures:

| | source |
|---|---|
| **paid** | the rental's advertised TH/s |
| **MRR says** | MRR's own average for the rental |
| **gateway** | accepted shares × share difficulty for the rental's worker, from the gateway's client page |

Cards: **Cotejo** (totals), **Hashrate que llega por alquiler** (stacked chart per
rental, complete 10-minute buckets, with the paid total as a dashed line) and
**N alquileres** (expected vs received, the address it mines to, the three bars, a face
and the verdict, a link to the rental on MRR and its extend control).

The face, the % and the verdict come from one judgement (since 1.8.2): the face is happy
when the gateway receives at least what was paid (100 %), sad only when the rental is clearly
short (more than `sigma` below the expected shares, or nothing) **and** below
`audit.blacklist_pct` (95 %), and straight otherwise. Only the sad face offers "Abrir ticket",
sends the automatic notice and puts the rig on the blacklist.

How it measures (details in the docstring of `audit.py`):

- Every gateway poll is stored in `audit.db` (SQLite, `retention_days`, default 7).
- Each stratum connection has its own cumulative share counter and MRR's proxies
  reconnect often, so the work of a rental is the sum of the per-connection
  increments. A connection born inside the window counts from zero.
- Work is counted as **shares × vardiff**, not from the cumulative difficulty column:
  recent gateways print that column with an SI prefix and three significant digits
  (`2.10E`), and on a long-lived connection it does not move for hours.
- **Verdict**: the expected number of shares for the *paid* hashrate over the window
  is `TH/s × 1e12 × seconds / (vardiff × 2^32)`. A rental is `corto` (short) only when
  the shares received are more than `sigma` (default 3) standard deviations below that,
  `de sobra` (over) when above, `cumple` (ok) otherwise. Testing against the error of
  what was *measured* instead would call a rental that delivered 0.03 % "ok" (one share
  has 100 % error).
- Until 10 shares are expected the verdict is `arrancando` (starting).

**One worker per rental.** The gateway can only tell rentals apart by the stratum
worker (the part of the user after the first dot): all rentals arrive through MRR's
proxies, from a few IPs, and one rental can show several user agents. If your pool
profile gives every rental the same worker, those rentals are shown as
`worker compartido` and not judged. With `audit.assign_workers: true` the dashboard
fixes that itself: every active rental whose worker is shared (or missing) gets its
pool user rewritten through the MRR API to `<address>.<worker_prefix><rental id>`
(`PUT /rental/<id>/pool/<priority>`). That changes the pool of a rental you already
paid for; it never rents or extends. Rigs reconnect within a minute. Work from before
the change cannot be split, so the rental is judged from that moment on. If MRR refuses
the rewrite (an API key without the "rent" permission answers `No Permission`), the rental
keeps its worker and stays `worker compartido`, the other rentals are still handled, the
card says why, and that rental is tried again at most once an hour. When the key's
permissions are known (`api_permissions` in config.json, saved when the packaged app links
a key) and Rent is not Yes, no rewrite is even tried: the card only notes, calmly, that the
key is read-only and that `address.mrr{#rnid}` in MRR separates the rentals.

**Without write permission: `{#rnid}`.** MRR's proxy replaces variables in the pool user
before it logs in to your gateway, so a pool profile whose user is
`<address>.mrr{#rnid}` gives every rental its own worker, `mrr<rental id>` (the same name
the dashboard would give it), with no rewrite at all: it works with a read-only API key
and for rentals made on MRR's site. `GET /rental/<id>/pool` may return the template or the
value; the audit accepts both (any case, spaces inside the braces allowed). `{#rgid}` (the
rig id) is replaced as well. The per-connection variables (`{#tnid}` thread, `{#sidx}`,
`{#ccid}`, `{#ssid}`, `{#wname}`) make one rental show up under several worker names, e.g.
`mrr{#rnid}-{#tnid}` as `mrr123-1`, `mrr123-2`…; those names are measured together as
that rental. A worker made only of per-connection variables is still shared between
rentals.

Known limit: a connection that opens and closes between two polls (10 s) is not
counted, so the gateway figure can read slightly low for rigs that reconnect very often.

### Read-only mode

`"read_only": true` hides the rent and extend controls and makes the server refuse
`/api/rent`, `/api/rent-address` and `/api/extend` (quotes still work). Useful when the
MRR key has rent permission but you only want to watch, or the dashboard is shared.

### Manual renting

Nothing rents on its own: the market table has a **Rent** button per rig and every
rental waits for a confirmation that shows its cost, length, address and worker.

A rental made from the dashboard gets a worker of its own straight away: right after MRR
creates it, its pool user is rewritten to `<rent_address>.<worker_prefix><rental id>`.
`rent_address` is set from the market card (empty = the address of the pool profile), so
the payout address stays fixed while the worker changes with every rental. The audit
then measures it from its first share, and each rental card shows the address it mines
to, the hashrate expected and the hashrate received. Extend controls live in the rental
cards; the separate "active rentals" card is shown only when the audit is off.

Market prices are shown per TH per day in hundred-millionths of MRR's currency. Its names
are configurable (`coin_label`, `unit_label`), and `alt_price` can add the same price in a
second unit: a JSON URL and the path of the value saying how much of that unit one MRR coin
buys (`invert` for the reverse). Each market rig shows a sparkline of its last 24 h of
hashrate from MRR (`/rig/<id>/graph`, cached 10 min) against what it advertises, and its
region with a flag. Extend is greyed out when the hashmaker does not allow extensions or
the rental is already at the rig's maximum length; pressing it shows MRR's price for the
extension and waits for a confirmation.

### PyBLØCK rentals

Next to MRR the market card lists the packages of the
[PyBLØCK Market](https://b.pyblock.xyz:8443/api/market/v1.php/openapi.json) (public API v1,
`/rentals/packages`, cached 2 min) in its own purple box: TH/s, hours, units (each step
has its own price), total, price per TH per day and how it compares with MRR's market
(`last_10` plus MRR's fee, same unit). The promo, if any, is shown as a badge. A
**Probar gateway** button runs PyBLØCK's own gateway check (`/payout/gateway-test`)
without creating anything.

Renting is manual, like MRR: choose units and pay method (`ln`, `xbtln`, `xbt`), confirm
(total, TH/s, hours, gateway, payout address), and the dashboard sends the order with a
random `client_nonce` that it keeps, so a retry after a timeout or a rate limit is the same
order. PyBLØCK checks the gateway first; its refusal is shown as is. The answer is an
invoice (or an on-chain address and exact amount) shown with a QR code and its
countdown: **you pay it from your own wallet**, the dashboard never pays. Its status is
then read every 15 s while unpaid and every minute while it runs.

The gateway user is `<address>.<pyblock.worker_prefix><6 hex>`, so the order has a worker
of its own in the gateway table (labelled `PyBLOCK rental`). The address is
`pyblock.address`, else `rent_address`, else the MRR profile's.

The order id PyBLØCK returns **is the order's secret**. It is kept only in `pyblock.json`
(mode 600, gitignored), never logged, and never returned by the dashboard's API: orders
are referred to by a local random `ref`, and "ver en PyBLØCK" goes through a redirect.
PyBLØCK orders appear in the rentals card with a purple badge (contracted TH/s, what
PyBLØCK reports, what the gateway sees for its worker, time left, state), in the rented
TH/s totals and in `/api/overview` under `pyblock`. Created / paid / ended notices go to
the same Telegram chat, without the order id or the invoice.

### PyBLØCK market rentals made on their web

PyBLØCK market (rigs listed by miners) is not the packages above: an order there is made
on their web and identified by a secret. Paste its link (`…/market_minero.php?o=<secret>`)
or the secret in **"Añadir orden de PyBLØCK"** and the panel reads `GET /orders/{secret}`:
rigs, hours, total, the stratum user it mines with (so it is measured on that worker),
status (`esperando_pago`, `activo`, `liquidado`, `vencido`) and the refund once settled.
The secret stays in `pyblock.json`. Pasting only the miner's public id (`m·25f278f0`, shown
next to each rig) follows that rig's current rental as an **estimate**: verified TH/s, the
end and the list price from `/rigs`, measured by address.

### P2Hash: renting per tranche over Nostr

[P2Hash](https://b.pyblock.xyz:8443/p2hash.php) is PyBLØCK's peer-to-peer hashrate market:
hashmakers run the [PyBLØCK Hashrate Agent](https://gitlab.com/astrolexis-group1/pyblock-hashrate-agent)
next to the rig. The panel is a buyer that speaks the agent's protocol (`pyblock-hashrate/0`):

1. listings are signed Nostr events (NIP-99, kind 30402) read from `p2hash.relays`; only
   valid signatures, not expired, with a BOLT12 offer, a price in XBT/TH/day and a tranche
   of at least 60 s are shown (pink box in the market card), with the price against MRR's;
2. **Alquilar** (hours, confirmation) sends an encrypted request (NIP-17 gift wrap, its own
   buyer key in `p2hash.json`) naming your public gateway and a worker of its own,
   `<address>.p2h<6 hex>`; the hashmaker checks the gateway and accepts;
3. the hashmaker asks for each tranche in advance (`due`); the panel pays the listing's offer
   over the paying wallet connection (NWC `pay_offer`, or `pay` for wallets that use it)
   and sends the preimage; the hashmaker checks it in its wallet and sends the hash;
4. the rental shows in the rentals card: the same face, verdict and bars as MRR's (gateway
   measured by shares on its worker), the tranches paid with what the gateway saw in each
   and what the hashmaker reported, time left, next payment and a **Parar** button (tells the
   hashmaker, pays nothing more). Finished rentals go to the history.

**Payments.** Nothing is paid unless you ask for it:

- by default every tranche waits for your click (**Pagar tramo N**) within the hashmaker's
  grace period (a couple of minutes, counted down), and Kilobot tells you one is due; if
  nobody pays, the hashmaker sends the rig home;
- paying tranches by themselves needs three things: the **pago automático** switch on, both
  **caps** set (sats per rental and per 24 h; 0 = off, the default) and the box ticked when
  renting. Switching it off during a rental makes the next tranche wait for you;
- in both modes a tranche is paid only if it comes from the hashmaker of the running rental,
  is the next in order and was never paid, is for the listing's offer, asks no more than
  the listing price (+1 %), stays within the hours bought and the caps, and, from the
  second one on, the gateway measured at least `p2hash.min_pct` (50 %) of the advertised
  hash since the previous payment. Otherwise it is not paid and the rental is cancelled:
  your risk is one tranche;
- a wallet that does not answer in time counts against the caps anyway (it may have paid);
- the **paying connection** should be a separate app in your hub with *pay* and a budget:
  the hub enforces the budget, and the panel reads it (`get_budget`, or `get_balance`)
  and refuses a rental it could not finish paying. Paste its `nostr+walletconnect://` URI
  in the box: it is written to `config.json` (600) and never shown again.

A panel restart closes a running rental and tells the hashmaker (it is not resumed).
**Probar gateway** makes the hashmaker's own check (stratum subscribe + authorize on your
public host). Notices (accepted, tranche due, first payment, end) go to the Telegram chat.

### Tickets for rentals that underdeliver

MRR's API v2 has **no endpoint to open a support ticket, a dispute or a refund request**
(checked against [the API docs](https://www.miningrigrentals.com/apidocv2) on 20 Nov 2026).
Tickets are opened on MRR's site, from the rental's page or the ticket centre, and MRR's
[refund policy](https://www.miningrigrentals.com/helpcenter/For-Renters/35) reviews partial
delivery once the rental has ended, within 12 hours of the end; during a rental it asks
hashtakers (its "renters") to contact the hashmaker first. What the API does have is the rental's message
thread (`PUT /rental/<id>/message`), which the hashmaker and MRR support read.

So the dashboard does this:

- **"Abrir ticket"** on every active rental with the sad face (below 95 % of what was paid,
  3 sigmas short) and on finished ones while MRR's 12-hour window is open (the button
  counts it down). It shows the evidence in English (advertised TH/s, what MRR reports,
  what the gateway accepted from the rental's own worker, shares against expected,
  window), copies it and opens the rental on MRR, where its ticket button is.
- **"ticket automático al terminar"** (off by default, a switch above the rentals) follows
  MRR's policy: it looks at an MRR rental only once it has **ended**, inside the 12-hour
  window, `audit.tickets.after_end_h` (8.5 h) after the end, because MRR reviews short
  rentals itself and its automatic refunds arrive at the end or 7.5–8.7 hours later. It
  flags the rental when it ends with the sad face: below `max_pct` (100 %) and
  `audit.blacklist_pct` (95 %), **beyond statistical noise**: shares arrive as a Poisson process, so a rig that delivered exactly what was paid
  is measured within about 1/√(expected shares); the notice needs the shortfall to exceed
  `sigma` (3) of those deviations (a rig that delivered in full is wrongly flagged about
  once in 700 rentals) and at least `min_expected_shares`. It skips rentals MRR already
  refunded (the rental's `was_refunded`, or a `Credit/Refund` for it in
  `/account/transactions`). Then, once per rental, the evidence is stored in `audit.db`
  (table `tickets`) and Kilobot sends the ticket text with the time left to claim. A
  second box, **"publicar las pruebas al hashmaker"** (off), also posts it on the rental's
  message thread.
- **"avisar antes al hashmaker a medio alquiler"** (off): MRR asks hashtakers (its "renters") to contact the hashmaker
  first, so a running rental that is clearly short (past `min_fraction`, rig online, below
  `early_max_pct` 95 %, 3 sigmas) gets one polite message on its thread with the figures.
  From 1.7.3 it waits for half the rental by default (was a quarter); that point and the "short"
  threshold are set next to the switch, and each running rental has a 📨 button to switch the
  warning off for it or give it its own point (forgotten once the rental ends).
- Nothing is sent in `read_only`. The ticket dialog also tells you when MRR has already
  refunded the rental.

### Rentals from other markets

Hashrate that reaches the gateway from a rental market without an order in the panel is
listed in the rentals card as **detected** (orange or purple badge): source, worker, masked
address, user agent, TH/s now and over the last hour by shares (or since it arrived, when
that is less than an hour ago), and since when it is seen. A connection that sends only an
address (no worker) is measured too: its samples are stored under `@<source>:<address>`, so
it is told apart by the market it comes from (label from reverse DNS or user agent). It has
no contract, so no face or verdict. Sources:

- **PyBLØCK market**: connections from PyBLØCK's proxy (user agent `pyblock-market/…` or its
  reverse DNS) that are not one of the PyBLØCK orders here.
- **Your own miners are never rentals**: `own_workers` (`"worker"` or `"address.worker"`)
  and `own_user_agents` in `config.json`, or the **"es mío"** button on a detected row. A rig
  you list on PyBLØCK market comes back to your gateway through its proxy when nobody rents
  it; it is shown apart as "tu minero (sin alquilar)" and can be un-marked there.
- `other_sources` in `config.json`: a name and substrings matched against the worker, user
  agent, reverse DNS and stratum user. Defaults: `p2phash`, `tidehash`, `routehash`.

Paid PyBLØCK orders that end now go to the history too, judged on their worker.

### History and favourites

When a rental stops being active, the audit judges it over its whole length (as far as
`retention_days` of samples go), reads its final price from MRR and keeps the result for
`history_days` (7): rig, end, length, paid / MRR / received TH/s, verdict and cost. A
rental that ends with an `ok` or `over` verdict at `favorite_pct` (95 %) or more of what
was paid stars its rig. Stars can also be set by hand in the market, which can be
filtered to show only them. Each entry has a 🗑 button to delete it now (with a
confirmation) instead of waiting for `history_days`. A rental that MRR's list leaves out
once (a glitch or its 100 calls/min limit) is no longer taken for finished while it runs.

Two more columns per MRR rental. **Refund**: what MRR gave back, read every 10 minutes
from `/account/transactions` (Credit/Refund entries tied to the rental; several add up),
in the coin and as a % of what was paid. **Ticket**: MRR has no ticket API, so the panel
keeps its own record: the "copy and open in MRR" button of the ticket dialog stamps it,
a "ticket abierto" toggle on each row marks the ones opened by hand on MRR's site (click
again to clear it), and rentals the automatic ticket acted on show as "aviso auto ✓".

### Price alerts by Nostr

The "Avisos de hashrate barato" section, after the ASICs, sends you a private
Nostr message (NIP-17: a gift-wrapped, NIP-44-encrypted direct message) when a rig on MRR's
market costs less than your threshold, in the dashboard's unit per TH per day, with MRR's
fee included unless you untick it. Any NIP-17 client shows it as a DM (Amethyst, 0xchat,
Primal...), so it depends neither on Telegram nor on a central server. It comes from the
panel's own Nostr key, created when you switch the alerts on and kept in
`price_alert.json` (600, gitignored); the section shows its npub so you can follow it, and
"Regenerar" makes a new one.

Filters: online only (default) and only ⭐ favourites, plus the same ranges as the
automatic rentals (all off when empty or 0): minimum RPI (and whether rigs with no RPI
yet count), minimum price (same basis as the threshold), maximum price per hour with
the fee, minimum and maximum TH/s, the worst stretch and the average of the last 24 h
(MRR's graph of the rig, looked up only for rigs about to be announced, a few per
check), last 30 minutes, minimum and maximum hours you would rent, and regions (none
ticked = all). Blacklisted rigs are never announced. Every check (5 minutes by default) sends
at most one message, listing the rigs that newly crossed; a rig is announced once while it
stays below and again only after it went back above (or left the market) and crossed
again, also across restarts. A message no relay accepts is retried at the next check, and
a failed MRR listing never re-arms the rigs. The relays are relay.kilombino.com, nos.lol
and relay.primal.net by default, plus your own inbox relays if you publish a kind 10050
list. "Enviar prueba" sends a test message now; "Comprobar ahora" looks at the market at
once. The alerts reuse the market card's MRR listing (one shared cache), so they add at
most one listing per interval while nobody has the page open. Off by default, and hidden
in read-only mode.

### Webhooks

Optional, like Telegram and Nostr: under the Telegram bot in the same section, "Webhooks"
takes any number of URLs (up to 10), each with an optional name, an on/off switch, a format
and its own "Probar" (test) button that shows the last result next to it. Every notice of
the panel goes out through every channel that is set up (the npub, the Telegram bot and
each enabled webhook), and any one of them is enough for the price alerts to run. A webhook
set to "solo avisos de precio" only gets the price alerts and tests; one set to "todos los
avisos" also gets the panel's other notices: manual rentals and extensions, the automatic
rentals, the automatic ticket, PyBLØCK and P2Hash.

The format is detected from the URL and can be chosen by hand:

- **ntfy** (ntfy.sh or your own server; `user:password@` in the URL becomes basic auth):
  the text as the body, with `Title`, `Tags`, `Priority` (4 for price alerts and warnings)
  and, when there is a rig or rental link, `Click`.
- **Discord** (`discord.com/api/webhooks/…`): `{"content": text}`, cut at 2000 characters,
  mentions disabled.
- **JSON**, for anything else: `{"event", "title", "text", "offers", "at", "source", "url"}`,
  where `event` is `price_alert`, `test`, `rent`, `extend`, `autorent`, `ticket`, `pyblock`
  or `p2hash`, and `offers` (price alerts) lists each rig with `rig_id`, `name`, `price`
  (fee included) and `price_no_fee` in `unit`, `th`, `min_hours`, `max_hours`,
  `hour_price`, `region`, `rpi`, `perf30`, `online`, `favorite` and its MRR `url`.

Each webhook is sent in its own thread with an 8 s timeout and no retries, so a slow or
broken one holds back nothing else; redirects are not followed and no proxy is used, so the
URL (which often carries a secret: the ntfy topic, the Discord token) only ever goes to its
own host. Only http and https URLs are accepted. The URL is never shown again in full, only
as `https://host/…tail`, also in logs and results; leave it empty when saving to keep it.
The list lives in `config.json` (`webhooks`), the last results in `webhooks.json` (600,
gitignored).

### Layout

The sticky header (gateway, **total gateway hashrate**, pool and shares, MRR balance,
last update) and the top of the page (KPIs, charts and the comparison) are always shown.
Below them, top to bottom: the market (with a big "Actualizar mercado" button in its
title; MRR and PyBLØCK, and inside PyBLØCK its packages and P2Hash, each folding on its
own), finished rentals (favourites ⭐ and blacklist 👎 in their own list at the end), the
active rentals, your gateways, the gateway's ASICs, the cheap-hashrate alerts, the
automatic rentals and the logs. Each is a collapsible section: click the title. They
start closed except the market, open with MRR's list inside; each browser remembers
which ones you leave open (`localStorage`; the page works the same without it).

### Smaller changes

- `datum_service_scope`: `"system"` shows the journal of a system unit
  (`journalctl -u`) instead of a user unit.
- IPv4-mapped client addresses (`::ffff:1.2.3.4`) are shown and reverse-resolved as IPv4.
- Clients whose worker is `<worker_prefix><digits>` are labelled `MRR proxy` even when
  the proxy has no reverse DNS.

## Install

```bash
git clone https://github.com/Kilombino/mrr-command-center ~/mrr-command-center
cd ~/mrr-command-center
./install.sh                   # config.json from the example, dashboard unit + launcher
nano config.json               # api_key, api_secret, profile_id, gateway password, own_addresses
python3 -I mrr_bot.py status   # checks the API key and balance
python3 -I mrr_bot.py pools    # checks the pool profile points at your gateway
systemctl --user enable --now mrr-dashboard.service
```

The dashboard listens on `dashboard_port` (7160) behind a password (a random one is
written to `config.json` on first start). On MRR you need an API key with *rentals* and
*balance* permissions (and *rent* to rent or extend from the dashboard), and a **pool
profile** (Account → Pools) whose pool is your gateway's public stratum address.
`profile_id` is the number of that profile.

If the gateway runs behind a VPN with port forwarding (the usual setup for a home node),
the stratum port MRR connects to is the forwarded one, not the local one.

`launcher/mrr-command-center.sh` opens the dashboard as a standalone window (Chromium app
mode); `install.sh` adds a desktop entry for it.

### DATUM gateways found next to the panel (1.7.0)

Packaged for Umbrel, the app's start hook lists every installed app that keeps a
`datum_gateway_config.json` (DATUM CONVOY, Horizon's DATUM (blake2b), Paul's Datum
(BLAKE2b) and Companion, PyBLØCK's CAROUSEL, CHIRP, WAVICLES…) with its stratum port, API
port, admin password and container; on StartOS, Datum Gateway and Datum (BLAKE2b) Companion
are optional dependencies. The panel checks each status page and stratum port and reads the
only usable one (or the only one with miners) as its main gateway; the others are listed in
**Tus gateways** to use instead, or to save with your public host. DATUM's own pages do not
show the stratum port: it comes from the app's config. A gateway set by hand is never
replaced. Elsewhere, give the panel a hints file (`MRR_DATUM_HINTS`, a JSON list of
`{id, name, stratum_port, api_url, password}`) or set the gateway by hand as before.

### Earnings estimate (1.7.0)

From a mempool.space-compatible API (`earnings.mempool_url`, default
https://mempool.kilombino.com, read at most every 15 minutes): the difficulty and the average
reward of the last 144 blocks give the expected sats per TH/s and day,
`1e12 × 86400 / (difficulty × 2^32) × average reward`. The card shows it for the hashrate
arriving now and over the last 6 hours, and for your MRR rentals against their daily cost;
each audited rental shows its expected sats against its cost. Costs are in MRR's coin and are
compared in sats through `alt_price`; without it only the sats are shown. It is an expected
value: solo mining pays it only on average, a pool smooths it and keeps its fee.

### Languages (1.7.0)

The Spanish text is the message id (`T('…')` in the page); `www/i18n/<lang>.json` translate it.
`python3 tools/i18n_extract.py --missing` lists what a language lacks, and the tests fail
while any id is untranslated. Corrections and new languages are welcome.

### MRR's API budget (1.7.1)

MRR answers at most 100 requests a minute per key. Every MRR call of the panel goes through
`ratelimit.py`: a sliding minute of 60 calls (`MRR_CALLS_PER_MIN`), where writes and the list
of your rentals may use all of it, the market listing, balance and pools 80 %, and the
sparklines, renewal prices and refunds 60 % (they queue up to 20 s, otherwise they are skipped
and asked again later). When MRR says "API Limit Reached" nothing goes out for a minute.
The overview reads your rentals in one call (the list already has what `/rental/<id>` gave),
the balance every 5 minutes (at once after renting or extending) and the market summary every
2 minutes; the market listing stops at the last page that can matter (the market card's price
filter, the price alert threshold or the automatic rentals' maximum, whichever is higher); a
rental's pool is read again every 15 minutes; sparklines are kept 30 minutes.
`GET /api/mrr-calls?minutes=10` shows the calls per kind, with errors and limit hits.

"Actualizar mercado" reads MRR again (unless the listing is under 15 s old) and replaces the
table; if MRR fails, the card says so and how old the listing it still shows is.

### TideHash (1.7.1)

A read-only box in the market card shows TideHash's minimum bid (USD/TH/day and the market's
unit at its BTC price), free capacity, whether orders are open and the top of its orderbook,
from its public API every 3 minutes (`"tidehash": {"enabled": true, "refresh_s": 180}`).
Ordering happens on https://tidehash.com.

### Re-rent on the fly (1.7.2)

Under the automatic rentals' filters, "Re-rent on the fly" (`autorent.rerent_enabled`, off;
`autorent.rerent_min_pct`, 100) looks at the history of finished rentals (7 days): a rig whose
last finished rental delivered at least that % of what was paid goes first as soon as it is back
on the market, without the quality filters (regions, hashrate, minimum price, RPI, new rigs,
perf 30 min and 24 h). The money limits and the blacklist still apply; shared rentals (several on
one worker) do not count. The notice and the log say it was re-rented and what its last rental
delivered.

## Config reference

Keys marked *market* decide which rigs the market card lists (and the upstream bot rents); keys marked *bot* only matter for the upstream bot.

| key | default | meaning |
|---|---|---|
| `api_key`, `api_secret` | | MRR API credentials |
| `algo` | `blake2b` | MRR algo name |
| `currency` | `BTC` | balance / price currency |
| `profile_id` | | MRR pool profile that points at your gateway |
| `reserve_btc` | 0 | never spend below this confirmed balance (*bot*) |
| `max_spend_per_run_btc` | 0.002 | hard cap per pass (the timer interval is the cap window) (*bot*) |
| `max_concurrent_rentals` | 1 | rigs rented at the same time (*bot*) |
| `max_hours` / `min_hours` | 240 / 3 | rental length bounds (*market*) |
| `min_rpi` | 85 | rig performance index floor (0-100) (*market*) |
| `allow_new_rigs` | false | accept rigs with no rental history (*market*) |
| `min_perf_ratio` | 0.75 | last-30-min / advertised hashrate floor (*market*) |
| `max_price_premium` | 1.25 | ignore rigs above market `last_10` × this (*market*) |
| `price_tolerance` | 0.05 | ties within this fraction go to the longest rental (*bot*) |
| `fee_rate` | 0.03 | MRR renter fee added on top of the rig price |
| `extend_window_hours` | 2 | extend rentals ending within this window (*bot*) |
| `excluded_regions`, `excluded_rigs` | `[]` | blacklist by region code / rig id (*market*) |
| `telegram.token`, `telegram.chat_id` | | Telegram bot token + chat for rent/extend notifications |
| `webhooks` | `[]` | optional webhooks for the same notices: `{id, label, url, enabled, format, events}` (see Webhooks) |
| `dashboard_port` | 7160 | dashboard listen port (binds all interfaces) |
| `dashboard_password` | random | dashboard login |
| `own_addresses` | `[]` | your payout addresses, to tell your miners from foreign ones |
| `gateway.url/user/password` | `http://127.0.0.1:7158`, `oracle` | DATUM gateway admin page + digest auth |
| `datum_service` | `datum-convoy.service` | systemd unit whose journal the dashboard shows |
| `datum_service_scope` | `user` | `user` or `system` |
| `read_only` | false | the dashboard never rents nor extends |
| `bot_ui` | false | true: show the upstream bot’s controls, history and log |
| `rent_address` | `""` | payout address for rentals made from the dashboard, `""` = profile's |
| `coin_label` / `unit_label` | `BTC` / `sats` | names shown for MRR's currency and its 1e-8 unit |
| `alt_price` | `{}` | optional second price unit: `label`, `url`, `path`, `invert` |
| `earnings.enabled` / `earnings.mempool_url` | true / `https://mempool.kilombino.com` | earnings estimate and the mempool API it reads |
| `datum_detect` | false | look for the known Umbrel DATUM apps also outside a packaged install |
| `pyblock.enabled` | true | show PyBLØCK packages and allow manual orders |
| `pyblock.api` | `https://b.pyblock.xyz:8443/api/market/v1.php` | PyBLØCK Market API base |
| `pyblock.gateway.host/port` | | public stratum of your DATUM gateway (required to order) |
| `pyblock.gateways` | | saved gateways `[{name, host, port, api?, primary?}]`: public stratums to choose for orders and, with `api` (`{url, user, password}`, a DATUM status page), extra gateways the panel reads (1.6.0) |
| `pyblock.backup.host/port` | | optional second gateway |
| `pyblock.address` | `""` | payout address for PyBLØCK orders, `""` = `rent_address`, then the profile's |
| `pyblock.worker_prefix` | `pyb` | worker = prefix + 6 random hex per order |
| `p2hash.enabled` | true | show P2Hash listings and allow renting |
| `p2hash.relays` | PyBLØCK's, relay.kilombino.com, nos.lol | Nostr relays for listings and messages |
| `p2hash.nwc` | `""` | the paying wallet connection (set from the dashboard; never shown) |
| `p2hash.gateway.host/port` | `pyblock.gateway` | public stratum the hashmaker's rig mines to |
| `p2hash.caps.rental_sats` / `day_sats` | 0 / 0 | caps (0 = off; automatic payment needs both; the dashboard's values win) |
| `p2hash.min_pct` | 0.5 | least share of the advertised hash, since the last payment, that keeps paying |
| `p2hash.worker_prefix` | `p2h` | worker = prefix + 6 random hex per rental |
| `price_alert.enabled` | false | private Nostr message when a rig is under the threshold (set from the dashboard) |
| `price_alert.recipient` | `""` | your npub (or hex key) |
| `price_alert.threshold` / `with_fee` | 0 / true | unit per TH per day; compare with MRR's fee included |
| `price_alert.min_th` / `min_hours` / `online_only` / `favorites_only` | 0 / 0 / true / false | filters |
| `price_alert.rpi_min` / `allow_new` / `price_min` / `hour_max` / `th_max` / `hours_max` | 0 / true / 0 / 0 / 0 / 0 | filters shared with the automatic rentals (0 = none) |
| `price_alert.last24_min_pct` / `perf24_min_pct` / `perf30_min_pct` / `regions` | 0 / 0 / 0 / [] | same, in % of the advertised hashrate; regions empty = all |
| `price_alert.interval_min` | 5 | minutes between checks |
| `price_alert.relays` | relay.kilombino.com, nos.lol, relay.primal.net | where the messages go (plus your kind 10050 inbox relays) |
| `audit.enabled` | true | record gateway samples and show the rental audit |
| `audit.assign_workers` | false | give each active rental its own worker through the MRR API (needs the "rent" permission; without it, use `address.mrr{#rnid}` in the pool profile) |
| `audit.worker_prefix` | `mrr` | worker name = prefix + rental id |
| `audit.sigma` | 3 | standard deviations before calling a rental short |
| `audit.retention_days` | 7 | how long gateway samples are kept in `audit.db` |
| `audit.series_hours` / `audit.series_bucket_s` | 6 / 600 | per-rental chart span and bucket |
| `audit.history_days` | 7 | how long finished rentals stay in the history |
| `audit.favorite_pct` | 95 | % of the paid hashrate a finished rental needs to star its rig |
| `audit.tickets.max_pct` | 100 | after the end: flag only below this % of what was paid (and beyond `sigma`) |
| `audit.tickets.sigma` | `audit.sigma` (3) | standard deviations of shortfall needed after the end |
| `audit.tickets.min_expected_shares` | 200 | shares the paid hashrate should have brought in, to judge at all |
| `audit.tickets.after_end_h` / `window_h` | 8.5 / 12 | when to look after the end / MRR's claim window |
| `audit.tickets.min_fraction` / `min_observed_h` / `early_max_pct` | 0.5 / 1 / 95 | the early warning to the hashmaker (the first and the last can also be set from the panel, which wins) |
| `own_workers` / `own_user_agents` | `[]` | your own miners, never shown as rentals |
| `other_sources` | p2phash, TideHash, RouteHash | `[{"name": …, "match": [substrings]}]` for detected rentals |

## Upstream bot (optional)

Marcano's original rental bot is still here (`mrr_bot.py`): every 15 minutes it extends
rentals about to end and rents the rig that buys the most TH·hours with the budget. It is
off in this fork. To use it, set `"bot_ui": true` (controls, history and log in the
dashboard), run `./install.sh --with-bot` and read
[the upstream README](https://github.com/MarcanoFilms/mrr-blake2b-bot#how-it-decides) for
how it decides.

## Files

```
dashboard.py      MRR Command Center server
pyblock.py        PyBLØCK Market: packages, manual orders, market orders, order status
p2hash.py         P2Hash renter: listings, requests, tranche payments, caps
alerts.py         price alerts by private Nostr message (NIP-17)
nostr.py          minimal Nostr in the standard library (BIP-340, NIP-44, NIP-17, NIP-19, NWC, WebSocket)
tickets.py        evidence text for MRR tickets and the automatic notice
detect.py         the DATUM gateways installed next to the panel (hints, known apps, probes)
earnings.py       expected earnings from a mempool API
tools/            i18n_extract.py: the translatable message ids
tests/            unit tests (python3 -m unittest discover -s tests)
audit.py          rental audit: gateway samples, verdicts, per-rental worker, history, favourites
mrr_bot.py        MRR API client (and the upstream bot, off by default)
www/index.html    dashboard UI (single file, no build step)
www/i18n.js       translations at run time; www/i18n/<lang>.json the dictionaries
www/img/          logo, favicon and login cover
docs/img/         screenshots for this README (personal data masked)
systemd/          mrr-dashboard.service (+ the upstream bot's units)
launcher/         Chromium app-mode launcher + .desktop template
config.json       your secrets and knobs (gitignored)
state.json        API nonce + action log (gitignored)
history.json      gateway hashrate history (gitignored)
audit.db          gateway samples, rental history, favourites, ticket log (gitignored)
pyblock.json      PyBLØCK orders with their secret ids (600, gitignored)
p2hash.json       P2Hash buyer key, payments (24 h cap) and history (600, gitignored)
price_alert.json  the panel's Nostr key for price alerts and which rigs were announced (600, gitignored)
```

## Notes and gotchas

- MRR API nonces must be strictly increasing per key. API calls are serialised with a
  file lock (`.mrr.lock`) and the last nonce lives in `state.json`. Do not run two
  programs against the same key with different state files.
- MRR applies a renter fee on top of the rig price (3 % at the time of writing,
  `fee_rate`); the dashboard includes it in costs and hourly prices.
- The source text of the UI is Spanish; the six languages come from `www/i18n/`. The ticket
  text for MRR's support is always English.
- Run the scripts with `python3 -I` (as the units do) so nothing in the working
  directory can shadow standard modules.

## License

MIT. Original bot, MRR client and dashboard by [Marcano Trades](https://github.com/MarcanoFilms).
Rental audit, manual renting, history and the other changes in this fork by
[Kilombino](https://github.com/Kilombino), same license.
