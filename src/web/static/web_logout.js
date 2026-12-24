/* ACL-3431: Log out of the Web app. The gateway ends this browser's sign-in, Cloudflare Access ends its session.
   Drafts are saved first; browser storage is not cleared (it is kept per employee). */
(function () {
  'use strict';
  var ACCESS_LOGOUT = '/cdn-cgi/access/logout';
  var SAVE_WAIT_MS = 5000, END_WAIT_MS = 5000, OTHER_TABS_MS = 1500;
  var form = document.getElementById('work-logout');
  if (!form) return;
  var button = form.querySelector('button');
  var channel = typeof BroadcastChannel === 'function' ? new BroadcastChannel('acl-logout') : null;
  var leaving = false;

  function cover() { document.documentElement.style.visibility = 'hidden'; }

  form.addEventListener('submit', function (event) {
    event.preventDefault();
    if (leaving) return;
    leaving = true;
    button.disabled = true;
    button.textContent = 'Logging out…';
    var saved;
    try { saved = Promise.resolve(window.cbSrv ? window.cbSrv.settle() : null); } catch (e) { saved = Promise.resolve(); }
    // A failed or slow save never blocks leaving: the draft stays in this browser for its owner.
    Promise.race([saved.catch(function () {}), new Promise(function (done) { setTimeout(done, SAVE_WAIT_MS); })])
      .then(function () {
        if (channel) channel.postMessage('logout');
        // Not form.submit(): Chrome checks the page's form-action on every redirect of a form, and Cloudflare may
        // redirect to its own address. A plain navigation has no such limit.
        return Promise.race([fetch(form.action, { method: 'POST', redirect: 'manual' }).catch(function () {}),
          new Promise(function (done) { setTimeout(done, END_WAIT_MS); })]);
      }).then(function () { location.replace(ACCESS_LOGOUT); });
  });
  // The same person's other tabs in this browser: hide the data now, reload once the sign-in has ended.
  if (channel) channel.onmessage = function () {
    cover();
    setTimeout(function () { location.replace('/'); }, OTHER_TABS_MS);
  };
  // Back after Log out must ask the server again, not show the page the browser kept in memory.
  window.addEventListener('pagehide', function () { if (leaving) cover(); });
  window.addEventListener('pageshow', function (event) {
    if (event.persisted) { cover(); location.reload(); }
  });
})();
