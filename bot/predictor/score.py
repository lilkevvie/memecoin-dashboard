"""Honest scoring: accuracy, Brier, calibration, top-confidence precision, vs a base-rate baseline.

A prediction is only scored after its horizon has passed, using the path that
actually unfolded after the prediction was logged. Training-set (in-sample)
rows are never included in the official numbers.
"""
from __future__ import annotations
import math

HORIZONS = ("5m", "15m", "1h", "6h")


def brier(ps, ys):
    if not ps:
        return None
    return sum((p - y) ** 2 for p, y in zip(ps, ys)) / len(ps)


def baseline_brier(ys):
    """Brier of a model that always predicts the in-set base rate (the right baseline for probabilities)."""
    if not ys:
        return None
    p = sum(ys) / len(ys)
    return sum((p - y) ** 2 for y in ys) / len(ys)


def accuracy(pred, ys):
    if not pred:
        return None
    return sum(int(p == y) for p, y in zip(pred, ys)) / len(pred)


def majority_baseline_acc(ys):
    if not ys:
        return None
    p = sum(ys) / len(ys)
    # always predict the majority class
    maj = 1 if p >= 0.5 else 0
    return sum(int(y == maj) for y in ys) / len(ys)


def mae(hats, ys):
    if not hats:
        return None
    return sum(abs(h - y) for h, y in zip(hats, ys)) / len(hats)


def calibration(ps, ys, bins=10):
    """Reliability curve: for each predicted-probability bin, the observed frequency and count."""
    edges = [i / bins for i in range(bins + 1)]
    out = []
    for i in range(bins):
        lo, hi = edges[i], edges[i + 1]
        idx = [j for j, p in enumerate(ps) if (p >= lo and (p < hi or (i == bins - 1 and p <= hi)))]
        if not idx:
            out.append({"lo": lo, "hi": hi, "n": 0, "p_hat": None, "p_obs": None})
            continue
        hats = [ps[j] for j in idx]
        obs = [ys[j] for j in idx]
        out.append({
            "lo": lo, "hi": hi, "n": len(idx),
            "p_hat": sum(hats) / len(hats),
            "p_obs": sum(obs) / len(obs),
        })
    return out


def precision_recall(pred, ys, positive=1):
    tp = sum(1 for p, y in zip(pred, ys) if p == positive and y == positive)
    fp = sum(1 for p, y in zip(pred, ys) if p == positive and y != positive)
    fn = sum(1 for p, y in zip(pred, ys) if p != positive and y == positive)
    prec = tp / (tp + fp) if (tp + fp) else None
    rec = tp / (tp + fn) if (tp + fn) else None
    return {"precision": prec, "recall": rec, "tp": tp, "fp": fp, "fn": fn}


def summarize(rows, conf_threshold=0.60):
    """rows: dicts with p_up, y_up, p_hit25, y_hit25, p_rug, y_rug, expected_max_gain_pct, max_ret,
    direction ('up'/'down'), confidence, horizon. All already out-of-sample."""
    by = {h: [] for h in HORIZONS}
    for r in rows:
        h = r.get("horizon")
        if h in by:
            by[h].append(r)
    out = {"n_total": len(rows), "by_horizon": {}, "conf_threshold": conf_threshold}
    for h, rs in by.items():
        out["by_horizon"][h] = _one(rs, conf_threshold)
    # overall (pooled short horizons more than 6h — still report, with a note)
    out["overall"] = _one(rows, conf_threshold)
    return out


