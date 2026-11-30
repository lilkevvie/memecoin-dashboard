#!/usr/bin/env python3
"""FAST realtime PAPER engine (asyncio). Paper only: no wallet, no keys, no orders, no paid services, no LLM.

Data (all free, no account):
  * PumpPortal websocket  wss://pumpportal.fun/api/data  -> every new pump.fun launch + every migration (free streams)
  * DexScreener /tokens/v1 (30 tokens per request, <=300 req/min) -> price, pool reserves, 5m/1h volume, buys/sells
  * Jupiter lite price v3 (50 tokens per request) -> fastest price for open positions, shadows and the hot list
  * DexScreener boosts + GeckoTerminal trending pools -> extra discovery
  * GMGN public demo key (shared, leaky bucket 5) -> ONLY the safety data: rank/trench feeds (VAULT cheap checks),
    token security + info (VAULT deep checks), dev balance on open positions, outcome labels. ~20 calls/min.
Rules are the same CFG rule groups as mpaper.py (VAULT strict, HOUND, SHADOW, ECHO, CASHOUT, ALARM); the HOUND
trigger is pre-checked every 2 s on live DexScreener data and confirmed on GMGN data before any paper buy.
Learning: learn.py (shadow book of every triggered candidate, post-mortems, validated rules, gated model).
Live tracker: a compact JSON every ~3 s over public MQTT-over-WSS brokers (HiveMQ + EMQX public), read by the page.
"""
import asyncio, collections, json, math, os, queue, signal, sqlite3, ssl, subprocess, sys, threading, time, traceback, urllib.error, urllib.request
BOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BOT); sys.path.insert(0, os.path.join(BOT, "dashboard"))
os.environ.setdefault("BOT_DIR", BOT)
import mpaper as M
import learn as L
import wallets as WB
try:
    from bot2.book import Bot2           # bot2: separate $10k narrative book in the same process (bot/bot2/); edits there reload via the runner code hash (bot/bot2/*.py) from the next runner start (rules v2.1, Nov 30)
except Exception as _ex:
    Bot2 = None; _B2_ERR = _ex

FAST = {
    "dex_batch": 30, "dex_workers": 3, "dex_rps": 3.0,               # ~180 req/min (limit 300) -> up to ~90 token updates/s
    "dex_due_hot_s": 3, "dex_due_cold_s": 6,
    "jup_every_s": 2.0, "jup_max_ids": 50,
    "gmgn_spacing_s": 1.5, "rank_fast_every_s": 60, "slow_every_s": 300, "labels_per_slow": 12,
    "deep_checks_per_min": 10, "deep_retry_s": 60, "security_cache_s": 1200,
    "dev_check_every_s": 60, "max_tracked": 650, "drop_after_s": 3600, "dex_due_follow_s": 15,
    "decide_every_s": 2.0, "skip_log_every_s": 600,
    "tick_store_hot_s": 20, "tick_store_cold_s": 60, "publish_every_s": 3.0, "equity_row_every_s": 300,
    "max_open": 12,                      # cash still limits: $8-$15 entries
    "max_shadows": 150, "shadow_cost": 8.0, "shadow_reopen_s": 3600,
    "retrain_every_s": 1200,
    "mqtt_brokers": [("broker.hivemq.com", 8884, "/mqtt"), ("broker.emqx.io", 8084, "/mqtt")],
    "mqtt_topic": "mcl-efbf3b7d9825/v1",
}
# Optional personal GMGN key (repo secret / env GMGN_API_KEY): own 5-weight/s bucket instead of the shared demo key.
GMGN_KEY = os.environ.get("GMGN_API_KEY", "").strip()
if GMGN_KEY:
    M.DEMO_KEY = GMGN_KEY; FAST["gmgn_spacing_s"] = 0.8; FAST["deep_checks_per_min"] = 15; M.CFG["tw_stats_every_s"] = 30
KEY_KIND = "personal" if GMGN_KEY else "public demo (shared)"
SOFT_VAULT = {"liquidity_usd", "holders", "age_minutes", "market_cap_usd", "top10_share"}   # near-miss research only
M.CFG["max_calls_per_cycle"] = 10 ** 9
M.CFG["call_spacing_s"] = FAST["gmgn_spacing_s"]
M.CFG["max_open"] = FAST["max_open"]
C = M.CFG
UA = {"User-Agent": "Mozilla/5.0 (memecoin-paper-lab; paper trading research)", "Accept": "application/json"}
SHADOWS_FILE = os.path.join(BOT, "state", "shadows.json")
LIVE_FILE = os.path.join(BOT, "live.json")
STOP = False

def now(): return time.time()
def num(x): return M.num(x)

class Rate:
    def __init__(self, win=60): self.q = collections.deque(); self.win = win
    def hit(self, n=1):
        t = now()
        for _ in range(int(n)): self.q.append(t)
    def per_min(self):
        t = now()
        while self.q and t - self.q[0] > self.win: self.q.popleft()
        return len(self.q) * 60 / self.win

RATES = {k: Rate() for k in ("dex_req", "dex_tok", "jup_req", "gmgn", "evals", "decisions", "ws_events", "deep")}
ERR = collections.Counter()

def http_json(url, timeout=12):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
        return json.loads(r.read())

# ------------------------------------------------------------ GMGN worker
class GmgnWorker(threading.Thread):
    """Single thread for every GMGN call + the dataset DB writes that go with them (spacing 2.4 s, pauses on 429)."""
    def __init__(self, loop):
        super().__init__(daemon=True); self.loop = loop; self.q = queue.PriorityQueue(); self.seq = 0
        self.api = M.Gmgn(); self.conn = None; self.paused_until = 0; self.sec_cache = {}; self.pending = 0
    def submit(self, prio, fn, *a):
        fut = self.loop.create_future(); self.seq += 1; self.pending += 1
        self.q.put((prio, self.seq, fn, a, fut)); return fut
    def run(self):
        self.conn = M.db()
        while True:
            prio, _, fn, a, fut = self.q.get()
            if fn is None: break
            w = self.paused_until - now()
            if w > 0: time.sleep(w)
            c0 = self.api.calls; res = err = None
            try: res = fn(self, *a)
            except M.RateLimited as e:
                err = e; self.paused_until = now() + 45; ERR["gmgn_429"] += 1; M.log(f"[fast] GMGN rate limited, pausing 45 s: {e}")
            except urllib.error.HTTPError as e:
                err = e; ERR[f"gmgn_{e.code}"] += 1; M.log(f"[fast] GMGN job {fn.__name__} HTTP {e.code}")
                global KEY_KIND
                if e.code in (401, 403) and GMGN_KEY and M.DEMO_KEY == GMGN_KEY:
                    M.DEMO_KEY = "gmgn_solbscbaseethmonadtron"; M.CFG["call_spacing_s"] = 2.4; KEY_KIND = "public demo (personal key rejected)"
                    M.log("[fast] personal GMGN key rejected -> back to the public demo key")
            except Exception as e:
                err = e; ERR["gmgn_err"] += 1; M.log(f"[fast] GMGN job {fn.__name__} failed: {e}")
            RATES["gmgn"].hit(self.api.calls - c0); self.pending -= 1
            self.loop.call_soon_threadsafe(_resolve, fut, res, err)

def _resolve(fut, res, err):
    if fut.done(): return
    if err is not None: fut.set_exception(err)
    else: fut.set_result(res)

def job_rank_fast(w):
    seen = {}
    for iv in ("1m", "5m"):
        for t in w.api.rank(iv): seen.setdefault(t["address"], (t, f"rank_{iv}"))
    ts = int(now()); return {"seen": seen, "dmap": {a: M.derived(w.conn, t, ts) for a, (t, s) in seen.items()}}

def job_gas(w):
    return M.f(w.api.gas().get("native_token_usd_price"), None)

def job_rank(w, iv):
    return {t["address"]: (t, f"rank_{iv}") for t in w.api.rank(iv)}

def job_trenches(w):
    seen = {}; tr = w.api.trenches()
    for k, src in (("new_creation", "trenches_new_creation"), ("pump", "trenches_near_completion"),
                   ("near_completion", "trenches_near_completion"), ("completed", "trenches_completed")):
        for t in tr.get(k, []) or []: seen.setdefault(t["address"], (t, src))
    return seen

def job_sm(w):
    return M.fetch_sm_trades(w.conn, w.api)      # new smart-money/KOL trades -> tracked-wallet book (wallets.py)

def job_wstats(w, addr):
    """Read-only public stats of someone else's wallet (gmgn-wallet-score data; no wallet of ours, no trading)."""
    try: return w.api._req("GET", "/v1/user/wallet_stats", {"chain": "sol", "wallet_address": addr, "period": "7d"})
    except M.RateLimited: raise
    except Exception as e: M.log(f"[fast] wallet_stats {addr[:6]}: {e}"); return None

def job_collect(w, seen):
    """Dataset: one snapshot per token per 5 minutes (same tables as the old cycle). No API calls."""
    ts = int(now()); M.CYCLE_ID = f"fast{ts}"
    return M.collect(w.conn, seen, M.CYCLE_ID, ts)

