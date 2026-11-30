#!/usr/bin/env python3
"""Train/evaluate simple gradient-boosting models on the collector dataset (offline, no API calls, no LLM).
Run with the venv:  venv/bin/python train_eval.py [--target rug_24h|runner_6h|up_1h|rug_1h]
Uses features from each token's FIRST snapshot (what the bot knew when it first saw the coin) and a
time-ordered split (train on older 70%, test on newest 30%) so results aren't inflated by look-ahead."""
import argparse, sqlite3, sys
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.metrics import roc_auc_score, precision_score, recall_score

sys.path.insert(0, "/workspace/memecoin-paper")
from mpaper import DB, SNAP_COLS, DERIVED_COLS

ap = argparse.ArgumentParser(); ap.add_argument("--target", default="rug_24h"); ap.add_argument("--threshold", type=float, default=0.5)
a = ap.parse_args()
c = sqlite3.connect(DB)
snap = pd.read_sql("""SELECT s.* FROM snapshots s JOIN (SELECT address, MIN(ts) mts FROM snapshots GROUP BY address) f
                      ON s.address=f.address AND s.ts=f.mts""", c).drop_duplicates("address")
out = pd.read_sql("SELECT * FROM outcomes", c)
df = snap.merge(out, on="address")
df["up_1h"] = (df["ret_1h"] > 0).astype(float).where(df["ret_1h"].notna())
need = "labeled_24h_at" if a.target in ("rug_24h", "runner_6h") else "labeled_1h_at"
df = df[df[need].notna() & df[a.target].notna()].sort_values("ts")
print(f"labeled rows for {a.target}: {len(df)}  positive rate: {df[a.target].mean() if len(df) else float('nan'):.3f}")
if len(df) < 200 or df[a.target].nunique() < 2:
    print("not enough labeled data yet (need >=200 rows with both classes); keep collecting."); sys.exit(0)
feats = [k for k in SNAP_COLS + DERIVED_COLS if k != "price"]
X, y = df[feats].astype(float), df[a.target].astype(int)
cut = int(len(df) * 0.7)
m = HistGradientBoostingClassifier(max_iter=200, learning_rate=0.05, max_depth=4)
m.fit(X.iloc[:cut], y.iloc[:cut])
p = m.predict_proba(X.iloc[cut:])[:, 1]; yt = y.iloc[cut:]
pred = (p >= a.threshold).astype(int)
print(f"test rows {len(yt)}  AUC {roc_auc_score(yt, p) if yt.nunique() > 1 else float('nan'):.3f}  "
      f"precision {precision_score(yt, pred, zero_division=0):.3f}  recall {recall_score(yt, pred, zero_division=0):.3f}")
try:
    from sklearn.inspection import permutation_importance
    imp = permutation_importance(m, X.iloc[cut:], yt, n_repeats=5, random_state=0)
    for name, v in sorted(zip(feats, imp.importances_mean), key=lambda t: -t[1])[:12]: print(f"  {name:32s} {v:+.4f}")
except Exception as e: print("importance failed:", e)
