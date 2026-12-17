'use strict';
// Page chrome: home cards for all three bots, header status chips, section nav highlight, collapsible cards,
// phone-friendly tables and the install button. Reads what the bot modules already loaded; never sends anything.
(function () {
  const $ = s => document.querySelector(s);
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const isNum = v => typeof v === 'number' && isFinite(v);
  const num = v => (v === null || v === undefined || v === '') ? null : Number(v);
  const money = (v, d) => { if (!isNum(v)) return '–'; const a = Math.abs(v); if (d === undefined) d = a >= 1000 ? 0 : 2; return (v < 0 ? '−$' : '$') + a.toLocaleString('en-US', {minimumFractionDigits: d, maximumFractionDigits: d}); };
  const smoney = (v, d) => !isNum(v) ? '–' : (v > 0 ? '+' : v < 0 ? '' : '') + money(v, d);
  const spct = (v, d = 1) => !isNum(v) ? '–' : (v > 0 ? '+' : v < 0 ? '−' : '') + Math.abs(v).toFixed(d) + '%';
  const cls = v => !isNum(v) || v === 0 ? 'flat' : v > 0 ? 'up' : 'down';
  const tsOf = v => typeof v === 'number' ? (v > 1e12 ? v / 1000 : v) : (v ? Date.parse(v) / 1000 || null : null);
  const age = ts => { if (!ts) return 'no data yet'; const s = Math.max(0, Date.now() / 1000 - ts); return s < 60 ? Math.floor(s) + 's ago' : s < 3600 ? Math.floor(s / 60) + ' min ago' : s < 86400 ? Math.floor(s / 3600) + ' h ago' : Math.floor(s / 86400) + ' d ago'; };
  const ct = ts => ts ? new Date(ts * 1000).toLocaleString('en-US', {timeZone: 'America/Chicago', hour: 'numeric', minute: '2-digit'}) + ' CT' : '';
  // live = pushed within 2 min, recent = latest 10-min snapshot, stale = older than 30 min
  // st-live = realtime feed (< 30 s), st-fresh = updated in the last 15 min, st-recent = < 30 min, st-stale = older
  const state = ts => { if (!ts) return 'st-off'; const a = Date.now() / 1000 - ts; return a < 30 ? 'st-live' : a < 900 ? 'st-fresh' : a < 1800 ? 'st-recent' : 'st-stale'; };
  const stTxt = ts => { const s = state(ts); return s === 'st-live' ? 'Live' : s === 'st-off' ? 'Waiting for data' : s === 'st-stale' ? 'Stale · ' + age(ts) : 'Updated ' + age(ts); };

  function bot1() {
    const D = (typeof window.mclB1 === 'function') ? window.mclB1() : null;
    if (!D || !D.account || !isNum(D.account.equity)) return null;
    const a = D.account, s = D.stats || {}, start = D.start_bankroll;
    const pnl = isNum(a.pnl_total) ? a.pnl_total : (isNum(start) ? a.equity - start : null);
    return { equity: a.equity, start, pnl, pnlPct: isNum(pnl) && start ? pnl / start * 100 : null,
      open: (D.positions || []).length, closed: s.trades || 0, win: s.win_rate, ts: tsOf(D.bot_last_write) || tsOf(D.generated_at) };
  }
  function bot2() {
    const g = (typeof window.mclB2 === 'function') ? window.mclB2() : null;
    if (!g || !g.S) return null;
    const A = Object.assign({}, g.S.account || {}, g.fresh && g.live ? g.live.account : {});
    if (!isNum(A.equity)) return null;
    return { equity: A.equity, start: A.start_bankroll || 10000, pnl: A.pnl_usd, pnlPct: A.pnl_pct, open: A.open_positions, closed: A.closed_trades,
      win: A.win_rate, perHour: A.entries_last_hour, ts: g.fresh ? Date.now() / 1000 : tsOf(g.S.generated_at) };
  }
  function bot3() {
    const g = (typeof window.mclB3 === 'function') ? window.mclB3() : null;
    if (!g || !g.P || !g.P.status) return null;
    const st = g.P.status, live = ((g.P.metrics || {}).live || {}), h5 = (live.by_horizon || {})['5m'] || {};
    return { scored: g.fresh && isNum((g.live || {}).scored) ? g.live.scored : st.scored_live, open: st.open_predictions, perHour: st.predictions_last_hour,
      acc: h5.direction_acc, base: h5.majority_baseline_acc, brier: h5.brier_up, bbrier: h5.baseline_brier_up, n5: h5.n,
      ts: g.fresh ? Date.now() / 1000 : tsOf(st.updated_at) };
  }

  function moneyCard(id, name, sub, b, extra) {
    const st = state(b && b.ts);
    if (!b) return `<div class="bc-top"><span class="bc-name">${name}</span><span class="stpill st-off">Loading…</span></div><div class="bc-sub muted">${sub}</div>`;
    return `<div class="bc-top"><span class="bc-name">${name}</span><span class="stpill ${st}"><i></i>${stTxt(b.ts)}</span></div>
      <div class="bc-sub muted">${sub}</div>
      <div class="bc-main"><span class="bc-big">${money(b.equity, b.equity >= 1000 ? 0 : 2)}</span>
        <span class="bc-delta ${cls(b.pnl)}">${smoney(b.pnl, Math.abs(b.pnl || 0) >= 1000 ? 0 : 2)} <span>(${spct(b.pnlPct)})</span></span></div>
      <div class="bc-cap muted">equity vs ${money(b.start, 0)} start</div>
      <dl class="bc-kv">
        <div><dt>Open positions</dt><dd>${b.open ?? '–'}</dd></div>
        <div><dt>Win rate</dt><dd>${isNum(b.win) && b.closed ? (b.win * 100).toFixed(0) + '%' : '–'}</dd></div>
        <div><dt>Closed trades</dt><dd>${(b.closed ?? 0).toLocaleString('en-US')}</dd></div>
        ${extra || ''}
      </dl>
      <div class="bc-go">Open ${name.split(' ·')[0]} →</div>`;
  }
  function predCard(b) {
    const name = 'Bot 3 · Predictor', sub = 'Predicts price moves and scores itself. Never trades.';
    const st = state(b && b.ts);
    if (!b) return `<div class="bc-top"><span class="bc-name">${name}</span><span class="stpill st-off">Loading…</span></div><div class="bc-sub muted">${sub}</div>`;
    const accOk = isNum(b.acc) && isNum(b.base) ? b.acc > b.base : null, brOk = isNum(b.brier) && isNum(b.bbrier) ? b.brier < b.bbrier : null;
    return `<div class="bc-top"><span class="bc-name">${name}</span><span class="stpill ${st}"><i></i>${stTxt(b.ts)}</span></div>
      <div class="bc-sub muted">${sub}</div>
      <div class="bc-main"><span class="bc-big">${isNum(b.acc) ? (b.acc * 100).toFixed(1) + '%' : '–'}</span>
        <span class="bc-delta ${accOk === null ? 'flat' : accOk ? 'up' : 'down'}">${isNum(b.base) ? 'vs ' + (b.base * 100).toFixed(1) + '% baseline' : 'no live scores yet'}</span></div>
      <div class="bc-cap muted">live 5-minute direction accuracy (baseline = always guess the most common outcome)</div>
      <dl class="bc-kv">
        <div><dt>Scored live</dt><dd>${(b.scored ?? 0).toLocaleString('en-US')}</dd></div>
        <div><dt>Probability error</dt><dd class="${brOk === null ? '' : brOk ? 'up' : 'down'}">${isNum(b.brier) ? b.brier.toFixed(3) + ' vs ' + b.bbrier.toFixed(3) : '–'}</dd></div>
        <div><dt>Waiting on outcome</dt><dd>${(b.open ?? 0).toLocaleString('en-US')}</dd></div>
      </dl>
      <div class="bc-go">Open Bot 3 →</div>`;
  }
  function chip(id, b, txt) {
    const st = state(b && b.ts);
    const dot = document.getElementById('bn-dot-' + id); if (dot) dot.className = 'sdot ' + st;
    const el = document.getElementById('bn-stat-' + id); if (el && txt) el.innerHTML = txt;
  }
  function render() {
    const b1 = bot1(), b2 = bot2(), b3 = bot3();
    const c1 = $('#hc-bot1'), c2 = $('#hc-bot2'), c3 = $('#hc-bot3');
    if (document.body.dataset.bot === 'home') {
      if (c1) c1.innerHTML = moneyCard('bot1', 'Bot 1 · $50 trader', 'Small-account scalper with learned safety rules.', b1);
      if (c2) c2.innerHTML = moneyCard('bot2', 'Bot 2 · $10k narrative', 'Trades strong momentum, studies each coin\'s story and X activity.', b2,
        b2 && isNum(b2.perHour) ? `<div><dt>Entries last hour</dt><dd>${b2.perHour}</dd></div>` : '');
      if (c3) c3.innerHTML = predCard(b3);
    }
    chip('bot1', b1, b1 ? `<span class="bn-eq">${money(b1.equity, 2)} </span><b class="${cls(b1.pnl)}">${spct(b1.pnlPct, 0)}</b>` : '');
    chip('bot2', b2, b2 ? `<span class="bn-eq">${money(b2.equity, 0)} </span><b class="${cls(b2.pnl)}">${spct(b2.pnlPct, 1)}</b>` : '');
    chip('bot3', b3, b3 && isNum(b3.acc) ? `${(b3.acc * 100).toFixed(0)}% <span class="bn-long">accurate</span><span class="bn-short">acc.</span>` : (b3 ? `${(b3.scored || 0).toLocaleString('en-US')} scored` : ''));
  }

  // ---- collapsible cards (.fold): tap the title to open/close; remembered per card
  function initFolds() {
    let saved = {}; try { saved = JSON.parse(localStorage.getItem('mcl-folds') || '{}'); } catch (e) {}
    document.querySelectorAll('section.fold').forEach(sec => {
      const h = sec.querySelector(':scope > h2'); if (!h) return;
      if (saved[sec.id]) sec.classList.add('open');
      h.setAttribute('role', 'button'); h.tabIndex = 0; h.setAttribute('aria-expanded', sec.classList.contains('open'));
      const tog = () => { sec.classList.toggle('open'); h.setAttribute('aria-expanded', sec.classList.contains('open')); saved[sec.id] = sec.classList.contains('open'); try { localStorage.setItem('mcl-folds', JSON.stringify(saved)); } catch (e) {} document.dispatchEvent(new Event('foldchange')); };
      h.addEventListener('click', e => { if (!e.target.closest('a,button')) tog(); });
      h.addEventListener('keydown', e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); tog(); } });
    });
  }

  // ---- tables: label every cell with its column name so phones can show rows as small cards
  function labelTables(root) {
    (root || document).querySelectorAll('table.tbl').forEach(t => {
      const head = t.querySelector('thead tr') || t.querySelector('tr');
      if (!head || !head.querySelector('th')) return;
      const names = [...head.children].map(th => th.textContent.trim());
      head.classList.add('hrow');
      t.querySelectorAll('tr').forEach(tr => { if (tr === head) return; [...tr.children].forEach((td, i) => { if (td.tagName === 'TD' && !td.dataset.label) td.dataset.label = names[i] || ''; }); });
    });
  }
  let lt = null;
  const mo = new MutationObserver(() => { if (lt) return; lt = requestAnimationFrame(() => { lt = null; labelTables(); }); });

  // ---- section nav: highlight the section on screen
  function navSpy() {
    const v = document.body.dataset.bot; if (!v || v === 'home') return;
    const links = [...document.querySelectorAll(`#secNav [data-b="${v}"] a`)];
    const top = ($('#top') ? $('#top').getBoundingClientRect().bottom : 0) + 24;
    let cur = links[0];
    for (const a of links) { const el = document.getElementById(a.getAttribute('href').slice(1)); if (el && el.getBoundingClientRect().top <= top) cur = a; }
    if (window.innerHeight + window.scrollY >= document.body.scrollHeight - 4) cur = links[links.length - 1];
    links.forEach(a => a.classList.toggle('on', a === cur));
    if (cur && cur.parentElement.scrollWidth > cur.parentElement.clientWidth) {
      const p = cur.parentElement, l = cur.offsetLeft - 16;
      if (l < p.scrollLeft || cur.offsetLeft + cur.offsetWidth > p.scrollLeft + p.clientWidth) p.scrollTo({ left: l, behavior: 'smooth' });
    }
  }
  function headerSize() { const h = $('#top'); if (h) document.documentElement.style.setProperty('--hdr', h.offsetHeight + 'px'); }

  // ---- install (PWA)
  let deferred = null;
  window.addEventListener('beforeinstallprompt', e => { e.preventDefault(); deferred = e; const b = $('#installBtn'); if (b) b.classList.remove('hidden'); });
  window.addEventListener('appinstalled', () => { const b = $('#installBtn'); if (b) b.classList.add('hidden'); });

  document.addEventListener('DOMContentLoaded', () => {
    initFolds(); labelTables(); headerSize();
    mo.observe(document.getElementById('app'), { childList: true, subtree: true });
    const ib = $('#installBtn'); if (ib) ib.addEventListener('click', async () => { if (!deferred) return; deferred.prompt(); try { await deferred.userChoice; } catch (e) {} deferred = null; ib.classList.add('hidden'); });
    render(); setInterval(render, 2000);
    window.addEventListener('scroll', () => requestAnimationFrame(navSpy), { passive: true });
    window.addEventListener('resize', () => { headerSize(); navSpy(); });
    navSpy();
  });
  document.addEventListener('botchange', () => { render(); setTimeout(() => { headerSize(); navSpy(); }, 30); });
  window.mclCT = ct;
})();