def job_labels(w, budget):
    return M.label_outcomes(w.conn, w.api, int(now()), budget)

def job_deep(w, addr, tok, dv):
    ts = int(now()); c = w.sec_cache.get(addr)
    sec = c[1] if c and ts - c[0] < FAST["security_cache_s"] else w.api.security(addr)
    w.sec_cache[addr] = (ts if not c or ts - c[0] >= FAST["security_cache_s"] else c[0], sec)
    info = w.api.info(addr)
    vd = M.vault_deep(sec, info); hk, ratio = M.hound(info, dv)
    sh, sh_n = M.shadow(dv); ek = M.echo(tok, dv)
    score, parts = M.score_of(hk, ratio, sh_n, ek)
    M.enrich(w.conn, addr, ts, sec, info, dv, ratio, score); w.conn.commit()
    return {"sec": sec, "info": info, "vd": vd, "hk": hk, "ratio": ratio, "sh": sh, "ek": ek, "score": score, "parts": parts}

def job_info(w, addr):
    return M.read_info(w.api.info(addr))

# ------------------------------------------------------------ engine
class Engine:
    def __init__(self):
        self.loop = asyncio.get_event_loop()
        self.st = M.load_state(); self.dirty = True
        self.T = {}; self.shadows = {}; self.shadow_closed_at = {}
        self.learn = L.load(); self.learn_lock = asyncio.Lock()
        self.sol = self.st.get("sol_usd") or 70.0
        self.adb = L.conn()
        self.adb.executescript("""
            CREATE TABLE IF NOT EXISTS ticks(ts INTEGER, address TEXT, price REAL, liq REAL, mcap REAL, vol_m5 REAL, vol_h1 REAL,
                buys_m5 INTEGER, sells_m5 INTEGER, chg_m5 REAL, k REAL, src TEXT);
            CREATE INDEX IF NOT EXISTS ix_ticks ON ticks(address, ts);
            CREATE TABLE IF NOT EXISTS stream_events(ts INTEGER, kind TEXT, mint TEXT, symbol TEXT, mcap_sol REAL, pool TEXT, creator TEXT);
            CREATE INDEX IF NOT EXISTS ix_stream ON stream_events(mint);""")
        try: M.db().close()                      # make sure sm_trades (+ new columns) exist before the wallet book reads it
        except Exception as ex: M.log(f"[fast] db init: {ex}")
        self.tw_sig = {}; self.wb = None
        try:
            self.wb = WB.WalletBook(self.adb, C); self.wb.write_json()
            M.log(f"[fast] wallet book: {len(self.wb.W)} wallets, {sum(w.get('status') == 'tracked' for w in self.wb.W.values())} tracked, "
                  f"{self.wb.counts.get('seeded_follows', 0)} follow tests back-filled")
        except Exception as ex:
            M.log(f"[fast] wallet book disabled: {ex}\n{traceback.format_exc()}"); self.wb = None
        self.tick_buf = []; self.ev_buf = []; self.recent_dec = collections.deque(maxlen=60); self.pub_seq = 0
        self.started = now(); self.last = collections.defaultdict(float); self.ws_last = 0; self.mq = []
        self.counts = collections.Counter(); self.watch = {}; self.dec_seq = 0; self.pub_sent = 0
        orig = M.decision
        def hooked(rec, _orig=orig):      # every decision (incl. exits from mpaper.manage_position) also feeds the live tracker
            _orig(rec); RATES["decisions"].hit(); self.dec_seq += 1
            self.recent_dec.append({"ts": M.iso(), "cycle_id": M.CYCLE_ID, **rec, "_seq": self.dec_seq})
        M.decision = hooked
        if os.path.exists(SHADOWS_FILE):
            try:
                d = json.load(open(SHADOWS_FILE)); self.shadows = d.get("open", {}); self.shadow_closed_at = d.get("closed_at", {})
            except Exception: pass
        for a, p in self.st["positions"].items(): self.track(a, p.get("symbol"), "position")
        for a, s in self.shadows.items(): self.track(a, s.get("sym"), "shadow")
        self.b2 = None
        if Bot2 is None: M.log(f"[fast] bot2 unavailable: {_B2_ERR}")
        else:
            try: self.b2 = Bot2(self, lambda: STOP)
            except Exception as ex: M.log(f"[fast] bot2 disabled: {ex}\n{traceback.format_exc()}"); self.b2 = None

    # ---------- registry
    def track(self, a, sym=None, src="feed"):
        e = self.T.get(a)
        if e is None:
            e = self.T[a] = {"a": a, "sym": sym, "src": src, "first": now(), "seen": now(), "feed_ts": 0, "tok": None, "dv": None,
                             "dex": None, "jup": None, "hist": collections.deque(maxlen=240), "tick_ts": 0, "dex_due": 0,
                             "deep_ts": 0, "deep_pending": False, "last_dec": None, "ginfo": None, "ginfo_pending": False}
        e["seen"] = now()
        if sym and not e["sym"]: e["sym"] = sym
        return e

    def hot(self, a):
        return a in self.st["positions"] or a in self.shadows or (self.T.get(a) or {}).get("hot_until", 0) > now()

    def decision(self, rec, e=None, throttle=False):
        if throttle and e is not None:
            key = (rec.get("verdict"), str(rec.get("reason", ""))[:40].split(":")[0])
            ld = e["last_dec"]
            if ld and ld[0] == key and now() - ld[1] < FAST["skip_log_every_s"]: return
            e["last_dec"] = (key, now())
        M.CYCLE_ID = f"fast{int(now() // 60)}"
        M.decision(rec)

    # ---------- feeds
    def merge_feed(self, seen, dmap):
        t = now()
        for a, (tok, src) in seen.items():
            if src.startswith("trenches_") and src != "trenches_completed": continue   # bonding-curve coins can't pass VAULT
            e = self.track(a, tok.get("symbol"), src); e["tok"] = tok; e["feed_ts"] = t; e["src"] = src
            if dmap.get(a) is not None: e["dv"] = dmap[a]
            e["creator"] = tok.get("creator") or e.get("creator")

    # ---------- tracked wallets (wallets.py)
    def on_sm(self, new):
        wb = self.wb
        if wb is None: return
        for t in new or []: wb.add_trade(t)
        wb.prune_recent()
        for tok, sym in wb.follow_tokens().items():
            e = self.track(tok, sym, "wallet") if tok not in self.T else self.track(tok, sym)
        toks = {tok for ts, tok, *_ in wb.recent} | set(self.st["positions"]) | set(self.shadows)
        self.tw_sig = {tok: wb.signal(tok) for tok in toks}
        clusters = wb.scan_clusters()
        for tok, sig in clusters.items():
            e = self.track(tok, None, "wallet_cluster"); e["hot_until"] = now() + 900
        self.counts["sm_trades"] += len(new or [])

    def wallet_stats_tick(self):
        wb = self.wb
        if wb is None or now() - getattr(self, "_wstats_ts", 0) < C["tw_stats_every_s"] or self.gw.pending > 4: return
        a = wb.next_for_stats()
        if not a: return
        self._wstats_ts = now(); fut = self.gw.submit(5, job_wstats, a)
        def done(f, a=a):
            try: wb.apply_stats(a, None if f.exception() is not None else f.result())
            except Exception as ex: M.log(f"[fast] apply wallet stats: {ex}")
        fut.add_done_callback(done)

    def tw(self, a):
        return self.tw_sig.get(a) or {"tw_buyers": 0, "tw_score_sum": 0, "tw_shared_funder": 0, "tw_accumulators": 0, "tw_sellers": 0}

    async def gmgn_loop(self):
        """GMGN safety feeds. Every minute: rank 1m + 5m (VAULT data for ~200 coins). Every 5 minutes also: SOL price,
        rank 1h, trenches, smart-money trades, dataset snapshot, outcome labels -- as small jobs so deep checks never wait long."""
        last_slow = 0; fast_seen = {}
        while not STOP:
            t0 = now()
            try:
                try: self.on_sm(await self.gw.submit(4, job_sm))   # smart-money + KOL trades every minute (weight 1 each) -> SHADOW
                except Exception as ex: M.log(f"[fast] smart-money feed: {ex}")
                self.wallet_stats_tick()
                r = await self.gw.submit(4, job_rank_fast); self.merge_feed(r["seen"], r["dmap"]); fast_seen = r["seen"]
                if t0 - last_slow >= FAST["slow_every_s"]:
                    last_slow = t0; seen = dict(fast_seen)
                    try:
                        sol = await self.gw.submit(5, job_gas)
                        if sol: self.sol = sol; self.st["sol_usd"] = sol; self.dirty = True
                    except Exception: pass
                    for job, args in ((job_rank, ("1h",)), (job_trenches, ())):
                        try:
                            for a, v in (await self.gw.submit(5, job, *args)).items(): seen.setdefault(a, v)
                        except Exception: pass
                    n_new, dmap = await self.gw.submit(5, job_collect, seen)
                    self.merge_feed(seen, dmap)
                    labeled = 0
                    for _ in range(FAST["labels_per_slow"] // 4):
                        try: labeled += await self.gw.submit(6, job_labels, 4)
                        except Exception: break
                    self.counts["slow_cycles"] += 1
                    self.last_slow = {"ts": now(), "seen": len(seen), "new": n_new, "labeled": labeled}
                    self.st["cycles"] += 1; self.st["last_cycle_at"] = M.iso(); self.dirty = True
            except Exception as e:
                M.log(f"[fast] gmgn loop: {e}")
            await asyncio.sleep(max(5, FAST["rank_fast_every_s"] - (now() - t0)))

    async def ws_loop(self):
        import websockets
        backoff = 2
        while not STOP:
            try:
                async with websockets.connect("wss://pumpportal.fun/api/data", max_size=2 ** 22, ping_interval=20) as ws:
                    await ws.send(json.dumps({"method": "subscribeNewToken"})); await ws.send(json.dumps({"method": "subscribeMigration"}))
                    backoff = 2; M.log("[fast] PumpPortal websocket connected (new tokens + migrations)")
                    async for raw in ws:
                        if STOP: break
                        m = json.loads(raw); k = m.get("txType")
                        if not k: continue
                        self.ws_last = now(); RATES["ws_events"].hit(); self.counts[f"ws_{k}"] += 1
                        mint = m.get("mint")
                        self.ev_buf.append((int(now()), k, mint, m.get("symbol"), num(m.get("marketCapSol")), m.get("pool"), m.get("traderPublicKey") if k == "create" else None))
                        if self.b2 is not None:
                            try: self.b2.on_ws(m)
                            except Exception: ERR["bot2_ws"] += 1
                        if k == "migrate" and mint:
                            e = self.track(mint, None, "migration"); e["migrated_at"] = now()
            except Exception as e:
                ERR["ws"] += 1; M.log(f"[fast] websocket dropped: {e}; reconnect in {backoff}s")
            await asyncio.sleep(backoff); backoff = min(backoff * 2, 60)

    async def discovery_loop(self):
        while not STOP:
            for url, kind in (("https://api.dexscreener.com/token-boosts/latest/v1", "dex_boost"),
                              ("https://api.dexscreener.com/token-boosts/top/v1", "dex_boost_top"),
                              ("https://api.geckoterminal.com/api/v2/networks/solana/trending_pools?page=1", "gecko_trending")):
                try:
                    d = await asyncio.to_thread(http_json, url)
                    if kind.startswith("dex"):
                        for x in d if isinstance(d, list) else []:
                            if x.get("chainId") == "solana" and x.get("tokenAddress"): self.track(x["tokenAddress"], None, kind)
                    else:
                        for p in d.get("data", []):
                            bid = (((p.get("relationships") or {}).get("base_token") or {}).get("data") or {}).get("id", "")
                            if bid.startswith("solana_"): self.track(bid[7:], None, kind)
                except Exception as e:
                    ERR[kind] += 1
            self.prune()
            await asyncio.sleep(60)

    def prune(self):
        t = now()
        for a in list(self.T):
            e = self.T[a]
            if self.hot(a) or a in self.st["positions"] or a in self.shadows: continue
            if t - max(e["seen"], e["feed_ts"]) > FAST["drop_after_s"]: del self.T[a]
        if len(self.T) > FAST["max_tracked"]:
            cold = sorted((a for a in self.T if not self.hot(a)),
                          key=lambda a: (self.T[a]["feed_ts"] > 0, (self.T[a]["dex"] or {}).get("liq_usd") or 0, self.T[a]["seen"]))
            for a in cold[:len(self.T) - FAST["max_tracked"]]: del self.T[a]

    # ---------- live prices
    def parse_pairs(self, pairs):
        by = collections.defaultdict(list)
        for p in pairs or []:
            b = (p.get("baseToken") or {}).get("address")
            if b: by[b].append(p)
        t = now()
        for a, ps in by.items():
            e = self.T.get(a)
            if not e: continue
            pin = (self.st["positions"].get(a) or {}).get("dex_pair") or (self.shadows.get(a) or {}).get("pair")
            p = next((x for x in ps if x.get("pairAddress") == pin), None) if pin else None
            p = p or max(ps, key=lambda x: num((x.get("liquidity") or {}).get("usd")) or 0)
            liq = p.get("liquidity") or {}; tx = (p.get("txns") or {}).get("m5") or {}; vol = p.get("volume") or {}; ch = p.get("priceChange") or {}
            tx1 = (p.get("txns") or {}).get("h1") or {}; n1 = (tx1.get("buys") or 0) + (tx1.get("sells") or 0)
            v5, v1 = num(vol.get("m5")), num(vol.get("h1")); b, s = tx.get("buys"), tx.get("sells")
            base, quote = num(liq.get("base")), num(liq.get("quote"))
            d = {"ts": t, "pair": p.get("pairAddress"), "dex": p.get("dexId"), "price": num(p.get("priceUsd")), "liq_usd": num(liq.get("usd")),
                 "base": base, "quote": quote, "k": base * quote if base and quote else None, "mcap": num(p.get("marketCap")) or num(p.get("fdv")),
                 "vol_m5": v5, "vol_h1": v1, "vol_ratio": (v5 / (v1 / 12)) if (v5 is not None and v1) else None,
                 "buys_m5": b, "sells_m5": s, "txns_h1": n1 or None,
                 "avg_trade_h1": (num(vol.get("h1")) / n1) if (n1 and num(vol.get("h1")) is not None) else None, "bs_ratio": (b / max(s, 1)) if b is not None and s is not None else None,
                 "chg_m5": num(ch.get("m5")), "chg_h1": num(ch.get("h1")), "chg_h6": num(ch.get("h6")),
                 "age_min": (t - p["pairCreatedAt"] / 1000) / 60 if p.get("pairCreatedAt") else None,
                 "symbol": (p.get("baseToken") or {}).get("symbol")}
            e["dex"] = d; e["sym"] = e["sym"] or d["symbol"]
            e["hist"].append((t, d["price"], d["liq_usd"], d["vol_m5"], b, s))
            if t - e["tick_ts"] >= (FAST["tick_store_hot_s"] if self.hot(a) else FAST["tick_store_cold_s"]):
                e["tick_ts"] = t
                self.tick_buf.append((int(t), a, d["price"], d["liq_usd"], d["mcap"], v5, v1, b, s, d["chg_m5"], d["k"], "dex"))
            RATES["dex_tok"].hit()

    async def dex_worker(self, i):
        period = FAST["dex_workers"] / FAST["dex_rps"]
        await asyncio.sleep(i * period / FAST["dex_workers"])
        while not STOP:
            t0 = now()
            due = [e for e in self.T.values() if e["dex_due"] <= t0]
            due.sort(key=lambda e: (not self.hot(e["a"]), e["dex_due"]))
            batch = due[:FAST["dex_batch"]]
            for e in batch:
                e["dex_due"] = t0 + (FAST["dex_due_hot_s"] if self.hot(e["a"]) else FAST["dex_due_follow_s"] if e["src"] == "wallet" and not e["feed_ts"] else FAST["dex_due_cold_s"])
            if batch:
                url = f"https://api.dexscreener.com/tokens/v1/solana/{','.join(e['a'] for e in batch)}?t={time.time_ns()}"
                try:
                    pairs = await asyncio.to_thread(http_json, url); RATES["dex_req"].hit(); self.parse_pairs(pairs)
                except urllib.error.HTTPError as ex:
                    ERR[f"dex_{ex.code}"] += 1
                    if ex.code == 429: await asyncio.sleep(20)
                except Exception: ERR["dex_err"] += 1
            await asyncio.sleep(max(0.2, period - (now() - t0)))

    async def jup_loop(self):
        while not STOP:
            t0 = now()
            pos = list(self.st["positions"])
            rest = [a for a in self.shadows if a not in pos] + [a for a in self.T if self.T[a].get("hot_until", 0) > t0 and a not in self.shadows and a not in pos]
            n = FAST["jup_max_ids"] - len(pos); self.jup_off = (getattr(self, "jup_off", 0) + n) % max(len(rest), 1)
            ids = pos + (rest[self.jup_off:] + rest[:self.jup_off])[:n]
            if ids:
                try:
                    d = await asyncio.to_thread(http_json, f"https://lite-api.jup.ag/price/v3?ids={','.join(ids)}"); RATES["jup_req"].hit()
                    for a, v in (d or {}).items():
                        p = num((v or {}).get("usdPrice")); e = self.T.get(a)
                        if p and e: e["jup"] = (p, now()); e["hist"].append((now(), p, None, None, None, None))
                except urllib.error.HTTPError as ex:
                    ERR[f"jup_{ex.code}"] += 1
                    if ex.code == 429: await asyncio.sleep(10)
                except Exception: ERR["jup_err"] += 1
            await asyncio.sleep(max(0.3, FAST["jup_every_s"] - (now() - t0)))

    def live_price(self, e, max_age_jup=5, max_age_dex=25):
        t = now()
        if e.get("jup") and t - e["jup"][1] <= max_age_jup: return e["jup"][0], "jupiter"
        d = e.get("dex")
        if d and d.get("price") and t - d["ts"] <= max_age_dex: return d["price"], "dexscreener"
        return None, None

    def price_ago(self, e, secs):
        t = now() - secs; best = None
        for x in e["hist"]:
            if x[0] <= t and x[1]: best = x[1]
            elif x[0] > t: break
        return best

    def liq_change_15m(self, e):
        d = e.get("dex")
        if not d or not d.get("liq_usd"): return None
        old = [x for x in e["hist"] if 780 <= now() - x[0] <= 1020 and x[2]]
        return d["liq_usd"] / old[0][2] - 1 if old else None

    # ---------- decisions
    def live_tok(self, e):
        tok = dict(e["tok"]); d = e.get("dex")
        if d and now() - d["ts"] <= 30:
            if d.get("liq_usd") is not None: tok["liquidity"] = min(num(tok.get("liquidity")) or d["liq_usd"], d["liq_usd"])
            gm = num(tok.get("market_cap"))
            if d.get("mcap") and (not gm or 0.33 <= d["mcap"] / gm <= 3): tok["market_cap"] = d["mcap"]   # ignore odd DexScreener pairs
            if d.get("price"): tok["price"] = d["price"]
        return tok

    def pretrigger(self, e):
        d = e.get("dex")
        if not d or now() - d["ts"] > 30: return None, []
        la = self.liq_change_15m(e)
        if la is None and e.get("dv"): la = e["dv"].get("liq_change_15m")
        vr = d.get("vol_ratio"); bs = None if d.get("buys_m5") is None else d["buys_m5"] > (d.get("sells_m5") or 0)
        vol_ok, liq_ok = M.ge(vr, C["hound_vol_ratio"]), M.ge(la, C["hound_liq_add"])
        at, n1 = d.get("avg_trade_h1"), d.get("txns_h1") or 0
        # Orangie (Kevin's 2nd video): "$10 average per trade = volume bots, not real buyers" -> no trigger on bot flow
        bot_flow = at is not None and n1 >= C["botflow_min_txns_h1"] and at < C["botflow_max_avg_usd"]
        trig = bool((vol_ok or liq_ok) and bs and not bot_flow)
        g = "LIVE"
        return trig, [M.chk("live_vol5m_vs_1h_avg", None if vr is None else round(vr, 2), f">={C['hound_vol_ratio']}x (DexScreener, live)", vol_ok, g),
                      M.chk("live_liquidity_add_15m", None if la is None else round(la, 4), f">=+{C['hound_liq_add']:.0%}", liq_ok, g),
                      M.chk("live_buys_gt_sells_5m", None if d.get("buys_m5") is None else f"{d['buys_m5']}/{d.get('sells_m5')}", "buys > sells", bs, g),
                      M.chk("real_flow_not_bots", None if at is None else round(at, 1), f"avg trade >= ${C['botflow_max_avg_usd']:.0f} over the last hour (when >= {C['botflow_min_txns_h1']} trades)", not bot_flow, g),
                      M.chk("live_trigger", trig, "volume spike OR liquidity add, with buy pressure, not bot flow", trig, g)]

    def learned_block(self, e, feats, with_score=False):
        Lr = self.learn; cr = (e.get("tok") or {}).get("creator") or e.get("creator")
        if cr and cr in Lr.get("blocked_creators", {}):
            return f"LEARNED: deployer {cr[:6]}… blocked ({Lr['blocked_creators'][cr].get('why')})"
        bt = Lr.get("blocked_tokens", {}).get(e["a"])
        if bt and bt.get("until", 0) > now(): return f"LEARNED: token blocked until {M.iso(bt['until'])} ({bt.get('why')})"
        for r in Lr.get("rules", []):
            if r.get("status") != "active" or (r["feature"] == "score" and not with_score): continue
            if L.matches(r, feats): return f"LEARNED rule {r['id']}: {r['plain']}"
        return None

    def max_open_eff(self):
        """Open-position cap that fits the money: equity / smallest entry, never above max_open (12)."""
        eq, _ = self.equity()
        return max(1, min(C["max_open"], int(eq // C["position_usd_min"])))

    def entries_open(self):
        return now() < M.datetime.fromisoformat(C["paper_entries_until"]).timestamp()

    async def decide_loop(self):
        while not STOP:
            t0 = now()
            for a, e in list(self.T.items()):
                if e.get("tok") is None or now() - e["feed_ts"] > 900 or a in self.st["positions"]: continue
                if not e.get("dex") or now() - e["dex"]["ts"] > 30: continue
                try: self.evaluate(e)
                except Exception as ex: ERR["eval"] += 1; M.log(f"[fast] eval {a}: {ex}")
            await asyncio.sleep(max(0.2, FAST["decide_every_s"] - (now() - t0)))

    def evaluate(self, e):
        a = e["a"]; ts = int(now()); RATES["evals"].hit(); self.counts["evals"] += 1
        dv = e.get("dv") or {"holder_growth_15m": None, "liq_change_15m": None, "copycat_flag": None, "sm_buyers_window": 0, "kol_buyers_window": 0}
        sig = self.tw(a); dv = {**dv, **{k: v for k, v in sig.items() if k != "tw_wallets"}}
        tok = self.live_tok(e); vc = M.vault_cheap(tok, dv, ts)
        trig, live = self.pretrigger(e)
        if e.get("dex"):
            lo = min((x[1] for x in e["hist"] if x[1] and now() - x[0] <= 60), default=None)
            e["dex"]["rise_1m"] = (e["dex"]["price"] / lo - 1) if (lo and e["dex"].get("price")) else None
        fails = [c for c in vc if not c["pass"]]
        base = {"address": a, "symbol": e["sym"] or tok.get("symbol"), "source": "fast:" + e["src"], "price": num(tok.get("price"))}
        feats = L.features(tok, dv, e.get("dex"), None, ts)
        rules = {"VAULT": vc, "LIVE": live}
        if fails:
            if trig and len(fails) == 1 and fails[0]["name"] in SOFT_VAULT and fails[0]["status"] == "fail":
                self.open_shadow(e, "near_miss", feats, note=fails[0]["name"])
            self.decision({**base, "verdict": "skip", "rules": rules, "reason": M.explain(vc, "VAULT reject")}, e, throttle=True)
            if len(fails) <= 2: self.watch[a] = {**M.watch_item(tok, e["src"], vc + live), "ts": now()}
            return
        blk = self.learned_block(e, feats)
        if blk:
            self.decision({**base, "verdict": "skip", "rules": rules, "reason": blk}, e, throttle=True); return
        if not trig and dv.get("tw_buyers", 0) >= C["tw_min_cluster"]:
            self.open_shadow(e, "wallet_cluster", feats)      # research: would buying on the tracked-wallet cluster alone have worked?
        if not trig:
            self.watch[a] = {**M.watch_item(tok, e["src"], vc + live), "ts": now()}
            self.decision({**base, "verdict": "skip", "rules": rules, "reason": M.explain(live, "safe but no live HOUND trigger")}, e, throttle=True)
            return
        e["hot_until"] = now() + 600
        self.open_shadow(e, "trigger", feats)
        self.watch[a] = {**M.watch_item(tok, e["src"], vc + live), "ts": now(), "triggered": True}
        if not self.entries_open(): return
        cd = self.st["cooldown"].get(a)
        if cd and ts - cd < C["cooldown_hours"] * 3600:
            self.decision({**base, "verdict": "skip", "rules": rules, "reason": f"cooldown: traded within last {C['cooldown_hours']}h"}, e, throttle=True); return
        if len(self.st["positions"]) >= self.max_open_eff() or self.st["cash"] - C["min_cash_reserve"] < C["position_usd_min"]:
            self.decision({**base, "verdict": "skip", "rules": rules, "reason": f"safe + live trigger, but no free cash (cash ${self.st['cash']:.2f}, open {len(self.st['positions'])}); tracked as a shadow trade"}, e, throttle=True)
            return
        if e["deep_pending"] or now() - e["deep_ts"] < FAST["deep_retry_s"]: return
        if RATES["deep"].per_min() >= FAST["deep_checks_per_min"] or self.gw.pending > 8: return
        e["deep_pending"] = True; e["deep_ts"] = now(); RATES["deep"].hit()
        fut = self.gw.submit(2, job_deep, a, e["tok"], dv)
        fut.add_done_callback(lambda f, e=e, dv=dv, live=live, base=base: self.finish_entry(e, dv, live, base, f))

    def finish_entry(self, e, dv, live, base, fut):
        e["deep_pending"] = False
        a = e["a"]; ts = int(now())
        if fut.exception() is not None:
            self.decision({**base, "verdict": "skip", "reason": f"VAULT reject: security/info unreadable ({fut.exception()}) = UNKNOWN"}, e, throttle=True); return
        r = fut.result(); tok = self.live_tok(e)
        vc = M.vault_cheap(tok, dv, ts)
        rules = {"VAULT": vc + r["vd"], "LIVE": live, "HOUND": r["hk"], "SHADOW": r["sh"], "ECHO": r["ek"],
                 "SCORE": {"total": r["score"], "parts": r["parts"], "min_to_buy": C["min_score"]}}
        allc = vc + r["vd"] + r["hk"]; score = r["score"]
        feats = L.features(tok, dv, e.get("dex"), score, ts)
        self.watch[a] = {**M.watch_item(tok, e["src"], allc, score), "ts": now(), "triggered": True}
        if not all(c["pass"] for c in vc + r["vd"]):
            self.decision({**base, "verdict": "skip", "rules": rules, "reason": M.explain(vc + r["vd"], "VAULT reject")}, e); return
        if not r["hk"][3]["pass"] or not r["hk"][2]["pass"]:
            self.decision({**base, "verdict": "skip", "rules": rules, "reason": M.explain([r["hk"][3], r["hk"][2]], "live trigger not confirmed by GMGN HOUND")}, e); return
        if a in self.shadows: self.shadows[a]["kind"] = "deep_pass"; self.shadows[a]["feats"]["score"] = score
        if score < C["min_score"]:
            self.decision({**base, "verdict": "skip", "rules": rules, "reason": f"safe + triggered but score {score:.2f} < {C['min_score']}"}, e); return
        blk = self.learned_block(e, feats, with_score=True)
        if blk:
            self.decision({**base, "verdict": "skip", "rules": rules, "reason": blk}, e); return
        model = self.learn.get("model") or {}; p = L.predict(model, feats) if model.get("status") == "active" else None
        if p is not None:
            rules["MODEL"] = [M.chk("p_win", round(p, 3), f">={model['threshold']:.3f}", p >= model["threshold"], "MODEL")]
            if p < model["threshold"]:
                self.decision({**base, "verdict": "skip", "rules": rules, "reason": f"MODEL gate: win chance {p:.0%} below learned cut-off {model['threshold']:.0%}"}, e); return
        if a in self.st["positions"] or not self.entries_open(): return
        size = M.entry_size(score, self.st["cash"] - C["min_cash_reserve"])
        rt = M.roundtrip_cost(size, {"address": a, "launchpad": (e["tok"] or {}).get("launchpad")}, self.sol,
                              (e.get("dex") or {}).get("liq_usd") or num(tok.get("liquidity")) or 0)
        if rt > C["max_roundtrip_cost"]:
            self.decision({**base, "verdict": "skip", "rules": rules, "reason": f"COST: estimated round trip {rt:.1%} at ${size:.2f} > {C['max_roundtrip_cost']:.0%} (pool too thin)"}, e); return
        if size < C["position_usd_min"] or len(self.st["positions"]) >= self.max_open_eff():
            self.decision({**base, "verdict": "skip", "rules": rules, "reason": f"free cash ${self.st['cash']:.2f} below ${C['position_usd_min']:.0f} minimum entry"}, e); return
        m = M.read_info(r["info"]); lp, src = self.live_price(e)
        price = lp or m["price"] or num(tok.get("price")); d = e.get("dex") or {}
        liq = d.get("liq_usd") or m["liq"] or num(tok.get("liquidity"))
        meta = {"address": a, "launchpad": (e["tok"] or {}).get("launchpad")}
        gm, pf, pr, slip_rate = M.costs(size, meta, self.sol, liq)
        invest = size - gm - pf - pr; fill_px = price * (1 + slip_rate); tokens = invest / fill_px; slip_usd = invest - tokens * price
        st = self.st; st["cash"] -= size; st["fees_paid_total"] += gm + pf + pr + slip_usd
        tid = st["next_trade_id"]; st["next_trade_id"] += 1
        use_dex = bool(d.get("k")) and now() - d.get("ts", 0) < 30
        st["positions"][a] = {"trade_id": tid, "address": a, "symbol": base["symbol"], "opened_at": M.iso(ts), "opened_ts": ts,
            "entry_price": fill_px, "ref_price": price, "tokens": tokens, "orig_tokens": tokens, "tokens_left": tokens, "cost": size,
            "proceeds": 0.0, "fees": gm + pf + pr + slip_usd, "peak": fill_px, "tiers_done": 0, "exit_reasons": [], "tok_meta": meta,
            "last_price": price, "last_liq": liq, "last_check_ts": ts,
            "entry_k": d["k"] if use_dex else m["k"], "last_k": d["k"] if use_dex else m["k"],
            "last_pool": f"dex:{d['pair']}" if use_dex else m["pool"], "dex_pair": d.get("pair"),
            "entry_dev_bal": m["dev_bal"], "entry_dev_status": m["dev_status"], "entry_score": score, "read_failures": 0,
            "rules_version": 3, "engine": "fast", "price_src": src or "gmgn", "feats": feats, "creator": (e["tok"] or {}).get("creator"),
            "p_win": p}
        e["ginfo"] = {**m, "ts": now()}
        M.append_csv(M.FILLS_CSV, M.FILL_HDR, {"ts": M.iso(ts), "trade_id": tid, "address": a, "symbol": base["symbol"], "side": "buy",
            "reason": f"fast vault+live hound score={score}", "price": fill_px, "tokens": tokens, "notional_usd": size, "gmgn_fee_usd": round(gm, 6),
            "pump_fee_usd": round(pf, 6), "priority_fee_usd": round(pr, 6), "slippage_usd": round(slip_usd, 6),
            "cash_delta_usd": -size, "cash_after": round(st["cash"], 6)})
        self.decision({**base, "verdict": "buy", "price": fill_px, "rules": rules,
            "reason": f"PAPER BUY ${size:.2f} (confidence-sized ${C['position_usd_min']:.0f}-${C['position_usd_max']:.0f}): VAULT passed, live trigger "
                      f"(vol {d.get('vol_ratio') or 0:.1f}x) confirmed by GMGN HOUND (vol {r['ratio'] or 0:.1f}x), score {score:.2f}"
                      + (f", model win chance {p:.0%}" if p is not None else "") + f"; price from {src or 'GMGN'}; entry costs ${gm + pf + pr + slip_usd:.3f}; hard stop -25%"})
        self.counts["buys"] += 1; self.dirty = True; self.save_state(); self.equity_row("fast_entry")

    # ---------- positions
    async def position_loop(self):
        while not STOP:
            t0 = now()
            for a in list(self.st["positions"]):
                try: await self.manage(a)
                except Exception as ex: ERR["manage"] += 1; M.log(f"[fast] manage {a}: {ex}\n{traceback.format_exc()}")
            try: self.manage_shadows()
            except Exception as ex: ERR["shadow"] += 1; M.log(f"[fast] shadows: {ex}")
            if self.wb is not None and t0 - getattr(self, "_follow_ts", 0) >= 5:
                self._follow_ts = t0
                try: self.wb.update_follows(lambda tok: self.live_price(self.T[tok], 10, 60)[0] if tok in self.T else None)
                except Exception as ex: ERR["follows"] += 1; M.log(f"[fast] follows: {ex}")
            await asyncio.sleep(max(0.2, 1.0 - (now() - t0)))

    async def manage(self, a):
        pos = self.st["positions"][a]; e = self.track(a, pos.get("symbol"), "position"); t = now()
        if (not e["ginfo_pending"]) and (not e.get("ginfo") or t - e["ginfo"]["ts"] >= FAST["dev_check_every_s"]):
            e["ginfo_pending"] = True; fut = self.gw.submit(1, job_info, a)
            def done(f, e=e):
                e["ginfo_pending"] = False
                if f.exception() is None and f.result(): e["ginfo"] = {**f.result(), "ts": now()}
            fut.add_done_callback(done)
        price, src = self.live_price(e)
        d = e.get("dex"); gi = e.get("ginfo") or {}
        if price is None and gi.get("price") and t - gi.get("ts", 0) <= 75: price, src = gi["price"], "gmgn"
        info = None
        if price is not None:
            if d and d.get("k") and t - d["ts"] <= 30 and (not pos.get("dex_pair") or d["pair"] == pos.get("dex_pair")):
                pool = {"base_reserve": d["base"], "quote_reserve": d["quote"], "pool_address": f"dex:{d['pair']}"}; liq = d["liq_usd"]
                if not pos.get("dex_pair"): pos["dex_pair"] = d["pair"]
            elif gi.get("k") and t - gi.get("ts", 0) <= 120:
                pool = {"base_reserve": gi["k"], "quote_reserve": 1.0, "pool_address": gi.get("pool")}; liq = gi.get("liq")
            else: pool = None; liq = None
            if pool is not None:
                info = {"price": {"price": price, "price_1m": self.price_ago(e, 60), "volume_1m": gi.get("vol_1m") if t - gi.get("ts", 0) <= 90 else None,
                                  "volume_5m": gi.get("vol_5m")},
                        "liquidity": liq, "pool": pool,
                        "dev": {"creator_token_balance": gi.get("dev_bal"), "creator_token_status": gi.get("dev_status")},
                        "tw_sellers": self.tw(a).get("tw_sellers") if self.wb is not None else None}
        if info is None:      # brief gap: wait; then count at most one failed read per 45 s (2 in a row -> ALARM close)
            if t - self.started < 60 or t - pos.get("last_check_ts", 0) < 45 or t - pos.get("_last_fail_ts", 0) < 45: return
            pos["_last_fail_ts"] = t
        if info is not None and t - pos.get("_last_eval", 0) < 0.9: return
        pos["_last_eval"] = t
        source = "cycle" if t - pos.get("_last_hold_log", 0) >= 60 else "monitor"
        if source == "cycle": pos["_last_hold_log"] = t
        class Api:
            def info(self_, addr):
                if info is None: raise RuntimeError("no fresh live data from Jupiter/DexScreener/GMGN")
                return info
        M.CYCLE_ID = f"fast{int(t // 60)}"
        if info is not None: pos["price_src"] = src
        closed = M.manage_position(self.st, Api(), a, self.sol, int(t), source)
        self.dirty = True
        if closed: await self.on_closed(pos)

    async def on_closed(self, pos):
        self.counts["closes"] += 1; self.save_state(); self.equity_row("fast_exit")
        pnl = pos["proceeds"] - pos["cost"]
        trade = {"trade_id": pos["trade_id"], "symbol": pos["symbol"], "address": pos["address"], "pnl_usd": pnl,
                 "pnl_pct": pnl / pos["cost"], "exit_reasons": "|".join(pos["exit_reasons"])}
        feats = pos.get("feats") or {}
        async with self.learn_lock:
            def work():
                c = L.conn()
                L.record(c, "real", 1, pos["address"], pos["symbol"], pos.get("creator"), pos.get("opened_ts"), int(now()),
                         pnl / pos["cost"], pnl, trade["exit_reasons"], feats)
                pm = L.postmortem(self.learn, c, trade, feats, pos.get("creator")); c.close(); L.save(self.learn); return pm
            pm = await asyncio.to_thread(work)
        self.decision({"address": pos["address"], "symbol": pos["symbol"], "verdict": "note", "source": "learning",
                       "reason": f"POST-MORTEM trade #{pos['trade_id']} ({pnl:+.2f}): {pm['lesson']}"})

    # ---------- shadow book (research: every safe+triggered candidate, same exits and costs, no cash)
    def open_shadow(self, e, kind, feats, note=None):
        a = e["a"]
        if a in self.shadows or len(self.shadows) >= FAST["max_shadows"]: return
        if now() - self.shadow_closed_at.get(a, 0) < FAST["shadow_reopen_s"]: return
        price, src = self.live_price(e); d = e.get("dex") or {}
        if not price or not d.get("liq_usd"): return
        meta = {"address": a, "launchpad": (e.get("tok") or {}).get("launchpad")}; size = FAST["shadow_cost"]
        gm, pf, pr, slip = M.costs(size, meta, self.sol, d["liq_usd"])
        fill = price * (1 + slip); tokens = (size - gm - pf - pr) / fill
        f = dict(feats)
        if note: f["_near_miss"] = note
        self.shadows[a] = {"a": a, "sym": e["sym"], "kind": kind, "opened": int(now()), "entry": fill, "peak": fill, "tiers": 0,
                           "orig": tokens, "left": tokens, "proceeds": 0.0, "cost": size, "meta": meta, "feats": f,
                           "creator": (e.get("tok") or {}).get("creator"), "pair": d.get("pair"), "k0": d.get("k"), "exits": []}
        e["hot_until"] = now() + 600; self.counts[f"shadow_open_{kind}"] += 1

    def manage_shadows(self):
        t = now(); tiers = C["cashout_tiers"]
        for a in list(self.shadows):
            s = self.shadows[a]; e = self.T.get(a) or self.track(a, s["sym"], "shadow")
            price, _ = self.live_price(e, 6, 30)
            if price is None:
                if t - s.get("last_ok", s["opened"]) > 600: self.close_shadow(a, s.get("last_px", s["entry"]) * 0.95, "unreadable")
                continue
            s["last_ok"] = t; s["last_px"] = price; s["peak"] = max(s["peak"], price); d = e.get("dex") or {}
            liq = d.get("liq_usd") or 1.0
            def sell(n, px, why, stop=False):
                n = min(n, s["left"]); gross = n * px; gm, pf, pr, sl = M.costs(gross, s["meta"], self.sol, liq, stop)
                s["left"] -= n; s["proceeds"] += max(gross * (1 - sl) - gm - pf - pr, 0); s["exits"].append(why)
            k = d.get("k") if d.get("pair") == s.get("pair") and t - d.get("ts", 0) < 30 else None
            if k and s.get("k0") and 1 - math.sqrt(k / s["k0"]) >= C["alarm_liq_drop"]:
                sell(s["left"], price, "alarm_liquidity_pulled", True)
            elif self.wb is not None and self.tw(a).get("tw_sellers", 0) >= C["alarm_tw_sellers"]:
                sell(s["left"], price, "alarm_tracked_wallets_selling", True)
            else:
                e0 = s["entry"]; stop = e0 * (1 + C["stop_loss"]) if s["tiers"] == 0 else max(e0, s["peak"] * (1 - C["trail_drawdown"]))
                if price <= stop: sell(s["left"], price, "hard_stop" if s["tiers"] == 0 else "trail_stop", True)
                else:
                    while s["tiers"] < len(tiers) and price >= e0 * (1 + tiers[s["tiers"]]) and s["left"] > 0:
                        sell(s["orig"] / len(tiers) if s["tiers"] < len(tiers) - 1 else s["left"], price, f"tier{s['tiers'] + 1}"); s["tiers"] += 1
                    if s["left"] > 0 and s["tiers"] == 0 and C.get("dead_money_min") and t - s["opened"] >= C["dead_money_min"] * 60 \
                            and price / e0 - 1 < C["dead_money_gain"]:
                        sell(s["left"], price, "dead_money_exit")
                    if s["left"] > 0 and t - s["opened"] >= C["max_hold_hours"] * 3600: sell(s["left"], price, "time_exit")
            if s["left"] <= s["orig"] * 1e-9: self.close_shadow(a, None, None)

    def close_shadow(self, a, px, why):
        s = self.shadows.pop(a)
        if px is not None:
            s["proceeds"] += s["left"] * px * 0.9; s["left"] = 0; s["exits"].append(why)
        pnl = s["proceeds"] - s["cost"]; self.shadow_closed_at[a] = now(); self.counts[f"shadow_closed_{s['kind']}"] += 1
        self.counts["shadow_wins"] += int(pnl > 0)
        try: L.record(self.adb, s["kind"], 0, a, s["sym"], s.get("creator"), s["opened"], int(now()), pnl / s["cost"], pnl, "|".join(s["exits"]), s["feats"])
        except Exception as ex: M.log(f"[fast] shadow record failed: {ex}")

    # ---------- persistence + publishing
    def save_state(self):
        clean = {k: v for k, v in self.st.items()}
        clean["positions"] = {a: {k: v for k, v in p.items() if not k.startswith("_")} for a, p in self.st["positions"].items()}
        M.save_state(clean); self.dirty = False

    def equity(self):
        pv = M.position_value_net(self.st, self.sol); return self.st["cash"] + pv, pv

    def equity_row(self, note):
        eq, pv = self.equity()
        n = sum(1 for _ in open(M.TRADES_CSV)) - 1 if os.path.exists(M.TRADES_CSV) else 0
        M.append_csv(M.EQUITY_CSV, M.EQUITY_HDR, {"ts": M.iso(), "cash": round(self.st["cash"], 6), "positions_value_net": round(pv, 6),
            "equity": round(eq, 6), "open_positions": len(self.st["positions"]), "closed_trades": n, "api_calls": int(RATES["gmgn"].per_min()), "note": note})

    def engine_stats(self):
        tracked = len(self.T); fresh = sum(1 for e in self.T.values() if e.get("dex") and now() - e["dex"]["ts"] < 20)
        return {"engine": "fast-realtime", "uptime_s": int(now() - self.started), "tokens_tracked": tracked, "tokens_fresh_20s": fresh,
                "with_gmgn_safety_data": sum(1 for e in self.T.values() if e.get("tok") and now() - e["feed_ts"] < 900),
                "dex_requests_per_min": round(RATES["dex_req"].per_min()), "token_updates_per_min": round(RATES["dex_tok"].per_min()),
                "jupiter_requests_per_min": round(RATES["jup_req"].per_min()), "gmgn_calls_per_min": round(RATES["gmgn"].per_min()),
                "evaluations_per_min": round(RATES["evals"].per_min()), "decisions_logged_per_min": round(RATES["decisions"].per_min()),
                "ws_events_per_min": round(RATES["ws_events"].per_min()), "ws_last_event_age_s": None if not self.ws_last else round(now() - self.ws_last),
                "deep_checks_per_min": round(RATES["deep"].per_min()), "gmgn_queue": self.gw.pending, "gmgn_key": KEY_KIND,
                "shadows_open": len(self.shadows), "counts": dict(self.counts), "errors": dict(ERR),
                "wallets_tracked": sum(1 for w in self.wb.W.values() if w.get("status") == "tracked") if self.wb is not None else None,
                "wallets_seen": len(self.wb.W) if self.wb is not None else None, "follow_tests_open": len(self.wb.follows) if self.wb is not None else None,
                "mqtt_connected": [b for b, c in self.mq if c.is_connected()], "decide_every_s": FAST["decide_every_s"],
                "publish_every_s": FAST["publish_every_s"]}

    def write_status(self):
        eq, pv = self.equity()
        n = sum(1 for _ in open(M.TRADES_CSV)) - 1 if os.path.exists(M.TRADES_CSV) else 0
        ls = getattr(self, "last_slow", {})
        M.atomic_write(M.STATUS, json.dumps({"updated_at": M.iso(), "mode": "PAPER", "cycle": self.st["cycles"], "note": "ok (fast engine)",
            "api_calls": int(RATES["gmgn"].per_min()), "tokens_seen": len(self.T), "new_tokens": ls.get("new"), "outcomes_labeled": ls.get("labeled"),
            "sol_usd": self.sol, "equity": round(eq, 4), "cash": round(self.st["cash"], 4), "open_positions": len(self.st["positions"]),
            "closed_trades": n, "start_bankroll": M.contributed(self.st), "initial_bankroll": self.st.get("initial_bankroll", M.contributed(self.st)),
            "deposits": self.st.get("deposits", []), "bankroll_text": M.bankroll_text(self.st), "engine": self.engine_stats()}, indent=1, default=str))

    def write_watchlist(self):
        t = now(); items = [w for a, w in self.watch.items() if t - w["ts"] < 600]
        for a in [a for a, w in self.watch.items() if t - w["ts"] >= 600]: del self.watch[a]
        items.sort(key=lambda w: (-(w.get("triggered") or 0), -(w["score"] or 0), -w["pass_ratio"], -(w["liquidity"] or 0)))
        for w in items:
            e = self.T.get(w["address"]); lp = self.live_price(e)[0] if e else None
            if lp: w["price"] = lp
            d = (e or {}).get("dex") or {}
            if d.get("chg_m5") is not None: w["chg_5m"] = d["chg_m5"]
        out = [{k: v for k, v in w.items() if k != "ts"} for w in items[:25]]
        M.atomic_write(M.WATCHLIST, json.dumps({"updated_at": M.iso(), "count": len(out), "items": out}, indent=1, default=str))
        return out

    async def persist_loop(self):
        last_w = last_t = last_eq = 0
        while not STOP:
            t = now()
            try:
                try: mt = os.path.getmtime(M.DEPOSITS_FILE)
                except OSError: mt = 0
                if mt != getattr(self, "dep_mtime", None):
                    self.dep_mtime = mt
                    for d in M.apply_deposits(self.st):
                        self.dirty = True
                        self.decision({"address": None, "symbol": "DEPOSIT", "verdict": "note", "source": "account",
                                       "reason": f"DEPOSIT +${d['amount_usd']:.2f} virtual cash ({d.get('note') or d['id']}). Cash now ${self.st['cash']:.2f}; "
                                                 f"P&L is now measured against ${self.st['start_bankroll']:.2f} put in, so this is not profit."})
                if self.dirty: self.save_state()
                self.write_status()
                if t - last_w >= 10: last_w = t; self.write_watchlist()
                if t - last_t >= 15:
                    last_t = t
                    if self.tick_buf:
                        self.adb.executemany("INSERT INTO ticks VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", self.tick_buf); self.tick_buf = []
                    if self.ev_buf:
                        self.adb.executemany("INSERT INTO stream_events VALUES(?,?,?,?,?,?,?)", self.ev_buf); self.ev_buf = []
                    self.adb.commit()
                    M.atomic_write(SHADOWS_FILE, json.dumps({"open": self.shadows, "closed_at": {a: v for a, v in self.shadow_closed_at.items() if t - v < 86400}}, default=str))
                if t - last_eq >= FAST["equity_row_every_s"]: last_eq = t; self.equity_row("fast")
                if self.wb is not None and t - getattr(self, "_wb_saved", 0) >= 60:
                    self._wb_saved = t; self.wb.save_db(); self.wb_summary = self.wb.write_json()
            except Exception as ex:
                ERR["persist"] += 1; M.log(f"[fast] persist: {ex}")
            await asyncio.sleep(5)

    async def learn_loop(self):
        await asyncio.sleep(120)
        while not STOP:
            try:
                async with self.learn_lock:
                    self.learn = await asyncio.to_thread(L.retrain, self.learn)
                st = self.learn.get("stats", {}); md = self.learn.get("model") or {}
                M.log(f"[fast] learning retrained: shadow trades {st.get('shadow_trades')}, rules active {st.get('rules_active')}, model {md.get('status')}")
            except Exception as ex:
                ERR["learn"] += 1; M.log(f"[fast] learn: {ex}\n{traceback.format_exc()}")
            await asyncio.sleep(FAST["retrain_every_s"])

    # ---- live tracker over MQTT (public brokers; data is practice-money only)
    def mqtt_start(self):
        try: import paho.mqtt.client as mqtt
        except Exception as e: M.log(f"[fast] paho-mqtt missing, live tracker off: {e}"); return
        for host, port, path in FAST["mqtt_brokers"]:
            try:
                c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, transport="websockets", client_id=f"mcl-pub-{os.getpid()}-{port}")
                c.ws_set_options(path=path); c.tls_set(cert_reqs=ssl.CERT_REQUIRED); c.reconnect_delay_set(1, 30)
                c.connect_async(host, port, 30); c.loop_start(); self.mq.append((host, c))
            except Exception as e: M.log(f"[fast] mqtt {host} failed: {e}")

    def live_payload(self):
        import server as S
        eq, pv = self.equity(); st = self.st; start = st.get("start_bankroll", 20.0)
        gross_tot = sum(p["tokens_left"] * p.get("last_price", p["entry_price"]) for p in st["positions"].values())
        pos = []
        for p in st["positions"].values():
            e = p["entry_price"]; last = p.get("last_price", e); gross = p["tokens_left"] * last
            value = gross * (pv / gross_tot) if gross_tot > 0 else gross
            pnl = value + p.get("proceeds", 0) - p["cost"]; done = int(p.get("tiers_done") or 0); tiers = C["cashout_tiers"]
            stop = max(p["peak"] * (1 - C["trail_drawdown"]), e) if done else e * (1 + C["stop_loss"])
            pos.append({"symbol": p.get("symbol"), "address": p["address"], "trade_id": p["trade_id"], "entry_price": e, "current_price": last,
                        "size_usd": p["cost"], "value_usd": value, "proceeds_usd": p.get("proceeds", 0), "pnl_usd": pnl, "pnl_pct": pnl / p["cost"] * 100,
                        "price_change_pct": (last / e - 1) * 100, "stop": stop, "take_profit": e * (1 + tiers[done]) if done < len(tiers) else None,
                        "target_label": f"Tier {done + 1} +{tiers[done] * 100:.0f}%" if done < len(tiers) else "All tiers hit",
                        "stop_label": "Trail stop" if done else f"Stop {C['stop_loss'] * 100:.0f}%", "tiers_done": done, "tp1_done": done > 0,
                        "high": p["peak"], "fees": p.get("fees"), "opened": p.get("opened_ts"), "liquidity": p.get("last_liq"),
                        "last_check": p.get("last_check_ts"), "exit_reasons": p.get("exit_reasons") or [], "price_src": p.get("price_src")})
        agg = S.DecisionAgg()
        new = [d for d in self.recent_dec if d.get("_seq", 0) > self.pub_sent]
        self.pub_sent = max([d.get("_seq", 0) for d in self.recent_dec] + [self.pub_sent])
        for d in new[-20:]: agg.add(d)
        decs = agg.recent_merged()
        for d in decs: d["filters"] = [{k: f.get(k) for k in ("group", "name", "value", "rule", "status", "pass")} for f in d.get("filters", []) if not f.get("pass")][:5]
        Lr = self.learn
        return {"t": now(), "seq": self.pub_seq, "start_bankroll": start,
                "rules": {"size_min": C["position_usd_min"], "size_max": C["position_usd_max"], "max_open": self.max_open_eff(), "max_open_cfg": C["max_open"], "dead_money_min": C["dead_money_min"], "min_liquidity": C["min_liquidity"],
                          "stop_loss": C["stop_loss"], "tiers": C["cashout_tiers"], "cooldown_hours": C["cooldown_hours"]}, "initial_bankroll": st.get("initial_bankroll", start),
                "deposits": [{k: x.get(k) for k in ("amount_usd", "label", "applied_at")} for x in st.get("deposits", [])], "account": {"cash": st["cash"], "equity": eq, "open_value": pv if pos else None,
                "fees_paid": st.get("fees_paid_total"), "pnl_total": eq - start, "multiple": eq / start,
                "progress": max(0.0, min(1.0, (eq - start) / (1000 - start)))},
                "positions": pos, "decisions": decs, "watchlist": self.watch_compact() if self.pub_seq % 3 == 1 else [], "engine": self.engine_stats(),
                "wallets": self.wallets_compact() if self.pub_seq % 3 == 2 else None,
                "shadow": {"open": len(self.shadows), "closed": sum(v for k, v in self.counts.items() if k.startswith("shadow_closed")),
                           "wins": self.counts.get("shadow_wins", 0)},
                "learning": {"stats": Lr.get("stats"), "rules": [{k: r.get(k) for k in ("id", "plain", "status", "source")} for r in Lr.get("rules", [])][-15:],
                             "postmortems": (Lr.get("postmortems") or [])[:5],
                             "model": {k: (Lr.get("model") or {}).get(k) for k in ("status", "auc_test", "n", "why", "top_factors")}}}

    def wallets_compact(self):
        s = getattr(self, "wb_summary", None)
        if not s: return None
        return {**{k: s.get(k) for k in ("updated_at", "counts", "wallets_seen", "follow_tests", "stats_checked", "rules", "changes")},
                "clusters": (s.get("clusters") or [])[:6],
                "wallets": [{k: w.get(k) for k in ("addr", "kind", "name", "status", "score", "why", "follow_n", "follow_wins", "hit_rate",
                             "own_closes", "own_close_wins", "g_winrate", "g_pnl_7d", "recent", "last_seen")} for w in (s.get("wallets") or [])[:15]]}

    def watch_compact(self):
        t = now(); items = [w for w in self.watch.values() if t - w["ts"] < 600]
        items.sort(key=lambda w: (-(w.get("triggered") or 0), -(w["score"] or 0), -w["pass_ratio"], -(w["liquidity"] or 0)))
        out = []
        for w in items[:20]:
            e = self.T.get(w["address"]) or {}; d = e.get("dex") or {}; lp = self.live_price(e)[0] if e else None
            out.append({"symbol": w["symbol"], "address": w["address"], "score": w["score"], "passed": w["passed"], "total": w["total"],
                        "pass_ratio": w["pass_ratio"], "price": lp or w["price"], "mcap": d.get("mcap") or w["market_cap"],
                        "liquidity": d.get("liq_usd") or w["liquidity"], "holders": w["holders"], "chg_5m": d.get("chg_m5", w["chg_5m"]),
                        "change": d.get("chg_h1", w["chg_1h"]), "top10": w["top10"], "failed": w["failing"][:4], "source": w["source"],
                        "triggered": bool(w.get("triggered"))})
        return out

    async def publish_loop(self):
        self.mqtt_start()
        while not STOP:
            t0 = now()
            try:
                self.pub_seq += 1; body = json.dumps(self.live_payload(), separators=(",", ":"), default=str)
                for host, c in self.mq:
                    if c.is_connected(): c.publish(FAST["mqtt_topic"] + "/live", body, qos=0, retain=True)
                if self.pub_seq % 10 == 1: M.atomic_write(LIVE_FILE, body)
                self.counts["published"] += 1; self.last_payload_bytes = len(body)
            except Exception as ex:
                ERR["publish"] += 1; M.log(f"[fast] publish: {ex}\n{traceback.format_exc()}")
            await asyncio.sleep(max(0.5, FAST["publish_every_s"] - (now() - t0)))

    async def run(self):
        self.gw = GmgnWorker(self.loop); self.gw.start()
        M.log(f"[fast] engine start: {len(self.st['positions'])} open positions, {len(self.shadows)} shadows, cash ${self.st['cash']:.2f}")
        tasks = [self.gmgn_loop(), self.ws_loop(), self.discovery_loop(), self.jup_loop(), self.decide_loop(), self.position_loop(),
                 self.persist_loop(), self.publish_loop(), self.learn_loop()] + [self.dex_worker(i) for i in range(FAST["dex_workers"])]
        if self.b2 is not None: tasks += self.b2.tasks(FAST["mqtt_topic"])     # guarded: a bot2 crash never stops bot1
        self.tasks = [asyncio.ensure_future(t) for t in tasks]
        while not STOP:
            await asyncio.sleep(1)
            for t in self.tasks:
                if t.done() and t.exception(): M.log(f"[fast] task crashed: {t.exception()!r}"); raise t.exception()
        self.save_state(); self.write_status(); self.write_watchlist()
        if self.wb is not None:
            try: self.wb.save_db(); self.wb.write_json()
            except Exception as ex: M.log(f"[fast] wallet book save: {ex}")
        if self.tick_buf: self.adb.executemany("INSERT INTO ticks VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", self.tick_buf)
        if self.ev_buf: self.adb.executemany("INSERT INTO stream_events VALUES(?,?,?,?,?,?,?)", self.ev_buf)
        self.adb.commit()
        M.atomic_write(SHADOWS_FILE, json.dumps({"open": self.shadows, "closed_at": self.shadow_closed_at}, default=str))
        if self.b2 is not None: self.b2.shutdown()
        for h, c in self.mq: c.loop_stop()
        M.log("[fast] engine stopped cleanly")

def predictor_code_version():
    import glob, hashlib
    h = hashlib.sha1()
    for p in sorted(glob.glob(os.path.join(BOT, "predictor", "*.py"))):
        with open(p, "rb") as fh: h.update(fh.read())
    return h.hexdigest()[:12]

def restart_stale_predictor():
    """A running bot3 keeps its old code forever (detached, holds its lock). If its code version (written by
    predictor/run.py at start; missing = older build) differs from the code on disk, SIGTERM it and wait for
    the lock so the spawn below starts the new code. Never touches bot1/bot2."""
    st = os.path.join(BOT, "bot3"); lockp = os.path.join(st, ".run.lock")
    try: pid = int(open(lockp).read().strip() or 0)
    except Exception: pid = 0
    if not pid:   # older run.py opened the lock with "w", so a duplicate spawn wiped the pid: find it in /proc
        for d in os.listdir("/proc"):
            if not d.isdigit() or int(d) == os.getpid(): continue
            try: cmd = open(f"/proc/{d}/cmdline", "rb").read().replace(b"\0", b" ")
            except Exception: continue
            if b"predictor/run.py" in cmd: pid = int(d); break
    if not pid: return
    try: os.kill(pid, 0)
    except Exception: return
    try: running = open(os.path.join(st, ".code_version")).read().strip()
    except Exception: running = None
    if running == predictor_code_version(): return
    M.log(f"[fast] bot3 predictor pid {pid} runs old code ({running}) -> restarting it")
    import fcntl, signal as _sig
    try: os.kill(pid, _sig.SIGTERM)
    except Exception: return
    fh = open(lockp, "a")
    for _ in range(90):
        try: fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB); fcntl.flock(fh, fcntl.LOCK_UN); break
        except BlockingIOError: time.sleep(1)
    else:
        try: os.kill(pid, _sig.SIGKILL); time.sleep(2)
        except Exception: pass
    fh.close()

def ensure_predictor():
    """Spawn bot3 if it isn't already running. Failures never affect this engine.
    The child takes an exclusive lock and exits 0 if a predictor is already up (including one
    the runner started). Detached so a later restart of this engine doesn't kill it."""
    try:
        os.makedirs(os.path.join(BOT, "logs"), exist_ok=True)
        os.makedirs(os.path.join(BOT, "bot3"), exist_ok=True)
        restart_stale_predictor()
        subprocess.Popen([sys.executable, "-u", os.path.join(BOT, "predictor", "run.py")], cwd=BOT,
                         stdout=open(os.path.join(BOT, "logs", "predictor.out"), "a"),
                         stderr=subprocess.STDOUT, start_new_session=True)
        M.log("[fast] predictor spawn requested (no-op if already running)")
    except Exception as e:
        M.log(f"[fast] predictor spawn failed (bot1 continues): {e}")

def main():
    global STOP
    def stop(*_):
        global STOP; STOP = True
    signal.signal(signal.SIGTERM, stop); signal.signal(signal.SIGINT, stop)
    import fcntl
    legacy = M.acquire_lock(wait_s=120)        # wait for any legacy cycle/monitor to finish (the runner stops starting them)
    if legacy is None: M.log("[fast] legacy cycle still holds the lock; exiting"); sys.exit(3)
    legacy.close()
    lockfh = open(os.path.join(M.STATE_DIR, ".fast.lock"), "w")
    try: fcntl.flock(lockfh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError: M.log("[fast] another fast engine is running; exiting"); sys.exit(3)
    try:
        ensure_predictor()
        loop = asyncio.new_event_loop(); asyncio.set_event_loop(loop)
        loop.run_until_complete(Engine().run())
    finally: lockfh.close()

if __name__ == "__main__":
    main()
