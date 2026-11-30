#!/usr/bin/env python3
"""Learning loop for the PAPER bot (pure Python + scikit-learn; no LLM, no paid services).

Every closed trade (real paper trades AND "shadow" trades: every candidate that passed the strict VAULT gate
and fired the live HOUND trigger, tracked with the same CASHOUT exits and costs but no cash) becomes a labeled row
in `learn_trades` with the features seen at entry. From those rows:

1. Post-mortem after each closed REAL trade -> plain-English lesson + persisted memory:
   - rug-type exits (liquidity pulled / dev sold) -> deployer wallet + token blocked forever;
   - any loss -> that token is blocked for 72 h; a 2nd loss from the same deployer -> deployer blocked;
   - the feature where the loser looked most unlike the winners becomes a CANDIDATE rule ("probation").
2. Rule validation (every retrain): a rule turns ACTIVE only if, on all labeled rows split by time
   (older 60% / newer 40%), the rows it would block did clearly worse than the rest in BOTH halves
   (>= 5 blocked rows per half, mean net P&L at least 5 points lower, lower win rate). Rules that stop
   holding are retired. Rules can only make entries stricter; VAULT thresholds are never loosened.
3. Rule mining (every retrain): every single-feature threshold is scanned; strongly validated ones
   (>= 12 blocked rows per half, >= 10 points worse) become ACTIVE automatically (max 12 active rules).
4. Model: logistic regression on the same rows, trained on the older 70%, tested on the newest 30%.
   It is used as an entry gate ONLY if out-of-sample AUC >= 0.58 and the trades it would keep earned
   >= 2 points more per trade than taking them all (>= 20 test rows, >= 8 kept). Otherwise it is shown
   but not used.  Coefficients are stored as JSON and scored in plain Python.
Output: learned.json (read by the engine and the dashboard).
"""
import json, math, os, sqlite3, time
ROOT = os.path.dirname(os.path.abspath(__file__))
LEARNED = os.path.join(ROOT, "learned.json")
DB = os.path.join(ROOT, "data", "collector.db")

FEATS = ["live_vol_ratio", "live_buy_sell_ratio", "chg_m5", "chg_h1", "chg_h6", "liq_usd", "mcap_usd", "mcap_liq_ratio",
         "pair_age_min", "holders", "top10", "insider", "bundler", "sniper", "rug_ratio", "dev_hold", "smart_degen",
         "renowned", "holder_growth_15m", "liq_change_15m", "fresh_wallet", "bot_degen", "entrapment",
         "creator_created", "sm_buyers", "kol_buyers", "has_socials", "score", "hour_utc",
         "tw_buyers", "tw_score_sum", "tw_shared_funder", "avg_trade_usd", "rise_1m"]
PLAIN = {"live_vol_ratio": "5-min volume vs 1-hour average", "live_buy_sell_ratio": "5-min buys/sells",
         "chg_m5": "price change 5m (%)", "chg_h1": "price change 1h (%)", "chg_h6": "price change 6h (%)",
         "liq_usd": "liquidity ($)", "mcap_usd": "market cap ($)", "mcap_liq_ratio": "market cap / liquidity",
         "pair_age_min": "pool age (min)", "holders": "holders", "top10": "top-10 holder share", "insider": "insider share",
         "bundler": "bundled-buy share", "sniper": "sniper share", "rug_ratio": "GMGN rug ratio", "dev_hold": "dev hold",
         "smart_degen": "smart wallets holding", "renowned": "KOL wallets holding", "holder_growth_15m": "holder growth 15m",
         "liq_change_15m": "liquidity change 15m", "fresh_wallet": "fresh-wallet share", "bot_degen": "bot share",
         "entrapment": "entrapment share", "creator_created": "coins the deployer launched", "sm_buyers": "smart buyers 10m",
         "kol_buyers": "KOL buyers 10m", "has_socials": "has socials", "score": "entry score", "hour_utc": "hour (UTC)",
         "tw_buyers": "tracked wallets buying (15m)", "tw_score_sum": "tracked-wallet score sum", "tw_shared_funder": "buyers sharing one funder", "avg_trade_usd": "average trade size last hour ($)", "rise_1m": "price rise in the last 1 min"}
MAX_ACTIVE = 12

def now(): return int(time.time())
def num(x):
    try:
        v = float(x); return v if math.isfinite(v) else None
    except Exception: return None

