(() => {
  const dialog = document.getElementById('builder-account-dialog');
  if (!dialog) return;
  const input = dialog.querySelector('input');
  const select = dialog.querySelector('select');
  const button = dialog.querySelector('[data-use]');
  const status = dialog.querySelector('[role=status]');
  const path = '/api/builder/accounts';
  let country, rows = [], generation = 0;
  function paint() {
    const term = input.value.trim().toLowerCase();
    const filtered = rows.filter(r => r.name.toLowerCase().includes(term));
    select.replaceChildren(...filtered.map(r => new Option(r.name, r.ref)));
    select.selectedIndex = -1;
    button.disabled = true;
    status.textContent = country + ' · ' + filtered.length + ' accounts';
  }
  input.oninput = paint;
  select.onchange = () => { button.disabled = !select.value; };
  window.aclPickBuilderAccount = async name => {
    const seq = ++generation;
    country = name;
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
