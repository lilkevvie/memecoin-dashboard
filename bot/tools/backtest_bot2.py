#!/usr/bin/env python3
"""Bot 2 entry/exit backtest on the dataset's DexScreener `ticks` (same cost model as the live book: mpaper.costs).
Every tick of every coin is a possible entry if it passes the pool filters + trigger; one position per coin at a time;
no cash limit (per-signal expected value). Split by entry time: older 60% / newer 40%.
Usage: python3 bot/tools/backtest_bot2.py path/to/collector.db"""
import collections, itertools, json, math, os, sqlite3, sys
BOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__))); sys.path.insert(0, BOT)
import mpaper as M
SOL = 70.0; SIZE = 150.0

def load(db):
    c = sqlite3.connect(db); T = collections.defaultdict(list)
    for a, ts, px, liq, mc, v5, v1, b, s, ch in c.execute(
            "SELECT address,ts,price,liq,mcap,vol_m5,vol_h1,buys_m5,sells_m5,chg_m5 FROM ticks WHERE src='dex' AND price>0 ORDER BY address,ts"):
        T[a].append((ts, px, liq, mc, v5, v1, b, s, ch))
    return T

BASE = dict(min_liq=30000, max_mcap=30e6, max_mcap_liq=30, min_bs=0.9, min_vr=0.5, min_chg=-2, max_chg=30, max_rise1m=0.15, min_buys=1,
            stop=-0.10, tp1=0.12, tp1_frac=0.5, tp2=0.30, trail=0.07, flat_min=12, flat_gain=0.03, max_hold=40, cooldown=5, liq_pull=-0.30,
            early_min=None, early_gain=None, min_txns5=0, size=SIZE)

def sim(T, P):
    out = []
    for a, ticks in T.items():
        meta = {"address": a}; i = 0; last_exit = -1e18; n = len(ticks); liq_last = None
        while i < n:
            ts, px, liq, mc, v5, v1, b, s, ch = ticks[i]
            liq = liq or liq_last; liq_last = liq
            ok = (liq and liq >= P["min_liq"] and mc and mc <= P["max_mcap"] and mc / liq <= P["max_mcap_liq"] and ts - last_exit >= P["cooldown"] * 60
                  and b is not None and s is not None and b >= P["min_buys"] and b >= P["min_bs"] * s and (b + s) >= P["min_txns5"]
                  and v5 is not None and v1 and v5 / (v1 / 12) >= P["min_vr"] and ch is not None and P["min_chg"] <= ch <= P["max_chg"])
            if ok:
                lo = min((x[1] for x in ticks[max(0, i - 5):i + 1] if ts - x[0] <= 60), default=px)
                ok = px / lo - 1 <= P["max_rise1m"]
            if not ok: i += 1; continue
            size = min(P["size"], liq * 0.005)
            gm, pf, pr, sl = M.costs(size, meta, SOL, liq); fill = px * (1 + sl); tok = (size - gm - pf - pr) / fill
            left, proceeds, peak, tier, j, why = tok, 0.0, px, 0, i + 1, None; last_px = px; e_liq = liq
            while j < n and left > 0:
                t2, p2, l2 = ticks[j][0], ticks[j][1], ticks[j][2] or liq_last
                age = (t2 - ts) / 60; g = p2 / fill - 1; peak = max(peak, p2); acts = []
                if age > P["max_hold"] + 10 and j > i + 1 and t2 - ticks[j - 1][0] > 900: break    # data gap
                if e_liq and l2 and l2 / e_liq - 1 <= P["liq_pull"]: acts = [(1, "alarm", True)]
                elif p2 / last_px - 1 <= -0.25: acts = [(1, "alarm", True)]
                elif g <= P["stop"]: acts = [(1, "stop", True)]
                elif tier == 0 and g >= P["tp1"]: acts = [(P["tp1_frac"], "tp1", False)]
                elif tier >= 1 and (g >= P["tp2"] or p2 <= peak * (1 - P["trail"]) or g <= 0): acts = [(1, "tp/trail", False)]
                elif tier == 0 and P["early_min"] and age >= P["early_min"] and g < P["early_gain"]: acts = [(1, "early_flat", False)]
                elif tier == 0 and P["flat_min"] and age >= P["flat_min"] and g < P["flat_gain"]: acts = [(1, "time_flat", False)]
                elif age >= P["max_hold"]: acts = [(1, "max_hold", False)]
                for frac, w, stop in acts:
                    amt = left * frac if frac < 1 else left; gross = amt * p2
                    g2, f2, r2, s2 = M.costs(gross, meta, SOL, l2 or e_liq, stop)
                    proceeds += max(gross * (1 - s2) - g2 - f2 - r2, 0); left -= amt; why = w
                    if w == "tp1": tier = 1
                last_px = p2; j += 1
            if left > 0:   # no exit inside the data: skip (unknown outcome)
                i = j; continue
            out.append((ts, (proceeds - size) / size, why, (ticks[j - 1][0] - ts) / 60))
            last_exit = ticks[j - 1][0]; i = j
    return sorted(out)

def report(out, label):
    if not out: return {"label": label, "n": 0}
    cut = int(len(out) * 0.6); hrs = max((out[-1][0] - out[0][0]) / 3600, 1e-9); r = {"label": label, "n": len(out), "per_hour": round(len(out) / hrs, 1)}
    for name, part in (("older", out[:cut]), ("newer", out[cut:])):
        pn = [x[1] for x in part]
        r[name] = {"n": len(pn), "win": round(sum(p > 0 for p in pn) / len(pn), 3), "avg_pct": round(100 * sum(pn) / len(pn), 2),
                   "usd_per_hour": round(sum(pn) * SIZE / max((part[-1][0] - part[0][0]) / 3600, 1e-9), 1)}
    r["exits"] = dict(collections.Counter(x[2] for x in out).most_common(6))
    return r

if __name__ == "__main__":
    T = load(sys.argv[1]); var = json.loads(sys.argv[2]) if len(sys.argv) > 2 else {}
    print(json.dumps(report(sim(T, {**BASE, **var}), json.dumps(var)), indent=None))
