#!/usr/bin/env python3
"""Memecoin paper-trading dashboard server (stdlib only).

Reads the paper bot's files in BOT_DIR (read-only) and serves:
  GET /api/summary   -> one JSON snapshot of everything the UI shows
  GET /api/health    -> {"ok": true}
  everything else    -> static files from ./web
Binds to 127.0.0.1 only; the public URL comes from the cloudflared tunnel.
"""
import csv, glob, gzip, hashlib, io, json, math, os, sqlite3, sys, time
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from urllib.parse import urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(HERE, "web")
BOT_DIR = os.environ.get("BOT_DIR", "/workspace/memecoin-paper")
HOST = os.environ.get("HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", "8787"))
START_BANKROLL = 20.0
TARGET = 1000.0
WINRATE_TARGET = 0.80
SKIP_DIRS = {"venv", ".venv", "node_modules", "__pycache__", ".git", "site-packages"}

# ----------------------------------------------------------------- helpers
def num(v):
    try:
        if v is None or v == "" or isinstance(v, bool):
            return None
        f = float(v)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None

def lower_map(d):
    return {str(k).lower(): v for k, v in d.items()} if isinstance(d, dict) else {}

def pick(d, *keys, default=None):
    """first present, non-empty value among keys (case-insensitive; dotted paths ok)"""
    if not isinstance(d, dict):
        return default
    lm = lower_map(d)
    for k in keys:
        if "." in k:
            cur = d
            ok = True
            for part in k.split("."):
                cur = lower_map(cur).get(part.lower()) if isinstance(cur, dict) else None
                if cur is None:
                    ok = False
                    break
            if ok and cur not in ("", None):
                return cur
            continue
        v = lm.get(k.lower())
        if v not in (None, ""):
            return v
    return default

def to_ts(v):
    """anything time-ish -> epoch seconds (float) or None"""
    if v is None or v == "":
        return None
    n = num(v)
    if n is not None:
        if n > 1e14: return n / 1e6
        if n > 1e11: return n / 1e3
        if n > 1e8: return n
        return None
    if isinstance(v, str):
        from datetime import datetime, timezone
        s = v.strip().replace("Z", "+00:00")
        for fmt in (None, "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S.%f"):
            try:
                dt = datetime.fromisoformat(s) if fmt is None else datetime.strptime(s, fmt)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                return dt.timestamp()
            except ValueError:
                pass
    return None

def ts_of(d):
    return to_ts(pick(d, "ts", "timestamp", "time", "t", "at", "created_at", "date", "datetime",
                      "exit_ts", "closed_at", "exit_time", "sell_ts", "entry_ts", "opened_at"))

_cache = {}
def cached(path, loader):
    try:
        st = os.stat(path)
    except OSError:
        return None
    key = (path, loader.__name__)
    c = _cache.get(key)
    if c and c[0] == (st.st_mtime, st.st_size):
        return c[1]
    try:
        val = loader(path)
    except Exception as e:  # half-written file etc. -> keep last good value
        print("read error", path, e, file=sys.stderr)
        return c[1] if c else None
    _cache[key] = ((st.st_mtime, st.st_size), val)
    return val

def read_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)

def read_jsonl_tail(path, max_lines=4000):
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        if size > 8_000_000:
            f.seek(size - 8_000_000)
            f.readline()
        lines = f.read().decode("utf-8", "replace").splitlines()
    out = []
    for ln in lines[-max_lines:]:
        ln = ln.strip()
        if not ln:
            continue
        try:
            out.append(json.loads(ln))
        except ValueError:
            pass
    return out

def count_lines(path):
    n = 0
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            n += chunk.count(b"\n")
    return n

def read_csv(path):
    with open(path, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))

def load_any(path):
    if path.endswith(".jsonl") or path.endswith(".ndjson"):
        return cached(path, read_jsonl_tail)
    if path.endswith(".json"):
        return cached(path, read_json)
    if path.endswith(".csv"):
        return cached(path, read_csv)
    return None

def bot_files():
    out = []
    if not os.path.isdir(BOT_DIR):
        return out
    for root, dirs, files in os.walk(BOT_DIR):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")]
        if root[len(BOT_DIR):].count(os.sep) > 3:
            dirs[:] = []
        for fn in files:
            out.append(os.path.join(root, fn))
    return out

def find(files, patterns, exts=(".jsonl", ".json", ".csv", ".ndjson"), exclude=()):
    """best matching file: earlier pattern wins, then shallowest, then newest"""
    best = None
    for pi, pat in enumerate(patterns):
        for p in files:
            name = os.path.basename(p).lower()
            if not name.endswith(exts) or any(x in name for x in exclude):
                continue
            if pat in name:
                depth = p.count(os.sep)
                key = (pi, depth, -os.path.getmtime(p))
                if best is None or key < best[0]:
                    best = (key, p)
        if best:
            return best[1]
    return None

