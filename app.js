'use strict';
const $ = s => document.querySelector(s);
const POLL_MS = 10000;
let API = '/api/summary';  // falls back to ./summary.json when served as static files
let trLimit = 12;
let D = null, etag = null, lastOk = 0, decFilter = 'all', decLimit = 60, chartRange = 0;

// ---------- formatting
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const isNum = v => typeof v === 'number' && isFinite(v);
function usd(v, d) {
  if (!isNum(v)) return '–';
  const a = Math.abs(v);
  if (d === undefined) d = a >= 100 ? 0 : 2;
  if (a >= 1e9) return (v<0?'-':'') + '$' + (a/1e9).toFixed(2) + 'B';
  if (a >= 1e6) return (v<0?'-':'') + '$' + (a/1e6).toFixed(2) + 'M';
  if (a >= 1e4) return (v<0?'-':'') + '$' + (a/1e3).toFixed(1) + 'K';
  return (v<0?'-':'') + '$' + a.toLocaleString(undefined, {minimumFractionDigits: d, maximumFractionDigits: d});
}
const susd = v => !isNum(v) ? '–' : (v > 0 ? '+' : '') + usd(v);
const pct = (v, d=1) => !isNum(v) ? '–' : (v > 0 ? '+' : '') + v.toFixed(d) + '%';
function price(v) {
  if (!isNum(v)) return '–';
  if (v === 0) return '$0';
  if (v >= 1) return '$' + v.toFixed(4);
  const s = v.toExponential(3); const e = -Math.floor(Math.log10(v));
  if (e > 5) { const m = v.toPrecision(4).replace(/^0\.0+/, ''); return '$0.0' + subscript(e - 1) + m.replace('.', '').slice(0,4); }
  return '$' + v.toPrecision(4);
}
const subscript = n => String(n).split('').map(c => '₀₁₂₃₄₅₆₇₈₉'[+c]).join('');
const cls = v => !isNum(v) || v === 0 ? 'flat' : v > 0 ? 'up' : 'down';
function ago(ts) {
  if (!ts) return '';
  const s = Math.max(0, Date.now()/1000 - ts);
  if (s < 60) return Math.floor(s) + 's ago';
  if (s < 3600) return Math.floor(s/60) + 'm ago';
  if (s < 86400) return Math.floor(s/3600) + 'h ago';
  return Math.floor(s/86400) + 'd ago';
}
const TZ = 'America/Chicago';
const tfmt = ts => ts ? new Date(ts*1000).toLocaleString('en-US', {timeZone: TZ, month:'short', day:'numeric', hour:'numeric', minute:'2-digit'}) + ' CT' : '–';
const short = a => a ? (a.length > 12 ? a.slice(0,4) + '…' + a.slice(-4) : a) : '';
const tokLink = (t, inner) => t.address ? `<a class="tok" href="https://gmgn.ai/sol/token/${encodeURIComponent(t.address)}" target="_blank" rel="noopener">${inner}</a>` : inner;
const symOf = t => esc(t.symbol || t.name || short(t.address) || '?');
const show = (sel, on) => { const el = typeof sel === 'string' ? $(sel) : sel; el && el.classList.toggle('hidden', !on); };
function fmtVal(v) {
  if (v === null || v === undefined) return '–';
  if (typeof v === 'number') return Math.abs(v) >= 1000 ? v.toLocaleString(undefined,{maximumFractionDigits:0}) : (+v.toPrecision(4)).toString();
  if (typeof v === 'boolean') return v ? 'yes' : 'no';
  if (typeof v === 'object') return JSON.stringify(v).slice(0, 60);
  return String(v).slice(0, 60);
}
const EXITS = {cashout_tier1: 'Took profit (tier 1)', cashout_tier2: 'Took profit (tier 2)', cashout_tier3: 'Took profit (tier 3)', dead_money_exit: 'Not moving, closed',
  alarm_fast_drop_falling_volume: 'Fast drop on falling volume', time_exit: 'Max hold time', hard_stop: 'Stop loss', trailing_stop: 'Trailing stop', trail_stop: 'Trailing stop',
  stop_loss: 'Stop loss', rug_exit: 'Rug alarm', liquidity_pulled: 'Liquidity pulled'};
const exitPlain = r => String(r || '').split(/,\s*(?![^()]*\))/).filter(Boolean).map(x => { const m = x.trim().match(/^([a-z0-9_]+)(\((.*)\))?$/i); if (!m) return x.trim(); const nm = EXITS[m[1]] || (m[1].charAt(0).toUpperCase() + m[1].slice(1)).replace(/_/g, ' '); return nm + (m[3] ? ` (${m[3]})` : ''); }).join(' · ');
const pretty = k => String(k).replace(/_/g, ' ').replace(/^([A-Z]+)\./, (m, g) => g + ' · ');

