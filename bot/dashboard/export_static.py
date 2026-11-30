#!/usr/bin/env python3
"""Optional: write a static copy of the dashboard (web/ + summary.json) to ./publish
so it can be hosted on any static HTTPS host (e.g. GitHub Pages). The frontend
automatically reads summary.json when there is no /api/summary. Re-run after each
bot cycle (e.g. from cron) to refresh the data. Publishing anywhere is a separate,
manual step that needs Kevin's OK."""
import json, os, shutil, sys
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import server
out = os.path.join(HERE, "publish")
os.makedirs(out, exist_ok=True)
for root, dirs, files in os.walk(server.WEB):
    rel = os.path.relpath(root, server.WEB)
    os.makedirs(os.path.join(out, rel), exist_ok=True)
    for f in files:
        shutil.copy2(os.path.join(root, f), os.path.join(out, rel, f))
tmp = os.path.join(out, "summary.json.tmp")
with open(tmp, "w") as fh:
    json.dump(server.build(), fh, separators=(",", ":"), default=str)
os.replace(tmp, os.path.join(out, "summary.json"))
print("static copy written to", out)
