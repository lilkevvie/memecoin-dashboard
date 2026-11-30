"""bot2 free research fetchers (blocking; the engine calls them through asyncio.to_thread). Read-only GETs, no keys.

Works from a GitHub runner (tested Nov 30, 2026 with bot/tools/social_test.py):
  Jupiter tokens v2 (lists + search: socials, holders, audit, organic score)   OK
  pump.fun coin metadata via the IPFS uri from the PumpPortal create event     OK (pump.mypinata.cloud gateway)
  DexScreener token profiles / pair info.socials                                OK
  fxtwitter public API (X profile followers/joined, linked tweet likes/views)   OK (best effort, cached)
  pump.fun frontend API (replies)                                               404/403 -> not used
  X search (syndication 429, nitter/xcancel dead or blocked)                    no free route -> Kevin's side channel
"""
import json, os, time, urllib.error, urllib.request
UA = {"User-Agent": "Mozilla/5.0 (memecoin-paper-lab; paper trading research)", "Accept": "application/json"}
JUP = "https://lite-api.jup.ag/tokens/v2"
JUP_LISTS = ["toptrending/5m", "toptraded/5m", "toporganicscore/5m", "toptrending/1h", "toporganicscore/1h", "toptraded/1h",
             "toptrending/6h", "toporganicscore/6h", "toptrending/24h", "toptraded/24h", "recent"]
SIGNALS_URL = "https://raw.githubusercontent.com/lilkevvie/memecoin-dashboard/bot2-signals/x_signals.json"

def get_json(url, timeout=12):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
        return json.loads(r.read())

def jup_list(path, limit=100):
    d = get_json(f"{JUP}/{path}?limit={limit}")
    return d if isinstance(d, list) else []

def jup_search(mints):
    if not mints: return []
    d = get_json(f"{JUP}/search?query={','.join(mints[:20])}")
    return d if isinstance(d, list) else []

GATEWAYS = ["https://pump.mypinata.cloud/ipfs/", "https://w3s.link/ipfs/", "https://ipfs.io/ipfs/", "https://gateway.pinata.cloud/ipfs/"]
def ipfs_urls(uri):
    u = str(uri or "")
    cid = u[7:] if u.startswith("ipfs://") else u.split("/ipfs/", 1)[1] if "/ipfs/" in u else None
    if cid: return [g + cid for g in GATEWAYS]
    return [u] if u.startswith("https://") else []

def pump_meta(uri):
    d = None; err = None
    for u in ipfs_urls(uri):
        try: d = get_json(u, timeout=6); break
        except Exception as e: err = e
    if d is None and err is not None: raise err
    if not isinstance(d, dict): return None
    return {k: (str(d.get(k))[:400] if d.get(k) is not None else None) for k in ("name", "symbol", "description", "twitter", "telegram", "website")}

def dex_profiles():
    d = get_json("https://api.dexscreener.com/token-profiles/latest/v1")
    return [x for x in (d if isinstance(d, list) else []) if x.get("chainId") == "solana"]

class FxTwitter:
    """Public fxtwitter API (free): X profile + single-tweet stats. Gentle: <=12 calls/min, cached, backs off on errors."""
    def __init__(self, per_min=12):
        self.per_min = per_min; self.calls = []; self.paused_until = 0; self.cache = {}; self.ok = 0; self.fail = 0; self.last_err = None
    def _can(self):
        t = time.time(); self.calls = [c for c in self.calls if t - c < 60]
        return t >= self.paused_until and len(self.calls) < self.per_min
    def _get(self, path):
        if path in self.cache and time.time() - self.cache[path][0] < 6 * 3600: return self.cache[path][1]
        if not self._can(): return "busy"
        self.calls.append(time.time())
        try:
            d = get_json("https://api.fxtwitter.com/" + path, timeout=10); self.ok += 1
        except urllib.error.HTTPError as e:
            self.fail += 1; self.last_err = f"HTTP {e.code}"
            if e.code == 404: d = {"code": 404}
            else: self.paused_until = time.time() + (300 if e.code in (403, 429) else 60); return None
        except Exception as e:
            self.fail += 1; self.last_err = str(e)[:80]; self.paused_until = time.time() + 60; return None
        self.cache[path] = (time.time(), d)
        if len(self.cache) > 5000:
            for k in sorted(self.cache, key=lambda k: self.cache[k][0])[:1000]: self.cache.pop(k, None)
        return d
    def profile(self, handle):
        d = self._get(handle)
        if d in (None, "busy"): return d
        u = (d or {}).get("user") or {}
        return {**{k: u.get(k) for k in ("screen_name", "name", "followers", "following", "tweets", "likes", "joined")}, "bio": (u.get("description") or "")[:300]} if u else {}
    def tweet(self, sid):
        d = self._get(f"status/{sid}")
        if d in (None, "busy"): return d
        t = (d or {}).get("tweet") or {}
        if not t: return {}
        a = t.get("author") or {}
        return {"likes": t.get("likes"), "retweets": t.get("retweets"), "replies": t.get("replies"), "views": t.get("views"),
                "created_timestamp": t.get("created_timestamp"), "text": (t.get("text") or "")[:400], "author": {"screen_name": a.get("screen_name"), "followers": a.get("followers"), "joined": a.get("joined")}}

def gt_info(addr):
    """GeckoTerminal token info (free, no key): description, X handle, telegram, website. Raises HTTPError (404 = unknown)."""
    d = (get_json(f"https://api.geckoterminal.com/api/v2/networks/solana/tokens/{addr}/info", timeout=10).get("data") or {}).get("attributes") or {}
    tw = d.get("twitter_handle"); tg = d.get("telegram_handle"); web = (d.get("websites") or [None])[0]
    return {"name": d.get("name"), "symbol": d.get("symbol"), "description": (d.get("description") or "")[:400] or None,
            "twitter": ("https://x.com/" + tw) if tw else None, "telegram": ("https://t.me/" + tg) if tg else None, "website": web,
            "gt_categories": ",".join(d.get("categories") or []) or None}

def load_signals(local_path):
    """Kevin's X search side channel. Local file (bot/bot2/x_signals.json, e.g. committed to main) wins; else the
    `bot2-signals` branch file over raw.githubusercontent.com (no commit noise on main)."""
    if os.path.exists(local_path):
        with open(local_path) as fh: return json.load(fh), "file"
    try: return get_json(SIGNALS_URL + f"?t={int(time.time() // 120)}", timeout=10), "branch"
    except urllib.error.HTTPError as e:
        if e.code == 404: return None, "none yet"
        raise
