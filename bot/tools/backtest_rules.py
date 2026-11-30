#!/usr/bin/env python3
"""Backtest entry/exit rule variants on our own stored DexScreener ticks (collector.db `ticks`), with the bot's cost model.

Entries tested:
  A) every REAL + SHADOW entry the bot actually made (learn_trades: real, trigger, deep_pass, near_miss, wallet_cluster)
  B) synthetic LIVE-trigger entries replayed from ticks (5m volume >= 3x 1h average, buys > sells, liq >= $15k,
     mcap $30k-$5M; at most one per coin per 2 h). No GMGN safety data here, so B is wider than what VAULT lets through.
Each variant is scored per time half (older 60% / newer 40%) like learn.py; a variant only "passes" if avg net P&L
after costs beats the baseline in BOTH halves.  Paper research only; reads the local dataset, no network.
Usage: python3 backtest_rules.py /path/to/collector.db [sol_usd] [only_variant_prefix]
"""
import bisect, collections, json, math, sqlite3, sys
DB = sys.argv[1]; SOL = float(sys.argv[2]) if len(sys.argv) > 2 else 70.0
SIZE = 10.0
FEE = {"gmgn": 0.01, "pump": 0.01, "prio_sol": 0.001, "slip_base": 0.01, "slip_stop": 0.02, "impact": 2.0}

def costs(notional, pump, liq, stop=False):
    gm = notional * FEE["gmgn"]; pf = notional * FEE["pump"] if pump else 0.0; pr = FEE["prio_sol"] * SOL
    slip = min(FEE["slip_base"] + (FEE["slip_stop"] if stop else 0) + (FEE["impact"] * notional / liq if liq else 0.05), 0.5)
    return gm + pf + pr, slip

c = sqlite3.connect(DB)
T = collections.defaultdict(list)
for ts, a, p, liq, mc, v5, v1, b, s, k in c.execute("SELECT ts,address,price,liq,mcap,vol_m5,vol_h1,buys_m5,sells_m5,k FROM ticks WHERE price>0 ORDER BY address, ts"):
    T[a].append((ts, p, liq or 0, mc or 0, v5, v1, b, s, k))
TS = {a: [x[0] for x in v] for a, v in T.items()}

def rise_before(a, i, secs):
    v = T[a]; t0 = v[i][0]
    j = bisect.bisect_left(TS[a], t0 - secs)
    if j >= i: return None
    lo = min(x[1] for x in v[j:i + 1])
    return v[i][1] / lo - 1 if lo else None

def simulate(a, t0, R):
    v = T.get(a)
    if not v: return None
    i = bisect.bisect_left(TS[a], t0)
    if i >= len(v) or v[i][0] - t0 > 90: return None
    pump = a.endswith("pump"); p0 = v[i][1]
    if R.get("max_rise") is not None:
        r = rise_before(a, i, R["rise_window"])
        if r is not None and r > R["max_rise"]: return {"skipped": "rise"}
    if R.get("confirm_s"):
        j = i
        while j + 1 < len(v) and v[j + 1][0] <= v[i][0] + R["confirm_s"]:
            j += 1
            if v[j][1] < p0 * (1 - R["hold_tol"]): return {"skipped": "no_hold"}
        if v[j][0] - v[i][0] < R["confirm_s"] * 0.6: return None
        i = j
    t_in, px, liq = v[i][0], v[i][1], v[i][2]
    if liq < R.get("min_liq", 0): return {"skipped": "liq"}
    fixed, slip = costs(SIZE, pump, liq)
    rt_est = 2 * (fixed / SIZE + slip)
    if R.get("max_rt_cost") and rt_est > R["max_rt_cost"]: return {"skipped": "cost"}
    fill = px * (1 + slip); tokens = (SIZE - fixed) / fill
    e0 = fill; st = {"left": tokens, "proceeds": 0.0}; tiers = [0.25, 0.60, 1.20]; done = 0; peak = fill; exits = []
    k0 = v[i][8]; sl = R.get("stop", -0.25); trail = 0.20
    def sell(n, p, why, stop, lq):
        n = min(n, st["left"]); g = n * p; f, s_ = costs(g, pump, lq, stop)
        st["proceeds"] += max(g * (1 - s_) - f, 0); st["left"] -= n; exits.append(why)
    last_t = t_in; last_p = px
    for x in v[i + 1:]:
        t, p, lq, _, v5, v1, b, s, k = x
        if t - t_in > 6 * 3600: break
        last_t, last_p = t, p
        peak = max(peak, p); r = p / e0 - 1
        if k and k0 and 1 - math.sqrt(k / k0) >= 0.02:
            sell(st["left"], p, "alarm_liq", True, lq); break
        stop_px = e0 * (1 + sl) if done == 0 else max(e0, peak * (1 - trail))
        if p <= stop_px:
            sell(st["left"], p, "stop" if done == 0 else "trail", True, lq); break
        while done < 3 and p >= e0 * (1 + tiers[done]) and st["left"] > 0:
            sell(tokens / 3 if done < 2 else st["left"], p, f"tier{done + 1}", False, lq); done += 1
        if st["left"] <= 1e-12: break
        if R.get("dead_min") and done == 0 and t - t_in >= R["dead_min"] * 60 and r < R["dead_gain"]:
            sell(st["left"], p, "dead_money", False, lq); break
    if st["left"] > 1e-12:
        if last_t - t_in < 6 * 3600 - 1800: return None      # path ends early (data gap / still open): not judged
        sell(st["left"], last_p, "time", False, liq)
    return {"pnl_pct": st["proceeds"] / SIZE - 1, "exit": "|".join(exits), "rt_cost": rt_est}