def as_list(obj, *keys):
    if isinstance(obj, list):
        return obj
    if isinstance(obj, dict):
        for k in keys:
            v = pick(obj, k)
            if isinstance(v, list):
                return v
            if isinstance(v, dict) and v and all(isinstance(x, dict) for x in v.values()):
                return [dict(x, **{"_key": kk}) for kk, x in v.items()]
    return []

# --------------------------------------------------------------- normalizers
def norm_token(d):
    return {
        "symbol": pick(d, "symbol", "ticker", "token_symbol", "name", "token.symbol"),
        "name": pick(d, "name", "token_name", "token.name"),
        "address": pick(d, "address", "mint", "token", "token_address", "ca", "token.address", "_key"),
        "logo": pick(d, "logo", "image", "icon", "token.logo"),
    }

def verdict_of(d):
    v = str(pick(d, "verdict", "action", "decision", "result", "signal", "type", "kind", default="")).lower()
    if any(x in v for x in ("buy", "enter", "open")): return "buy"
    if any(x in v for x in ("sell", "exit", "close", "stop", "tp", "take")): return "sell"
    if any(x in v for x in ("hold", "keep")): return "hold"
    if any(x in v for x in ("watch",)): return "watch"
    if any(x in v for x in ("skip", "reject", "pass", "fail", "no", "ignore")): return "skip"
    return v or "note"

RUG_WORDS = ("rug", "scam", "honeypot", "mint auth", "mint_auth", "freeze", "renounc", "dev hold",
             "creator", "insider", "bundl", "sniper", "top10", "top 10", "lp burn", "lp_burn",
             "blacklist", "tax", "wash", "rat", "phish")

def norm_filters(f):
    out = []
    if isinstance(f, dict):
        for k, v in f.items():
            if isinstance(v, dict):
                out.append({"name": k, "value": pick(v, "value", "val", "actual"),
                            "threshold": pick(v, "threshold", "limit", "min", "max", "rule"),
                            "pass": pick(v, "pass", "passed", "ok", "result")})
            elif isinstance(v, bool):
                out.append({"name": k, "value": None, "threshold": None, "pass": v})
            else:
                out.append({"name": k, "value": v, "threshold": None, "pass": None})
    elif isinstance(f, list):
        for v in f:
            if isinstance(v, dict):
                out.append({"name": pick(v, "name", "filter", "check", "key"),
                            "value": pick(v, "value", "val", "actual"),
                            "threshold": pick(v, "threshold", "limit", "min", "max", "rule"),
                            "pass": pick(v, "pass", "passed", "ok", "result")})
    for x in out:
        p = x["pass"]
        if isinstance(p, str):
            x["pass"] = p.lower() in ("true", "pass", "ok", "yes", "1")
    return out

def norm_decision(d):
    if not isinstance(d, dict):
        return None
    filt = norm_filters(pick(d, "filters", "checks", "filter_results", "gates", default={}))
    reason = pick(d, "reason", "reasons", "thought", "thoughts", "explanation", "why", "note", "message", "msg")
    if isinstance(reason, list):
        reason = "; ".join(str(r) for r in reason)
    verdict = verdict_of(d)
    failed = [x["name"] for x in filt if x["pass"] is False]
    rug_flag = pick(d, "rug", "is_rug", "scam", "is_scam", "rug_flag", "rug_risk")
    blob = (" ".join(map(str, failed)) + " " + str(reason or "") + " " +
            str(pick(d, "category", "skip_category", "reject_reason", default=""))).lower()
    is_rug = bool(rug_flag is True or (isinstance(rug_flag, str) and rug_flag.lower() in ("true", "yes", "high"))
                  or (verdict == "skip" and any(w in blob for w in RUG_WORDS)))
    tok = norm_token(d)
    return {
        "ts": ts_of(d), "verdict": verdict, "reason": reason, **tok,
        "score": num(pick(d, "score", "confidence", "prob", "probability", "model_score")),
        "price": num(pick(d, "price", "price_usd", "entry_price")),
        "mcap": num(pick(d, "market_cap", "mcap", "marketcap", "fdv")),
        "liquidity": num(pick(d, "liquidity", "liq", "liquidity_usd")),
        "holders": num(pick(d, "holders", "holder_count")),
        "filters": filt, "failed": failed, "is_rug": is_rug,
        "pnl": num(pick(d, "pnl", "pnl_usd", "profit")),
    }

