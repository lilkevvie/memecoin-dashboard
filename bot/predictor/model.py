"""Small, dependency-light models (numpy only): logistic regression per target and ridge for max gain.

Serialized to JSON so it is portable and auditable. Missing features are mean-imputed and
flagged. Kept simple on purpose: with tens of thousands of noisy rows a regularized linear
model with pattern flags is hard to overfit and easy to check.
"""
from __future__ import annotations
import json, math, time
import numpy as np
from .features import FEATURE_NAMES

TARGETS = ("up", "hit25", "rug")


def _prep_fit(X):
    X = np.array(X, dtype=float)
    miss = ~np.isfinite(X)
    mu = np.nanmean(np.where(miss, np.nan, X), axis=0)
    mu = np.where(np.isfinite(mu), mu, 0.0)
    Xf = np.where(miss, mu, X)
    # clip extreme values per column at 1st/99th pct
    lo = np.percentile(Xf, 1, axis=0)
    hi = np.percentile(Xf, 99, axis=0)
    Xf = np.clip(Xf, lo, hi)
    sd = Xf.std(axis=0)
    sd = np.where(sd > 1e-9, sd, 1.0)
    return mu, lo, hi, sd


def _transform(X, mu, lo, hi, sd):
    X = np.array(X, dtype=float)
    if X.ndim == 1:
        X = X[None, :]
    miss = ~np.isfinite(X)
    Xf = np.where(miss, mu, X)
    Xf = np.clip(Xf, lo, hi)
    Z = (Xf - mu) / sd
    return Z


def _sigmoid(z):
    return 1.0 / (1.0 + np.exp(-np.clip(z, -30, 30)))


def fit_logreg(Z, y, l2=1.0, iters=300, lr=0.5, w_sample=None):
    n, d = Z.shape
    w = np.zeros(d)
    p0 = min(max(float(np.mean(y)), 1e-4), 1 - 1e-4)
    b = math.log(p0 / (1 - p0))
    sw = np.ones(n) if w_sample is None else np.asarray(w_sample, float)
    sw = sw / sw.mean()
    # simple full-batch gradient descent with Adam-ish step decay; d is small
    m_w = np.zeros(d); v_w = np.zeros(d); m_b = 0.0; v_b = 0.0
    beta1, beta2, eps = 0.9, 0.999, 1e-8
    for t in range(1, iters + 1):
        p = _sigmoid(Z @ w + b)
        g = (p - y) * sw
        gw = Z.T @ g / n + l2 * w / n
        gb = g.mean()
        m_w = beta1 * m_w + (1 - beta1) * gw; v_w = beta2 * v_w + (1 - beta2) * gw * gw
        m_b = beta1 * m_b + (1 - beta1) * gb; v_b = beta2 * v_b + (1 - beta2) * gb * gb
        mhw = m_w / (1 - beta1 ** t); vhw = v_w / (1 - beta2 ** t)
        mhb = m_b / (1 - beta1 ** t); vhb = v_b / (1 - beta2 ** t)
        step = lr / math.sqrt(t)
        w -= step * mhw / (np.sqrt(vhw) + eps)
        b -= step * mhb / (math.sqrt(vhb) + eps)
    return w, b


def fit_ridge(Z, y, l2=10.0):
    n, d = Z.shape
    A = Z.T @ Z + l2 * np.eye(d)
    yc = y - y.mean()
    w = np.linalg.solve(A, Z.T @ yc)
    return w, float(y.mean())