// ---------- data
async function poll() {
  try {
    const r = await fetch(API, {headers: etag ? {'If-None-Match': etag} : {}, cache: 'no-cache'});
    if (r.status === 404 && API !== 'summary.json') { API = 'summary.json'; etag = null; return poll(); }
    if (r.status === 304) { lastOk = Date.now(); }
    else if (r.ok) { etag = r.headers.get('ETag'); D = await r.json(); lastOk = Date.now(); render(); }
    else throw new Error(r.status);
  } catch (e) { /* keep showing last data */ }
  liveBadge();
}
function liveBadge() {
  const el = $('#live'); const t = $('#liveText');
  const age = (Date.now() - lastOk) / 1000;
  el.classList.remove('ok','stale','err');
  if (!lastOk) { el.classList.add('err'); t.textContent = 'Offline'; return; }
  if (age > 45) { el.classList.add('err'); t.textContent = 'Reconnecting…'; return; }
  const bw = D && D.bot_last_write;
  if (bw && Date.now()/1000 - bw > 3600) { el.classList.add('stale'); t.textContent = 'Live · bot idle ' + ago(bw).replace(' ago',''); return; }
  el.classList.add('ok'); t.textContent = bw ? 'Live · bot ' + ago(bw) : 'Live';
}

// ---------- render
function render() {
  if (!D || D.error) return;
  const a = D.account || {}, s = D.stats || {};
  const hasAcct = isNum(a.equity);
  const hasAny = hasAcct || (D.decisions||[]).length || (D.watchlist||[]).length || (D.trades||[]).length || (D.dataset && D.dataset.present);

  // warm-up card
  const warm = $('#warmup');
  show(warm, !hasAcct);
  if (!hasAcct) warm.innerHTML = `<div class="spinner"></div><h3>${hasAny ? 'Collecting data…' : 'Bot is warming up'}</h3>
    <div class="muted">${hasAny ? 'The paper bot hasn\u2019t written its account file yet. Sections fill in as soon as it does.' : 'The paper-trading bot hasn\u2019t written any results yet. This page updates by itself every 10 seconds, so just leave it open.'}</div>`;

  // hero
  show('#overview', hasAcct);
  if (hasAcct) {
    $('#equity').textContent = usd(a.equity, 2);
    const d = a.pnl_total;
    $('#equityDelta').innerHTML = `<span class="${cls(d)}">${susd(d)} (${pct(D.start_bankroll ? d / D.start_bankroll * 100 : null)})</span> <span class="muted">since start</span>`;
    $('#startAmt').textContent = (+D.start_bankroll).toLocaleString();
    $('#targetAmt').textContent = (+D.target).toLocaleString();
    const deps = (D.deposits || []).filter(x => isNum(x.amount_usd));
    const depTxt = deps.length ? `Started ${usd(D.initial_bankroll, 0)}, ` + deps.map(x => `+${usd(x.amount_usd, 0)} added ${x.label || tfmt(x.applied_at)}`).join(', ') + ' · ' : '';
    $('#multiple').textContent = depTxt + (isNum(a.multiple) ? a.multiple.toFixed(2) + 'x of ' + (D.target / D.start_bankroll).toFixed(0) + 'x needed' : '');
    const t0 = $('#tick0'); if (t0) t0.textContent = usd(D.start_bankroll, 0);
    // log-scale progress feels honest for a 50x goal: each doubling is visible
    const lp = v => Math.max(0, Math.min(1, Math.log(Math.max(v, D.start_bankroll) / D.start_bankroll) / Math.log(D.target / D.start_bankroll)));
    $('#goalBar').style.width = (lp(a.equity) * 100).toFixed(2) + '%';
    const ticks = $('.ticks').children; [20,100,500,1000].forEach((v,i) => ticks[i].style.left = (lp(v)*100) + '%');
    const need = D.target - a.equity;
    $('#goalNote').textContent = need > 0 ? `${usd(need, 2)} to go · ${(a.progress*100).toFixed(1)}% of the dollar gap closed (bar is log scale: each doubling is the same width)` : 'Target reached 🎉';
    drawChart();
  }

  // win rate gauge
  show('#winCard', hasAcct || s.trades > 0);
  drawGauge(s.win_rate, D.winrate_target, s);

  // stats
  const st = []; let feeTitle = '';
  if (hasAcct) {
    st.push(['Cash', usd(a.cash, 2), isNum(a.open_value) ? usd(a.open_value,2) + ' in positions' : 'nothing open']);
    if (a.fee_breakdown && Object.keys(a.fee_breakdown).length) feeTitle = Object.entries(a.fee_breakdown).map(([k,v]) => k + ' ' + usd(v,2)).join(' · ');
    st.push(['Realized P&L', `<span class="${cls(a.realized_pnl)}">${susd(a.realized_pnl)}</span>`, isNum(a.unrealized_pnl) ? 'open: ' + susd(a.unrealized_pnl) : '']);
    st.push(['Fees + slippage', usd(a.fees_paid, 2), isNum(a.fees_paid) && D.start_bankroll ? (a.fees_paid / D.start_bankroll * 100).toFixed(1) + '% of starting bankroll' : '']);
  }
  st.push(['Trades', s.trades ?? 0, `${s.wins||0}W · ${s.losses||0}L · ${s.open_positions||0} open`]);
  if (s.best && s.trades === 1) st.push(['Last trade', `<span class="${cls(s.best.pnl_pct)}">${pct(s.best.pnl_pct)}</span>`, `${symOf(s.best)} ${susd(s.best.pnl_usd)}`]);
  if (s.best && s.trades > 1) st.push(['Best trade', `<span class="${cls(s.best.pnl_pct)}">${pct(s.best.pnl_pct)}</span>`, `${symOf(s.best)} ${susd(s.best.pnl_usd)}`]);
  if (s.worst && s.trades > 1) st.push(['Worst trade', `<span class="${cls(s.worst.pnl_pct)}">${pct(s.worst.pnl_pct)}</span>`, `${symOf(s.worst)} ${susd(s.worst.pnl_usd)}`]);
  if (s.trades <= 1) { st.push(['Coins evaluated', (s.tokens_evaluated||0).toLocaleString(), (s.decisions||0).toLocaleString() + ' decisions logged']); st.push(['Risky coins blocked', (s.rugs_caught||0).toLocaleString(), 'failed a safety check']); }
  show('#statsCard', hasAny);
  $('#stats').innerHTML = st.map(([l,v,sub]) => `<div class="stat"${l.startsWith('Fees') && feeTitle ? ` title="${esc(feeTitle)}"` : ''}><div class="label">${l}</div><div class="v">${v}</div><div class="s">${sub||'&nbsp;'}</div></div>`).join('');
  show('#feeLine', !!feeTitle); $('#feeLine').textContent = feeTitle ? 'Costs so far: ' + feeTitle : '';

  // positions
  const ps = D.positions || [];
  show('#positions', ps.length > 0);
  $('#posCount').textContent = ps.length;
  $('#posList').innerHTML = ps.map(p => {
    const lo = Math.min(...[p.stop, p.entry_price, p.current_price].filter(isNum)) * 0.95;
    const hi = Math.max(...[p.take_profit, p.entry_price, p.current_price, p.high].filter(isNum)) * 1.05;
    const pos = v => isNum(v) && hi > lo ? ((v - lo) / (hi - lo) * 100).toFixed(1) + '%' : null;
    const marks = [['stop', p.stop], ['entry', p.entry_price], ['tp', p.take_profit], ['cur', p.current_price]]
      .filter(([,v]) => pos(v)).map(([c,v]) => `<i class="${c}" style="left:${pos(v)}" title="${c}"></i>`).join('');
    return `<div class="pos"><div class="pos-h"><div>${tokLink(p, `<div class="sym">${symOf(p)}</div>`)}<div class="addr">${esc(short(p.address))} · #${esc(p.trade_id)} · opened ${ago(p.opened)}${p.rules_version === 1 ? ' · v1 rules' : ''}</div></div>
      <div class="pnl ${cls(p.pnl_pct)}">${pct(p.pnl_pct)}<div class="small">${susd(p.pnl_usd)}</div></div></div>
      ${marks ? `<div class="range">${marks}</div>` : ''}
      <div class="kv"><div><span>Entry</span><b>${price(p.entry_price)}</b></div><div><span>Now</span><b>${price(p.current_price)}</b></div><div><span>${esc(p.stop_label || 'Stop')}</span><b class="down">${price(p.stop)}</b></div>
      <div><span>Size</span><b>${usd(p.size_usd,2)}</b></div><div><span>Value</span><b>${usd(p.value_usd,2)}</b></div><div><span>${esc(p.target_label || 'Target')}</span><b class="up">${price(p.take_profit)}</b></div></div>
      <div class="muted small" style="margin-top:8px">Price ${pct(p.price_change_pct)} since entry · P&amp;L after fees &amp; est. exit costs${isNum(p.liquidity) ? ' · liq ' + usd(p.liquidity) : ''}</div></div>`;
  }).join('');

  // thoughts feed
  const decs = D.decisions || [];
  show('#thoughts', decs.length > 0);
  $('#decCount').textContent = (s.decisions || decs.length).toLocaleString();
  renderFeed();

  // watchlist
  const wl = D.watchlist || [];
  show('#watchlist', wl.length > 0);
  $('#wlCount').textContent = wl.length;
  $('#wl').innerHTML = wl.slice(0, 40).map(w => `<div class="wli"><div class="row"><div>${tokLink(w, `<span class="sym">${symOf(w)}</span>`)} <span class="addr">${esc(short(w.address))}</span></div>
    <span>${isNum(w.score) ? `<span class="score" title="Buy score (needs ${(D.bot && D.bot.min_score) ?? 0.4})">score ${w.score.toFixed(2)}</span> ` : ''}${w.total ? `<span class="score pass" title="checks passed">${w.passed}/${w.total}</span>` : ''}</span></div>
    <div class="mini">${isNum(w.mcap) ? `<span>MC <b>${usd(w.mcap)}</b></span>` : ''}${isNum(w.liquidity) ? `<span>Liq <b>${usd(w.liquidity)}</b></span>` : ''}${isNum(w.holders) ? `<span>Holders <b>${w.holders.toLocaleString()}</b></span>` : ''}${isNum(w.volume) ? `<span>Vol <b>${usd(w.volume)}</b></span>` : ''}${isNum(w.chg_5m) ? `<span>5m <b class="${cls(w.chg_5m)}">${pct(w.chg_5m)}</b></span>` : ''}${isNum(w.change) ? `<span>1h <b class="${cls(w.change)}">${pct(w.change)}</b></span>` : ''}${isNum(w.top10) ? `<span>Top10 <b>${(w.top10*100).toFixed(0)}%</b></span>` : ''}${isNum(w.age) ? `<span>Age <b>${Math.round(w.age)}m</b></span>` : ''}</div>
    ${w.failed && w.failed.length ? `<div class="fchips">${w.failed.slice(0,4).map(f => `<span class="fchip ${f.startsWith('(') ? '' : 'fail'}">${esc(pretty(f).replace(/[()]/g,''))}</span>`).join('')}</div>` : ''}
    ${w.note ? `<div class="muted small" style="margin-top:4px">${esc(w.note)}</div>` : ''}</div>`).join('');

  // rugs
  const rg = D.rugs || {items: [], reasons: []};
  show('#rugs', rg.items.length > 0);
  $('#rugCount').textContent = (s.rugs_caught || rg.items.length).toLocaleString();
  $('#rugReasons').innerHTML = bars(rg.reasons);
  $('#rugNote').innerHTML = `Coins skipped because they failed at least one safety check (honeypot, mint/freeze not renounced, rug ratio, bundlers, snipers, insiders, dev holdings, top-10 concentration…).` +
    (rg.blocked_labeled ? ` <b>${rg.blocked_confirmed_dead} of ${rg.blocked_labeled}</b> blocked coins with a recorded outcome later crashed 80%+.` : ' Outcome checks (did they actually crash?) start once coins are an hour old.');
  $('#rugList').innerHTML = rg.items.slice(0, 60).map(r => `<div class="rug"><div>${tokLink(r, `<b>${symOf(r)}</b>`)} <span class="addr">${ago(r.ts)}${isNum(r.mcap) ? ' · MC ' + usd(r.mcap) : ''}</span></div><div class="why" title="${esc((r.flags||[]).join(', '))}">${esc((r.flags||[]).map(pretty).join(', '))}</div></div>`).join('');

  // filter fails
  show('#filtersCard', (s.filter_fails||[]).length > 0);
  $('#filterFails').innerHTML = bars(s.filter_fails || []);

  // trades
  const tr = D.trades || [];
  show('#trades', tr.length > 0);
  $('#trCount').textContent = tr.length;
  $('#trTable').innerHTML = `<thead><tr><th>Coin</th><th>Closed (CT)</th><th class="r">Entry price</th><th class="r">Held</th><th class="r">Bought for</th><th class="r">Sold for</th><th class="r">P&amp;L</th><th class="r">P&amp;L %</th><th class="r">Fees</th><th>Exit reason</th></tr></thead><tbody>` +
    tr.slice(0, trLimit).map(t => `<tr><td>${tokLink(t, `<b>${symOf(t)}</b>`)}</td><td class="muted">${tfmt(t.closed)}</td><td class="r">${price(t.entry_price)}</td><td class="r muted">${isNum(t.hold_min) ? (t.hold_min >= 60 ? (t.hold_min/60).toFixed(1) + 'h' : Math.round(t.hold_min) + 'm') : '–'}</td><td class="r">${usd(t.size_usd,2)}</td><td class="r">${usd(t.proceeds_usd,2)}</td><td class="r ${cls(t.pnl_usd)}">${susd(t.pnl_usd)}</td><td class="r ${cls(t.pnl_pct)}">${pct(t.pnl_pct)}</td><td class="r muted">${usd(t.fees,2)}</td><td class="muted wide">${esc(exitPlain(t.reason))}</td></tr>`).join('') + '</tbody>';
  show('#trMore', tr.length > 12); $('#trMore').textContent = trLimit > 12 ? 'Show fewer' : `Show all ${tr.length}`;

  // dataset
  const ds = D.dataset;
  show('#data', !!ds);
  if (ds) {
    const dsst = [['Tokens tracked', (ds.tokens||0).toLocaleString(), isNum(ds.tokens_per_hour) && ds.hours >= 1 ? Math.round(ds.tokens_per_hour) + ' new / hour' : 'collecting for ' + (isNum(ds.hours) ? Math.max(1, Math.round(ds.hours*60)) + ' min' : 'a few min')],
      ['Snapshots', (ds.snapshots||0).toLocaleString(), (ds.cycles||0) + ' collector cycles'],
      ['Outcomes recorded', (ds.labeled_1h||0).toLocaleString(), `1h labels · ${(ds.labeled_24h||0).toLocaleString()} at 24h`],
      ['Crashed after', (ds.rugs_observed||0).toLocaleString(), 'fell 80%+ (1h) or 90%+ (24h)'],
      ['2x runners', (ds.runners_6h||0).toLocaleString(), 'doubled within 6h'],
      ['Database', bytes(ds.bytes), (ds.with_socials||0).toLocaleString() + ' coins with socials']];
    $('#dsStats').innerHTML = dsst.map(([l,v,sub]) => `<div class="stat"><div class="label">${l}</div><div class="v">${v}</div><div class="s">${esc(sub)||'&nbsp;'}</div></div>`).join('');
    const pend = (ds.outcomes||0) - (ds.labeled_1h||0);
    $('#dsNote').textContent = `Every coin the bot sees is saved with its holders, liquidity, safety flags and socials, then re-checked after 15 min, 1h, 6h and 24h to record what really happened. That labelled data is what the model trains on.` + (pend > 0 ? ` ${pend.toLocaleString()} coins waiting for their outcome check.` : '');
    const src = Object.entries(ds.sources || {});
    $('#dsSources').innerHTML = src.length ? '<div class="label" style="margin:14px 0 8px">Where coins were found</div>' + bars(src).replaceAll('#c43c58', '#3d6fb0') : '';
    $('#dsSources').querySelectorAll('.t i').forEach(i => i.style.background = 'linear-gradient(90deg,#6b5bd6,var(--violet))');
    const tr = ds.top_runners || [];
    $('#dsFiles').innerHTML = tr.length ? '<div class="label" style="margin:14px 0 8px">Biggest runners seen</div>' + tr.map(r => `<div class="file"><span>${tokLink(r, esc(r.symbol || short(r.address)))}</span><span class="up">peak ${pct((r.max_ret_6h||0)*100, 0)} in 6h</span></div>`).join('') : '';
  }
  // model
  show('#modelCard', !!D.model);
  if (D.model) $('#model').innerHTML = `<div class="muted small" style="margin-bottom:8px">${esc(D.model.file)} · ${ago(D.model.updated)}</div>` + modelHtml(D.model.data || {});

  const b = D.bot || {};
  $('#srcNote').textContent = b.cycle ? `Bot cycle #${b.cycle} · runs every ${b.interval_min < 1 ? Math.round(b.interval_min * 60) + ' s' : b.interval_min + ' min'} · last run ${tfmt(b.last_cycle)}${b.started ? ' · started ' + tfmt(b.started) : ''}${b.entries_until ? ' · practice run ends ' + tfmt(b.entries_until) : ''}` : 'Waiting for the bot\u2019s first cycle.';
  const bs = $('#botStrip');
  show(bs, !!b.cycle);
  if (b.cycle) {
    const note = b.note && b.note !== 'ok' ? `<span class="warnchip" title="${esc(b.note)}">${esc(b.note.split(':')[0].replace(/_/g,' '))}</span>` : '<span class="okchip">healthy</span>';
    bs.innerHTML = `<span>Cycle <b>#${b.cycle}</b></span><span>Last run <b>${ago(b.last_cycle)}</b></span><span>Next in <b>${nextRun(b)}</b></span><span>Saw <b>${b.tokens_seen_last ?? '–'}</b> coins</span>${isNum(b.sol_usd) ? `<span>SOL <b>${usd(b.sol_usd,2)}</b></span>` : ''}<span>Rules: <b>${isNum(b.position_usd_min) && isNum(b.position_usd_max) ? usd(b.position_usd_min,0) + '–' + usd(b.position_usd_max,0) : usd(b.position_usd,0)}</b>/trade · stop <b>${Math.round(b.stop_loss*100)}%</b> · TP1 <b>+${Math.round(b.tp1*100)}%</b></span>${note}`;
  }
}

