# Changelog

## 1.8.2 (1 Jan 2027)

- **One verdict per rental.** The face, the % shown, the verdict, the "Abrir ticket" button, the
  automatic ticket notice and the blacklist now all come from the same judgement: happy at 100 %
  or more of what was paid, sad only when the rental is clearly short (beyond the statistical
  noise, or nothing arrived) and under 95 %, straight otherwise. Before, the happy face also
  needed more than MRR reports, which the gateway never shows (it counts about 3 % under MRR's
  own figure), so no rental over 100 % smiled; the verdict compared the shares with a plain mean
  of the vardiff while the % came from the work, so a rental at 94.7 % could read "de sobra" next
  to a sad face; and finished rentals at 96–99 % (beyond 3 sigmas) offered a ticket with a
  straight face. The audit now weighs the vardiff by the shares, and the saved history is judged
  again from each rental's own % and shares. A rental beyond the noise but at 95 % or more reads
  "algo corto" in amber, with no ticket; a % right next to 95 or 100 keeps one decimal. Asked by
  a user.
- **⭐ and 👎 on finished rentals.** Each row of "Terminados" has a favourite and a blacklist
  button for its rig, showing its state; the blacklist asks first. Asked by a user.
- **The automatic rental notice starts with the money.** The Telegram/webhook notice of an
  automatic rental now opens with what it cost (fee included) and the MRR balance left after
  paying it: the balance read again right after renting, or the balance before minus the cost,
  marked ≈, when MRR has not shown the payment yet. Asked by a user.
- **Bigger folds.** "Cómo va a ir bajando tu hashrate comprado" is a large button with "Ver" /
  "Ocultar", and the collapsible sections have a 30 px arrow. Asked by a user.
- **New version, reload.** A panel tab left open across an update says so and offers a reload
  (it only polls the API, so it kept showing the old page).

## 1.8.1 (31 Dec 2026)

- **"Bought hashrate" and "hashmakers".** The panel now says what you get on MRR is bought
  hashrate (*hashrate comprado*): only the machines are rented. The people who rent out the
  rigs (MRR owners, PyBLØCK and P2Hash sellers) are *hashmakers* (the buyer is the hashtaker; the
  panel speaks to you directly, so it needs no word for you). Every page text, server message and
  Telegram notice, in all six languages; hashmaker is kept untranslated. Asked by a user.
- **The runway list counts down.** Its main column is now what you have left after each machine
  ends, positive and going down from "Ahora" to 0 like the chart; the rig and its end are stacked
  on the left with what it brings as a small "aporta X TH/s". No negative numbers anywhere in the
  box, and it fits a phone without scrolling sideways.

## 1.8.0 (31 Dec 2026)

- **How your rented hashrate will go down.** Under "Te queda hashrate alquilado…" in the
  "Cotejo" card there is a fold, closed by default (the browser remembers if you leave it open),
  that lists every live rental in the order it ends: rig, end date and time, time left, the TH/s
  it brings (the advertised figure, the same as "El próximo en terminar") and the rented TH/s
  you still have right after it ends. Opened, it also draws a projected step chart from now until
  the last rental ends: each step down is a rental ending (hover or tap it for the rig, the time
  and what is left), with the hashrate reaching your gateway now as a dashed line. It uses the
  audit data the panel already has, so it makes no extra MRR API calls. Asked by a user.

## 1.7.9 (29 Dec 2026)

- **Market table: price first, the rig last.** The columns of the MRR market table (the manual
  rental card) now follow what matters when choosing a rig: price per TH and day first, then the
  price per hour with the fee, hashrate, hours min–max, RPI, performance in the last 30 min and
  24 h, the 24 h graph and the region, then the rent button, favourite/blacklist and the rig. The
  rig column is narrower: a long name is cut with an ellipsis and shown whole on hover. The
  "most TH·h", blacklist and filtered-out tags now sit under the price. Asked by a user.

## 1.7.8 (25 Dec 2026)

- **Webhooks, a third channel for the notices.** Optional, like Telegram and Nostr: in the alerts
  section, "Webhooks" takes up to 10 URLs, each with an optional name, an on/off switch, a format
  and its own "Probar" (test) button with its last result. The format is detected from the URL or
  chosen: ntfy (ntfy.sh or your own server; plain text with Title, Tags, Priority and Click
  headers), Discord (`{"content": …}`, cut at 2000 characters) or JSON for anything else (`event`,
  `title`, `text`, `offers` with each rig's id, name, price, TH/s, hours, region and MRR link,
  `at`). Every notice goes to every enabled webhook: price alerts, manual rentals and extensions,
  automatic rentals, the automatic ticket, PyBLØCK and P2Hash (or only the price alerts, if you
  choose so). Any one channel is enough for the price alerts. Each webhook is sent once, in its
  own thread, with an 8 s timeout and no redirects, so one that fails holds back nothing else;
  the URL (which often carries a secret) is only sent to its own host and is masked everywhere
  after saving.
