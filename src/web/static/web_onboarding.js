(() => {
  const form = document.querySelector('#web-onboarding form');
  if (!form) return;
  const note = form.querySelector('[role=status]');
  const confirm = form.querySelector('[type=button]');
  let ref, generation = 0;
  function reset() {
    ++generation;
    ref = null;
    note.textContent = '';
    confirm.hidden = true;
  }
  const recipient = form.elements.target;
  let loaded = false;
  async function loadTargets() {
    if (loaded || location.hash !== '#accounts') return;
    loaded = true;
    try {
      const response = await fetch('/api/operational-scope', {cache:'no-store'});
      const scope = await response.json();
      if (!response.ok || !Array.isArray(scope.users)) throw new Error();
      if (!['admin','team_lead'].includes(scope.actor.role)) return;
      for (const user of scope.users) {
        if (user.email === scope.actor.email || user.role !== 'buyer') continue;
        recipient.add(new Option(user.name ? user.name + ' · ' + user.email : user.email, user.email));
      }
      recipient.parentElement.hidden = recipient.options.length === 1;
    } catch {
      loaded = false;
      note.textContent = 'Could not load recipients. Reopen Accounts to retry.';
    }
  }
  window.addEventListener('hashchange', loadTargets);
  document.addEventListener('acl:viewchange', loadTargets);
  loadTargets();
  async function submit(action) {
    const body = {action, query:form.elements.query.value.trim(), instance:form.elements.instance.value};
    if (recipient.value) body.target = recipient.value;
    if (action === 'confirm') body.ref = ref;
    reset();
    const pending = generation;
    note.textContent = 'Checking with Hub…';
    try {
      const response = await fetch('/api/web-onboarding', {method:'POST', headers:{'Content-Type':'application/json'},
        body:JSON.stringify(body), cache:'no-store'});
      const data = await response.json();
      if (pending !== generation) return;
      if (!response.ok) { note.textContent = data.error || 'Could not verify access.'; return; }
      if (action === 'preview') {
        ref = data.ref;
        note.textContent = (data.alias ? 'Alias match · ' : '') + [data.account_name,data.country,data.instance,data.target].join(' · ');
        confirm.hidden = false;
      } else if (data.ok) {
        location.replace(location.pathname + location.search + '#home');
        location.reload();
      }
    } catch { if (pending === generation) note.textContent = 'Unable to verify. Refresh Home before retrying.'; }
  }
  form.addEventListener('input', reset);
  form.addEventListener('submit', event => { event.preventDefault(); submit('preview'); });
  confirm.addEventListener('click', () => { if (ref) submit('confirm'); });
})();
