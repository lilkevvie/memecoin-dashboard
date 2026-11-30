# Memecoin PAPER trader + data collector (Solana, GMGN read-only)

**Paper only.** No wallet, no GMGN account, no funding, no orders, no LLM calls. The code has no swap or
order functions. It uses GMGN's *public demo key* (`gmgn_solbscbaseethmonadtron`, published in the
gmgn-skills README) against read-only endpoints: `/v1/market/rank`, `/v1/trenches`, `/v1/token/security`,
`/v1/token/info`, `/v1/market/token_kline`, `/v1/user/smartmoney`, `/v1/user/kol`, `/v1/trade/gas_price`.

Folder: `/workspace/memecoin-paper` (all state lives here; nothing in dist/build/out/.cache).

## Commands
```
cd /workspace/memecoin-paper
python3 mpaper.py cycle       # one full cycle (what cron runs every 5 min)
python3 mpaper.py monitor     # position monitor (cron runs every minute; 3 ticks 20 s apart)
python3 mpaper.py summary     # equity vs $20, trades, win rate, costs, best/worst, open positions
python3 mpaper.py datastats   # dataset size / growth
venv/bin/python train_eval.py --target rug_24h   # or runner_6h | up_1h | rug_1h (offline model eval)
./setup_scheduler.sh          # (re)install cron + crontab; idempotent
```
Standard-library Python only for the bot (system `/usr/bin/python3`). `venv/` (scikit-learn, pandas) is
only for `train_eval.py`.

## Schedule
- `*/5 * * * *  mpaper.py cycle` -> `logs/cron.log`
- `* * * * *    mpaper.py monitor` -> `logs/monitor.log` (makes zero API calls when nothing is open)
- A file lock (`state/.cycle.lock`) prevents overlap; re-running is safe (idempotent: cooldowns stop
  re-buys, outcomes are labeled once, state is written atomically).
- Paper **entries stop** after `paper_entries_until` = 2026-12-07T01:15Z (Sun Dec 6, 7:15 PM CST, one week).
  After that, exits and data collection keep running until cron is removed (`crontab -r`).

**If the box is replaced/restarted:** cron is not started by the box automatically (PID 1 is tini, no systemd).
Run `cd /workspace/memecoin-paper && ./setup_scheduler.sh` — it reinstalls cron if missing, starts the daemon,
and writes both crontab lines. State/ledger/DB in this folder survive; `venv/` may need
`python3 -m venv venv && venv/bin/pip install scikit-learn pandas`.

## GMGN rate limits (why 5 min)
Docs (gmgn-skills `docs/cli-usage.md`): leaky bucket, Free plan rate/capacity 5/5, per-route weights; repeated
429s escalate to bans up to 5 min. The demo key is **shared with everyone**, and we observed
`x-ratelimit-remaining` of 1-3 out of 5. So: >=1.3 s between calls, max 50 calls per cycle, and a cycle
stops cleanly on any 429 (`note=rate_limited` in equity.csv). Typical cycle uses 10-40 calls.

## Strategy rules (all thresholds in `CFG` at the top of mpaper.py)
Candidates each cycle: GMGN trending 1m/5m/1h (100 each) + Trenches "completed". Rule groups:

**VAULT – strict gate. Missing/UNKNOWN data = reject.**
Cheap stage (from feed data): mint authority revoked; freeze authority revoked; honeypot flag 0 (if the
feed lacks it, it is marked `deferred` and the security endpoint check below is still required);
top-10 holders < 25%; dev-team hold < 5%; bundled-buy share <= 5% (`bundler_rate`; a literal 0 would reject
nearly everything — configurable); insider share <= 10%; sniper share <= 5%; rug_ratio <= 0.30;
not wash-trading; **no copycat ticker** (no other token with the same ticker seen in our DB in the
last 7 days with >= 2x this market cap — limited to coins we've seen); liquidity >= $15k;
market cap $30k–$5M; holders >= 300; age >= 30 min.
Deep stage (max 4 tokens/cycle, 2 calls each: security + info): LP locked >= 90% or burned
(bonding-curve tokens have no LP -> UNKNOWN -> reject); sell possible (honeypot 0 and can_not_sell 0);
no blacklist; sell tax < 5%; creator wallet hold < 5%.

**HOUND – entry trigger (required).** 5-min volume >= 3x the average 5-min volume of the last hour
(`volume_5m / (volume_1h/12)` from token info) **or** liquidity +10% vs ~15 min ago (our snapshots);
plus 5-min buy volume > sell volume.

**SHADOW – bonus only.** >= 3 distinct GMGN smart-money/KOL wallets buying the token in the last 10 min
(from `/v1/user/smartmoney` + `/v1/user/kol` feeds stored each cycle; wallets tagged `arbitrager` ignored).
One wallet adds nothing. *Limitation:* those feeds return only the latest ~50 trades and we poll every
5 min, so clusters are under-counted.

**ECHO – bonus only, capped at 0.15 of score.** Holder growth >= 5% in ~15 min; socials present and not
reused (twitter/website dup <= 1). Never a trigger.

**Score** = HOUND up to 0.60 (volume ratio scaled 0..0.40 at 6x, +0.20 liquidity add) + SHADOW 0.25 + ECHO <= 0.15.
Buy requires: all VAULT pass, HOUND trigger, buy pressure, score >= 0.40, free slot, cooldown clear.

**Sizing.** $20 virtual bankroll, $5 per entry (all buy costs come out of the $5), max 3 open, never
spends more than free cash. 6 h cooldown per token.

**CASHOUT – exits.** Hard stop -25% until tier 1. Sell 1/3 of the original position at +25%, +60%,
+120% (last tier sells the remainder). After tier 1 the stop moves to break-even (entry price), then trails
20% below the peak (never below break-even). Time exit after 6 h. Stops fill at the **actual observed
price** at the check (so gaps below -25% are realized), plus stop slippage.

**ALARM – emergency exits (close everything)**, checked every cycle and by the monitor every ~20 s:
- liquidity pulled: pool depth `sqrt(base_reserve*quote_reserve)` down >= 2% vs the last reading or vs
  entry. (We use pool k, not USD liquidity, because USD liquidity moves with price; a pool-address change
  resets the baseline instead of firing.)
- dev sold/moved: creator token balance down >1% from entry, or status changed from `creator_hold`.
- price -10% vs 1 minute ago while 1-min volume < 1/5 of 5-min volume (falling volume).
- data unreadable: 2 failed/incomplete reads in a row -> close at last price minus 5% haircut.
  (HTTP 429 on the shared demo key is NOT counted as unreadable.)

## Cost model (applied to every simulated buy and sell)
- GMGN fee 1% of notional (third-party guides quoting docs.gmgn.ai fee page).
- pump.fun fee 1% when the token is pump-launched (address ends in `pump` or launchpad=pump), on curve
  **or** on PumpSwap — conservative; exact PumpSwap fee not verified.
- Priority fee 0.001 SOL per transaction (GMGN "low" setting) at the live SOL price from
  `/v1/trade/gas_price` (`native_token_usd_price`), ~$0.07.
- Slippage = 1% base + 2 × trade_size / pool liquidity (constant-product price impact), +2% extra on
  stop/alarm sells, capped at 50%.
- Not modeled: Jito tips, failed transactions, token-account rent, MEV beyond the slippage base.
- Equity marks open positions at **liquidation value net of estimated exit costs** (honest, lower).
- Win = closed position with net P&L > 0 after all costs (partial sells summed per position).

## Files for the dashboard (stable names and schemas)
All in `/workspace/memecoin-paper`. Times are ISO-8601 UTC (`+00:00`). Written atomically where noted.

1. **`decisions.jsonl`** – append-only, one JSON object per token evaluated / position checked:
   `{"ts", "cycle_id", "address", "symbol", "source", "price", "verdict": "buy|skip|hold|sell",
     "reason": "plain English", "rules": {"VAULT": [check...], "HOUND": [check...], "SHADOW": [check...],
     "ECHO": [check...], "ALARM": [check...], "SCORE": {"total", "parts": {"hound","shadow","echo"}, "min_to_buy"}}}`
   where `check = {"group", "name", "value", "rule", "status": "pass|fail|unknown|deferred", "pass": bool}`.
   Groups appear only when evaluated (e.g. HOUND/SCORE only after deep checks; ALARM on position checks).
   `source` is the feed (`rank_1m|rank_5m|rank_1h|trenches_completed`) or `cycle|monitor` for positions.
   Rotated to `logs/decisions_<unix>.jsonl` when > 25 MB.
2. **`watchlist.json`** (atomic, rewritten each cycle) – coins close to passing:
   `{"updated_at", "count", "items": [{"address","symbol","score"(null if deep checks not run),"passed","total",
     "pass_ratio","failing":[ "GROUP.name" ],"price","liquidity","market_cap","holders","chg_5m","chg_1h","top10","source"}]}`
   (top 25; sorted by score, then pass_ratio, then liquidity).
3. **`status.json`** (atomic) – `{"updated_at","mode":"PAPER","cycle","note","api_calls","tokens_seen","new_tokens",
   "outcomes_labeled","sol_usd","equity","cash","open_positions","closed_trades"}`.
4. **`state/state.json`** (atomic) – cash, `positions{address: {...entry_price, tokens_left, tiers_done, peak,
   last_price, entry_k, ...}}`, cooldowns, `fees_paid_total`, `sol_usd`, `cycles`.
5. **`state/equity.csv`** – `ts,cash,positions_value_net,equity,open_positions,closed_trades,api_calls,note`
   (one row per cycle, plus a row when the monitor closes a position).
6. **`state/fills.csv`** – every simulated fill: `ts,trade_id,address,symbol,side,reason,price,tokens,notional_usd,
   gmgn_fee_usd,pump_fee_usd,priority_fee_usd,slippage_usd,cash_delta_usd,cash_after`.
7. **`state/trades.csv`** – closed positions: `trade_id,address,symbol,opened_at,closed_at,entry_price,cost_usd,
   proceeds_usd,pnl_usd,pnl_pct,fees_usd,exit_reasons,hold_minutes`.
8. `logs/bot.log`, `logs/cron.log`, `logs/monitor.log` – text logs.

## Dataset (`data/collector.db`, SQLite, WAL)
- `tokens` – one row per token ever seen: first sighting time/source/price/liquidity/mcap, creator,
  launchpad, socials, `label_priority` (see outcomes).
- `snapshots` – one row per token per cycle with ~50 numeric features (price, liquidity, mcap, holders,
  volume/swaps, price changes, top10/insider/rat/bundler/sniper/dev/creator shares, dev history
  `creator_created_count`/`creator_created_open_ratio`, fresh-wallet/bot/entrapment rates, smart/KOL
  counts, rug_ratio, honeypot, wash, mint/freeze renounced, curve progress, socials presence and dup counts,
  twitter rename/delete counts, CTO/dexscreener flags, image_dup, callout counts, age) plus derived
  `holder_growth_15m, liq_change_15m, copycat_flag, sm_buyers_window, kol_buyers_window`. Raw JSON kept on
  the first sighting only.
- `enrich` – deep-check data for VAULT survivors: 5m/1h volumes and ratio, buy/sell volume, pool reserves/k,
  LP lock %, burn status, taxes, honeypot/can_not_sell, dev balance/status, creator_open_count,
  twitter_create_token_count, smart/renowned wallet counts, score, raw security/info JSON.
- `sm_trades` – smart-money/KOL trades seen (tx, kind, maker, token, side, time, usd, tags).
- `outcomes` – per labeled token, anchored at first sighting price `p0`/`t0`: `p_15m, p_1h` (+ max/min in 1h,
  from 1m candles, labeled ~65 min after t0) and `p_6h, p_24h` (+ max/min 6h/24h from 15m candles, labeled
  ~24h05m after t0); returns; `rug_1h` = p_1h <= 20% of p0; `rug_24h` = p_24h <= 10% of p0;
  `runner_6h` = 6h high >= 2x p0. `status_*` = `ok` or `no_trades` (no candles -> price assumed unchanged).
  1h labels come free from our own snapshots when the token stayed in the feeds (`status_1h=ok_snapshots`,
  max/min then coarse, 5-min resolution); otherwise up to 28 kline calls per cycle, priority-1 first, oldest first.
  Priority 1 = seen in trending or liquidity >= $5k at first sighting; priority 2 = 15% deterministic sample
  of the rest (sha1 of address); priority 0 = never labeled. If the labeling queue backs up, `datastats`
  shows it as "pending 1h labels".

`train_eval.py` joins each token's first snapshot to its outcome, splits by time (older 70% train / newest
30% test), fits sklearn HistGradientBoosting, and prints AUC/precision/recall + permutation importances.
It refuses to run with < 200 labeled rows.