- **The rental audit no longer stops at the first rental it cannot reassign.** With an MRR API
  key without the "rent" permission and several rentals on the same worker, MRR refused the
  first change of pool user ("No Permission") and the whole pass stopped: the other rentals were
  not updated, and a rental remembered earlier could be "measured" with the hashrate of every
  rental on its worker (a 0.5 TH/s rental shown at 5875 %). Now each rental is handled on its
  own, keeps its real worker (so it shows as "worker compartido", not measured), the card says
  why, and a refused change is tried again at most once an hour. When the panel knows the key is
  read-only (the packaged app reads its permissions when you link it), it does not try at all and
  only shows a calm note suggesting `address.mrr{#rnid}`, and only when rentals share a worker.
- **MRR's `{#rnid}` in the pool user.** Set the user of your MRR pool profile to
  `address.mrr{#rnid}` and MRR puts each rental's number there: every rental arrives with its own
  worker, the same one the panel would give it, without the panel changing anything (no "rent"
  permission needed). The audit reads both the template and the value MRR returns; `{#rgid}`
  (rig id) is understood too, and per-connection variables such as `{#tnid}` are measured
  together as the one rental. Explained in the panel next to the worker note and the shared-
  worker help.

## 1.7.7 (24 Dec 2026)

- **The expected earnings no longer drop to 0 sats a day.** Some mempool builds for Bitcoin BLAKE2b
  (the Umbrel app) report the current difficulty as hashes per block, 2^32 times the usual value,
  so the estimate came out as 0. The panel now takes the difficulty from the bits of the latest
  block, which mean the same everywhere, and only falls back to the reported value (divided by
  2^32 when it is in hashes).

## 1.7.6 (24 Dec 2026)

