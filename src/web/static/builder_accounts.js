(() => {
  const dialog = document.getElementById('builder-account-dialog');
  if (!dialog) return;
  const input = dialog.querySelector('input');
  const select = dialog.querySelector('select');
  const button = dialog.querySelector('[data-use]');
  const status = dialog.querySelector('[role=status]');
  const path = '/api/builder/accounts';
  const add = dialog.querySelector('[data-add]');
  const owner = dialog.querySelector('[data-owner]');
  const ownerField = dialog.querySelector('[data-owner-field]');
  async function loadOwners(seq) {
    if (!owner) return;
    ownerField.hidden = true;
    owner.replaceChildren();
    try {
      const response = await fetch('/api/operational-scope', {cache:'no-store'});
      const data = await response.json();
      if (!response.ok || generation !== seq || data.actor?.role !== 'admin' || !Array.isArray(data.users)) return;
      owner.add(new Option('Use approved owner', ''));
      owner.add(new Option('My accounts · ' + data.actor.email, data.actor.email));
      for (const user of data.users) {
        if (user.role === 'buyer' && user.email !== data.actor.email)
          owner.add(new Option(user.name ? user.name + ' · ' + user.email : user.email, user.email));
      }
      ownerField.hidden = false;
    } catch { /* Existing assignment picker remains available. */ }
  }
  if (owner) owner.onchange = () => { ++generation; paint(); };
  let country, rows = [], generation = 0, approval, loaded = false;
  function resetApproval() {
    approval = null;
    add.textContent = '+ Add account';
    add.disabled = !loaded;
  }
  function paint() {
    resetApproval();
    const term = input.value.trim().toLowerCase();
    const filtered = rows.filter(r => r.name.toLowerCase().includes(term));
    select.replaceChildren(...filtered.map(r => new Option(r.name, r.ref)));
    select.selectedIndex = -1;
    button.disabled = true;
    status.textContent = country + ' · ' + filtered.length + ' accounts';
  }
  input.oninput = () => { if (loaded) { ++generation; select.disabled = false; paint(); } };
  dialog.addEventListener('close', () => { ++generation; resetApproval(); });
  add.onclick = async () => {
    if (!loaded || add.disabled) return;
    const query = input.value.trim();
    if (!query) {
      status.textContent = 'Enter an account name or number above, then choose Add account.';
      input.focus();
      return;
    }
    const seq = ++generation;
    const body = {query, country, action: approval ? 'confirm' : 'preview'};
    if (owner && !ownerField.hidden && owner.value) body.owner_choice = owner.value;
    if (owner) owner.disabled = true;
    if (approval) body.ref = approval;
    add.disabled = button.disabled = select.disabled = true;
    input.readOnly = true;
    status.textContent = approval ? 'Registering in Hub…' : 'Checking connected workspaces…';
    try {
      const response = await fetch('/api/builder/onboard', {method:'POST',
        headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)});
      const data = await response.json();
      if (generation !== seq) return;
      resetApproval();
      if (!response.ok) {
        status.textContent = data.detail || 'Could not verify the account. Refresh and try again.';
      } else if (data.existing) {
        select.replaceChildren(new Option(data.existing.name, data.existing.ref));
        select.selectedIndex = 0;
        button.disabled = false;
        status.textContent = 'Already assigned. Use this account without changing its owner.';
      } else if (body.action === 'preview' && data.ref) {
        approval = data.ref;
        select.selectedIndex = -1;
        status.textContent = [data.account_name, data.country, 'Owner ' + data.target,
          'Available to all teams in Builder once confirmed.'].join(' · ');
        add.textContent = 'Confirm and use';
      } else if (data.ok) {
        location.reload();
      }
    } catch {
      if (generation === seq) {
        resetApproval();
        status.textContent = 'Refresh the account list before trying again.';
      }
    } finally {
      if (generation === seq) {
        if (owner) owner.disabled = false;
        input.readOnly = false;
        select.disabled = false;
      }
    }
  };
  select.onchange = () => { resetApproval(); button.disabled = !select.value; };
  window.aclPickBuilderAccount = async name => {
    const seq = ++generation;
    country = name;
    if (owner) {
      owner.disabled = false;
      owner.replaceChildren();
      ownerField.hidden = true;
    }
    loaded = false;
    input.readOnly = select.disabled = false;
    rows = [];
    input.value = '';
    paint();
    status.textContent = 'Loading accounts…';
    dialog.showModal();
    input.focus();
    try {
      const response = await fetch(path, {cache:'no-store'});
      const data = await response.json();
      if (seq !== generation) return;
      if (!response.ok || !Array.isArray(data.accounts)) throw Error();
      if (data.owner_choice === true) await loadOwners(seq);
      if (seq !== generation) return;
      rows = data.accounts;
      loaded = true;
      paint();
    } catch {
      if (seq === generation) status.textContent = 'Could not load assigned accounts. Reopen to retry.';
    }
  };
  button.onclick = async () => {
    const ref = select.value;
    if (!ref || button.disabled) return;
    button.disabled = true;
    status.textContent = 'Preparing account…';
    try {
      const response = await fetch(path, {method:'POST', headers:{'Content-Type':'application/json'},
        body:JSON.stringify({ref, country})});
      if (!response.ok || !(await response.json()).ok) throw Error();
      location.reload();
    } catch {
      status.textContent = 'Could not prepare this assignment. Refresh and try again.';
    }
  };
})();
