"""bot2 learning: same post-mortem + time-split-validated rules + gated model as bot/learn.py, on MARKET + SOCIAL/NARRATIVE
features. Every bot2 paper trade and every bot2 shadow (safe candidate it did not take) is a labeled row in `b2_learn`
(collector.db, so it rides along with the dataset backups). Rules can only make entries stricter; nothing loosens safety."""
import json, math, os, sqlite3, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); BOT = os.path.dirname(HERE)
sys.path.insert(0, BOT)
import learn as L1
from narrative import CATEGORIES
LEARNED = os.path.join(HERE, "state", "learned.json")
DB = os.path.join(BOT, "data", "collector.db")

MARKET = ["liq_usd", "mcap_usd", "mcap_liq_ratio", "pair_age_min", "chg_m5", "chg_h1", "chg_h6", "vol_ratio", "bs_ratio", "rise_1m",
          "avg_trade_usd", "txns_h1", "holders", "top_holders_pct", "dev_bal_pct", "organic_buy_share", "net_buyers_5m", "traders_5m",
          "holder_chg_1h", "liq_chg_5m", "hour_utc", "size_pct_liq", "score_prior"]
SOCIAL = ["narr_cat_strength", "desc_len", "desc_words", "has_twitter", "twitter_kind", "has_telegram", "has_website", "real_website",
          "n_links", "real_socials", "name_len", "ticker_len", "name_has_digit", "copycats", "first_of_name", "x_followers", "x_account_age_d",
          "x_tweets", "tweet_likes", "tweet_reposts", "tweet_views", "tweet_author_followers", "jup_organic", "jup_verified",
          "gm_twitter_renames", "gm_twitter_dup", "gm_cto", "gm_dex_ad", "x_results", "x_mentions_1h", "x_velocity", "x_engagement",
          "x_authors", "x_top_followers", "social_score"] + [f"cat_{c}" for c in CATEGORIES]
FEATS = MARKET + SOCIAL
PLAIN = {**L1.PLAIN, "vol_ratio": "5-min volume vs 1-hour average", "bs_ratio": "5-min buys/sells", "txns_h1": "trades last hour",
         "top_holders_pct": "top-holder share (%)", "dev_bal_pct": "dev balance (%)", "organic_buy_share": "organic share of 1h buy volume",
         "net_buyers_5m": "net new buyers 5m", "traders_5m": "traders 5m", "holder_chg_1h": "holder change 1h (%)", "liq_chg_5m": "liquidity change 5m (%)",
         "size_pct_liq": "trade size / pool", "score_prior": "entry score", "narr_cat_strength": "narrative keyword strength",
         "desc_len": "description length", "desc_words": "description words", "has_twitter": "has X link", "twitter_kind": "X link type",
         "has_telegram": "has Telegram", "has_website": "has website", "real_website": "has a real website", "n_links": "number of social links",
         "real_socials": "real socials (X + site/TG)", "name_len": "name length", "ticker_len": "ticker length", "name_has_digit": "digit in ticker",
         "copycats": "same-ticker copycats seen", "first_of_name": "first coin with this ticker", "x_followers": "X followers of the coin account",
         "x_account_age_d": "X account age (days)", "x_tweets": "X posts by the coin account", "tweet_likes": "likes on the linked post",
         "tweet_reposts": "reposts on the linked post", "tweet_views": "views on the linked post", "tweet_author_followers": "followers of the linked post's author",
         "jup_organic": "Jupiter organic score", "jup_verified": "Jupiter verified", "gm_twitter_renames": "X handle renames (GMGN)",
         "gm_twitter_dup": "X handle reused by other coins (GMGN)", "gm_cto": "community takeover (GMGN)", "gm_dex_ad": "paid DexScreener ad (GMGN)",
         "x_results": "X search results (Kevin's feed)", "x_mentions_1h": "X mentions last hour", "x_velocity": "X mentions per hour",
         "x_engagement": "X engagement on mentions", "x_authors": "distinct X authors", "x_top_followers": "biggest X account mentioning it",
         "social_score": "social score", **{f"cat_{c}": f"narrative = {c}" for c in CATEGORIES}}
MAX_ACTIVE = 15

def now(): return int(time.time())
num = L1.num

def conn():
    c = sqlite3.connect(DB, timeout=30); c.execute("PRAGMA journal_mode=WAL")
    c.execute("""CREATE TABLE IF NOT EXISTS b2_learn(id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, real INTEGER, address TEXT, symbol TEXT,
        creator TEXT, category TEXT, opened_ts INTEGER, closed_ts INTEGER, pnl_pct REAL, pnl_usd REAL, win INTEGER, exit TEXT, feats TEXT, story TEXT)""")
    c.execute("CREATE INDEX IF NOT EXISTS ix_b2l ON b2_learn(opened_ts)"); c.commit(); return c