def conn():
    c = sqlite3.connect(DB, timeout=30); c.execute("PRAGMA journal_mode=WAL")
    c.execute("""CREATE TABLE IF NOT EXISTS learn_trades(id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, real INTEGER,
        address TEXT, symbol TEXT, creator TEXT, opened_ts INTEGER, closed_ts INTEGER, pnl_pct REAL, pnl_usd REAL,
        win INTEGER, exit TEXT, feats TEXT)""")
    c.execute("CREATE INDEX IF NOT EXISTS ix_lt ON learn_trades(closed_ts)")
    c.commit(); return c

def load():
    if os.path.exists(LEARNED):
        try:
            with open(LEARNED) as fh: return json.load(fh)
        except Exception: pass
    return {"updated_at": None, "blocked_creators": {}, "blocked_tokens": {}, "rules": [], "model": None,
            "postmortems": [], "research": {}, "stats": {}}

def save(L):
    L["updated_at"] = now(); tmp = LEARNED + ".tmp"
    with open(tmp, "w") as fh: json.dump(L, fh, indent=1, default=str)
    os.replace(tmp, LEARNED)

# ------------------------------------------------------------------ features
def features(tok, dv, dex, score=None, ts=None):
    tok = tok or {}; dv = dv or {}; dex = dex or {}
    g = lambda k: num(tok.get(k))
    liq, mc = num(dex.get("liq_usd")) or g("liquidity"), num(dex.get("mcap")) or g("market_cap")
    ins = [x for x in (g("suspected_insider_hold_rate"), g("rat_trader_amount_rate")) if x is not None]
    social = 1.0 if (tok.get("twitter") or tok.get("twitter_username") or tok.get("website") or tok.get("telegram")) else 0.0
    return {"live_vol_ratio": num(dex.get("vol_ratio")), "live_buy_sell_ratio": num(dex.get("bs_ratio")),
            "chg_m5": num(dex.get("chg_m5")), "chg_h1": num(dex.get("chg_h1")), "chg_h6": num(dex.get("chg_h6")),
            "liq_usd": liq, "mcap_usd": mc, "mcap_liq_ratio": (mc / liq) if (mc and liq) else None,
            "pair_age_min": num(dex.get("age_min")), "holders": g("holder_count"), "top10": g("top_10_holder_rate"),
            "insider": max(ins) if ins else None, "bundler": num(tok.get("bundler_rate", tok.get("bundler_trader_amount_rate"))),
            "sniper": g("top70_sniper_hold_rate"), "rug_ratio": g("rug_ratio"), "dev_hold": g("dev_team_hold_rate"),
            "smart_degen": g("smart_degen_count"), "renowned": g("renowned_count"),
            "holder_growth_15m": num(dv.get("holder_growth_15m")), "liq_change_15m": num(dv.get("liq_change_15m")),
            "fresh_wallet": g("fresh_wallet_rate"), "bot_degen": g("bot_degen_rate"), "entrapment": g("entrapment_ratio"),
            "creator_created": g("creator_created_count"), "sm_buyers": num(dv.get("sm_buyers_window")),
            "kol_buyers": num(dv.get("kol_buyers_window")), "has_socials": social, "score": num(score),
            "hour_utc": float(time.gmtime(ts or now()).tm_hour),
            "tw_buyers": num(dv.get("tw_buyers")), "tw_score_sum": num(dv.get("tw_score_sum")), "tw_shared_funder": num(dv.get("tw_shared_funder")), "avg_trade_usd": num(dex.get("avg_trade_h1")), "rise_1m": num(dex.get("rise_1m"))}

def record(c, kind, real, address, symbol, creator, opened_ts, closed_ts, pnl_pct, pnl_usd, exit_, feats):
    c.execute("INSERT INTO learn_trades(kind,real,address,symbol,creator,opened_ts,closed_ts,pnl_pct,pnl_usd,win,exit,feats) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
              (kind, int(real), address, symbol, creator, opened_ts, closed_ts, pnl_pct, pnl_usd, int((pnl_usd if pnl_usd is not None else pnl_pct) > 0),
               exit_, json.dumps(feats)))
    c.commit()

def rows(c, kinds=("real", "trigger", "deep_pass")):
    q = f"SELECT kind,real,address,creator,opened_ts,closed_ts,pnl_pct,win,feats FROM learn_trades WHERE kind IN ({','.join('?' * len(kinds))}) ORDER BY opened_ts"
    out = []
    for k, r, a, cr, o, cl, p, w, f in c.execute(q, kinds):
        try: fe = json.loads(f)
        except Exception: fe = {}
        out.append({"kind": k, "real": r, "address": a, "creator": cr, "t": o, "pnl": p, "win": w, "f": fe})
    return out

