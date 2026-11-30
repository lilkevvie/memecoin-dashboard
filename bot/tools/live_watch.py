"""Subscribe to the bot's live tracker topic for 60 s from a GitHub runner and report cadence, latency and size."""
import json, ssl, time, statistics as st
import paho.mqtt.client as mqtt
TOPIC = "mcl-efbf3b7d9825/v1/live"
for host, port in (("broker.hivemq.com", 8884), ("broker.emqx.io", 8084)):
    got = []
    c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, transport="websockets"); c.ws_set_options(path="/mqtt"); c.tls_set(cert_reqs=ssl.CERT_REQUIRED)
    def on(cl, u, m):
        try: d = json.loads(m.payload); got.append((time.time(), d["t"], len(m.payload), d.get("engine", {}), d.get("account", {}), len(d.get("positions", []))))
        except Exception: pass
    c.on_message = on; c.connect(host, port, 30); c.subscribe(TOPIC); c.loop_start(); time.sleep(60); c.loop_stop()
    if not got: print(host, "NO MESSAGES"); continue
    lat = [r - t for r, t, *_ in got[1:]] or [0]; gaps = [b[0] - a[0] for a, b in zip(got, got[1:])] or [0]
    e = got[-1][3]
    print(f"{host}: {len(got)} msgs/60s, median gap {st.median(gaps):.1f}s, latency bot->runner median {1000*st.median(lat):.0f} ms max {1000*max(lat):.0f} ms, size {got[-1][2]} B")
    print("  engine:", {k: e.get(k) for k in ("uptime_s", "tokens_tracked", "tokens_fresh_20s", "with_gmgn_safety_data", "token_updates_per_min", "dex_requests_per_min", "jupiter_requests_per_min", "gmgn_calls_per_min", "evaluations_per_min", "ws_events_per_min", "deep_checks_per_min", "shadows_open", "gmgn_key", "errors", "mqtt_connected")})
    print("  counts:", e.get("counts")); print("  account:", got[-1][4], "positions", got[-1][5])
