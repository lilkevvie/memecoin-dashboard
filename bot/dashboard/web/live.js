'use strict';
// Realtime layer: the bot publishes a compact JSON every ~3 s to public MQTT brokers (WebSocket over TLS).
// This overlays it on the 10-minute summary.json so balance, positions, thoughts and the watchlist update live.
// Practice-money data only; nothing here can send anything to the bot.
(function () {
  const TOPIC = 'mcl-efbf3b7d9825/v1/live';
  const BROKERS = ['wss://broker.hivemq.com:8884/mqtt', 'wss://broker.emqx.io:8084/mqtt'];
  let LIVE = null, liveAt = 0, liveDecs = [], bi = 0, client = null, connectedTo = null, msgs = 0, lastRender = 0;
  const fresh = () => LIVE && Date.now() - liveAt < 20000;
  const key = d => [d.ts, d.address, d.verdict, (d.reason || '').slice(0, 40)].join('|');

  function overlay() {
    if (!fresh()) return;
    if (!D) D = {start_bankroll: 20, target: 1000, winrate_target: 0.8, account: {}, stats: {}, decisions: [], watchlist: [], positions: [], trades: [], equity_curve: [], bot: {}};
    D.account = Object.assign({}, D.account || {}, LIVE.account);
    if (isNum(LIVE.start_bankroll)) {
      if (D.start_bankroll !== LIVE.start_bankroll && Array.isArray(D.equity_curve) && (LIVE.deposits || []).length) {
        // a deposit arrived after this snapshot was built: lift older points by the new money so the chart stays comparable
        const diff = LIVE.start_bankroll - (D.start_bankroll || LIVE.start_bankroll), last = LIVE.deposits[LIVE.deposits.length - 1];
        if (diff > 0 && last && last.applied_at) { const dts = Date.parse(last.applied_at) / 1000; D.equity_curve = D.equity_curve.map(([t, v]) => t < dts ? [t, v + diff] : [t, v]); }
      }
      D.start_bankroll = LIVE.start_bankroll; D.initial_bankroll = LIVE.initial_bankroll;
      D.deposits = (LIVE.deposits || []).map(x => ({amount_usd: x.amount_usd, label: x.label, applied_at: Date.parse(x.applied_at) / 1000}));
    }
    D.positions = LIVE.positions || [];
    if (LIVE.watchlist && LIVE.watchlist.length) { D.watchlist = LIVE.watchlist; D.watchlist_updated = LIVE.t; }
    const have = new Set((D.decisions || []).map(key));
    const add = liveDecs.filter(d => !have.has(key(d)));
    if (add.length) D.decisions = add.concat(D.decisions || []).sort((a, b) => (b.ts || 0) - (a.ts || 0)).slice(0, 600);
    if (D.stats) D.stats.open_positions = D.positions.length;
    D.engine = LIVE.engine; D.learning_live = LIVE.learning; D.shadow = LIVE.shadow;
    D.bot_last_write = LIVE.t;
    if (Array.isArray(D.equity_curve) && isNum(LIVE.account.equity)) {
      const c = D.equity_curve, last = c[c.length - 1];
      if (!last || LIVE.t - last[0] > 30) c.push([LIVE.t, LIVE.account.equity]); else last[1] = LIVE.account.equity;
    }
  }
  const _render = render;
  render = function () { overlay(); _render(); renderLive(); };

  function ruleTxt() {
    const r = (LIVE && LIVE.rules) || {}, b = (D && D.bot) || {};
    const lo = r.size_min ?? b.position_usd_min, hi = r.size_max ?? b.position_usd_max, mo = r.max_open ?? b.max_open;
    const tiers = r.tiers || b.tiers || [0.25, 0.6, 1.2], sl = r.stop_loss ?? b.stop_loss ?? -0.25;
    return `${isNum(lo) ? usd(lo, 0) : '$8'}–${isNum(hi) ? usd(hi, 0) : '$15'}/trade · up to ${mo ?? 12} open · stop ${Math.round(sl * 100)}% · tiers +${tiers.map(t => Math.round(t * 100)).join('/+')}%`;
  }
  function stat(l, v, s) { return `<div class="stat"><div class="label">${l}</div><div class="v">${v}</div><div class="s">${s || '&nbsp;'}</div></div>`; }
  function renderLive() {
    const e = (D && D.engine) || null;
    show('#engineCard', !!e);
    if (e) {
      $('#engAge').textContent = fresh() ? 'live' : 'snapshot';
      $('#engNote').textContent = 'Live prices from DexScreener + Jupiter (free), new launches and migrations from the PumpPortal stream, safety checks from GMGN. Every safe coin that fires the volume trigger is also tracked as a no-money "shadow trade" so the bot learns from far more trades than it can afford.';
      $('#engStats').innerHTML = [
        stat('Coins tracked', (e.tokens_tracked ?? '–').toLocaleString(), `${e.tokens_fresh_20s ?? '–'} updated in last 20s`),
        stat('Price updates', `${(e.token_updates_per_min ?? 0).toLocaleString()}/min`, `${e.dex_requests_per_min ?? 0} DexScreener + ${e.jupiter_requests_per_min ?? 0} Jupiter calls/min`),
        stat('Checks per minute', (e.evaluations_per_min ?? 0).toLocaleString(), `decides every ${e.decide_every_s ?? 2}s`),
        stat('Safety data', `${e.with_gmgn_safety_data ?? '–'} coins`, `${e.gmgn_calls_per_min ?? 0} GMGN calls/min · ${e.deep_checks_per_min ?? 0} deep checks/min`),
        stat('Launch stream', `${e.ws_events_per_min ?? 0}/min`, e.ws_last_event_age_s != null ? `last event ${e.ws_last_event_age_s}s ago` : 'connecting'),
        stat('Shadow trades', `${(D.shadow || {}).open ?? e.shadows_open ?? 0} open`, D.shadow ? `${D.shadow.closed} closed · ${D.shadow.wins} wins (this session)` : ''),
      ].join('');
      const bs = $('#botStrip'); show(bs, true);
      bs.innerHTML = `<span>${fresh() ? '<span class="okchip">realtime</span>' : '<span class="warnchip">snapshot</span>'}</span><span>Tracking <b>${e.tokens_tracked}</b> coins</span><span><b>${(e.evaluations_per_min||0).toLocaleString()}</b> checks/min</span><span>Up <b>${Math.round((e.uptime_s||0)/60)}m</b></span>${isNum((D.bot||{}).sol_usd) ? `<span>SOL <b>${usd(D.bot.sol_usd,2)}</b></span>` : ''}<span>Rules: <b>${ruleTxt()}</b></span>`;
    }
    const lr = (D && (D.learning_live || D.learning)) || null;
    show('#learning', !!lr);
    if (lr) {
      const s = lr.stats || {}, m = lr.model || {};
      $('#lrnCount').textContent = s.rules_active != null ? `${s.rules_active} active rules` : '';
      $('#lrnNote').textContent = 'After every closed trade the bot writes a post-mortem. Rug-type losses block that deployer forever; a losing coin is blocked for 72h; the feature that set the loser apart becomes a candidate rule. A rule is only switched on after it proves itself on past trades in two separate time periods. Rules can only make entries stricter, never loosen the safety checks.';
      $('#lrnStats').innerHTML = [
        stat('Shadow trades learned from', (s.shadow_trades ?? 0).toLocaleString(), s.shadow_win_rate != null ? `win rate ${(s.shadow_win_rate*100).toFixed(0)}% · avg ${pct(s.shadow_avg_pnl_pct)}` : 'first ones close within hours'),
        stat('Real trades reviewed', (s.real_trades_logged ?? 0).toLocaleString(), ''),
        stat('Rules', `${s.rules_active ?? 0} on`, `${s.rules_probation ?? 0} being tested`),
        stat('Blocked', `${s.blocked_creators ?? 0} deployers`, `${s.blocked_tokens ?? 0} coins (72h)`),
      ].join('');
      const rules = (lr.rules || []).slice().reverse();
      $('#lrnRules').innerHTML = rules.length ? rules.map(r => `<div class="rule"><span class="rst ${esc(r.status)}">${esc(r.status)}</span><div><b>${esc(r.id)}</b> ${esc(r.plain)}<div class="muted small">${esc(r.source || '')}</div></div></div>`).join('') : '<div class="muted small">No rules yet. The first candidates appear after losing trades; mined rules need ~80 labeled shadow trades.</div>';
      const pm = lr.postmortems || [];
      $('#lrnPm').innerHTML = pm.length ? pm.map(p => `<div class="rule"><span class="rst ${p.pnl_usd > 0 ? 'active' : 'blocked'}">${p.pnl_usd > 0 ? 'win' : 'loss'}</span><div><b>#${esc(p.trade_id)} ${esc(p.symbol)}</b> ${susd(p.pnl_usd)} · ${esc(p.lesson)}<div class="muted small">${ago(p.ts)}</div></div></div>`).join('') : '<div class="muted small">Written after the next closed trade.</div>';
      $('#lrnModel').textContent = m.status ? `${m.status === 'active' ? 'In use as an entry filter' : m.status === 'shadow' ? 'Trained, not in use' : 'Waiting'}: ${m.why || ''}${m.auc_test != null ? ` (test AUC ${m.auc_test}, ${m.n} trades)` : ''}` : 'Not trained yet.';
    }
    const ln = $('#liveNote');
    if (ln) ln.textContent = connectedTo ? `Realtime feed: ${connectedTo.replace('wss://', '').split('/')[0]} · ${msgs} updates received` : 'Realtime feed connecting… (falls back to the 10-minute snapshot)';
  }

  function onMsg(topic, payload) {
    try {
      const L = JSON.parse(new TextDecoder().decode(payload));
      if (!L || !L.t || (LIVE && L.t < LIVE.t)) return;
      LIVE = L; liveAt = Date.now(); msgs++;
      const have = new Set(liveDecs.map(key));
      for (const d of (L.decisions || [])) if (!have.has(key(d))) liveDecs.unshift(d);
      liveDecs = liveDecs.slice(0, 300);
      lastOk = Date.now();
      if (!document.hidden) render();
    } catch (e) { /* ignore bad message */ }
  }
  function connect() {
    if (!window.mqtt) { setTimeout(connect, 500); return; }
    const url = BROKERS[bi % BROKERS.length];
    try { if (client) client.end(true); } catch (e) {}
    client = mqtt.connect(url, {clientId: 'mcl-view-' + Math.random().toString(16).slice(2, 10), clean: true, connectTimeout: 8000, reconnectPeriod: 4000, keepalive: 30});
    let ok = false;
    client.on('connect', () => { ok = true; connectedTo = url; client.subscribe(TOPIC, {qos: 0}); });
    client.on('message', onMsg);
    client.on('close', () => { connectedTo = null; });
    setTimeout(() => { if (!ok || !fresh()) { if (!fresh()) { bi++; connect(); } } }, 15000);
  }
  setInterval(() => {
    if (!fresh()) return;
    const el = $('#live'), t = $('#liveText');
    el.classList.remove('stale', 'err'); el.classList.add('ok');
    t.textContent = 'Realtime · ' + Math.max(0, Math.round((Date.now() - liveAt) / 1000)) + 's';
  }, 1000);
  document.addEventListener('visibilitychange', () => { if (!document.hidden && fresh()) render(); });
  window.__mclLiveTest = (obj) => onMsg(TOPIC, new TextEncoder().encode(JSON.stringify(obj)));   // local preview/testing only
  connect();
})();