function nextRun(b) { if (!b.last_cycle) return '–'; const s = b.last_cycle + b.interval_min*60 - Date.now()/1000; return s <= 0 ? 'any moment' : s < 60 ? Math.ceil(s) + 's' : Math.ceil(s/60) + 'm'; }
function bytes(b) { if (!isNum(b)) return '–'; const u = ['B','KB','MB','GB']; let i = 0; while (b >= 1024 && i < 3) { b /= 1024; i++; } return b.toFixed(i ? 1 : 0) + ' ' + u[i]; }
function bars(list) {
  if (!list || !list.length) return '';
  const max = Math.max(...list.map(x => x[1]));
  return list.map(([n, c]) => `<div class="brow"><span class="n" title="${esc(n)}">${esc(pretty(n))}</span><span class="t"><i style="width:${(c/max*100).toFixed(1)}%"></i></span><span class="c">${c.toLocaleString()}</span></div>`).join('');
}
function modelHtml(m) {
  const rows = [];
  const walk = (o, p) => { for (const [k, v] of Object.entries(o)) {
    if (rows.length > 40) return;
    if (v && typeof v === 'object' && !Array.isArray(v)) walk(v, p + k + ' › ');
    else if (Array.isArray(v)) { if (v.length && v.length <= 6 && v.every(x => typeof x !== 'object')) rows.push([p + k, v.join(', ')]); }
    else rows.push([p + k, typeof v === 'number' ? (Math.abs(v) <= 1 && /acc|prec|recall|auc|rate|f1/i.test(k) ? (v*100).toFixed(1) + '%' : fmtVal(v)) : fmtVal(v)]);
  } };
  walk(m, '');
  return `<table class="mtbl">${rows.map(([k,v]) => `<tr><td class="muted">${esc(pretty(k))}</td><td>${esc(v)}</td></tr>`).join('')}</table>`;
}

