'use strict';
// Bot 2 ($10k narrative scalper) dashboard. Reads botstate/bot2/summary.json (10-min snapshot, refreshed every minute)
// and overlays the live MQTT feed on its own topic. Practice money only; nothing here can send anything to the bot.
(function () {
  const BASES = ['botstate/bot2/', 'bot/bot2/state/', 'bot2/state/'];
  const TOPIC = 'mcl-efbf3b7d9825/v1/bot2/live';
  const BROKERS = ['wss://broker.hivemq.com:8884/mqtt', 'wss://broker.emqx.io:8084/mqtt'];
  let S = null, live = null, liveAt = 0, base = null, client = null, bi = 0, lastRender = 0;
  const $ = s => document.querySelector(s);
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const isNum = v => typeof v === 'number' && isFinite(v);
  const n = v => (v === null || v === undefined || v === '') ? null : Number(v);
  const usd = (v, d = 2) => !isNum(v) ? '–' : (v < 0 ? '-$' : '$') + Math.abs(v).toLocaleString(undefined, {minimumFractionDigits: d, maximumFractionDigits: d});
  const sgn = (v, d = 2) => !isNum(v) ? '–' : (v >= 0 ? '+' : '') + usd(v, d);
  const pc = (v, d = 1) => !isNum(v) ? '–' : (v >= 0 ? '+' : '') + v.toFixed(d) + '%';
  const cls = v => !isNum(v) ? 'flat' : v > 0 ? 'up' : v < 0 ? 'down' : 'flat';
  const ago = ts => { if (!ts) return ''; const s = Math.max(0, Date.now() / 1000 - ts); return s < 60 ? Math.floor(s) + 's ago' : s < 3600 ? Math.floor(s / 60) + 'm ago' : s < 86400 ? Math.floor(s / 3600) + 'h ago' : Math.floor(s / 86400) + 'd ago'; };
  const tsOf = v => typeof v === 'number' ? v : (Date.parse(v) / 1000 || null);
  const stat = (l, v, s) => `<div class="stat"><div class="label">${l}</div><div class="v">${v}</div><div class="s">${s || '&nbsp;'}</div></div>`;
  const tok = (a, sym) => a ? `<a class="tok" href="https://gmgn.ai/sol/token/${encodeURIComponent(a)}" target="_blank" rel="noopener">${esc(sym || a.slice(0, 4) + '…')}</a>` : esc(sym || '?');
  const fresh = () => live && Date.now() - liveAt < 20000;
  const active = () => document.body.dataset.bot === 'bot2';
  const SECS = ['bot2Coming', 'b2Positions', 'b2Trades', 'b2Narr', 'b2Learn', 'b2Sources'];

  async function poll() {
    if (!active() && S) return;
    for (const b of (base ? [base] : BASES)) {
      try {
        const r = await fetch(b + 'summary.json?t=' + Math.floor(Date.now() / 30000), {cache: 'no-cache'});
        if (!r.ok) continue;
        S = await r.json(); base = b; break;
      } catch (e) { /* next */ }
    }
    render();
  }

  function spark(curve) {
    if (!curve || curve.length < 2) return '<div class="muted small">Equity curve appears after the first 10 minutes.</div>';
    const pts = curve.map(([t, v]) => [tsOf(t), v]).filter(p => p[0] && isNum(p[1]));
    const xs = pts.map(p => p[0]), ys = pts.map(p => p[1]);
    const x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(...ys, 10000), y1 = Math.max(...ys, 10000);
    const W = 600, H = 120, X = t => (t - x0) / Math.max(x1 - x0, 1) * W, Y = v => H - (v - y0) / Math.max(y1 - y0, 1e-9) * (H - 8) - 4;
    const d = pts.map((p, i) => (i ? 'L' : 'M') + X(p[0]).toFixed(1) + ' ' + Y(p[1]).toFixed(1)).join(' ');
    const last = ys[ys.length - 1], col = last >= 10000 ? 'var(--green)' : 'var(--red)';
    return `<svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" style="width:100%;height:120px;display:block">
      <line x1="0" x2="${W}" y1="${Y(10000).toFixed(1)}" y2="${Y(10000).toFixed(1)}" stroke="var(--line2)" stroke-dasharray="4 4"/>
      <path d="${d}" fill="none" stroke="${col}" stroke-width="2" vector-effect="non-scaling-stroke"/></svg>
      <div class="muted small">dashed line = $10,000 start · ${pts.length} points</div>`;
  }

  function render() {
    if (Date.now() - lastRender < 400) return; lastRender = Date.now();
    const on = active();
    SECS.forEach(id => { const el = document.getElementById(id); if (el) el.classList.toggle('hidden', !on); });
    if (!on) return;
    const A = Object.assign({}, (S && S.account) || {}, fresh() ? live.account : {});
    const cfg = (S && S.config) || {};
    const when = fresh() ? '<span class="up">live</span>' : S ? 'snapshot ' + ago(tsOf(S.generated_at)) : 'waiting for the first snapshot…';
    $('#b2Age').innerHTML = when;
    $('#b2Head').innerHTML = [
      stat('Virtual equity', usd(A.equity), `<span class="${cls(A.pnl_usd)}">${sgn(A.pnl_usd)} (${pc(A.pnl_pct, 2)})</span> vs $10,000`),
      stat('Cash', usd(A.cash, 0), `${usd(A.positions_value, 0)} in ${A.open_positions ?? 0} open trades`),
      stat('Trades / hour', (A.entries_last_hour ?? '–').toLocaleString(), `${A.entries_last_10m ?? 0} in the last 10 min`),
      stat('Closed trades', (A.closed_trades ?? 0).toLocaleString(), A.win_rate == null ? 'win rate after the first exits' : `win rate ${(A.win_rate * 100).toFixed(1)}%`),
      stat('Realized P&L', `<span class="${cls(A.realized_pnl)}">${sgn(A.realized_pnl)}</span>`, `fees + slippage paid ${usd(A.fees_paid, 0)}`),
      stat('Volume traded', usd(A.volume_usd, 0), `${A.shadows_open ?? 0} no-money shadow trades open`)].join('');
    $('#b2Note').textContent = `Separate $10,000 practice book (does not share cash with Bot 1). Up to ~${Math.round((cfg.size_pct_equity || 0.015) * 100 * 10) / 10}% of equity per trade and never more than ${((cfg.size_pct_liq || 0.005) * 100).toFixed(1)}% of the pool (pools ≥ $${Math.round((cfg.min_liq || 30000) / 1000)}k), so a trade is ~$150. Exits: stop ${Math.round((cfg.stop || -0.1) * 100)}%, half at +${Math.round((cfg.tp1 || 0.12) * 100)}%, rest on a ${Math.round((cfg.trail || 0.07) * 100)}% trail or +${Math.round((cfg.tp2 || 0.3) * 100)}%, ${cfg.flat_min ? `out if flat after ${cfg.flat_min} min, ` : ''}max ${cfg.max_hold_min || 120} min, ${cfg.cooldown_min || 120}-min cooldown per coin. Entries need +8% in 5 min with buys ≥ 1.5× sells (looser triggers lost money after fees in the backtest). Same fees/slippage model as Bot 1.`;
    $('#b2Chart').innerHTML = spark(S && S.equity_curve);
    // positions
    const P = (fresh() && live.positions && live.positions.length) ? live.positions : ((S && S.positions) || []);
    $('#b2PosCount').textContent = A.open_positions ?? P.length;
    $('#b2Pos').innerHTML = P.length ? `<div class="table-wrap"><table class="tbl"><tr><th>Coin</th><th>Story</th><th class="r">Size</th><th class="r">P&L</th><th class="r">Age</th><th class="r">Pool</th></tr>` +
      P.map(p => `<tr><td>${tok(p.a, p.sym)}${p.tp1 ? ' <span class="pill paper">½ sold</span>' : ''}</td><td class="muted">${esc(p.cat || '')}</td><td class="r">${usd(p.cost, 0)}</td>
        <td class="r ${cls(p.pnl_pct)}">${pc(p.pnl_pct)}</td><td class="r">${isNum(p.age_min) ? p.age_min.toFixed(0) + 'm' : '–'}</td><td class="r">${isNum(p.liq) ? '$' + Math.round(p.liq / 1000) + 'k' : '–'}</td></tr>`).join('') + '</table></div>'
      : '<div class="muted small">No open trades right now.</div>';
    // trades
    const T = (S && S.trades) || [];
    $('#b2TrCount').textContent = (A.closed_trades ?? T.length).toLocaleString();
    $('#b2Tr').innerHTML = T.length ? `<div class="table-wrap"><table class="tbl"><tr><th>Coin</th><th>Story</th><th class="r">Size</th><th class="r">P&L</th><th class="r">Held</th><th>Exit</th><th class="r">Closed</th></tr>` +
      T.slice(0, 80).map(t => { const p = n(t.pnl_usd), pp = n(t.pnl_pct); return `<tr><td>${tok(t.address, t.symbol)}</td><td class="muted">${esc(t.category || '')}</td><td class="r">${usd(n(t.cost_usd), 0)}</td>
        <td class="r ${cls(p)}">${sgn(p)} <span class="muted small">${isNum(pp) ? pc(pp * 100) : ''}</span></td><td class="r">${n(t.hold_minutes) ?? '–'}m</td><td class="muted small">${esc(String(t.exit_reasons || '').split('|').slice(-1)[0])}</td><td class="r muted small">${ago(tsOf(t.closed_at))}</td></tr>`; }).join('') + '</table></div>'
      : '<div class="muted small">No closed trades yet.</div>';
    // narratives
    const L = (S && S.learning) || {}, NR = L.narratives || {}, ob = (S && S.open_by_category) || {};
    const cats = Object.keys(Object.assign({}, NR, ob)).sort((a, b) => ((NR[b] || {}).real || {}).n - ((NR[a] || {}).real || {}).n || 0);
    $('#b2NarrT').innerHTML = cats.length ? `<div class="table-wrap"><table class="tbl"><tr><th>Narrative</th><th class="r">Open</th><th class="r">Trades</th><th class="r">Win</th><th class="r">Avg P&L</th><th class="r">Shadows</th><th class="r">Shadow avg</th></tr>` +
      cats.map(c => { const r = (NR[c] || {}).real || {}, s = (NR[c] || {}).shadow || {}; return `<tr><td>${esc(c)}</td><td class="r">${ob[c] || 0}</td><td class="r">${r.n || 0}</td><td class="r">${r.n ? (r.win_rate * 100).toFixed(0) + '%' : '–'}</td>
        <td class="r ${cls(r.avg_pnl_pct)}">${r.n ? pc(r.avg_pnl_pct) : '–'}</td><td class="r">${s.n || 0}</td><td class="r ${cls(s.avg_pnl_pct)}">${s.n ? pc(s.avg_pnl_pct) : '–'}</td></tr>`; }).join('') + '</table></div>'
      : '<div class="muted small">Narrative stats appear after the first trades close.</div>';
    // learning
    const m = L.model || {}, st = L.stats || {};
    const rules = (L.rules || []);
    $('#b2LearnBody').innerHTML = `<div class="statgrid">${[
      stat('Labeled rows', (st.rows ?? 0).toLocaleString(), `${st.real_rows ?? 0} real trades + shadows`),
      stat('Model', esc(m.status || 'waiting'), m.auc_test != null ? `test AUC ${m.auc_test} · social share ${m.social_weight_share != null ? Math.round(m.social_weight_share * 100) + '%' : '–'}` : esc(m.why || '')),
      stat('Rules active', st.rules_active ?? 0, `${st.rules_probation ?? 0} on probation`),
      stat('Blocked deployers', st.blocked_creators ?? 0, 'after rug-type exits')].join('')}</div>
      ${m.top_factors ? '<div class="label" style="margin-top:14px">What the model weighs most</div><div class="feed" style="max-height:none">' + m.top_factors.map(f => `<div class="small"><span class="${f.direction === 'helps' ? 'up' : 'down'}">${f.direction}</span> · ${esc(f.feature)} <span class="muted">(${f.kind}, ${f.weight})</span></div>`).join('') + '</div>' : ''}
      ${m.why ? `<div class="muted small" style="margin-top:8px">${esc(m.why)}${m.test_avg_pnl_all_pct != null ? ` · out-of-sample: all ${pc(m.test_avg_pnl_all_pct)} vs kept ${pc(m.test_avg_pnl_kept_pct)}` : ''}</div>` : ''}
      <div class="label" style="margin-top:14px">Rules</div>
      ${rules.length ? rules.map(r => `<div class="rule small"><span class="rst ${esc(r.status)}">${esc(r.status)}</span> ${esc(r.id)} · ${esc(r.plain)}</div>`).join('') : '<div class="muted small">No rules yet. Each losing trade proposes one; it is used only after it holds up on older and newer trades.</div>'}
      <div class="label" style="margin-top:14px">Latest post-mortems</div>
      ${(L.postmortems || []).slice(0, 8).map(p => `<div class="small"><span class="${cls(p.pnl_usd)}">${sgn(p.pnl_usd)}</span> ${esc(p.symbol)} <span class="muted">(${esc(p.category || '')})</span> · ${esc(p.lesson)}</div>`).join('') || '<div class="muted small">None yet.</div>'}`;
    // research sources + X side channel + activity
    const src = (S && S.sources) || {}, x = (S && S.x_side_channel) || {}, sk = (S && S.skip_reasons) || {};
    const E = Object.assign({}, (S && S.engine) || {}, fresh() ? live.engine : {});
    $('#b2SrcBody').innerHTML = `<div class="statgrid">${[
      stat('Coins watched', (E.universe ?? '–').toLocaleString(), `${E.fresh_20s ?? '–'} priced in the last 20s`),
      stat('Own price calls', `${E.dex_req_per_min ?? 0}/min`, 'DexScreener (shares the free feeds with Bot 1)'),
      stat('X search feed', x.coins ? `${x.coins} coins` : 'not connected', x.updated_at ? 'updated ' + ago(tsOf(x.updated_at)) : 'waiting for x_signals.json'),
      stat('Checks so far', (E.evals_total ?? 0).toLocaleString(), `up ${E.uptime_min ?? 0} min`)].join('')}</div>
      <div class="table-wrap" style="margin-top:12px"><table class="tbl"><tr><th>Free source</th><th class="r">OK</th><th class="r">Errors</th><th>Last error</th></tr>${Object.entries(src).map(([k, v]) => `<tr><td>${esc(k.replace(/_/g, ' '))}</td><td class="r">${v.ok}</td><td class="r">${v.errors}</td><td class="muted small">${esc(v.last_error || '')}</td></tr>`).join('')}</table></div>
      <div class="label" style="margin-top:14px">Why coins were skipped</div>
      ${Object.entries(sk).map(([k, v]) => `<div class="small">${esc(k)} <span class="muted">× ${v.toLocaleString()}</span></div>`).join('') || '<div class="muted small">–</div>'}
      <div class="label" style="margin-top:14px">Latest activity</div>
      <div class="feed">${(((fresh() && live.recent) || (S && S.recent)) || []).slice(0, 25).map(d => `<div class="small"><span class="badge ${d.verdict === 'buy' ? 'b-buy' : 'b-skip'}">${esc(d.verdict)}</span> ${tok(d.address, d.symbol)} · ${esc(d.reason)} <span class="muted">${ago(d.ts)}</span></div>`).join('')}</div>`;
  }

  function connect() {
    if (typeof mqtt === 'undefined') { setTimeout(connect, 1500); return; }
    const url = BROKERS[bi % BROKERS.length]; bi++;
    try {
      client = mqtt.connect(url, {clientId: 'mcl-b2-' + Math.random().toString(16).slice(2, 10), clean: true, connectTimeout: 8000, reconnectPeriod: 0, keepalive: 30});
      client.on('connect', () => client.subscribe(TOPIC, {qos: 0}));
      client.on('message', (_, payload) => { try { live = JSON.parse(payload.toString()); liveAt = Date.now(); if (active()) render(); } catch (e) {} });
      client.on('close', () => { try { client.end(true); } catch (e) {} setTimeout(connect, 4000); });
      client.on('error', () => {});
    } catch (e) { setTimeout(connect, 4000); }
  }
  document.addEventListener('botchange', () => { render(); if (active()) poll(); });
  document.addEventListener('DOMContentLoaded', () => { poll(); setInterval(poll, 60000); setInterval(() => active() && render(), 5000); setTimeout(connect, 800); });
})();
