#!/usr/bin/env python3
"""Offline walk-forward train on collector.db (or a bot-data backup). Writes predictor/seed/."""
from __future__ import annotations
import argparse, os, sqlite3, sys, time
HERE = os.path.dirname(os.path.abspath(__file__))
BOT = os.path.dirname(HERE)
sys.path.insert(0, BOT)
from predictor.dataset import build_samples
from predictor.train import run_historical
from predictor.patterns import public_library
from predictor import paths
import json

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=os.environ.get("COLLECTOR_DB") or paths.DATA_DB)
    ap.add_argument("--stride", type=int, default=180)
    ap.add_argument("--out", default=paths.SEED_DIR)
    args = ap.parse_args()
    if not os.path.exists(args.db):
        sys.exit(f"no database at {args.db}")
    c = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True)
    t = time.time()
    samples = build_samples(c, stride=args.stride)
    c.close()
    print(f"samples {len(samples)} in {time.time()-t:.1f}s")
    t = time.time()
    R = run_historical(samples)
    print(f"train {time.time()-t:.1f}s promoted={R['promoted']}")
    print(R["promotion_reason"])
    os.makedirs(args.out, exist_ok=True)
    if R.get("bundle"):
        R["bundle"].save(os.path.join(args.out, "model.json"))
        print("wrote", os.path.join(args.out, "model.json"), R["bundle"].version, list(R["bundle"].models))
    pub = {k: v for k, v in R.items() if k not in ("bundle", "library", "folds")}
    pub["n_folds_ok"] = {h: len(v) for h, v in (R.get("folds") or {}).items()}
    with open(os.path.join(args.out, "historical_metrics.json"), "w") as fh:
        json.dump(pub, fh, indent=2, default=str)
    with open(os.path.join(args.out, "patterns.json"), "w") as fh:
        json.dump(public_library(R["library"]), fh, indent=2)
    print("wrote seed to", args.out)

if __name__ == "__main__":
    main()
