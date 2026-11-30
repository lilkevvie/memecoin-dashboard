# Bot 2 · $10k narrative scalper (PAPER ONLY)

A second, fully separate practice book that runs **inside the same fast engine process** as Bot 1 (`bot/fast.py`
starts it; a crash in any Bot 2 loop is caught and restarted, never stopping Bot 1). It shares Bot 1's free feeds
(PumpPortal stream, DexScreener/Jupiter prices already fetched) and adds its own free research. No wallet, no keys,
no orders, no paid services, no LLM. GMGN data is only what Bot 1's read-only rank feeds already hold.

| | |
|---|---|
| Budget | $10,000 virtual (`state/state.json`), never touches Bot 1's cash |
| Size per trade | min(0.5% of pool liquidity, 1.5% of equity, free cash − $200) → **~$150** (pools must be ≥ $30k, so price impact stays ≤ ~1% per side) |
| Throughput | up to 10 entries/min, ≤ 120 open (cash binds first, ~60), 5-min re-entry cooldown per coin |
| Costs | identical to Bot 1 (`mpaper.costs`): GMGN 1% + pump 1% + priority fee per side, 1% slippage (+2% on stops) + 2 × size / liquidity impact, filled at the observed pool price |
| Safety (free data, unknown = fail) | Jupiter audit (or GMGN rank-feed audit fields when Jupiter has none): mint + freeze authority revoked, not flagged suspicious, top holders ≤ 30%, dev ≤ 5%; pool ≥ $30k, mcap ≤ $30M, mcap/pool ≤ 30, ≥ 200 holders, pool ≥ 20 min old, no volume-bot flow, liquidity not falling > 10% in 5 min; GMGN honeypot / rug ratio / wash flags when present; deployers blocked after rug-type exits (Bot 1's list too) |
| Trigger | buys ≥ 0.9 × sells (5m), 5-min volume ≥ 0.5× the hourly pace, price −2% to +30% in 5m and not > 15% in the last minute |
| Exits | stop −10%, sell half at +12%, rest on a 7% trail / back to entry / +30%; out if not +3% after 12 min; max 40 min; liquidity −30% or −25% tick = alarm exit |

## Research sources (tested from a GitHub runner, Nov 30 2026)
| Source | Works | Used for |
|---|---|---|
| Jupiter tokens v2 lists + search (`lite-api.jup.ag/tokens/v2`) | yes | universe, socials, holders, audit, organic score, 5m/1h flows (≤ 3 calls/min: the free limit is shared with Bot 1) |
| pump.fun metadata via the IPFS `uri` in the PumpPortal create event | yes (`pump.mypinata.cloud`, fallbacks) | description = storyline, X/Telegram/website |
| DexScreener token profiles + pair `info.socials` | yes | descriptions, links |
| fxtwitter public API | yes (best effort, ≤ 12 calls/min, cached 6 h) | coin X account followers / age / posts, linked post likes / reposts / views |
| GMGN rank-feed social fields (read-only, already fetched by Bot 1) | yes | X handle renames / reuse, community takeover, paid DexScreener ad |
| pump.fun frontend API (replies) | no (404/403) | – |
| X search (syndication 429, nitter/xcancel dead or blocked) | **no free route** | → side channel below |

## X search side channel (Kevin's own X access, ~1000 reads/day, 25 results per search)
**Queue (written by the bot every 5 min, published every 10 min):**
`https://lilkevvie.github.io/memecoin-dashboard/botstate/bot2/x_queue.json`
```json
{"version": 1, "generated_at": "2026-11-30T21:00:00+00:00", "bot": "bot2",
 "items": [{"ca": "<mint>", "symbol": "DOG", "name": "Some Dog", "twitter": "https://x.com/somedog", "handle": "somedog",
            "category": "animal", "priority": 3.1, "held": true, "liquidity_usd": 84000,
            "queries": ["<mint>", "$DOG"], "last_signal_at": null}]}
```
Items are sorted by priority (coins the bot holds first, then the best candidates; coins checked < 25 min ago drop down).

**Signals (written by Kevin's routine):** either push `x_signals.json` to the root of branch **`bot2-signals`**
(read via raw.githubusercontent.com, no commits on main) or commit `bot/bot2/x_signals.json` on main.
```json
{"updated_at": "2026-11-30T21:05:00Z", "source": "kevin-x-search",
 "signals": {
   "<mint>": {"symbol": "DOG", "query": "<mint>", "checked_at": "2026-11-30T21:04:10Z", "results": 25,
              "posts": [{"id": "1862…", "created_at": "2026-11-30T20:58:00Z", "author": "someone", "author_followers": 5300,
                         "likes": 12, "reposts": 3, "replies": 4, "views": 2100, "text": "first 200 chars (optional)"}]}}}
```
Only `checked_at`, `results` and per-post `created_at` / `author` / `author_followers` / `likes` / `reposts` / `replies`
are needed; everything else is optional. Keep the newest ~200 coins; the bot reads it every 5 minutes.
From it the bot computes: mentions in the last hour, mentions per hour (velocity), engagement, distinct authors,
biggest account mentioning it, and signal age. **Refresh:** every 30 min, top 20 queue items, one search each
(CA query; add the `$TICKER` query only for held coins if reads allow) → ~960 reads/day.

## Learning (`learn2.py`, table `b2_learn` in `data/collector.db`)
Same approach as Bot 1's `learn.py`: every closed trade **and** every shadow (a safe coin it did not take: no
trigger, gated, or no room) is a labeled row with ~67 features (market + social/narrative + one-hot narrative
category). Post-mortem after each real trade (2 h token block after a stop or alarm exit, deployer block on rug-type exits, one
candidate rule per loss); rules go live only if blocked rows did worse in both the older 60% and newer 40%;
rule mining on all rows; a logistic model (log-scaled features) is used as an entry gate only if it beats taking
every trade out of sample. The dashboard shows per-narrative win rates and how much weight the model puts on
social vs market features.

## Files
`state/` (gitignored; published to `botstate/bot2/state/` and restored on each run): `state.json`, `trades.csv`,
`fills.csv`, `equity.csv`, `shadows.json`, `learned.json`, `summary.json`, `status.json`, `live.json`,
`x_queue.json`, `social_cache.json`. Live feed: MQTT topic `mcl-efbf3b7d9825/v1/bot2/live`.
