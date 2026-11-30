"""Named market-scenario classifier and the pattern library (observed outcome rates).

Rules are deliberately simple and readable: a coin is tagged with the single best-fitting
named pattern, plus a confidence. The library stores how often each pattern actually
hit +25% first, went up, or rugged, by horizon. Rates are updated only from
out-of-sample scored predictions (and from historical walk-forward, kept separately).
"""
from __future__ import annotations
from .features import _safe

# order is the tie-break priority when several rules fire (more specific first)
PATTERN_NAMES = [
    "rug_shape",
    "parabolic_spike",
    "pump_and_dump",
    "second_wave",
    "early_lift",
    "slow_grind",
    "slow_bleed",
    "consolidation",
    "choppy",
    "dead_flat",
    "unknown",
]

PLAIN = {
    "rug_shape": "Price or liquidity collapsed suddenly (classic rug / dump shape)",
    "parabolic_spike": "Sharp accelerating jump in the last few minutes",
    "pump_and_dump": "Already spiked, and has given back a large share of that spike",
    "second_wave": "Spiked, pulled back, and is trying to make a new push",
    "early_lift": "Just starting to move up, without a long prior run",
    "slow_grind": "Steady modest climb with buyers still in control",
    "slow_bleed": "Slow, steady selloff rather than a sudden crash",
    "consolidation": "A move already happened; the range has tightened",
    "choppy": "High back-and-forth movement, no clear direction",
    "dead_flat": "Almost no movement in the last 15 minutes",
    "unknown": "Not enough path to name a pattern yet",
}


def flags(feat):
    """Soft boolean flags used as model features (a coin may match more than one)."""
    r5 = feat.get("ret_5m") or 0.0
    r15 = feat.get("ret_15m") or 0.0
    r2 = feat.get("ret_2m") or 0.0
    r1 = feat.get("ret_1m") or 0.0
    mx = feat.get("max_15m") or 0.0
    mn = feat.get("min_15m") or 0.0
    dd = feat.get("dd_from_peak") or 0.0
    rng = feat.get("range_15m") or 0.0
    vol = feat.get("vol_ret") or 0.0
    acc = feat.get("accel_1m") or 0.0
    buy = feat.get("buy_ratio")
    liq5 = feat.get("liq_chg_5m") or 0.0
    tpeak = feat.get("t_since_peak_s") or 0.0

    f = {n: 0.0 for n in PATTERN_NAMES if n != "unknown"}
    if r5 <= -0.40 or r2 <= -0.30 or liq5 <= -0.50 and r5 <= -0.20:
        f["rug_shape"] = 1.0
    if r5 >= 0.25 and (acc > 0 or r2 >= 0.12):
        f["parabolic_spike"] = 1.0
    if mx >= 0.20 and dd <= -0.5 * max(mx, 1e-9) and tpeak >= 60:
        f["pump_and_dump"] = 1.0
    if mx >= 0.12 and dd <= -0.30 * mx and (r1 > 0 and (feat.get("ret_30s") or 0) > 0) and tpeak >= 90:
        f["second_wave"] = 1.0
    if r5 >= 0.08 and abs(r15 or 0) < 0.20 and r5 >= (r15 or 0) - 0.02:
        f["early_lift"] = 1.0
    if 0.03 <= r15 <= 0.20 and vol is not None and vol < 0.04 and (buy is None or buy >= 0.52):
        f["slow_grind"] = 1.0
    if r15 <= -0.08 and r5 > -0.25 and vol is not None and vol < 0.05:
        f["slow_bleed"] = 1.0
    if rng >= 0.12 and vol is not None and vol < 0.025 and tpeak >= 180:
        f["consolidation"] = 1.0
    if vol is not None and vol >= 0.05 and rng >= 0.10 and abs(r15) < 0.15:
        f["choppy"] = 1.0
    if abs(r15) < 0.05 and abs(r5) < 0.04 and (vol is None or vol < 0.02):
        f["dead_flat"] = 1.0
    return f


def classify(feat):
    """Return (name, confidence 0-1, flags). Confidence is a rough rule strength, not a probability."""
    f = flags(feat)
    r5 = feat.get("ret_5m")
    r15 = feat.get("ret_15m")
    if r5 is None and r15 is None and (feat.get("n_ticks") or 0) < 5:
        return "unknown", 0.2, f
    # pick the highest-priority flag that fired
    for name in PATTERN_NAMES:
        if name != "unknown" and f.get(name):
            # crude strength
            if name == "rug_shape":
                conf = min(1.0, abs(feat.get("ret_5m") or 0) / 0.5)
            elif name == "parabolic_spike":
                conf = min(1.0, (feat.get("ret_5m") or 0) / 0.4)
            elif name == "pump_and_dump":
                conf = min(1.0, abs(feat.get("dd_from_peak") or 0) / 0.4)
            else:
                conf = 0.55
            return name, max(0.35, min(0.95, conf)), f
    # nothing fired — pick dead_flat vs unknown vs choppy by range
    rng = feat.get("range_15m") or 0
    if rng < 0.05:
        return "dead_flat", 0.4, f
    if (feat.get("vol_ret") or 0) >= 0.03:
        return "choppy", 0.4, f
    return "unknown", 0.3, f


def empty_library():
    horizons = ["5m", "15m", "1h", "6h"]
    keys = ("n", "n_up", "n_hit25", "n_down25_first", "n_rug", "sum_max", "sum_end")
    lib = {}
    for name in PATTERN_NAMES:
        lib[name] = {
            "plain": PLAIN[name],
            "live": {h: {k: 0 for k in keys} for h in horizons},
            "historical": {h: {k: 0 for k in keys} for h in horizons},
        }
    return lib


def update_library(lib, pattern, horizon, y_up, y_hit25, y_down25_first, y_rug, max_ret, end_ret, bucket="live"):
    if pattern not in lib:
        lib[pattern] = empty_library()["unknown"]
        lib[pattern]["plain"] = PLAIN.get(pattern, pattern)
    slot = lib[pattern].setdefault(bucket, {}).setdefault(horizon, {k: 0 for k in
        ("n", "n_up", "n_hit25", "n_down25_first", "n_rug", "sum_max", "sum_end")})
    slot["n"] += 1
    slot["n_up"] += int(bool(y_up))
    slot["n_hit25"] += int(bool(y_hit25))
    slot["n_down25_first"] += int(bool(y_down25_first))
    slot["n_rug"] += int(bool(y_rug))
    slot["sum_max"] += float(max_ret or 0)
    slot["sum_end"] += float(end_ret or 0)


def rates(slot):
    n = slot.get("n") or 0
    if n <= 0:
        return {"n": 0}
    return {
        "n": n,
        "p_up": slot["n_up"] / n,
        "p_hit25": slot["n_hit25"] / n,
        "p_down25_first": slot["n_down25_first"] / n,
        "p_rug": slot["n_rug"] / n,
        "avg_max_pct": 100.0 * slot["sum_max"] / n,
        "avg_end_pct": 100.0 * slot["sum_end"] / n,
    }


def public_library(lib):
    """Dashboard-friendly view with rates, hiding raw counters."""
    out = []
    for name in PATTERN_NAMES:
        row = lib.get(name) or {}
        item = {"id": name, "plain": row.get("plain") or PLAIN.get(name, name), "live": {}, "historical": {}}
        for bucket in ("live", "historical"):
            for h, slot in (row.get(bucket) or {}).items():
                item[bucket][h] = rates(slot)
        out.append(item)
    return out