- **More refusals from MRR are recognised as such.** MRR sometimes answers a rental with a generic
  "Error creating rental - code 103" and puts the real reason ("This rig is no longer available. It
  may have been rented by someone else.") in a separate field. The panel now reads that field too,
  and "Error creating rental" counts as a clear refusal: the automatic rentals skip that rig and go
  on with the next one instead of switching themselves off.

## 1.7.5 (23 Dec 2026)

- **A rig taken by someone else no longer switches the automatic rentals off.** When MRR answers
  the rental with a clear refusal of its own ("This rig is presently unavailable", not enough
  balance, the price...), nothing was rented: that rig is skipped, nothing is counted against the
  budget, the log says "MRR refused it" and it goes on with the next rig. Only an answer that
  leaves doubt (a timeout, a lost connection, a server error, an unreadable reply) still switches
  them off, because then the rental may exist.
- **The automatic-rental fields save themselves.** No need to press *Save*: a field saves when you
  leave it (or press Enter), and while renting is off or simulating also after a pause in typing.
  While renting for real it waits until you leave the field, so a half-typed number never applies.
  Next to the buttons it says *Unsaved changes…*, *Saving…*, *Saved ✓* or why it was not saved,
  and the wrong field turns red. Turning on real renting still asks first, with the big warning.
- **Simulate now uses what is in the form**, saved or not: try values before they apply (pressing
  the button does not save them; *Save* or the next change does). It never rents.
- **Bigger Save and Simulate now buttons**, in a bar that stays at the bottom of the screen while
  you edit the filters, also on a phone.

## 1.7.4 (23 Dec 2026)

- **Export and import the blacklist by rig ID.** Under ⭐ Favourites and 👎 blacklist, *Export
  blacklist* shows the list as rig IDs, one per line with the rig's name and why it is there after
  a #, to copy or download as a .txt. *Import blacklist* takes a pasted or uploaded list of rig
  IDs or MRR rig links, separated by commas, spaces or lines (anything after # is ignored), and
  shows first how many are new, how many were already there and which are not valid. Saving adds
  them (marked "imported") and takes nothing off; *Replace the whole list* takes off the rigs not
  in it, only after a confirmation. So a list can move between panels, or be shared.
- **Automatic rentals at once: up to 1000** (it was 50). What limits the spending is still the
  daily budget, the maximum per rental and the price ceiling.

## 1.7.3 (21 Dec 2026)

- **Price alerts by Telegram only.** Turning the alerts on with Telegram ticked, the bot set up
  and no npub was refused ("your npub is missing, or set up the Telegram bot"): the check did not
  see the bot's settings. It does now, so the npub can stay empty when the alerts only go to
  Telegram.
- **Mid-rental warning to the owner, your way.** It now waits for half the rental by default
  (it was a quarter). When it goes out (the point of the rental) and what counts as short (95 %
  of what was paid by default) are set next to its switch, and each running rental has a 📨
  button to switch the warning off for that rental or give it its own point; that setting is
  forgotten once the rental ends.
- Packaged (Umbrel, StartOS): the **MRR API key** card folds like the other cards. It starts
  folded once a key is linked (the title still shows which key) and open while there is none;
  it remembers how you leave it, and its buttons work in both states.

## 1.7.2 (19 Dec 2026)

- **All your running rentals.** MRR hands out the running rentals 25 at a time, whatever limit is
  asked for, and the panel only read the first page: with more than 25 running, the count, the
  hashrate paid for, the audit, the worker assignment and the automatic rentals' "already rented"
  list missed the rest. It now reads every page (the panel matches MRR's own count again).
- **Renting several in a row no longer trips the panel's own API budget.** The price check just
  before renting was a low-priority call, queued behind the charts, and could fail with "MRR API
  budget used up (60/min)". It now goes first, like the rental itself.
- **Automatic rentals react sooner**: a pass also starts as soon as a fresh MRR listing comes in
  (the market card, the price alerts), at most every 10 s, and its 24 h graph checks no longer
  wait behind the dashboard's charts.
- **Re-rent on the fly** (automatic rentals, off by default): a rig whose last finished rental
  delivered at least a set % of what was paid (100 % by default) is rented first as soon as it is
  back on the market. It skips the quality filters (regions, hashrate, minimum price, RPI, new
  rigs, perf 30 min and 24 h); the price and hour maximums, hours, daily budget, maximum per
  rental, number at once and the blacklist still apply. Shared rentals do not count.
- Continent-wide regions (ap, sa, af) show their name next to a small code badge instead of a
  globe, which read as "the whole world"; the automatic rentals log comes folded.

## 1.7.1 (14 Dec 2026)

- **Far fewer MRR API calls.** The panel asked MRR for each running rental again on every
  overview (one `/rental/<id>` per rental every 30 s, though the list already has the same data)
  and for each rental's pool every 2 minutes; with 20+ rentals, plus the sparklines of the market
  card, it went past MRR's 100 calls a minute and its answers turned into "API Limit Reached".
  Now the overview is one call, the balance is read every 5 minutes (at once after renting or
  extending), the market summary every 2, pools every 15 minutes, sparklines are kept 30 minutes,
  refunds every 15, and the market listing stops at the last page that can matter.
- **One budget for every MRR call** (`ratelimit.py`): 60 a minute by default
  (`MRR_CALLS_PER_MIN`), by priority (writes and your rentals first, sparklines and prices last),
  with a minute's pause when MRR says to slow down. `GET /api/mrr-calls` shows what was asked.
- **"Actualizar mercado" really refreshes**: it reads MRR again and replaces the table; if MRR
  fails, the card says so and how old the listing still shown is (automatic rentals and alerts
  never use an old listing). A late answer no longer overwrites a newer one. Sparklines refused
  by the budget are asked again 90 s later.
- **TideHash box** in the market card (read-only): minimum bid in USD/TH/day and in the market's
  unit (at TideHash's BTC price), free/total capacity, whether orders are open, the top bids of
  its orderbook and a link to order on tidehash.com. From its public API (`/api/pricing`,
  `/api/stats`, `/api/orderbook`), read at most every 3 minutes through a budget of its own;
  errors keep the last reading quietly. `tidehash.enabled` (default true) turns it off. Nothing
  is ordered from the panel: TideHash's order API is private. A line compares its minimum bid
  with the cheapest MRR rig plus MRR's fee (from the cached market, no extra call), green when
  TideHash is cheaper, red when dearer.

## 1.7.0 (13 Dec 2026)

- **The panel finds your DATUM.** `detect.py` looks for the DATUM gateways installed next to it:
  the platform tells it which apps keep a `datum_gateway_config.json` (stratum and API ports,
  admin password) and the panel also knows the Umbrel store apps by name: DATUM CONVOY, Horizon's
  DATUM (blake2b) (stratum 23339), Paul's Datum (BLAKE2b) and its Companion, PyBLØCK's CAROUSEL,
  CHIRP and WAVICLES (and their fallbacks), and the SHA-256 ones, shown with a warning and never
  used on their own. Each one's status page and stratum port are checked (a `mining.subscribe`).
  With one usable gateway (or only one with miners on it) the panel reads it as its main gateway
  without asking; "Tus gateways" lists them all with "Usar como principal" and "Guardar con mi
  host…" (the saved gateway takes the app's status page and password from the server, never from
  the browser). A gateway set by hand is never replaced; the platform's own wiring
  (`MRR_GATEWAY_URL`) still wins. The main gateway shows its stratum port, which also tells
  apart MRR pool profiles that mine elsewhere.
- **What your hashrate earns.** New card with the expected sats per day for the hashrate
  reaching the gateway now and over the last 6 hours, and for your MRR rentals against what they
  cost per day with MRR's fee (through `alt_price`). Each audited rental shows the sats expected
  over the whole rental (for what arrives, or what was paid for until it is measured) against
  its cost, as a percentage. From a mempool.space-compatible API, default
  https://mempool.kilombino.com (changeable in the card, `earnings.mempool_url`): difficulty from
  `/api/v1/mining/hashrate/3d`, average reward of the last 144 blocks from
  `/api/v1/mining/reward-stats/144`, the tip from `/api/blocks/tip/height`, read at most every
  15 minutes. sats per TH/s per day = 1e12 × 86400 / (difficulty × 2^32) × average block reward:
  an expected value, labelled as an estimate.
- **Six languages.** The interface (and the sign-in page) is in English, Spanish, Portuguese,
  French, German and Italian: from the browser's languages, English otherwise, or chosen in the
  header (remembered in the browser). The Spanish text stays the message id; `www/i18n/<lang>.json`
  hold the translations, `www/i18n.js` translates the static page and the server's messages
  (also those with values in them), and `tools/i18n_extract.py` lists every id. The text of MRR
  tickets stays in English, for MRR's support.
- **Automatic rentals react faster:** a pass every minute by default (was 5), on MRR's listing
  no older than a minute.
- **Automatic rentals react faster:** a pass every minute by default (was 5), on MRR's listing
  no older than a minute.
- **A slot frees when MRR says the rental ended:** an automatic rental holds a slot while MRR
  lists it as running (or for 10 minutes after renting, until MRR shows it), not for all the
  hours it was rented for, so one that ends or is cancelled early no longer blocks new ones.

## 1.6.9 (8 Dec 2026)

- **New page order.** Under the comparison: the market (open, with MRR's list open inside and a
  big "Actualizar mercado" button in its title), finished rentals (favourites and blacklist in
  their own collapsible list at the end), active rentals, your gateways, the ASICs, the
  cheap-hashrate alerts, the automatic rentals and the logs. Every one of them folds, active
  rentals too; all start closed except the market (the remembered state starts over once).
- **Cheap-hashrate alerts take the filters of the automatic rentals:** minimum RPI (with or
  without new rigs), minimum price, maximum per hour with the fee, TH/s range, last 24 h worst
  stretch and average, last 30 min, hours range and regions. Empty = no filter. New rigs (no RPI
  yet) are left out unless "también rigs nuevos" is ticked, as in the automatic rentals. The
  alert lists the rig's RPI.
- Price alerts: the Telegram box saves itself when ticked, and the refresh every minute no
  longer undoes boxes ticked but not saved yet.

## 1.6.8 (30 Nov 2026)

- **Cheap-hashrate alerts: Nostr and Telegram are tested on their own.** "Enviar prueba" became two
  buttons, "Probar Nostr" (to the npub as typed, nothing to save first) and "Probar Telegram" (to
  the configured bot, no need to tick its box). Before, the single test needed a saved npub or the
  Telegram box ticked and always went to both. The two channels are labelled as such in the card.

## 1.6.7 (29 Nov 2026)

- **Fixed: finished rentals shown as "sin worker" although they mined.** MRR stops giving a
  rental's pool around its end, and the panel took that for "no worker" and forgot the one it
  knew, so the rental was judged without gateway figures. The known worker is now kept. On
  start, rentals already saved that way are judged again when the gateway still has the shares
  of their worker (`<worker_prefix><rental id>`).
- **The ticket column says what happened with the automatic notice:** "aviso auto ✓" (and
  "dueño ✓" when the evidence was also posted to the owner) is shown next to a manual "ticket
  abierto" mark too, and a rental without a notice says why: no gateway figures, too few shares,
  within statistical noise, delivered what was paid, pending (8.5 h after the end) or switch off.

## 1.6.6 (29 Nov 2026)

- **Fixed: opening `/login` while already logged in** (a bookmark or a password manager such as
  Bitwarden) answered `{"error": "not found"}`. It now goes to the panel when there is a
  session, and shows the login page otherwise.
- **Fixed: a `TypeError` traceback in the log** when a request used a method the panel doesn't
  serve (e.g. `HEAD`): the request logger now handles the status object the server passes.

## 1.6.5 (28 Nov 2026)

- **Fixed: `audit.db` getting damaged while running** ("file is not a database" every few
  seconds an hour or so after starting, the web unusable until a restart). Cause: when a price
  alert was sent, the panel closed its Nostr relay connections (`wss://`) from the alert thread
  while each relay's own thread was still waiting to read. Closing freed the connection's file
  descriptor while OpenSSL, inside that read, still used it; the next file to open, very often
  `audit.db`, got the same number, and OpenSSL read the database as encrypted traffic, failed
  and wrote a TLS alert into it (bytes 5–28 of the header). Relay connections are now only
  shut down from other threads and closed by their own thread. On top of that:
  - a database found damaged while running is moved aside (`audit.db.corrupt-<date>`, with its
    -wal/-shm, the last 3 kept) and recreated once, without waiting for a restart;
  - one dashboard process per data folder (`.dashboard.lock`): a second one waits for the
    first to stop instead of sharing the database;
  - the same failure is logged once (then once every 10 min with a count), not every few
    seconds; no tracebacks when a browser hangs up mid-answer (BrokenPipe).
- **Cheap hashrate alerts also by Telegram.** The alerts card ("Avisos de hashrate barato")
  has the target price in your unit/TH/day, its on/off switch, and now "avisar también por el
  bot de Telegram" plus the bot's token and chat id (stored in config.json, never shown back).
  Nostr DM, Telegram, or both.
- **Automatic rentals (new, OFF by default).** A section under the alerts rents on MRR the rigs
  that fall inside all your ranges: region, hashrate, last 24 h (worst stretch), RPI, perf 24 h,
  perf 30 min, price/TH/day, price/hour with fee, hours; cheapest first, then best RPI. It
  starts in **simulate** mode (shows what it would rent). Renting for real needs the switch on,
  simulate off, a big confirmation and the limits: daily budget (rolling 24 h), maximum per
  rental (hours are cut to fit), price ceiling, hours, how many at once. Never in read-only,
  never a blacklisted rig or one you already rent; the rent is the manual one (same worker
  `address.mrr<id>`, same address), which re-reads the price just before renting. Every
  automatic rental is notified (Telegram / Nostr) and logged (`autorent.json`); an error after
  a rent was sent switches it off and tells you.
- **"Ocultar datos" button** in the header for screenshots: payout addresses, gateways
  (host:port), IPs, onion names, workers `mrr…/pyb…/p2h…` and rental numbers are masked in every
  view, including the rent confirmation (gateway, backup, payout); inputs are blurred.
  Remembered per browser.
- **Rent confirmations are big and centred** (MRR and PyBLØCK): large type, rig/package,
  TH/s, hours and total in big letters, "No, cancelar" focused by default.
- **Cancel an unpaid PyBLØCK order.** The invoice window and the order row have "Cancelar
  pedido": the panel stops waiting for it and drops it when the invoice expires (PyBLØCK's API
  has no cancel endpoint; its invoice expires by itself in minutes). It is still followed until
  then, so a payment made anyway is not missed. MRR rentals are charged at once and can't be
  undone, which the confirmation now says.
- **Invoice "copy" works visibly**: the button turns into "✓ Factura copiada", and toasts now
  show above dialogs (they used to fall behind the blurred backdrop).

## 1.6.4 (26 Nov 2026)

- **Backup gateway for PyBLØCK orders.** PyBLØCK now takes an optional fallback gateway per
  order: rented power moves to it while the main one doesn't answer. Next to "Usar este", the
  saved-stratum box has "Usar como respaldo" and "Sin respaldo"; the backup (marked ↺ in the
  list) must differ from the active one and is sent with every new order (`pyblock.backup`, which
  the backend already supported but nothing in the dashboard could set).

## 1.6.3 (26 Nov 2026)

- **A damaged audit database no longer stops the dashboard.** If `audit.db` can't be opened
  ("file is not a database", "malformed", e.g. after a power cut or a full disk), it is moved
  aside as `audit.db.corrupt-<date>` (with its -wal/-shm) and a new one is started. The audit
  history (finished rentals, favourites, blacklist, ticket marks) starts over; keys, config and
  everything else are untouched.

## 1.6.2 (26 Nov 2026)

- **With a single gateway, a pool profile pointing at another port is no longer taken for
  it.** Before, the only gateway was every profile's: choosing a profile that mines to
  `:23335` while the saved gateway is `:23334` moved PyBLØCK/P2Hash orders to `:23334`. Now
  such a profile shows "sin gateway guardado" (save that gateway to use it) and orders stay
  where they were. A gateway with no known stratum still takes every profile, as before.

## 1.6.1 (25 Nov 2026)

- **A pool profile pointing at a pool's DATUM port is flagged.** Port 28915 is where a
  gateway talks the DATUM protocol to its pool, not a stratum: a MRR pool profile pointing
  there sends rented hashrate to no gateway of yours. `profile_gateway()` returns
  `warn: "datum_pool"` (and no gateway) for it, and the packaged panel says so beside the
  profile instead of offering to save the pool as one of your gateways.

## 1.6.0 (24 Nov 2026)

- **Several DATUM gateways.** Besides the main one (the gateway API the panel always read:
  config `gateway`, or the one the platform wires in when packaged), the saved public
  stratums (`pyblock.gateways`) can carry a status page of their own (`api`: url, user,
  password): a second DATUM, or each pool's gateway of a PyBLØCK PATUM install (stratum
  23334, 23335…, status page 7152, 7153…, the same API as DATUM). The panel reads them all
  every 10 s, keeps each one's hashrate history (`history_gw.json`) and stores their
  connections in the audit, with the gateway's key in front of each connection id so two
  gateways never mix. A rental is measured by its worker on whichever gateway it reaches.
- **A rental shows where it mines.** The audit's passes already read every rental's pool:
  its host and port are now kept (`rental_worker.pool_host/pool_port`) and each rental shows
  `→ host:port` and its gateway. Without the audit the panel reads them itself, at most 10 a
  refresh and each again after 30 min (MRR's limit is 100 calls a minute). A rental belongs to
  the gateway whose stratum port it points at (and host, when two share a port); with a single
  gateway everything is that one, as before.
- **View selector at the top** ("Todos" and each gateway), shown when there is more than one:
  it filters the rentals, the KPIs, the hashrate chart, the ASICs table and the audit
  ("¿llega lo que pagas?", verdicts, per-rental chart) to one gateway; a gateway with nothing
  rented shows "nada alquilado", and one without a status page says so instead of showing
  another gateway's data. "Todos" adds them up. Kick acts on the client's own gateway.
- New collapsible card **"Tus gateways"**: each gateway with its stratum, status page, state
  (TH/s, ASICs) and whether PyBLØCK/P2Hash orders go to it; save or edit one (saving a saved
  stratum changes only that one: its name and page; an empty password keeps the saved one) or
  remove one. The main gateway can't be removed. `POST /api/gateways` (`api_url`, `api_user`,
  `api_password` besides 1.4.5's `action`, `gateway`, `name`; `primary` marks which saved
  stratum the main gateway's API belongs to). Status-page passwords live only in config.json
  (mode 600) and never appear in a response.
- `profile_gateway()`: where an MRR pool profile mines (its first pool, from MRR's list or
  `/account/profile/<id>`, kept 10 min) and which gateway that is, for the packaged app's
  profile selector.

## 1.5.0 (24 Nov 2026)

- **Price alerts by private Nostr message.** When a rig on MRR's market costs less than a
  threshold (the dashboard's unit per TH per day, MRR's fee included unless unticked), the
  panel sends a NIP-17 private message (a kind 14 rumor, sealed and gift-wrapped as kind 1059,
  NIP-44 encryption) from its own Nostr key to your npub. Any NIP-17 client (Amethyst, 0xchat,
  Primal...) shows it as a direct message: no Telegram, no central server. Optional filters:
  minimum TH/s, minimum rentable hours, online only (on by default), only ⭐ favourites;
  blacklisted rigs are never announced. Anti-spam: one message per check lists the rigs that
  newly crossed (up to 10, the rest counted); a rig is announced once while it stays below
  and again only after it went back above the threshold (or left the market) and crossed
  again. That state, and the panel's secret key, live in `price_alert.json` (mode 600,
  gitignored); the dashboard shows only the panel's npub ("Regenerar" makes a new one). A
  message that no relay accepts is tried again at the next check, and a failed MRR listing
  never re-arms the rigs.
- Settings in `price_alert` in config.json, edited from a new collapsible section "Avisos de
  precio (Nostr)" at the end, before the logs: on/off (off by default), your npub (or hex
  key; stored as npub, checked to be a point on the curve), threshold, fee, filters, check
  interval (5 min) and relays (by default relay.kilombino.com, nos.lol and relay.primal.net,
  each checked with a real send-fetch-decrypt round trip; your own NIP-17 inbox relays, kind
  10050, are added when you publish them). "Enviar prueba" sends a test message now and
  "Comprobar ahora" looks at the market at once. Hidden and refused in `read_only`.