def norm_position(d):
    entry = num(pick(d, "entry_price", "buy_price", "avg_price", "entry", "open_price"))
    cur = num(pick(d, "current_price", "price", "last_price", "mark_price", "now_price"))
    size = num(pick(d, "size_usd", "cost_usd", "usd", "amount_usd", "notional", "cost", "invested", "size"))
    pnl = num(pick(d, "unrealized_pnl", "pnl_usd", "pnl", "upnl"))
    pnl_pct = num(pick(d, "unrealized_pnl_pct", "pnl_pct", "pnl_percent", "change_pct"))
    if pnl_pct is None and entry and cur:
        pnl_pct = (cur / entry - 1) * 100
    if pnl is None and size is not None and pnl_pct is not None:
        pnl = size * pnl_pct / 100
    value = num(pick(d, "value_usd", "value", "market_value", "current_value"))
    if value is None and size is not None and pnl is not None:
        value = size + pnl
    return {**norm_token(d), "entry_price": entry, "current_price": cur, "size_usd": size,
            "value_usd": value, "pnl_usd": pnl, "pnl_pct": pnl_pct,
            "stop": num(pick(d, "stop", "stop_price", "stop_loss", "sl", "stop_loss_price")),
            "take_profit": num(pick(d, "take_profit", "tp", "tp_price", "target_price")),
            "opened": to_ts(pick(d, "entry_ts", "opened_at", "open_ts", "entry_time", "buy_ts", "ts", "timestamp")),
            "high": num(pick(d, "peak_price", "high", "max_price", "high_water"))}

def norm_trade(d):
    pnl = num(pick(d, "pnl_usd", "realized_pnl", "pnl", "profit", "net_pnl"))
    pct = num(pick(d, "pnl_pct", "return_pct", "pnl_percent", "roi", "roi_pct"))
    size = num(pick(d, "size_usd", "cost_usd", "usd", "amount_usd", "cost", "invested", "size"))
    entry = num(pick(d, "entry_price", "buy_price", "entry"))
    exitp = num(pick(d, "exit_price", "sell_price", "exit"))
    if pct is None and entry and exitp:
        pct = (exitp / entry - 1) * 100
    if pct is None and pnl is not None and size:
        pct = pnl / size * 100
    return {**norm_token(d), "entry_price": entry, "exit_price": exitp, "size_usd": size,
            "pnl_usd": pnl, "pnl_pct": pct,
            "fees": num(pick(d, "fees_usd", "fees", "fee", "total_fees", "fee_usd")),
            "opened": to_ts(pick(d, "entry_ts", "opened_at", "open_ts", "entry_time", "buy_ts")),
            "closed": to_ts(pick(d, "exit_ts", "closed_at", "close_ts", "exit_time", "sell_ts", "ts", "timestamp")),
            "reason": pick(d, "exit_reason", "reason", "close_reason", "why")}

def norm_watch(d):
    return {**norm_token(d),
            "score": num(pick(d, "score", "model_score", "confidence", "prob")),
            "price": num(pick(d, "price", "price_usd")),
            "mcap": num(pick(d, "market_cap", "mcap", "marketcap", "fdv")),
            "liquidity": num(pick(d, "liquidity", "liq", "liquidity_usd")),
            "holders": num(pick(d, "holders", "holder_count")),
            "volume": num(pick(d, "volume", "volume_1h", "vol", "volume_usd")),
            "change": num(pick(d, "change_pct", "price_change", "price_change_1h", "change_1h", "change")),
            "age": num(pick(d, "age_min", "age_minutes", "age")),
            "failed": [str(x) for x in (pick(d, "failed", "failed_filters", "missing", "blocking", default=[]) or [])]
                      if isinstance(pick(d, "failed", "failed_filters", "missing", "blocking", default=[]), list) else
                      [str(pick(d, "failed", "failed_filters", "missing", "blocking"))],
            "note": pick(d, "reason", "note", "why", "comment"),
            "ts": ts_of(d)}

def clean(o):
    if isinstance(o, float):
        return o if math.isfinite(o) else None
    if isinstance(o, dict):
        return {k: clean(v) for k, v in o.items()}
    if isinstance(o, list):
        return [clean(v) for v in o]
    return o

# ------------------------------------------------------------------ build
import ast, threading, collections
SECURITY_FILTERS = {"top10_share", "honeypot_flag", "rug_ratio", "wash_trading", "mint_renounced",
                    "freeze_renounced", "bundler_share", "insider_share", "sniper_share", "dev_team_hold",
                    "entrapment_ratio"}
NON_SECURITY = {"liquidity_usd", "market_cap_usd", "holders", "age_minutes"}
def is_security(name, group=None):
    name = str(name)
    if name in NON_SECURITY or name.startswith(("chg_", "trend_")):
        return False
    return name in SECURITY_FILTERS or name.startswith("sec_") or group == "VAULT"

def flatten_checks(d):
    """v1: d["filters"] = [check]; v2: d["rules"] = {"VAULT": [check], ..., "SCORE": {...}}"""
    out, score = [], None
    for f in d.get("filters") or []:
        if isinstance(f, dict):
            out.append(dict(f, group=f.get("group")))
    rules = d.get("rules")
    if isinstance(rules, dict):
        for g, lst in rules.items():
            if g == "SCORE" and isinstance(lst, dict):
                score = {"total": num(lst.get("total")), "min": num(lst.get("min_to_buy")), "parts": lst.get("parts")}
            elif isinstance(lst, list):
                for f in lst:
                    if isinstance(f, dict):
                        out.append(dict(f, group=f.get("group") or g))
    return out, score

