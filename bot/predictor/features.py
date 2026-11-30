"""Feature extraction from a coin's recent tick path plus an optional snapshot."""
from __future__ import annotations
import math
from datetime import datetime, timezone
try:
    from zoneinfo import ZoneInfo
    CT = ZoneInfo("America/Chicago")
except Exception:
    from datetime import timedelta
    CT = timezone(timedelta(hours=-6))

# Fixed order used by the model. Do not reorder without bumping model_version.
FEATURE_NAMES = [
    "ret_30s", "ret_1m", "ret_2m", "ret_5m", "ret_15m",
    "max_15m", "min_15m", "range_15m", "dd_from_peak", "t_since_peak_s",
    "vol_ret", "accel_1m", "up_frac", "n_ticks",
    "vol_m5", "vol_h1", "vol_ratio", "log_vol_m5",
    "buys_m5", "sells_m5", "buy_ratio", "trades_m5",
    "log_liq", "liq_chg_5m", "liq_chg_15m",
    "log_mcap", "mcap_liq", "chg_m5",
    "hour_sin", "hour_cos",
    "log_age_min", "top10", "log_holders", "progress",
    "holder_growth", "sm_buyers",
    # pattern flags (mutually soft — a coin can be close to more than one)
    "pat_parabolic_spike", "pat_pump_and_dump", "pat_slow_grind",
    "pat_second_wave", "pat_dead_flat", "pat_slow_bleed",
    "pat_rug_shape", "pat_consolidation", "pat_early_lift", "pat_choppy",
]

HORIZONS = {"5m": 300, "15m": 900, "1h": 3600, "6h": 21600}


def _ret_at(ts, px, t_end, lag, p_end):
    """Return of price `lag` seconds before t_end, or None if no tick close enough."""
    if p_end is None or p_end <= 0:
        return None
    target = t_end - lag
    # last tick at or before target, not older than 90s (or 25% of lag)
    slop = max(90, lag * 0.25)
    j = None
    for i in range(len(ts) - 1, -1, -1):
        if ts[i] <= target:
            j = i
            break
    if j is None or target - ts[j] > slop or px[j] <= 0:
        return None
    return p_end / px[j] - 1.0


def _at_or_before(ts, xs, t, slop=120):
    j = None
    for i in range(len(ts) - 1, -1, -1):
        if ts[i] <= t:
            j = i
            break
    if j is None or t - ts[j] > slop:
        return None
    v = xs[j]
    if v is None:
        return None
    try:
        if v != v:  # NaN
            return None
    except Exception:
        return None
    return v


def _safe(x):
    if x is None:
        return None
    try:
        if x != x or x in (float("inf"), float("-inf")):
            return None
    except Exception:
        return None
    return float(x)


def _log(x):
    x = _safe(x)
    if x is None or x <= 0:
        return None
    return math.log(x)