def load():
    if os.path.exists(LEARNED):
        try:
            with open(LEARNED) as fh: return json.load(fh)
        except Exception: pass
    return {"updated_at": None, "blocked_creators": {}, "blocked_tokens": {}, "rules": [], "model": None, "postmortems": [], "narratives": {}, "stats": {}}

def save(Lr):
    Lr["updated_at"] = now(); os.makedirs(os.path.dirname(LEARNED), exist_ok=True)
    tmp = LEARNED + ".tmp"
    with open(tmp, "w") as fh: json.dump(Lr, fh, indent=1, default=str)
    os.replace(tmp, LEARNED)

def record(c, kind, real, pos, pnl_pct, pnl_usd, exit_, closed_ts):
    c.execute("INSERT INTO b2_learn(kind,real,address,symbol,creator,category,opened_ts,closed_ts,pnl_pct,pnl_usd,win,exit,feats,story) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
              (kind, int(real), pos["address"], pos.get("symbol"), pos.get("creator"), (pos.get("story") or {}).get("category"), int(pos["opened_ts"]), int(closed_ts),
               pnl_pct, pnl_usd, int((pnl_usd if pnl_usd is not None else pnl_pct) > 0), exit_, json.dumps(pos.get("feats") or {}),
               json.dumps(pos.get("story") or {})))

def rows(c, limit=30000):
    out = []
    for k, r, a, cr, cat, o, p, w, f in c.execute("SELECT kind,real,address,creator,category,opened_ts,pnl_pct,win,feats FROM "
                                                 "(SELECT * FROM b2_learn ORDER BY id DESC LIMIT ?) ORDER BY opened_ts", (limit,)):
        try: fe = json.loads(f)
        except Exception: fe = {}
        out.append({"kind": k, "real": r, "address": a, "creator": cr, "cat": cat, "t": o, "pnl": p, "win": w, "f": fe})
    return out

def plain(rule):
    t = rule["threshold"]; ts = f"{t:.3g}" if abs(t) < 1000 else f"{t:,.0f}"
    return f"skip when {PLAIN.get(rule['feature'], rule['feature'])} {'is at least' if rule['op'] == '>=' else 'is at most'} {ts}"

def candidate_from_loss(feats, winners):
    best = None
    for k in FEATS:
        v = num(feats.get(k)); ws = sorted(x for x in (num(w["f"].get(k)) for w in winners) if x is not None)
        if v is None or len(ws) < 20 or k == "hour_utc": continue
        lo, hi = ws[int(len(ws) * 0.1)], ws[int(len(ws) * 0.9) - 1]; span = (ws[-1] - ws[0]) or 1e-9
        if v > hi: d, rule = (v - hi) / span, {"feature": k, "op": ">=", "threshold": round(hi + (v - hi) * 0.5, 6)}
        elif v < lo: d, rule = (lo - v) / span, {"feature": k, "op": "<=", "threshold": round(lo - (lo - v) * 0.5, 6)}
        else: continue
        if best is None or d > best[0]: best = (d, rule)
    return best[1] if best else None

def postmortem(Lr, c, pos, pnl_usd, exit_, winners_cache):
    """Called for every closed REAL bot2 trade. Rug-type exits block the deployer; a stop/alarm loss blocks the token for 2 h; one
    candidate rule per loss (probation until it is proven on past rows, same test as bot1)."""
    a = pos["address"]; lessons = []
    if pnl_usd > 0:
        lessons.append(f"win {pnl_usd:+.2f}")
    else:
        if "stop(" in exit_ or "alarm" in exit_:   # stopped out / alarm -> 2 h block (small time-exit losses don't block: scalper)
            Lr["blocked_tokens"][a] = {"until": now() + 2 * 3600, "why": f"lost {pnl_usd:+.2f} ({exit_.split('|')[-1][:30]})", "symbol": pos.get("symbol")}
        rug = any(x in exit_ for x in ("alarm_liquidity_pulled", "alarm_price_collapse"))
        cr = pos.get("creator")
        if cr and rug:
            Lr["blocked_creators"][cr] = {"ts": now(), "why": "rug-type exit (" + exit_.split("|")[0] + ")", "symbol": pos.get("symbol")}
            lessons.append(f"blocked deployer {cr[:6]}…")
        cand = candidate_from_loss(pos.get("feats") or {}, winners_cache)
        if cand:
            key = (cand["feature"], cand["op"])
            if not any((r["feature"], r["op"]) == key and r["status"] != "retired" for r in Lr["rules"]):
                cand.update({"id": f"N{len(Lr['rules']) + 1}", "status": "probation", "created_at": now(),
                             "source": f"loss on #{pos.get('trade_id')} {pos.get('symbol')}", "evidence": None}); cand["plain"] = plain(cand)
                Lr["rules"].append(cand); lessons.append(f"candidate rule {cand['id']}: {cand['plain']}")
    pm = {"ts": now(), "trade_id": pos.get("trade_id"), "symbol": pos.get("symbol"), "category": (pos.get("story") or {}).get("category"),
          "pnl_usd": round(pnl_usd, 4), "exit": exit_, "lesson": "; ".join(lessons) or "logged"}
    Lr["postmortems"] = ([pm] + Lr["postmortems"])[:60]
    return pm

