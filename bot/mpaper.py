#!/usr/bin/env python3
"""
Memecoin PAPER trader + data collector (GMGN read-only demo key).
PAPER ONLY: this file contains no swap/order code and never touches a wallet.

Usage:
  python3 mpaper.py cycle      # one scheduler cycle (collect + paper trade + label outcomes)
  python3 mpaper.py summary    # print paper-trading summary
  python3 mpaper.py datastats  # print collector dataset stats
"""
import csv, fcntl, hashlib, json, math, os, sqlite3, sys, time, traceback, urllib.error, urllib.parse, urllib.request, uuid
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.abspath(__file__))
STATE_DIR = os.path.join(ROOT, "state")
DATA_DIR = os.path.join(ROOT, "data")
LOG_DIR = os.path.join(ROOT, "logs")
for d in (STATE_DIR, DATA_DIR, LOG_DIR):
    os.makedirs(d, exist_ok=True)

STATE_FILE = os.path.join(STATE_DIR, "state.json")
FILLS_CSV = os.path.join(STATE_DIR, "fills.csv")
TRADES_CSV = os.path.join(STATE_DIR, "trades.csv")
EQUITY_CSV = os.path.join(STATE_DIR, "equity.csv")
DECISIONS = os.path.join(ROOT, "decisions.jsonl")
WATCHLIST = os.path.join(ROOT, "watchlist.json")
STATUS = os.path.join(ROOT, "status.json")
DB = os.path.join(DATA_DIR, "collector.db")
LOG = os.path.join(LOG_DIR, "bot.log")
LOCK = os.path.join(STATE_DIR, ".cycle.lock")
DEPOSITS_FILE = os.path.join(ROOT, "deposits.json")      # tracked in git: approved virtual-cash top-ups, each applied once (by id)
DEPOSITS_CSV = os.path.join(STATE_DIR, "deposits.csv")

API = "https://openapi.gmgn.ai"
DEMO_KEY = "gmgn_solbscbaseethmonadtron"   # GMGN's PUBLIC read-only demo key (from gmgn-skills README)
SOL_MINT = "So11111111111111111111111111111111111111112"

# ---------------- configuration (all documented in README) ----------------
CFG = {
    "start_bankroll": 20.0,
    "position_usd": 8.0,          # legacy/base size (= position_usd_min); kept for older readers
    # confidence sizing (Kevin, Nov 29): $5 at min_score (0.40) rising linearly to $10 at score >= 0.80,
    # all buy costs included, capped at free cash; skip if under $5. Existing positions are untouched.
    "position_usd_min": 8.0, "position_usd_max": 15.0, "size_full_score": 0.80,   # Kevin, Nov 30 1:16 AM CT: $8 -> $15
    "max_open": 12,               # Kevin, Nov 30: up to 12 open, still limited by free cash (skip if < $8 free)
    "min_cash_reserve": 0.0,
    "cooldown_hours": 2,          # don't re-buy the same token within this window (losers are blocked 72h by learn.py)
    "paper_entries_until": "2026-12-07T01:15:00+00:00",   # one-week run (Sun Dec 6, 7:15 PM CST); exits still managed after
    # VAULT (strict gate; unknown/missing = reject)
    "vault_max_top10": 0.25, "vault_max_dev": 0.05, "vault_max_bundler": 0.05, "vault_min_lp_locked": 0.90,
    "max_insider": 0.10, "max_sniper": 0.05, "max_rug_ratio": 0.30, "max_tax": 0.05,
    "min_liquidity": 30000, "min_mcap": 30000, "max_mcap": 5_000_000, "min_holders": 300, "min_age_min": 30,
    # ^ Nov 30 decline fix: min_liquidity $15k -> $30k (backtest: better net P&L after costs in both time halves)
    "copycat_lookback_days": 7, "copycat_mcap_mult": 2.0,
    # HOUND (entry trigger)
    "hound_vol_ratio": 3.0,       # 5m volume >= 3x the average 5m volume of the last hour
    "hound_liq_add": 0.10,        # or liquidity +10% vs ~15 min ago (our own snapshots)
    # SHADOW (bonus only)
    "shadow_min_wallets": 3, "shadow_window_min": 10, "shadow_exclude_tags": ["arbitrager"],
    # TRACKED WALLETS (StalkChain-style, Kevin Nov 30; free GMGN feeds + our own follow tests; see wallets.py)
    "tw_window_min": 15, "tw_min_cluster": 2, "tw_promote_score": 60, "tw_demote_hit": 0.35, "tw_demote_min_n": 8,
    "tw_follow_tp": 0.25, "tw_follow_sl": -0.25, "tw_follow_hours": 2, "tw_follow_flat_win": 0.05,
    "tw_max_trades_7d": 3000, "tw_stats_refresh_h": 24, "tw_stats_every_s": 60,
    "shadow_bonus_tracked": 0.35,
    # Orangie video (Kevin Nov 30): tiny average trade size = volume bots (his example: ~$10/trade over 2.7K trades)
    "botflow_max_avg_usd": 12.0, "botflow_min_txns_h1": 300,   # SHADOW score when >= tw_min_cluster tracked wallets bought (vs 0.25 for the plain 3-wallet cluster)
    # ECHO (bonus only, capped)
    "echo_max_share": 0.15,
    "min_score": 0.40,
    "max_deep_checks_per_cycle": 4,  # security+info calls (2 each)
    # CASHOUT
    "stop_loss": -0.25, "cashout_tiers": [0.25, 0.60, 1.20], "trail_drawdown": 0.20, "max_hold_hours": 6,
    # Nov 30 decline fix: dead money. If no take-profit tier hit and not at least +10% after 60 min -> exit (frees cash).
    # Backtest (tools/backtest_rules.py): better net P&L than the 6 h hold in both time halves, on bot entries and on replayed triggers.
    "dead_money_min": 60, "dead_money_gain": 0.10,
    # Estimated round-trip cost (fees + priority + slippage at our size vs pool liquidity) must stay under this.
    # The fee model alone is ~7.5-8% round trip at $8-$15 (GMGN 1% + pump 1% + 1% base slippage each way + priority fee),
    # so a 4% cap would block every trade; this only blocks thin-pool entries where price impact adds a lot on top.
    "max_roundtrip_cost": 0.10,
    # ALARM
    "alarm_liq_drop": 0.02, "alarm_fast_drop": 0.10, "alarm_unreadable_reads": 2, "alarm_unreadable_haircut": 0.05,
    "alarm_tw_sellers": 2,        # ALARM: >= 2 tracked wallets closed out of a coin we hold within tw_window_min
    "monitor_interval_s": 20,
    # costs
    "gmgn_fee": 0.01, "pump_fee": 0.01, "priority_sol": 0.001,
    "slip_base": 0.01, "slip_stop_extra": 0.02, "slip_impact_mult": 2.0,
    # API budget / housekeeping
    "decisions_max_mb": 25,
    "call_spacing_s": 1.3, "max_calls_per_cycle": 50,
    "outcome_calls_per_cycle": 28, "newcreation_label_sample": 0.15,
}

# --------------------------------- utils ----------------------------------
def now(): return int(time.time())
def iso(ts=None): return datetime.fromtimestamp(ts or time.time(), timezone.utc).isoformat(timespec="seconds")
def f(x, d=0.0):
    try:
        if x is None or x == "": return d
        v = float(x)
        return v if math.isfinite(v) else d
    except Exception: return d

def log(msg):
    line = f"{iso()} {msg}"
    print(line)
    with open(LOG, "a") as fh: fh.write(line + "\n")

class RateLimited(Exception): pass
class BudgetExhausted(RateLimited): pass

class Gmgn:
    def __init__(self):
        self.calls = 0; self.last = 0.0; self.errors = 0
    def _req(self, method, path, query, body=None):
        if self.calls >= CFG["max_calls_per_cycle"]:
            raise BudgetExhausted("per-cycle API call budget used (by design)")
        wait = CFG["call_spacing_s"] - (time.time() - self.last)
        if wait > 0: time.sleep(wait)
        q = dict(query); q.update(timestamp=now(), client_id=str(uuid.uuid4()))
        url = API + path + "?" + urllib.parse.urlencode(q, doseq=True)
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method, headers={
            "X-APIKEY": DEMO_KEY, "Content-Type": "application/json", "User-Agent": "memecoin-paper/1.0"})
        self.calls += 1; self.last = time.time()
        try:
            with urllib.request.urlopen(req, timeout=25) as r:
                j = json.loads(r.read())
        except urllib.error.HTTPError as e:
            if e.code == 429:
                raise RateLimited(f"429 on {path} reset={e.headers.get('x-ratelimit-reset')}")
            self.errors += 1; raise
        if j.get("code") not in (0, "0"):
            if "RATE_LIMIT" in str(j.get("error", "")): raise RateLimited(str(j))
            self.errors += 1; raise RuntimeError(f"{path}: {j.get('code')} {j.get('error')} {j.get('message')}")
        d = j.get("data")
        if isinstance(d, dict) and "data" in d and "code" in d: d = d["data"]   # rank endpoint double envelope
        return d
    def rank(self, interval, limit=100):
        return (self._req("GET", "/v1/market/rank", {"chain": "sol", "interval": interval, "limit": limit}) or {}).get("rank", [])
    def trenches(self):
        sec = {"filters": ["offchain", "onchain"], "launchpad_platform_v2": True, "limit": 80}
        return self._req("POST", "/v1/trenches", {"chain": "sol"},
                         {"version": "v2", "new_creation": sec, "near_completion": sec, "completed": sec}) or {}
    def security(self, a): return self._req("GET", "/v1/token/security", {"chain": "sol", "address": a}) or {}
    def info(self, a): return self._req("GET", "/v1/token/info", {"chain": "sol", "address": a}) or {}
    def kline(self, a, res, frm, to):
        return (self._req("GET", "/v1/market/token_kline", {"chain": "sol", "address": a, "resolution": res,
                "from": int(frm) * 1000, "to": int(to) * 1000}) or {}).get("list", [])
    def gas(self): return self._req("GET", "/v1/trade/gas_price", {"chain": "sol"}) or {}

