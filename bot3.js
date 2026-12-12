'use strict';
// Bot 3 (Predictor) dashboard. Reads botstate/bot3/*.json (10-min snapshot) and a live MQTT overlay.
(function () {
  const FILES = ['status', 'metrics', 'recent', 'patterns', 'signals'];
  const BASES = ['botstate/bot3/', 'bot/bot3/', 'bot3/'];
  const TOPIC = 'mcl-efbf3b7d9825/v1/bot3';
  const BROKERS = ['wss://broker.hivemq.com:8884/mqtt', 'wss://broker.emqx.io:8084/mqtt'];
  let P = { status: null, metrics: null, recent: null, patterns: null, signals: null };
  let live = null, liveAt = 0, etags = {}, base = null, lastPoll = 0;

  const $ = s => document.querySelector(s);
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const isNum = v => typeof v === 'number' && isFinite(v);
  const pct = (v, d=1) => !isNum(v) ? '–' : ((v <= 1 && v >= -1 ? v * 100 : v).toFixed(d) + '%');
  const pp = (v, d=1) => !isNum(v) ? '–' : (v * 100).toFixed(d) + '%';
  const num = (v, d=3) => !isNum(v) ? '–' : v.toFixed(d);
  const ago = ts => {
    if (!ts) return '';
    const s = Math.max(0, Date.now() / 1000 - ts);
    if (s < 60) return Math.floor(s) + 's ago';
    if (s < 3600) return Math.floor(s / 60) + 'm ago';
    if (s < 86400) return Math.floor(s / 3600) + 'h ago';
    return Math.floor(s / 86400) + 'd ago';
  };
  const show = (sel, on) => { const el = typeof sel === 'string' ? $(sel) : sel; el && el.classList.toggle('hidden', !on); };
  const stat = (l, v, s) => `<div class="stat"><div class="label">${l}</div><div class="v">${v}</div><div class="s">${s || '&nbsp;'}</div></div>`;
  const cls = (ok) => ok === true ? 'up' : ok === false ? 'down' : 'flat';
  const yn = (ok) => ok === true ? 'beats baseline' : ok === false ? 'does not beat baseline' : 'not enough data';
  const short = a => a ? (a.length > 12 ? a.slice(0, 4) + '…' + a.slice(-4) : a) : '';
  const tok = (t, inner) => t && t.address ? `<a class="tok" href="https://gmgn.ai/sol/token/${encodeURIComponent(t.address)}" target="_blank" rel="noopener">${inner}</a>` : inner;
  const sym = t => esc(t.symbol || short(t.address) || '?');
  const freshLive = () => live && Date.now() - liveAt < 25000;

  async function fetchOne(name) {
    const paths = (base ? [base] : BASES).map(b => b + name + '.json');
    for (const url of paths) {
      try {
        const r = await fetch(url, { cache: 'no-cache', headers: etags[url] ? { 'If-None-Match': etags[url] } : {} });
        if (r.status === 304) { lastPoll = Date.now(); return P[name]; }
        if (r.status === 404) continue;
        if (!r.ok) continue;
        etags[url] = r.headers.get('ETag');
        const j = await r.json();
        base = url.slice(0, url.lastIndexOf('/') + 1);
        lastPoll = Date.now();
        return j;
      } catch (e) { /* try next */ }
    }
    return P[name];
  }
  window.mclB3 = () => ({ P, live, fresh: freshLive() });
  async function poll() {
    if (document.body.dataset.bot && document.body.dataset.bot !== 'bot3' && lastPoll && Date.now() - lastPoll < 60000) return;
    const entries = await Promise.all(FILES.map(async n => [n, await fetchOne(n)]));
    for (const [n, v] of entries) if (v) P[n] = v;
    renderBot3();
  }

  function horizonCard(h, d, kind) {
    if (!d || !d.n) return `<div class="predh"><h3>${esc(h)}</h3><div class="muted small">No ${kind} scores yet.</div></div>`;
    const th = (kind === 'historical' && d) ? null : null;
    const brierOk = d.beats_baseline_brier;
    const accOk = d.beats_majority_acc;
    const tc = d.top_confidence || {};
    return `<div class="predh">
      <h3>${esc(h)} <span class="count">${(d.n || 0).toLocaleString()} ${kind}</span></h3>
      <div class="statgrid small3">
        ${stat('Brier (up/down)', num(d.brier_up, 3), `baseline ${num(d.baseline_brier_up, 3)} · <span class="${cls(brierOk)}">${yn(brierOk)}</span>`)}
        ${stat('Direction accuracy', pp(d.direction_acc), `majority baseline ${pp(d.majority_baseline_acc)} (${esc(d.majority_class || 'down')})`)}
        ${stat('When it says up', d.up_precision == null ? '–' : pp(d.up_precision), `base rate of ups is ${pp(d.base_rate_up)} · recall ${d.up_recall == null ? '–' : pp(d.up_recall)}`)}
      </div>
      <div class="muted small" style="margin-top:8px">High-confidence calls (certainty ≥ ${pp(tc.threshold || 0.6, 0)}): ${tc.n || 0} total
        · down ${tc.n_down_calls || 0} at ${tc.down_call_precision == null ? '–' : pp(tc.down_call_precision)} correct
        · up ${tc.n_up_calls || 0} at ${tc.up_call_precision == null ? '–' : pp(tc.up_call_precision)} correct.
        Hit-+25 Brier ${num((d.hit25 || {}).brier, 3)} vs ${num((d.hit25 || {}).baseline_brier, 3)} (base rate ${pp((d.hit25 || {}).base_rate)}).
        Rug Brier ${num((d.rug || {}).brier, 3)} vs ${num((d.rug || {}).baseline_brier, 3)}.
      </div>
    </div>`;
  }

  function calibChart(cal) {
    if (!cal || !cal.length) return '<div class="muted small">Not enough scores for a calibration curve yet.</div>';
    const w = 320, h = 160, p = 22;
    const x = v => p + (w - 2 * p) * v;
    const y = v => (h - p) - (h - 2 * p) * v;
    const pts = cal.filter(b => b.n && isNum(b.p_hat) && isNum(b.p_obs));
    const dots = pts.map(b => `<circle cx="${x(b.p_hat)}" cy="${y(b.p_obs)}" r="${Math.min(7, 2 + Math.log10((b.n || 1) + 1))}" fill="var(--violet)" opacity=".9"><title>${esc((b.lo*100).toFixed(0)+'–'+(b.hi*100).toFixed(0)+'% pred, obs '+((b.p_obs*100).toFixed(1))+'%, n='+b.n)}</title></circle>`).join('');
    return `<svg class="calib" viewBox="0 0 ${w} ${h}" width="100%" height="160" aria-label="Calibration curve">
      <line x1="${x(0)}" y1="${y(0)}" x2="${x(1)}" y2="${y(1)}" stroke="rgba(255,255,255,.25)" stroke-dasharray="3 3"/>
      <line x1="${p}" y1="${h-p}" x2="${w-p}" y2="${h-p}" stroke="rgba(255,255,255,.2)"/>
      <line x1="${p}" y1="${p}" x2="${p}" y2="${h-p}" stroke="rgba(255,255,255,.2)"/>
      <text x="${p}" y="${h-6}" fill="currentColor" font-size="10">0</text>
      <text x="${w-p-8}" y="${h-6}" fill="currentColor" font-size="10">1</text>
      <text x="4" y="${p+4}" fill="currentColor" font-size="10">1</text>
      ${dots}
    </svg><div class="muted small">Horizontal = predicted P(up), vertical = how often it actually went up. Dots on the dashed line are well calibrated. Bigger dots = more predictions in that bucket.</div>`;
  }

  function accChart(series) {
    if (!series || series.length < 2) return '';
    const w = 340, h = 140, p = 22;
    const t0 = series[0].t, t1 = series[series.length - 1].t || t0 + 1;
    const x = t => p + (w - 2 * p) * ((t - t0) / (t1 - t0 || 1));
    const y = v => (h - p) - (h - 2 * p) * Math.max(0, Math.min(1, v));
    const path = (key, color) => {
      const pts = series.filter(s => isNum(s[key])).map(s => `${x(s.t)},${y(s[key])}`).join(' ');
      return `<polyline fill="none" stroke="${color}" stroke-width="1.6" points="${pts}"/>`;
    };
    return `<svg class="accchart" viewBox="0 0 ${w} ${h}" width="100%" height="140" aria-label="Accuracy over time">
      ${path('acc', 'var(--violet)')}
      ${path('majority_acc', 'rgba(255,255,255,.35)')}
      ${path('brier', '#ff7b93')}
      ${path('baseline_brier', 'rgba(255,123,147,.4)')}
    </svg>
    <div class="muted small"><span style="color:var(--violet)">■</span> model accuracy
      · <span style="color:rgba(255,255,255,.6)">■</span> majority baseline
      · <span style="color:#ff7b93">■</span> Brier (lower is better)
      · <span style="color:rgba(255,123,147,.7)">■</span> base-rate Brier</div>`;
  }

  function renderBot3() {
    const st = P.status || {};
    const met = P.metrics || {};
    const liveMet = (freshLive() && live && live.by_horizon) ? { ...(met.live || {}), by_horizon: { ...(met.live && met.live.by_horizon || {}), ...Object.fromEntries(Object.entries(live.by_horizon).map(([h, d]) => [h, { ...(met.live && met.live.by_horizon || {})[h], ...d }])) } } : (met.live || {});
    const hist = met.historical || {};
    const note = met.honest_note || st.note || '';

    show('#predOverview', true);
    const hour = freshLive() && isNum(live && live.pred_per_hour) ? live.pred_per_hour : st.predictions_last_hour;
    const open = freshLive() && isNum(live && live.open) ? live.open : st.open_predictions;
    const scored = freshLive() && isNum(live && live.scored) ? live.scored : st.scored_live;
    $('#predHead').innerHTML = [
      stat('Predictions / hour', (hour ?? '–').toLocaleString ? (hour || 0).toLocaleString() : '–', 'all horizons, open + new'),
      stat('Open (waiting on outcome)', (open ?? 0).toLocaleString(), 'logged before the result'),
      stat('Live scores so far', (scored ?? 0).toLocaleString(), scored ? 'horizons that have expired' : 'first 5-minute scores appear shortly after start'),
      stat('Model', esc(st.model_version || '—'), (st.model_horizons || []).length ? ('ships ' + st.model_horizons.join(', ') + ' · 6h uses pattern rates until it beats baseline') : 'base rates until a model promotes'),
    ].join('');
    $('#predNote').textContent = note;
    $('#predAge').textContent = (freshLive() ? 'live' : (st.updated_at ? ago(st.updated_at) : 'waiting'));

    const hs = ['5m', '15m', '1h', '6h'];
    $('#predLive').innerHTML = '<div class="label">Live scores (out-of-sample only)</div>' +
      (scored ? hs.map(h => horizonCard(h, (liveMet.by_horizon || {})[h], 'live')).join('') : '<div class="muted small">Live accuracy starts at zero and grows as each prediction’s horizon passes. Nothing here is scored in-sample.</div>');
    const th = (hist.thinned && hist.thinned.by_horizon) || {};
    $('#predHist').innerHTML = '<div class="label">Historical walk-forward (tick history, out-of-sample)</div>' +
      (hist.by_horizon ? hs.map(h => {
        const d = hist.by_horizon[h];
        const extra = th[h] && th[h].n ? `<div class="muted small">Conservative sample (one window per coin per horizon): n=${th[h].n.toLocaleString()}, Brier ${num(th[h].brier_up,3)} vs ${num(th[h].baseline_brier_up,3)}.</div>` : '';
        return horizonCard(h, d, 'windows') + extra;
      }).join('') + (hist.note ? `<div class="muted small">${esc(hist.note)}</div>` : '')
        : '<div class="muted small">Historical numbers appear after the first walk-forward training pass.</div>');

    $('#predCharts').innerHTML = hs.map(h => {
      const series = (liveMet.series && liveMet.series[h]) || (hist.series && hist.series[h]) || [];
      const cal = ((liveMet.by_horizon || {})[h] || {}).calibration_up || ((hist.by_horizon || {})[h] || {}).calibration_up;
      return `<div class="predh"><h3>${esc(h)} over time + calibration</h3>${accChart(series)}${calibChart(cal)}</div>`;
    }).join('');

    // recent predictions vs outcomes
    const rec = P.recent || {};
    const scoredR = rec.scored || (freshLive() && live && live.recent) || [];
    const openR = rec.open || [];
    const row = r => {
      const right = r.y_up == null ? '' : ( ((r.direction === 'up' || r.p_up >= 0.5) ? 1 : 0) === r.y_up ? '<span class="up">correct</span>' : '<span class="down">wrong</span>' );
      const end = isNum(r.end_ret) ? `<span class="${r.end_ret>=0?'up':'down'}">${(r.end_ret*100).toFixed(1)}%</span>` : 'pending';
      return `<div class="dec"><span class="badge b-${esc(r.direction || 'hold')}">${esc(r.direction || '?')} ${esc(r.horizon || '')}</span><div>
        <div class="meta"><span><b>${tok(r, sym(r))}</b> · P(up) ${pp(r.p_up)} · P(+25 first) ${pp(r.p_hit25)} · P(rug) ${pp(r.p_rug)} · ${esc(r.pattern || '')}</span><span>${ago(r.scored_ts || r.ts)}</span></div>
        <div class="why">max ${(isNum(r.max_ret)? (r.max_ret*100).toFixed(1)+'%' : '–')} · end ${end} · ${right} · conf ${(isNum(r.confidence)? (r.confidence*100).toFixed(0)+'%' : '–')}</div>
      </div></div>`;
    };
    $('#predRecentList').innerHTML = (scoredR.length ? scoredR.slice(0, 40).map(row).join('') : '<div class="muted small">No scored predictions yet. Open calls are below.</div>') +
      (openR.length ? '<div class="label" style="margin-top:14px">Open (logged, waiting)</div>' + openR.slice(0, 20).map(row).join('') : '');

    // patterns
    const pats = Array.isArray(P.patterns) ? P.patterns : [];
    $('#predPatternsList').innerHTML = pats.length ? pats.map(pt => {
      const cell = (bucket, h) => {
        const s = ((pt[bucket] || {})[h]) || {};
        if (!s.n) return `<td class="muted">–</td>`;
        return `<td><b>${pp(s.p_up, 0)}</b> up · ${pp(s.p_hit25, 0)} +25 · ${pp(s.p_rug, 0)} rug <div class="muted small">n=${s.n.toLocaleString()}</div></td>`;
      };
      return `<div class="predh"><h3>${esc(pt.id.replace(/_/g,' '))}</h3><div class="muted small">${esc(pt.plain || '')}</div>
        <div class="table-wrap"><table class="tbl"><thead><tr><th></th><th>5m</th><th>15m</th><th>1h</th><th>6h</th></tr></thead>
        <tbody>
          <tr><td>Historical</td>${['5m','15m','1h','6h'].map(h => cell('historical', h)).join('')}</tr>
          <tr><td>Live</td>${['5m','15m','1h','6h'].map(h => cell('live', h)).join('')}</tr>
        </tbody></table></div></div>`;
    }).join('') : '<div class="muted small">Pattern library will fill in as windows are scored.</div>';

    // signals
    const sig = (P.signals && P.signals.calls) || (freshLive() && live && live.signals) || [];
    $('#predSignalsNote').textContent = (P.signals && P.signals.note) || 'High-confidence calls, written to botstate/bot3/signals.json. Not sent to bot1.';
    $('#predSignalsList').innerHTML = sig.length ? sig.map(row).join('') : '<div class="muted small">No high-confidence open calls right now.</div>';
  }

  function connectMqtt() {
    if (!window.mqtt) { setTimeout(connectMqtt, 600); return; }
    let bi = 0, client = null;
    const go = () => {
      const url = BROKERS[bi % BROKERS.length];
      try { if (client) client.end(true); } catch (e) {}
      client = mqtt.connect(url, { clientId: 'mcl-b3-' + Math.random().toString(16).slice(2, 10), clean: true, connectTimeout: 8000, reconnectPeriod: 4000, keepalive: 30 });
      let ok = false;
      client.on('connect', () => { ok = true; client.subscribe(TOPIC, { qos: 0 }); });
      client.on('message', (_, payload) => {
        try {
          live = JSON.parse(new TextDecoder().decode(payload));
          liveAt = Date.now();
          if (document.body.dataset.bot === 'bot3' && !document.hidden) renderBot3();
        } catch (e) {}
      });
      setTimeout(() => { if (!ok || !freshLive()) { bi++; go(); } }, 15000);
    };
    go();
  }

  document.addEventListener('botchange', e => { if (e.detail && e.detail.bot === 'bot3') { poll(); renderBot3(); } });
  document.addEventListener('visibilitychange', () => { if (!document.hidden && document.body.dataset.bot === 'bot3') poll(); });
  setInterval(() => { if (!document.hidden) poll(); }, 10000);
  poll();
  connectMqtt();
})();
