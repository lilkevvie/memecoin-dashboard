#!/usr/bin/env python3
"""Tracked wallets ("StalkChain-style", rebuilt on free data). PAPER ONLY: this module only READS public data.

Idea (from Kevin's video, Nov 30): watch the wallets of good traders, and when several of them buy the same coin
within a short window that is a strong signal; when the good wallets that bought a coin start selling out, get out.

Free data used:
  * GMGN smart-money + KOL trade feeds (/v1/user/smartmoney, /v1/user/kol, weight 1 each, once a minute) -> every
    buy/sell by GMGN-tagged wallets, with the wallet's own cost basis on closing sells.
  * GMGN /v1/user/wallet_stats (weight 3, read-only, someone else's public wallet; ~1 wallet per minute) -> 7-day
    win rate, realized PnL, P&L distribution, trade count, funding wallet. Scored with the gmgn-wallet-score
    "track record" formula (stop-loss discipline 34%, profit share 28%, ROI 16%, win rate 10%, sample size 12%).
  * Our own live prices (DexScreener/Jupiter ticks) -> "follow test": for every buy by a wallet we record the first
    price WE could have bought at (after our real feed latency) and check, with our own exits, whether it would have
    hit +25% before -25% within 2 hours. That per-wallet hit rate is what promotes or demotes a wallet.

Wallet status:
  excluded  bot tags (sandwich/arbitrage/wash) or bot-tier trade count -> never counted
  tracked   score >= 60 with real evidence (GMGN stats or >= 5 follow tests) and not demoted -> counts in clusters
  demoted   >= 8 follow tests and under 35% worked -> not counted (can come back if results improve)
  watching  everything else (collecting evidence)
Signals given to the engine (all thresholds in mpaper.CFG):
  tw_buyers      distinct tracked wallets (distinct funding wallets) that bought this coin in the last 15 min
  tw_score_sum   sum of their scores; tw_shared_funder: most buyers (any GMGN-tagged) sharing one funder
  tw_sellers     distinct tracked wallets that closed out of this coin in the last 15 min (ALARM for open positions)
Nothing here can buy anything or loosen VAULT; a cluster only adds SHADOW score and opens research shadow trades.
"""
import collections, json, math, os, time

ROOT = os.path.dirname(os.path.abspath(__file__))
WALLETS_JSON = os.path.join(ROOT, "wallets.json")
SKIP_MINTS = {"EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v", "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB",
              "So11111111111111111111111111111111111111112"}   # USDC, USDT, wSOL: not memecoins
BAD_TAGS = {"sandwich_bot", "arbitrager", "wash_trader", "mev_bot", "bot"}

def now(): return int(time.time())
def num(x):
    try:
        v = float(x); return v if math.isfinite(v) else None
    except Exception: return None
def clamp(x, a=0.0, b=1.0): return max(a, min(b, x))
def clean_txt(s, n=40):
    s = "".join(ch for ch in str(s or "") if ch.isprintable() and ch not in "<>[]*`\\")
    return s.replace("http", "h t t p")[:n]

SCHEMA = """
CREATE TABLE IF NOT EXISTS wallets(addr TEXT PRIMARY KEY, data TEXT, updated INTEGER);
CREATE TABLE IF NOT EXISTS wallet_follows(maker TEXT, token TEXT, sym TEXT, buy_ts INTEGER, created INTEGER,
    entry_px REAL, entry_ts INTEGER, max_ret REAL, min_ret REAL, last_ret REAL, outcome TEXT, ret REAL, closed_ts INTEGER,
    PRIMARY KEY(maker, token));
CREATE INDEX IF NOT EXISTS ix_wf_open ON wallet_follows(outcome);
CREATE TABLE IF NOT EXISTS wallet_meta(k TEXT PRIMARY KEY, v TEXT);
"""

def ensure_sm_cols(conn):
    """Extra columns on sm_trades (older rows keep NULL)."""
    have = {r[1] for r in conn.execute("PRAGMA table_info(sm_trades)")}
    for col, typ in (("price_usd", "REAL"), ("buy_cost_usd", "REAL"), ("is_close", "INTEGER"), ("symbol", "TEXT"),
                     ("maker_name", "TEXT"), ("balance", "REAL")):
        if col not in have: conn.execute(f"ALTER TABLE sm_trades ADD COLUMN {col} {typ}")
    conn.commit()

