#!/usr/bin/env python3
"""24/7 driver for the PAPER bot on GitHub Actions (plain Python, zero AI calls).

Default (since Nov 29, 2026 ~11 PM CT): runs bot/fast.py, the realtime asyncio engine, as one long-lived child.
Fallback / FAST_ENGINE=0: the old in-process clock with the legacy cadence:
  every minute   : `mpaper.py monitor`  (3 ticks, 20 s apart; no API calls when nothing is open)
  every 5 minutes: `mpaper.py cycle`    (collect + entries + exits + outcome labels)
  every 10 min   : export the dashboard + small state -> force-push one snapshot commit to `gh-pages`
  every 30 min   : back up the dataset (collector.db + decisions logs) as a release asset on `bot-data`
Runs for RUN_MIN minutes, queues its successor (workflow_dispatch) near the end, then does a final
snapshot + backup so the next run (which waits in the concurrency queue) resumes exactly where this one stopped.
Paper only: no wallets, no keys, no live trading. The only credential is the job's own GITHUB_TOKEN (env GH_TOKEN).
"""
import datetime as dt, glob, os, shutil, sqlite3, subprocess, sys, tarfile, threading, time, fcntl
BOT = os.path.dirname(os.path.abspath(__file__))
REPO = os.environ.get("GITHUB_REPOSITORY", "lilkevvie/memecoin-dashboard")
RUN_MIN = float(os.environ.get("RUN_MIN", "345"))
CHAIN_AT_MIN = float(os.environ.get("CHAIN_AT_MIN", "330"))
SITE = os.environ.get("SITE_DIR", os.path.join(os.environ.get("RUNNER_TEMP", "/tmp"), "site"))
PY = sys.executable
T0 = time.time()

def log(m): print(f"{dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')} [runner] {m}", flush=True)
def sh(cmd, **kw):
    r = subprocess.run(cmd, shell=True, capture_output=True, text=True, **kw)
    if r.returncode: log(f"cmd failed ({r.returncode}): {cmd.split(' ')[0]} ... {r.stderr.strip()[-400:]}")
    return r.returncode == 0

def lock(wait=150):
    fh = open(os.path.join(BOT, "state", ".cycle.lock"), "w"); t = time.time()
    while True:
        try: fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB); return fh
        except BlockingIOError:
            if time.time() - t > wait: fh.close(); return None
            time.sleep(1)

def snapshot():
    """Dashboard export + bot state -> single-commit force push to gh-pages (Pages source). Takes the bot lock
    so it never copies half-written state."""
    fh = lock()
    if fh is None: log("snapshot skipped: bot busy"); return False
    try:
        if not sh(f"{PY} {BOT}/dashboard/export_static.py", env=dict(os.environ, BOT_DIR=BOT)): return False
        if os.path.isdir(SITE): shutil.rmtree(SITE)
        shutil.copytree(os.path.join(BOT, "dashboard", "publish"), SITE)
        st = os.path.join(SITE, "botstate"); os.makedirs(os.path.join(st, "state"))
        for f in ("state.json", "equity.csv", "fills.csv", "trades.csv", "shadows.json"):
            p = os.path.join(BOT, "state", f)
            if os.path.exists(p): shutil.copy2(p, os.path.join(st, "state", f))
        for f in ("status.json", "watchlist.json", "learned.json", "live.json", "wallets.json"):
            p = os.path.join(BOT, f)
            if os.path.exists(p): shutil.copy2(p, os.path.join(st, f))
    finally: fh.close()
    open(os.path.join(SITE, ".nojekyll"), "w").close()
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    ok = sh("git init -q -b gh-pages && git add -A && "
            "git -c user.name='Memecoin Lab bot' -c user.email='noreply@users.noreply.github.com' "
            f"commit -qm 'live snapshot {stamp} (auto, single commit)' && "
            f"git push -q --force https://github.com/{REPO}.git HEAD:gh-pages", cwd=SITE)
    log(f"snapshot pushed={ok}"); return ok

def backup():
    """collector.db (consistent copy via sqlite backup API) + decisions logs -> release asset data-<ts>.tar.gz."""
    tmp = os.path.join(os.environ.get("RUNNER_TEMP", "/tmp"), "bk"); shutil.rmtree(tmp, ignore_errors=True); os.makedirs(tmp)
    fh = lock()
    if fh is None: log("backup skipped: bot busy"); return False
    try:
        os.makedirs(os.path.join(tmp, "data")); os.makedirs(os.path.join(tmp, "logs"))
        src = sqlite3.connect(os.path.join(BOT, "data", "collector.db")); dst = sqlite3.connect(os.path.join(tmp, "data", "collector.db"))
        src.backup(dst); dst.close(); src.close()
        for p in [os.path.join(BOT, "decisions.jsonl")] + glob.glob(os.path.join(BOT, "logs", "*")):
            if os.path.isfile(p): shutil.copy2(p, os.path.join(tmp, os.path.relpath(p, BOT)))
    finally: fh.close()
    name = "data-" + dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ") + ".tar.gz"
    out = os.path.join(os.environ.get("RUNNER_TEMP", "/tmp"), name)
    with tarfile.open(out, "w:gz", compresslevel=6) as t:
        for item in ("data", "logs", "decisions.jsonl"):
            if os.path.exists(os.path.join(tmp, item)): t.add(os.path.join(tmp, item), arcname=item)
    ok = sh(f"gh release upload bot-data {out} -R {REPO}")
    if ok:   # keep the newest 2 backups, delete older ones
        r = subprocess.run(f"gh release view bot-data -R {REPO} --json assets --jq '.assets[].name'", shell=True, capture_output=True, text=True)
        olds = sorted(n for n in r.stdout.split() if n.startswith("data-") and n.endswith(".tar.gz"))[:-2]
        for n in olds: sh(f"gh release delete-asset bot-data {n} -R {REPO} -y")
    os.remove(out); shutil.rmtree(tmp, ignore_errors=True)
    log(f"backup {name} uploaded={ok} ({os.path.getsize(os.path.join(BOT, 'data', 'collector.db')) / 1e6:.1f} MB db)"); return ok

