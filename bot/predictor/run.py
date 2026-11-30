#!/usr/bin/env python3
"""Entry point for bot3 (Predictor). One instance at a time via an exclusive lock.

Usage (from the bot/ directory, as the runner does):
    python3 -u predictor/run.py
Paper only: no trades, no wallets, no paid APIs, no LLM.
"""
from __future__ import annotations
import fcntl, os, signal, sys, time
HERE = os.path.dirname(os.path.abspath(__file__))
BOT = os.path.dirname(HERE)
if BOT not in sys.path:
    sys.path.insert(0, BOT)
from predictor import paths
from predictor.engine import Engine, STOP
import predictor.engine as E

def main():
    paths.ensure()
    lock = open(paths.LOCK_FILE, "a+")   # not "w": a duplicate spawn must not wipe the running predictor's pid
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        lock.seek(0); lock.write(str(os.getpid())); lock.truncate(); lock.flush()
        try:   # code version of this process, so fast.py can restart a predictor left running on old code
            import glob, hashlib
            h = hashlib.sha1()
            for p in sorted(glob.glob(os.path.join(HERE, "*.py"))):
                with open(p, "rb") as fh: h.update(fh.read())
            with open(os.path.join(paths.STATE, ".code_version"), "w") as fh: fh.write(h.hexdigest()[:12])
        except Exception:
            pass
    except BlockingIOError:
        print(time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
              "[bot3] another predictor is running; exiting", flush=True)
        sys.exit(0)
    def stop(*_):
        E.STOP = True
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        Engine().run()
    finally:
        try:
            lock.close()
        except Exception:
            pass

if __name__ == "__main__":
    main()
