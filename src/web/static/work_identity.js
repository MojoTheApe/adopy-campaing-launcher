/* Кто вошёл — строка в шапке. Ответ берётся у /api/buyer-feed?identity_only=true: сама лента байеров со страницы убрана
   (ACL-3526), в маршруте используется только личность. */
(function () {
  'use strict';
  const identity = document.getElementById('work-identity');
  const google = document.getElementById('work-google');
  if (!identity || !google) return;

  const roles = {admin: 'Admin', team_lead: 'Team lead', buyer: 'Buyer'};
  let request = 0;

  function paint(text) {
    identity.textContent = text;
    identity.title = text;      // в узкой шапке длинная почта обрезана многоточием
  }

  async function read() {
    const current = ++request;
    try {
      const response = await fetch('/api/buyer-feed?identity_only=true', {cache: 'no-store'});
      const data = await response.json();
      if (current !== request || response.status === 403 || response.status === 400) return;
      paint(data.identity ? data.identity.email + ' · ' + roles[data.identity.role] :
        (response.status === 401 ? 'Google sign-in required' : 'Work account unavailable'));
      google.hidden = !data.google_connections;
      google.textContent = data.identity ? 'Google account' : 'Sign in with Google';
    } catch (_) {
      if (current === request) paint('Work account unavailable');
    }
  }

  google.addEventListener('click', function () {
    if (window.aclConnections) window.aclConnections.open();
  });
  document.addEventListener('acl:google-session-changed', read);
  document.addEventListener('visibilitychange', function () {
    if (!document.hidden) read();
  });
  read();
})();
