"""One-off: which FREE social/narrative sources answer from a GitHub runner (bot2 research). Read-only GETs, no keys."""
import json, time, urllib.request, urllib.error
UA = {"User-Agent": "Mozilla/5.0 (memecoin-paper-lab; paper trading research)", "Accept": "application/json,text/html"}
def get(u, t=12):
    t0 = time.time()
    try:
        with urllib.request.urlopen(urllib.request.Request(u, headers=UA), timeout=t) as r:
            b = r.read(); return r.status, len(b), b[:220].decode("utf8", "replace").replace("\n", " "), round(time.time() - t0, 2)
    except urllib.error.HTTPError as e: return e.code, 0, e.read()[:160].decode("utf8", "replace").replace("\n", " "), round(time.time() - t0, 2)
    except Exception as e: return "ERR", 0, str(e)[:160], round(time.time() - t0, 2)
j = json.loads(urllib.request.urlopen(urllib.request.Request("https://lite-api.jup.ag/tokens/v2/toptrending/5m?limit=20", headers=UA), timeout=12).read())
mint = next((x["id"] for x in j if x.get("twitter")), j[0]["id"]); tw = next((x["twitter"] for x in j if x.get("twitter")), "")
h = tw.rstrip("/").split("/")[-1] if "/status/" not in tw and "/i/" not in tw else "pumpdotfun"
print("mint", mint, "twitter", tw, "handle", h)
U = {
 "jup_tokens_v2_cat": "https://lite-api.jup.ag/tokens/v2/toporganicscore/5m?limit=5",
 "jup_tokens_v2_search": f"https://lite-api.jup.ag/tokens/v2/search?query={mint}",
 "dexscreener_profiles": "https://api.dexscreener.com/token-profiles/latest/v1",
 "dexscreener_tokens": f"https://api.dexscreener.com/tokens/v1/solana/{mint}",
 "pump_ipfs_pinata": "https://pump.mypinata.cloud/ipfs/bafkreia7iwtc3xyj6u4yvh437ccz6vhtsjfgyxyzb4pkt3u5ftymsi3mi4",
 "pump_frontend_v3": f"https://frontend-api-v3.pump.fun/coins/{mint}",
 "pump_frontend_v3_search": f"https://frontend-api-v3.pump.fun/coins/search?searchTerm={mint}",
 "gmgn_demo_info": f"https://openapi.gmgn.ai/v1/token/info?chain=sol&address={mint}",
 "x_syndication_profile": f"https://syndication.twitter.com/srv/timeline-profile/screen-name/{h}",
 "x_cdn_syndication_tweet": "https://cdn.syndication.twimg.com/tweet-result?id=20&token=a",
 "fxtwitter_user": f"https://api.fxtwitter.com/{h}",
 "fxtwitter_user2": "https://api.fxtwitter.com/elonmusk",
 "fxtwitter_status": "https://api.fxtwitter.com/status/20",
 "vxtwitter_user": f"https://api.vxtwitter.com/{h}",
 "nitter_net": f"https://nitter.net/search?f=tweets&q={mint}",
 "xcancel": f"https://xcancel.com/search?f=tweets&q={mint}",
 "nitter_poast": f"https://nitter.poast.org/search?f=tweets&q={mint}",
 "nitter_privacydev": f"https://nitter.privacydev.net/search?f=tweets&q={mint}",
 "twstalker": f"https://twstalker.com/{h}",
 "x_com_profile": f"https://x.com/{h}",
}
for k, u in U.items():
    print(f"{k:28s}", *get(u), flush=True)