def extract(ts, px, liq, vol_m5, vol_h1, buys, sells, chg_m5, mcap, t_now, snap=None, pattern_flags=None):
    """Build a feature dict at time t_now from parallel tick arrays (already sliced to lookback).

    Arrays must be sorted by ts and include the last tick at or before t_now.
    Missing values are None (the model imputes).
    """
    out = {k: None for k in FEATURE_NAMES}
    if not ts or not px:
        return out
    # last tick at or before t_now
    i = len(ts) - 1
    while i >= 0 and ts[i] > t_now:
        i -= 1
    if i < 0:
        return out
    t_end, p_end = ts[i], px[i]
    if not p_end or p_end <= 0:
        return out
    ts, px = ts[: i + 1], px[: i + 1]
    liq = liq[: i + 1] if liq is not None else [None] * len(ts)
    vol_m5 = vol_m5[: i + 1] if vol_m5 is not None else [None] * len(ts)
    vol_h1 = vol_h1[: i + 1] if vol_h1 is not None else [None] * len(ts)
    buys = buys[: i + 1] if buys is not None else [None] * len(ts)
    sells = sells[: i + 1] if sells is not None else [None] * len(ts)
    chg_m5 = chg_m5[: i + 1] if chg_m5 is not None else [None] * len(ts)
    mcap = mcap[: i + 1] if mcap is not None else [None] * len(ts)

    out["ret_30s"] = _ret_at(ts, px, t_end, 30, p_end)
    out["ret_1m"] = _ret_at(ts, px, t_end, 60, p_end)
    out["ret_2m"] = _ret_at(ts, px, t_end, 120, p_end)
    out["ret_5m"] = _ret_at(ts, px, t_end, 300, p_end)
    out["ret_15m"] = _ret_at(ts, px, t_end, 900, p_end)

    # path relative to a tick ~15m ago, or the first tick if shorter
    t0 = t_end - 900
    k0 = 0
    for k, t in enumerate(ts):
        if t >= t0:
            k0 = k
            break
    path = [p / p_end for p in px[k0:]]  # we'll use vs first of window for max/min
    p_ref = px[k0] if px[k0] > 0 else p_end
    rel = [p / p_ref - 1.0 for p in px[k0:]]
    if rel:
        mx, mn = max(rel), min(rel)
        out["max_15m"] = mx
        out["min_15m"] = mn
        out["range_15m"] = mx - mn
        # peak = argmax
        imax = max(range(len(rel)), key=lambda j: rel[j])
        peak_p = px[k0 + imax]
        out["dd_from_peak"] = p_end / peak_p - 1.0 if peak_p > 0 else 0.0
        out["t_since_peak_s"] = float(t_end - ts[k0 + imax])
        # 1-minute step returns for vol
        rets = []
        for j in range(k0 + 1, len(px)):
            if px[j - 1] > 0 and ts[j] - ts[j - 1] <= 120:
                rets.append(px[j] / px[j - 1] - 1.0)
        if len(rets) >= 3:
            mean = sum(rets) / len(rets)
            out["vol_ret"] = math.sqrt(sum((r - mean) ** 2 for r in rets) / len(rets))
        out["up_frac"] = sum(1 for r in rets if r > 0) / len(rets) if rets else None
    out["n_ticks"] = float(len(px) - k0)

    r1 = out["ret_1m"]
    r1_lag = _ret_at(ts, px, t_end - 60, 60, _at_or_before(ts, px, t_end - 60, slop=90) or 0)
    if r1 is not None and r1_lag is not None:
        out["accel_1m"] = r1 - r1_lag

    out["vol_m5"] = _safe(_at_or_before(ts, vol_m5, t_end))
    out["vol_h1"] = _safe(_at_or_before(ts, vol_h1, t_end))
    if out["vol_m5"] is not None and out["vol_h1"] is not None and out["vol_h1"] > 0:
        # 5m vol vs average 5m of the last hour
        out["vol_ratio"] = out["vol_m5"] / (out["vol_h1"] / 12.0)
    out["log_vol_m5"] = _log(out["vol_m5"])
    out["buys_m5"] = _safe(_at_or_before(ts, buys, t_end))
    out["sells_m5"] = _safe(_at_or_before(ts, sells, t_end))
    b, s = out["buys_m5"], out["sells_m5"]
    if b is not None and s is not None:
        tot = b + s
        out["buy_ratio"] = (b / tot) if tot > 0 else 0.5
        out["trades_m5"] = b + s
    out["log_liq"] = _log(_at_or_before(ts, liq, t_end))
    liq_now = _at_or_before(ts, liq, t_end)
    liq_5 = _at_or_before(ts, liq, t_end - 300, slop=150)
    liq_15 = _at_or_before(ts, liq, t_end - 900, slop=180)
    if liq_now and liq_5 and liq_5 > 0:
        out["liq_chg_5m"] = liq_now / liq_5 - 1.0
    if liq_now and liq_15 and liq_15 > 0:
        out["liq_chg_15m"] = liq_now / liq_15 - 1.0
    out["log_mcap"] = _log(_at_or_before(ts, mcap, t_end))
    m_now = _at_or_before(ts, mcap, t_end)
    if m_now and liq_now and liq_now > 0:
        out["mcap_liq"] = m_now / liq_now
    out["chg_m5"] = _safe(_at_or_before(ts, chg_m5, t_end))
    if out["chg_m5"] is not None and abs(out["chg_m5"]) > 3:
        # DexScreener sometimes reports this already as a fraction, sometimes as %
        if abs(out["chg_m5"]) > 1.5:
            out["chg_m5"] = out["chg_m5"] / 100.0

    try:
        dt = datetime.fromtimestamp(t_end, timezone.utc).astimezone(CT)
        ang = 2 * math.pi * dt.hour / 24.0
        out["hour_sin"] = math.sin(ang)
        out["hour_cos"] = math.cos(ang)
    except Exception:
        pass

    snap = snap or {}
    age = snap.get("age_min")
    if age is None and snap.get("created_ts") and t_end:
        age = (t_end - snap["created_ts"]) / 60.0
    out["log_age_min"] = _log(age) if age and age > 0 else None
    top10 = snap.get("top_10_holder_rate")
    if top10 is not None and top10 > 1:
        top10 = top10 / 100.0
    out["top10"] = _safe(top10)
    out["log_holders"] = _log(snap.get("holder_count") or snap.get("holders"))
    prog = snap.get("progress")
    if prog is not None and prog > 1.5:
        prog = prog / 100.0
    out["progress"] = _safe(prog)
    out["holder_growth"] = _safe(snap.get("holder_growth_15m"))
    out["sm_buyers"] = _safe(snap.get("sm_buyers_window"))

    if pattern_flags:
        for k, v in pattern_flags.items():
            key = "pat_" + k if not k.startswith("pat_") else k
            if key in out:
                out[key] = 1.0 if v else 0.0
    return out


def vector(feat):
    return [feat.get(k) for k in FEATURE_NAMES]


def compact(feat):
    """Drop Nones for storage."""
    return {k: (round(v, 6) if isinstance(v, float) else v) for k, v in feat.items() if v is not None}