END = max(x[-1][0] for x in T.values()) if T else 0
real = [(a, int(o), k) for a, o, k in c.execute("SELECT address, opened_ts, kind FROM learn_trades WHERE opened_ts IS NOT NULL")]
syn = []; last = {}
for a, v in T.items():
    for x in v:
        t, p, liq, mc, v5, v1, b, s, k = x
        if not (v5 and v1 and b is not None and s is not None): continue
        if liq < 15000 or not (30000 <= mc <= 5_000_000): continue
        if v5 / (v1 / 12) >= 3 and b > s and t - last.get(a, 0) > 7200:
            last[a] = t; syn.append((a, t, "syn"))
# only entries whose full 6 h path is in the data (otherwise recent losers are judged and recent winners are not)
real = [e for e in real if e[1] <= END - 6 * 3600 - 120]; syn = [e for e in syn if e[1] <= END - 6 * 3600 - 120]
def split(ents):
    ents = sorted(ents, key=lambda e: e[1]); cut = int(len(ents) * 0.6); return ents[:cut], ents[cut:]

def run(ents, R, judged=None):
    """Per-signal accounting: a skipped signal counts as 0 P&L; signals without data are dropped for every variant."""
    rows = []
    for e in ents:
        if judged is not None and e not in judged: continue
        r = simulate(e[0], e[1], R)
        if r is None: continue
        rows.append((e, r))
    took = [r for e, r in rows if "pnl_pct" in r]
    sk = collections.Counter(r["skipped"] for e, r in rows if "skipped" in r)
    if not rows: return {"signals": 0}, set()
    res = {"signals": len(rows), "n": len(took), "skipped": dict(sk)}
    if took:
        res.update({"win": round(sum(r["pnl_pct"] > 0 for r in took) / len(took), 3),
                    "avg": round(sum(r["pnl_pct"] for r in took) / len(took) * 100, 2),
                    "per_signal": round(sum(r["pnl_pct"] for r in took) / len(rows) * 100, 2),
                    "sum_usd_at_10": round(sum(r["pnl_pct"] for r in took) * SIZE, 2),
                    "rt_cost_avg": round(sum(r["rt_cost"] for r in took) / len(took) * 100, 2),
                    "exits": collections.Counter(r["exit"].split("|")[-1] for r in took).most_common(4)})
    return res, {e for e, r in rows}

BASE = {"stop": -0.25}
VARIANTS = {"baseline (current rules)": BASE}
for w in (60, 180, 300):
    for mr in (0.15, 0.25, 0.40):
        VARIANTS[f"skip if up >{int(mr*100)}% in last {w//60}m"] = {**BASE, "max_rise": mr, "rise_window": w}
for cs in (60, 90):
    for tol in (0.03, 0.05):
        VARIANTS[f"confirm {cs}s, hold within -{int(tol*100)}%"] = {**BASE, "confirm_s": cs, "hold_tol": tol}
for dm in (30, 45, 60, 90, 120):
    for dg in (0.0, 0.10):
        VARIANTS[f"dead-money exit at {dm}m if < +{int(dg*100)}%"] = {**BASE, "dead_min": dm, "dead_gain": dg}
for s_ in (-0.15, -0.18, -0.20, -0.30):
    VARIANTS[f"stop {int(s_*100)}%"] = {**BASE, "stop": s_}
for ml in (20000, 30000, 50000):
    VARIANTS[f"min liquidity ${ml//1000}k"] = {**BASE, "min_liq": ml}
for ml in (20000, 30000):
    for dm in (45, 60):
        VARIANTS[f"combo: liq ${ml//1000}k + dead {dm}m <+10%"] = {**BASE, "min_liq": ml, "dead_min": dm, "dead_gain": 0.10}

out = {"n_entries": {"bot": len(real), "synthetic": len(syn), "data_end": END}}
for name, ents in (("bot entries (real+shadow)", real), ("synthetic LIVE triggers", syn)):
    a, b = split(ents); out[name] = {}
    (ba, ja), (bb, jb) = run(a, BASE), run(b, BASE)
    for vn, R in VARIANTS.items():
        ra, _ = run(a, R, ja); rb, _ = run(b, R, jb)
        ok = vn != "baseline (current rules)" and ra.get("n", 0) >= 5 and rb.get("n", 0) >= 5 and \
             ra["per_signal"] > ba["per_signal"] and rb["per_signal"] > bb["per_signal"]
        out[name][vn] = {"older": ra, "newer": rb, "beats_baseline_both_halves": ok}
print(json.dumps(out, indent=1, default=str))
