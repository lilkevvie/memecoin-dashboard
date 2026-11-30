"""Live predictor loop. Reads bot1's free tick stream (collector.db + live.json); never places a trade."""
from __future__ import annotations
import json, os, time, traceback, uuid
from . import paths, store, patterns as P
from .features import HORIZONS, compact, vector
from .dataset import load_paths, load_snaps, snap_at, features_at, label_path, build_samples
from .model import Bundle
from . import train as T
from . import score as S

CFG = {
    "lookback_s": 1200,
    "predict_gap": {"5m": 300, "15m": 900, "1h": 1800, "6h": 7200},
    "max_new": {"5m": 80, "15m": 100, "1h": 120, "6h": 80},
    "score_every_s": 15,
    "predict_every_s": 20,
    "publish_every_s": 8,
    "retrain_every_s": 1200,
    "min_history_s": 180,
    "hot_window_s": 600,
    "mqtt_brokers": [("broker.hivemq.com", 8884, "/mqtt"), ("broker.emqx.io", 8084, "/mqtt")],
    "mqtt_topic": "mcl-efbf3b7d9825/v1/bot3",
}
STOP = False


def log(m):
    print(f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} [bot3] {m}", flush=True)


def _load_symbols():
    out = {}
    for path in (paths.WATCHLIST_FILE, paths.LIVE_FILE):
        d = store.load_json(path, {}) or {}
        items = d.get("watchlist") or d.get("items") or d.get("tokens") or []
        if isinstance(d, dict) and "positions" in d:
            for p in (d.get("positions") or []):
                if isinstance(p, dict) and p.get("address"):
                    out[p["address"]] = p.get("symbol") or out.get(p["address"])
        if isinstance(items, list):
            for it in items:
                if isinstance(it, dict) and it.get("address"):
                    out[it["address"]] = it.get("symbol") or it.get("sym") or out.get(it["address"])
        elif isinstance(items, dict):
            for a, it in items.items():
                if isinstance(it, dict):
                    out[a] = it.get("symbol") or it.get("sym") or out.get(a)
    return out


def _copy_seed():
    """First boot: copy the committed historical model / metrics / pattern library into runtime state."""
    paths.ensure()
    for name, dest in (("model.json", paths.MODEL_FILE), ("historical_metrics.json", os.path.join(paths.STATE, "historical.json")),
                       ("patterns.json", paths.PATTERNS_FILE)):
        src = os.path.join(paths.SEED_DIR, name)
        if os.path.exists(src) and not os.path.exists(dest):
            import shutil
            shutil.copy2(src, dest)
            log(f"seeded {name}")


def _load_bundle():
    if os.path.exists(paths.MODEL_FILE):
        try:
            return Bundle.load(paths.MODEL_FILE)
        except Exception as e:
            log(f"model load failed: {e}")
    seed = os.path.join(paths.SEED_DIR, "model.json")
    if os.path.exists(seed):
        try:
            return Bundle.load(seed)
        except Exception as e:
            log(f"seed model load failed: {e}")
    return None


def _hotness(p, now):
    """Recent 5m volume (or trade count) for ranking which coins to predict."""
    ts, v5, b, s = p["ts"], p["v5"], p["b"], p["s"]
    i = len(ts) - 1
    while i >= 0 and ts[i] > now:
        i -= 1
    if i < 0:
        return 0
    vol = v5[i] or 0
    trades = (b[i] or 0) + (s[i] or 0)
    recency = max(0, 1.0 - (now - ts[i]) / 180.0)
    return (vol or 0) + 20 * trades + 50 * recency


def _confidence(p_up, p_hit, p_rug, base_up=0.25):
    """How far the call is from an uninformative prediction. 0-1."""
    a = abs(p_up - 0.5) * 2
    b = abs((p_hit or 0) - 0.08) / 0.4
    c = abs((p_rug or 0) - 0.05) / 0.4
    return float(max(0.0, min(1.0, 0.7 * a + 0.2 * min(b, 1) + 0.1 * min(c, 1))))