## Honest caveats
- Trade ids 1–3 were opened at 7:19 PM CST under the first (looser) v1 filters, before the VAULT/HOUND
  rules were added; they are managed by the v2 exits and tagged `rules_version: 1`.
- Paper fills assume we get the observed GMGN price ± modeled slippage; real fills on thin pools are worse.
- A win-rate target (e.g. 80%) is reported exactly as measured, never rounded up; small samples are noisy.

## Where it runs now (since Nov 29, 2026, 9:15 PM CT): GitHub Actions, 24/7
The box sleeps when idle, so box cron missed hours. The bot now runs on GitHub Actions in the public repo
`lilkevvie/memecoin-dashboard` (workflow `.github/workflows/bot.yml`, code in `bot/`, driver `bot/runner.py`).
Same code, same CFG, same Dec 6 7:15 PM CST stop on new buys; still paper-only, plain Python, zero AI calls.
- One ~5h45m job at a time: monitor every minute, cycle every 5 min. Near the end it queues its successor
  (concurrency group `paper-bot` = never two at once); a schedule at :07/:37 restarts the chain if it ever breaks.
- Live state: branch `gh-pages`, folder `botstate/` (state/*.csv, state.json, status.json, watchlist.json), pushed every 10 min
  together with the dashboard (gh-pages is the GitHub Pages source now).
- Dataset (collector.db + decisions logs): release `bot-data`, asset `data-<UTC time>.tar.gz`, every 30 min (newest 2 kept).
- Box cron for `cycle`/`monitor` (and publish_pages.sh) is commented out (`# moved-to-github-actions:`); the previous crontab
  is in `crontab.before-actions.txt`. This folder is now only a mirror: run `./sync_from_actions.sh` (add `--full` for the db)
  before `mpaper.py summary` / `datastats`.
- Stop the bot: Actions tab -> paper-bot-24x7 -> "Disable workflow", then cancel the running run.

## Position sizing (changed Nov 29, 2026, 9:45 PM CT, at Kevin's request)
New entries are confidence-sized: $5 at the minimum buy score (0.40), rising linearly to $10 at score 0.80 or higher
(e.g. 0.50 -> $6.25, 0.60 -> $7.50), all buy costs included. Capped at free cash; skipped if free cash is under $5.
`max_open` stays 3. CFG keys: `position_usd_min`, `position_usd_max`, `size_full_score` (`position_usd` kept = $5 base).
Positions opened before the change keep their $5 size.

## Realtime engine (since Nov 29, 2026, ~10:30 PM CT): `bot/fast.py` + `bot/learn.py`
Kevin asked for much faster, always-on, self-learning trading at $0. The runner now starts `fast.py` (asyncio) as one
long-lived process instead of the 5-minute cycle / 1-minute monitor. Same CFG rules, same files, still paper only.
- **Data (all free, no account):** PumpPortal websocket (every pump.fun launch + migration), DexScreener `/tokens/v1`
  (30 coins per call, ~60-180 calls/min of the 300 allowed, cache-busted), Jupiter lite price v3 (positions, shadows, hot list
  every 2 s), DexScreener boosts + GeckoTerminal trending (discovery). GMGN is used only for safety data: rank 1m/5m every
  minute, smart-money + KOL trades every minute, rank 1h + trenches + dataset snapshot + outcome labels every 5 minutes,
  security+info deep checks (max 5/min on the demo key), dev-balance check on each open position every 60 s.
  PumpPortal per-token trade streams cost SOL, so they are NOT used.
- **Decisions:** every tracked coin with fresh GMGN safety data is re-checked every 2 s: VAULT cheap checks on live
  liquidity/market cap (liquidity = lower of GMGN and DexScreener), learned blocks, then the live HOUND pre-trigger
  (DexScreener 5m volume vs 1h average, or liquidity +10% in 15 min, with more buys than sells). A trigger queues GMGN deep
  checks; a buy still needs VAULT deep + GMGN HOUND + score >= 0.40 (+ the model gate if it is switched on). Size $5-$10 by score.
  `max_open` is 8 but free cash still limits it.
- **Exits:** every second per position, price from Jupiter (<=5 s) or DexScreener (<=25 s) or GMGN info; pool depth from
  DexScreener reserves of the pinned pair; same CASHOUT/ALARM code (`mpaper.manage_position`). A read failure is counted at
  most once per 45 s (2 in a row -> close with 5% haircut).
- **Shadow book:** every coin that passes VAULT and fires the live trigger is also "bought" on paper with no cash ($5 notional,
  same costs and exits) -> labeled trades for learning (`learn_trades` table, `state/shadows.json`). Coins that fail exactly one
  soft VAULT threshold (liquidity, holders, age, market cap, top-10) are tracked as `near_miss` research only.
- **Learning (`learn.py`, `learned.json`):** post-mortem after every closed trade (deployer blocked forever on rug-type exits or
  2 losses; losing coin blocked 72 h; candidate rule from the feature that separated the loss); rules switch on only after a
  time-split check on all labeled trades; rule mining every 20 min (>= 80 rows); logistic-regression model used as a gate only
  if it beats "take every trade" out-of-sample. Rules only tighten entries; VAULT is never loosened automatically.
- **Live tracker:** compact JSON every 3 s, published (retained) to MQTT topic `mcl-efbf3b7d9825/v1/live` on the public brokers
  `broker.hivemq.com:8884` and `broker.emqx.io:8084` (WSS). The page (`web/live.js`, vendored `mqtt.min.js`) overlays it on the
  10-minute `summary.json`. Anyone who knows the topic can read it (practice money only) or publish junk to it (worst case: the
  page shows wrong numbers until the next real message).
- **Dataset additions:** `ticks` (per coin every 20 s hot / 60 s cold), `stream_events` (launches + migrations), `learn_trades`.
- **Optional personal GMGN key:** repo secret `GMGN_API_KEY` -> own bucket, 0.8 s spacing, 15 deep checks/min; falls back to the demo key on 401/403.
- **Fallback:** if `fast.py` exits 5 times in 30 min the runner switches to the legacy cycle/monitor for that run. `FAST_ENGINE=0` forces legacy.

## Bigger, more, quicker (Nov 30, 2026, ~1:20 AM CT, Kevin)
Sizing $8 at score 0.40 rising linearly to $15 at score >= 0.80 (skip if free cash < $8); up to 12 open, still capped by
free cash; re-buy cooldown 6h -> 2h (losing coins stay blocked 72h by learn.py); GMGN spacing 2.4 s -> 1.5 s,
deep checks 5 -> 10 per minute, retry a triggered coin after 60 s instead of 180 s. Shadow trades use $8 notional.
VAULT, stop-loss, take-profit tiers and ALARM exits unchanged.


## Tracked wallets (StalkChain-style, Kevin Nov 30) — `wallets.py`

Idea from the video Kevin sent ("Is Using Grok Bot for Memecoins Basically Cheating?", Handsome Finance): watch good traders'
wallets; several of them buying the same coin is a strong signal, and good wallets selling out of a coin you hold is a warning.
StalkChain itself is a paid MCP (plans from $29/month, $5 trial credit), so this is rebuilt on free data:

* **Feed**: GMGN smart-money + KOL trades (public demo key, already polled every minute). Stored in `sm_trades` with price,
  the wallet's own cost basis on closing sells, symbol and maker name (new columns).
* **Wallet record**: GMGN `/v1/user/wallet_stats` (read-only, someone else's public wallet, weight 3) for ~1 wallet a minute
  (2 with a personal key), refreshed daily; scored with the gmgn-wallet-score "track record" formula (stop-loss discipline 34%,
  profit share 28%, ROI 16%, win rate 10%, sample size 12%). Gives the funding wallet too (same funder = same person).
* **Follow tests**: for every buy by a non-bot wallet, the first price WE could get (after our feed latency) is recorded and the bot
  checks with our own exits whether it hit +25% before -25% within 2 h. History is back-filled from stored ticks on first start.
* **Score** (0-100) = GMGN record (×0.45 for token-launcher wallets) blended with the follow-test hit rate (weight grows to 60% by 10 tests).
  `tracked` >= 60 with evidence · `demoted` under 35% after 8 follow tests · `excluded` sandwich/arbitrage/wash tags or >3,000 trades/7d.
* **Signals**: `tw_buyers` = tracked wallets (distinct funders) that bought in the last 15 min. >= 2 -> SHADOW score 0.35
  (vs 0.25 for the plain 3-wallet cluster). A cluster on a VAULT-safe coin without the HOUND trigger opens a research
  shadow trade (`wallet_cluster`) so the learning loop measures whether the cluster alone would work; it never buys on its own.
* **ALARM** `tracked_wallets_selling`: >= 2 tracked wallets closed out of a coin we hold within 15 min -> exit (positions + shadows).
* VAULT, HOUND, stops, tiers unchanged. Learned rules see `tw_buyers`, `tw_score_sum`, `tw_shared_funder` and can only tighten.
* State: tables `wallets`, `wallet_follows`, `wallet_meta` in collector.db (backed up every 30 min); `wallets.json` for the dashboard
  ("Tracked wallets" panel) and the live feed.
* Skipped (needs paid data or heavy RPC): token transfers between a trader's side wallets / OTC tracking, FOMO-app profiles, X posts.

### Second video (Orangie, "Memecoins + Grok AI", Kevin Nov 30)
Attention/narrative trading with a research bot. Applied on free data: **bot-flow filter** — no HOUND trigger when the last hour
had >= 300 trades averaging under $12 each ("$10 a trade = volume bots, not real buyers"); `avg_trade_usd` is also a learning
feature. Already covered: copycat/vamp ticker check (VAULT), mcap/liquidity ratio (learning feature), price moves (live tracker,
stops/tiers), smart-money/KOL buys and whale sells (tracked wallets). Not applied (not free / not testable on paper): news,
TikTok views, X buzz, Telegram/Discord group-chat digests, FOMO-app holder counts, holding 24 h through -50% swings.

## Bot 3 — Predictor (Kevin, Nov 30, ~2:30 PM CT) — `bot/predictor/`

A third bot on the same app that **does not trade**. It studies market patterns and writes a
timestamped, falsifiable prediction *before* the outcome, then scores itself when the horizon
passes. Paper only; same free price feeds bot1 already stores (`ticks` in collector.db, plus
live.json / watchlist). No extra paid APIs, no LLM, no GMGN swap/buy/portfolio calls, and it is
**not wired into bot1 (or bot2) buys**. High-confidence calls are published to
`botstate/bot3/signals.json` for later use once it has proven itself.

* **Horizons:** 5m, 15m, 1h, 6h. Each call is direction (up/down), P(up), P(hit +25% before −25%),
  expected max gain, and P(rug).
* **Features:** recent price/volume/trade-count path, buy/sell counts, liquidity change, mcap/liq,
  holder concentration and bonding-curve progress when a snapshot exists, time of day (Chicago),
  and named pattern flags.
* **Pattern library:** rug shape, parabolic spike, pump-and-dump, second wave, early lift, slow
  grind, slow bleed, consolidation, choppy, dead flat. Each pattern keeps observed outcome rates
  (historical walk-forward vs live scores) with sample sizes.
* **Learning:** walk-forward plus a purged holdout. A new model is promoted only if it beats both
  the current model and a “always predict the base rate” baseline on Brier score, out of sample.
  In-sample scores are never shown as official numbers. Direction accuracy is also compared to
  the majority-class baseline (usually “always down” — most of these coins fall). A model can
  lose on accuracy and still win on Brier if its probabilities are better.
* **Runtime:** `predictor/run.py`, started by `runner.py` and also spawned (fail-safe, lock-guarded)
  from `fast.py` so a mid-run code pull can start it without waiting for the next 5h45m job.
  State lives in `bot/bot3/` and is published as `botstate/bot3/` (JSON every 10 min on gh-pages;
  the predictions database is in the 30-min `bot-data` backup). Live overlay on MQTT topic
  `mcl-efbf3b7d9825/v1/bot3` (same free HiveMQ/EMQX brokers).
* **Dashboard:** bot selector (Bot 1 = $50 trader, Bot 2 = $10k narrative, Bot 3 = Predictor).
  Bot 3 tab shows accuracy vs baseline, calibration, predictions vs outcomes, the pattern library,
  and high-confidence signals. Phone-friendly.
* **First historical numbers** (walk-forward out-of-sample on ~16h of stored ticks, stride 3 min;
  “thinned” = one window per coin per horizon-length — the more conservative n). Model promoted
  for 5m / 15m / 1h; 6h did **not** beat the baseline, so live 6h calls use pattern / base rates
  until a later model does:

  | horizon | windows n | thinned n | Brier (model / baseline) | direction acc / majority | when it says “up”, precision vs base rate of ups |
  |---|---:|---:|---|---|---|
  | 5m | 134,207 | 68,152 | **0.129 / 0.153** (beats) | 80.7% / 81.2% | 46% vs 19% |
  | 15m | 119,810 | 25,616 | **0.156 / 0.179** (beats) | 75.9% / 76.7% | 45% vs 23% |
  | 1h | 73,697 | 5,836 | **0.194 / 0.207** (beats) | 70.0% / 70.7% | 44% vs 29% |
  | 6h | 18,116 | 697 | 0.217 / 0.183 (does not beat) | 64.5% / 75.9% | 27% vs 24% |

  High-confidence 5m “up” calls (certainty ≥ 60%) were rare (271 windows) but correct 68% of the
  time vs a 19% base rate. Most high-confidence calls are “down.” Live accuracy will start empty
  and become meaningful after a few hours for 5m/15m (hundreds of scored calls), about a day for
  1h, and a couple of days for 6h.