# ------------------------------------------------------------------ rules
def matches(rule, f):
    v = num((f or {}).get(rule["feature"]))
    if v is None: return False
    return v >= rule["threshold"] if rule["op"] == ">=" else v <= rule["threshold"]

def plain(rule):
    t = rule["threshold"]; ts = f"{t:.3g}" if abs(t) < 1000 else f"{t:,.0f}"
    return f"skip when {PLAIN.get(rule['feature'], rule['feature'])} {'is at least' if rule['op'] == '>=' else 'is at most'} {ts}"

def evaluate_rule(rule, data, min_half=5, min_gap=5.0):
    """Time-split check: blocked rows must do clearly worse than the rest in BOTH halves."""
    if len(data) < 2 * min_half * 2: return False, {"n": len(data), "why": "not enough labeled trades yet"}
    cut = int(len(data) * 0.6); ev = {}; ok = True
    for name, part in (("older", data[:cut]), ("newer", data[cut:])):
        b = [d for d in part if matches(rule, d["f"])]; r = [d for d in part if not matches(rule, d["f"])]
        if len(b) < min_half or len(r) < min_half:
            ev[name] = {"blocked": len(b), "rest": len(r)}; ok = False; continue
        mb, mr = sum(d["pnl"] for d in b) / len(b), sum(d["pnl"] for d in r) / len(r)
        wb, wr = sum(d["win"] for d in b) / len(b), sum(d["win"] for d in r) / len(r)
        ev[name] = {"blocked": len(b), "rest": len(r), "blocked_avg_pnl_pct": round(mb * 100, 2), "rest_avg_pnl_pct": round(mr * 100, 2),
                    "blocked_win": round(wb, 3), "rest_win": round(wr, 3)}
        if not (mb * 100 <= mr * 100 - min_gap and wb < wr): ok = False
    return ok, ev

def candidate_from_loss(feats, winners):
    """Feature where the losing trade sits furthest outside the winners' range -> rule blocking that side."""
    best = None
    for k in FEATS:
        v = num(feats.get(k)); ws = sorted(x for x in (num(w["f"].get(k)) for w in winners) if x is not None)
        if v is None or len(ws) < 8 or k == "hour_utc": continue
        lo, hi = ws[int(len(ws) * 0.1)], ws[int(len(ws) * 0.9) - 1]
        span = (ws[-1] - ws[0]) or 1e-9
        if v > hi: d, rule = (v - hi) / span, {"feature": k, "op": ">=", "threshold": round(hi + (v - hi) * 0.5, 6)}
        elif v < lo: d, rule = (lo - v) / span, {"feature": k, "op": "<=", "threshold": round(lo - (lo - v) * 0.5, 6)}
        else: continue
        if best is None or d > best[0]: best = (d, rule)
    return best[1] if best else None

def postmortem(L, c, trade, feats, creator):
    """trade: dict with trade_id, symbol, address, pnl_usd, pnl_pct, exit_reasons. Returns a plain lesson."""
    pnl = num(trade.get("pnl_usd")) or 0.0; ex = str(trade.get("exit_reasons") or ""); a = trade.get("address")
    lessons = []
    if pnl > 0:
        lessons.append(f"Win {pnl:+.2f}: kept the rules that let it in.")
    else:
        L["blocked_tokens"][a] = {"until": now() + 72 * 3600, "why": f"lost {pnl:+.2f} on trade #{trade.get('trade_id')}", "symbol": trade.get("symbol")}
        lessons.append(f"won't buy {trade.get('symbol')} again for 72h")
        rug = any(x in ex for x in ("alarm_liquidity_pulled", "alarm_dev_sold"))
        if creator:
            prev = c.execute("SELECT COUNT(*) FROM learn_trades WHERE real=1 AND creator=? AND win=0", (creator,)).fetchone()[0]
            if rug or prev >= 2:
                L["blocked_creators"][creator] = {"ts": now(), "why": ("rug-type exit (" + ex.split("|")[0] + ")") if rug else f"{prev} losing trades from this deployer",
                                                 "trade_id": trade.get("trade_id"), "symbol": trade.get("symbol")}
                lessons.append(f"blocked its deployer {creator[:6]}… forever")
        data = rows(c); winners = [d for d in data if d["win"]]
        cand = candidate_from_loss(feats or {}, winners)
        if cand:
            key = (cand["feature"], cand["op"])
            if not any((r["feature"], r["op"]) == key and r["status"] != "retired" for r in L["rules"]):
                cand.update({"id": f"R{len(L['rules']) + 1}", "status": "probation", "created_at": now(), "source": f"loss on trade #{trade.get('trade_id')} {trade.get('symbol')}",
                             "evidence": None}); cand["plain"] = plain(cand)
                L["rules"].append(cand); lessons.append(f"new candidate rule {cand['id']}: {cand['plain']} (needs proof on past trades before it's used)")
            else: lessons.append(f"similar rule on {PLAIN.get(cand['feature'], cand['feature'])} already exists")
        else: lessons.append("no single feature separated this loss from the winners yet (not enough winners to compare)")
    pm = {"ts": now(), "trade_id": trade.get("trade_id"), "symbol": trade.get("symbol"), "pnl_usd": round(pnl, 4), "exit": ex,
          "lesson": "; ".join(lessons)}
    L["postmortems"] = ([pm] + L["postmortems"])[:40]
    return pm