function renderFeed() {
  if (!D) return;
  const decs = (D.decisions || []).filter(d => decFilter === 'all' ? true : decFilter === 'rug' ? d.is_rug : d.verdict === decFilter);
  $('#feed').innerHTML = decs.length ? decs.slice(0, decLimit).map((d, i) => {
    const v = d.is_rug ? 'rug' : d.verdict;
    const allF = (d.filters || []).filter(f => f.pass === false && f.status !== 'unknown' && f.group !== 'SHADOW' && f.group !== 'ECHO');
    const fails = allF.slice(0, 5);
    return `<div class="dec" data-i="${(D.decisions||[]).indexOf(d)}"><span class="badge b-${esc(v)}">${esc(v)}</span><div>
      <div class="meta"><span><b>${symOf(d)}</b> ${isNum(d.mcap) ? '· MC ' + usd(d.mcap) : ''}${d.total ? ` · ${d.passed}/${d.total} checks` : ''}${isNum(d.score) ? ` · score ${d.score.toFixed(2)}` : ''}</span><span>${ago(d.ts)}</span></div>
      ${d.reason ? `<div class="why">${esc(d.reason)}</div>` : ''}
      ${fails.length ? `<div class="fchips">${fails.map(f => `<span class="fchip fail">✕ ${esc(pretty(f.name))}</span>`).concat(allF.length > 5 ? [`<span class="fchip">+${allF.length - 5}</span>`] : []).join('')}</div>` : ''}</div></div>`;
  }).join('') : '<div class="muted small">Nothing in this filter yet.</div>';
  show('#feedMore', decs.length > decLimit);
}