# ------------------------------- persistence ------------------------------
def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE) as fh: return json.load(fh)
    return {"version": 1, "created_at": iso(), "start_bankroll": CFG["start_bankroll"], "cash": CFG["start_bankroll"],
            "positions": {}, "cooldown": {}, "sol_usd": None, "cycles": 0, "last_cycle_at": None,
            "fees_paid_total": 0.0, "next_trade_id": 1}

def atomic_write(path, text):
    tmp = path + ".tmp"
    with open(tmp, "w") as fh: fh.write(text)
    os.replace(tmp, path)

def save_state(st): atomic_write(STATE_FILE, json.dumps(st, indent=1))

def append_csv(path, header, row):
    new = not os.path.exists(path)
    with open(path, "a", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=header)
        if new: w.writeheader()
        w.writerow({k: row.get(k) for k in header})

FILL_HDR = ["ts", "trade_id", "address", "symbol", "side", "reason", "price", "tokens", "notional_usd",
            "gmgn_fee_usd", "pump_fee_usd", "priority_fee_usd", "slippage_usd", "cash_delta_usd", "cash_after"]
TRADE_HDR = ["trade_id", "address", "symbol", "opened_at", "closed_at", "entry_price", "cost_usd",
             "proceeds_usd", "pnl_usd", "pnl_pct", "fees_usd", "exit_reasons", "hold_minutes"]
EQUITY_HDR = ["ts", "cash", "positions_value_net", "equity", "open_positions", "closed_trades", "api_calls", "note"]

CYCLE_ID = None
def decision(rec):
    rec = {"ts": iso(), "cycle_id": CYCLE_ID, **rec}
    with open(DECISIONS, "a") as fh: fh.write(json.dumps(rec, default=str) + "\n")

# ------------------------------- cost model -------------------------------
def is_pump(tok): return "pump" in str(tok.get("launchpad", "")).lower() or str(tok.get("address", "")).endswith("pump")

def costs(notional, tok, sol_usd, liquidity, stop=False):
    gm = notional * CFG["gmgn_fee"]
    pf = notional * CFG["pump_fee"] if is_pump(tok) else 0.0
    pr = CFG["priority_sol"] * sol_usd
    impact = CFG["slip_impact_mult"] * notional / liquidity if liquidity > 0 else 0.05
    slip_rate = min(CFG["slip_base"] + (CFG["slip_stop_extra"] if stop else 0) + impact, 0.5)
    return gm, pf, pr, slip_rate

def roundtrip_cost(notional, tok, sol_usd, liquidity):
    """Estimated buy+sell cost as a share of notional (same model as the simulated fills)."""
    gm, pf, pr, slip = costs(notional, tok, sol_usd, liquidity)
    return 2 * ((gm + pf + pr) / notional + slip) if notional > 0 else 1.0

# ---------------------------------- DB ------------------------------------
SNAP_COLS = ["price", "liquidity", "market_cap", "holder_count", "volume", "swaps", "buys", "sells",
    "price_change_percent", "price_change_percent1m", "price_change_percent5m", "price_change_percent1h",
    "top_10_holder_rate", "suspected_insider_hold_rate", "rat_trader_amount_rate", "bundler_rate",
    "bundler_trader_amount_rate", "top70_sniper_hold_rate", "sniper_count", "dev_team_hold_rate",
    "creator_balance_rate", "creator_created_count", "creator_created_open_count", "creator_created_open_ratio",
    "fresh_wallet_rate", "entrapment_ratio", "bot_degen_rate", "smart_degen_count", "renowned_count",
    "rug_ratio", "is_honeypot", "is_wash_trading", "renounced_mint", "renounced_freeze_account",
    "progress", "has_twitter", "has_telegram", "has_website", "twitter_dup", "telegram_dup", "website_dup",
    "twitter_rename_count", "twitter_del_post_token_count", "cto_flag", "dexscr_ad", "dexscr_update_link",
    "image_dup", "callout_count", "tg_call_count", "age_min"]

DERIVED_COLS = ["holder_growth_15m", "liq_change_15m", "copycat_flag", "sm_buyers_window", "kol_buyers_window"]

def db():
    c = sqlite3.connect(DB, timeout=30)
    c.execute("PRAGMA journal_mode=WAL")
    cols = ",".join(f'"{k}" REAL' for k in SNAP_COLS)
    c.executescript(f"""
    CREATE TABLE IF NOT EXISTS tokens(address TEXT PRIMARY KEY, symbol TEXT, name TEXT, creator TEXT,
        launchpad TEXT, launchpad_platform TEXT, created_ts INTEGER, first_seen_ts INTEGER, first_source TEXT,
        first_price REAL, first_liquidity REAL, first_mcap REAL, last_seen_ts INTEGER, times_seen INTEGER,
        label_priority INTEGER, twitter TEXT, telegram TEXT, website TEXT);
    CREATE TABLE IF NOT EXISTS snapshots(id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, cycle_id TEXT,
        address TEXT, source TEXT, creator_token_status TEXT, exchange TEXT, launchpad_status TEXT, {cols}, raw TEXT);
    CREATE INDEX IF NOT EXISTS ix_snap_addr ON snapshots(address, ts);
    CREATE INDEX IF NOT EXISTS ix_tok_sym ON tokens(lower(trim(symbol)));
    CREATE TABLE IF NOT EXISTS sm_trades(tx TEXT PRIMARY KEY, kind TEXT, maker TEXT, base_address TEXT, side TEXT,
        timestamp INTEGER, amount_usd REAL, tags TEXT);
    CREATE INDEX IF NOT EXISTS ix_sm ON sm_trades(base_address, timestamp);
    CREATE TABLE IF NOT EXISTS enrich(id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, address TEXT, vol_5m REAL, vol_1h REAL,
        vol_ratio_5m_1h REAL, buy_vol_5m REAL, sell_vol_5m REAL, quote_reserve REAL, pool_k REAL, lp_lock_percent REAL,
        burn_status TEXT, sell_tax REAL, buy_tax REAL, honeypot REAL, can_not_sell REAL, dev_balance REAL, dev_status TEXT,
        creator_open_count REAL, twitter_create_token_count REAL, smart_wallets REAL, renowned_wallets REAL,
        holder_growth_15m REAL, liq_change_15m REAL, sm_buyers_window REAL, kol_buyers_window REAL, copycat_flag REAL,
        score REAL, raw_security TEXT, raw_info TEXT);
    CREATE INDEX IF NOT EXISTS ix_enrich ON enrich(address, ts);
    CREATE TABLE IF NOT EXISTS outcomes(address TEXT PRIMARY KEY, p0 REAL, t0 INTEGER,
        p_15m REAL, p_1h REAL, p_6h REAL, p_24h REAL, max_1h REAL, min_1h REAL, max_6h REAL, min_6h REAL,
        max_24h REAL, min_24h REAL, ret_15m REAL, ret_1h REAL, ret_6h REAL, ret_24h REAL,
        max_ret_6h REAL, min_ret_6h REAL, rug_1h INTEGER, rug_24h INTEGER, runner_6h INTEGER,
        labeled_1h_at INTEGER, labeled_24h_at INTEGER, status_1h TEXT, status_24h TEXT);
    """)
    have_sm = {r[1] for r in c.execute("PRAGMA table_info(sm_trades)")}
    for col, typ in (("price_usd", "REAL"), ("buy_cost_usd", "REAL"), ("is_close", "INTEGER"), ("symbol", "TEXT"),
                     ("maker_name", "TEXT"), ("balance", "REAL")):
        if col not in have_sm: c.execute(f"ALTER TABLE sm_trades ADD COLUMN {col} {typ}")
    have = {r[1] for r in c.execute("PRAGMA table_info(snapshots)")}
    for col in DERIVED_COLS:
        if col not in have: c.execute(f'ALTER TABLE snapshots ADD COLUMN "{col}" REAL')
    c.commit()
    return c

def snap_row(tok, source, ts):
    r = {k: tok.get(k) for k in SNAP_COLS}
    r["has_twitter"] = 1 if (tok.get("twitter") or tok.get("twitter_username")) else 0
    r["has_telegram"] = 1 if tok.get("telegram") else 0
    r["has_website"] = 1 if tok.get("website") else 0
    if r.get("bundler_rate") is None and tok.get("bundler_trader_amount_rate") is not None:
        r["bundler_rate"] = tok.get("bundler_trader_amount_rate")
    cts = tok.get("creation_timestamp") or tok.get("created_timestamp") or tok.get("open_timestamp")
    r["age_min"] = (ts - int(cts)) / 60 if cts else None
    for k in ("is_wash_trading", "renounced_mint", "renounced_freeze_account", "cto_flag", "image_dup"):
        v = r.get(k)
        r[k] = 1 if v in (True, "1", 1) else (0 if v in (False, "0", 0, "", None) else f(v))
    for k in SNAP_COLS:
        if k not in ("has_twitter", "has_telegram", "has_website"): r[k] = None if r[k] is None else f(r[k], None)
    return r

