/* ACL-3555: Raise budget, Stop and Duplicate on every launch row of Home.

   Raise budget and Stop: /api/company-traffic/target joins the row with the saved campaign list, then the ordinary
   campaign command runs (acmCommands: preview, confirmation, result). Duplicate: the person picks one of their own
   accounts and /api/company-traffic/duplicate gives the card, which opens in the Builder. Nothing is published.
   Names come from people: they are only ever set as text. */
(function () {
  'use strict';
  var said = Object.create(null);          // launch -> {text, tone} shown in its row, kept over redraws

  function el(tag, text, cls) {
    var n = document.createElement(tag);
    if (text !== undefined && text !== null) n.textContent = text;
    if (cls) n.className = cls;
    return n;
  }
  function fold(v) { return String(v || '').trim().toLowerCase(); }
  function id(row) { return [row.country, row.account, row.adset].join('|'); }
  function money(n, cur) {
    return (!cur || cur === 'USD' ? '$' : cur + ' ') + Number(n).toLocaleString('en-US', { maximumFractionDigits: 2 });
  }
  function read(path, row, extra) {
    var q = new URLSearchParams(Object.assign({ country: row.country, account: row.account, adset: row.adset }, extra || {}));
    return fetch(path + '?' + q.toString(), { credentials: 'same-origin', cache: 'no-store' }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (d) {
        if (!r.ok) throw new Error(d.error || 'This did not work. Try again in a minute.');
        return d;
      });
    }, function () { throw new Error('This did not work. Check the connection.'); });
  }

  /* -- a dialog ------------------------------------------------------------ */

  function dialog(title, build) {
    var d = el('dialog', null, 'ha-dialog');
    d.setAttribute('aria-label', title);
    d.appendChild(el('h2', title));
    function close() { if (d.open) d.close(); d.remove(); }
    var bar = el('div', null, 'ha-end');
    function button(text, cls, action) {
      var b = el('button', text, cls);
      b.type = 'button';
      b.addEventListener('click', function () { close(); if (action) action(); });
      bar.appendChild(b);
      return b;
    }
    build(d, button);
    d.appendChild(bar);
    d.addEventListener('cancel', close);
    document.body.appendChild(d);
    d.showModal();
    return d;
  }

  function accountRow(label) {
    return Array.from(document.querySelectorAll('#aov tr.aov-row')).filter(function (tr) {
      var n = tr.querySelector('.aov-nm');
      return n && fold(n.textContent) === fold(label);
    })[0] || null;
  }
  /* "Open account": the country's Accounts page, where its profile is opened and refreshed. */
  function openAccount(label) {
    var tr = accountRow(label), block = tr && tr.closest('.aov-block'), go = block && block.querySelector('[data-aov-go]');
    if (go) return go.click();
    var link = document.querySelector('.sidebar-link[data-view="accounts"]');
    if (link) link.click();
  }
  function explain(text, account) {
    dialog('Nothing was changed', function (d, button) {
      d.appendChild(el('p', text));
      button('Close');
      if (account) button('Open account', 'ha-pri', function () { openAccount(account); });
    });
  }

  /* -- raise budget and stop ----------------------------------------------- */

  function say(row, text, tone, account) {
    if (text) said[id(row)] = { text: text, tone: tone, account: account }; else delete said[id(row)];
    document.querySelectorAll('.ct-actions').forEach(function (box) {
      if (box._haId === id(row)) paintSaid(box);
    });
  }
  function paintSaid(box) {
    var s = said[box._haId], line = box.querySelector('.ha-said');
    if (line) line.remove();
    box.querySelectorAll('button[data-ha="raise"], button[data-ha="stop"]').forEach(function (b) { b.disabled = !!s && s.tone === 'busy'; });
    if (!s) return;
    line = el('span', s.text, 'ha-said ha-' + s.tone);
    line.setAttribute('role', 'status');
    line.title = s.text;
    if (s.account) {
      var go = el('button', 'Open account', 'ha-b');
      go.type = 'button';
      go.onclick = function () { openAccount(s.account); };
      line.append(' ', go);
    }
    box.appendChild(line);
  }

  /* The whole reason: Home has no "Details" to hide the rest behind. */
  function reason(text) {
    var out = window.acmCommands.explain(text, 'warn');
    if (!out.raw) return out.text;
    return out.text === window.acmCommands.FRIENDLY.unknown || out.raw.indexOf(out.text) === 0 ? out.raw : out.text;
  }

  /* What Meta reports now, against what was shown: the object must still be the same one, a raise must raise. */
  function refusal(op, request, target) {
    var a = (op.affected || [])[0];
    if (!a) return '';
    if (String(a.id) !== String(target.id) || (target.name && fold(a.name) !== fold(Array.from(String(target.name)).slice(0, 160).join('')))) {
      return 'This is now called "' + a.name + '" in Meta, not "' + target.name + '", so nothing was changed. Refresh the account.';
    }
    if (request.command === 'set_budget' && !(Number(a.after) > Number(a.before))) {
      return 'The budget is ' + a.before_display + ' now. Enter a higher amount.';
    }
    return '';
  }

  /* The ordinary confirmation; `note` says what it will do, `why` refuses it. */
  function ask(op, note, why) {
    return new Promise(function (resolve) {
      var built = window.acmCommands.buildConfirmDialog(op), d = built.dialog;
      function line(text, cls, role) {
        if (!text) return;
        var p = el('p', text, cls);
        if (role) p.setAttribute('role', role);
        d.insertBefore(p, built.cancelButton.parentNode);
      }
      line(note, 'acm-note');
      line(why, 'acm-warn', 'alert');
      if (why) built.confirmButton.disabled = true;
      function done(yes) { d.close(); d.remove(); resolve(yes); }
      built.confirmButton.addEventListener('click', function () { done(true); });
      built.cancelButton.addEventListener('click', function () { done(false); });
      d.addEventListener('cancel', function () { done(false); });
      document.body.appendChild(d);
      d.showModal();
    });
  }
  window.aclHomeActions = { ask: ask };          // ACL-3631: the opened account of the feed asks the same way

  function command(row, got, request, target) {
    var home = window.acmCommands.home;
    return home.flow(Object.assign({ account: got.account, actor: home.actor() }, request), {
      onState: function (text) { say(row, text, 'busy'); },
      confirm: function (op) {
        var why = refusal(op, request, target);
        return ask(op, request.command === 'set_status' ? stopsWhat(row) + '. The campaign itself is not switched.' : '', why);
      }
    }).then(function (res) {
      if (res.kind === 'cancelled') return say(row, '');
      if (res.kind === 'nothing') return say(row, reason(res.message || 'Nothing to change.'), 'bad');
      /* Sent: the campaign tree of the account and both parts of Home read it again. */
      if (window.aclAccountRefresh) window.aclAccountRefresh.load();
      if (res.kind === 'confirmed') {
        say(row, 'Saved', 'ok');
        return window.aclCompanyTraffic.reload();
      }
      if (res.kind === 'unknown') return say(row, 'The result is not known. Check the campaign in the account before trying again.', 'bad', got.account);
      var text = res.message || Object.keys(res.notes).map(function (k) { return res.notes[k]; }).filter(Boolean)[0] || 'Failed. Nothing was changed.';
      say(row, reason(text), 'bad');
      return window.aclCompanyTraffic.reload();
    });
  }

  /* «Stop» pauses the ad set, also on a campaign of one ad set: the button and the confirmation say so (ACL-3631). */
  function stopsWhat(row) { return 'Stops the ad set ' + row.adset; }

  function act(row, kind) {
    if (said[id(row)] && said[id(row)].tone === 'busy') return;
    if (!window.acmCommands) return explain('Campaign commands are not available on this computer.');
    say(row, 'Checking…', 'busy');
    var account = row.account;
    window.acmCommands.home.availability().then(function (avail) {
      if (!avail.available) throw new Error('Commands unavailable: ' + (avail.reason || 'not on this computer'));
      return read('/api/company-traffic/target', row);
    }).then(function (got) {
      account = got.account || account;
      if (!got.ok) { say(row, ''); return explain(got.reason, account); }
      if (kind === 'stop') {
        if (!got.stop.running) { say(row, ''); return explain('This campaign is already stopped.', account); }
        return command(row, got, { command: 'set_status', value: 'PAUSED', targets: [{ level: got.stop.level, id: got.stop.id }] }, got.stop);
      }
      var b = got.budget;
      if (!b) { say(row, ''); return explain('The budget of this campaign was not read. Open the account and refresh it.', account); }
      var what = b.kind === 'lifetime' ? 'lifetime budget' : 'daily budget';
      return window.acmCommands.home.editValue({
        title: 'Raise budget', label: 'New ' + what, currency: got.currency, value: '',
        hint: row.adset + ' · ' + account + '. Now ' + money(b.amount, got.currency) + (b.kind === 'daily' ? ' a day' : '')
          + (b.shared ? '. This is the budget of the whole campaign, shared by its ad sets.' : '.')
      }).then(function (value) {
        if (value === null) return say(row, '');
        if (!(Number(value) > b.amount)) { say(row, ''); return explain('Enter more than ' + money(b.amount, got.currency) + '.'); }
        return command(row, got, { command: 'set_budget', value: value, targets: [{ level: b.level, id: b.id }] }, b);
      });
    }).catch(function (e) {
      say(row, reason(e.message || String(e)), 'bad');
    });
  }

  /* -- duplicate ----------------------------------------------------------- */

  function ownAccounts(row) {
    var country = fold(row.country);
    return Array.from(document.querySelectorAll('#aov .aov-block')).reduce(function (all, block) {
      var table = block.querySelector('table'), slug = block.getAttribute('data-aov-slug');
      if (!table) return all;
      var name = table.getAttribute('data-country-name'), key = block.getAttribute('data-aov-country');
      var same = fold(name) === country || fold(key) === country;
      return all.concat(Array.from(table.querySelectorAll('tr.aov-row')).map(function (tr) {
        var state = tr.getAttribute('data-state'), label = tr.querySelector('.aov-nm');
        return { label: label ? label.textContent : '', country: name, cid: slug, same: same,
          blocked: state === 'dead' || state === 'issue', note: state === 'dead' ? 'Disabled' : state === 'issue' ? 'Issue' : '' };
      }));
    }, []).filter(function (a) { return a.label; }).sort(function (a, b) { return b.same - a.same || a.blocked - b.blocked; });
  }

  function duplicate(row) {
    if (!row.matched) return explain('This row is not matched to an ad set, so there is nothing to copy.');
    var accounts = ownAccounts(row);
    dialog('Duplicate to my account', function (d, button) {
      var what = el('p', row.adset);
      what.appendChild(el('span', 'From ' + (row.mine ? 'my account' : row.buyer_name) + ' · ' + row.account, 'ha-muted'));
      d.appendChild(what);
      var pick = el('div', null, 'ha-pick'), first = accounts.filter(function (a) { return !a.blocked; })[0];
      accounts.concat([{ label: '', another: true }]).forEach(function (a) {
        var line = el('label', null, a.blocked ? 'ha-off' : ''), radio = el('input');
        radio.type = 'radio'; radio.name = 'ha-account'; radio.disabled = !!a.blocked;
        radio.checked = a === first || (!first && !!a.another);
        radio._account = a;
        line.appendChild(radio);
        line.appendChild(el('span', a.another ? 'Connect another account' : a.label));
        if (!a.another) line.appendChild(el('span', a.country + (a.note ? ' · ' + a.note : ''), 'ha-muted'));
        pick.appendChild(line);
      });
      d.appendChild(pick);
      button('Cancel');
      button('Open in Builder', 'ha-pri', function () {
        var chosen = Array.from(pick.querySelectorAll('input')).filter(function (i) { return i.checked; })[0];
        if (!chosen) return;
        if (chosen._account.another) {
          var link = document.querySelector('.sidebar-link[data-view="accounts"]');
          if (link) link.click();
          return;
        }
        open(row, chosen._account);
      });
    });
  }

  function open(row, account) {
    say(row, 'Opening the Builder…', 'busy');
    read('/api/company-traffic/duplicate', row, { to: account.label }).then(function (got) {
      return window.aclAddBuild(account.cid, account.label, got).then(function (slot) {
        if (got.failed) notLoaded(row, account, slot);
      });
    }).then(function () { say(row, ''); }).catch(function (e) { say(row, e.message || String(e), 'bad'); });
  }

  /* The card is open with the statistics; the saved composition can be asked for again in its place. */
  function notLoaded(row, account, slot) {
    dialog('The saved composition could not be loaded', function (d, button) {
      d.appendChild(el('p', 'The Builder opened with what the statistics know.'));
      button('Keep this card');
      button('Try again', 'ha-pri', function () {
        d.close();
        window.cbRemoveSlot(slot);
        open(row, account);
      });
    });
  }

  /* -- one state for both parts ------------------------------------------- */

  /* The saved list of an account changed (a command here or in the campaign tree, a read, an answer of the queue):
     the statistics rows are drawn from it too. */
  var revisions = {}, seen = false;
  function watch() {
    if (!window.aclAccountRefresh) return;
    window.aclAccountRefresh.subscribe(function (view) {
      var changed = false;
      Object.keys(view.accounts || {}).forEach(function (a) {
        var now = view.accounts[a] && view.accounts[a].revision;
        if (!now) return;
        if (seen && revisions[a] !== now) changed = true;       // also the first list of an account that had none
        revisions[a] = now;
      });
      seen = true;
      if (changed && window.aclCompanyTraffic) window.aclCompanyTraffic.reload();
    });
  }
  if (document.readyState === 'complete') watch(); else document.addEventListener('DOMContentLoaded', watch, { once: true });

  /* -- the boxes ----------------------------------------------------------- */

  function fill(box, row) {
    box._haId = id(row);
    function add(kind, text, cls, action) {
      var b = el('button', text, 'ha-b' + (cls ? ' ' + cls : ''));
      b.type = 'button';
      b.setAttribute('data-ha', kind);
      b.setAttribute('data-f', 'ha:' + (box.closest('#aov') ? 'aov:' : '') + kind + ':' + box._haId);   // keeps the focus over redraws
      b.addEventListener('click', function () { action(row); });
      if (kind === 'stop') { b.title = stopsWhat(row); b.setAttribute('aria-label', 'Stop: ' + stopsWhat(row)); }
      box.appendChild(b);
    }
    // ACL-3631: a row of an opened account with a saved id has its own Raise budget and Stop, by that id.
    var duplicateOnly = box.getAttribute('data-only') === 'duplicate';
    if (row.mine && !duplicateOnly && row.stopped) box.appendChild(el('span', 'Stopped', 'ha-muted'));
    else if (row.mine && !duplicateOnly) {
      add('raise', 'Raise budget', row.advice === 'raise' ? 'ha-go' : '', function (r) { act(r, 'raise'); });
      add('stop', 'Stop', row.advice === 'stop' ? 'ha-no' : '', function (r) { act(r, 'stop'); });
    }
    var line = box.closest('#aov tr.ct-launch');
    if (line && phone.matches && box.parentNode !== line.cells[0]) line.cells[0].appendChild(box);
    add('duplicate', 'Duplicate', !row.mine && row.advice === 'raise' ? 'ha-go' : '', duplicate);
    // A row the statistics could not match to an ad set names nothing to act on.
    if (!row.matched) box.querySelectorAll('[data-ha="raise"], [data-ha="stop"]').forEach(function (b) { b.remove(); });
    paintSaid(box);
  }

  /* On a phone the account table scrolls sideways; its actions go under the campaign name. */
  var phone = window.matchMedia('(max-width: 600px)');
  phone.addEventListener('change', function () { if (window.aclCompanyTraffic) window.aclCompanyTraffic.reload(); });

  var css = el('style');
  css.textContent =
    /* Three buttons stay on the one line of their row. */
    '#ct-root td > .ct-actions, #aov td > .ct-actions { gap: 4px; }'
    + '#ct-root td:has(> .ct-actions):not(.ct-in), #aov td:has(> .ct-actions):not(.ct-in) { padding-left: 2px; padding-right: 6px; }'
    + '#ct-root td .ha-b, #aov td .ha-b { padding-left: 6px; padding-right: 6px; font-size: 12.5px; white-space: nowrap; }'
    + '#ct-root .ha-b, #aov .ha-b { font: inherit; font-size: 13px; cursor: pointer; background: var(--adopy-surface); color: var(--adopy-text);'
    + ' border: 1px solid var(--adopy-control-border); border-radius: var(--adopy-radius-sm); padding: 3px 9px; min-height: 30px; }'
    + '#ct-root .ha-b.ha-go, #aov .ha-b.ha-go { background: var(--adopy-success); border-color: var(--adopy-success); color: var(--adopy-surface); }'
    + '#ct-root .ha-b.ha-no, #aov .ha-b.ha-no { background: var(--adopy-danger); border-color: var(--adopy-danger); color: var(--adopy-surface); }'
    + '#ct-root .ha-b:disabled, #aov .ha-b:disabled { opacity: .55; cursor: default; }'
    + '.ha-said { flex-basis: 100%; text-align: right; white-space: normal; font-size: 12.5px; color: var(--adopy-text-muted); }'
    + '.ha-said.ha-bad { color: var(--adopy-danger); }'
    + '@media (max-width: 600px) { #aov tr.ct-launch td.ct-in { white-space: normal; }'
    + ' #aov tr.ct-launch td.ct-in .ct-actions { justify-content: flex-start; margin-top: 4px; max-width: 70vw; }'
    + ' #aov tr.ct-launch td.ct-in .ha-said { text-align: left; } }'
    + '.ha-muted { color: var(--adopy-text-muted); font-size: 13px; }'
    + '.ha-dialog { border: 1px solid var(--adopy-border); border-radius: 10px; padding: 22px; width: min(470px, 92vw); background: var(--adopy-surface); color: var(--adopy-text); }'
    + '.ha-dialog h2 { margin: 0 0 8px; font-size: 1.05rem; } .ha-dialog p .ha-muted { display: block; }'
    + '.ha-pick { border: 1px solid var(--adopy-border); border-radius: 8px; overflow: auto; max-height: 45vh; }'
    + '.ha-pick label { display: flex; gap: 10px; padding: 10px 12px; border-top: 1px solid var(--adopy-border); cursor: pointer; }'
    + '.ha-pick label:first-child { border-top: 0; } .ha-pick label span.ha-muted { margin-left: auto; } .ha-pick label.ha-off { opacity: .55; cursor: default; }'
    + '.ha-end { display: flex; justify-content: flex-end; gap: 8px; margin-top: 18px; }'
    + '.ha-end button { font: inherit; min-height: 34px; padding: 0 14px; border-radius: 6px; border: 1px solid var(--adopy-control-border); background: var(--adopy-surface); color: var(--adopy-text); cursor: pointer; }'
    + '.ha-end button.ha-pri { background: var(--adopy-primary); border-color: var(--adopy-primary); color: var(--adopy-on-primary); }';
  document.head.appendChild(css);
  if (window.aclCompanyTraffic) window.aclCompanyTraffic.setActions(fill);
})();