function openDecision(d) {
  const f = d.filters || [];
  $('#sheetCard').innerHTML = `<button class="close" onclick="closeSheet()">Close</button><h3>${symOf(d)} <span class="badge b-${d.is_rug ? 'rug' : esc(d.verdict)}">${d.is_rug ? 'rug' : esc(d.verdict)}</span></h3>
    <div class="addr">${esc(d.address || '')}</div><div class="muted small">${tfmt(d.ts)}</div>
    ${d.reason ? `<p>${esc(d.reason)}</p>` : ''}
    <div class="mini">${isNum(d.price) ? `<span>Price <b>${price(d.price)}</b></span>` : ''}${isNum(d.mcap) ? `<span>MC <b>${usd(d.mcap)}</b></span>` : ''}${isNum(d.liquidity) ? `<span>Liq <b>${usd(d.liquidity)}</b></span>` : ''}${isNum(d.holders) ? `<span>Holders <b>${d.holders.toLocaleString()}</b></span>` : ''}${isNum(d.score) ? `<span>Score <b>${d.score.toFixed(2)}</b>${isNum(d.score_min) ? ' / ' + d.score_min : ''}</span>` : ''}${d.source ? `<span>Found via <b>${esc(pretty(d.source))}</b></span>` : ''}</div>
    ${f.length ? `<table class="ftbl"><tr><td class="muted small">Check</td><td>value</td><td>rule</td><td></td></tr>${f.map(x => `<tr><td>${x.group ? `<span class="muted">${esc(x.group)}</span> ` : ''}${esc(pretty(x.name))}</td><td>${esc(fmtVal(x.value))}</td><td>${esc(fmtVal(x.rule ?? x.threshold))}</td><td>${x.status === 'unknown' ? '<span class="warn">unknown</span>' : x.status === 'deferred' ? '<span class="muted">deferred</span>' : x.pass === true ? '<span class="up">pass</span>' : x.pass === false ? '<span class="down">fail</span>' : ''}</td></tr>`).join('')}</table>` : ''}
    ${d.address ? `<p><a class="tok up" href="https://gmgn.ai/sol/token/${encodeURIComponent(d.address)}" target="_blank" rel="noopener">View on GMGN ↗</a></p>` : ''}`;
  show('#sheet', true);
}
window.closeSheet = () => show('#sheet', false);