def mine_rules(L, data):
    """Scan single-feature thresholds; add strongly validated ones."""
    have = {(r["feature"], r["op"]) for r in L["rules"] if r["status"] != "retired"}
    found = []
    for k in FEATS:
        if k == "hour_utc": continue
        vals = sorted(x for x in (num(d["f"].get(k)) for d in data) if x is not None)
        if len(vals) < 40: continue
        for q in (0.1, 0.2, 0.8, 0.9):
            t = vals[int(len(vals) * q)]; op = "<=" if q < 0.5 else ">="
            if (k, op) in have: continue
            r = {"feature": k, "op": op, "threshold": t}
            ok, ev = evaluate_rule(r, data, min_half=12, min_gap=10.0)
            if ok:
                gap = sum(ev[h]["rest_avg_pnl_pct"] - ev[h]["blocked_avg_pnl_pct"] for h in ("older", "newer"))
                found.append((gap, r, ev))
    found.sort(key=lambda x: -x[0])
    for gap, r, ev in found[:3]:
        if (r["feature"], r["op"]) in have: continue
        r.update({"id": f"R{len(L['rules']) + 1}", "status": "active", "created_at": now(), "source": "mined from all labeled trades",
                  "evidence": ev}); r["plain"] = plain(r); L["rules"].append(r); have.add((r["feature"], r["op"]))

def revalidate(L, data):
    for r in L["rules"]:
        if r["status"] == "retired": continue
        ok, ev = evaluate_rule(r, data); r["evidence"] = ev; r["checked_at"] = now()
        if ok: r["status"] = "active"; r["fails"] = 0
        elif r["status"] == "active":
            r["fails"] = r.get("fails", 0) + 1
            if r["fails"] >= 2: r["status"] = "retired"; r["retired_at"] = now()
    act = [r for r in L["rules"] if r["status"] == "active"]
    for r in act[:-MAX_ACTIVE] if len(act) > MAX_ACTIVE else []: r["status"] = "probation"

