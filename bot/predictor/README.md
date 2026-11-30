# Bot 3 — Predictor

Paper-only pattern student. It never trades. See the bot README for design, metrics, and how it
is started. Modules:

- `features.py` — path features
- `patterns.py` — named scenarios + library
- `dataset.py` — causal samples from `ticks`, shared label function
- `model.py` — regularized logistic / ridge (numpy)
- `score.py` — Brier, calibration, accuracy vs baseline
- `train.py` — walk-forward + promotion gate
- `engine.py` / `run.py` — live loop
- `bootstrap.py` — offline seed train (`python3 bootstrap.py --db /path/to/collector.db`)
- `seed/` — committed starting model + historical walk-forward metrics (OOS only)

Runtime state: `bot/bot3/` (published as `botstate/bot3/`).
