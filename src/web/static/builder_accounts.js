(() => {
  const dialog = document.getElementById('builder-account-dialog');
  if (!dialog) return;
  const input = dialog.querySelector('input');
  const select = dialog.querySelector('[aria-label="Assigned accounts"]');
  const button = dialog.querySelector('[data-use]');
  const status = dialog.querySelector('[role=status]');
  const path = '/api/builder/accounts';
  const add = dialog.querySelector('[data-add]');
  let country, rows = [], generation = 0, approval, loaded = false;
  const codes = JSON.parse(document.getElementById('builder-country-codes')?.textContent || '{}');
  const countries = new Map();
  for (const [name, code] of Object.entries(codes)) {
    if (!countries.has(code)) countries.set(code, name.replace(/\b[a-z]/g, c => c.toUpperCase()));
  }
  const picker = document.createElement('select');
  if (countries.size) {
    picker.setAttribute('aria-label', 'Builder country');
    picker.style.cssText = 'width:100%;margin-bottom:12px';
    picker.add(new Option('Choose a country…', ''));
    for (const [code, name] of countries) picker.add(new Option(name + ' · ' + code, name));
    dialog.querySelector('[data-country-field]').append(picker);
    picker.onchange = () => {
      country = picker.value;
      ++generation;
      select.disabled = false;
      paint();
    };
  }
  document.querySelectorAll('[data-builder-connect]').forEach(trigger => {
    trigger.onclick = () => {
      window.cbDrawer?.open();
      const selected = document.querySelector('.cbd-pick-country')?.selectedOptions[0];
      window.aclPickBuilderAccount(selected?.textContent || '');
    };
  });
  function finish(account) {
    try {
      sessionStorage.setItem('cbd-pick-after-connect', JSON.stringify({builderName:country, account, at:Date.now()}));
    } catch { /* Selection is saved server-side even if storage is blocked. */ }
    location.reload();
  }
  function resetApproval() {
    approval = null;
    add.textContent = '+ Add account';
    add.disabled = !loaded || !country;
  }
  function paint() {
    resetApproval();
    const term = input.value.trim().toLowerCase();
    const filtered = rows.filter(r => r.name.toLowerCase().includes(term));
    select.replaceChildren(...filtered.map(r => new Option(r.name, r.ref)));
    select.selectedIndex = -1;
    button.disabled = true;
    status.textContent = !country ? 'Choose a country to start.' : country + ' · ' +
      (filtered.length ? filtered.length + ' accounts' : 'No assigned match. Enter a number or key and choose + Add account.');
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
    const confirmed = approval;
    if (approval) body.ref = approval.ref;
    add.disabled = button.disabled = select.disabled = true;
    picker.disabled = input.readOnly = !!approval;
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
        approval = {ref:data.ref, name:data.account_name};
        select.selectedIndex = -1;
        const meta = data.meta_suffix ? ' · Meta ID ending ' + data.meta_suffix : '';
        status.textContent = [data.account_name + meta, data.country, 'Owner ' + data.target,
          'Available to all teams in Builder once confirmed.'].join(' · ');
        add.textContent = 'Confirm and use';
      } else if (data.ok && confirmed) {
        finish(confirmed.name);
      }
    } catch {
      if (generation === seq) {
        resetApproval();
        status.textContent = 'Refresh the account list before trying again.';
      }
    } finally {
      if (generation === seq) {
        picker.disabled = input.readOnly = false;
        select.disabled = false;
      }
    }
  };
  select.onchange = () => { resetApproval(); button.disabled = !country || !select.value; };
  window.aclPickBuilderAccount = async name => {
    const seq = ++generation;
    country = name || '';
    if (countries.size) {
      country = countries.get(codes[country.toLowerCase()] || country.toUpperCase()) || '';
      picker.value = country;
      picker.disabled = true;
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
      rows = data.accounts;
      picker.disabled = false;
      loaded = true;
      paint();
    } catch {
      if (seq === generation) status.textContent = 'Could not load assigned accounts. Reopen to retry.';
    }
  };
  button.onclick = async () => {
    const ref = select.value;
    if (!ref || button.disabled) return;
    const seq = ++generation;
    const account = select.selectedOptions[0].textContent;
    input.readOnly = picker.disabled = select.disabled = add.disabled = button.disabled = true;
    status.textContent = 'Preparing account…';
    try {
      const response = await fetch(path, {method:'POST', headers:{'Content-Type':'application/json'},
        body:JSON.stringify({ref, country})});
      if (!response.ok || !(await response.json()).ok) throw Error();
      if (generation === seq) finish(account);
    } catch {
      if (generation !== seq) return;
      input.readOnly = picker.disabled = select.disabled = add.disabled = false;
      status.textContent = 'Could not prepare this assignment. Refresh and try again.';
    }
  };
})();
