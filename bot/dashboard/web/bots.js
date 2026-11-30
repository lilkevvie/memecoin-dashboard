'use strict';
// Bot selector: bot1 = $50 paper trader, bot2 = $10k narrative (other workstream), bot3 = Predictor.
// Switching only shows/hides sections; it never talks to the trading engines.
(function () {
  const KNOWN = {
    bot1: { label: 'Bot 1', sub: '$50 trader' },
    bot2: { label: 'Bot 2', sub: '$10k narrative' },
    bot3: { label: 'Bot 3', sub: 'Predictor' }
  };
  const BOT3_HASH = new Set(['bot3', 'predictor', 'predoverview', 'predcalib', 'predrecent', 'predpatterns', 'predsignals']);
  const BOT2_HASH = new Set(['bot2', 'bot2coming', 'narrative']);

  function current() {
    const h = (location.hash || '').replace(/^#/, '').toLowerCase();
    if (BOT3_HASH.has(h) || h.startsWith('pred')) return 'bot3';
    if (BOT2_HASH.has(h) || h.startsWith('b2')) return 'bot2';
    const q = new URLSearchParams(location.search).get('bot');
    if (q && KNOWN['bot' + q]) return 'bot' + q;
    if (q && KNOWN[q]) return q;
    try { const s = localStorage.getItem('mcl-bot'); if (s && KNOWN[s]) return s; } catch (e) {}
    return 'bot1';
  }
  function apply(id, fromUser) {
    if (!KNOWN[id]) id = 'bot1';
    document.body.dataset.bot = id;
    document.querySelectorAll('#botNav button').forEach(b => b.classList.toggle('on', b.dataset.bot === id));
    try { localStorage.setItem('mcl-bot', id); } catch (e) {}
    if (fromUser) {
      const first = id === 'bot3' ? 'predOverview' : id === 'bot2' ? 'bot2Coming' : 'overview';
      const el = document.getElementById(first);
      if (el) {
        if (location.hash !== '#' + first) history.replaceState(null, '', '#' + first);
        el.scrollIntoView({ block: 'start' });
      }
    }
    document.dispatchEvent(new CustomEvent('botchange', { detail: { bot: id } }));
  }
  window.mclSetBot = apply;
  window.mclBot = current;
  document.addEventListener('DOMContentLoaded', () => {
    const nav = document.getElementById('botNav');
    if (nav) nav.addEventListener('click', e => {
      const b = e.target.closest('button');
      if (!b || !b.dataset.bot) return;
      apply(b.dataset.bot, true);
    });
    apply(current(), false);
  });
  window.addEventListener('hashchange', () => apply(current(), false));
})();
