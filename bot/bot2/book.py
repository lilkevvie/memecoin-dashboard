"""BOT 2 -- "$10k narrative scalper": a second, fully separate PAPER book inside the fast engine process (bot/fast.py).

Paper only: no wallet, no keys, no orders, no paid services, no LLM. Shares bot1's free feeds (PumpPortal stream,
DexScreener/Jupiter data already in the engine) and adds its own free sources (Jupiter tokens v2 lists, pump.fun IPFS
metadata, DexScreener profiles, fxtwitter profile/tweet stats, Kevin's X search side channel). Own state, trades,
learning and live MQTT topic; it never reads or writes bot1's cash, positions or files.

Cost model = bot1's (mpaper.costs): GMGN 1% + pump 1% + priority fee per side, 1% base slippage (+2% on stops) +
price impact 2 x size / pool liquidity, filled at the observed pool price. Trade size is capped to 0.5% of the pool so
the impact term stays honest (~1% per side).
"""
import asyncio, collections, csv, json, math, os, random, sys, threading, time, traceback, urllib.error
HERE = os.path.dirname(os.path.abspath(__file__)); BOT = os.path.dirname(HERE)
sys.path.insert(0, HERE); sys.path.insert(0, BOT)
import mpaper as M
import narrative as N
import research as R
import learn2 as L2

STATE_DIR = os.path.join(HERE, "state")
STATE_FILE = os.path.join(STATE_DIR, "state.json"); TRADES_CSV = os.path.join(STATE_DIR, "trades.csv")
FILLS_CSV = os.path.join(STATE_DIR, "fills.csv"); EQUITY_CSV = os.path.join(STATE_DIR, "equity.csv")
SHADOWS_FILE = os.path.join(STATE_DIR, "shadows.json"); SUMMARY = os.path.join(STATE_DIR, "summary.json")
STATUS = os.path.join(STATE_DIR, "status.json"); LIVE_FILE = os.path.join(STATE_DIR, "live.json")
XQUEUE = os.path.join(STATE_DIR, "x_queue.json"); XSIGNALS_LOCAL = os.path.join(HERE, "x_signals.json")
SOCIAL_CACHE = os.path.join(STATE_DIR, "social_cache.json")
# never queued for X search (not memecoins): SOL/stables/majors/bridged assets
MAJOR_MINTS = {M.SOL_MINT, "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v", "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB",
               "JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN", "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263", "EKpQGSJtjMFqKZ9KQanSqYXRcF8fBopzLHYxdM65zcjm"}
MAJOR_SYMBOLS = {"SOL", "WSOL", "USDC", "USDT", "USDS", "PYUSD", "USDG", "USD1", "EURC", "HYPE", "BTC", "WBTC", "CBBTC", "ETH", "WETH", "JUP", "JTO",
                 "PYTH", "RAY", "ORCA", "JLP", "MSOL", "JITOSOL", "BSOL", "JUPSOL", "INF", "BNSOL", "XRP", "BNB", "SUI", "LINK", "W", "RENDER", "HNT",
                 "BONK", "WIF", "TRUMP", "PENGU", "POPCAT", "FARTCOIN", "SPX", "MEW", "MELANIA", "PUMP", "ZEC", "AAVE", "ONDO", "TNSR", "DRIFT", "KMNO"}

CFG = {
    "start_bankroll": 10000.0, "entries_until": None,
    # sizing: small % of the pool so slippage/impact stay realistic; small % of equity so ~60-120 trades fit the cash
    "size_pct_liq": 0.005, "size_pct_equity": 0.015, "size_min": 25.0, "cash_reserve": 200.0, "max_open": 120,
    "max_entries_per_min": 10, "cooldown_min": 120,   # 120 min: no re-entering the same chop (backtest 2026-11-30)
    # safety (free data; unknown = fail)
    "min_liq": 30000, "max_mcap": 30_000_000, "min_holders": 200, "min_pair_age_min": 20, "max_top_holders_pct": 30.0,
    "max_dev_bal_pct": 5.0, "max_mcap_liq": 30.0, "botflow_max_avg_usd": 12, "botflow_min_txns_h1": 300, "max_liq_drop_5m": -10.0,
    # entry trigger. 2026-11-30 backtest (bot/tools/backtest_bot2.py, 589k DexScreener ticks, same cost model): the old loose
    # trigger (chg5m>=-2%, buys>=0.9x sells) averaged -6.6% per trade after ~7.5% round-trip costs in both halves (time_flat
    # exits = pure fee losers). Only strong continuation (+8% in 5m with buys >= 1.5x sells) covered costs in both halves.
    "min_vol_ratio": 0.5, "min_chg_m5": 8.0, "max_chg_m5": 30.0, "max_rise_1m": 0.15, "min_buy_sell": 1.5,
    # exits (scalper)
    # exits: no time_flat (it locked in the fees on 88% of trades); room to run: -20% stop, half off at +20%, trail 7%, 2h max hold
    "stop": -0.20, "tp1": 0.20, "tp1_frac": 0.5, "tp2": 0.30, "trail": 0.07, "flat_min": None, "flat_gain": 0.03, "max_hold_min": 120,
    "liq_pull": -0.30, "stale_price_s": 300,
    # research + learning
    "jup_lists_every_s": 60, "profiles_every_s": 300, "dex_rps": 1.5, "dex_due_pos_s": 4, "dex_due_shadow_s": 10, "dex_due_cand_s": 15,
    "gt_info_per_min": 6, "max_universe": 900, "max_shadows": 150, "shadow_sample": 0.25, "retrain_every_s": 900, "xqueue_size": 40,
    "mqtt_suffix": "/bot2/live", "publish_every_s": 3.0,
}
FIELDS_FILL = ["ts", "trade_id", "address", "symbol", "side", "reason", "price", "tokens", "notional_usd", "fees_usd", "slippage_usd", "cash_after"]
FIELDS_TRADE = ["trade_id", "address", "symbol", "category", "opened_at", "closed_at", "entry_price", "cost_usd", "proceeds_usd", "pnl_usd",
                "pnl_pct", "fees_usd", "exit_reasons", "hold_minutes", "size_pct_liq", "score", "p_win"]

def now(): return time.time()
num = M.num
def iso(ts=None): return M.iso(ts)
def log(m): M.log(f"[bot2] {m}")

def append_csv(path, header, row, cap=None):
    new = not os.path.exists(path)
    with open(path, "a", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=header)
        if new: w.writeheader()
        w.writerow({k: row.get(k) for k in header})

def trim_csv(path, keep):
    try:
        with open(path) as fh: lines = fh.readlines()
        if len(lines) > keep * 1.25:
            M.atomic_write(path, "".join([lines[0]] + lines[-keep:]))
    except FileNotFoundError: pass