# ------------------------------------------------------------------ model
def train_model(data):
    try:
        import numpy as np
        from sklearn.linear_model import LogisticRegression
        from sklearn.metrics import roc_auc_score
    except Exception as e:
        return {"status": "unavailable", "why": f"scikit-learn not installed ({e})"}
    n = len(data)
    if n < 60: return {"status": "waiting", "n": n, "why": f"needs 60 labeled trades, has {n}"}
    X = np.array([[num(d["f"].get(k)) if num(d["f"].get(k)) is not None else np.nan for k in FEATS] for d in data], dtype=float)
    y = np.array([d["win"] for d in data]); pnl = np.array([d["pnl"] for d in data])
    cut = int(n * 0.7)
    med = np.nanmedian(X[:cut], axis=0); med = np.where(np.isnan(med), 0, med)
    Xi = np.where(np.isnan(X), med, X)
    mu, sd = Xi[:cut].mean(0), Xi[:cut].std(0); sd = np.where(sd < 1e-9, 1, sd)
    Z = (Xi - mu) / sd
    if len(set(y[:cut])) < 2 or len(set(y[cut:])) < 2:
        return {"status": "waiting", "n": n, "why": "needs both wins and losses in train and test"}
    m = LogisticRegression(C=0.3, max_iter=500).fit(Z[:cut], y[:cut])
    p_tr, p_te = m.predict_proba(Z[:cut])[:, 1], m.predict_proba(Z[cut:])[:, 1]
    auc = float(roc_auc_score(y[cut:], p_te))
    best_t, best_v = 0.0, -1e9
    for t in np.quantile(p_tr, [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7]):
        kept = pnl[:cut][p_tr >= t]
        if len(kept) >= max(5, 0.3 * cut) and kept.mean() > best_v: best_t, best_v = float(t), float(kept.mean())
    kept_te = pnl[cut:][p_te >= best_t]
    all_mean, kept_mean = float(pnl[cut:].mean()), float(kept_te.mean()) if len(kept_te) else None
    use = auc >= 0.58 and kept_mean is not None and len(kept_te) >= 8 and (n - cut) >= 20 and kept_mean * 100 >= all_mean * 100 + 2
    top = sorted(zip(FEATS, m.coef_[0]), key=lambda x: -abs(x[1]))[:6]
    return {"status": "active" if use else "shadow", "n": n, "n_test": n - cut, "auc_test": round(auc, 3), "threshold": round(best_t, 4),
            "test_avg_pnl_all_pct": round(all_mean * 100, 2), "test_avg_pnl_kept_pct": None if kept_mean is None else round(kept_mean * 100, 2),
            "test_kept": int(len(kept_te)), "trained_at": now(),
            "why": "used as entry gate (beat taking every trade out-of-sample)" if use else "not used: did not beat taking every trade out-of-sample",
            "feats": FEATS, "mu": mu.tolist(), "sd": sd.tolist(), "med": med.tolist(), "coef": m.coef_[0].tolist(), "intercept": float(m.intercept_[0]),
            "top_factors": [{"feature": PLAIN.get(k, k), "direction": "helps" if w > 0 else "hurts", "weight": round(float(w), 3)} for k, w in top]}

def predict(model, feats):
    if not model or "coef" not in model: return None
    s = model["intercept"]
    for i, k in enumerate(model["feats"]):
        v = num(feats.get(k)); v = model["med"][i] if v is None else v
        s += model["coef"][i] * (v - model["mu"][i]) / model["sd"][i]
    return 1 / (1 + math.exp(-max(min(s, 40), -40)))

def research(c):
    """What-if stats for near-miss shadows (tokens that failed exactly one soft VAULT threshold). Report only."""
    out = {}
    for fail, n, avg, w in c.execute("""SELECT json_extract(feats,'$._near_miss'), COUNT(*), AVG(pnl_pct), AVG(win) FROM learn_trades
                                        WHERE kind='near_miss' GROUP BY 1"""):
        out[str(fail)] = {"n": n, "avg_pnl_pct": round((avg or 0) * 100, 2), "win_rate": round(w or 0, 3)}
    return out

def retrain(L=None):
    L = L or load(); c = conn()
    data = rows(c)
    revalidate(L, data)
    if len(data) >= 80: mine_rules(L, data)
    L["model"] = train_model(data)
    try: L["research"] = research(c)
    except Exception: pass
    agg = lambda q: c.execute(q).fetchone()
    tot = agg("SELECT COUNT(*), AVG(win), AVG(pnl_pct) FROM learn_trades WHERE kind IN ('trigger','deep_pass')")
    real = agg("SELECT COUNT(*), AVG(win), AVG(pnl_pct) FROM learn_trades WHERE real=1")
    L["stats"] = {"shadow_trades": tot[0], "shadow_win_rate": tot[1], "shadow_avg_pnl_pct": None if tot[2] is None else round(tot[2] * 100, 2),
                  "real_trades_logged": real[0], "rules_active": sum(r["status"] == "active" for r in L["rules"]),
                  "rules_probation": sum(r["status"] == "probation" for r in L["rules"]), "blocked_creators": len(L["blocked_creators"]),
                  "blocked_tokens": sum(1 for v in L["blocked_tokens"].values() if v.get("until", 0) > now()), "retrained_at": now()}
    wc = agg("SELECT COUNT(*), AVG(win), AVG(pnl_pct) FROM learn_trades WHERE kind='wallet_cluster'")
    L["stats"]["cluster_shadow_trades"] = wc[0]; L["stats"]["cluster_shadow_win_rate"] = wc[1]
    L["stats"]["cluster_shadow_avg_pnl_pct"] = None if wc[2] is None else round(wc[2] * 100, 2)
    c.close(); save(L); return L

if __name__ == "__main__":
    L = retrain(); print(json.dumps({k: L[k] for k in ("stats", "model")}, indent=1, default=str)[:3000])
