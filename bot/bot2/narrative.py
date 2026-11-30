"""bot2 narrative/community features (pure Python, keyword rules, no LLM, no paid services).

Input: whatever free metadata we have for a coin (name, symbol, pump.fun description, links, Jupiter/DexScreener
socials, GMGN rank-feed social flags, fxtwitter profile/tweet stats, Kevin's X search signals).
Output: flat numeric features (so the learner can test them) + a readable category/story line for the dashboard."""
import math, re, time, collections

CATEGORIES = {   # first match by score wins; keyword lists are deliberately plain and editable
    "ai":        ["ai", "agent", "gpt", "neural", "bot", "llm", "agi", "robot", "cyborg", "openai", "grok", "claude", "deepseek", "sentient", "algo"],
    "animal":    ["dog", "doge", "inu", "shib", "cat", "kitty", "pepe", "frog", "toad", "monkey", "ape", "chimp", "bird", "duck", "penguin", "pengu",
                  "bear", "bull", "fish", "hamster", "rabbit", "bunny", "goat", "horse", "wolf", "fox", "panda", "tiger", "lion", "koala", "otter",
                  "capybara", "moodeng", "hippo", "pig", "cow", "puppy", "baboon", "seal", "whale", "shark", "snake", "rat", "mouse", "pup", "pnut", "squirrel"],
    "political": ["trump", "maga", "biden", "kamala", "elon", "doge dept", "president", "vote", "election", "congress", "putin", "musk", "vance",
                  "america", "usa", "patriot", "liberty", "freedom", "senate", "tariff", "melania", "barron", "potus"],
    "celebrity": ["kanye", "ye ", "drake", "taylor", "swift", "kardashian", "mrbeast", "beast", "ronaldo", "messi", "lebron", "snoop", "tate",
                  "iggy", "logan", "paul", "rapper", "influencer", "streamer", "kai cenat", "speed", "adin", "star"],
    "meme_trend":["meme", "viral", "tiktok", "trend", "lol", "based", "chad", "wojak", "sigma", "rizz", "skibidi", "npc", "gm", "wagmi", "ngmi",
                  "moon", "pump", "send", "degen", "jeet", "cope", "brainrot", "italian", "67", "six seven", "aura", "goon", "cooked"],
    "culture":   ["christmas", "xmas", "santa", "halloween", "thanksgiving", "turkey", "anime", "manga", "game", "gaming", "movie", "music", "art",
                  "film", "show", "nft", "song", "festival", "holiday", "stripmas"],
    "finance":   ["usd", "dollar", "stable", "yield", "dao", "defi", "swap", "fund", "capital", "bank", "coin", "token", "pay", "finance", "btc", "eth", "sol"],
    "news":      ["breaking", "news", "today", "war", "crash", "fed", "rate", "cpi", "hack", "strike", "lawsuit", "sec ", "etf", "ceo"],
    "charity":   ["charity", "donate", "fees will go", "foundation", "help", "cause", "rescue", "shelter"],
}
CAT_IDX = {c: i + 1 for i, c in enumerate(CATEGORIES)}   # 0 = unknown

def _norm(s): return re.sub(r"[^a-z0-9 ]+", " ", str(s or "").lower())
def words(s): return [w for w in _norm(s).split() if w]

def categorize(name, symbol, desc):
    text = f" {_norm(name)} {_norm(symbol)} {_norm(desc)} "
    scores = collections.Counter()
    for cat, kws in CATEGORIES.items():
        for k in kws:
            k2 = f" {k.strip()} "
            if k2 in text or (len(k) >= 4 and k.strip() in text): scores[cat] += 2 if (k.strip() in _norm(name) or k.strip() in _norm(symbol)) else 1
    if not scores: return "unknown", 0
    cat, s = scores.most_common(1)[0]
    return cat, s

def handle_from(url):
    """'https://x.com/foo' -> ('foo', None); 'https://x.com/foo/status/123' -> ('foo', '123'); communities -> (None, None, 'community')."""
    u = str(url or "").strip()
    if not u: return None, None, None
    ms = list(re.finditer(r"(?:twitter\.com|x\.com)/([^/?#:]+)(?:/status(?:es)?/(\d+))?", u, re.I))   # last match: handles "x.com/https://x.com/foo"
    m = ms[-1] if ms else None
    if not m: return None, None, None
    h, sid = m.group(1), m.group(2)
    if h.lower() in ("i", "home", "search", "intent", "hashtag", "share"):
        return None, None, ("community" if "communities" in u else "other")
    return h, sid, ("tweet" if sid else "profile")