// ---------- charts (hand-rolled SVG, no dependencies)
function drawChart() {
  let pts = (D.equity_curve || []).slice();
  if (chartRange) { const cut = Date.now()/1000 - chartRange*3600; pts = pts.filter(p => p[0] >= cut); }
  show('#chartWrap', (D.equity_curve || []).length >= 2);
  const el = $('#chart');
  if (pts.length < 2) { el.innerHTML = '<div class="muted small" style="padding:80px 0;text-align:center">Not enough points in this range yet.</div>'; return; }
  const W = el.clientWidth || 600, H = el.clientHeight || 200, padL = 44, padR = 8, padT = 10, padB = 22;
  const xs = pts.map(p => p[0]), ys = pts.map(p => p[1]);
  const x0 = Math.min(...xs), x1 = Math.max(...xs);
  let y0 = Math.min(...ys, D.start_bankroll), y1 = Math.max(...ys, D.start_bankroll);
  const pad = (y1 - y0) * 0.12 || 1; y0 -= pad; y1 += pad;
  const X = x => padL + (x - x0) / (x1 - x0 || 1) * (W - padL - padR), Y = y => padT + (1 - (y - y0) / (y1 - y0)) * (H - padT - padB);
  const line = pts.map((p, i) => (i ? 'L' : 'M') + X(p[0]).toFixed(1) + ',' + Y(p[1]).toFixed(1)).join('');
  const up = ys[ys.length-1] >= D.start_bankroll; const col = up ? '#22d39a' : '#ff5c7a';
  const grid = [0, .25, .5, .75, 1].map(f => { const v = y0 + (y1 - y0) * f; return `<line x1="${padL}" x2="${W-padR}" y1="${Y(v)}" y2="${Y(v)}" stroke="#1f2a3d"/><text x="${padL-6}" y="${Y(v)+4}" fill="#5d6a80" font-size="10.5" text-anchor="end">$${v.toFixed(v < 100 ? 2 : 0)}</text>`; }).join('');
  const xt = [0, .5, 1].map(f => { const t = x0 + (x1 - x0) * f; return `<text x="${X(t)}" y="${H-5}" fill="#5d6a80" font-size="10.5" text-anchor="${f===0?'start':f===1?'end':'middle'}">${new Date(t*1000).toLocaleString('en-US', (x1 - x0) < 36*3600 ? {timeZone: TZ, hour:'numeric', minute:'2-digit'} : {timeZone: TZ, month:'short', day:'numeric', hour:'numeric'})}</text>`; }).join('');
  el.innerHTML = `<svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none"><defs><linearGradient id="g" x1="0" x2="0" y1="0" y2="1"><stop offset="0" stop-color="${col}" stop-opacity=".28"/><stop offset="1" stop-color="${col}" stop-opacity="0"/></linearGradient></defs>
    ${grid}${xt}<line x1="${padL}" x2="${W-padR}" y1="${Y(D.start_bankroll)}" y2="${Y(D.start_bankroll)}" stroke="#ffb547" stroke-dasharray="4 4" stroke-opacity=".6"/>
    <path d="${line}L${X(x1)},${H-padB}L${X(x0)},${H-padB}Z" fill="url(#g)"/><path d="${line}" fill="none" stroke="${col}" stroke-width="2" stroke-linejoin="round"/>
    <circle id="hov" r="4" fill="${col}" stroke="#0b0f17" stroke-width="2" style="display:none"/></svg><div class="tip hidden" id="tip"></div>`;
  const svg = el.querySelector('svg'), hov = el.querySelector('#hov'), tip = el.querySelector('#tip');
  const move = ev => {
    const r = svg.getBoundingClientRect(); const cx = ((ev.touches ? ev.touches[0].clientX : ev.clientX) - r.left) / r.width * W;
    let best = 0; for (let i = 1; i < pts.length; i++) if (Math.abs(X(pts[i][0]) - cx) < Math.abs(X(pts[best][0]) - cx)) best = i;
    const p = pts[best]; hov.setAttribute('cx', X(p[0])); hov.setAttribute('cy', Y(p[1])); hov.style.display = '';
    tip.classList.remove('hidden'); tip.style.left = (X(p[0]) / W * 100) + '%'; tip.style.top = (Y(p[1]) / H * 100) + '%';
    tip.innerHTML = `<b>${usd(p[1], 2)}</b> <span class="muted">${tfmt(p[0])}</span>`;
  };
  svg.addEventListener('pointermove', move); svg.addEventListener('touchmove', move, {passive: true});
  svg.addEventListener('pointerleave', () => { hov.style.display = 'none'; tip.classList.add('hidden'); });
}
function drawGauge(wr, target, s) {
  const el = $('#gauge');
  const R = 80, cx = 100, cy = 95, arc = f => { const a = Math.PI * (1 - f); return [cx + R * Math.cos(a), cy - R * Math.sin(a)]; };
  const path = (f0, f1) => { const [x0, y0] = arc(f0), [x1, y1] = arc(f1); return `M${x0},${y0} A${R},${R} 0 ${f1 - f0 > .5 ? 1 : 0} 1 ${x1},${y1}`; };
  const has = isNum(wr);
  const col = !has ? '#5d6a80' : wr >= target ? '#22d39a' : wr >= .5 ? '#ffb547' : '#ff5c7a';
  const [tx, ty] = arc(target), [tx2, ty2] = [cx + (R + 12) * Math.cos(Math.PI * (1 - target)), cy - (R + 12) * Math.sin(Math.PI * (1 - target))];
  el.innerHTML = `<svg viewBox="0 0 200 118"><path d="${path(0, 1)}" stroke="#1f2a3d" stroke-width="14" fill="none" stroke-linecap="round"/>
    ${has && wr > 0 ? `<path d="${path(0, Math.max(.005, Math.min(1, wr)))}" stroke="${col}" stroke-width="14" fill="none" stroke-linecap="round"/>` : ''}
    <line x1="${tx}" y1="${ty}" x2="${tx2}" y2="${ty2}" stroke="#e8edf5" stroke-width="2"/><text x="${tx2 + 4}" y="${ty2 - 2}" fill="#8a97ad" font-size="9">80%</text>
    <text x="${cx}" y="${cy - 8}" text-anchor="middle" fill="${has ? '#e8edf5' : '#5d6a80'}" font-size="30" font-weight="750">${has ? Math.round(wr * 100) + '%' : '–'}</text>
    <text x="${cx}" y="${cy + 12}" text-anchor="middle" fill="#8a97ad" font-size="10">${s.trades ? `${s.wins} of ${s.trades} trades won` : 'no closed trades yet'}</text></svg>`;
  const bits = [];
  if (isNum(s.avg_win_pct)) bits.push('avg win ' + pct(s.avg_win_pct));
  if (isNum(s.avg_loss_pct)) bits.push('avg loss ' + pct(s.avg_loss_pct));
  $('#winNote').textContent = bits.length ? bits.join(' · ') : 'Win rate appears after the first closed trade.';
  const rows = [];
  if (s.trades) {
    const need = Math.max(0, Math.ceil((target * s.trades - s.wins) / (1 - target) - 1e-9));
    rows.push(['Wins / losses', `<span class="up">${s.wins}</span> / <span class="down">${s.losses}</span>`]);
    rows.push(['To reach 80%', need ? `${need} straight win${need > 1 ? 's' : ''}` : '<span class="up">on target</span>']);
  }
  const vc = s.verdict_counts || {};
  rows.push(['Coins evaluated', (s.tokens_evaluated || 0).toLocaleString()]);
  rows.push(['Buys / sells', `${vc.buy || 0} / ${vc.sell || 0}`]);
  if (D.bot && D.bot.entries_until) rows.push(['Practice run ends', tfmt(D.bot.entries_until)]);
  $('#winRows').innerHTML = rows.map(([k, v]) => `<div class="wrow"><span>${k}</span><b>${v}</b></div>`).join('');
}