class HorizonModel:
    """One horizon: p_up, p_hit25 (+25% before -25%), p_rug, and expected max gain."""

    def __init__(self, horizon):
        self.horizon = horizon
        self.mu = self.lo = self.hi = self.sd = None
        self.coef = {}
        self.ridge = None
        self.base = {}
        self.n_train = 0

    def fit(self, X, ys, max_ret):
        X = np.array(X, dtype=float)
        self.mu, self.lo, self.hi, self.sd = _prep_fit(X)
        Z = _transform(X, self.mu, self.lo, self.hi, self.sd)
        self.n_train = len(X)
        for t in TARGETS:
            y = np.array(ys[t], dtype=float)
            self.base[t] = float(y.mean()) if len(y) else 0.0
            if len(y) == 0 or y.min() == y.max():
                self.coef[t] = (np.zeros(Z.shape[1]), math.log(max(self.base[t], 1e-4) / max(1 - self.base[t], 1e-4)))
                continue
            # heavier L2 for rare targets
            l2 = 4.0 if self.base[t] < 0.1 or self.base[t] > 0.9 else 1.5
            self.coef[t] = fit_logreg(Z, y, l2=l2)
        mr = np.clip(np.array(max_ret, dtype=float), 0, 5.0)
        self.ridge = fit_ridge(Z, mr, l2=25.0)
        return self

    def predict(self, X):
        X = np.array(X, dtype=float)
        if X.ndim == 1:
            X = X[None, :]
        Z = _transform(X, self.mu, self.lo, self.hi, self.sd)
        out = {}
        for t in TARGETS:
            w, b = self.coef[t]
            out[t] = _sigmoid(Z @ np.asarray(w) + b)
        w, b0 = self.ridge
        out["max_ret"] = np.clip(Z @ np.asarray(w) + b0, 0, 5.0)
        return out

    def to_json(self):
        return {
            "horizon": self.horizon,
            "mu": self.mu.tolist(), "lo": self.lo.tolist(), "hi": self.hi.tolist(), "sd": self.sd.tolist(),
            "coef": {t: [np.asarray(w).tolist(), float(b)] for t, (w, b) in self.coef.items()},
            "ridge": [np.asarray(self.ridge[0]).tolist(), float(self.ridge[1])],
            "base": self.base, "n_train": self.n_train,
        }

    @classmethod
    def from_json(cls, d):
        m = cls(d["horizon"])
        m.mu = np.array(d["mu"]); m.lo = np.array(d["lo"]); m.hi = np.array(d["hi"]); m.sd = np.array(d["sd"])
        m.coef = {t: (np.array(w), float(b)) for t, (w, b) in d["coef"].items()}
        m.ridge = (np.array(d["ridge"][0]), float(d["ridge"][1]))
        m.base = d.get("base", {}); m.n_train = d.get("n_train", 0)
        return m

    def top_features(self, target="up", k=8):
        w, _ = self.coef.get(target, (None, None))
        if w is None:
            return []
        idx = np.argsort(-np.abs(w))[:k]
        return [{"feature": FEATURE_NAMES[i], "weight": float(w[i])} for i in idx]


class BaseRateModel:
    """The honest baseline: always predict the training base rate (and mean max gain)."""

    def __init__(self, horizon):
        self.horizon = horizon
        self.base = {}
        self.max_ret = 0.0

    def fit(self, X, ys, max_ret):
        for t in TARGETS:
            y = ys[t]
            self.base[t] = float(np.mean(y)) if len(y) else 0.0
        self.max_ret = float(np.mean(np.clip(max_ret, 0, 5))) if len(max_ret) else 0.0
        return self

    def predict(self, X):
        n = len(X)
        out = {t: np.full(n, self.base[t]) for t in TARGETS}
        out["max_ret"] = np.full(n, self.max_ret)
        return out


class Bundle:
    """All horizons + metadata. Saved as model.json."""

    def __init__(self, models=None, version=None, meta=None):
        self.models = models or {}
        self.version = version or time.strftime("%Y%m%d-%H%M%S", time.gmtime())
        self.meta = meta or {}

    def to_json(self):
        return {"version": self.version, "features": FEATURE_NAMES, "meta": self.meta,
                "models": {h: m.to_json() for h, m in self.models.items()}}

    def save(self, path):
        tmp = path + ".tmp"
        with open(tmp, "w") as fh:
            json.dump(self.to_json(), fh, separators=(",", ":"))
        import os
        os.replace(tmp, path)

    @classmethod
    def load(cls, path):
        with open(path) as fh:
            d = json.load(fh)
        if d.get("features") != FEATURE_NAMES:
            raise ValueError("feature list changed; retrain needed")
        return cls({h: HorizonModel.from_json(m) for h, m in d["models"].items()}, d.get("version"), d.get("meta", {}))