class Bot2:
    def __init__(self, eng, stop_fn):
        self.eng = eng; self.stop_fn = stop_fn; self.pending = []; os.makedirs(STATE_DIR, exist_ok=True)
        self.st = self.load_state(); self.U = {}; self.shadows = {}
        if os.path.exists(SHADOWS_FILE):
            try: self.shadows = json.load(open(SHADOWS_FILE)).get("open", {})
            except Exception: pass
        self.learn = L2.load(); self.winners = []; self.copy = N.Copycats(); self.fx = R.FxTwitter()
        self.meta_q = collections.OrderedDict(); self.meta = {}; self.creates = collections.OrderedDict()
        self.cache = {}
        if os.path.exists(SOCIAL_CACHE):
            try:
                d = json.load(open(SOCIAL_CACHE)); self.meta = d.get("meta", {}); self.creates = collections.OrderedDict(d.get("creates", {}))
                for m, v in self.creates.items(): self.copy.add(m, v.get("name"), v.get("symbol"), v.get("ts"))
            except Exception: pass
        self.signals = {}; self.signals_meta = {"source": None, "updated_at": None, "coins": 0, "loaded_at": None, "error": None}
        self.src_ok = collections.Counter(); self.src_err = collections.Counter(); self.src_last_err = {}
        self.entry_ts = collections.deque(maxlen=5000); self.recent = collections.deque(maxlen=80); self.jup_pause = 0; self.gt_pause = 0; self.gt_calls = []; self.xq_skipped = collections.Counter(); self.counts = collections.Counter(); self.why_skip = collections.Counter()
        self.dex_req = collections.deque(maxlen=400); self.started = now(); self.db = None; self.pub_seq = 0
        self.lock = threading.Lock(); self.last_eq_row = 0; self.recent_trades = collections.deque(maxlen=150)
        try:
            with open(TRADES_CSV) as fh:
                for r in collections.deque(csv.DictReader(fh), maxlen=150): self.recent_trades.appendleft(r)
        except Exception: pass
        try:   # entries/hour survives engine restarts: seed from the last hour of buy fills
            with open(FILLS_CSV) as fh:
                for r in collections.deque(csv.DictReader(fh), maxlen=3000):
                    if r.get("side") == "buy":
                        t = M.datetime.fromisoformat(r["ts"]).timestamp()
                        if now() - t < 3600: self.entry_ts.append(t)
        except Exception: pass
        for a, p in self.st["positions"].items(): self.u(a, p.get("symbol"), "position")
        for a, s in self.shadows.items(): self.u(a, s.get("symbol"), "shadow")
        log(f"book loaded: cash ${self.st['cash']:.2f}, {len(self.st['positions'])} open, {len(self.shadows)} shadows, {self.st['closed_trades']} closed")

    # ---------------- state
    def load_state(self):
        if os.path.exists(STATE_FILE):
            with open(STATE_FILE) as fh: st = json.load(fh)
        else:
            st = {"start_bankroll": CFG["start_bankroll"], "cash": CFG["start_bankroll"], "positions": {}, "next_trade_id": 1, "closed_trades": 0,
                  "wins": 0, "realized_pnl": 0.0, "fees_paid_total": 0.0, "cooldown": {}, "created_at": iso(), "volume_usd": 0.0}
        return st

    def save(self):
        self.st["saved_at"] = iso()
        M.atomic_write(STATE_FILE, json.dumps(self.st, default=str))
        M.atomic_write(SHADOWS_FILE, json.dumps({"open": self.shadows}, default=str))

    def save_cache(self):
        meta = dict(list(self.meta.items())[-6000:]); cr = dict(list(self.creates.items())[-20000:])
        M.atomic_write(SOCIAL_CACHE, json.dumps({"meta": meta, "creates": cr}, separators=(",", ":")))

    # ---------------- registry
    def u(self, a, sym=None, src="jup"):
        e = self.U.get(a)
        if e is None:
            e = self.U[a] = {"a": a, "sym": sym, "src": src, "first": now(), "seen": now(), "jup": None, "jup_ts": 0, "dex": None,
                             "hist": collections.deque(maxlen=120), "due": 0, "meta_tried": False, "fx_ts": 0, "xprof": None, "xtweet": None,
                             "last_eval": 0, "story": None}
        e["seen"] = now()
        if sym and not e["sym"]: e["sym"] = sym
        return e

    def on_ws(self, m):
        """PumpPortal stream events (shared websocket with bot1). create -> name/symbol/IPFS uri for narrative research."""
        k = m.get("txType"); mint = m.get("mint")
        if not mint: return
        if k == "create":
            self.creates[mint] = {"name": (m.get("name") or "")[:60], "symbol": (m.get("symbol") or "")[:20], "uri": m.get("uri"),
                                  "creator": m.get("traderPublicKey"), "ts": int(now())}
            while len(self.creates) > 25000: self.creates.popitem(last=False)
            self.copy.add(mint, m.get("name"), m.get("symbol"), now())
        elif k == "migrate":
            e = self.u(mint, None, "migration"); e["migrated_at"] = now()

    def held(self, a): return a in self.st["positions"] or a in self.shadows

    def prune(self):
        if len(self.U) <= CFG["max_universe"]: return
        cold = sorted((a for a in self.U if not self.held(a)), key=lambda a: self.U[a]["seen"])
        for a in cold[:len(self.U) - CFG["max_universe"]]: self.U.pop(a, None)

    # ---------------- feeds
    async def universe_loop(self):
        last_prof = 0; k = 0
        fast_l = [p for p in R.JUP_LISTS if p.endswith("/5m")]; slow_l = [p for p in R.JUP_LISTS if p not in fast_l]
        while not self.eng_stop():
            t0 = now(); k += 1
            # Jupiter lite is shared with bot1's price loop (~25-30 calls/min): bot2 stays at <=3 calls/min and backs off 2 min on any 429
            allp = fast_l + slow_l; paths = [allp[(2 * k) % len(allp)], allp[(2 * k + 1) % len(allp)]]
            for path in paths:
                if now() < self.jup_pause: break
                try:
                    rows = await asyncio.to_thread(R.jup_list, path); self.src_ok["jupiter_lists"] += 1
                    for x in rows:
                        a = x.get("id")
                        if not a or a == M.SOL_MINT or (x.get("liquidity") or 0) < CFG["min_liq"] * 0.5: continue
                        e = self.u(a, x.get("symbol"), "jup:" + path); e["jup"] = x; e["jup_ts"] = now()
                except Exception as ex:
                    self.err("jupiter_lists", ex)
                    if "429" in str(ex): self.jup_pause = now() + 120
                await asyncio.sleep(2)
            # GeckoTerminal trending pools pages 1-3 (free, rotating 1 call/min)
            try:
                g = await asyncio.to_thread(R.get_json, f"https://api.geckoterminal.com/api/v2/networks/solana/trending_pools?page={1 + k % 3}")
                for p in g.get("data", []):
                    bid = (((p.get("relationships") or {}).get("base_token") or {}).get("data") or {}).get("id", "")
                    if bid.startswith("solana_"): self.u(bid[7:], None, "gecko_trending")
                self.src_ok["geckoterminal_trending"] += 1
            except Exception as ex: self.err("geckoterminal_trending", ex)
            # bot1's tracked coins (rank feeds, migrations, boosts, trending) are candidates too
            for a, te in list(self.eng.T.items()):
                d = te.get("dex")
                if d and (d.get("liq_usd") or 0) >= CFG["min_liq"] and now() - d["ts"] < 60: self.u(a, te.get("sym"), "bot1:" + str(te.get("src")))
            if t0 - last_prof >= CFG["profiles_every_s"]:
                last_prof = t0
                try:
                    for p in await asyncio.to_thread(R.dex_profiles):
                        a = p.get("tokenAddress"); self.src_ok["dexscreener_profiles"] += 1
                        if a:
                            m = self.meta.setdefault(a, {}); m.setdefault("description", (p.get("description") or "")[:400])
                            for l in p.get("links") or []:
                                t = (l.get("type") or l.get("label") or "").lower()
                                if t in ("twitter", "telegram"): m.setdefault(t, l.get("url"))
                                elif "web" in t: m.setdefault("website", l.get("url"))
                except Exception as ex: self.err("dexscreener_profiles", ex)
            # candidates missing Jupiter audit data -> batch search (20 per call)
            need = sorted((a for a, e in self.U.items() if now() - e["jup_ts"] > 900), key=lambda a: self.U[a]["jup_ts"])[:20]
            for i in range(0, len(need), 20):
                if now() < self.jup_pause: break
                try:
                    for x in await asyncio.to_thread(R.jup_search, need[i:i + 20]):
                        e = self.U.get(x.get("id"))
                        if e: e["jup"] = x; e["jup_ts"] = now()
                    self.src_ok["jupiter_search"] += 1
                except Exception as ex:
                    self.err("jupiter_search", ex)
                    if "429" in str(ex): self.jup_pause = now() + 120
            self.prune()
            await asyncio.sleep(max(5, CFG["jup_lists_every_s"] - (now() - t0)))

    def err(self, src, ex):
        self.src_err[src] += 1; self.src_last_err[src] = f"{type(ex).__name__}: {str(ex)[:80]}"

    async def price_loop(self):
        period = 1 / CFG["dex_rps"]
        while not self.eng_stop():
            t0 = now(); due = []
            for a, e in self.U.items():
                te = self.eng.T.get(a)
                pin = (self.st["positions"].get(a) or self.shadows.get(a) or {}).get("pair")
                if te and te.get("dex") and now() - te["dex"]["ts"] < 8 and te["dex"].get("price") and (not pin or te["dex"].get("pair") == pin):
                    if not e["dex"] or te["dex"]["ts"] > e["dex"]["ts"]: self.take_dex(e, te["dex"])   # bot1 just priced the same pool: reuse, free
                    continue
                if e["due"] <= t0:
                    pri = 0 if a in self.st["positions"] else 1 if a in self.shadows else 2
                    if pri == 2 and (e["jup"] or {}).get("liquidity", CFG["min_liq"]) < CFG["min_liq"] * 0.8: continue
                    due.append((pri, e["due"], a))
            due.sort(); batch = [a for _, _, a in due[:30]]
            for a in batch:
                pri = 0 if a in self.st["positions"] else 1 if a in self.shadows else 2
                self.U[a]["due"] = t0 + (CFG["dex_due_pos_s"], CFG["dex_due_shadow_s"], CFG["dex_due_cand_s"])[pri]
            if batch:
                try:
                    pairs = await asyncio.to_thread(R.get_json, f"https://api.dexscreener.com/tokens/v1/solana/{','.join(batch)}")
                    self.dex_req.append(now()); self.src_ok["dexscreener_prices"] += 1; self.parse(pairs)
                except urllib.error.HTTPError as ex:
                    self.err("dexscreener_prices", ex)
                    if ex.code == 429: await asyncio.sleep(20)
                except Exception as ex: self.err("dexscreener_prices", ex)
            await asyncio.sleep(max(0.2, period - (now() - t0)))

    def parse(self, pairs):
        by = collections.defaultdict(list)
        for p in pairs or []:
            b = (p.get("baseToken") or {}).get("address")
            if b: by[b].append(p)
        t = now()
        for a, ps in by.items():
            e = self.U.get(a)
            if not e: continue
            pin = (self.st["positions"].get(a) or self.shadows.get(a) or {}).get("pair")
            p = next((x for x in ps if x.get("pairAddress") == pin), None) if pin else None
            p = p or max(ps, key=lambda x: num((x.get("liquidity") or {}).get("usd")) or 0)
            liq = p.get("liquidity") or {}; tx = (p.get("txns") or {}).get("m5") or {}; vol = p.get("volume") or {}; ch = p.get("priceChange") or {}
            tx1 = (p.get("txns") or {}).get("h1") or {}; n1 = (tx1.get("buys") or 0) + (tx1.get("sells") or 0)
            v5, v1 = num(vol.get("m5")), num(vol.get("h1")); b, s = tx.get("buys"), tx.get("sells")
            d = {"ts": t, "pair": p.get("pairAddress"), "price": num(p.get("priceUsd")), "liq_usd": num(liq.get("usd")),
                 "mcap": num(p.get("marketCap")) or num(p.get("fdv")), "vol_m5": v5, "vol_h1": v1,
                 "vol_ratio": (v5 / (v1 / 12)) if (v5 is not None and v1) else None, "buys_m5": b, "sells_m5": s, "txns_h1": n1 or None,
                 "avg_trade_h1": (v1 / n1) if (n1 and v1 is not None) else None, "bs_ratio": (b / max(s, 1)) if b is not None and s is not None else None,
                 "chg_m5": num(ch.get("m5")), "chg_h1": num(ch.get("h1")), "chg_h6": num(ch.get("h6")),
                 "age_min": (t - p["pairCreatedAt"] / 1000) / 60 if p.get("pairCreatedAt") else None, "symbol": (p.get("baseToken") or {}).get("symbol"),
                 "name": (p.get("baseToken") or {}).get("name"), "info": p.get("info")}
            self.take_dex(e, d)

    def take_dex(self, e, d):
        e["dex"] = d; e["sym"] = e["sym"] or d.get("symbol")
        if not e.get("name") and d.get("name"): e["name"] = d["name"]
        if d.get("price"): e["hist"].append((d["ts"], d["price"], d.get("liq_usd")))
        inf = d.get("info")
        if inf and e["a"] not in self.meta:
            m = {}
            for s_ in inf.get("socials") or []:
                if s_.get("type") in ("twitter", "telegram"): m[s_["type"]] = s_.get("url")
            if inf.get("websites"): m["website"] = inf["websites"][0].get("url")
            if m: self.meta[e["a"]] = {**m, "_src": "dexscreener"}

    def eng_stop(self): return self.stop_fn()

    # ---------------- research (narrative/community)
    async def research_loop(self):
        while not self.eng_stop():
            t0 = now(); done = 0
            # 1) pump.fun metadata (description = the storyline) for candidates we know the IPFS uri of
            want = [a for a, e in self.U.items() if a in self.creates and not self.meta.get(a, {}).get("_ipfs") and not e["meta_tried"]][:12]
            for a in want:
                self.U[a]["meta_tried"] = True
                try:
                    md = await asyncio.to_thread(R.pump_meta, self.creates[a].get("uri"))
                    if md: self.meta[a] = {**self.meta.get(a, {}), **{k: v for k, v in md.items() if v}, "_ipfs": 1}; self.src_ok["pumpfun_ipfs_metadata"] += 1
                except Exception as ex: self.err("pumpfun_ipfs_metadata", ex)
                done += 1
            # 1b) GeckoTerminal token info (free, no key): description + X handle for coins we have no storyline for
            if now() >= self.gt_pause:
                self.gt_calls = [x for x in self.gt_calls if now() - x < 60]
                want = sorted(((e.get("safe") is True, e.get("prior") or 0, a) for a, e in self.U.items()
                               if not self.meta.get(a, {}).get("description") and not e.get("gt_tried") and e.get("dex")), reverse=True)
                for _, _, a in want[:max(0, min(2, CFG["gt_info_per_min"] - len(self.gt_calls)))]:
                    self.U[a]["gt_tried"] = True; self.gt_calls.append(now())
                    try:
                        md = await asyncio.to_thread(R.gt_info, a)
                        if md:
                            m = self.meta.setdefault(a, {})
                            for k, v in md.items():
                                if v and not m.get(k): m[k] = v
                            self.src_ok["geckoterminal_token_info"] += 1
                    except urllib.error.HTTPError as ex:
                        if ex.code == 429: self.gt_pause = now() + 120
                        if ex.code != 404: self.err("geckoterminal_token_info", ex)
                    except Exception as ex: self.err("geckoterminal_token_info", ex)
            # 2) fxtwitter: coin X account (followers, age) and linked post (likes/views) for the best candidates/positions
            ranked = sorted(((self.st["positions"].get(a) is not None, (e.get("prior") or 0), a) for a, e in self.U.items()
                             if e.get("story") and e["story"].get("twitter") and now() - e["fx_ts"] > 6 * 3600), reverse=True)[:4]
            for _, _, a in ranked:
                e = self.U[a]; st_ = e["story"]; e["fx_ts"] = now()
                try:
                    if st_.get("tweet_id"):
                        r = await asyncio.to_thread(self.fx.tweet, st_["tweet_id"])
                        if r == "busy": e["fx_ts"] = 0; break
                        if r is not None: e["xtweet"] = r; self.src_ok["fxtwitter"] += 1
                    elif st_.get("handle"):
                        r = await asyncio.to_thread(self.fx.profile, st_["handle"])
                        if r == "busy": e["fx_ts"] = 0; break
                        if r is not None: e["xprof"] = r; self.src_ok["fxtwitter"] += 1
                        else: self.err("fxtwitter", Exception(self.fx.last_err or "error"))
                except Exception as ex: self.err("fxtwitter", ex)
            await asyncio.sleep(max(1.0, 5 - (now() - t0)))

    async def signals_loop(self):
        while not self.eng_stop():
            try:
                d, src = await asyncio.to_thread(R.load_signals, XSIGNALS_LOCAL)
                self.signals_meta.update({"source": src, "loaded_at": iso(), "error": None})
                if d:
                    sig = d.get("signals") or {}
                    self.signals = {k: v for k, v in sig.items() if isinstance(v, dict)}
                    self.signals_meta.update({"updated_at": d.get("updated_at"), "coins": len(self.signals)}); self.src_ok["x_signals_side_channel"] += 1
            except Exception as ex:
                self.err("x_signals_side_channel", ex); self.signals_meta["error"] = str(ex)[:100]
            try: self.write_xqueue()
            except Exception as ex: log(f"x queue: {ex}")
            await asyncio.sleep(300)

    def is_memecoin(self, a, e):
        """Memecoin CA only: launchpad mint (pump/bonk/bags suffix, seen on the pump.fun create stream, or Jupiter launchpad),
        not a major/stable/bridged asset, under the mcap cap, mint+freeze revoked."""
        if a in MAJOR_MINTS: return False
        st_ = e.get("story") or {}; d = e.get("dex") or {}; j = e.get("jup") or {}
        sym = str(st_.get("symbol") or e.get("sym") or "").upper().lstrip("$")
        if sym in MAJOR_SYMBOLS or e.get("perma_unsafe") or e.get("safe") is False: return False
        if not d.get("mcap") or d["mcap"] > CFG["max_mcap"]: return False
        return a.endswith(("pump", "bonk", "BAGS")) or a in self.creates or bool(j.get("launchpad"))

    def write_xqueue(self):
        items = []; self.xq_skipped = collections.Counter()
        for a, e in self.U.items():
            st_ = e.get("story") or {}; d = e.get("dex") or {}
            if not (e.get("sym") or st_.get("symbol")) or (d.get("liq_usd") or 0) < CFG["min_liq"]: continue
            if not self.is_memecoin(a, e): self.xq_skipped["not_memecoin"] += 1; continue
            if not e.get("story"):
                try: self.gather(a, e)          # coins skipped before evaluation (cooldown/stale) still get a category + handle
                except Exception: pass
            st_ = e.get("story") or {}
            held = a in self.st["positions"]
            pr = (2.0 if held else 0) + (e.get("prior") or 0) + (0.5 if e.get("safe") else 0) + min((d.get("vol_m5") or 0) / 50000, 1)
            sg = self.signals.get(a) or {}
            age_h = None
            if sg.get("checked_at"):
                try: age_h = (now() - M.datetime.fromisoformat(str(sg["checked_at"]).replace("Z", "+00:00")).timestamp()) / 3600
                except Exception: pass
            if age_h is not None and age_h < 0.4: pr -= 1.5      # just checked -> let others go first
            sym = st_.get("symbol") or e.get("sym")
            cashtag = bool(sym and 3 <= len(sym) <= 12 and sym.isascii() and sym.isalnum())
            if not (st_.get("handle") or cashtag): self.xq_skipped["no_handle_or_cashtag"] += 1; continue
            items.append({"ca": a, "symbol": sym, "name": st_.get("name") or e.get("name"), "twitter": st_.get("twitter"), "handle": st_.get("handle"),
                          "category": st_.get("category"), "priority": round(pr, 3), "held": held, "liquidity_usd": round(d.get("liq_usd") or 0),
                          "queries": [a] + ([f"${sym}"] if cashtag else []) + ([f"from:{st_['handle']}"] if st_.get("handle") else []),
                          "last_signal_at": sg.get("checked_at")})
        items.sort(key=lambda x: -x["priority"])
        q = {"version": 1, "generated_at": iso(), "bot": "bot2", "refresh_hint": "search the top 20 every 30 min (~960 reads/day); held coins first",
             "how_to_answer": "write x_signals.json (format in bot/bot2/README.md) to branch bot2-signals or bot/bot2/x_signals.json on main",
             "filter": "memecoin CAs only (pump/bonk/bags launchpad mints), no majors/stables, mint+freeze revoked, mcap <= $30M, needs a handle or $cashtag",
             "skipped": dict(self.xq_skipped), "items": items[:CFG["xqueue_size"]]}
        M.atomic_write(XQUEUE, json.dumps(q, indent=1))

    # ---------------- features
    def gather(self, a, e):
        te = self.eng.T.get(a) or {}; gtok = te.get("tok") or {}
        cr = self.creates.get(a) or {}; meta = dict(self.meta.get(a) or {})
        if cr: meta.setdefault("name", cr.get("name")); meta.setdefault("symbol", cr.get("symbol"))
        meta.setdefault("name", e.get("name")); meta.setdefault("symbol", e.get("sym"))
        jup = e.get("jup") or {}
        cp = self.copy.count(meta.get("name") or jup.get("name"), meta.get("symbol") or jup.get("symbol"), a)
        sf, story = N.social_feats(meta, jup, gtok, e.get("xprof"), e.get("xtweet"), self.signals.get(a), cp)
        e["story"] = story; e["creator"] = cr.get("creator") or jup.get("dev") or gtok.get("creator")
        return sf, story, gtok

    def market_feats(self, e, size):
        d = e.get("dex") or {}; j = e.get("jup") or {}; au = j.get("audit") or {}; s5 = j.get("stats5m") or {}; s1 = j.get("stats1h") or {}
        liq, mc = d.get("liq_usd"), d.get("mcap")
        lo = min((x[1] for x in e["hist"] if now() - x[0] <= 60 and x[1]), default=None)
        bv, ob = num(s1.get("buyVolume")), num(s1.get("buyOrganicVolume"))
        return {"liq_usd": liq, "mcap_usd": mc, "mcap_liq_ratio": (mc / liq) if (mc and liq) else None, "pair_age_min": d.get("age_min"),
                "chg_m5": d.get("chg_m5"), "chg_h1": d.get("chg_h1"), "chg_h6": d.get("chg_h6"), "vol_ratio": d.get("vol_ratio"), "bs_ratio": d.get("bs_ratio"),
                "rise_1m": (d["price"] / lo - 1) if (lo and d.get("price")) else None, "avg_trade_usd": d.get("avg_trade_h1"), "txns_h1": d.get("txns_h1"),
                "holders": num(j.get("holderCount")), "top_holders_pct": num(au.get("topHoldersPercentage")), "dev_bal_pct": num(au.get("devBalancePercentage")),
                "organic_buy_share": (ob / bv) if (bv and ob is not None) else None, "net_buyers_5m": num(s5.get("numNetBuyers")),
                "traders_5m": num(s5.get("numTraders")), "holder_chg_1h": num(s1.get("holderChange")), "liq_chg_5m": num(s5.get("liquidityChange")),
                "hour_utc": float(time.gmtime().tm_hour), "size_pct_liq": (size / liq) if liq else None}

    # ---------------- safety (free data; unknown counts as fail)
    def safety(self, a, e, gtok):
        C = CFG; d = e.get("dex") or {}; j = e.get("jup") or {}; au = j.get("audit") or {}
        fails = []
        def need(ok, why):
            if ok is not True: fails.append(why)
        jup_ok = bool(j) and now() - e["jup_ts"] < 1800
        if jup_ok:          # Jupiter audit (preferred)
            need(au.get("mintAuthorityDisabled") is True, "mint authority not revoked/unknown")
            need(au.get("freezeAuthorityDisabled") is True, "freeze authority not revoked/unknown")
            if au.get("isSus"): fails.append("Jupiter flags it suspicious")
            tp = num(au.get("topHoldersPercentage")); need(tp is not None and tp <= C["max_top_holders_pct"], f"top holders {tp}% > {C['max_top_holders_pct']}%")
            db_ = num(au.get("devBalancePercentage"))
            if db_ is not None and db_ > C["max_dev_bal_pct"]: fails.append(f"dev holds {db_:.1f}%")
            h = num(j.get("holderCount"))
        elif gtok:          # fallback: GMGN rank-feed audit fields bot1 already fetched (read-only, no extra calls)
            rm, rf = gtok.get("renounced_mint"), gtok.get("renounced_freeze_account")
            need(rm is True or num(rm) == 1, "mint authority not revoked/unknown")
            need(rf is True or num(rf) == 1, "freeze authority not revoked/unknown")
            t10 = num(gtok.get("top_10_holder_rate")); need(t10 is not None and t10 * 100 <= C["max_top_holders_pct"], f"top-10 holders {t10}")
            dv_ = num(gtok.get("dev_team_hold_rate"))
            if dv_ is not None and dv_ * 100 > C["max_dev_bal_pct"]: fails.append(f"dev holds {dv_:.1%}")
            h = num(gtok.get("holder_count"))
        else:
            fails.append("no audit data yet (Jupiter or GMGN)"); h = None
        liq = d.get("liq_usd") or 0; need(liq >= C["min_liq"], f"pool ${liq:,.0f} < ${C['min_liq']:,}")
        mc = d.get("mcap"); need(mc is not None and mc <= C["max_mcap"], "market cap too big/unknown")
        if mc and liq and mc / liq > C["max_mcap_liq"]: fails.append("market cap / pool too stretched")
        need(h is not None and h >= C["min_holders"], f"holders {h} < {C['min_holders']}")
        ag = d.get("age_min"); need(ag is not None and ag >= C["min_pair_age_min"], f"pool younger than {C['min_pair_age_min']} min")
        at, n1 = d.get("avg_trade_h1"), d.get("txns_h1") or 0
        if at is not None and n1 >= C["botflow_min_txns_h1"] and at < C["botflow_max_avg_usd"]: fails.append("volume-bot flow")
        lc = num((j.get("stats5m") or {}).get("liquidityChange"))
        if lc is not None and lc < C["max_liq_drop_5m"]: fails.append(f"liquidity falling {lc:.0f}% in 5m")
        # GMGN rank-feed rug data, when bot1 already has it (read-only, no extra calls)
        if gtok:
            if num(gtok.get("is_honeypot")) == 1: fails.append("GMGN honeypot flag")
            rr = num(gtok.get("rug_ratio"))
            if rr is not None and rr > 0.3: fails.append(f"GMGN rug ratio {rr:.2f}")
            if gtok.get("is_wash_trading") in (True, 1, "1"): fails.append("GMGN wash trading")
        cr = e.get("creator")
        if cr and (cr in self.learn.get("blocked_creators", {}) or cr in (self.eng.learn or {}).get("blocked_creators", {})): fails.append("deployer blocked (rug history)")
        bt = self.learn.get("blocked_tokens", {}).get(a)
        if bt and bt.get("until", 0) > now(): fails.append("lost on it recently (2h block)")
        return fails

    def trigger(self, e, mf):
        C = CFG; d = e.get("dex") or {}; why = []
        if not (d.get("buys_m5") is not None and d["buys_m5"] >= C["min_buy_sell"] * (d.get("sells_m5") or 0) and d["buys_m5"] > 0): why.append("sellers outnumber buyers (5m)")
        vr = d.get("vol_ratio")
        if vr is None or vr < C["min_vol_ratio"]: why.append(f"volume {vr or 0:.1f}x < {C['min_vol_ratio']}x")
        c5 = d.get("chg_m5")
        if c5 is None or c5 < C["min_chg_m5"]: why.append("not rising (5m)")
        elif c5 > C["max_chg_m5"]: why.append(f"already +{c5:.0f}% in 5m (top risk)")
        r1 = mf.get("rise_1m")
        if r1 is not None and r1 > C["max_rise_1m"]: why.append(f"+{r1:.0%} in 1 min (top risk)")
        return why

    def prior(self, mf, sf):
        vr = min((mf.get("vol_ratio") or 0) / 3, 1); bs = min(max(((mf.get("bs_ratio") or 1) - 1) / 1.5, 0), 1)
        org = mf.get("organic_buy_share"); org = 0.5 if org is None else min(org * 2, 1)
        nb = min(max((mf.get("net_buyers_5m") or 0) / 20, 0), 1)
        mom = 0.35 * vr + 0.25 * bs + 0.2 * org + 0.2 * nb
        return round(0.6 * mom + 0.4 * N.social_score(sf), 4)

    # ---------------- decisions
    def equity(self):
        v = 0.0
        for a, p in self.st["positions"].items():
            px = self.price(a)[0] or p.get("last_price") or p["entry_price"]
            v += p["tokens_left"] * px * (1 - 0.03)
        return self.st["cash"] + v, v

    def price(self, a, max_age=25):
        e = self.U.get(a); d = (e or {}).get("dex")
        # one consistent source: the DexScreener pool we entered on (Jupiter's aggregate price can differ by several %)
        if d and d.get("price") and now() - d["ts"] <= max_age: return d["price"], d.get("liq_usd")
        return None, (d or {}).get("liq_usd")

    def entries_last(self, secs): t = now(); return sum(1 for x in self.entry_ts if t - x <= secs)

    async def decide_loop(self):
        while not self.eng_stop():
            t0 = now()
            try: self.decide()
            except Exception as ex: self.counts["decide_err"] += 1; log(f"decide: {ex}\n{traceback.format_exc()[-600:]}")
            await asyncio.sleep(max(0.5, 3.0 - (now() - t0)))

    def decide(self):
        C = CFG; eq, _ = self.equity(); cands = []
        for a, e in list(self.U.items()):
            d = e.get("dex")
            if not d or now() - d["ts"] > 20 or not d.get("price") or a in self.st["positions"]: continue
            if now() - e["last_eval"] < 5 or e.get("perma_unsafe"): continue
            e["last_eval"] = now(); self.counts["evals"] += 1
            cd = self.st["cooldown"].get(a)
            if cd and now() - cd < C["cooldown_min"] * 60: continue
            sf, story, gtok = self.gather(a, e)
            fails = self.safety(a, e, gtok); e["safe"] = not fails
            if fails and fails[0].startswith(("mint authority", "freeze authority")) and e.get("jup"): e["perma_unsafe"] = True   # bridged/major tokens, never memecoins
            if fails:
                self.counts["unsafe"] += 1; self.why_skip[fails[0].split(" ")[0] + " " + " ".join(fails[0].split(" ")[1:3])] += 1; continue
            liq = d.get("liq_usd") or 0
            size = round(min(liq * C["size_pct_liq"], eq * C["size_pct_equity"]), 2)
            mf = self.market_feats(e, size); feats = {**mf, **sf}
            for c in N.CATEGORIES: feats[f"cat_{c}"] = 1.0 if story["category"] == c else 0.0
            feats["social_score"] = N.social_score(sf); pr = self.prior(mf, sf); feats["score_prior"] = pr; e["prior"] = pr
            why = self.trigger(e, mf)
            if why:
                self.counts["no_trigger"] += 1; self.why_skip["trigger: " + why[0].split("(")[0][:28]] += 1
                if a not in self.shadows and len(self.shadows) < C["max_shadows"] and random.random() < C["shadow_sample"] * 0.2:
                    self.open_shadow(a, e, feats, story, size, "no_trigger: " + why[0])
                continue
            rule = L2.blocked_by_rules(self.learn, feats)
            model = self.learn.get("model") or {}; p = L2.predict(model, feats) if model.get("status") == "active" else None
            gate = f"rule {rule['id']}: {rule['plain']}" if rule else (f"model win chance {p:.0%} < {model['threshold']:.0%}" if (p is not None and p < model["threshold"]) else None)
            cands.append((pr if p is None else p, a, e, feats, story, size, gate, p))
        cands.sort(key=lambda x: -x[0])
        room = C["max_entries_per_min"] - self.entries_last(60)
        for sc, a, e, feats, story, size, gate, p in cands:
            if gate:
                self.counts["gated"] += 1
                if a not in self.shadows and len(self.shadows) < C["max_shadows"] and random.random() < C["shadow_sample"]:
                    self.open_shadow(a, e, feats, story, size, "gated: " + gate)
                continue
            free = self.st["cash"] - C["cash_reserve"]
            if room <= 0 or len(self.st["positions"]) >= C["max_open"] or free < max(size, C["size_min"]) or size < C["size_min"]:
                why = "pacing (max entries/min)" if room <= 0 else "max open" if len(self.st["positions"]) >= C["max_open"] else "no free cash" if free < max(size, C["size_min"]) else f"pool too small for ${C['size_min']:.0f} at {C['size_pct_liq']:.1%}"
                self.counts["no_room"] += 1
                if a not in self.shadows and len(self.shadows) < C["max_shadows"] and random.random() < C["shadow_sample"]:
                    self.open_shadow(a, e, feats, story, size, "not taken: " + why)
                continue
            self.buy(a, e, feats, story, size, sc, p); room -= 1

    def buy(self, a, e, feats, story, size, score, p):
        d = e["dex"]; px = d["price"]; liq = d.get("liq_usd") or 0; ts = now()
        meta = {"address": a, "launchpad": (e.get("jup") or {}).get("launchpad")}
        gm, pf, pr_, slip = M.costs(size, meta, self.eng.sol, liq)
        invest = size - gm - pf - pr_; fill = px * (1 + slip); tokens = invest / fill; slip_usd = invest - tokens * px
        st = self.st; st["cash"] -= size; st["fees_paid_total"] += gm + pf + pr_ + slip_usd; st["volume_usd"] = st.get("volume_usd", 0) + size
        tid = st["next_trade_id"]; st["next_trade_id"] += 1
        st["positions"][a] = {"trade_id": tid, "address": a, "symbol": e.get("sym") or story.get("symbol"), "opened_ts": ts, "opened_at": iso(ts),
                              "entry_price": fill, "ref_price": px, "tokens": tokens, "tokens_left": tokens, "cost": size, "proceeds": 0.0,
                              "fees": gm + pf + pr_ + slip_usd, "peak": px, "tiers_done": 0, "exit_reasons": [], "tok_meta": meta, "pair": d.get("pair"),
                              "entry_liq": liq, "last_price": px, "last_liq": liq, "last_ts": ts, "feats": feats, "story": story, "creator": e.get("creator"),
                              "score": round(score, 4), "p_win": None if p is None else round(p, 4)}
        append_csv(FILLS_CSV, FIELDS_FILL, {"ts": iso(ts), "trade_id": tid, "address": a, "symbol": st["positions"][a]["symbol"], "side": "buy",
                   "reason": f"score {score:.2f} {story.get('category')}", "price": fill, "tokens": tokens, "notional_usd": size,
                   "fees_usd": round(gm + pf + pr_, 6), "slippage_usd": round(slip_usd, 6), "cash_after": round(st["cash"], 4)})
        self.entry_ts.append(ts); self.counts["entries"] += 1
        self.note("buy", a, st["positions"][a]["symbol"], f"BUY ${size:.0f} ({size / liq:.2%} of a ${liq / 1000:.0f}k pool) · {story.get('category')} · score {score:.2f}"
                  + (f" · model {p:.0%}" if p is not None else ""))

    def note(self, verdict, a, sym, reason):
        self.recent.appendleft({"ts": int(now()), "verdict": verdict, "address": a, "symbol": sym, "reason": reason})

    def sell(self, pos, tokens, px, reason, liq, stop=False):
        tokens = min(tokens, pos["tokens_left"]); gross = tokens * px
        gm, pf, pr_, slip_rate = M.costs(gross, pos["tok_meta"], self.eng.sol, liq or pos.get("last_liq") or 1.0, stop)
        slip = gross * slip_rate; proceeds = max(gross - slip - gm - pf - pr_, 0.0)
        pos["tokens_left"] -= tokens; pos["proceeds"] += proceeds; pos["fees"] += gm + pf + pr_ + slip; pos["exit_reasons"].append(reason)
        self.st["cash"] += proceeds; self.st["fees_paid_total"] += gm + pf + pr_ + slip; self.st["volume_usd"] = self.st.get("volume_usd", 0) + gross
        append_csv(FILLS_CSV, FIELDS_FILL, {"ts": iso(), "trade_id": pos["trade_id"], "address": pos["address"], "symbol": pos["symbol"], "side": "sell",
                   "reason": reason, "price": px, "tokens": tokens, "notional_usd": round(gross, 4), "fees_usd": round(gm + pf + pr_, 6),
                   "slippage_usd": round(slip, 6), "cash_after": round(self.st["cash"], 4)})

    def exit_rule(self, pos, px, liq, age_min):
        """-> list of (fraction_of_remaining, reason, stop_flag) to apply now."""
        C = CFG; e = pos["entry_price"]; g = px / e - 1; pos["peak"] = max(pos["peak"], px)
        if pos.get("entry_liq") and liq and liq / pos["entry_liq"] - 1 <= C["liq_pull"]: return [(1, f"alarm_liquidity_pulled({liq / pos['entry_liq'] - 1:+.0%})", True)]
        lp = pos.get("last_price")
        if lp and px / lp - 1 <= -0.25: return [(1, f"alarm_price_collapse({px / lp - 1:+.0%})", True)]
        if g <= C["stop"]: return [(1, f"stop({g:+.1%})", True)]
        if pos["tiers_done"] == 0 and g >= C["tp1"]: return [(C["tp1_frac"], f"take_profit_1({g:+.1%})", False)]
        if pos["tiers_done"] >= 1:
            if g >= C["tp2"]: return [(1, f"take_profit_2({g:+.1%})", False)]
            if px <= pos["peak"] * (1 - C["trail"]): return [(1, f"trail_stop({g:+.1%})", False)]
            if g <= 0: return [(1, f"back_to_entry({g:+.1%})", False)]
        if C["flat_min"] and pos["tiers_done"] == 0 and age_min >= C["flat_min"] and g < C["flat_gain"]: return [(1, f"time_flat({g:+.1%} after {C['flat_min']}m)", False)]
        if age_min >= C["max_hold_min"]: return [(1, f"max_hold({g:+.1%})", False)]
        return []

    async def manage_loop(self):
        while not self.eng_stop():
            t0 = now()
            try: self.manage()
            except Exception as ex: self.counts["manage_err"] += 1; log(f"manage: {ex}\n{traceback.format_exc()[-600:]}")
            await asyncio.sleep(max(0.5, 2.0 - (now() - t0)))

    def manage(self):
        for a in list(self.st["positions"]):
            pos = self.st["positions"][a]; px, liq = self.price(a)
            age = (now() - pos["opened_ts"]) / 60
            if px is None:
                if now() - pos.get("last_ts", pos["opened_ts"]) > CFG["stale_price_s"]:
                    self.sell(pos, pos["tokens_left"], pos["last_price"] * 0.9, "alarm_unreadable_data(no price 5m, -10% assumed)", pos.get("last_liq"), True); self.close(pos)
                continue
            for frac, reason, stop in self.exit_rule(pos, px, liq, age):
                amt = pos["tokens_left"] * frac if frac < 1 else pos["tokens_left"]
                self.sell(pos, amt, px, reason, liq, stop)
                if reason.startswith("take_profit_1"): pos["tiers_done"] = 1
            pos["last_price"] = px; pos["last_liq"] = liq or pos.get("last_liq"); pos["last_ts"] = now()
            if pos["tokens_left"] <= 1e-12 * max(pos["tokens"], 1): self.close(pos)
        self.manage_shadows()

    def close(self, pos):
        st = self.st; pnl = pos["proceeds"] - pos["cost"]; ts = now(); ex = "|".join(pos["exit_reasons"])
        st["closed_trades"] += 1; st["wins"] += int(pnl > 0); st["realized_pnl"] += pnl
        append_csv(TRADES_CSV, FIELDS_TRADE, {"trade_id": pos["trade_id"], "address": pos["address"], "symbol": pos["symbol"],
                   "category": (pos.get("story") or {}).get("category"), "opened_at": pos["opened_at"], "closed_at": iso(ts),
                   "entry_price": pos["entry_price"], "cost_usd": round(pos["cost"], 4), "proceeds_usd": round(pos["proceeds"], 4),
                   "pnl_usd": round(pnl, 4), "pnl_pct": round(pnl / pos["cost"], 5), "fees_usd": round(pos["fees"], 4), "exit_reasons": ex,
                   "hold_minutes": round((ts - pos["opened_ts"]) / 60, 1), "size_pct_liq": round(pos["cost"] / max(pos.get("entry_liq") or 1, 1), 5),
                   "score": pos.get("score"), "p_win": pos.get("p_win")})
        del st["positions"][pos["address"]]; st["cooldown"][pos["address"]] = ts
        if len(st["cooldown"]) > 3000: st["cooldown"] = {k: v for k, v in st["cooldown"].items() if ts - v < 3600}
        self.counts["closed"] += 1
        self.note("sell", pos["address"], pos["symbol"], f"CLOSED {pnl:+.2f} ({pnl / pos['cost']:+.1%}) · {ex[:80]}")
        self.pending.append(("real", True, pos, pnl / pos["cost"], pnl, ex, ts))
        self.recent_trades.appendleft({"trade_id": pos["trade_id"], "symbol": pos["symbol"], "address": pos["address"], "category": (pos.get("story") or {}).get("category"),
                                       "opened_at": pos["opened_at"], "closed_at": iso(ts), "cost_usd": round(pos["cost"], 2), "pnl_usd": round(pnl, 3),
                                       "pnl_pct": round(pnl / pos["cost"], 5), "hold_minutes": round((ts - pos["opened_ts"]) / 60, 1), "exit_reasons": ex[:120]})

    def flush(self):
        """Runs in a worker thread: write queued trade/shadow rows + post-mortems (never blocks the event loop)."""
        rows, self.pending = self.pending, []
        if not rows: return 0
        with self.lock:
            c = L2.conn()            # own connection per flush: sqlite objects must stay in the thread that made them
            for kind, real, pos, pp, pu, ex, ts in rows:
                try:
                    L2.record(c, kind, real, pos, pp, pu, ex, ts)
                    if real: L2.postmortem(self.learn, c, pos, pu, ex, self.winners)
                except Exception as e_: log(f"record {kind}: {e_}")
            c.commit(); c.close()
        return len(rows)

    def dbc(self):
        if self.db is None: self.db = L2.conn()
        return self.db

    # ---------------- shadows (no cash; same exits and costs)
    def open_shadow(self, a, e, feats, story, size, why):
        d = e["dex"]; liq = d.get("liq_usd") or 0; size = max(size, CFG["size_min"])
        meta = {"address": a, "launchpad": (e.get("jup") or {}).get("launchpad")}
        gm, pf, pr_, slip = M.costs(size, meta, self.eng.sol, liq); fill = d["price"] * (1 + slip)
        tokens = (size - gm - pf - pr_) / fill
        self.shadows[a] = {"address": a, "symbol": e.get("sym") or story.get("symbol"), "opened_ts": now(), "entry_price": fill, "tokens": tokens,
                           "tokens_left": tokens, "cost": size, "proceeds": 0.0, "peak": d["price"], "tiers_done": 0, "exit_reasons": [], "tok_meta": meta,
                           "pair": d.get("pair"), "entry_liq": liq, "last_price": d["price"], "last_liq": liq, "last_ts": now(), "feats": feats,
                           "story": story, "creator": e.get("creator"), "why": why, "trade_id": None}
        self.counts["shadows_opened"] += 1

    def manage_shadows(self):
        for a in list(self.shadows):
            s = self.shadows[a]; px, liq = self.price(a, 40); age = (now() - s["opened_ts"]) / 60
            if px is None:
                if now() - s["last_ts"] > CFG["stale_price_s"]: s["exit_reasons"].append("stale"); self.close_shadow(s, s["last_price"] * 0.9, s.get("last_liq"), True)
                continue
            for frac, reason, stop in self.exit_rule(s, px, liq, age):
                amt = s["tokens_left"] * frac if frac < 1 else s["tokens_left"]
                gross = amt * px; gm, pf, pr_, sr = M.costs(gross, s["tok_meta"], self.eng.sol, liq or s["last_liq"] or 1.0, stop)
                s["proceeds"] += max(gross * (1 - sr) - gm - pf - pr_, 0); s["tokens_left"] -= amt; s["exit_reasons"].append(reason)
                if reason.startswith("take_profit_1"): s["tiers_done"] = 1
            s["last_price"] = px; s["last_liq"] = liq or s["last_liq"]; s["last_ts"] = now()
            if s["tokens_left"] <= 1e-12 * max(s["tokens"], 1): self.close_shadow(s)

    def close_shadow(self, s, px=None, liq=None, stop=False):
        if px is not None and s["tokens_left"] > 0:
            gross = s["tokens_left"] * px; gm, pf, pr_, sr = M.costs(gross, s["tok_meta"], self.eng.sol, liq or 1.0, stop)
            s["proceeds"] += max(gross * (1 - sr) - gm - pf - pr_, 0); s["tokens_left"] = 0
        pnl = s["proceeds"] - s["cost"]; self.shadows.pop(s["address"], None); self.counts["shadows_closed"] += 1
        self.pending.append(("shadow", False, s, pnl / s["cost"], None, "|".join(s["exit_reasons"]) + " · " + s.get("why", ""), now()))

    # ---------------- learning
    async def learn_loop(self):
        await asyncio.sleep(120)
        while not self.eng_stop():
            try:
                def job():
                    with self.lock:
                        Lr = L2.retrain(self.learn)
                        c = L2.conn(); self.winners = [d for d in L2.rows(c, 4000) if d["win"]]; c.close()
                    return Lr
                self.learn = await asyncio.to_thread(job); m = self.learn.get("model") or {}
                log(f"retrained: {self.learn['stats'].get('rows')} rows, {self.learn['stats'].get('rules_active')} active rules, model {m.get('status')} (auc {m.get('auc_test')})")
            except Exception as ex: log(f"retrain: {ex}\n{traceback.format_exc()[-800:]}")
            await asyncio.sleep(CFG["retrain_every_s"])

    # ---------------- outputs (dashboard summary, status, MQTT, equity)
    def stats(self):
        st = self.st; eq, pv = self.equity(); n = st["closed_trades"]
        return {"equity": round(eq, 2), "cash": round(st["cash"], 2), "positions_value": round(pv, 2), "start_bankroll": st["start_bankroll"],
                "pnl_usd": round(eq - st["start_bankroll"], 2), "pnl_pct": round((eq / st["start_bankroll"] - 1) * 100, 3),
                "realized_pnl": round(st["realized_pnl"], 2), "fees_paid": round(st["fees_paid_total"], 2), "closed_trades": n,
                "win_rate": round(st["wins"] / n, 3) if n else None, "open_positions": len(st["positions"]), "shadows_open": len(self.shadows),
                "entries_last_hour": self.entries_last(3600), "entries_last_10m": self.entries_last(600), "volume_usd": round(st.get("volume_usd", 0), 0)}

    def pos_rows(self, limit=60):
        out = []
        for a, p in sorted(self.st["positions"].items(), key=lambda x: -x[1]["opened_ts"])[:limit]:
            px = self.price(a)[0] or p["last_price"]
            out.append({"a": a, "sym": p["symbol"], "cat": (p.get("story") or {}).get("category"), "cost": round(p["cost"], 2),
                        "pnl_pct": round((px / p["entry_price"] - 1) * 100, 2), "age_min": round((now() - p["opened_ts"]) / 60, 1),
                        "tp1": p["tiers_done"] >= 1, "liq": round(p.get("last_liq") or 0), "score": p.get("score")})
        return out

    def sources(self):
        names = ["geckoterminal_trending", "jupiter_lists", "jupiter_search", "dexscreener_prices", "dexscreener_profiles", "geckoterminal_token_info", "pumpfun_ipfs_metadata", "fxtwitter", "x_signals_side_channel"]
        return {k: {"ok": self.src_ok.get(k, 0), "errors": self.src_err.get(k, 0), "last_error": self.src_last_err.get(k)} for k in names}

    def live_payload(self):
        self.pub_seq += 1
        return {"v": 1, "bot": "bot2", "seq": self.pub_seq, "t": int(now()), "account": self.stats(), "positions": self.pos_rows(40),
                "recent": list(self.recent)[:25], "engine": {"universe": len(self.U), "fresh_20s": sum(1 for e in self.U.values() if e.get("dex") and now() - e["dex"]["ts"] < 20),
                "evals_total": self.counts["evals"], "dex_req_per_min": sum(1 for x in self.dex_req if now() - x < 60), "uptime_min": round((now() - self.started) / 60, 1)}}

    def write_summary(self):
        eq_curve = []
        try:
            with open(EQUITY_CSV) as fh:
                rows = list(csv.DictReader(fh))
            step = max(1, len(rows) // 600)
            eq_curve = [[r["ts"], float(r["equity"])] for r in rows[::step]]
        except Exception: pass
        trades = list(self.recent_trades)
        Lr = self.learn; m = Lr.get("model") or {}
        cats = collections.Counter((p.get("story") or {}).get("category") for p in self.st["positions"].values())
        s = {"bot": "bot2", "name": "Bot 2 · $10k narrative scalper", "generated_at": iso(), "account": self.stats(), "config": {k: CFG[k] for k in (
                "size_pct_liq", "size_pct_equity", "size_min", "max_open", "max_entries_per_min", "min_liq", "stop", "tp1", "tp2", "trail", "flat_min", "max_hold_min", "cooldown_min")},
             "positions": self.pos_rows(150), "open_by_category": dict(cats), "trades": trades, "equity_curve": eq_curve, "recent": list(self.recent)[:60],
             "learning": {"stats": Lr.get("stats"), "rules": [r for r in Lr.get("rules", []) if r["status"] == "active"][:15] + [r for r in Lr.get("rules", []) if r["status"] == "probation"][-10:],
                          "model": {k: m.get(k) for k in ("status", "n", "n_test", "auc_test", "threshold", "test_avg_pnl_all_pct", "test_avg_pnl_kept_pct", "why", "top_factors", "social_weight_share", "trained_at")},
                          "narratives": Lr.get("narratives"), "postmortems": Lr.get("postmortems", [])[:15]},
             "sources": self.sources(), "x_side_channel": {**self.signals_meta, "queue_file": "botstate/bot2/x_queue.json"},
             "engine": self.live_payload()["engine"], "counts": dict(self.counts),
             "skip_reasons": dict(self.why_skip.most_common(14))}
        M.atomic_write(SUMMARY, json.dumps(s, default=str, separators=(",", ":")))
        M.atomic_write(STATUS, json.dumps({"updated_at": iso(), **self.stats()}, indent=1))

    async def persist_loop(self):
        n = 0
        while not self.eng_stop():
            await asyncio.sleep(30); n += 1
            try:
                await asyncio.to_thread(self.flush)
                self.save()
                if now() - self.last_eq_row >= 300:
                    self.last_eq_row = now(); s = self.stats()
                    append_csv(EQUITY_CSV, ["ts", "cash", "positions_value", "equity", "open_positions", "closed_trades", "entries_last_hour"],
                               {"ts": iso(), "cash": s["cash"], "positions_value": s["positions_value"], "equity": s["equity"], "open_positions": s["open_positions"],
                                "closed_trades": s["closed_trades"], "entries_last_hour": s["entries_last_hour"]})
                self.write_summary()
                if n % 10 == 0:
                    self.save_cache(); trim_csv(TRADES_CSV, 20000); trim_csv(FILLS_CSV, 40000)
                    if self.learn: L2.save(self.learn)
            except Exception as ex: log(f"persist: {ex}\n{traceback.format_exc()[-600:]}")

    async def publish_loop(self, topic_base):
        while not self.eng_stop():
            t0 = now()
            try:
                body = json.dumps(self.live_payload(), separators=(",", ":"), default=str)
                for host, c in self.eng.mq:
                    if c.is_connected(): c.publish(topic_base + CFG["mqtt_suffix"], body, qos=0, retain=True)
                if self.pub_seq % 10 == 1: M.atomic_write(LIVE_FILE, body)
            except Exception as ex: self.counts["publish_err"] += 1
            await asyncio.sleep(max(0.5, CFG["publish_every_s"] - (now() - t0)))

    async def guard(self, name, factory):
        """A crash in a bot2 loop must never take bot1's engine down: log it, wait, restart the loop."""
        while not self.eng_stop():
            try: await factory(); return
            except asyncio.CancelledError: raise
            except Exception as ex:
                self.counts[f"crash_{name}"] += 1; log(f"loop {name} crashed: {ex!r}\n{traceback.format_exc()[-800:]}"); await asyncio.sleep(30)

    def tasks(self, topic_base):
        loops = {"universe": self.universe_loop, "price": self.price_loop, "research": self.research_loop, "signals": self.signals_loop,
                 "decide": self.decide_loop, "manage": self.manage_loop, "learn": self.learn_loop, "persist": self.persist_loop,
                 "publish": lambda: self.publish_loop(topic_base)}
        return [self.guard(k, f) for k, f in loops.items()]

    def shutdown(self):
        try:
            self.flush(); self.save(); self.save_cache(); self.write_summary(); L2.save(self.learn); self.write_xqueue()
        except Exception as ex: log(f"shutdown: {ex}")