REAL_DOMAINS_BAD = ("pump.fun", "t.me/+", "linktr.ee", "dexscreener.com", "x.com", "twitter.com", "youtube.com", "tiktok.com", "instagram.com", "google.")

class Copycats:
    """Duplicate / copycat-name detection over every coin name we've seen recently (PumpPortal create stream + feeds)."""
    def __init__(self, maxn=40000):
        self.seen = collections.OrderedDict(); self.maxn = maxn
    def key(self, name, symbol): return (_norm(symbol).replace(" ", "") or _norm(name).replace(" ", ""))[:24]
    def add(self, mint, name, symbol, ts=None):
        k = self.key(name, symbol)
        if not k: return
        d = self.seen.get(k)
        if d is None: d = self.seen[k] = {"first": ts or time.time(), "mints": set()}
        d["mints"].add(mint); self.seen.move_to_end(k)
        while len(self.seen) > self.maxn: self.seen.popitem(last=False)
    def count(self, name, symbol, mint=None):
        """(same-ticker coins seen, this coin was the first one)"""
        d = self.seen.get(self.key(name, symbol))
        if not d: return 0, 1
        n = len(d["mints"] - ({mint} if mint else set()))
        return n, 1 if not n else 0

def _age_days(joined):
    if not joined: return None
    for fmt in ("%a %b %d %H:%M:%S %z %Y", "%Y-%m-%dT%H:%M:%S.%fZ", "%Y-%m-%dT%H:%M:%SZ"):
        try:
            import datetime as dt
            t = dt.datetime.strptime(joined, fmt)
            if t.tzinfo is None: t = t.replace(tzinfo=dt.timezone.utc)
            return (time.time() - t.timestamp()) / 86400
        except Exception: continue
    return None

def x_signal_feats(sig, now_ts=None):
    """Kevin's X search side channel -> mentions count / velocity / engagement (see bot2 README for the format)."""
    now_ts = now_ts or time.time()
    if not sig: return {"x_results": None, "x_mentions_1h": None, "x_velocity": None, "x_engagement": None, "x_authors": None,
                        "x_top_followers": None, "x_signal_age_min": None}
    posts = sig.get("posts") or []
    def ts_of(p):
        v = p.get("created_at")
        if isinstance(v, (int, float)): return v / (1000 if v > 1e12 else 1)
        try:
            import datetime as dt
            return dt.datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp()
        except Exception: return None
    chk = sig.get("checked_at"); chk_ts = ts_of({"created_at": chk}) if chk else now_ts
    tss = sorted(t for t in (ts_of(p) for p in posts) if t)
    m1h = sum(1 for t in tss if chk_ts - t <= 3600)
    span_h = max((tss[-1] - tss[0]) / 3600, 1 / 60) if len(tss) >= 2 else None
    vel = (len(tss) / span_h) if span_h else (m1h or 0)
    eng = sum((p.get("likes") or 0) + 2 * (p.get("reposts") or 0) + (p.get("replies") or 0) for p in posts)
    return {"x_results": float(sig.get("results", len(posts))), "x_mentions_1h": float(m1h), "x_velocity": round(vel, 2),
            "x_engagement": float(eng), "x_authors": float(len({p.get("author") for p in posts if p.get("author")})),
            "x_top_followers": float(max([p.get("author_followers") or 0 for p in posts] or [0])),
            "x_signal_age_min": round((now_ts - chk_ts) / 60, 1)}