def track_score(s):
    """gmgn-wallet-score 'track record' score (0-100) from /v1/user/wallet_stats."""
    p = s.get("pnl_stat") or {}
    n = num(p.get("token_num")) or 0
    if n <= 0: return None, {}
    lt = num(p.get("pnl_lt_nd5_num")) or 0
    pos = sum(num(p.get(k)) or 0 for k in ("pnl_0x_2x_num", "pnl_2x_5x_num", "pnl_gt_5x_num"))
    cost = num(s.get("bought_cost")) or 0; rp = num(s.get("realized_profit")) or 0
    roi = rp / cost if cost > 0 else 0.0
    wr = num(p.get("winrate")) or 0
    parts = {"stop_discipline": 1 - lt / n, "profit_share": pos / n, "roi": clamp((roi + 0.05) / 0.35),
             "win_rate": clamp(wr / 0.5), "sample": clamp((n - 20) / 300)}
    sc = 34 * parts["stop_discipline"] + 28 * parts["profit_share"] + 16 * parts["roi"] + 10 * parts["win_rate"] + 12 * parts["sample"]
    return round(sc, 1), {"roi": round(roi, 4), "winrate": round(wr, 4), "tokens": int(n)}

class WalletBook:
    def __init__(self, conn, cfg):
        self.c = conn; self.C = cfg
        self.c.executescript(SCHEMA)
        try: ensure_sm_cols(self.c)
        except Exception: pass
        self.W = {}; self.dirty = set()
        for a, d in self.c.execute("SELECT addr, data FROM wallets"):
            try: self.W[a] = json.loads(d)
            except Exception: pass
        self.recent = collections.deque()            # (ts, token, maker, side, is_close, sym) last 60 min
        self.follows = {}                            # open follows: (maker, token) -> dict
        for r in self.c.execute("SELECT maker,token,sym,buy_ts,created,entry_px,entry_ts,max_ret,min_ret,last_ret FROM wallet_follows WHERE outcome='open'"):
            self.follows[(r[0], r[1])] = dict(zip(("maker", "token", "sym", "buy_ts", "created", "entry_px", "entry_ts", "max_ret", "min_ret", "last_ret"), r))
        self.clusters = collections.deque(maxlen=30); self.changes = collections.deque(maxlen=30)
        self.last_cluster = {}
        row = self.c.execute("SELECT v FROM wallet_meta WHERE k='changes'").fetchone()
        if row:
            try: self.changes.extend(json.loads(row[0]))
            except Exception: pass
        row = self.c.execute("SELECT v FROM wallet_meta WHERE k='clusters'").fetchone()
        if row:
            try: self.clusters.extend(json.loads(row[0]))
            except Exception: pass
        self.counts = collections.Counter()
        if not self.W: self.seed()
        else: self.load_recent()

    # ------------------------------------------------------------ ingest
    def wallet(self, a, kind=None):
        w = self.W.get(a)
        if w is None:
            w = self.W[a] = {"addr": a, "kind": kind, "tags": [], "name": "", "first_seen": now(), "last_seen": 0,
                             "buys": 0, "sells": 0, "closes": 0, "close_wins": 0, "tokens": [],
                             "follow_n": 0, "follow_wins": 0, "follow_ret_sum": 0.0, "g": None, "g_ts": 0,
                             "score": 50.0, "status": "watching", "why": "new: collecting evidence"}
        if kind == "kol": w["kind"] = "kol"
        elif kind and not w.get("kind"): w["kind"] = kind
        return w

    def add_trade(self, t, live=True):
        """t: dict with maker, kind, base_address, side, timestamp, amount_usd, buy_cost_usd, is_close, symbol, tags, price_usd."""
        a = t.get("maker"); tok = t.get("base_address")
        if not a or not tok or tok in SKIP_MINTS: return
        w = self.wallet(a, t.get("kind")); ts = int(t.get("timestamp") or now())
        tags = [x for x in (t.get("tags") or []) if x]
        if tags: w["tags"] = sorted(set(w["tags"]) | set(tags))[:8]
        if t.get("name"): w["name"] = clean_txt(t.get("name"), 30)
        w["last_seen"] = max(w["last_seen"], ts)
        side = t.get("side"); sym = clean_txt(t.get("symbol"), 16)
        if side == "buy":
            w["buys"] += 1
            if not any(x["token"] == tok for x in w["tokens"][:8]):
                w["tokens"] = ([{"token": tok, "sym": sym, "ts": ts}] + w["tokens"])[:8]
        elif side == "sell":
            w["sells"] += 1
            bc, au = num(t.get("buy_cost_usd")), num(t.get("amount_usd"))
            if t.get("is_close") and bc and bc > 0 and au is not None:
                w["closes"] += 1; w["close_wins"] += int(au > bc)
        self.dirty.add(a)
        if ts >= now() - 3600: self.recent.append((ts, tok, a, side, int(bool(t.get("is_close"))), sym))
        if live and side == "buy" and not self.excluded(w) and (a, tok) not in self.follows and ts >= now() - 600 \
                and len(self.follows) < self.C.get("tw_max_open_follows", 400):
            f = {"maker": a, "token": tok, "sym": sym, "buy_ts": ts, "created": now(), "entry_px": None, "entry_ts": None,
                 "max_ret": None, "min_ret": None, "last_ret": None}
            try:
                cur = self.c.execute("INSERT OR IGNORE INTO wallet_follows(maker,token,sym,buy_ts,created,outcome) VALUES(?,?,?,?,?,'open')",
                                     (a, tok, sym, ts, f["created"]))
                if cur.rowcount: self.follows[(a, tok)] = f
            except Exception: pass

    def load_recent(self):
        since = now() - 3600
        try:
            for ts, tok, a, side, ic, sym in self.c.execute(
                    "SELECT timestamp, base_address, maker, side, COALESCE(is_close,0), COALESCE(symbol,'') FROM sm_trades WHERE timestamp>=? ORDER BY timestamp", (since,)):
                self.recent.append((ts, tok, a, side, ic, sym))
        except Exception: pass

    def seed(self):
        """First start: rebuild the registry from every stored GMGN smart/KOL trade, and back-test follows on our own ticks."""
        rows = self.c.execute("SELECT kind, maker, base_address, side, timestamp, amount_usd, tags, buy_cost_usd, is_close, symbol FROM sm_trades ORDER BY timestamp").fetchall()
        for kind, mk, tok, side, ts, au, tags, bc, ic, sym in rows:
            self.add_trade({"kind": kind, "maker": mk, "base_address": tok, "side": side, "timestamp": ts, "amount_usd": au,
                            "tags": (tags or "").split(","), "buy_cost_usd": bc, "is_close": ic, "symbol": sym}, live=False)
        firsts = {}
        for kind, mk, tok, side, ts, *_ in rows:
            if side == "buy" and (mk, tok) not in firsts: firsts[(mk, tok)] = ts
        n = 0
        for (mk, tok), ts in firsts.items():
            w = self.W.get(mk)
            if not w or tok in SKIP_MINTS or self.excluded(w) or ts > now() - self.C["tw_follow_hours"] * 3600: continue
            ticks = self.c.execute("SELECT ts, price FROM ticks WHERE address=? AND ts BETWEEN ? AND ? ORDER BY ts",
                                   (tok, ts + 30, ts + self.C["tw_follow_hours"] * 3600)).fetchall()
            ticks = [(t, p) for t, p in ticks if p]
            if len(ticks) < 3 or ticks[0][0] > ts + 300: continue
            e0 = ticks[0][1]; out = None; mx = mn = 0.0
            for t, p in ticks[1:]:
                r = p / e0 - 1; mx = max(mx, r); mn = min(mn, r)
                if r <= self.C["tw_follow_sl"]: out = ("loss", self.C["tw_follow_sl"]); break
                if r >= self.C["tw_follow_tp"]: out = ("win", self.C["tw_follow_tp"]); break
            if out is None:
                last = ticks[-1][1] / e0 - 1
                if ticks[-1][0] < ts + self.C["tw_follow_hours"] * 3600 - 900: continue   # not enough history to judge
                out = ("win" if last > self.C["tw_follow_flat_win"] else "loss", last)
            self.c.execute("INSERT OR IGNORE INTO wallet_follows VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                           (mk, tok, "", ts, now(), e0, ticks[0][0], mx, mn, ticks[-1][1] / e0 - 1, out[0], out[1], now()))
            self.credit(mk, out[0] == "win", out[1]); n += 1
        self.counts["seeded_follows"] = n
        for a in self.W: self.rescore(a, log=False)
        self.c.commit(); self.save_db()

    # ------------------------------------------------------------ scoring
    def excluded(self, w):
        if set(w.get("tags") or []) & BAD_TAGS: return True
        g = w.get("g") or {}
        return bool(g.get("trades_7d") and g["trades_7d"] > self.C["tw_max_trades_7d"])

    def credit(self, a, win, ret):
        w = self.W.get(a)
        if not w: return
        w["follow_n"] += 1; w["follow_wins"] += int(win); w["follow_ret_sum"] += float(ret or 0); self.dirty.add(a)

    def rescore(self, a, log=True):
        w = self.W[a]; C = self.C; old = w.get("status")
        g = w.get("g") or {}
        if g.get("track") is not None:
            base = g["track"] * (0.45 if g.get("dev") else 1.0)
        elif w["closes"] >= 3:
            base = 100.0 * (w["close_wins"] + 1) / (w["closes"] + 2)
        else:
            base = 50.0
        n = w["follow_n"]; hit = (w["follow_wins"] + 1) / (n + 2)
        wf = min(n / 10.0, 1.0) * 0.6
        w["score"] = round((1 - wf) * base + wf * 100.0 * hit, 1)
        w["hit_rate"] = round(w["follow_wins"] / n, 3) if n else None
        if self.excluded(w):
            st = "excluded"; why = ("bot tags: " + ",".join(sorted(set(w["tags"]) & BAD_TAGS))) if set(w["tags"]) & BAD_TAGS else f"bot-tier trade count ({g.get('trades_7d')} in 7d)"
        elif n >= C["tw_demote_min_n"] and w["follow_wins"] / n < C["tw_demote_hit"]:
            st = "demoted"; why = f"followed {n} of its buys, only {w['follow_wins']} reached +25% first"
        elif w["score"] >= C["tw_promote_score"] and (g.get("track") is not None or n >= 5):
            st = "tracked"; why = (f"score {w['score']:.0f}: GMGN 7d win rate {g['winrate']:.0%}, " if g.get("winrate") is not None else f"score {w['score']:.0f}: ") + \
                 (f"{w['follow_wins']}/{n} of its buys worked for us" if n else "no follow tests yet")
        else:
            st = "watching"; why = f"score {w['score']:.0f}; " + ("GMGN stats pending" if g.get("track") is None and not g.get("error") else f"{w['follow_wins']}/{n} follow tests worked")
        w["status"] = st; w["why"] = why
        if log and old and old != st and (st in ("tracked", "demoted") or old in ("tracked", "demoted")):
            self.changes.appendleft({"ts": now(), "addr": a, "from": old, "to": st, "why": why})
            self.counts[f"{old}->{st}"] += 1
        self.dirty.add(a)

    def apply_stats(self, a, s):
        w = self.W.get(a)
        if not w: return
        if not s:
            w["g"] = {**(w.get("g") or {}), "error": True}; w["g_ts"] = now(); self.rescore(a); return
        sc, extra = track_score(s)
        cm = s.get("common") or {}
        tn = (num((s.get("pnl_stat") or {}).get("token_num")) or 0)
        w["g"] = {"track": sc, "winrate": extra.get("winrate"), "roi": extra.get("roi"), "tokens": extra.get("tokens"),
                  "pnl_7d": round(num(s.get("realized_profit")) or 0, 2), "trades_7d": int((num(s.get("buy")) or 0) + (num(s.get("sell")) or 0)),
                  "avg_hold_s": num((s.get("pnl_stat") or {}).get("avg_holding_period")),
                  "funder": cm.get("fund_from_address") or None, "funder_label": clean_txt(cm.get("fund_from"), 20),
                  "dev": bool((num(cm.get("created_token_count")) or 0) > max(tn / 2, 5))}
        if cm.get("twitter_username"): w["name"] = clean_txt(cm.get("twitter_username"), 30)
        w["g_ts"] = now(); self.counts["stats_fetched"] += 1; self.rescore(a)

    def next_for_stats(self):
        """Most active non-excluded wallet whose GMGN stats are missing or older than 24 h."""
        t = now(); best = None; bk = None
        for a, w in self.W.items():
            if self.excluded(w) or t - w.get("g_ts", 0) < self.C["tw_stats_refresh_h"] * 3600: continue
            k = (w.get("status") == "tracked", w["last_seen"] > t - 3600, w["buys"])
            if bk is None or k > bk: best, bk = a, k
        return best

    # ------------------------------------------------------------ follow tests (our latency, our exits)
    def update_follows(self, price_of):
        """price_of(token) -> live price or None. Called every few seconds from the engine."""
        t = now(); C = self.C; done = []
        for key, f in list(self.follows.items()):
            px = price_of(f["token"])
            if f["entry_px"] is None:
                if px:
                    f["entry_px"] = px; f["entry_ts"] = t; f["max_ret"] = f["min_ret"] = f["last_ret"] = 0.0
                elif t - f["created"] > 900:
                    done.append((key, "no_price", None))
                continue
            if px:
                r = px / f["entry_px"] - 1; f["last_ret"] = r; f["max_ret"] = max(f["max_ret"], r); f["min_ret"] = min(f["min_ret"], r)
                if r <= C["tw_follow_sl"]: done.append((key, "loss", C["tw_follow_sl"])); continue
                if r >= C["tw_follow_tp"]: done.append((key, "win", C["tw_follow_tp"])); continue
            if t - f["entry_ts"] >= C["tw_follow_hours"] * 3600:
                lr = f["last_ret"] or 0.0
                done.append((key, "win" if lr > C["tw_follow_flat_win"] else "loss", lr))
        for key, out, ret in done:
            f = self.follows.pop(key)
            self.c.execute("UPDATE wallet_follows SET entry_px=?, entry_ts=?, max_ret=?, min_ret=?, last_ret=?, outcome=?, ret=?, closed_ts=? WHERE maker=? AND token=?",
                           (f["entry_px"], f["entry_ts"], f["max_ret"], f["min_ret"], f["last_ret"], out, ret, t, f["maker"], f["token"]))
            if out in ("win", "loss"):
                self.credit(f["maker"], out == "win", ret); self.rescore(f["maker"]); self.counts[f"follow_{out}"] += 1
        if done: self.c.commit()
        return len(done)

    def follow_tokens(self):
        return {f["token"]: f.get("sym") for f in self.follows.values()}

    # ------------------------------------------------------------ signals
    def prune_recent(self):
        lim = now() - 3600
        while self.recent and self.recent[0][0] < lim: self.recent.popleft()

    def signal(self, token):
        C = self.C; since = now() - C["tw_window_min"] * 60
        buyers, sellers, funders_all = {}, set(), collections.Counter()
        accum = collections.Counter()
        for ts, tok, a, side, ic, sym in self.recent:
            if tok != token or ts < since: continue
            w = self.W.get(a) or {}
            fu = (w.get("g") or {}).get("funder")
            if side == "buy":
                if fu: funders_all[fu] += 1
                if w.get("status") == "tracked": buyers[a] = w; accum[a] += 1
            elif side == "sell":
                if w.get("status") == "tracked" and ic: sellers.add(a); accum[a] -= 100
        groups = {}
        for a, w in buyers.items():
            fu = (w.get("g") or {}).get("funder") or a
            if fu not in groups or w["score"] > groups[fu]["score"]: groups[fu] = w
        return {"tw_buyers": len(groups), "tw_score_sum": round(sum(w["score"] for w in groups.values()), 1),
                "tw_shared_funder": max(funders_all.values()) if funders_all else 0,
                "tw_accumulators": sum(1 for v in accum.values() if v >= 3), "tw_sellers": len(sellers),
                "tw_wallets": [a for a in groups]}

    def scan_clusters(self):
        """Coins where >= tw_min_cluster tracked wallets bought in the window (for the dashboard + research shadows)."""
        since = now() - self.C["tw_window_min"] * 60; toks = {}
        for ts, tok, a, side, ic, sym in self.recent:
            if ts >= since and side == "buy" and (self.W.get(a) or {}).get("status") == "tracked": toks.setdefault(tok, sym)
        out = {}
        for tok, sym in toks.items():
            s = self.signal(tok)
            if s["tw_buyers"] >= self.C["tw_min_cluster"]:
                out[tok] = s
                if now() - self.last_cluster.get(tok, 0) > 1800:
                    self.last_cluster[tok] = now(); self.counts["clusters"] += 1
                    self.clusters.appendleft({"ts": now(), "token": tok, "sym": sym, "n": s["tw_buyers"], "score_sum": s["tw_score_sum"],
                                              "wallets": [x[:6] for x in s["tw_wallets"]][:6]})
        return out

    # ------------------------------------------------------------ persistence + dashboard
    def save_db(self):
        t = now()
        for a in list(self.dirty):
            if a in self.W: self.c.execute("INSERT OR REPLACE INTO wallets VALUES(?,?,?)", (a, json.dumps(self.W[a]), t))
        self.dirty.clear()
        for f in self.follows.values():
            self.c.execute("UPDATE wallet_follows SET entry_px=?, entry_ts=?, max_ret=?, min_ret=?, last_ret=? WHERE maker=? AND token=?",
                           (f["entry_px"], f["entry_ts"], f["max_ret"], f["min_ret"], f["last_ret"], f["maker"], f["token"]))
        self.c.execute("INSERT OR REPLACE INTO wallet_meta VALUES('changes', ?)", (json.dumps(list(self.changes)),))
        self.c.execute("INSERT OR REPLACE INTO wallet_meta VALUES('clusters', ?)", (json.dumps(list(self.clusters)),))
        self.c.commit()

    def summary(self, top=25):
        st = collections.Counter(w.get("status") for w in self.W.values())
        fl = self.c.execute("SELECT COUNT(*), SUM(outcome='win') FROM wallet_follows WHERE outcome IN ('win','loss')").fetchone()
        ranked = sorted((w for w in self.W.values() if w.get("status") != "excluded"),
                        key=lambda w: ({"tracked": 0, "watching": 1, "demoted": 2}.get(w.get("status"), 3), -w["score"], -w["buys"]))
        syms = {}
        def sym_of(tok, s0):
            if s0: return s0
            if tok not in syms:
                r = self.c.execute("SELECT symbol FROM tokens WHERE address=?", (tok,)).fetchone()
                if not r or not r[0]:
                    r = self.c.execute("SELECT symbol FROM sm_trades WHERE base_address=? AND symbol<>'' LIMIT 1", (tok,)).fetchone()
                syms[tok] = clean_txt(r[0], 16) if r and r[0] else ""
            return syms[tok]
        def row(w):
            g = w.get("g") or {}
            return {"addr": w["addr"], "kind": w.get("kind"), "name": w.get("name") or "", "status": w["status"], "score": w["score"],
                    "why": w.get("why"), "follow_n": w["follow_n"], "follow_wins": w["follow_wins"], "hit_rate": w.get("hit_rate"),
                    "own_closes": w["closes"], "own_close_wins": w["close_wins"], "buys": w["buys"], "sells": w["sells"],
                    "g_winrate": g.get("winrate"), "g_pnl_7d": g.get("pnl_7d"), "g_track": g.get("track"), "trades_7d": g.get("trades_7d"),
                    "recent": [{**x, "sym": sym_of(x["token"], x.get("sym"))} for x in w["tokens"][:4]], "last_seen": w["last_seen"]}
        return {"updated_at": now(), "counts": dict(st), "wallets_seen": len(self.W),
                "follow_tests": {"done": fl[0] or 0, "worked": int(fl[1] or 0), "open": len(self.follows)},
                "stats_checked": sum(1 for w in self.W.values() if (w.get("g") or {}).get("track") is not None),
                "rules": {"window_min": self.C["tw_window_min"], "min_cluster": self.C["tw_min_cluster"], "promote_score": self.C["tw_promote_score"],
                          "demote": f"under {self.C['tw_demote_hit']:.0%} after {self.C['tw_demote_min_n']} follow tests",
                          "follow_test": f"+{self.C['tw_follow_tp']:.0%} before {self.C['tw_follow_sl']:.0%} within {self.C['tw_follow_hours']}h, from the first price we could get",
                          "alarm_sellers": self.C["alarm_tw_sellers"], "bonus": self.C["shadow_bonus_tracked"]},
                "wallets": [row(w) for w in ranked[:top]], "clusters": list(self.clusters)[:10], "changes": list(self.changes)[:12],
                "counters": dict(self.counts)}

    def write_json(self):
        s = self.summary(); tmp = WALLETS_JSON + ".tmp"
        with open(tmp, "w") as fh: json.dump(s, fh, separators=(",", ":"), default=str)
        os.replace(tmp, WALLETS_JSON); return s