def bot_cfg():
    """read CFG = {...} from the bot source without importing/executing it"""
    p = os.path.join(BOT_DIR, "mpaper.py")
    def load(path):
        tree = ast.parse(open(path, encoding="utf-8").read())
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == "CFG" for t in node.targets):
                return ast.literal_eval(node.value)
        return {}
    return cached(p, load) or {}

class DecisionAgg:
    """Incrementally tails decisions.jsonl (+ rotated logs/decisions_*.jsonl) so totals cover the whole run."""
    def __init__(self):
        self.pos = {}  # inode -> byte offset consumed
        self.reset()
    def reset(self):
        self.counts = collections.Counter(); self.fails = collections.Counter(); self.sec_fails = collections.Counter()
        self.tokens = set(); self.rugs = {}; self.n = 0
        self.recent = {k: collections.deque(maxlen=m) for k, m in
                       (("all", 400), ("buy", 200), ("sell", 200), ("hold", 120), ("rug", 200))}
    def files(self):
        rot = sorted(glob.glob(os.path.join(BOT_DIR, "logs", "decisions_*.jsonl")))
        cur = os.path.join(BOT_DIR, "decisions.jsonl")
        return rot + ([cur] if os.path.exists(cur) else [])
    def update(self):
        for p in self.files():
            try:
                st = os.stat(p)
            except OSError:
                continue
            off = self.pos.get(st.st_ino, 0)
            if st.st_size < off:
                off = 0
            if st.st_size == off:
                continue
            with open(p, "rb") as f:
                f.seek(off)
                chunk = f.read(st.st_size - off)
            cut = chunk.rfind(b"\n")
            if cut < 0:
                continue
            self.pos[st.st_ino] = off + cut + 1
            for ln in chunk[:cut].splitlines():
                try:
                    self.add(json.loads(ln))
                except ValueError:
                    pass
    def add(self, d):
        v = str(d.get("verdict") or "note").lower()
        self.n += 1; self.counts[v] += 1
        addr = d.get("address")
        filters, score = flatten_checks(d)
        def st(f):
            s_ = f.get("status")
            return s_ if s_ else ("pass" if f.get("pass") else "fail")
        failed_f = [f for f in filters if f.get("pass") is False and st(f) == "fail"]
        failed = [(f"{f['group']}.{f.get('name')}" if f.get("group") else f.get("name")) for f in failed_f]
        ALIAS = {"bundler_share": "bundled_buys_share", "mint_renounced": "mint_authority_revoked",
                 "freeze_renounced": "freeze_authority_revoked"}
        gate_fails = [ALIAS.get(f.get("name"), f.get("name")) if f.get("group") in (None, "VAULT")
                      else f"{f['group']}.{f.get('name')}" for f in failed_f if f.get("group") not in ("SHADOW", "ECHO")]
        if v == "skip" and addr:
            self.tokens.add(addr)
        elif v == "buy" and addr:
            self.tokens.add(addr)
        for n in gate_fails:
            self.fails[n] += 1
        sec = [ALIAS.get(f.get("name"), f.get("name")) for f in failed_f if is_security(f.get("name"), f.get("group"))]
        rec = {"ts": to_ts(d.get("ts")), "verdict": v, "symbol": d.get("symbol"), "address": addr,
               "reason": d.get("reason"), "price": num(d.get("price")), "source": d.get("source"),
               "passed": d.get("passed") if d.get("passed") is not None else (sum(1 for f in filters if f.get("pass")) if filters else None),
               "total": d.get("total") if d.get("total") is not None else (len(filters) or None),
               "score": score["total"] if score else None, "score_min": score["min"] if score else None,
               "filters": [{"group": f.get("group"), "name": f.get("name"), "value": f.get("value"), "rule": f.get("rule"),
                            "status": st(f), "pass": f.get("pass")} for f in filters],
               "is_rug": bool(v == "skip" and sec)}
        for f in rec["filters"]:
            if f["name"] == "market_cap_usd": rec["mcap"] = num(f["value"])
            elif f["name"] == "liquidity_usd": rec["liquidity"] = num(f["value"])
            elif f["name"] == "holders": rec["holders"] = num(f["value"])
        self.recent["all"].append(rec)
        if v in self.recent:
            self.recent[v].append(rec)
        if rec["is_rug"]:
            self.recent["rug"].append(rec)
            if addr:
                first = addr not in self.rugs
                if first:
                    for n in sec: self.sec_fails[n] += 1
                self.rugs[addr] = {"ts": rec["ts"], "symbol": rec["symbol"], "address": addr, "flags": sec,
                                   "mcap": rec.get("mcap"), "liquidity": rec.get("liquidity")}
    def recent_merged(self):
        seen = set(); out = []
        for k in self.recent:
            for r in self.recent[k]:
                if id(r) not in seen:
                    seen.add(id(r)); out.append(r)
        out.sort(key=lambda r: r["ts"] or 0, reverse=True)
        return out

