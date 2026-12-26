/* Winnow: progressive enhancement only. The page is complete without this file. */
(function () {
  var root = document.documentElement;
  root.classList.add('js');
  if ('serviceWorker' in navigator) {
    var swUrl = new URL('service-worker.js', document.currentScript.src);
    navigator.serviceWorker.register(swUrl).catch(function () {});
  }

  /* 1. Phase is decided in the viewer's browser against US Eastern "today",
        so a stale static build can never claim a closed window is live. */
  function etToday() {
    return new Intl.DateTimeFormat('en-CA', { timeZone: 'America/New_York', year: 'numeric', month: '2-digit', day: '2-digit' }).format(new Date()); // YYYY-MM-DD
  }
  function refreshDates() {
    var today = etToday();
    document.querySelectorAll('[data-start][data-end]').forEach(function (el) {
      var s = el.getAttribute('data-start'), e = el.getAttribute('data-end');
      var phase = today < s ? 'upcoming' : (today <= e ? 'live' : 'ended');
      var labels = { upcoming: 'Upcoming window', live: 'Window in progress', ended: 'Window closed' };
      if (el.hasAttribute('data-phase')) el.setAttribute('data-phase', phase);
      var lab = el.querySelector('[data-phase-label]');
      if (lab) lab.textContent = labels[phase];
      if (el.classList.contains('notice')) el.hidden = phase !== 'ended';
    });
    document.querySelectorAll('[data-event]').forEach(function (el) {
      var d = el.getAttribute('data-event');
      var s = el.querySelector('[data-event-state]');
      if (s) s.textContent = d > today ? 'Ahead' : (d === today ? 'Today' : 'Date passed');
    });
  }
  refreshDates();
  // An installed app can resume days later without reloading.
  document.addEventListener('visibilitychange', function () { if (!document.hidden) refreshDates(); });

  /* 2. Lane filtering and sorting. */
  document.querySelectorAll('[data-lane-list]').forEach(function (lane) {
    var list = lane.querySelector('.list');
    var items = Array.prototype.slice.call(list.children);
    var state = { day: 'all', hideLate: false, sort: 'rank' };
    var chips = lane.querySelectorAll('.chips [data-day]');
    var late = lane.querySelector('[data-hide-late]');
    var sel = lane.querySelector('select');
    var count = lane.querySelector('[data-count]');

    function apply() {
      var shown = 0;
      items.forEach(function (li) {
        var ok = (state.day === 'all' || li.dataset.day === state.day) && !(state.hideLate && li.dataset.late === '1');
        li.hidden = !ok; if (ok) shown++;
      });
      if (count) count.textContent = shown === items.length ? '' : shown + ' of ' + items.length + ' shown';
    }
    function sortItems() {
      var key = state.sort;
      var sorted = items.slice().sort(function (a, b) {
        if (key === 'date') return a.dataset.day.localeCompare(b.dataset.day) || (+a.dataset.rank - +b.dataset.rank);
        if (key === 'move') return Math.abs(+b.dataset.r5) - Math.abs(+a.dataset.r5);
        if (key === 'vol') return (+b.dataset.rv) - (+a.dataset.rv);
        if (key === 'off') return Math.abs(+b.dataset.dist) - Math.abs(+a.dataset.dist);
        return (+a.dataset.rank) - (+b.dataset.rank);
      });
      sorted.forEach(function (li) { list.appendChild(li); });
    }
    chips.forEach(function (c) {
      c.addEventListener('click', function () {
        state.day = c.dataset.day;
        chips.forEach(function (o) { o.setAttribute('aria-pressed', String(o === c)); });
        apply();
      });
    });
    if (late) late.addEventListener('click', function () {
      state.hideLate = !state.hideLate; late.setAttribute('aria-pressed', String(state.hideLate)); apply();
    });
    if (sel) sel.addEventListener('change', function () { state.sort = sel.value; sortItems(); });
    apply();
  });

  /* 3. Ledger: which editions carried a ticker. */
  var find = document.getElementById('find');
  if (find) {
    var rows = document.querySelectorAll('.ledger [data-symbols]');
    var found = document.querySelector('[data-found]');
    var search = function () {
      var q = find.value.trim().toUpperCase(), shown = 0;
      var exact = q && Array.prototype.some.call(rows, function (li) { return li.dataset.symbols.split(' ').indexOf(q) !== -1; });
      rows.forEach(function (li) {
        var ok = !q || li.dataset.symbols.split(' ').some(function (s) { return exact ? s === q : s.indexOf(q) === 0; });
        li.hidden = !ok; if (ok) shown++;
      });
      found.textContent = q ? shown + ' of ' + rows.length + ' editions' : '';
    };
    find.addEventListener('input', search);
    search();
  }
})();
