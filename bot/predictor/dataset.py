"""Build labelled samples from the stored tick paths (historical) and label live predictions.

Same label function for history and live scoring, so the numbers mean the same thing.
"""
from __future__ import annotations
import sqlite3, time
from .features import extract, HORIZONS, FEATURE_NAMES, vector
from . import patterns as P

RUG_DROP = -0.60          # price fell 60%+ inside the horizon
RUG_LIQ_DROP = -0.70      # or pool liquidity fell 70%+ while price fell 30%+
HIT = 0.25


def label_path(t0, p0, l0, ts, px, liq, horizon_s, now=None):
    """Label the path strictly after t0 up to t0+horizon_s.

    Returns dict or None if not resolvable yet / data too thin.
    Early resolution: a confirmed rug can be scored before the horizon ends.
    """
    if p0 is None or p0 <= 0:
        return None
    t_end = t0 + horizon_s
    now = now if now is not None else time.time()
    idx = [i for i, t in enumerate(ts) if t0 < t <= t_end and px[i] and px[i] > 0]
    if not idx:
        return None if now < t_end + 600 else {"status": "no_data"}
    rel = [px[i] / p0 - 1.0 for i in idx]
    mx, mn = max(rel), min(rel)
    first_up = next((k for k, r in enumerate(rel) if r >= HIT), None)
    first_dn = next((k for k, r in enumerate(rel) if r <= -HIT), None)
    liq_min = None
    if l0 and l0 > 0 and liq is not None:
        ls = [liq[i] for i in idx if liq[i] is not None and liq[i] > 0]
        if ls:
            liq_min = min(ls) / l0 - 1.0
    rug = (mn <= RUG_DROP) or (liq_min is not None and liq_min <= RUG_LIQ_DROP and mn <= -0.30)

    last_t = ts[idx[-1]]
    slop = max(120, horizon_s * 0.15)
    complete = last_t >= t_end - slop
    if not complete:
        if rug:
            # rug confirmed early: down, rug, and +25-first only if it already hit
            return _lab(rel[-1], mx, mn, first_up, first_dn, True, "early_rug")
        if now < t_end + 600:
            return None                     # wait for more ticks
        return {"status": "incomplete"}     # coin stopped being tracked; excluded from scoring
    return _lab(rel[-1], mx, mn, first_up, first_dn, rug, "ok")


def _lab(end, mx, mn, fu, fd, rug, status):
    hit25 = fu is not None and (fd is None or fu <= fd)
    down_first = fd is not None and (fu is None or fd < fu)
    return {"status": status, "y_up": int(end > 0), "y_hit25": int(hit25), "y_down25_first": int(down_first),
            "y_rug": int(bool(rug)), "max_ret": float(mx), "min_ret": float(mn), "end_ret": float(end)}


def load_paths(conn, since=None, until=None, min_ticks=12, addresses=None):
    q = "SELECT address, ts, price, liq, mcap, vol_m5, vol_h1, buys_m5, sells_m5, chg_m5 FROM ticks WHERE price>0"
    args = []
    if since is not None:
        q += " AND ts>=?"; args.append(int(since))
    if until is not None:
        q += " AND ts<=?"; args.append(int(until))
    if addresses:
        q += " AND address IN (%s)" % ",".join("?" * len(addresses)); args.extend(addresses)
    q += " ORDER BY address, ts"
    paths = {}
    cur = None
    for row in conn.execute(q, args):
        a = row[0]
        if a != cur:
            cur = a
            paths[a] = {k: [] for k in ("ts", "px", "liq", "mcap", "v5", "v1", "b", "s", "c5")}
        p = paths[a]
        if p["ts"] and p["ts"][-1] == row[1]:
            continue
        p["ts"].append(row[1]); p["px"].append(row[2]); p["liq"].append(row[3]); p["mcap"].append(row[4])
        p["v5"].append(row[5]); p["v1"].append(row[6]); p["b"].append(row[7]); p["s"].append(row[8]); p["c5"].append(row[9])
    return {a: p for a, p in paths.items() if len(p["ts"]) >= min_ticks}


def load_snaps(conn, addresses):
    """Latest GMGN snapshot fields per address (holders, top10, progress, age...). Best-effort."""
    out = {}
    if not addresses:
        return out
    cols = ["holder_count", "top_10_holder_rate", "progress", "age_min", "holder_growth_15m", "sm_buyers_window"]
    have = {r[1] for r in conn.execute("PRAGMA table_info(snapshots)")}
    cols = [c for c in cols if c in have]
    if not cols:
        return out
    addrs = list(addresses)
    for i in range(0, len(addrs), 500):
        chunk = addrs[i:i + 500]
        q = (f"SELECT address, ts, {','.join(chr(34)+c+chr(34) for c in cols)} FROM snapshots WHERE address IN "
             f"({','.join('?' * len(chunk))}) ORDER BY address, ts")
        for row in conn.execute(q, chunk):
            out.setdefault(row[0], []).append((row[1], dict(zip(cols, row[2:]))))
    return out


def snap_at(snaps, t):
    """Most recent snapshot at or before t (no look-ahead)."""
    best = None
    for ts, d in snaps or []:
        if ts <= t:
            best = (ts, d)
        else:
            break
    if best is None:
        return {}
    d = dict(best[1])
    if d.get("age_min") is not None:
        d["age_min"] = d["age_min"] + (t - best[0]) / 60.0
    return d


def features_at(p, t, snap=None, lookback=1200):
    ts = p["ts"]
    # slice lookback window
    lo = 0
    while lo < len(ts) and ts[lo] < t - lookback:
        lo += 1
    hi = lo
    while hi < len(ts) and ts[hi] <= t:
        hi += 1
    if hi - lo < 3:
        return None
    sl = slice(lo, hi)
    f = extract(ts[sl], p["px"][sl], p["liq"][sl], p["v5"][sl], p["v1"][sl], p["b"][sl], p["s"][sl], p["c5"][sl],
                p["mcap"][sl], t, snap=snap)
    if t - ts[hi - 1] > 150:     # stale: last tick too old to call this "now"
        return None
    name, conf, fl = P.classify(f)
    for k, v in fl.items():
        f["pat_" + k] = v
    return f, name, conf, hi - 1


def build_samples(conn, since=None, until=None, stride=180, horizons=None, max_per_coin=400, now=None):
    """Walk every stored path; every `stride` seconds make a (features, labels per horizon) sample.

    Strictly causal: features use ticks <= t only; labels use ticks > t only.
    """
    horizons = horizons or HORIZONS
    now = now or time.time()
    paths = load_paths(conn, since=since, until=until)
    snaps = load_snaps(conn, paths.keys())
    out = []
    for a, p in paths.items():
        ts = p["ts"]
        t = ts[0] + 300
        n = 0
        while t <= ts[-1] and n < max_per_coin:
            r = features_at(p, t, snap_at(snaps.get(a), t))
            if r is None:
                t += stride; continue
            f, name, conf, i = r
            p0, l0 = p["px"][i], p["liq"][i]
            labs = {}
            for h, hs in horizons.items():
                lab = label_path(t, p0, l0, ts, p["px"], p["liq"], hs, now=now)
                if lab and lab.get("status") in ("ok", "early_rug"):
                    labs[h] = lab
            if labs:
                out.append({"address": a, "t": int(t), "x": vector(f), "pattern": name, "labels": labs})
                n += 1
            t += stride
    out.sort(key=lambda s: s["t"])
    return out