AGG = DecisionAgg()
LOCK = threading.Lock()

def db_stats(rug_addrs):
    p = os.path.join(BOT_DIR, "data", "collector.db")
    if not os.path.exists(p):
        return None
    out = {"bytes": os.path.getsize(p) + sum(os.path.getsize(p + s) for s in ("-wal",) if os.path.exists(p + s))}
    try:
        con = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=2)
        try:
            q = lambda s, a=(): con.execute(s, a).fetchone()
            tabs = {r[0] for r in con.execute("select name from sqlite_master where type='table'")}
            if "tokens" in tabs:
                out["tokens"] = q("select count(*) from tokens")[0]
                r = q("select count(*) from tokens where twitter is not null and twitter!='' or telegram is not null and telegram!='' or website is not null and website!=''")
                out["with_socials"] = r[0]
                out["sources"] = dict(con.execute("select coalesce(first_source,'?'), count(*) from tokens group by 1 order by 2 desc").fetchall())
            if "snapshots" in tabs:
                n, t0, t1, cyc = q("select count(*), min(ts), max(ts), count(distinct cycle_id) from snapshots")
                out.update(snapshots=n, first_ts=t0, last_ts=t1, cycles=cyc)
                if t0 and t1 and t1 > t0:
                    hrs = (t1 - t0) / 3600
                    out["tokens_per_hour"] = (out.get("tokens") or 0) / hrs
                    out["hours"] = hrs
            if "outcomes" in tabs:
                r = q("""select count(*), sum(labeled_1h_at is not null), sum(labeled_24h_at is not null),
                         sum(coalesce(rug_1h,0)=1 or coalesce(rug_24h,0)=1), sum(coalesce(runner_6h,0)=1),
                         sum(ret_1h>=1.0), max(max_ret_6h) from outcomes""")
                out.update(outcomes=r[0], labeled_1h=r[1] or 0, labeled_24h=r[2] or 0, rugs_observed=r[3] or 0,
                           runners_6h=r[4] or 0, doubled_1h=r[5] or 0, best_max_ret_6h=r[6])
                # how many tokens the filters blocked for safety reasons later actually died
                if rug_addrs:
                    lab = conf = 0
                    addrs = list(rug_addrs)
                    for i in range(0, len(addrs), 500):
                        part = addrs[i:i + 500]
                        ph = ",".join("?" * len(part))
                        a, b = q(f"""select sum(labeled_1h_at is not null), sum(coalesce(rug_1h,0)=1 or coalesce(rug_24h,0)=1)
                                     from outcomes where address in ({ph})""", part)
                        lab += a or 0; conf += b or 0
                    out["blocked_labeled"] = lab; out["blocked_confirmed_dead"] = conf
                top = con.execute("""select o.address, t.symbol, o.max_ret_6h, o.ret_1h from outcomes o left join tokens t using(address)
                                     where o.runner_6h=1 order by o.max_ret_6h desc limit 8""").fetchall()
                out["top_runners"] = [{"address": a, "symbol": s, "max_ret_6h": m, "ret_1h": r1} for a, s, m, r1 in top]
        finally:
            con.close()
    except Exception as e:
        out["error"] = str(e)
    return out

_dbc = {"key": None, "val": None}
def db_stats_cached(rug_addrs):
    p = os.path.join(BOT_DIR, "data", "collector.db")
    key = tuple(os.path.getmtime(x) if os.path.exists(x) else 0 for x in (p, p + "-wal")) + (len(rug_addrs),)
    if key != _dbc["key"]:
        _dbc.update(key=key, val=db_stats(rug_addrs))
    return _dbc["val"]

def build():
    with LOCK:
        return _build()

