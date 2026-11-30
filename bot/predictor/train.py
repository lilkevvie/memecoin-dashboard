"""Walk-forward training and promotion. Official numbers are always out-of-sample."""
from __future__ import annotations
import os, time
import numpy as np
from .features import FEATURE_NAMES, HORIZONS
from .model import Bundle, HorizonModel, BaseRateModel
from . import score as S
from . import patterns as P


def _xy(samples, horizon):
    X, y_up, y_hit, y_rug, mx, ts, pats, addrs = [], [], [], [], [], [], [], []
    for s in samples:
        lab = s["labels"].get(horizon)
        if not lab:
            continue
        X.append(s["x"]); y_up.append(lab["y_up"]); y_hit.append(lab["y_hit25"]); y_rug.append(lab["y_rug"])
        mx.append(max(0.0, lab["max_ret"])); ts.append(s["t"]); pats.append(s.get("pattern") or "unknown")
        addrs.append(s.get("address") or "")
    return (np.array(X, dtype=float) if X else np.zeros((0, len(FEATURE_NAMES))),
            {"up": np.array(y_up, int), "hit25": np.array(y_hit, int), "rug": np.array(y_rug, int)},
            np.array(mx, float), np.array(ts, int) if ts else np.array([], int), pats, addrs)


def _rows_from_pred(ts, pats, pred, ys, mx, horizon, addr=None):
    p_up, p_hit, p_rug, p_mx = pred["up"], pred["hit25"], pred["rug"], pred["max_ret"]
    rows = []
    for i in range(len(p_up)):
        conf = float(abs(p_up[i] - 0.5) * 2)
        rows.append({
            "ts": int(ts[i]), "scored_ts": int(ts[i]) + HORIZONS[horizon], "horizon": horizon,
            "address": (addr[i] if addr is not None else None),
            "p_up": float(p_up[i]), "y_up": int(ys["up"][i]),
            "p_hit25": float(p_hit[i]), "y_hit25": int(ys["hit25"][i]),
            "p_rug": float(p_rug[i]), "y_rug": int(ys["rug"][i]),
            "expected_max_gain_pct": float(p_mx[i] * 100), "max_ret": float(mx[i]),
            "direction": "up" if p_up[i] >= 0.5 else "down",
            "confidence": conf, "pattern": pats[i],
        })
    return rows


def thin_by_addr(rows):
    """One scored window per coin per horizon-length, so n is closer to independent events."""
    last, kept = {}, []
    for r in sorted(rows, key=lambda x: x["ts"]):
        hs = HORIZONS.get(r["horizon"], 300)
        key = (r.get("address"), r["horizon"])
        if r["ts"] - last.get(key, -10**18) >= hs:
            kept.append(r); last[key] = r["ts"]
    return kept


def walk_forward(samples, n_folds=5, min_train=400, purge_extra=60):
    """Time-ordered folds. Train on the past, score the next fold after a purge gap of the horizon.

    Returns (oos_rows, fold_metrics, last_models_by_horizon).
    """
    if not samples:
        return [], {}, {}
    t_all = [s["t"] for s in samples]
    t_min, t_max = min(t_all), max(t_all)
    span = t_max - t_min
    # fold edges
    edges = [t_min + int(span * i / n_folds) for i in range(n_folds + 1)]
    edges[-1] = t_max + 1
    oos = []
    fold_metrics = {h: [] for h in HORIZONS}
    last_models = {}
    for h, hs in HORIZONS.items():
        X, ys, mx, ts, pats, addrs = _xy(samples, h)
        if len(X) < min_train:
            continue
        for k in range(1, n_folds):
            cut = edges[k]
            train = ts < (cut - hs - purge_extra)
            test = (ts >= cut) & (ts < edges[k + 1])
            if train.sum() < min_train or test.sum() < 40:
                continue
            m = HorizonModel(h).fit(X[train], {t: ys[t][train] for t in ys}, mx[train])
            last_models[h] = m
            pred = m.predict(X[test])
            rows = _rows_from_pred(ts[test], [pats[i] for i in np.where(test)[0]], pred,
                                   {t: ys[t][test] for t in ys}, mx[test], h,
                                   addr=[addrs[i] for i in np.where(test)[0]])
            oos.extend(rows)
            fold_metrics[h].append({"fold": k, "train_n": int(train.sum()), "test_n": int(test.sum()),
                                    "cut": int(cut), **S._one(rows, 0.60)})
    return oos, fold_metrics, last_models