def mine_rules(Lr, data):
    have = {(r["feature"], r["op"]) for r in Lr["rules"] if r["status"] != "retired"}; found = []
    for k in FEATS:
        if k == "hour_utc": continue
        vals = sorted(x for x in (num(d["f"].get(k)) for d in data) if x is not None)
        if len(vals) < 80: continue
        qs = (0.5,) if set(vals) <= {0.0, 1.0} else (0.1, 0.2, 0.8, 0.9)
        for q in qs:
            t = vals[int(len(vals) * q)]; ops = ("<=", ">=") if q == 0.5 else (("<=",) if q < 0.5 else (">=",))
            for op in ops:
                if (k, op) in have: continue
                r = {"feature": k, "op": op, "threshold": t}
                ok, ev = L1.evaluate_rule(r, data, min_half=25, min_gap=4.0)
                if ok: found.append((sum(ev[h]["rest_avg_pnl_pct"] - ev[h]["blocked_avg_pnl_pct"] for h in ("older", "newer")), r, ev))
    found.sort(key=lambda x: -x[0])
    for gap, r, ev in found[:3]:
        if (r["feature"], r["op"]) in have: continue
        r.update({"id": f"N{len(Lr['rules']) + 1}", "status": "active", "created_at": now(), "source": "mined from bot2 trades + shadows", "evidence": ev})
        r["plain"] = plain(r); Lr["rules"].append(r); have.add((r["feature"], r["op"]))

def revalidate(Lr, data):
    for r in Lr["rules"]:
        if r["status"] == "retired": continue
        ok, ev = L1.evaluate_rule(r, data, min_half=10, min_gap=3.0); r["evidence"] = ev; r["checked_at"] = now()
        if ok: r["status"] = "active"; r["fails"] = 0
        elif r["status"] == "active":
            r["fails"] = r.get("fails", 0) + 1
            if r["fails"] >= 2: r["status"] = "retired"; r["retired_at"] = now()
    act = [r for r in Lr["rules"] if r["status"] == "active"]
    for r in act[:-MAX_ACTIVE] if len(act) > MAX_ACTIVE else []: r["status"] = "probation"
    # keep the list bounded: drop old probation rules that never proved themselves
    keep = [r for r in Lr["rules"] if r["status"] != "probation" or now() - r.get("created_at", now()) < 12 * 3600]
    Lr["rules"] = keep[-200:]

