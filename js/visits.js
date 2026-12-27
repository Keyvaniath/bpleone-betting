// visits.js (2026-12-27) - anonymous page-view count, the same counter the options site uses.
// No cookies, no names, no emails, no IP kept: one beacon per page with the page path (prefixed
// "betting:" so EdgeStat's pages stay apart from the options site's on the shared counter), the site
// that linked here, and a random id kept in this browser so a return visit is not counted as a new
// person. Page views only: no click tracking. The counter keeps 1 view in 5 and counts it as 5.
// Turn it off: localStorage.setItem('bpleone_no_track','1'). It can never break a page.
(function () {
  'use strict';
  var URL_ = 'https://bpleone-brain-worker.brandonpleone.workers.dev/track';
  try { if (localStorage.getItem('bpleone_no_track') === '1') return; } catch (e) {}
  function send() {
    try {
      var KEY = 'bpleone_anon_v1', isNew = 0, id = 'anon';
      try { id = localStorage.getItem(KEY); if (!id) { id = 'a' + Math.random().toString(36).slice(2, 11) + Date.now().toString(36); localStorage.setItem(KEY, id); isNew = 1; } } catch (e) { id = 'anon'; }
      var ref = ''; try { ref = document.referrer ? new URL(document.referrer).hostname.replace(/^www\./, '') : ''; } catch (e) {}
      if (ref === location.hostname.replace(/^www\./, '')) ref = '';
      var body = JSON.stringify({ event: 'pageview', page: 'betting:' + ((location.pathname || '/').replace(/\/index\.html$/, '/')), ref: ref, anon: id, nu: isNew, ts: Date.now(), props: {} });
      if (navigator.sendBeacon) { try { if (navigator.sendBeacon(URL_, body)) return; } catch (e) {} }
      fetch(URL_, { method: 'POST', body: body, keepalive: true, headers: { 'content-type': 'text/plain' } }).catch(function () {});
    } catch (e) {}
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', send); else send();
})();