def collect(conn, seen, cycle_id, ts):
    """seen: {address: (token_dict, source)}. Writes one snapshot per token per cycle."""
    n_new = 0; dmap = {}
    for addr, (tok, src) in seen.items():
        r = snap_row(tok, src, ts)
        dv = derived(conn, tok, ts); dmap[addr] = dv
        cols = ["ts", "cycle_id", "address", "source", "creator_token_status", "exchange", "launchpad_status"] + SNAP_COLS + DERIVED_COLS + ["raw"]
        vals = [ts, cycle_id, addr, src, tok.get("creator_token_status"), tok.get("exchange"),
                str(tok.get("launchpad_status")), *[r[k] for k in SNAP_COLS], *[dv.get(k) for k in DERIVED_COLS],
                (json.dumps({k: v for k, v in tok.items() if k not in ("logo", "logo_small_base64")}, default=str)
                 if conn.execute("SELECT 1 FROM tokens WHERE address=?", (addr,)).fetchone() is None else None)]  # raw JSON on first sighting only
        conn.execute(f'INSERT INTO snapshots({",".join(chr(34)+c+chr(34) for c in cols)}) VALUES({",".join("?"*len(cols))})', vals)
        price = f(tok.get("price"))
        cur = conn.execute("SELECT times_seen FROM tokens WHERE address=?", (addr,)).fetchone()
        if cur is None:
            n_new += 1
            # label priority: 1 = always label (trending / near-completion / completed / liquid), 2 = sampled new_creation, 0 = skip
            pri = 1 if (src.startswith("rank_") or f(tok.get("liquidity")) >= 5000) else (
                2 if (int(hashlib.sha1(addr.encode()).hexdigest(), 16) % 1000 < CFG["newcreation_label_sample"] * 1000) else 0)
            conn.execute("""INSERT INTO tokens VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (
                addr, tok.get("symbol"), tok.get("name"), tok.get("creator"), tok.get("launchpad"),
                tok.get("launchpad_platform"), int(tok.get("creation_timestamp") or tok.get("created_timestamp") or 0),
                ts, src, price, f(tok.get("liquidity")), f(tok.get("market_cap")), ts, 1, pri,
                tok.get("twitter") or tok.get("twitter_username"), tok.get("telegram"), tok.get("website")))
            if pri and price > 0:
                conn.execute("INSERT OR IGNORE INTO outcomes(address,p0,t0) VALUES(?,?,?)", (addr, price, ts))
        else:
            conn.execute("UPDATE tokens SET last_seen_ts=?, times_seen=times_seen+1 WHERE address=?", (ts, addr))
    conn.commit()
    return n_new, dmap

def price_at(candles, t):
    """close of last candle starting at or before t (candle times in ms)."""
    best = None
    for c in candles:
        if c["time"] / 1000 <= t: best = f(c["close"], None)
        else: break
    return best

def window(candles, t0, t1):
    hs = [f(c["high"]) for c in candles if t0 * 1000 <= c["time"] <= t1 * 1000]
    ls = [f(c["low"]) for c in candles if t0 * 1000 <= c["time"] <= t1 * 1000]
    return (max(hs) if hs else None, min(ls) if ls else None)

def label_outcomes(conn, api, ts, budget):
    """Fill +15m/+1h labels once a token is >=65 min past first sighting, +6h/+24h once >=24h05m."""
    done = 0
    due1 = conn.execute("""SELECT o.address,o.p0,o.t0 FROM outcomes o JOIN tokens t USING(address)
        WHERE o.labeled_1h_at IS NULL AND o.t0 <= ? ORDER BY t.label_priority ASC, o.t0 ASC LIMIT ?""", (ts - 3900, budget + 400)).fetchall()
    free = 0
    for addr, p0, t0 in due1:
        # free path: if our own 5-min snapshots cover +15m and +1h (token stayed in the feeds), use them (no API call)
        snaps = conn.execute("SELECT ts, price FROM snapshots WHERE address=? AND ts BETWEEN ? AND ? AND price>0 ORDER BY ts",
                             (addr, t0, t0 + 3900)).fetchall()
        def near(t, tol=240):
            c = [p for (x, p) in snaps if abs(x - t) <= tol]
            return c[0] if c else None
        s15, s60 = near(t0 + 900), near(t0 + 3600)
        if s15 and s60:
            ps = [p for (x, p) in snaps if x <= t0 + 3600]
            conn.execute("""UPDATE outcomes SET p_15m=?,p_1h=?,max_1h=?,min_1h=?,ret_15m=?,ret_1h=?,rug_1h=?,labeled_1h_at=?,status_1h=? WHERE address=?""",
                (s15, s60, max(ps), min(ps), s15 / p0 - 1, s60 / p0 - 1, int(s60 <= 0.2 * p0), ts, "ok_snapshots", addr))
            free += 1; continue
        if done >= budget: continue
        try: cs = sorted(api.kline(addr, "1m", t0 - 60, t0 + 3900), key=lambda c: c["time"])
        except RateLimited: raise
        except Exception as e: log(f"outcome kline1m fail {addr}: {e}"); cs = None
        done += 1
        if cs is None: continue
        p15, p1h = price_at(cs, t0 + 900), price_at(cs, t0 + 3600)
        mx, mn = window(cs, t0, t0 + 3600)
        st = "ok" if cs else "no_trades"
        if not cs: p15 = p1h = p0
        conn.execute("""UPDATE outcomes SET p_15m=?,p_1h=?,max_1h=?,min_1h=?,ret_15m=?,ret_1h=?,rug_1h=?,labeled_1h_at=?,status_1h=? WHERE address=?""",
            (p15, p1h, mx, mn, (p15 / p0 - 1) if p15 else None, (p1h / p0 - 1) if p1h else None,
             int(p1h is not None and p1h <= 0.2 * p0), ts, st, addr))
    due24 = conn.execute("""SELECT o.address,o.p0,o.t0 FROM outcomes o JOIN tokens t USING(address)
        WHERE o.labeled_24h_at IS NULL AND o.labeled_1h_at IS NOT NULL AND o.t0 <= ? ORDER BY t.label_priority ASC, o.t0 ASC LIMIT ?""",
        (ts - 86700, max(budget - done, 0))).fetchall()
    for addr, p0, t0 in due24:
        if done >= budget: break
        try: cs = sorted(api.kline(addr, "15m", t0 - 900, t0 + 86700), key=lambda c: c["time"])
        except RateLimited: raise
        except Exception as e: log(f"outcome kline15m fail {addr}: {e}"); cs = None
        done += 1
        if cs is None: continue
        p6, p24 = price_at(cs, t0 + 21600), price_at(cs, t0 + 86400)
        mx6, mn6 = window(cs, t0, t0 + 21600); mx24, mn24 = window(cs, t0, t0 + 86400)
        st = "ok" if cs else "no_trades"
        if not cs: p6 = p24 = p0
        conn.execute("""UPDATE outcomes SET p_6h=?,p_24h=?,max_6h=?,min_6h=?,max_24h=?,min_24h=?,ret_6h=?,ret_24h=?,
            max_ret_6h=?,min_ret_6h=?,rug_24h=?,runner_6h=?,labeled_24h_at=?,status_24h=? WHERE address=?""",
            (p6, p24, mx6, mn6, mx24, mn24, (p6 / p0 - 1) if p6 else None, (p24 / p0 - 1) if p24 else None,
             (mx6 / p0 - 1) if mx6 else None, (mn6 / p0 - 1) if mn6 else None,
             int(p24 is not None and p24 <= 0.1 * p0), int(mx6 is not None and mx6 >= 2 * p0), ts, st, addr))
    conn.commit()
    return done + free

# ------------------------------ paper trading -----------------------------
# Rule groups (names borrowed from Kevin's second post; all thresholds live in CFG):
#   VAULT  strict safety gate; UNKNOWN/missing = reject
#   HOUND  entry trigger: 5m volume spike vs 1h average, or fast liquidity add
#   SHADOW smart-money / KOL cluster bonus (>= N distinct wallets in window)
#   ECHO   hype (socials / holder growth), capped share of score, never a trigger
#   CASHOUT tiered exits; ALARM emergency exits (see manage_position)

def chk(name, value, rule, ok, group):
    """ok: True / False / None(unknown). Unknown counts as fail for VAULT."""
    status = "unknown" if ok is None else ("pass" if ok else "fail")
    return {"group": group, "name": name, "value": value, "rule": rule, "status": status, "pass": ok is True}

def num(x):
    if x is None or x == "": return None
    try:
        v = float(x); return v if math.isfinite(v) else None
    except Exception: return None

def lt(v, t): return None if v is None else v < t
def le(v, t): return None if v is None else v <= t
def ge(v, t): return None if v is None else v >= t

def derived(conn, tok, ts):
    """Cheap features from our own history (no API calls). Stored in snapshots too."""
    a = tok["address"]; C = CFG
    out = {"holder_growth_15m": None, "liq_change_15m": None, "copycat_flag": None,
           "sm_buyers_window": 0, "kol_buyers_window": 0}
    row = conn.execute("SELECT holder_count, liquidity FROM snapshots WHERE address=? AND ts BETWEEN ? AND ? ORDER BY ts ASC LIMIT 1",
                       (a, ts - 20 * 60, ts - 8 * 60)).fetchone()
    h, l = num(tok.get("holder_count")), num(tok.get("liquidity"))
    if row:
        if row[0] and h is not None: out["holder_growth_15m"] = h / row[0] - 1
        if row[1] and l is not None: out["liq_change_15m"] = l / row[1] - 1
    sym = str(tok.get("symbol") or "").strip().lower()
    mc = num(tok.get("market_cap")) or 0
    if sym:
        big = conn.execute("""SELECT COUNT(*) FROM tokens t WHERE lower(trim(t.symbol))=? AND t.address<>? AND t.first_seen_ts>=?
               AND EXISTS(SELECT 1 FROM snapshots s WHERE s.address=t.address AND s.market_cap>=? )""",
               (sym, a, ts - C["copycat_lookback_days"] * 86400, max(mc * C["copycat_mcap_mult"], 1))).fetchone()[0]
        out["copycat_flag"] = int(big > 0)   # image_dup is NOT used: originals get high dup counts too
    since = ts - C["shadow_window_min"] * 60
    for kind, key in (("smart", "sm_buyers_window"), ("kol", "kol_buyers_window")):
        out[key] = conn.execute("SELECT COUNT(DISTINCT maker) FROM sm_trades WHERE base_address=? AND kind=? AND side='buy' AND timestamp>=?",
                                (a, kind, since)).fetchone()[0]
    return out

def vault_cheap(tok, dv, ts):
    C = CFG; g = "VAULT"
    cts = tok.get("creation_timestamp") or tok.get("open_timestamp") or tok.get("created_timestamp")
    age = (ts - int(cts)) / 60 if cts else None
    bund = num(tok.get("bundler_rate", tok.get("bundler_trader_amount_rate")))
    ins = [x for x in (num(tok.get("suspected_insider_hold_rate")), num(tok.get("rat_trader_amount_rate"))) if x is not None]
    insider = max(ins) if ins else None
    wash = tok.get("is_wash_trading")
    return [
        chk("mint_authority_revoked", tok.get("renounced_mint"), "==1", None if tok.get("renounced_mint") is None else num(tok.get("renounced_mint")) == 1 or tok.get("renounced_mint") is True, g),
        chk("freeze_authority_revoked", tok.get("renounced_freeze_account"), "==1", None if tok.get("renounced_freeze_account") is None else num(tok.get("renounced_freeze_account")) == 1 or tok.get("renounced_freeze_account") is True, g),
        (chk("honeypot_flag_rank", tok.get("is_honeypot"), "==0", num(tok.get("is_honeypot")) == 0, g) if num(tok.get("is_honeypot")) is not None
         else {**chk("honeypot_flag_rank", None, "missing in feed -> deferred to security endpoint (still required)", True, g), "status": "deferred"}),
        chk("top10_share", num(tok.get("top_10_holder_rate")), f"<{C['vault_max_top10']}", lt(num(tok.get("top_10_holder_rate")), C["vault_max_top10"]), g),
        chk("dev_team_hold", num(tok.get("dev_team_hold_rate")), f"<{C['vault_max_dev']}", lt(num(tok.get("dev_team_hold_rate")), C["vault_max_dev"]), g),
        chk("bundled_buys_share", bund, f"<={C['vault_max_bundler']}", le(bund, C["vault_max_bundler"]), g),
        chk("insider_share", insider, f"<={C['max_insider']}", le(insider, C["max_insider"]), g),
        chk("sniper_share", num(tok.get("top70_sniper_hold_rate")), f"<={C['max_sniper']}", le(num(tok.get("top70_sniper_hold_rate")), C["max_sniper"]), g),
        chk("rug_ratio", num(tok.get("rug_ratio")), f"<={C['max_rug_ratio']}", le(num(tok.get("rug_ratio")), C["max_rug_ratio"]), g),
        chk("wash_trading", wash, "False", None if wash is None else not wash, g),
        chk("copycat_ticker", dv["copycat_flag"], "==0 (no same-ticker coin seen in 7d with >=2x this market cap)", None if dv["copycat_flag"] is None else dv["copycat_flag"] == 0, g),
        chk("liquidity_usd", num(tok.get("liquidity")), f">={C['min_liquidity']}", ge(num(tok.get("liquidity")), C["min_liquidity"]), g),
        chk("market_cap_usd", num(tok.get("market_cap")), f"{C['min_mcap']}..{C['max_mcap']}", None if num(tok.get("market_cap")) is None else C["min_mcap"] <= num(tok.get("market_cap")) <= C["max_mcap"], g),
        chk("holders", num(tok.get("holder_count")), f">={C['min_holders']}", ge(num(tok.get("holder_count")), C["min_holders"]), g),
        chk("age_minutes", None if age is None else round(age, 1), f">={C['min_age_min']}", ge(age, C["min_age_min"]), g),
    ]

def vault_deep(sec, info):
    C = CFG; g = "VAULT"
    lock = sec.get("lock_summary") or {}
    lockp = num(lock.get("lock_percent"))
    burn = str(sec.get("burn_status") or "").lower()
    lp_ok = None
    if lockp is not None or burn:
        lp_ok = (lockp is not None and lockp >= C["vault_min_lp_locked"]) or burn == "burn"
    taxes = [num(sec.get("sell_tax")), num(sec.get("buy_tax"))]
    sell_tax = num(sec.get("sell_tax"))
    dev = info.get("dev") or {}
    stat = info.get("stat") or {}
    devh = num(stat.get("creator_hold_rate"))
    return [
        chk("lp_locked_or_burned", {"lock_percent": lockp, "burn_status": burn or None}, f"lock>={C['vault_min_lp_locked']} or burned", lp_ok, g),
        chk("sell_possible_honeypot", sec.get("honeypot"), "==0", None if num(sec.get("honeypot")) is None else num(sec.get("honeypot")) == 0, g),
        chk("sell_possible_can_not_sell", sec.get("can_not_sell"), "==0", None if num(sec.get("can_not_sell")) is None else num(sec.get("can_not_sell")) == 0, g),
        chk("blacklist_function", sec.get("blacklist"), "==0", None if num(sec.get("blacklist")) is None else num(sec.get("blacklist")) == 0, g),
        chk("sell_tax", sell_tax, f"<{C['max_tax']}", lt(sell_tax, C["max_tax"]), g),
        chk("creator_wallet_hold", devh, f"<{C['vault_max_dev']}", lt(devh, C["vault_max_dev"]), g),
    ]

def hound(info, dv):
    C = CFG; g = "HOUND"; p = info.get("price") or {}
    v5, v1h = num(p.get("volume_5m")), num(p.get("volume_1h"))
    ratio = (v5 / (v1h / 12)) if (v5 is not None and v1h) else None
    bv, sv = num(p.get("buy_volume_5m")), num(p.get("sell_volume_5m"))
    la = dv.get("liq_change_15m")
    vol_ok = ge(ratio, C["hound_vol_ratio"]); liq_ok = ge(la, C["hound_liq_add"])
    trig = (vol_ok is True) or (liq_ok is True)
    return [
        chk("vol5m_vs_1h_avg", None if ratio is None else round(ratio, 2), f">={C['hound_vol_ratio']}x", vol_ok, g),
        chk("liquidity_add_15m", None if la is None else round(la, 4), f">=+{C['hound_liq_add']:.0%}", liq_ok, g),
        chk("buy_pressure_5m", None if bv is None or sv is None else round(bv / max(sv, 1e-9), 2), ">1 (buy vol > sell vol)",
            None if bv is None or sv is None else bv > sv, g),
        chk("trigger", trig, "volume spike OR liquidity add", trig, g),
    ], ratio

def shadow(dv):
    """SHADOW bonus. n = plain GMGN smart/KOL buyers (10 min); tracked-wallet cluster (wallets.py) is the stronger signal.
    Returns (checks, strength) where strength >= shadow_min_wallets means 'plain cluster' and the tracked flag rides in dv."""
    C = CFG; n = max(dv.get("sm_buyers_window") or 0, 0) + max(dv.get("kol_buyers_window") or 0, 0)
    tw = int(dv.get("tw_buyers") or 0)
    return [chk("smart_money_cluster", {"smart": dv.get("sm_buyers_window"), "kol": dv.get("kol_buyers_window")},
                f">={C['shadow_min_wallets']} distinct wallets in {C['shadow_window_min']}m", n >= C["shadow_min_wallets"], "SHADOW"),
            chk("tracked_wallet_cluster", {"tracked_buyers": tw, "score_sum": dv.get("tw_score_sum"), "shared_funder": dv.get("tw_shared_funder")},
                f">={C['tw_min_cluster']} tracked wallets (different funders) bought in {C['tw_window_min']}m", tw >= C["tw_min_cluster"], "SHADOW")], \
           (n, tw)

def echo(tok, dv):
    hg = dv.get("holder_growth_15m")
    social = bool(tok.get("twitter") or tok.get("twitter_username") or tok.get("website") or tok.get("telegram"))
    dup = (num(tok.get("twitter_dup")) or 0) > 1 or (num(tok.get("website_dup")) or 0) > 1
    return [chk("holder_growth_15m", None if hg is None else round(hg, 4), ">=+5%", ge(hg, 0.05), "ECHO"),
            chk("has_unique_socials", {"has_social": social, "dup_social": dup}, "socials present and not reused", social and not dup, "ECHO")]

def score_of(hk, ratio, sh_n, ek):
    C = CFG
    n, tw = sh_n if isinstance(sh_n, tuple) else (sh_n, 0)
    s_hound = min((ratio or 0) / (2 * C["hound_vol_ratio"]), 1.0) * 0.40 + (0.20 if hk[1]["pass"] else 0.0)
    s_shadow = C["shadow_bonus_tracked"] if tw >= C["tw_min_cluster"] else (0.25 if n >= C["shadow_min_wallets"] else 0.0)
    s_echo = min(sum(0.075 for c in ek if c["pass"]), C["echo_max_share"])
    return round(s_hound + s_shadow + s_echo, 4), {"hound": round(s_hound, 4), "shadow": s_shadow, "echo": round(s_echo, 4)}

def explain(checks, prefix="skip"):
    bad = [c for c in checks if not c["pass"]]
    if not bad: return "all checks passed"
    def fmt(c):
        v = c["value"]
        v = f"{v:.4g}" if isinstance(v, float) else v
        return f"{c['group']}.{c['name']}={v} {'UNKNOWN' if c['status'] == 'unknown' else ''}(needs {c['rule']})".replace("  ", " ")
    return f"{prefix}: " + "; ".join(fmt(c) for c in bad[:3]) + (f" +{len(bad) - 3} more" if len(bad) > 3 else "")

def sell(st, pos, tokens, price, reason, sol_usd, liq, ts, stop=False):
    tokens = min(tokens, pos["tokens_left"])
    gross = tokens * price
    gm, pf, pr, slip_rate = costs(gross, pos["tok_meta"], sol_usd, liq, stop)
    slip = gross * slip_rate
    proceeds = max(gross - slip - gm - pf - pr, 0.0)
    pos["tokens_left"] -= tokens
    pos["proceeds"] += proceeds
    pos["fees"] += gm + pf + pr + slip
    pos["exit_reasons"].append(reason)
    st["cash"] += proceeds
    st["fees_paid_total"] += gm + pf + pr + slip
    append_csv(FILLS_CSV, FILL_HDR, {"ts": iso(ts), "trade_id": pos["trade_id"], "address": pos["address"], "symbol": pos["symbol"],
        "side": "sell", "reason": reason, "price": price, "tokens": tokens, "notional_usd": round(gross, 6),
        "gmgn_fee_usd": round(gm, 6), "pump_fee_usd": round(pf, 6), "priority_fee_usd": round(pr, 6),
        "slippage_usd": round(slip, 6), "cash_delta_usd": round(proceeds, 6), "cash_after": round(st["cash"], 6)})
    return proceeds

def close_trade(st, pos, ts):
    pnl = pos["proceeds"] - pos["cost"]
    append_csv(TRADES_CSV, TRADE_HDR, {"trade_id": pos["trade_id"], "address": pos["address"], "symbol": pos["symbol"],
        "opened_at": pos["opened_at"], "closed_at": iso(ts), "entry_price": pos["entry_price"], "cost_usd": round(pos["cost"], 6),
        "proceeds_usd": round(pos["proceeds"], 6), "pnl_usd": round(pnl, 6), "pnl_pct": round(pnl / pos["cost"], 6),
        "fees_usd": round(pos["fees"], 6), "exit_reasons": "|".join(pos["exit_reasons"]),
        "hold_minutes": round((ts - pos["opened_ts"]) / 60, 1)})
    del st["positions"][pos["address"]]
    st["cooldown"][pos["address"]] = ts
    return pnl

def read_info(info):
    """Extract monitor fields from /v1/token/info; returns None for anything missing."""
    p = info.get("price") or {}; pool = info.get("pool") or {}; dev = info.get("dev") or {}
    br, qr = num(pool.get("base_reserve")), num(pool.get("quote_reserve"))
    return {"price": num(p.get("price")), "price_1m": num(p.get("price_1m")), "vol_1m": num(p.get("volume_1m")),
            "vol_5m": num(p.get("volume_5m")), "liq": num(info.get("liquidity")) or num(pool.get("liquidity")),
            "k": (br * qr) if (br and qr) else None, "dev_bal": num(dev.get("creator_token_balance")),
            "dev_status": dev.get("creator_token_status"), "pool": pool.get("pool_address"), "tw_sellers": info.get("tw_sellers")}

def manage_position(st, api, addr, sol_usd, ts, source="cycle"):
    """CASHOUT + ALARM for one open position. Returns True if the position was closed."""
    C = CFG; pos = st["positions"][addr]
    pos.setdefault("orig_tokens", pos.get("tokens", pos["tokens_left"]))
    pos.setdefault("tiers_done", 1 if pos.get("tp1_done") else 0)
    pos.setdefault("read_failures", 0)
    try:
        m = read_info(api.info(addr))
    except RateLimited: raise
    except Exception as e:
        m = None; log(f"[{source}] info read failed {pos['symbol']}: {e}")
    if m is None or m["price"] is None or m["k"] is None:
        pos["read_failures"] += 1
        if pos["read_failures"] >= C["alarm_unreadable_reads"]:
            px = pos.get("last_price", pos["entry_price"]) * (1 - C["alarm_unreadable_haircut"])
            sell(st, pos, pos["tokens_left"], px, "alarm_unreadable_data", sol_usd, pos.get("last_liq") or 1.0, ts, stop=True)
            pnl = close_trade(st, pos, ts)
            decision({"address": addr, "symbol": pos["symbol"], "verdict": "sell", "source": source, "price": px,
                      "rules": {"ALARM": [chk("data_readable", False, f"{C['alarm_unreadable_reads']} failed reads in a row", False, "ALARM")]},
                      "reason": f"ALARM: token data unreadable {pos['read_failures']}x in a row -> closed at last price -{C['alarm_unreadable_haircut']:.0%} haircut. Net P&L ${pnl:+.2f}"})
            return True
        decision({"address": addr, "symbol": pos["symbol"], "verdict": "hold", "source": source,
                  "reason": f"data unreadable ({pos['read_failures']}/{C['alarm_unreadable_reads']}); will close if it repeats"})
        return False
    pos["read_failures"] = 0
    price, liq = m["price"], m["liq"] or pos.get("last_liq") or 1.0
    e = pos["entry_price"]
    pos.setdefault("entry_k", m["k"]); pos.setdefault("entry_dev_bal", m["dev_bal"]); pos.setdefault("entry_dev_status", m["dev_status"])
    if pos.get("last_pool") and m["pool"] and m["pool"] != pos["last_pool"]:
        log(f"[{source}] {pos['symbol']} pool changed {pos['last_pool'][:8]}->{m['pool'][:8]}; resetting liquidity baseline (no alarm)")
        pos["entry_k"] = pos["last_k"] = m["k"]
    pos["last_pool"] = m["pool"] or pos.get("last_pool")
    prev_k = pos.get("last_k") or pos["entry_k"]
    pos["peak"] = max(pos["peak"], price)
    # ---- ALARM checks ----
    k_drop_last = 1 - math.sqrt(m["k"] / prev_k) if prev_k else 0
    k_drop_entry = 1 - math.sqrt(m["k"] / pos["entry_k"]) if pos["entry_k"] else 0
    dev_sold = (pos["entry_dev_bal"] or 0) > 0 and m["dev_bal"] is not None and m["dev_bal"] < pos["entry_dev_bal"] * 0.99
    dev_status_change = pos["entry_dev_status"] == "creator_hold" and m["dev_status"] not in (None, "creator_hold")
    fast_drop = (m["price_1m"] and price / m["price_1m"] - 1 <= -C["alarm_fast_drop"]
                 and m["vol_1m"] is not None and m["vol_5m"] and m["vol_1m"] < m["vol_5m"] / 5)
    alarms = [chk("liquidity_pulled", round(max(k_drop_last, k_drop_entry), 4), f"pool depth sqrt(k) drop < {C['alarm_liq_drop']:.0%}",
                  max(k_drop_last, k_drop_entry) >= C["alarm_liq_drop"], "ALARM"),
              chk("dev_sold_or_moved", {"entry_bal": pos["entry_dev_bal"], "now_bal": m["dev_bal"], "status": m["dev_status"]},
                  "dev balance unchanged", bool(dev_sold or dev_status_change), "ALARM"),
              chk("fast_drop_falling_volume", None if not m["price_1m"] else round(price / m["price_1m"] - 1, 4),
                  f"> -{C['alarm_fast_drop']:.0%} in ~60s with falling volume", bool(fast_drop), "ALARM"),
              chk("tracked_wallets_selling", m.get("tw_sellers"), f"< {C['alarm_tw_sellers']} tracked wallets closed out in {C['tw_window_min']}m",
                  bool(m.get("tw_sellers") is not None and m["tw_sellers"] >= C["alarm_tw_sellers"]), "ALARM")]
    for a_ in alarms: a_["pass"] = not a_["pass"]; a_["status"] = "pass" if a_["pass"] else "fail"   # pass = no alarm
    pos["last_price"], pos["last_liq"], pos["last_k"], pos["last_check_ts"] = price, liq, m["k"], ts
    rules = {"ALARM": alarms}
    tiers = C["cashout_tiers"]
    stop_px = e * (1 + C["stop_loss"]) if pos["tiers_done"] == 0 else max(e, pos["peak"] * (1 - C["trail_drawdown"]))
    reason = None
    fired = [a_ for a_ in alarms if not a_["pass"]]
    if fired:
        sell(st, pos, pos["tokens_left"], price, "alarm_" + fired[0]["name"], sol_usd, liq, ts, stop=True)
        reason = f"ALARM {fired[0]['name']} (value {fired[0]['value']}) -> closed everything at {price / e - 1:+.1%}"
    elif price <= stop_px:
        kind = "hard_stop" if pos["tiers_done"] == 0 else "trail_or_breakeven_stop"
        sell(st, pos, pos["tokens_left"], price, f"{kind}({price / e - 1:+.1%})", sol_usd, liq, ts, stop=True)
        reason = f"STOP ({kind}) at {stop_px / e - 1:+.1%}; simulated fill at observed price {price / e - 1:+.1%} (gaps included)"
    else:
        notes = []
        while pos["tiers_done"] < len(tiers) and price >= e * (1 + tiers[pos["tiers_done"]]) and pos["tokens_left"] > 0:
            t = tiers[pos["tiers_done"]]
            amt = pos["orig_tokens"] / len(tiers) if pos["tiers_done"] < len(tiers) - 1 else pos["tokens_left"]
            sell(st, pos, amt, price, f"cashout_tier{pos['tiers_done'] + 1}(+{t:.0%})", sol_usd, liq, ts)
            pos["tiers_done"] += 1
            notes.append(f"CASHOUT tier {pos['tiers_done']} (+{t:.0%}) sold 1/{len(tiers)}")
        if notes: reason = "; ".join(notes) + "; stop now break-even then trailing"
        if (pos["tokens_left"] > 0 and pos["tiers_done"] == 0 and C.get("dead_money_min")
                and ts - pos["opened_ts"] >= C["dead_money_min"] * 60 and price / e - 1 < C["dead_money_gain"]):
            sell(st, pos, pos["tokens_left"], price, f"dead_money_exit({price / e - 1:+.1%})", sol_usd, liq, ts)
            reason = (reason + "; " if reason else "") + f"DEAD-MONEY exit: under +{C['dead_money_gain']:.0%} after {C['dead_money_min']} min"
        if pos["tokens_left"] > 0 and ts - pos["opened_ts"] >= C["max_hold_hours"] * 3600:
            sell(st, pos, pos["tokens_left"], price, f"time_exit({price / e - 1:+.1%})", sol_usd, liq, ts)
            reason = (reason + "; " if reason else "") + f"TIME exit after {C['max_hold_hours']}h"
    if pos["tokens_left"] <= pos["orig_tokens"] * 1e-9:
        pnl = close_trade(st, pos, ts)
        decision({"address": addr, "symbol": pos["symbol"], "verdict": "sell", "source": source, "price": price, "rules": rules,
                  "reason": f"{reason}. Position closed: net P&L ${pnl:+.2f} after all simulated costs"})
        return True
    nxt = f"tier{pos['tiers_done'] + 1} at +{tiers[pos['tiers_done']]:.0%}" if pos["tiers_done"] < len(tiers) else "all tiers done"
    stop_now = e * (1 + C["stop_loss"]) if pos["tiers_done"] == 0 else max(e, pos["peak"] * (1 - C["trail_drawdown"]))
    if reason or source == "cycle":
        decision({"address": addr, "symbol": pos["symbol"], "verdict": "sell" if reason else "hold", "source": source, "price": price,
                  "rules": rules, "reason": reason or f"holding at {price / e - 1:+.1%} (peak {pos['peak'] / e - 1:+.1%}); stop {stop_now / e - 1:+.1%}; next {nxt}"})
    return False

def manage_positions(st, api, sol_usd, ts):
    for addr in list(st["positions"].keys()):
        manage_position(st, api, addr, sol_usd, ts, "cycle")

def contributed(st):
    """Total virtual money put in: initial bankroll + deposits. This is the benchmark for P&L, not profit."""
    return float(st.get("start_bankroll") or CFG["start_bankroll"])

def apply_deposits(st):
    """Apply approved virtual-cash deposits from deposits.json exactly once each (by id). Returns the newly applied ones.
    Deposits raise cash AND the benchmark (start_bankroll = initial + deposits), so they never show up as profit."""
    if not os.path.exists(DEPOSITS_FILE): return []
    try:
        with open(DEPOSITS_FILE) as fh: items = json.load(fh).get("deposits", [])
    except Exception as e:
        log(f"deposits.json unreadable: {e}"); return []
    st.setdefault("deposits", []); done = {d.get("id") for d in st["deposits"]}; applied = []
    for d in items:
        amt = num(d.get("amount_usd"))
        if not d.get("id") or d["id"] in done or not amt or amt <= 0: continue
        st.setdefault("initial_bankroll", st.get("start_bankroll") or CFG["start_bankroll"])
        sol = st.get("sol_usd") or 70.0
        eq_before = st["cash"] + position_value_net(st, sol)
        st["cash"] += amt
        rec = {"id": d["id"], "amount_usd": amt, "applied_at": iso(), "label": d.get("label"), "note": d.get("note"),
               "approved": d.get("approved"), "equity_before": round(eq_before, 6), "cash_after": round(st["cash"], 6)}
        st["deposits"].append(rec); applied.append(rec)
        st["start_bankroll"] = round(st["initial_bankroll"] + sum(x["amount_usd"] for x in st["deposits"]), 6)
        append_csv(DEPOSITS_CSV, ["id", "applied_at", "amount_usd", "label", "note", "approved", "equity_before", "cash_after"], rec)
        n = sum(1 for _ in open(TRADES_CSV)) - 1 if os.path.exists(TRADES_CSV) else 0
        append_csv(EQUITY_CSV, EQUITY_HDR, {"ts": rec["applied_at"], "cash": round(st["cash"], 6),
            "positions_value_net": round(eq_before - (st["cash"] - amt), 6), "equity": round(eq_before + amt, 6),
            "open_positions": len(st["positions"]), "closed_trades": n, "api_calls": 0,
            "note": f"deposit +${amt:.2f} virtual cash (not profit); benchmark now ${st['start_bankroll']:.2f}"})
        log(f"DEPOSIT applied: +${amt:.2f} virtual cash ({d['id']}); cash ${st['cash']:.2f}; benchmark ${st['start_bankroll']:.2f}")
    return applied

def bankroll_text(st):
    deps = st.get("deposits") or []
    if not deps: return f"${contributed(st):.2f}"
    return f"${contributed(st):.2f} (started ${st.get('initial_bankroll', CFG['start_bankroll']):.0f}, " + ", ".join(
        f"+${x['amount_usd']:.0f} added {x.get('label') or x['applied_at'][:10]}" for x in deps) + ")"

def position_value_net(st, sol_usd):
    v = 0.0
    for pos in st["positions"].values():
        gross = pos["tokens_left"] * pos.get("last_price", pos["entry_price"])
        gm, pf, pr, slip_rate = costs(gross, pos["tok_meta"], sol_usd, pos.get("last_liq") or 1.0)
        v += max(gross * (1 - slip_rate) - gm - pf - pr, 0.0)
    return v

def watch_item(tok, src, checks, score=None):
    npass = sum(c["pass"] for c in checks)
    return {"address": tok["address"], "symbol": tok.get("symbol"), "score": score, "passed": npass, "total": len(checks),
            "pass_ratio": round(npass / len(checks), 3), "failing": [f"{c['group']}.{c['name']}" for c in checks if not c["pass"]],
            "price": num(tok.get("price")), "liquidity": num(tok.get("liquidity")), "market_cap": num(tok.get("market_cap")),
            "holders": num(tok.get("holder_count")), "chg_5m": num(tok.get("price_change_percent5m")),
            "chg_1h": num(tok.get("price_change_percent1h")), "top10": num(tok.get("top_10_holder_rate")), "source": src}

def entry_size(score, free_cash):
    """Confidence sizing: linear from position_usd_min at min_score to position_usd_max at size_full_score+, capped at free cash."""
    C = CFG; lo, hi = C["position_usd_min"], C["position_usd_max"]
    frac = min(max((score - C["min_score"]) / max(C["size_full_score"] - C["min_score"], 1e-9), 0.0), 1.0)
    return round(min(lo + (hi - lo) * frac, free_cash), 2)

def try_entries(st, api, conn, candidates, derived_map, sol_usd, ts):
    C = CFG; watch = []; deep_budget = C["max_deep_checks_per_cycle"]
    for tok, src in candidates:
        addr = tok["address"]
        if addr in st["positions"]: continue
        dv = derived_map.get(addr) or derived(conn, tok, ts)
        vc = vault_cheap(tok, dv, ts)
        sh, sh_n = shadow(dv); ek = echo(tok, dv)
        rules = {"VAULT": vc, "SHADOW": sh, "ECHO": ek}
        base = {"address": addr, "symbol": tok.get("symbol"), "source": src, "price": num(tok.get("price"))}
        if not all(c["pass"] for c in vc):
            decision({**base, "verdict": "skip", "rules": rules, "reason": explain(vc, "VAULT reject")})
            if sum(not c["pass"] for c in vc) <= 2: watch.append(watch_item(tok, src, vc))
            continue
        cd = st["cooldown"].get(addr)
        if cd and ts - cd < C["cooldown_hours"] * 3600:
            decision({**base, "verdict": "skip", "rules": rules, "reason": f"cooldown: traded within last {C['cooldown_hours']}h"}); continue
        if len(st["positions"]) >= C["max_open"] or st["cash"] - C["min_cash_reserve"] < C["position_usd_min"]:
            decision({**base, "verdict": "skip", "rules": rules, "reason": f"passed cheap VAULT checks but no free slot/cash (cash ${st['cash']:.2f}, open {len(st['positions'])}/{C['max_open']}); deep checks not run"})
            watch.append(watch_item(tok, src, vc)); continue
        if deep_budget <= 0:
            decision({**base, "verdict": "skip", "rules": rules, "reason": "passed cheap VAULT checks; deep-check budget for this cycle used, will retry next cycle"})
            watch.append(watch_item(tok, src, vc)); continue
        deep_budget -= 1
        try:
            sec = api.security(addr); info = api.info(addr)
        except RateLimited: raise
        except Exception as ex:
            decision({**base, "verdict": "skip", "rules": rules, "reason": f"VAULT reject: security/info unreadable ({ex}) = UNKNOWN"}); continue
        vd = vault_deep(sec, info); hk, ratio = hound(info, dv)
        rules = {"VAULT": vc + vd, "HOUND": hk, "SHADOW": sh, "ECHO": ek}
        score, parts = score_of(hk, ratio, sh_n, ek)
        rules["SCORE"] = {"total": score, "parts": parts, "min_to_buy": C["min_score"]}
        enrich(conn, addr, ts, sec, info, dv, ratio, score)
        allc = vc + vd + hk
        if not all(c["pass"] for c in vd):
            decision({**base, "verdict": "skip", "rules": rules, "reason": explain(vd, "VAULT reject")})
            watch.append(watch_item(tok, src, allc, score)); continue
        if not hk[3]["pass"] or not hk[2]["pass"]:
            decision({**base, "verdict": "skip", "rules": rules, "reason": explain([hk[3], hk[2]], "safe but no HOUND entry trigger")})
            watch.append(watch_item(tok, src, allc, score)); continue
        if score < C["min_score"]:
            decision({**base, "verdict": "skip", "rules": rules, "reason": f"safe + triggered but score {score:.2f} < {C['min_score']}"})
            watch.append(watch_item(tok, src, allc, score)); continue
        m = read_info(info)
        price = m["price"] or num(tok.get("price")); liq = m["liq"] or num(tok.get("liquidity"))
        size = entry_size(score, st["cash"] - C["min_cash_reserve"])
        if size < C["position_usd_min"]:
            decision({**base, "verdict": "skip", "rules": rules, "reason": f"free cash ${st['cash']:.2f} below ${C['position_usd_min']:.0f} minimum entry"})
            watch.append(watch_item(tok, src, allc, score)); continue
        meta = {"address": addr, "launchpad": tok.get("launchpad")}
        gm, pf, pr, slip_rate = costs(size, meta, sol_usd, liq)
        invest = size - gm - pf - pr
        fill_px = price * (1 + slip_rate); tokens = invest / fill_px; slip_usd = invest - tokens * price
        st["cash"] -= size; st["fees_paid_total"] += gm + pf + pr + slip_usd
        tid = st["next_trade_id"]; st["next_trade_id"] += 1
        st["positions"][addr] = {"trade_id": tid, "address": addr, "symbol": tok.get("symbol"), "opened_at": iso(ts), "opened_ts": ts,
            "entry_price": fill_px, "ref_price": price, "tokens": tokens, "orig_tokens": tokens, "tokens_left": tokens, "cost": size,
            "proceeds": 0.0, "fees": gm + pf + pr + slip_usd, "peak": fill_px, "tiers_done": 0, "exit_reasons": [], "tok_meta": meta,
            "last_price": price, "last_liq": liq, "last_check_ts": ts, "entry_k": m["k"], "last_k": m["k"],
            "entry_dev_bal": m["dev_bal"], "entry_dev_status": m["dev_status"], "entry_score": score, "read_failures": 0,
            "last_pool": m["pool"], "rules_version": 2}
        append_csv(FILLS_CSV, FILL_HDR, {"ts": iso(ts), "trade_id": tid, "address": addr, "symbol": tok.get("symbol"), "side": "buy",
            "reason": f"vault+hound score={score}", "price": fill_px, "tokens": tokens, "notional_usd": size, "gmgn_fee_usd": round(gm, 6),
            "pump_fee_usd": round(pf, 6), "priority_fee_usd": round(pr, 6), "slippage_usd": round(slip_usd, 6),
            "cash_delta_usd": -size, "cash_after": round(st["cash"], 6)})
        decision({**base, "verdict": "buy", "price": fill_px, "rules": rules,
                  "reason": f"PAPER BUY ${size:.2f} (confidence-sized ${C['position_usd_min']:.0f}-${C['position_usd_max']:.0f}): VAULT passed, HOUND triggered (vol {ratio or 0:.1f}x), score {score:.2f}; entry costs ${gm + pf + pr + slip_usd:.3f}; hard stop -25%"})
    return watch

def enrich(conn, addr, ts, sec, info, dv, ratio, score):
    m = read_info(info); p = info.get("price") or {}; dev = info.get("dev") or {}; lock = sec.get("lock_summary") or {}
    conn.execute("""INSERT INTO enrich(ts,address,vol_5m,vol_1h,vol_ratio_5m_1h,buy_vol_5m,sell_vol_5m,quote_reserve,pool_k,
        lp_lock_percent,burn_status,sell_tax,buy_tax,honeypot,can_not_sell,dev_balance,dev_status,creator_open_count,
        twitter_create_token_count,smart_wallets,renowned_wallets,holder_growth_15m,liq_change_15m,sm_buyers_window,kol_buyers_window,
        copycat_flag,score,raw_security,raw_info) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (ts, addr, num(p.get("volume_5m")), num(p.get("volume_1h")), ratio, num(p.get("buy_volume_5m")), num(p.get("sell_volume_5m")),
         num((info.get("pool") or {}).get("quote_reserve")), m["k"], num(lock.get("lock_percent")), sec.get("burn_status"),
         num(sec.get("sell_tax")), num(sec.get("buy_tax")), num(sec.get("honeypot")), num(sec.get("can_not_sell")),
         m["dev_bal"], m["dev_status"], num(dev.get("creator_open_count")), num(dev.get("twitter_create_token_count")),
         num((info.get("wallet_tags_stat") or {}).get("smart_wallets")), num((info.get("wallet_tags_stat") or {}).get("renowned_wallets")),
         dv.get("holder_growth_15m"), dv.get("liq_change_15m"), dv.get("sm_buyers_window"), dv.get("kol_buyers_window"),
         dv.get("copycat_flag"), score, json.dumps(sec, default=str),
         json.dumps({k: v for k, v in info.items() if k not in ("logo", "banner")}, default=str)))