def train_model(data):
    try:
        import numpy as np
        from sklearn.linear_model import LogisticRegression
        from sklearn.metrics import roc_auc_score
    except Exception as e:
        return {"status": "unavailable", "why": f"scikit-learn not installed ({e})"}
    n = len(data)
    if n < 150: return {"status": "waiting", "n": n, "why": f"needs 150 labeled trades/shadows, has {n}"}
    X = np.array([[num(d["f"].get(k)) if num(d["f"].get(k)) is not None else np.nan for k in FEATS] for d in data], dtype=float)
    X = np.sign(X) * np.log1p(np.abs(X))          # heavy-tailed counts (followers, views, liquidity) -> log scale
    y = np.array([d["win"] for d in data]); pnl = np.array([d["pnl"] for d in data]); cut = int(n * 0.7)
    med = np.nanmedian(X[:cut], axis=0); med = np.where(np.isnan(med), 0, med); Xi = np.where(np.isnan(X), med, X)
    mu, sd = Xi[:cut].mean(0), Xi[:cut].std(0); sd = np.where(sd < 1e-9, 1, sd); Z = (Xi - mu) / sd
    if len(set(y[:cut])) < 2 or len(set(y[cut:])) < 2: return {"status": "waiting", "n": n, "why": "needs wins and losses in train and test"}
    m = LogisticRegression(C=0.2, max_iter=800).fit(Z[:cut], y[:cut])
    p_tr, p_te = m.predict_proba(Z[:cut])[:, 1], m.predict_proba(Z[cut:])[:, 1]; auc = float(roc_auc_score(y[cut:], p_te))
    best_t, best_v = 0.0, -1e9
    for t in np.quantile(p_tr, [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7]):
        kept = pnl[:cut][p_tr >= t]
        if len(kept) >= max(10, 0.25 * cut) and kept.mean() > best_v: best_t, best_v = float(t), float(kept.mean())
    kept_te = pnl[cut:][p_te >= best_t]; all_mean = float(pnl[cut:].mean()); kept_mean = float(kept_te.mean()) if len(kept_te) else None
    use = auc >= 0.56 and kept_mean is not None and len(kept_te) >= 15 and (n - cut) >= 45 and kept_mean * 100 >= all_mean * 100 + 1.5
    soc = set(SOCIAL); top = sorted(zip(FEATS, m.coef_[0]), key=lambda x: -abs(x[1]))[:8]
    w_soc = float(sum(abs(w) for k, w in zip(FEATS, m.coef_[0]) if k in soc)); w_all = float(sum(abs(w) for w in m.coef_[0])) or 1.0
    return {"status": "active" if use else "shadow", "n": n, "n_test": n - cut, "auc_test": round(auc, 3), "threshold": round(best_t, 4),
            "test_avg_pnl_all_pct": round(all_mean * 100, 2), "test_avg_pnl_kept_pct": None if kept_mean is None else round(kept_mean * 100, 2),
            "test_kept": int(len(kept_te)), "trained_at": now(), "social_weight_share": round(w_soc / w_all, 3),
            "why": "used as entry gate (beat taking every trade out-of-sample)" if use else "not used yet: did not beat taking every trade out-of-sample",
            "feats": FEATS, "mu": mu.tolist(), "sd": sd.tolist(), "med": med.tolist(), "coef": m.coef_[0].tolist(), "intercept": float(m.intercept_[0]), "log1p": True,
            "top_factors": [{"feature": PLAIN.get(k, k), "kind": "social" if k in soc else "market", "direction": "helps" if w > 0 else "hurts", "weight": round(float(w), 3)} for k, w in top]}

def predict(model, feats):
    if not model or "coef" not in model: return None
    s = model["intercept"]
    for i, k in enumerate(model["feats"]):
        v = num(feats.get(k))
        if v is not None and model.get("log1p"): v = math.copysign(math.log1p(abs(v)), v)
        v = model["med"][i] if v is None else v
        s += model["coef"][i] * (v - model["mu"][i]) / model["sd"][i]
    return 1 / (1 + math.exp(-max(min(s, 40), -40)))

def blocked_by_rules(Lr, feats):
    for r in Lr.get("rules", []):
        if r["status"] == "active" and L1.matches(r, feats): return r
    return None

def narratives(c):
    out = {}
    for cat, kind, n, w, p in c.execute("SELECT COALESCE(category,'unknown'), CASE WHEN real=1 THEN 'real' ELSE 'shadow' END, COUNT(*), AVG(win), AVG(pnl_pct) "
                                        "FROM b2_learn GROUP BY 1,2"):
        out.setdefault(cat, {})[kind] = {"n": n, "win_rate": round(w or 0, 3), "avg_pnl_pct": round((p or 0) * 100, 2)}
    return out

def retrain(Lr=None):
    Lr = Lr or load(); c = conn(); data = rows(c)
    revalidate(Lr, data)
    if len(data) >= 200: mine_rules(Lr, data)
    Lr["model"] = train_model(data)
    Lr["narratives"] = narratives(c)
    agg = lambda q: c.execute(q).fetchone()
    tot = agg("SELECT COUNT(*), AVG(win), AVG(pnl_pct) FROM b2_learn"); real = agg("SELECT COUNT(*), AVG(win), AVG(pnl_pct) FROM b2_learn WHERE real=1")
    Lr["stats"] = {"rows": tot[0], "win_rate": tot[1], "avg_pnl_pct": None if tot[2] is None else round(tot[2] * 100, 2),
                   "real_rows": real[0], "real_win_rate": real[1], "real_avg_pnl_pct": None if real[2] is None else round(real[2] * 100, 2),
                   "rules_active": sum(r["status"] == "active" for r in Lr["rules"]), "rules_probation": sum(r["status"] == "probation" for r in Lr["rules"]),
                   "blocked_creators": len(Lr["blocked_creators"]), "retrained_at": now()}
    Lr["blocked_tokens"] = {a: v for a, v in Lr["blocked_tokens"].items() if v.get("until", 0) > now()}
    c.close(); save(Lr); return Lr