def _pattern_prior(lib, pattern, horizon):
    """Fallback probabilities from the pattern library (historical rates, then live).

    `lib` may be the raw counter form or the public {p_up, n, ...} view.
    """
    row = (lib or {}).get(pattern) or {}
    for bucket in ("live", "historical"):
        slot = (row.get(bucket) or {}).get(horizon) or {}
        n = slot.get("n") or 0
        if n < 30:
            continue
        if "p_up" in slot:
            return {
                "p_up": slot.get("p_up") or 0,
                "p_hit25": slot.get("p_hit25") or 0,
                "p_rug": slot.get("p_rug") or 0,
                "expected_max_gain_pct": slot.get("avg_max_pct") or 0,
                "source": f"pattern:{bucket}", "n": n,
            }
        return {
            "p_up": (slot.get("n_up") or 0) / n,
            "p_hit25": (slot.get("n_hit25") or 0) / n,
            "p_rug": (slot.get("n_rug") or 0) / n,
            "expected_max_gain_pct": 100.0 * (slot.get("sum_max") or 0) / n,
            "source": f"pattern:{bucket}", "n": n,
        }
    return None


class Engine:
    def __init__(self):
        paths.ensure()
        _copy_seed()
        self.bundle = _load_bundle()
        self.lib = store.load_json(paths.PATTERNS_FILE, None)
        # patterns.json may be the public view; keep a raw library in memory for updates
        raw = store.load_json(os.path.join(paths.STATE, "library_raw.json"), None)
        self.raw_lib = raw or P.empty_library()
        if self.lib is None:
            seedp = os.path.join(paths.SEED_DIR, "patterns.json")
            self.lib = store.load_json(seedp, P.public_library(self.raw_lib))
        self.hist = store.load_json(os.path.join(paths.STATE, "historical.json"),
                                    store.load_json(os.path.join(paths.SEED_DIR, "historical_metrics.json"), {}))
        self.mq = []
        self.started = time.time()
        self.last = {"score": 0, "predict": 0, "publish": 0, "retrain": 0}
        self.counts = {"predictions": 0, "scored": 0, "promotions": 0}
        self.mqtt_start()
        log(f"start model={getattr(self.bundle, 'version', None)} horizons={list((self.bundle.models if self.bundle else {}) or {})}")

    def mqtt_start(self):
        try:
            import paho.mqtt.client as mqtt
        except Exception as e:
            log(f"paho-mqtt missing, live overlay off: {e}")
            return
        for host, port, path in CFG["mqtt_brokers"]:
            try:
                c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, transport="websockets",
                                client_id=f"mcl-bot3-{os.getpid()}-{port}")
                c.tls_set()
                c.ws_set_options(path=path)
                c.connect_async(host, port, keepalive=30)
                c.loop_start()
                self.mq.append((host, c))
            except Exception as e:
                log(f"mqtt {host} failed: {e}")

    # ---------- score open predictions ----------
    def score_due(self):
        cdb = store.collector()
        if cdb is None:
            return 0
        pc = store.db()
        open_ = store.open_preds(pc)
        if not open_:
            pc.close(); cdb.close(); return 0
        addrs = list({r["address"] for r in open_})
        # load from a bit before the oldest open pred
        oldest = min(r["ts"] for r in open_)
        paths_d = load_paths(cdb, since=oldest - 60, addresses=addrs, min_ticks=1)
        now = time.time()
        n = 0
        for rec in open_:
            p = paths_d.get(rec["address"])
            if not p:
                # if the horizon is long overdue with no ticks, mark incomplete
                if now > rec["ts"] + rec["horizon_s"] + 900:
                    store.mark_scored(pc, rec["id"], {"status": "incomplete"}, None, int(now))
                    n += 1
                continue
            lab = label_path(rec["ts"], rec["price_at"], None, p["ts"], p["px"], p["liq"], rec["horizon_s"], now=now)
            if not lab:
                continue
            if lab.get("status") == "incomplete":
                store.mark_scored(pc, rec["id"], lab, None, int(now))
                n += 1
                continue
            if lab.get("status") not in ("ok", "early_rug"):
                continue
            # end price
            t_end = rec["ts"] + rec["horizon_s"]
            end_p = None
            for t, px in zip(reversed(p["ts"]), reversed(p["px"])):
                if t <= t_end and px:
                    end_p = px; break
            store.mark_scored(pc, rec["id"], lab, end_p, int(now))
            P.update_library(self.raw_lib, rec.get("pattern") or "unknown", rec["horizon"],
                             lab["y_up"], lab["y_hit25"], lab["y_down25_first"], lab["y_rug"],
                             lab["max_ret"], lab["end_ret"], bucket="live")
            n += 1
        if n:
            pc.commit()
            self.counts["scored"] += n
            store.atomic_write(os.path.join(paths.STATE, "library_raw.json"), self.raw_lib)
            self.lib = P.public_library(self.raw_lib)
        pc.close(); cdb.close()
        return n

    # ---------- emit new predictions ----------
    def predict_new(self):
        cdb = store.collector()
        if cdb is None:
            return 0
        now = time.time()
        paths_d = load_paths(cdb, since=now - CFG["lookback_s"] - 60, min_ticks=6)
        if not paths_d:
            cdb.close(); return 0
        snaps = load_snaps(cdb, paths_d.keys())
        symbols = _load_symbols()
        # try tokens table for missing symbols
        missing = [a for a in paths_d if not symbols.get(a)]
        if missing:
            try:
                for i in range(0, len(missing), 800):
                    chunk = missing[i:i + 800]
                    for a, s in cdb.execute("SELECT address, symbol FROM tokens WHERE address IN (%s)" %
                                            ",".join("?" * len(chunk)), chunk):
                        if s:
                            symbols[a] = s
            except Exception:
                pass
        cdb.close()

        # rank hottest
        ranked = sorted(paths_d.items(), key=lambda kv: -_hotness(kv[1], now))
        pc = store.db()
        made = 0
        for h, hs in HORIZONS.items():
            gap = CFG["predict_gap"][h]
            cap = CFG["max_new"][h]
            n_h = 0
            for addr, p in ranked:
                if n_h >= cap:
                    break
                last = store.last_pred_ts(pc, addr, h)
                if last and now - last < gap:
                    continue
                if p["ts"][-1] < now - 180:
                    continue
                if p["ts"][-1] - p["ts"][0] < CFG["min_history_s"]:
                    continue
                r = features_at(p, min(now, p["ts"][-1]), snap_at(snaps.get(addr), min(now, p["ts"][-1])),
                                lookback=CFG["lookback_s"])
                if r is None:
                    continue
                feat, pname, pconf, i = r
                p0 = p["px"][i]
                if not p0 or p0 <= 0:
                    continue
                pred = self._call(h, feat, pname)
                if pred is None:
                    continue
                conf = _confidence(pred["p_up"], pred["p_hit25"], pred["p_rug"])
                rec = {
                    "id": uuid.uuid4().hex[:16],
                    "ts": int(min(now, p["ts"][-1])),
                    "address": addr,
                    "symbol": symbols.get(addr),
                    "horizon": h,
                    "horizon_s": hs,
                    "price_at": p0,
                    "direction": "up" if pred["p_up"] >= 0.5 else "down",
                    "p_up": round(float(pred["p_up"]), 4),
                    "p_hit25": round(float(pred["p_hit25"]), 4),
                    "expected_max_gain_pct": round(float(pred["expected_max_gain_pct"]), 2),
                    "p_rug": round(float(pred["p_rug"]), 4),
                    "pattern": pname,
                    "pattern_conf": round(float(pconf), 3),
                    "confidence": round(conf, 4),
                    "model_version": pred["model_version"],
                    "features": compact(feat),
                    "in_sample": 0,
                }
                store.insert_pred(pc, rec)
                made += 1; n_h += 1
        if made:
            pc.commit()
            self.counts["predictions"] += made
        pc.close()
        return made

    def _call(self, horizon, feat, pattern):
        x = vector(feat)
        if self.bundle and horizon in self.bundle.models:
            out = self.bundle.models[horizon].predict(x)
            return {
                "p_up": float(out["up"][0]),
                "p_hit25": float(out["hit25"][0]),
                "p_rug": float(out["rug"][0]),
                "expected_max_gain_pct": float(out["max_ret"][0]) * 100.0,
                "model_version": self.bundle.version,
            }
        prior = _pattern_prior(self.raw_lib, pattern, horizon)
        if prior:
            return {**prior, "model_version": f"pattern-{pattern}"}
        # last resort: historical overall base rate from seed metrics
        hmet = ((self.hist or {}).get("official") or {}).get("by_horizon") or {}
        d = hmet.get(horizon) or {}
        if d.get("n"):
            return {
                "p_up": d.get("base_rate_up") or 0.25,
                "p_hit25": (d.get("hit25") or {}).get("base_rate") or 0.05,
                "p_rug": (d.get("rug") or {}).get("base_rate") or 0.05,
                "expected_max_gain_pct": 8.0,
                "model_version": "base-rate",
            }
        return {"p_up": 0.25, "p_hit25": 0.05, "p_rug": 0.05, "expected_max_gain_pct": 8.0, "model_version": "base-rate"}

    # ---------- retrain ----------
    def retrain(self):
        cdb = store.collector()
        if cdb is None:
            return
        log("retrain: building samples")
        try:
            samples = build_samples(cdb, stride=180, now=time.time())
        except Exception:
            log("retrain sample build failed:\n" + traceback.format_exc())
            cdb.close(); return
        cdb.close()
        if len(samples) < 800:
            log(f"retrain skipped: only {len(samples)} samples")
            return
        try:
            R = T.run_historical(samples)
        except Exception:
            log("retrain failed:\n" + traceback.format_exc())
            return
        # merge historical library into raw (don't wipe live counters)
        for name, row in (R.get("library") or {}).items():
            self.raw_lib.setdefault(name, P.empty_library()["unknown"])
            self.raw_lib[name]["historical"] = row.get("historical") or self.raw_lib[name].get("historical")
            self.raw_lib[name]["plain"] = row.get("plain") or self.raw_lib[name].get("plain")
        current = None
        if self.bundle and os.path.exists(os.path.join(paths.STATE, "holdout_current.json")):
            current = store.load_json(os.path.join(paths.STATE, "holdout_current.json"), None)
        # promote only vs current holdout metrics if we have them
        cur_m = {h: (current or {}).get(h, {}).get("model") for h in HORIZONS} if current else None
        ok, why = T.promote_check(R["holdout"], cur_m)
        log(f"retrain n={len(samples)} promote={ok} {why}")
        self.hist = {k: v for k, v in R.items() if k not in ("bundle", "library", "folds")}
        self.hist["n_folds_ok"] = {h: len(v) for h, v in (R.get("folds") or {}).items()}
        store.atomic_write(os.path.join(paths.STATE, "historical.json"), self.hist)
        store.atomic_write(os.path.join(paths.STATE, "library_raw.json"), self.raw_lib)
        self.lib = P.public_library(self.raw_lib)
        if ok and R.get("bundle"):
            R["bundle"].save(paths.MODEL_FILE)
            self.bundle = R["bundle"]
            store.atomic_write(os.path.join(paths.STATE, "holdout_current.json"), R["holdout"])
            with open(paths.PROMOTIONS_FILE, "a") as fh:
                fh.write(json.dumps({"ts": int(time.time()), "version": R["bundle"].version, "reason": why}) + "\n")
            self.counts["promotions"] += 1
            log(f"promoted model {R['bundle'].version}")

    # ---------- publish ----------
    def metrics_live(self):
        pc = store.db()
        rows = store.scored_rows(pc, in_sample=0)
        # only keep resolvable official rows
        live_rows = []
        for r in rows:
            if r.get("y_up") is None or r.get("p_up") is None:
                continue
            live_rows.append({
                "ts": r["ts"], "scored_ts": r["scored_ts"], "horizon": r["horizon"], "address": r["address"],
                "p_up": r["p_up"], "y_up": r["y_up"], "p_hit25": r["p_hit25"], "y_hit25": r["y_hit25"],
                "p_rug": r["p_rug"], "y_rug": r["y_rug"],
                "expected_max_gain_pct": r["expected_max_gain_pct"], "max_ret": r["max_ret"],
                "direction": r["direction"], "confidence": r["confidence"], "pattern": r["pattern"],
            })
        live = S.summarize(live_rows, 0.60)
        live["series"] = {h: S.series([r for r in live_rows if r["horizon"] == h], window_s=1800, bucket="scored_ts")
                          for h in HORIZONS}
        live["thinned"] = S.summarize(T.thin_by_addr(live_rows), 0.60) if live_rows else {"n_total": 0}
        recent = pc.execute("""SELECT ts,scored_ts,address,symbol,horizon,direction,p_up,p_hit25,p_rug,
                               expected_max_gain_pct,pattern,confidence,y_up,y_hit25,y_rug,end_ret,max_ret,status,model_version
                               FROM predictions WHERE scored_ts IS NOT NULL ORDER BY scored_ts DESC LIMIT 80""").fetchall()
        cols = ["ts","scored_ts","address","symbol","horizon","direction","p_up","p_hit25","p_rug",
                "expected_max_gain_pct","pattern","confidence","y_up","y_hit25","y_rug","end_ret","max_ret","status","model_version"]
        recent_d = [dict(zip(cols, r)) for r in recent]
        open_n = pc.execute("SELECT COUNT(*) FROM predictions WHERE scored_ts IS NULL").fetchone()[0]
        hour_n = store.pred_count_since(pc, time.time() - 3600)
        open_preview = pc.execute("""SELECT ts,address,symbol,horizon,direction,p_up,p_hit25,p_rug,
                                     expected_max_gain_pct,pattern,confidence,model_version,price_at
                                     FROM predictions WHERE scored_ts IS NULL ORDER BY confidence DESC, ts DESC LIMIT 40""").fetchall()
        ocols = ["ts","address","symbol","horizon","direction","p_up","p_hit25","p_rug",
                 "expected_max_gain_pct","pattern","confidence","model_version","price_at"]
        open_d = [dict(zip(ocols, r)) for r in open_preview]
        # high-confidence signals (open only) — for later use by trading bots; not wired in
        sig = [r for r in open_d if (r.get("confidence") or 0) >= 0.60][:20]
        pc.close()
        return live, recent_d, open_d, sig, open_n, hour_n

    def publish(self):
        live, recent, open_d, sig, open_n, hour_n = self.metrics_live()
        now = int(time.time())
        status = {
            "bot": "bot3",
            "label": "Predictor",
            "updated_at": now,
            "started_at": int(self.started),
            "uptime_s": int(time.time() - self.started),
            "model_version": getattr(self.bundle, "version", None),
            "model_horizons": list((self.bundle.models if self.bundle else {}) or {}),
            "predictions_last_hour": hour_n,
            "open_predictions": open_n,
            "scored_live": live.get("n_total") or 0,
            "counts": self.counts,
            "paper": True,
            "trades": False,
            "note": "Predictor only. Predictions are logged before outcomes. Not wired into bot1 or bot2 buys.",
        }
        metrics = {
            "updated_at": now,
            "live": live,
            "historical": (self.hist or {}).get("official"),
            "holdout": (self.hist or {}).get("holdout"),
            "promoted_historical": (self.hist or {}).get("promoted"),
            "promotion_reason": (self.hist or {}).get("promotion_reason"),
            "honest_note": (
                "Accuracy is compared to 'always predict the majority class' (usually down). "
                "Probabilities are compared with Brier score to a model that always predicts the base rate. "
                "A model can lose on accuracy and still win on Brier if its probabilities are better. "
                "Live numbers start empty and grow as horizons expire. Historical numbers are walk-forward out-of-sample "
                "on the stored tick history (about 16 hours at first boot)."
            ),
        }
        signals = {
            "updated_at": now,
            "model_version": status["model_version"],
            "note": "High-confidence predictor calls for later use by the trading bots. NOT wired into bot1 buys.",
            "calls": sig,
        }
        recent_pub = {"updated_at": now, "scored": recent, "open": open_d[:25]}
        store.atomic_write(paths.STATUS_FILE, status)
        store.atomic_write(paths.METRICS_FILE, metrics)
        store.atomic_write(paths.SIGNALS_FILE, signals)
        store.atomic_write(paths.RECENT_FILE, recent_pub)
        store.atomic_write(paths.PATTERNS_FILE, self.lib if isinstance(self.lib, list) else P.public_library(self.raw_lib))
        # compact mqtt
        body = json.dumps({
            "t": now, "bot": "bot3", "version": status["model_version"],
            "pred_per_hour": hour_n, "open": open_n, "scored": live.get("n_total") or 0,
            "by_horizon": {h: {k: (d or {}).get(k) for k in
                               ("n", "direction_acc", "majority_baseline_acc", "brier_up", "baseline_brier_up",
                                "beats_baseline_brier", "base_rate_up", "up_precision")}
                           for h, d in (live.get("by_horizon") or {}).items()},
            "signals": sig[:8],
            "recent": recent[:12],
        }, separators=(",", ":"), default=str)
        for host, c in self.mq:
            try:
                if c.is_connected():
                    c.publish(CFG["mqtt_topic"], body, qos=0, retain=True)
            except Exception:
                pass

    def run(self):
        # first publish so the dashboard has something even before ticks arrive
        try:
            self.publish()
        except Exception:
            log("initial publish failed:\n" + traceback.format_exc())
        while not STOP:
            t = time.time()
            try:
                if t - self.last["score"] >= CFG["score_every_s"]:
                    self.last["score"] = t
                    n = self.score_due()
                    if n:
                        log(f"scored {n}")
                if t - self.last["predict"] >= CFG["predict_every_s"]:
                    self.last["predict"] = t
                    n = self.predict_new()
                    if n:
                        log(f"predicted {n}")
                if t - self.last["publish"] >= CFG["publish_every_s"]:
                    self.last["publish"] = t
                    self.publish()
                if t - self.last["retrain"] >= CFG["retrain_every_s"] and t - self.started > 90:
                    self.last["retrain"] = t
                    self.retrain()
            except Exception:
                log("loop error:\n" + traceback.format_exc())
                time.sleep(3)
            time.sleep(1)
        try:
            self.publish()
        except Exception:
            pass
        for _, c in self.mq:
            try:
                c.loop_stop()
            except Exception:
                pass
        log("stopped")