- The market card and the alerts share one cached MRR listing (`market_rigs`), so the alerts
  add at most one listing per interval while nobody has the page open.
- `nostr.py` gains NIP-19 (`npub`, `parse_pubkey`, bech32).

## 1.4.5 (24 Nov 2026)

- **Several public stratums for PyBLØCK and P2Hash.** `pyblock.gateways` keeps a list of
  saved stratums (`{name, host, port}`, name optional), and `pyblock.gateway` stays the active
  one, so older configs and everything that reads it work unchanged (a config with only
  `gateway` is a list of one). A dropdown chooses which one new PyBLØCK orders and P2Hash
  rentals use (P2Hash when `p2hash.gateway` is empty, as before): for instance two ports of
  the same host running different gateways, one at a time, never mixed. Saving one with a
  name, using it and removing it (not the one in use) are in the PyBLØCK box of the market,
  or in the API key card of the packaged app. Only new orders change; running ones keep
  mining where they started. Local addresses are refused, as before. "Probar gateway"
  checks the one in use, and a cached result for another stratum is not shown for it.

## 1.4.4 (23 Nov 2026)

- **Blacklist in the market.** A rig goes on it by itself when a rental of it ends with the
  sad face (less than `blacklist_pct`, 95 %, of what was paid reached the gateway; mixed
  workers don't count) or when a ticket is opened for it: marked by hand, from the ticket
  dialog, or the automatic end-of-rental notice (the mid-rental message to the owner does
  not count). The market keeps showing it, in red with a "lista negra" tag that says why,
  and asks again before renting it; "ocultar 👎" hides them. 👎 next to the ⭐ puts a rig on
  the list or takes it off by hand, and the finished rentals section lists them with ✕.
  Taken off, a rig stays off until a new bad rental or ticket. The first start fills the
  list from the history already in `audit.db`.

## 1.4.3 (23 Nov 2026)

- **Refund amount in the history.** When MRR refunds a rental, the finished-rentals table
  shows how much (from the Credit/Refund entries of `/account/transactions` tied to the
  rental, read once every 10 minutes in a single call) in the coin, and the % of what was
  paid, instead of only a "refunded" badge.
- **Ticket column in the history.** MRR has no ticket API, so the panel records it: the
  "copy and open in MRR" button of the ticket dialog stores when it was used, each MRR
  row has a toggle to mark a ticket opened by hand on MRR's site (and to clear it), and
  rentals the automatic ticket acted on count too. The "Abrir ticket" button stops being
  offered once a ticket is marked or MRR has refunded. Marks live in `audit.db` and go
  with the history (7 days).
- **Shorter page.** Finished rentals, ASICs on the gateway, the market (MRR and PyBLØCK,
  and inside PyBLØCK its packages and P2Hash, each folding separately) and the logs are
  collapsible, title only by default; each browser remembers what is open. The header,
  KPIs, charts, comparison and active rentals stay as they were.
- **Total gateway hashrate in the sticky header**, always in sight; the header is more
  compact on phones.

## 1.4.2 (21 Nov 2026)

- **Rent on P2Hash from the panel.** P2Hash is PyBLØCK's hashrate market on Nostr: sellers
  list rigs with the PyBLØCK Hashrate Agent (signed NIP-99 listings with a BOLT12 offer),
  the buyer asks by NIP-17 and pays each tranche (10 min, say) in advance over its own
  wallet connection (NWC). The panel speaks the agent's protocol (`pyblock-hashrate/0`) with
  a small standard-library implementation of what it needs (BIP-340 signatures, NIP-44 v2,
  gift wraps, WebSocket, NWC), checked against nostr-tools and run end to end against the
  agent's own seller code. A pink box in the market card lists the rigs; a rental shows in
  the rentals card next to MRR's and PyBLØCK's with the same face, verdict and bars, the
  tranches paid with what the gateway measured in each, a countdown for the next payment
  and a Stop button; finished ones go to the history.
- **Nothing pays on its own by default.** Every tranche waits for a click ("Pagar tramo
  N", with the seller's grace period counting down and a Telegram notice). Paying tranches
  automatically needs the switch on, both caps set (sats per rental and per 24 h, 0 by
  default) and the box ticked for that rental. Either way a tranche is paid only if it is
  the next one of the running rental, for the listing's offer and price (+1 %), within the
  hours bought and the caps, and (from the 2nd on) the gateway saw at least half the
  advertised hash since the last payment, measured on the rental's own worker
  (`<address>.p2h<6 hex>`). The paying connection is pasted in the box, kept only in
  `config.json` (600) and never shown back; its budget is read before renting.
- **PyBLØCK market rentals made on their web**: "Añadir orden de PyBLØCK" takes the order's
  secret link (`market_minero.php?o=…`, read through `GET /orders/{secret}`) and follows it
  whole: rigs, the stratum user it mines with (so it is measured on its worker), status,
  refund. With only the miner's public id (`m·25f278f0`) the rig's current rental is
  followed as an estimate (verified TH/s, end and list price from `/rigs`), measured by
  address.
- **Detected connections without a worker are measured**: the gateway samples of a rental
  connection that sends only an address are stored under `@<source>:<address>`, so they get
  a real TH/s (since they arrived, or over the last hour) instead of "–", and PyBLØCK
  orders followed by address use the same key.

## 1.4.1 (20 Nov 2026)

- **The automatic ticket now follows MRR's policy**: it looks at a rental only after it has
  ended, inside MRR's 12-hour window, 8.5 h after the end (MRR reviews short rentals itself
  and refunds at the end or up to ~8.7 h later), and flags it when the final delivery is
  below 100 % beyond statistical noise (3 sigmas of the expected shares). Rentals MRR has
  already refunded are skipped (`was_refunded` or a Credit/Refund in
  `/account/transactions`). The Kilobot notice carries the ticket text and the time left;
  posting the evidence to the owner is a separate box (off).
- The mid-rental part is now only an optional early, polite message to the owner on the
  rental's thread (off by default), as MRR asks.
- **Your own miners are not rentals**: `own_workers` / `own_user_agents`, an "es mío" button
  on detected rows, and a separate "tu minero (sin alquilar)" line (a rig listed on
  PyBLØCK market comes back to your gateway through PyBLØCK's proxy when not rented).
- The history's "Abrir ticket" uses the same noise test, shows "reembolsado" / "avisado",
  and the ticket dialog says when MRR has already refunded the rental.

## 1.4.0 (20 Nov 2026)

- **Tickets for rentals that underdeliver.** MRR's API has no endpoint for tickets,
  disputes or refunds, so every MRR rental with the sad face gets an "Abrir ticket" button:
  the evidence (paid, what MRR says, what reached the gateway, shares against expected)
  ready to paste, copied, and the rental opened on MRR. Finished rentals keep the button
  while MRR's 12-hour claim window is open, with a countdown.
- **Automatic notice** (switch above the rentals, off by default): once per rental, while
  it runs with the rig online, past a quarter of its length and clearly short, the evidence
  is stored, a Telegram notice with the link is sent and, if a second box is ticked, the
  evidence is posted on the rental's message thread for the owner (the only write MRR's API
  allows here).
- **History**: a delete button on every entry (with a confirmation); paid PyBLØCK orders go
  to the history too; a rental MRR's list left out once is no longer taken for finished
  while it still runs (such entries are removed when it shows up again).
- **Other markets**: hashrate from PyBLØCK market and from configurable sources (p2phash,
  TideHash, RouteHash by default; matched on worker, user agent, reverse DNS or stratum
  user) is listed as "detected" with its TH/s now and over the last hour.
- Fixes: rig names MRR sends HTML-escaped are no longer escaped twice; the history no
  longer shows "BTC" instead of the configured coin name on first load; the extend box of
  a rental already past the rig's maximum no longer shows a negative number; renewal
  prices survive MRR's 100 calls/min limit (the last known ones are kept).
- Market: the rigs the filters drop are listed greyed with the reason under the usable
  ones, rentable all the same.

## 1.3.0 (15 Nov 2026)

- PyBLØCK orders made outside the panel can be added by pasting the order id or tracking
  link, measured on their worker or, without one, by payout address as an estimate.
- Unpaid PyBLØCK invoices are shown as such instead of as an expired rental.
- Extend: the cost is estimated from the rig's current price (MRR counted `getcost` as an
  extension request and refused the real one as too soon) and MRR's refusal is shown.

## 1.2.0 (15 Nov 2026)

- PyBLØCK rentals next to MRR: packages, manual orders with an invoice paid from your own
  wallet, status, and what each order delivers to the gateway.
- Price per TH/day paid and renewal price on every rental; faces, stars and verdicts for
  PyBLØCK rentals.

## 1.1.0 (13 Nov 2026)

- MRR balance as a pill in the header; minutes when less than an hour is left; favourite
  star under each rental's face; market columns RPI, Perf 24 h and Perf 30 min coloured.

## 1.0.0 (6 Nov 2026)

- First release: rental audit, manual renting, history and favourites, packaged for
  Umbrel and StartOS.