def holdout_eval(samples, holdout_frac=0.25, min_train=400):
    """Train on the earlier (1-frac), test on the newest frac, purged by horizon. Used for promotion."""
    results = {}
    models = {}
    bases = {}
    for h, hs in HORIZONS.items():
        X, ys, mx, ts, pats, addrs = _xy(samples, h)
        if len(X) < min_train * 2:
            continue
        order = np.argsort(ts)
        X, mx, ts = X[order], mx[order], ts[order]
        ys = {t: ys[t][order] for t in ys}
        pats = [pats[i] for i in order]
        addrs = [addrs[i] for i in order]
        cut_t = ts[int(len(ts) * (1 - holdout_frac))]
        train = ts < (cut_t - hs)
        test = ts >= cut_t
        if train.sum() < min_train or test.sum() < 40:
            continue
        m = HorizonModel(h).fit(X[train], {t: ys[t][train] for t in ys}, mx[train])
        b = BaseRateModel(h).fit(X[train], {t: ys[t][train] for t in ys}, mx[train])
        models[h] = m; bases[h] = b
        pred = m.predict(X[test]); bpred = b.predict(X[test])
        ta = [addrs[i] for i in np.where(test)[0]]
        rows = _rows_from_pred(ts[test], [pats[i] for i in np.where(test)[0]], pred,
                               {t: ys[t][test] for t in ys}, mx[test], h, addr=ta)
        brows = _rows_from_pred(ts[test], [pats[i] for i in np.where(test)[0]], bpred,
                                {t: ys[t][test] for t in ys}, mx[test], h, addr=ta)
        results[h] = {"model": S._one(rows, 0.60), "baseline": S._one(brows, 0.60),
                      "train_n": int(train.sum()), "test_n": int(test.sum()), "cut_t": int(cut_t)}
    return models, bases, results


def historical_library(samples):
    lib = P.empty_library()
    for s in samples:
        for h, lab in s["labels"].items():
            P.update_library(lib, s.get("pattern") or "unknown", h,
                             lab["y_up"], lab["y_hit25"], lab["y_down25_first"], lab["y_rug"],
                             lab["max_ret"], lab["end_ret"], bucket="historical")
    return lib


def promote_check(holdout_results, current_metrics=None, min_n=80):
    """A bundle is promotable if at least two horizons beat the base-rate Brier on the holdout,
    and none of the short horizons (5m/15m/1h) is materially worse (Brier lift < -0.005).
    """
    beats = []
    notes = []
    short_ok = True
    for h, r in holdout_results.items():
        m = r["model"]
        ok, why = S.beats(m, (current_metrics or {}).get(h), min_n=min_n, min_brier_lift=0.0005)
        notes.append(f"{h}: {why} (n={m.get('n')})")
        if ok:
            beats.append(h)
        elif h in ("5m", "15m", "1h") and m.get("brier_lift") is not None and m["brier_lift"] < -0.005:
            short_ok = False
    if len(beats) >= 2 and short_ok:
        return True, "promoted on " + ",".join(beats) + "; " + "; ".join(notes)
    return False, "not promoted; " + "; ".join(notes)


def fit_production(samples):
    """Fit on all currently labelled samples (used only after a holdout promotion check)."""
    models = {}
    meta = {"trained_at": int(time.time()), "n_samples": len(samples)}
    for h in HORIZONS:
        X, ys, mx, ts, pats, addrs = _xy(samples, h)
        if len(X) < 200:
            continue
        models[h] = HorizonModel(h).fit(X, ys, mx)
        meta[f"n_{h}"] = int(len(X))
        meta[f"base_{h}"] = {t: float(ys[t].mean()) for t in ys}
    return models, meta


def run_historical(samples, version=None):
    """Full offline report + a candidate bundle if the holdout check passes.

    Official metrics = walk-forward OOS rows (never the training fold).
    """
    oos, folds, _ = walk_forward(samples)
    official = S.summarize(oos, 0.60)
    official["series"] = {h: S.series([r for r in oos if r["horizon"] == h], window_s=3600) for h in HORIZONS}
    official["note"] = ("Walk-forward out-of-sample only (never scored on the training fold). "
                        "n_windows counts every 3-minute stride, so neighboring windows on the same coin overlap. "
                        "n_thinned keeps one window per coin per horizon-length and is the more conservative sample size.")
    thinned = thin_by_addr(oos)
    official_thinned = S.summarize(thinned, 0.60)
    official["thinned"] = official_thinned
    models, bases, hold = holdout_eval(samples)
    ok, why = promote_check(hold)
    bundle = None
    if ok and models:
        keep = {h: models[h] for h, r in hold.items() if r["model"].get("beats_baseline_brier")}
        meta = {"promotion": why, "holdout": {h: {"train_n": r["train_n"], "test_n": r["test_n"],
                                                  "brier": r["model"].get("brier_up"),
                                                  "baseline_brier": r["model"].get("baseline_brier_up"),
                                                  "beats": r["model"].get("beats_baseline_brier")}
                                              for h, r in hold.items()},
                "kind": "holdout-trained (OOS-checked)",
                "horizons": list(keep.keys())}
        if keep:
            bundle = Bundle(keep, version=version or ("h-" + time.strftime("%Y%m%d-%H%M%S", time.gmtime())), meta=meta)
    lib = historical_library(samples)
    return {
        "official": official,
        "folds": folds,
        "holdout": {h: {k: v for k, v in r.items() if k in ("model", "baseline", "train_n", "test_n")} for h, r in hold.items()},
        "promoted": ok,
        "promotion_reason": why,
        "bundle": bundle,
        "library": lib,
        "n_samples": len(samples),
        "t_span": (samples[0]["t"], samples[-1]["t"]) if samples else None,
    }