def social_feats(meta, jup, gtok, xprof, xtweet, xsig, copy):
    """Flat features. meta = pump.fun IPFS metadata, jup = Jupiter tokens v2 row, gtok = GMGN rank-feed row (read-only),
    xprof/xtweet = fxtwitter profile / linked tweet, xsig = Kevin's X search signal, copy = (dupes, first)."""
    meta = meta or {}; jup = jup or {}; gtok = gtok or {}
    name = meta.get("name") or jup.get("name") or gtok.get("name") or ""; sym = meta.get("symbol") or jup.get("symbol") or gtok.get("symbol") or ""
    desc = meta.get("description") or ""
    tw = meta.get("twitter") or jup.get("twitter") or (("https://x.com/" + gtok["twitter_username"]) if gtok.get("twitter_username") else "")
    tg = meta.get("telegram") or jup.get("telegram") or gtok.get("telegram"); web = meta.get("website") or jup.get("website") or gtok.get("website")
    h, sid, kind = handle_from(tw)
    cat, cat_s = categorize(name, sym, desc)
    real_web = bool(web) and not any(b in str(web).lower() for b in REAL_DOMAINS_BAD)
    n_links = sum(bool(x) for x in (tw, tg, web))
    xp = xprof or {}; xt = xtweet or {}
    f = {
        "narr_cat": float(CAT_IDX.get(cat, 0)), "narr_cat_strength": float(cat_s), "desc_len": float(len(desc)), "desc_words": float(len(words(desc))),
        "has_twitter": float(bool(tw)), "twitter_kind": {"profile": 1.0, "tweet": 2.0, "community": 3.0}.get(kind, 0.0),
        "has_telegram": float(bool(tg)), "has_website": float(bool(web)), "real_website": float(real_web), "n_links": float(n_links),
        "real_socials": float(bool(tw) and (real_web or bool(tg)) and kind in ("profile", "community")),
        "name_len": float(len(name)), "ticker_len": float(len(sym)), "name_has_digit": float(bool(re.search(r"\d", sym))),
        "copycats": float(copy[0]) if copy else None, "first_of_name": float(copy[1]) if copy else None,
        "x_followers": None if xp.get("followers") is None else float(xp["followers"]),
        "x_account_age_d": _age_days(xp.get("joined")), "x_tweets": None if xp.get("tweets") is None else float(xp["tweets"]),
        "tweet_likes": None if xt.get("likes") is None else float(xt["likes"]), "tweet_reposts": None if xt.get("retweets") is None else float(xt["retweets"]),
        "tweet_views": None if xt.get("views") is None else float(xt["views"]),
        "tweet_author_followers": None if not (xt.get("author") or {}).get("followers") else float(xt["author"]["followers"]),
        "jup_organic": None if jup.get("organicScore") is None else float(jup["organicScore"]),
        "jup_verified": float(bool(jup.get("isVerified"))) if jup else None,
        "gm_twitter_renames": None if gtok.get("twitter_rename_count") is None else float(gtok["twitter_rename_count"] or 0),
        "gm_twitter_dup": None if gtok.get("twitter_dup") is None else float(gtok["twitter_dup"] or 0),
        "gm_cto": None if gtok.get("cto_flag") is None else float(gtok["cto_flag"] or 0),
        "gm_dex_ad": None if gtok.get("dexscr_ad") is None else float(gtok["dexscr_ad"] or 0),
        **x_signal_feats(xsig),
    }
    story = {"category": cat, "name": name[:40], "symbol": sym[:16], "desc": desc[:160], "twitter": tw or None, "handle": h,
             "tweet_id": sid, "twitter_kind": kind, "telegram": tg or None, "website": web or None}
    return f, story

def social_score(f):
    """Simple prior (0..1) used before the learner has enough data: real socials, engagement, X buzz, originality."""
    s = 0.0
    s += 0.18 * (f.get("real_socials") or 0) + 0.06 * min(f.get("n_links") or 0, 3) / 3
    if f.get("x_followers"): s += 0.12 * min(math.log10(1 + f["x_followers"]) / 4, 1)
    if f.get("tweet_likes"): s += 0.10 * min(math.log10(1 + f["tweet_likes"]) / 3, 1)
    if f.get("x_velocity"): s += 0.18 * min(math.log10(1 + f["x_velocity"]) / 2, 1)
    if f.get("x_engagement"): s += 0.10 * min(math.log10(1 + f["x_engagement"]) / 4, 1)
    if f.get("jup_organic") is not None: s += 0.16 * min(f["jup_organic"] / 100, 1)
    if f.get("first_of_name") == 1: s += 0.05
    if (f.get("copycats") or 0) >= 3: s -= 0.08
    if (f.get("gm_twitter_renames") or 0) >= 2: s -= 0.08
    if f.get("desc_words", 0) >= 8: s += 0.05
    return max(0.0, min(1.0, s))
