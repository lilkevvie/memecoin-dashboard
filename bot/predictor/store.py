"""SQLite + atomic JSON for bot3 state. Never writes to collector.db."""
from __future__ import annotations
import json, os, sqlite3, time
from . import paths

SCHEMA = """
CREATE TABLE IF NOT EXISTS predictions (
  id TEXT PRIMARY KEY,
  ts INTEGER NOT NULL,
  address TEXT NOT NULL,
  symbol TEXT,
  horizon TEXT NOT NULL,
  horizon_s INTEGER NOT NULL,
  price_at REAL,
  direction TEXT,
  p_up REAL,
  p_hit25 REAL,
  expected_max_gain_pct REAL,
  p_rug REAL,
  pattern TEXT,
  pattern_conf REAL,
  confidence REAL,
  model_version TEXT,
  features TEXT,
  scored_ts INTEGER,
  status TEXT,
  end_price REAL,
  end_ret REAL,
  max_ret REAL,
  min_ret REAL,
  y_up INTEGER,
  y_hit25 INTEGER,
  y_down25_first INTEGER,
  y_rug INTEGER,
  in_sample INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_pred_open ON predictions(horizon, ts) WHERE scored_ts IS NULL;
CREATE INDEX IF NOT EXISTS ix_pred_addr ON predictions(address, horizon, ts);
CREATE INDEX IF NOT EXISTS ix_pred_scored ON predictions(scored_ts);
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
"""


def atomic_write(path, obj):
    paths.ensure()
    tmp = path + ".tmp"
    with open(tmp, "w") as fh:
        if isinstance(obj, str):
            fh.write(obj)
        else:
            json.dump(obj, fh, separators=(",", ":"), default=str)
    os.replace(tmp, path)


def load_json(path, default=None):
    try:
        with open(path) as fh:
            return json.load(fh)
    except Exception:
        return default


def db():
    paths.ensure()
    c = sqlite3.connect(paths.PRED_DB, timeout=30)
    c.execute("PRAGMA journal_mode=WAL")
    c.executescript(SCHEMA)
    c.commit()
    return c


def collector(readonly=True):
    if not os.path.exists(paths.DATA_DB):
        return None
    if readonly:
        c = sqlite3.connect(f"file:{paths.DATA_DB}?mode=ro", uri=True, timeout=30)
    else:
        c = sqlite3.connect(paths.DATA_DB, timeout=30)
    c.row_factory = sqlite3.Row
    return c


def put_meta(c, k, v):
    c.execute("INSERT OR REPLACE INTO meta(k,v) VALUES(?,?)", (k, json.dumps(v)))


def get_meta(c, k, default=None):
    r = c.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
    if not r:
        return default
    try:
        return json.loads(r[0])
    except Exception:
        return r[0]


def insert_pred(c, rec):
    cols = ["id","ts","address","symbol","horizon","horizon_s","price_at","direction","p_up","p_hit25",
            "expected_max_gain_pct","p_rug","pattern","pattern_conf","confidence","model_version","features",
            "in_sample"]
    c.execute("INSERT OR IGNORE INTO predictions(%s) VALUES(%s)" % (",".join(cols), ",".join("?"*len(cols))),
              [rec.get(k) if k != "features" else (json.dumps(rec.get("features")) if rec.get("features") is not None else None) for k in cols])


def mark_scored(c, pid, lab, end_price, scored_ts=None):
    scored_ts = scored_ts or int(time.time())
    c.execute("""UPDATE predictions SET scored_ts=?, status=?, end_price=?, end_ret=?, max_ret=?, min_ret=?,
                 y_up=?, y_hit25=?, y_down25_first=?, y_rug=? WHERE id=? AND scored_ts IS NULL""",
              (scored_ts, lab.get("status"), end_price, lab.get("end_ret"), lab.get("max_ret"), lab.get("min_ret"),
               lab.get("y_up"), lab.get("y_hit25"), lab.get("y_down25_first"), lab.get("y_rug"), pid))


def open_preds(c):
    cols = [d[1] for d in c.execute("PRAGMA table_info(predictions)")]   # name (d[0] is the column index)
    rows = c.execute("SELECT * FROM predictions WHERE scored_ts IS NULL").fetchall()
    return [dict(zip(cols, r)) for r in rows]


def scored_rows(c, since=None, in_sample=0, limit=None):
    q = "SELECT * FROM predictions WHERE scored_ts IS NOT NULL AND status IN ('ok','early_rug') AND in_sample=?"
    args = [in_sample]
    if since:
        q += " AND scored_ts>=?"; args.append(int(since))
    q += " ORDER BY scored_ts"
    if limit:
        q += " LIMIT ?"; args.append(int(limit))
    cols = [d[1] for d in c.execute("PRAGMA table_info(predictions)")]   # name (d[0] is the column index)
    return [dict(zip(cols, r)) for r in c.execute(q, args)]


def last_pred_ts(c, address, horizon):
    r = c.execute("SELECT MAX(ts) FROM predictions WHERE address=? AND horizon=?", (address, horizon)).fetchone()
    return r[0] if r and r[0] else None


def pred_count_since(c, since):
    r = c.execute("SELECT COUNT(*) FROM predictions WHERE ts>=?", (int(since),)).fetchone()
    return r[0] if r else 0