FAST = os.environ.get("FAST_ENGINE", "1") == "1"

def code_hash():
    import hashlib
    h = hashlib.sha1()
    for p in sorted(glob.glob(os.path.join(BOT, "*.py"))):
        with open(p, "rb") as fh: h.update(fh.read())
    return h.hexdigest()

def main():
    """Default: the realtime engine (bot/fast.py) runs as one long-lived child and is restarted if it exits or its
    code changes on main. If it crashes 5 times within 30 minutes, the runner falls back to the legacy
    5-minute cycle + 1-minute monitor (mpaper.py) for the rest of this run."""
    os.makedirs(os.path.join(BOT, "logs"), exist_ok=True)
    procs = {"monitor": None, "cycle": None}
    def spawn(kind):
        p = procs[kind]
        if p is not None and p.poll() is None: return
        procs[kind] = subprocess.Popen([PY, os.path.join(BOT, "mpaper.py"), kind], cwd=BOT,
                                       stdout=open(os.path.join(BOT, "logs", f"{kind}.out"), "a"), stderr=subprocess.STDOUT)
    fast = None; crashes = []; legacy = not FAST; fast_hash = None
    def start_fast():
        nonlocal fast, fast_hash
        fast_hash = code_hash()
        fast = subprocess.Popen([PY, "-u", os.path.join(BOT, "fast.py")], cwd=BOT,
                                stdout=open(os.path.join(BOT, "logs", "fast.out"), "a"), stderr=subprocess.STDOUT)
        log(f"fast engine started pid={fast.pid}")
    def stop_fast(timeout=90):
        nonlocal fast
        if fast is not None and fast.poll() is None:
            fast.terminate()
            try: fast.wait(timeout=timeout)
            except subprocess.TimeoutExpired: fast.kill()
        fast = None
    chained = False; last_min = None; io = None
    log(f"start; run {RUN_MIN} min, chain at {CHAIN_AT_MIN} min, engine={'fast' if FAST else 'legacy'}")
    if legacy: spawn("cycle")
    while (time.time() - T0) / 60 < RUN_MIN:
        if not legacy:
            if fast is None or fast.poll() is not None:
                if fast is not None:
                    log(f"fast engine exited rc={fast.returncode}"); crashes.append(time.time())
                    crashes[:] = [c for c in crashes if time.time() - c < 1800]
                if len(crashes) >= 5:
                    legacy = True; fast = None; log("fast engine crashed 5x in 30 min -> legacy cycle/monitor for the rest of this run")
                    spawn("cycle")
                else:
                    time.sleep(5 if crashes else 0); start_fast()
        now_ = dt.datetime.now(dt.timezone.utc); m = int(now_.timestamp() // 60)
        if m != last_min:
            last_min = m; minute = now_.minute
            if minute % 5 == 4:   # hot-reload bot code from main (state is gitignored, so this never touches it)
                sh(f"git -C {os.path.dirname(BOT)} pull -q --ff-only origin main")
                if not legacy and fast is not None and code_hash() != fast_hash:
                    log("bot code changed on main -> restarting the fast engine"); stop_fast(); start_fast()
            if legacy:
                if minute % 5 == 0: spawn("cycle")
                spawn("monitor")
            jobs = ([snapshot] if minute % 10 == 3 else []) + ([backup] if minute % 30 == 17 else [])
            if jobs and (io is None or not io.is_alive()):
                io = threading.Thread(target=lambda js=jobs: [j() for j in js], daemon=True); io.start()
            if not chained and (time.time() - T0) / 60 >= CHAIN_AT_MIN:
                chained = sh(f"gh workflow run bot.yml -R {REPO} --ref main"); log(f"successor queued={chained}")
        time.sleep(5)
    log("run window over; stopping the engine, then final snapshot + backup")
    stop_fast()
    if io is not None: io.join(timeout=600)
    for p in procs.values():
        if p is not None:
            try: p.wait(timeout=240)
            except subprocess.TimeoutExpired: p.kill()
    snapshot(); backup()
    log("done")

if __name__ == "__main__":
    main()
