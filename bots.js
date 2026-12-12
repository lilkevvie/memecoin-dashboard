'use strict';
// View switcher: home (all three bots) · bot1 ($50 trader) · bot2 ($10k narrative) · bot3 (Predictor).
// Switching only shows/hides parts of the page; it never talks to the trading engines.
(function () {
  const VIEWS = ['home', 'bot1', 'bot2', 'bot3'];
  const FIRST = { home: 'home', bot1: 'b1-account', bot2: 'b2-account', bot3: 'b3-accuracy' };
  function viewOfHash() {
    const h = decodeURIComponent((location.hash || '').replace(/^#/, ''));
    if (!h) return null;
    if (VIEWS.includes(h.toLowerCase())) return h.toLowerCase();
    const el = document.getElementById(h);
    const host = el && el.closest('[data-b]');
    if (host && VIEWS.includes(host.dataset.b)) return host.dataset.b;
    const l = h.toLowerCase();                       // old links (#predOverview, #b2Trades, #overview …)
    if (l.startsWith('pred')) return 'bot3';
    if (l.startsWith('b2') || l === 'narrative') return 'bot2';
    return null;
  }
  function current() {
    const v = viewOfHash(); if (v) return v;
    const q = new URLSearchParams(location.search).get('bot');
    if (q && VIEWS.includes('bot' + q)) return 'bot' + q;
    if (q && VIEWS.includes(q)) return q;
    return 'home';
  }
  function apply(id, fromUser) {
    if (!VIEWS.includes(id)) id = 'home';
    const changed = document.body.dataset.bot !== id;
    document.body.dataset.bot = id;
    document.querySelectorAll('#botNav button').forEach(b => { const on = b.dataset.bot === id; b.classList.toggle('on', on); b.setAttribute('aria-current', on ? 'page' : 'false'); });
    if (fromUser) {
      const hash = id === 'home' ? '#home' : '#' + id;
      if (location.hash !== hash) history.pushState(null, '', hash);
      window.scrollTo({ top: 0 });
    }
    if (changed || fromUser) document.dispatchEvent(new CustomEvent('botchange', { detail: { bot: id } }));
  }
  window.mclSetBot = apply;
  window.mclBot = current;
  document.addEventListener('click', e => {
    const b = e.target.closest('#botNav button[data-bot], [data-go]');
    if (!b) return;
    e.preventDefault();
    apply(b.dataset.bot || b.dataset.go, true);
  });
  document.addEventListener('DOMContentLoaded', () => {
    apply(current(), false);
    const h = (location.hash || '').slice(1);
    if (h && !VIEWS.includes(h.toLowerCase())) { const el = document.getElementById(h); if (el) setTimeout(() => el.scrollIntoView({ block: 'start' }), 50); }
  });
  window.addEventListener('hashchange', () => { apply(current(), false); });
  window.addEventListener('popstate', () => { apply(current(), false); });
})();