def _build():
    cfg = bot_cfg()
    S = lambda *p: os.path.join(BOT_DIR, *p)
    state = load_any(S("state", "state.json")); state = state if isinstance(state, dict) else {}
    status = load_any(S("status.json")); status = status if isinstance(status, dict) else {}
    eq_rows = load_any(S("state", "equity.csv")) or []
    trades_rows = load_any(S("state", "trades.csv")) or []
    fills = load_any(S("state", "fills.csv")) or []
    wl = load_any(S("watchlist.json")); wl = wl if isinstance(wl, dict) else {}
    start = num(state.get("start_bankroll")) or num(cfg.get("start_bankroll")) or START_BANKROLL
    snap = {"generated_at": time.time(), "bot_dir_exists": os.path.isdir(BOT_DIR),
            "start_bankroll": start, "target": TARGET, "winrate_target": WINRATE_TARGET}

    curve = [[to_ts(r.get("ts")), num(r.get("equity"))] for r in eq_rows]
    curve = [c for c in curve if c[0] and c[1] is not None]
    # virtual-cash deposits: earlier curve points get the later deposits added so the line stays comparable with the
    # current benchmark (a deposit is money put in, not profit)
    deps = [d for d in (state.get("deposits") or []) if isinstance(d, dict)]
    for d in deps:
        dts, amt = to_ts(d.get("applied_at")), num(d.get("amount_usd")) or 0
        if dts and amt: curve = [[t, v + amt] if t < dts - 1 else [t, v] for t, v in curve]
    snap["initial_bankroll"] = num(state.get("initial_bankroll")) or start
    snap["deposits"] = [{"amount_usd": num(d.get("amount_usd")), "label": d.get("label"), "applied_at": to_ts(d.get("applied_at")),
                         "note": d.get("note")} for d in deps]
    last_eq = eq_rows[-1] if eq_rows else {}
    equity = num(status.get("equity")) if status else None
    if last_eq and (to_ts(last_eq.get("ts")) or 0) >= (to_ts(status.get("updated_at")) or 0):
        equity = num(last_eq.get("equity"))
    cash = num(state.get("cash")) if state else num(status.get("cash"))
    pv_net = num(last_eq.get("positions_value_net"))

    # positions
    raw_pos = state.get("positions") or {}
    raw_pos = list(raw_pos.values()) if isinstance(raw_pos, dict) else raw_pos
    sl, trail = num(cfg.get("stop_loss")) or -0.25, num(cfg.get("trail_drawdown")) or 0.20
    tiers_cfg = cfg.get("cashout_tiers") if isinstance(cfg.get("cashout_tiers"), list) else None
    tp1 = num(tiers_cfg[0]) if tiers_cfg else (num(cfg.get("tp1")) or 0.40)
    positions = []
    gross_tot = sum((num(p.get("tokens_left")) or 0) * (num(p.get("last_price")) or num(p.get("entry_price")) or 0) for p in raw_pos)
    for p in raw_pos:
        e = num(p.get("entry_price")); last = num(p.get("last_price")) or e
        gross = (num(p.get("tokens_left")) or 0) * (last or 0)
        value = gross * (pv_net / gross_tot) if pv_net is not None and gross_tot > 0 else gross
        cost = num(p.get("cost")) or 0; proceeds = num(p.get("proceeds")) or 0
        pnl = value + proceeds - cost
        peak = num(p.get("peak"))
        tiers = cfg.get("cashout_tiers")
        if isinstance(tiers, list) and tiers:
            done = int(p.get("tiers_done") or 0)
            tp1_done = done > 0
            stop = (max(peak * (1 - trail), e) if peak and e else e) if tp1_done else (e * (1 + sl) if e else None)
            target = e * (1 + tiers[done]) if e and done < len(tiers) else None
            tlabel = f"Tier {done + 1} +{tiers[done]*100:.0f}%" if done < len(tiers) else "All tiers hit"
        else:
            tp1_done = bool(p.get("tp1_done"))
            stop = e * (1 + sl) if e else None
            target = (max(peak * (1 - trail), e) if peak and e else None) if tp1_done else (e * (1 + tp1) if e else None)
            tlabel = "Trail stop" if tp1_done else f"TP1 +{tp1*100:.0f}%"
        positions.append({"symbol": p.get("symbol"), "address": p.get("address"), "trade_id": p.get("trade_id"),
                          "entry_price": e, "current_price": last, "size_usd": cost, "value_usd": value,
                          "proceeds_usd": proceeds, "pnl_usd": pnl, "pnl_pct": pnl / cost * 100 if cost else None,
                          "price_change_pct": (last / e - 1) * 100 if e and last else None,
                          "stop": stop, "take_profit": target, "target_label": tlabel,
                          "stop_label": "Trail stop" if tp1_done else f"Stop {sl*100:.0f}%",
                          "tiers_done": p.get("tiers_done"), "rules_version": p.get("rules_version"),
                          "tp1_done": tp1_done, "high": peak, "fees": num(p.get("fees")),
                          "opened": to_ts(p.get("opened_ts") or p.get("opened_at")), "liquidity": num(p.get("last_liq")),
                          "last_check": to_ts(p.get("last_check_ts")), "exit_reasons": p.get("exit_reasons") or []})

    # closed trades (pnl_pct in trades.csv is a fraction)
    trades = []
    for t in trades_rows:
        pnl = num(t.get("pnl_usd")); frac = num(t.get("pnl_pct")); cost = num(t.get("cost_usd"))
        trades.append({"trade_id": t.get("trade_id"), "symbol": t.get("symbol"), "address": t.get("address"),
                       "opened": to_ts(t.get("opened_at")), "closed": to_ts(t.get("closed_at")),
                       "entry_price": num(t.get("entry_price")), "size_usd": cost, "proceeds_usd": num(t.get("proceeds_usd")),
                       "pnl_usd": pnl, "pnl_pct": frac * 100 if frac is not None else (pnl / cost * 100 if pnl is not None and cost else None),
                       "fees": num(t.get("fees_usd")), "reason": (t.get("exit_reasons") or "").replace("|", ", ").replace(";", ", "),
                       "hold_min": num(t.get("hold_minutes"))})
    trades.sort(key=lambda t: t["closed"] or 0)
    n = len(trades)
    wins = [t for t in trades if (t["pnl_usd"] or 0) > 0]
    losses = [t for t in trades if (t["pnl_usd"] or 0) <= 0]
    realized = sum(t["pnl_usd"] or 0 for t in trades)
    best = max(trades, key=lambda t: t["pnl_usd"] or 0) if n else None
    worst = min(trades, key=lambda t: t["pnl_usd"] or 0) if n else None

    fee_break = {}
    for f in fills:
        for k, lab in (("gmgn_fee_usd", "GMGN fee"), ("pump_fee_usd", "Pump.fun fee"), ("priority_fee_usd", "Priority fee"), ("slippage_usd", "Slippage")):
            v = num(f.get(k))
            if v: fee_break[lab] = fee_break.get(lab, 0) + v
    fees_paid = num(state.get("fees_paid_total"))
    if fees_paid is None and fee_break:
        fees_paid = sum(fee_break.values())

    unreal = sum(p["pnl_usd"] for p in positions) if positions else None
    snap["account"] = {"cash": cash, "equity": equity, "open_value": pv_net if positions else None,
                       "realized_pnl": realized if n else None, "unrealized_pnl": unreal, "fees_paid": fees_paid,
                       "fee_breakdown": fee_break, "pnl_total": equity - start if equity is not None else None,
                       "progress": max(0.0, min(1.0, (equity - start) / (TARGET - start))) if equity is not None else None,
                       "multiple": equity / start if equity is not None and start else None,
                       "peak_equity": max(c[1] for c in curve) if curve else None,
                       "low_equity": min(c[1] for c in curve) if curve else None}

    # decisions
    AGG.update()
    rug_items = sorted(AGG.rugs.values(), key=lambda r: r["ts"] or 0, reverse=True)
    snap["stats"] = {"trades": n, "wins": len(wins), "losses": len(losses), "win_rate": len(wins) / n if n else None,
                     "avg_win_pct": sum(t["pnl_pct"] or 0 for t in wins) / len(wins) if wins else None,
                     "avg_loss_pct": sum(t["pnl_pct"] or 0 for t in losses) / len(losses) if losses else None,
                     "best": best, "worst": worst, "open_positions": len(positions),
                     "max_open": cfg.get("max_open"), "fills": len(fills),
                     "decisions": AGG.n, "verdict_counts": dict(AGG.counts), "tokens_evaluated": len(AGG.tokens),
                     "rugs_caught": len(AGG.rugs), "filter_fails": AGG.fails.most_common(14)}
    snap["equity_curve"] = curve[-3000:]
    snap["positions"] = positions
    snap["trades"] = list(reversed(trades))[:300]
    snap["decisions"] = AGG.recent_merged()

    items = wl.get("items") if isinstance(wl.get("items"), list) else []
    snap["watchlist"] = [{"symbol": w.get("symbol"), "address": w.get("address"), "score": num(w.get("score")),
                          "passed": w.get("passed"), "total": w.get("total"), "pass_ratio": num(w.get("pass_ratio")), "price": num(w.get("price")),
                          "mcap": num(w.get("market_cap")), "liquidity": num(w.get("liquidity")), "holders": num(w.get("holders")),
                          "chg_5m": num(w.get("chg_5m")), "change": num(w.get("chg_1h")), "top10": num(w.get("top10")),
                          "failed": w.get("failing") or [], "source": w.get("source")} for w in items if isinstance(w, dict)]
    snap["watchlist_updated"] = to_ts(wl.get("updated_at"))

    ds = db_stats_cached(set(AGG.rugs))
    snap["rugs"] = {"items": rug_items[:150], "reasons": AGG.sec_fails.most_common(12),
                    "blocked_labeled": (ds or {}).get("blocked_labeled"), "blocked_confirmed_dead": (ds or {}).get("blocked_confirmed_dead")}
    snap["dataset"] = ds
    # model results, if the bot/trainer ever writes one (json in bot dir with model/metrics/eval in its name)
    model = None
    for pat in ("model*.json", "*metrics*.json", "*eval*.json", "data/model*.json", "data/*metrics*.json", "reports/*.json"):
        for mp in sorted(glob.glob(S(pat)), key=os.path.getmtime, reverse=True):
            m = load_any(mp)
            if isinstance(m, dict) and m:
                model = {"file": os.path.relpath(mp, BOT_DIR), "updated": os.path.getmtime(mp), "data": m}
                break
        if model: break
    snap["model"] = model
    snap["bot"] = {"cycle": status.get("cycle") or state.get("cycles"), "last_cycle": to_ts(status.get("updated_at") or state.get("last_cycle_at")),
                   "started": to_ts(state.get("created_at")), "note": status.get("note"), "mode": status.get("mode") or "PAPER",
                   "tokens_seen_last": status.get("tokens_seen"), "new_tokens_last": status.get("new_tokens"),
                   "labeled_last": status.get("outcomes_labeled"), "sol_usd": num(status.get("sol_usd") or state.get("sol_usd")),
                   "entries_until": to_ts(cfg.get("paper_entries_until")), "interval_min": 5,
                   "position_usd": cfg.get("position_usd"), "position_usd_min": cfg.get("position_usd_min"), "position_usd_max": cfg.get("position_usd_max"), "stop_loss": sl, "tp1": tp1, "trail": trail,
                   "tiers": tiers_cfg, "min_score": num(cfg.get("min_score")), "max_open": cfg.get("max_open"),
                   "max_hold_hours": cfg.get("max_hold_hours")}
    snap["engine"] = status.get("engine") if isinstance(status.get("engine"), dict) else None
    lr = load_any(S("learned.json"))
    if isinstance(lr, dict):
        md = lr.get("model") or {}
        snap["learning"] = {"stats": lr.get("stats"), "postmortems": (lr.get("postmortems") or [])[:10],
                            "rules": [{k: r.get(k) for k in ("id", "plain", "status", "source", "evidence")} for r in (lr.get("rules") or [])][-25:],
                            "blocked_creators": len(lr.get("blocked_creators") or {}), "research": lr.get("research"),
                            "model": {k: md.get(k) for k in ("status", "auc_test", "n", "n_test", "why", "top_factors", "test_avg_pnl_all_pct", "test_avg_pnl_kept_pct")}}
    else:
        snap["learning"] = None
    wj = load_any(S("wallets.json"))
    snap["wallets"] = wj if isinstance(wj, dict) else None
    if snap["engine"]: snap["bot"]["interval_min"] = 0.05
    mt = [os.path.getmtime(p) for p in (S("status.json"), S("state", "state.json"), S("decisions.jsonl")) if os.path.exists(p)]
    snap["bot_last_write"] = max(mt) if mt else None
    return clean(snap)