def _one(rs, conf_threshold):
    if not rs:
        return {"n": 0}
    y_up = [int(r["y_up"]) for r in rs]
    p_up = [float(r["p_up"]) for r in rs]
    hard = [1 if (r.get("direction") == "up" or r["p_up"] >= 0.5) else 0 for r in rs]
    y_hit = [int(r["y_hit25"]) for r in rs if r.get("y_hit25") is not None and r.get("p_hit25") is not None]
    p_hit = [float(r["p_hit25"]) for r in rs if r.get("y_hit25") is not None and r.get("p_hit25") is not None]
    y_rug = [int(r["y_rug"]) for r in rs if r.get("y_rug") is not None and r.get("p_rug") is not None]
    p_rug = [float(r["p_rug"]) for r in rs if r.get("y_rug") is not None and r.get("p_rug") is not None]
    maxs = [float(r["max_ret"]) for r in rs if r.get("max_ret") is not None and r.get("expected_max_gain_pct") is not None]
    hats = [(float(r["expected_max_gain_pct"]) or 0) / 100.0 for r in rs if r.get("max_ret") is not None and r.get("expected_max_gain_pct") is not None]

    # top-confidence: |p_up - 0.5|*2 >= threshold, or stored confidence
    top = [r for r in rs if float(r.get("confidence") or abs(r["p_up"] - 0.5) * 2) >= conf_threshold]
    top_y = [int(r["y_up"]) for r in top]
    top_hard = [1 if (r.get("direction") == "up" or r["p_up"] >= 0.5) else 0 for r in top]
    top_up = [r for r in top if (r.get("direction") == "up" or r["p_up"] >= 0.5)]
    top_dn = [r for r in top if not (r.get("direction") == "up" or r["p_up"] >= 0.5)]

    pr = precision_recall(hard, y_up, 1)
    base_up = sum(y_up) / len(y_up)
    d = {
        "n": len(rs),
        "base_rate_up": base_up,
        "direction_acc": accuracy(hard, y_up),
        "majority_baseline_acc": majority_baseline_acc(y_up),
        "majority_class": "up" if base_up >= 0.5 else "down",
        "brier_up": brier(p_up, y_up),
        "baseline_brier_up": baseline_brier(y_up),
        "up_precision": pr["precision"],
        "up_recall": pr["recall"],
        "up_base_rate": base_up,  # precision of a "always say up" policy equals this
        "calibration_up": calibration(p_up, y_up),
        "hit25": {
            "n": len(y_hit),
            "base_rate": (sum(y_hit) / len(y_hit)) if y_hit else None,
            "brier": brier(p_hit, y_hit) if y_hit else None,
            "baseline_brier": baseline_brier(y_hit) if y_hit else None,
        },
        "rug": {
            "n": len(y_rug),
            "base_rate": (sum(y_rug) / len(y_rug)) if y_rug else None,
            "brier": brier(p_rug, y_rug) if y_rug else None,
            "baseline_brier": baseline_brier(y_rug) if y_rug else None,
        },
        "max_gain_mae": mae(hats, maxs),
        "top_confidence": {
            "threshold": conf_threshold,
            "n": len(top),
            "direction_acc": accuracy(top_hard, top_y) if top else None,
            "up_precision": (precision_recall(top_hard, top_y, 1)["precision"] if top else None),
            "brier_up": brier([float(r["p_up"]) for r in top], top_y) if top else None,
            "n_up_calls": len(top_up),
            "up_call_precision": (sum(int(r["y_up"]) for r in top_up) / len(top_up) if top_up else None),
            "n_down_calls": len(top_dn),
            "down_call_precision": (sum(1-int(r["y_up"]) for r in top_dn) / len(top_dn) if top_dn else None),
        },
    }
    # "beats baseline" flags (honest: Brier lower is better; acc higher is better)
    if d["brier_up"] is not None and d["baseline_brier_up"] is not None:
        d["beats_baseline_brier"] = d["brier_up"] < d["baseline_brier_up"] - 1e-6
        d["brier_lift"] = d["baseline_brier_up"] - d["brier_up"]
    else:
        d["beats_baseline_brier"] = None
        d["brier_lift"] = None
    if d["direction_acc"] is not None and d["majority_baseline_acc"] is not None:
        d["beats_majority_acc"] = d["direction_acc"] > d["majority_baseline_acc"] + 1e-6
        d["acc_lift"] = d["direction_acc"] - d["majority_baseline_acc"]
    else:
        d["beats_majority_acc"] = None
        d["acc_lift"] = None
    return d


def beats(new, old, min_n=80, min_brier_lift=0.001):
    """True if `new` metrics (a _one() dict, preferably on a holdout) beat `old` enough to promote.

    old may be None (no current model) — then we only require beating the baseline and min_n.
    Compared on Brier for p_up (the proper score). Accuracy-alone can be gamed by always predicting down.
    """
    if not new or (new.get("n") or 0) < min_n:
        return False, f"holdout n={new.get('n') if new else 0} < {min_n}"
    if new.get("brier_up") is None or new.get("baseline_brier_up") is None:
        return False, "missing Brier"
    if new["brier_up"] > new["baseline_brier_up"] - min_brier_lift:
        return False, f"Brier {new['brier_up']:.4f} does not beat baseline {new['baseline_brier_up']:.4f}"
    if old and old.get("brier_up") is not None:
        if new["brier_up"] > old["brier_up"] - min_brier_lift:
            return False, f"Brier {new['brier_up']:.4f} does not beat current {old['brier_up']:.4f}"
    return True, "ok"


def series(rows, window_s=3600, bucket="end_ts"):
    """Accuracy / Brier over time, one point per window (for the dashboard chart)."""
    if not rows:
        return []
    rows = sorted(rows, key=lambda r: r.get(bucket) or r.get("scored_ts") or r.get("ts") or 0)
    t0 = (rows[0].get(bucket) or rows[0].get("scored_ts") or rows[0]["ts"])
    t1 = (rows[-1].get(bucket) or rows[-1].get("scored_ts") or rows[-1]["ts"])
    out = []
    t = t0
    i = 0
    while t <= t1:
        t_end = t + window_s
        chunk = []
        while i < len(rows):
            tt = rows[i].get(bucket) or rows[i].get("scored_ts") or rows[i]["ts"]
            if tt >= t_end:
                break
            if tt >= t:
                chunk.append(rows[i])
            i += 1
        if chunk:
            y = [int(r["y_up"]) for r in chunk]
            p = [float(r["p_up"]) for r in chunk]
            hard = [1 if r["p_up"] >= 0.5 else 0 for r in chunk]
            out.append({
                "t": t_end,
                "n": len(chunk),
                "acc": accuracy(hard, y),
                "brier": brier(p, y),
                "baseline_brier": baseline_brier(y),
                "majority_acc": majority_baseline_acc(y),
                "base_rate_up": sum(y) / len(y),
            })
        t = t_end
        # if we skipped ahead, don't rescan from 0
    return out
