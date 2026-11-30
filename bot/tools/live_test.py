"""Reachability + latency test for the realtime channel (public MQTT brokers over WSS) and free data APIs.
Prints only measurements. No credentials."""
import json, ssl, sys, threading, time, urllib.request, asyncio, statistics as stt
import paho.mqtt.client as mqtt
BROKERS = [("mqtt.eclipseprojects.io", 443, "/mqtt"), ("broker.hivemq.com", 8884, "/mqtt"),
           ("broker.emqx.io", 8084, "/mqtt"), ("test.mosquitto.org", 8081, "/")]
def mq(host, port, path):
    topic = f"mcd-test/{int(time.time())}/live"; lat = []
    def mk():
        c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, transport="websockets"); c.ws_set_options(path=path)
        c.tls_set(cert_reqs=ssl.CERT_REQUIRED); return c
    try:
        sub = mk(); sub.on_message = lambda c, u, m: lat.append(time.time() - json.loads(m.payload)["t"])
        sub.connect(host, port, 30); sub.subscribe(topic, 0); sub.loop_start()
        pub = mk(); pub.connect(host, port, 30); pub.loop_start(); time.sleep(2)
        for i in range(20):
            pub.publish(topic, json.dumps({"t": time.time(), "pad": "x" * 15000}), qos=0); time.sleep(0.5)
        time.sleep(3); pub.publish(topic, b"", retain=True); sub.loop_stop(); pub.loop_stop()
        print(f"MQTT {host}:{port} received {len(lat)}/20  latency ms median {round(1000*stt.median(lat)) if lat else None} max {round(1000*max(lat)) if lat else None}", flush=True)
    except Exception as e: print(f"MQTT {host}:{port} FAILED {e}", flush=True)
for b in BROKERS: mq(*b)
def get(u):
    t = time.time(); r = urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"}), timeout=15); b = r.read()
    return r.status, round((time.time() - t) * 1000), len(b)
for name, u in [("dexscreener boosts", "https://api.dexscreener.com/token-boosts/latest/v1"),
                ("jupiter price", "https://lite-api.jup.ag/price/v3?ids=So11111111111111111111111111111111111111112"),
                ("geckoterminal", "https://api.geckoterminal.com/api/v2/networks/solana/trending_pools")]:
    try: print(name, get(u), flush=True)
    except Exception as e: print(name, "FAILED", e, flush=True)
import websockets
async def pp():
    async with websockets.connect("wss://pumpportal.fun/api/data") as ws:
        await ws.send(json.dumps({"method": "subscribeNewToken"})); await ws.send(json.dumps({"method": "subscribeMigration"}))
        n = {}; t0 = time.time()
        while time.time() - t0 < 30:
            try: m = json.loads(await asyncio.wait_for(ws.recv(), 5))
            except asyncio.TimeoutError: continue
            k = m.get("txType", "msg"); n[k] = n.get(k, 0) + 1
        print("pumpportal 30s:", n, flush=True)
try: asyncio.run(pp())
except Exception as e: print("pumpportal FAILED", e)
