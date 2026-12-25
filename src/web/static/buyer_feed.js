(function () {
  'use strict';
  const identity = document.getElementById('work-identity');
  const google = document.getElementById('work-google');
  const feed = document.getElementById('buyer-feed');
  const form = document.getElementById('buyer-feed-filters');
  const status = document.getElementById('buyer-feed-status');
  const results = document.getElementById('buyer-feed-results');
  if (!identity || !google || !feed || !form || !status || !results) return;

  const roles = {admin: 'Admin', team_lead: 'Team lead', buyer: 'Buyer'};
  const picker = form.elements.namedItem('buyer');
  const from = form.elements.namedItem('from');
  const to = form.elements.namedItem('to');
  const number = new Intl.NumberFormat(undefined, {maximumFractionDigits: 2});
  let request = 0;
  let loaded = false;

  function node(tag, text) {
    const element = document.createElement(tag);
    if (text !== undefined) element.textContent = text;
    return element;
  }

  function paintGroup(group) {
    const section = node('section');
    section.append(node('h4', group.name));
    if (!group.mapped || !group.accounts.length) {
      section.append(node('p', group.mapped ? 'No BI activity in this period.' : 'BI manager mapping unavailable.'));
      return section;
    }
    const table = node('table');
    table.setAttribute('aria-label', group.name + ' accounts');
    const header = node('tr');
    ['Account', 'Country', 'Spend', 'Leads', 'FTD'].forEach(function (label) {
      const cell = node('th', label);
      cell.scope = 'col';
      header.append(cell);
    });
    table.createTHead().append(header);
    const body = table.createTBody();
    group.accounts.forEach(function (account) {
      const row = node('tr');
      [account.account, account.country || '—', number.format(account.spend) + ' ' + account.currency,
        number.format(account.leads), number.format(account.ftd)].forEach(function (value) {
        row.append(node('td', value));
      });
      body.append(row);
    });
    section.append(table);
    return section;
  }

  async function read({filters = false, identityOnly = false} = {}) {
    const current = ++request;
    const query = filters ? new URLSearchParams(new FormData(form)) : new URLSearchParams();
    if (identityOnly) query.set('identity_only', 'true');
    loaded = false;
    results.replaceChildren();
    status.textContent = identityOnly ? '' : 'Loading BI feed…';
    try {
      const response = await fetch('/api/buyer-feed?' + query, {cache: 'no-store'});
      const data = await response.json();
      if (current !== request) return;
      if (response.status === 403 || response.status === 400) {
        status.textContent = data.message || 'That buyer is outside your feed.';
        return;
      }
      identity.textContent = data.identity ? data.identity.email + ' · ' + roles[data.identity.role] :
        (response.status === 401 ? 'Google sign-in required' : 'Work account unavailable');
      google.hidden = !data.google_connections;
      google.textContent = data.identity ? 'Google account' : 'Sign in with Google';
      feed.hidden = !data.identity || data.identity.role === 'buyer';
      if (feed.hidden || identityOnly) return;
      const selection = query.get('buyer') || '';
      picker.replaceChildren(new Option('All visible buyers', ''));
      (data.buyers || []).forEach(function (buyer) { picker.add(new Option(buyer.name + ' · ' + buyer.email, buyer.email)); });
      if (Array.from(picker.options).some(function (item) { return item.value === selection; })) picker.value = selection;
      from.value = data.from || '';
      to.value = data.to || '';
      loaded = true;
      const groups = data.groups || [];
      status.textContent = data.error ? 'BI data unavailable.' : (groups.length ? '' : 'No buyers in your feed.');
      results.replaceChildren(...groups.map(paintGroup));
    } catch (_) {
      if (current !== request) return;
      identity.textContent = 'Work account unavailable';
      status.textContent = 'Could not load the buyer feed.';
    }
  }

  feed.addEventListener('toggle', function () {
    if (feed.open && !loaded) read();
  });
  google.addEventListener('click', function () {
    if (window.aclConnections) window.aclConnections.open();
  });
  form.addEventListener('submit', function (event) {
    event.preventDefault();
    read({filters: true});
  });
  document.addEventListener('acl:watch-changed', function () {
    if (feed.open) read();
  });
  document.addEventListener('acl:google-session-changed', function () {
    loaded = false;
    read({identityOnly: !feed.open});
  });
  document.addEventListener('visibilitychange', function () {
    if (!document.hidden) read({filters: feed.open && loaded, identityOnly: !feed.open});
  });
  read({identityOnly: true});
})();