# ------------------------------------------------------------------ http
_snap = {"t": 0, "body": b"", "etag": ""}
def snapshot():
    if time.time() - _snap["t"] > 2:
        try:
            snap = build()
            gen = snap.pop("generated_at", None)
            stable = json.dumps(snap, separators=(",", ":"), default=str).encode()  # etag ignores the timestamp
            snap["generated_at"] = gen
            body = json.dumps(snap, separators=(",", ":"), default=str).encode()
        except Exception as e:
            import traceback; traceback.print_exc()
            body = stable = json.dumps({"error": str(e), "generated_at": time.time()}).encode()
        _snap.update(t=time.time(), body=body, etag='"' + hashlib.md5(stable).hexdigest() + '"')
    return _snap

class H(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=WEB, **kw)

    def log_message(self, fmt, *args):
        pass

    def end_headers(self):
        path = urlparse(self.path).path
        if path.endswith(("sw.js", ".html", "/", ".webmanifest")) or path.startswith("/api"):
            self.send_header("Cache-Control", "no-cache")
        else:
            self.send_header("Cache-Control", "public, max-age=300")
        self.send_header("X-Content-Type-Options", "nosniff")
        if path.endswith("sw.js"):
            self.send_header("Service-Worker-Allowed", "/")
        super().end_headers()

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/api/health":
            return self._json(b'{"ok":true}')
        if path == "/api/summary":
            s = snapshot()
            if self.headers.get("If-None-Match") == s["etag"]:
                self.send_response(304); self.send_header("ETag", s["etag"]); self.end_headers(); return
            return self._json(s["body"], s["etag"])
        if path.startswith("/api/"):
            self.send_error(404); return
        return super().do_GET()

    def _json(self, body, etag=None):
        gz = "gzip" in (self.headers.get("Accept-Encoding") or "") and len(body) > 1024
        if gz: body = gzip.compress(body, 5)
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        if gz: self.send_header("Content-Encoding", "gzip")
        if etag: self.send_header("ETag", etag)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

H.extensions_map.update({".webmanifest": "application/manifest+json", ".js": "text/javascript",
                         ".svg": "image/svg+xml", ".png": "image/png"})

if __name__ == "__main__":
    if "--dump" in sys.argv:
        print(json.dumps(build(), indent=1, default=str)[:20000]); sys.exit()
    srv = ThreadingHTTPServer((HOST, PORT), H)
    srv.daemon_threads = True
    print(f"dashboard on http://{HOST}:{PORT}  (bot dir {BOT_DIR})", flush=True)
    srv.serve_forever()