def fetch_sm_trades(conn, api):
    """GMGN smart-money + KOL trade feeds -> sm_trades. Returns the NEW trades (for the tracked-wallet book)."""
    new = []
    for kind, path in (("smart", "/v1/user/smartmoney"), ("kol", "/v1/user/kol")):
        try: lst = (api._req("GET", path, {"chain": "sol", "limit": 200}) or {}).get("list", [])
        except RateLimited: raise
        except Exception as e: log(f"{kind} feed failed: {e}"); continue
        for t in lst:
            mi = t.get("maker_info") or {}; tags = mi.get("tags") or []
            if any(x in CFG["shadow_exclude_tags"] for x in tags): continue
            row = {"tx": t.get("transaction_hash"), "kind": kind, "maker": t.get("maker"), "base_address": t.get("base_address"),
                   "side": t.get("side"), "timestamp": int(t.get("timestamp") or 0), "amount_usd": num(t.get("amount_usd")),
                   "tags": tags, "price_usd": num(t.get("price_usd")), "buy_cost_usd": num(t.get("buy_cost_usd")),
                   "is_close": int(num(t.get("is_open_or_close")) == 1 and t.get("side") == "sell"),
                   "symbol": str((t.get("base_token") or {}).get("symbol") or "")[:24],
                   "name": str(mi.get("twitter_username") or mi.get("name") or "")[:40], "balance": num(t.get("balance"))}
            cur = conn.execute("""INSERT OR IGNORE INTO sm_trades(tx,kind,maker,base_address,side,timestamp,amount_usd,tags,price_usd,
                    buy_cost_usd,is_close,symbol,maker_name,balance) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (row["tx"], kind, row["maker"], row["base_address"], row["side"], row["timestamp"], row["amount_usd"], ",".join(tags),
                 row["price_usd"], row["buy_cost_usd"], row["is_close"], row["symbol"], row["name"], row["balance"]))
            if cur.rowcount: new.append(row)
    conn.commit(); return new

def store_sm_trades(conn, api):
    return len(fetch_sm_trades(conn, api))

# --------------------------------- cycle ----------------------------------
def acquire_lock(wait_s=0):
    fh = open(LOCK, "w"); t0 = time.time()
    while True:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB); return fh
        except BlockingIOError:
            if time.time() - t0 >= wait_s: fh.close(); return None
            time.sleep(1)

def monitor(ticks=3):
    """Light loop for OPEN POSITIONS ONLY (ALARM / stops / tiers). Cron runs it every minute; it ticks every
    monitor_interval_s seconds. Makes zero API calls when there are no open positions."""
    global CYCLE_ID
    for i in range(ticks):
        t_start = time.time()
        fh = acquire_lock(0)
        if fh is not None:
            try:
                st = load_state()
                if not st["positions"]:
                    return
                CYCLE_ID = f"mon{now()}"; api = Gmgn(); ts = now(); sol = st.get("sol_usd") or 70.0
                closed = 0
                try:
                    for addr in list(st["positions"].keys()):
                        closed += manage_position(st, api, addr, sol, ts, "monitor")
                except RateLimited as e:
                    log(f"[monitor] rate limited: {e}")
                save_state(st)
                if closed:
                    pv = position_value_net(st, sol)
                    n = sum(1 for _ in open(TRADES_CSV)) - 1 if os.path.exists(TRADES_CSV) else 0
                    append_csv(EQUITY_CSV, EQUITY_HDR, {"ts": iso(ts), "cash": round(st["cash"], 6), "positions_value_net": round(pv, 6),
                        "equity": round(st["cash"] + pv, 6), "open_positions": len(st["positions"]), "closed_trades": n,
                        "api_calls": api.calls, "note": "monitor_exit"})
                    log(f"[monitor] closed {closed} position(s); equity ${st['cash'] + pv:.2f}")
            finally:
                fh.close()
        if i < ticks - 1:
            time.sleep(max(CFG["monitor_interval_s"] - (time.time() - t_start), 0))

def cycle():
    lockfh = acquire_lock(wait_s=45)
    if lockfh is None:
        log("another cycle is running; exiting"); return
    global CYCLE_ID
    ts = now(); cycle_id = f"{ts}"; CYCLE_ID = cycle_id
    if os.path.exists(DECISIONS) and os.path.getsize(DECISIONS) > CFG["decisions_max_mb"] * 1e6:
        os.replace(DECISIONS, os.path.join(LOG_DIR, f"decisions_{ts}.jsonl"))
    st = load_state(); apply_deposits(st); api = Gmgn(); conn = db(); note = "ok"; n_new = n_seen = labeled = 0
    watch = []
    try:
        try:
            g = api.gas(); sol = f(g.get("native_token_usd_price"), None)
            if sol: st["sol_usd"] = sol
        except RateLimited: raise
        except Exception as e: log(f"gas/sol price failed: {e}")
        sol_usd = st.get("sol_usd") or 70.0
        seen = {}
        for iv in ("1m", "5m", "1h"):
            try:
                for t in api.rank(iv): seen.setdefault(t["address"], (t, f"rank_{iv}"))
            except RateLimited: raise
            except Exception as e: log(f"rank {iv} failed: {e}")
        try:
            tr = api.trenches()
            for k, src in (("new_creation", "trenches_new_creation"), ("pump", "trenches_near_completion"),
                           ("near_completion", "trenches_near_completion"), ("completed", "trenches_completed")):
                for t in tr.get(k, []) or []: seen.setdefault(t["address"], (t, src))
        except RateLimited: raise
        except Exception as e: log(f"trenches failed: {e}")
        n_seen = len(seen)
        try: store_sm_trades(conn, api)
        except RateLimited: raise
        except Exception as e: log(f"smart money store failed: {e}")
        n_new, dmap = collect(conn, seen, cycle_id, ts)
        manage_positions(st, api, sol_usd, ts)
        cands = [(t, s) for a, (t, s) in seen.items() if s.startswith("rank_") or s == "trenches_completed"]
        cands.sort(key=lambda x: -f(x[0].get("volume") or x[0].get("volume_24h")))
        if ts < datetime.fromisoformat(CFG["paper_entries_until"]).timestamp():
            watch = try_entries(st, api, conn, cands, dmap, sol_usd, ts)
        else:
            log("paper run window ended: no new entries (exits + data collection continue)")
        budget = min(CFG["outcome_calls_per_cycle"], CFG["max_calls_per_cycle"] - api.calls)
        labeled = label_outcomes(conn, api, ts, budget)
    except BudgetExhausted as e:
        note = f"budget_exhausted: {e}"; log(note)
    except RateLimited as e:
        note = f"rate_limited: {e}"; log(note)
    except Exception as e:
        note = f"error: {e}"; log(note + "\n" + traceback.format_exc())
    finally:
        sol_usd = st.get("sol_usd") or 70.0
        pv = position_value_net(st, sol_usd)
        st["cycles"] += 1; st["last_cycle_at"] = iso(ts)
        save_state(st)
        closed = sum(1 for _ in open(TRADES_CSV)) - 1 if os.path.exists(TRADES_CSV) else 0
        append_csv(EQUITY_CSV, EQUITY_HDR, {"ts": iso(ts), "cash": round(st["cash"], 6), "positions_value_net": round(pv, 6),
            "equity": round(st["cash"] + pv, 6), "open_positions": len(st["positions"]), "closed_trades": closed,
            "api_calls": api.calls, "note": note})
        watch.sort(key=lambda w: (-(w["score"] or 0), -w["pass_ratio"], -(w["liquidity"] or 0)))
        atomic_write(WATCHLIST, json.dumps({"updated_at": iso(ts), "count": len(watch[:25]), "items": watch[:25]}, indent=1))
        atomic_write(STATUS, json.dumps({"updated_at": iso(ts), "mode": "PAPER", "cycle": st["cycles"], "note": note,
            "api_calls": api.calls, "tokens_seen": n_seen, "new_tokens": n_new, "outcomes_labeled": labeled,
            "sol_usd": sol_usd, "equity": round(st["cash"] + pv, 4), "cash": round(st["cash"], 4),
            "open_positions": len(st["positions"]), "closed_trades": closed, "start_bankroll": contributed(st),
            "initial_bankroll": st.get("initial_bankroll", contributed(st)), "deposits": st.get("deposits", []),
            "bankroll_text": bankroll_text(st)}, indent=1))
        conn.close()
        log(f"cycle {st['cycles']} done: seen={n_seen} new={n_new} labeled={labeled} calls={api.calls} "
            f"equity=${st['cash'] + pv:.2f} open={len(st['positions'])} note={note}")

# -------------------------------- reports ---------------------------------
def summary():
    st = load_state()
    sol = st.get("sol_usd") or 70.0
    pv = position_value_net(st, sol)
    eq = st["cash"] + pv
    trades = list(csv.DictReader(open(TRADES_CSV))) if os.path.exists(TRADES_CSV) else []
    wins = [t for t in trades if float(t["pnl_usd"]) > 0]
    print("=== MEMECOIN PAPER TRADER (simulated, no real money) ===")
    print(f"started {st['created_at']}  cycles {st['cycles']}  last cycle {st['last_cycle_at']}")
    print(f"virtual equity ${eq:.2f} vs money put in {bankroll_text(st)}  ({eq / contributed(st) - 1:+.1%}; P&L ${eq - contributed(st):+.2f})")
    print(f"  cash ${st['cash']:.2f} + open positions (net of est. exit costs) ${pv:.2f}")
    print(f"closed trades {len(trades)}  wins {len(wins)}  win rate " + (f"{len(wins) / len(trades):.1%}" if trades else "n/a (no closed trades)"))
    print(f"total costs paid (fees+priority+slippage, incl. open entries) ${st['fees_paid_total']:.2f}")
    if trades:
        b = max(trades, key=lambda t: float(t["pnl_usd"])); w = min(trades, key=lambda t: float(t["pnl_usd"]))
        print(f"best  trade #{b['trade_id']} {b['symbol']}: ${float(b['pnl_usd']):+.2f} ({float(b['pnl_pct']):+.1%}) [{b['exit_reasons']}]")
        print(f"worst trade #{w['trade_id']} {w['symbol']}: ${float(w['pnl_usd']):+.2f} ({float(w['pnl_pct']):+.1%}) [{w['exit_reasons']}]")
        print(f"net realized P&L ${sum(float(t['pnl_usd']) for t in trades):+.2f}")
    print(f"open positions: {len(st['positions'])}")
    for p in st["positions"].values():
        print(f"  #{p['trade_id']} {p['symbol']} entry {p['entry_price']:.4g} last {p.get('last_price', 0):.4g} "
              f"({p.get('last_price', p['entry_price']) / p['entry_price'] - 1:+.1%}) since {p['opened_at']} tiers_done={p.get('tiers_done', 1 if p.get('tp1_done') else 0)}")

def datastats():
    c = db()
    q = lambda s: c.execute(s).fetchone()[0]
    print(f"tokens: {q('SELECT COUNT(*) FROM tokens')}  snapshots: {q('SELECT COUNT(*) FROM snapshots')}  "
          f"cycles: {q('SELECT COUNT(DISTINCT cycle_id) FROM snapshots')}")
    print(f"outcome rows: {q('SELECT COUNT(*) FROM outcomes')}  labeled 1h: {q('SELECT COUNT(*) FROM outcomes WHERE labeled_1h_at IS NOT NULL')}"
          f"  labeled 24h: {q('SELECT COUNT(*) FROM outcomes WHERE labeled_24h_at IS NOT NULL')}")
    print(f"pending 1h labels (due): {q(f'SELECT COUNT(*) FROM outcomes WHERE labeled_1h_at IS NULL AND t0<={now() - 3900}')}")
    for row in c.execute("SELECT first_source, COUNT(*) FROM tokens GROUP BY 1"): print("  first_source", row)
    span = c.execute("SELECT MIN(ts), MAX(ts) FROM snapshots").fetchone()
    if span[0] and span[1] > span[0]:
        hrs = (span[1] - span[0]) / 3600
        print(f"growth: {q('SELECT COUNT(*) FROM tokens') / hrs:.0f} new tokens/hour, {q('SELECT COUNT(*) FROM snapshots') / hrs:.0f} snapshots/hour over {hrs:.2f}h")
    print(f"db size: {os.path.getsize(DB) / 1e6:.1f} MB")

if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "summary"
    {"cycle": cycle, "monitor": monitor, "summary": summary, "datastats": datastats}[cmd]()
