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

  let b2Lim = 12;
  document.addEventListener('click', e => { if (e.target && e.target.id === 'b2More') { b2Lim = b2Lim > 12 ? 12 : 1000; lastRender = 0; render(); } });
  window.mclB2 = () => ({ S, live, fresh: fresh() });
  async function poll() {
    if (!active() && S && document.body.dataset.bot !== 'home') return;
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

  const CT = ts => ts ? new Date(ts * 1000).toLocaleString('en-US', {timeZone: 'America/Chicago', hour: 'numeric', minute: '2-digit'}) : '–';
  const SRC = {geckoterminal_trending: 'GeckoTerminal trending', jupiter_lists: 'Jupiter token lists', jupiter_search: 'Jupiter search',
    dexscreener_prices: 'DexScreener prices', dexscreener_profiles: 'DexScreener profiles', geckoterminal_token_info: 'GeckoTerminal coin descriptions',
    pumpfun_ipfs_metadata: 'pump.fun descriptions', fxtwitter: 'X profiles & posts (fxtwitter)', x_signals_side_channel: "Kevin's X search feed"};
  const CAT = {meme_trend: 'Meme / trend', ai: 'AI', animal: 'Animal', political: 'Political', celebrity: 'Celebrity', culture: 'Culture',
    finance: 'Finance', news: 'News', charity: 'Charity', character: 'Character / mascot', unknown: 'Unlabeled'};
  const cat = c => CAT[c] || (c ? String(c).replace(/_/g, ' ') : '–');
  const EXIT = [[/^stop/, 'Stop loss'], [/^take_profit_1/, 'Sold half at profit'], [/^take_profit_2/, 'Take profit'], [/^trail_stop/, 'Trailing stop'],
    [/^back_to_entry/, 'Back to entry'], [/^time_flat/, 'Flat too long'], [/^max_hold/, 'Max hold time'], [/^alarm_liquidity/, 'Liquidity pulled'],
    [/^alarm_price/, 'Price collapse'], [/^stale/, 'No price data']];
  const exitTxt = r => { const last = String(r || '').split('|').slice(-1)[0].trim(); const m = EXIT.find(([re]) => re.test(last)); const val = (last.match(/\(([-+]?[\d.]+%)/) || [])[1]; return m ? m[1] + (val ? ` (${val.replace('-', '−')})` : '') : last.replace(/_/g, ' '); };
  const FEAT = {vol_ratio: '5-min volume vs hourly pace', bs_ratio: 'buys vs sells (5 min)', chg_m5: '5-min price change', chg_h1: '1-hour price change', chg_h6: '6-hour price change',
    liq_usd: 'pool liquidity', mcap_usd: 'market cap', mcap_liq_ratio: 'market cap / pool', rise_1m: 'rise in the last minute', holders: 'holders', top_holders_pct: 'top-holder share',
    organic_buy_share: 'organic buy share', net_buyers_5m: 'net buyers (5 min)', pair_age_min: 'pool age', social_score: 'social score', x_followers: 'X followers', desc_words: 'description length'};
  const feat = f => FEAT[f] || (String(f).startsWith('cat_') ? 'narrative: ' + cat(String(f).slice(4)) : String(f).replace(/_/g, ' '));
  const bars = list => { if (!list.length) return '<div class="muted small">Nothing yet.</div>'; const mx = Math.max(...list.map(x => x[1])); return '<div class="bars">' + list.map(([k, v]) => `<div class="brow"><span class="n" title="${esc(k)}">${esc(k)}</span><span class="t"><i style="width:${(v / mx * 100).toFixed(1)}%"></i></span><span class="c">${v.toLocaleString('en-US')}</span></div>`).join('') + '</div>'; };
  const cleanSkip = k => { const t = String(k).replace(/[\d.]+%?/g, '').replace(/^trigger:\s*/, '').replace(/\s+/g, ' ').trim(); return t.charAt(0).toUpperCase() + t.slice(1); };

  function render() {
    if (Date.now() - lastRender < 400) { clearTimeout(render.t); render.t = setTimeout(render, 450); return; } lastRender = Date.now();
    const on = active();
    SECS.concat(['b2Rules']).forEach(id => { const el = document.getElementById(id); if (el) el.classList.toggle('hidden', !on); });
    if (!on) return;
    const A = Object.assign({}, (S && S.account) || {}, fresh() ? live.account : {});
    const cfg = (S && S.config) || {};
    $('#b2Age').innerHTML = fresh() ? '<span class="up">live</span>' : S ? 'updated ' + ago(tsOf(S.generated_at)) : 'loading…';
    const note = $('#b2Note'); if (note) note.classList.add('hidden');
    $('#b2Head').innerHTML = [
      stat('Equity', usd(A.equity), `<span class="${cls(A.pnl_usd)}">${sgn(A.pnl_usd)} (${pc(A.pnl_pct, 1)})</span> vs $10,000 start`),
      stat('Cash', usd(A.cash, 0), `${usd(A.positions_value, 0)} in ${A.open_positions ?? 0} open positions`),
      stat('Closed trades', (A.closed_trades ?? 0).toLocaleString('en-US'), A.win_rate == null ? 'win rate after the first exits' : `win rate ${(A.win_rate * 100).toFixed(1)}%`),
      stat('Realized P&L', `<span class="${cls(A.realized_pnl)}">${sgn(A.realized_pnl, 0)}</span>`, `fees + slippage ${usd(A.fees_paid, 0)}`),
      stat('Entries last hour', (A.entries_last_hour ?? '–').toLocaleString('en-US'), `${A.entries_last_10m ?? 0} in the last 10 min`),
      stat('Volume traded', usd(A.volume_usd, 0), `${A.shadows_open ?? 0} practice "shadow" trades open`)].join('');
    $('#b2Chart').innerHTML = spark(S && S.equity_curve);
    // rules (plain English, from the live config)
    const P2 = v => isNum(v) ? Math.round(v * 100) + '%' : '–';
    $('#b2RulesBody').innerHTML = `<dl class="rules">
      <div><dt>Size per trade</dt><dd>up to ${P2(cfg.size_pct_equity)} of equity and never more than ${((cfg.size_pct_liq || 0.005) * 100).toFixed(1)}% of the pool (about $150)</dd></div>
      <div><dt>Which coins</dt><dd>pools of at least $${Math.round((cfg.min_liq || 30000) / 1000)}k that pass every safety check (mint and freeze revoked, holder spread, no rug history)</dd></div>
      <div><dt>Entry</dt><dd>price up 8–30% in 5 minutes with buys at least 1.5× sells</dd></div>
      <div><dt>Stop loss</dt><dd>${P2(cfg.stop)}</dd></div>
      <div><dt>Take profit</dt><dd>sell half at +${P2(cfg.tp1)}, the rest on a ${P2(cfg.trail)} trailing stop or at +${P2(cfg.tp2)}</dd></div>
      <div><dt>Time limits</dt><dd>${cfg.flat_min ? `exit if flat after ${cfg.flat_min} min, ` : ''}max ${cfg.max_hold_min || 120} min per trade, ${cfg.cooldown_min || 120}-min wait before re-buying the same coin</dd></div>
      <div><dt>Costs</dt><dd>same fees and slippage model as Bot 1</dd></div></dl>`;
    // positions
    const P = (fresh() && live.positions && live.positions.length) ? live.positions : ((S && S.positions) || []);
    $('#b2PosCount').textContent = A.open_positions ?? P.length;
    $('#b2Pos').innerHTML = P.length ? `<div class="table-wrap"><table class="tbl"><thead><tr><th>Coin</th><th>Narrative</th><th class="r">Size</th><th class="r">P&amp;L</th><th class="r">Held</th><th class="r">Pool</th></tr></thead><tbody>` +
      P.map(p => `<tr><td>${tok(p.a, p.sym)}${p.tp1 ? ' <span class="tag">half sold</span>' : ''}</td><td class="muted">${esc(cat(p.cat))}</td><td class="r">${usd(p.cost, 0)}</td>
        <td class="r ${cls(p.pnl_pct)}">${pc(p.pnl_pct)}</td><td class="r">${isNum(p.age_min) ? p.age_min.toFixed(0) + ' min' : '–'}</td><td class="r">${isNum(p.liq) ? '$' + Math.round(p.liq / 1000) + 'k' : '–'}</td></tr>`).join('') + '</tbody></table></div>'
      : '<div class="empty">No open positions right now.</div>';
    // trades
    const T = (S && S.trades) || [];
    $('#b2TrCount').textContent = (A.closed_trades ?? T.length).toLocaleString('en-US');
    $('#b2Tr').innerHTML = T.length ? `<div class="table-wrap"><table class="tbl"><thead><tr><th>Coin</th><th>Narrative</th><th class="r">Size</th><th class="r">P&amp;L</th><th class="r">P&amp;L %</th><th class="r">Held</th><th>Exit reason</th><th class="r">Closed (CT)</th></tr></thead><tbody>` +
      T.slice(0, b2Lim).map(t => { const p = n(t.pnl_usd), pp = n(t.pnl_pct); return `<tr><td>${tok(t.address, t.symbol)}</td><td class="muted">${esc(cat(t.category))}</td><td class="r">${usd(n(t.cost_usd), 0)}</td>
        <td class="r ${cls(p)}">${sgn(p)}</td><td class="r ${cls(pp)}">${isNum(pp) ? pc(pp * 100) : '–'}</td><td class="r">${n(t.hold_minutes) ?? '–'} min</td><td class="muted wide">${esc(exitTxt(t.exit_reasons))}</td><td class="r muted">${CT(tsOf(t.closed_at))}</td></tr>`; }).join('') + '</tbody></table></div>'
      + (T.length > 12 ? `<button class="more" id="b2More">${b2Lim > 12 ? 'Show fewer' : 'Show all ' + T.length}</button>` : '')
      : '<div class="empty">No closed trades yet.</div>';
    // narratives
    const L = (S && S.learning) || {}, NR = L.narratives || {}, ob = (S && S.open_by_category) || {};
    const cats = Object.keys(Object.assign({}, NR, ob)).sort((a, b) => (((NR[b] || {}).real || {}).n || 0) - (((NR[a] || {}).real || {}).n || 0));
    $('#b2NarrT').innerHTML = cats.length ? `<div class="table-wrap"><table class="tbl"><thead><tr><th>Narrative</th><th class="r">Open now</th><th class="r">Trades</th><th class="r">Win rate</th><th class="r">Avg P&amp;L</th><th class="r">Practice trades</th><th class="r">Practice avg</th></tr></thead><tbody>` +
      cats.map(c => { const r = (NR[c] || {}).real || {}, s = (NR[c] || {}).shadow || {}; return `<tr><td><b>${esc(cat(c))}</b></td><td class="r">${ob[c] || 0}</td><td class="r">${r.n || 0}</td><td class="r">${r.n ? (r.win_rate * 100).toFixed(0) + '%' : '–'}</td>
        <td class="r ${cls(r.avg_pnl_pct)}">${r.n ? pc(r.avg_pnl_pct) : '–'}</td><td class="r">${s.n || 0}</td><td class="r ${cls(s.avg_pnl_pct)}">${s.n ? pc(s.avg_pnl_pct) : '–'}</td></tr>`; }).join('') + '</tbody></table></div>'
      : '<div class="empty">Narrative stats appear after the first trades close.</div>';
    // learning
    const m = L.model || {}, st = L.stats || {};
    const rules = (L.rules || []);
    $('#b2LearnBody').innerHTML = `<div class="statgrid">${[
      stat('Trades learned from', (st.rows ?? 0).toLocaleString('en-US'), `${st.real_rows ?? 0} real + practice trades`),
      stat('Model', esc(m.status || 'waiting'), m.auc_test != null ? `test score ${m.auc_test} · social weight ${m.social_weight_share != null ? Math.round(m.social_weight_share * 100) + '%' : '–'}` : 'needs more trades'),
      stat('Rules switched on', st.rules_active ?? 0, `${st.rules_probation ?? 0} being tested`),
      stat('Blocked deployers', st.blocked_creators ?? 0, 'after rug-type exits')].join('')}</div>
      ${m.why ? `<p class="muted small">${esc(m.why)}${m.test_avg_pnl_all_pct != null ? ` · out-of-sample: all ${pc(m.test_avg_pnl_all_pct)} vs kept ${pc(m.test_avg_pnl_kept_pct)}` : ''}</p>` : ''}
      ${m.top_factors ? '<h3 class="sub">What the model weighs most</h3><ul class="plain">' + m.top_factors.map(f => `<li><span class="${f.direction === 'helps' ? 'up' : 'down'}">${f.direction === 'helps' ? 'helps' : 'hurts'}</span> ${esc(feat(f.feature))} <span class="muted">(${esc(f.kind)})</span></li>`).join('') + '</ul>' : ''}
      <h3 class="sub">Rules</h3>
      ${rules.length ? rules.map(r => `<div class="rule"><span class="rst ${esc(r.status)}">${esc(r.status)}</span><div>${esc(r.plain)}</div></div>`).join('') : '<div class="muted small">No rules yet. Each losing trade proposes one; it is only used after it holds up on older and newer trades.</div>'}
      <h3 class="sub">Latest lessons</h3>
      ${(L.postmortems || []).slice(0, 6).map(p => `<div class="rule"><span class="${cls(p.pnl_usd)} num">${sgn(p.pnl_usd)}</span><div><b>${esc(p.symbol)}</b> <span class="muted">${esc(cat(p.category))}</span> · ${esc(p.lesson)}</div></div>`).join('') || '<div class="muted small">None yet.</div>'}`;
    // research sources + X feed + activity
    const src = (S && S.sources) || {}, x = (S && S.x_side_channel) || {}, sk = (S && S.skip_reasons) || {};
    const E = Object.assign({}, (S && S.engine) || {}, fresh() ? live.engine : {});
    const agg = {}; Object.entries(sk).forEach(([k, v]) => { const c = cleanSkip(k); agg[c] = (agg[c] || 0) + v; });
    $('#b2SrcBody').innerHTML = `<div class="statgrid">${[
      stat('Coins watched', (E.universe ?? '–').toLocaleString('en-US'), `${E.fresh_20s ?? '–'} priced in the last 20 s`),
      stat('X search feed', x.coins ? `${x.coins} coins` : 'no data yet', x.updated_at ? 'updated ' + ago(tsOf(x.updated_at)) : 'checked every 5 min'),
      stat('Coins checked', (E.evals_total ?? 0).toLocaleString('en-US'), `engine up ${E.uptime_min ?? 0} min`),
      stat('Price requests', `${E.dex_req_per_min ?? 0} / min`, 'DexScreener')].join('')}</div>
      <h3 class="sub">Free data sources</h3>
      <div class="table-wrap"><table class="tbl"><thead><tr><th>Source</th><th class="r">Worked</th><th class="r">Failed</th><th>Last problem</th></tr></thead><tbody>${Object.entries(src).map(([k, v]) => `<tr><td>${esc(SRC[k] || k.replace(/_/g, ' '))}</td><td class="r">${(v.ok || 0).toLocaleString('en-US')}</td><td class="r ${v.errors ? 'down' : ''}">${v.errors || 0}</td><td class="muted">${esc((v.last_error || '').replace(/^HTTPError: HTTP Error /, 'HTTP ')) || '–'}</td></tr>`).join('')}</tbody></table></div>
      <h3 class="sub">Why coins were skipped</h3>
      ${bars(Object.entries(agg).sort((a, b) => b[1] - a[1]).slice(0, 10))}
      <h3 class="sub">Latest decisions</h3>
      <div class="feed">${(((fresh() && live.recent) || (S && S.recent)) || []).slice(0, 20).map(d => `<div class="dec"><span class="badge ${d.verdict === 'buy' ? 'b-buy' : 'b-skip'}">${esc(d.verdict)}</span><div><div class="meta"><span><b>${tok(d.address, d.symbol)}</b></span><span>${ago(d.ts)}</span></div><div class="why">${esc(d.reason)}</div></div></div>`).join('') || '<div class="muted small">–</div>'}</div>`;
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