// ---------- events
$('#decFilter').addEventListener('click', e => { const b = e.target.closest('button'); if (!b) return; decFilter = b.dataset.f; decLimit = 60; document.querySelectorAll('#decFilter button').forEach(x => x.classList.toggle('on', x === b)); renderFeed(); });
$('#feedMore').addEventListener('click', () => { decLimit += 60; renderFeed(); });
$('#trMore').addEventListener('click', () => { trLimit = trLimit > 12 ? 12 : 1000; render(); $('#trMore').textContent = trLimit > 12 ? 'Show fewer' : 'Show all'; });
$('#feed').addEventListener('click', e => { const r = e.target.closest('.dec'); if (r && !e.target.closest('a')) openDecision(D.decisions[+r.dataset.i]); });
$('#sheet').addEventListener('click', e => { if (e.target.id === 'sheet') closeSheet(); });
$('#range').addEventListener('click', e => { const b = e.target.closest('button'); if (!b) return; chartRange = +b.dataset.r; document.querySelectorAll('#range button').forEach(x => x.classList.toggle('on', x === b)); drawChart(); });
document.addEventListener('keydown', e => { if (e.key === 'Escape') closeSheet(); });
let rz; window.addEventListener('resize', () => { clearTimeout(rz); rz = setTimeout(() => D && drawChart(), 150); });
window.mclB1 = () => D;
document.addEventListener('visibilitychange', () => { if (!document.hidden) poll(); });
setInterval(liveBadge, 1000);
setInterval(() => { if (!document.hidden) poll(); }, POLL_MS);
poll();
if ('serviceWorker' in navigator) window.addEventListener('load', () => navigator.serviceWorker.register('sw.js').catch(() => {}));
