"""Bot 3 — Predictor.

A paper-only market-pattern student. It does not trade, hold coins, or send
orders. It writes a timestamped, falsifiable prediction first, then scores
that prediction when the horizon has passed. A new model is promoted only
if it beats both the current model and a base-rate baseline out of sample.
"""
__version__ = "1.0.0"
BOT_ID = "bot3"
BOT_LABEL = "Predictor"
