/* ACL-3316: campaign bidding fields, using the builder's existing form/state lifecycle. */
(function () {
  'use strict';
  var AUTO = 'LOWEST_COST_WITHOUT_CAP', CAP = 'COST_CAP';
  function field(slot, suffix) { return slot.querySelector('[name="camp_' + slot.dataset.idx + '_' + suffix + '"]'); }
  function sync(slot) {
    if (!slot) return;
    var choice = field(slot, 'bid_strategy'), amount = field(slot, 'target_cpa');
    if (!choice || !amount) return;
    var cap = choice.value === CAP;
    slot.querySelectorAll('[data-cpa-only]').forEach(function (el) { if (el.hidden !== !cap) el.hidden = !cap; });
    if (amount.disabled !== !cap) amount.disabled = !cap;
    if (amount.required !== cap) amount.required = cap;
    if (!cap) amount.value = '';
    var valid = !cap || (Number.isFinite(Number(amount.value)) && Number(amount.value) > 0 && Number(amount.value) <= 1000000000);
    amount.setCustomValidity(valid ? '' : 'Enter a positive Target CPA (up to 1,000,000,000).');
    if (amount.getAttribute('aria-invalid') !== String(!valid)) amount.setAttribute('aria-invalid', String(!valid));
    var err = slot.querySelector('[data-cpa-error]');
    if (err) {
      var message = valid ? '' : 'Enter a positive Target CPA.';
      if (err.textContent !== message) err.textContent = message;
      if (err.hidden !== valid) err.hidden = valid;
    }
    var row = slot.closest('.cb-acc-row');
    var form = slot.closest('form'), accountField = form && form.querySelector('[name="account_label"]');
    var account = row ? row.dataset.accLabel : (accountField ? accountField.value : '');
    var facts = window.builderAccountFacts ? window.builderAccountFacts(account) : {};
    var unit = slot.querySelector('[data-cpa-currency]');
    var text = (facts && facts.currency ? facts.currency : 'Account currency') + ' / lead';
    if (unit && unit.textContent !== text) unit.textContent = text;
  }
  function html(idx) {
    return '<span class="cb-label">Bid strategy</span><div>'
      + '<select class="cb-input" name="camp_' + idx + '_bid_strategy" aria-label="Bid strategy" onchange="cbBidStrategy.sync(this.closest(\'.cb-slot\'))">'
      + '<option value="' + AUTO + '">Highest volume</option><option value="' + CAP + '">Target CPA</option></select></div>'
      + '<span class="cb-label" data-cpa-only hidden>Target CPA</span><div data-cpa-only hidden>'
      + '<input class="cb-input" type="number" name="camp_' + idx + '_target_cpa" min="0.01" max="1000000000" step="any" aria-label="Target CPA" disabled oninput="cbBidStrategy.sync(this.closest(\'.cb-slot\'))">'
      + '<div class="cb-lt-note"><span data-cpa-currency>Account currency / lead</span> · Cost per result goal · All ad sets</div>'
      + '<div class="cb-lt-err" data-cpa-error role="alert" hidden></div></div>';
  }
  function lines(slot, api) {
    var choice = field(slot, 'bid_strategy'), amount = field(slot, 'target_cpa');
    if (!choice || choice.value === AUTO) return [];
    var n = amount ? Number(amount.value) : 0;
    var error = choice.value !== CAP ? 'Choose Highest volume or Target CPA'
      : !api ? 'Target CPA requires the API backend'
      : !Number.isFinite(n) || n <= 0 || n > 1000000000 ? 'Enter a positive Target CPA' : '';
    if (!error) return [];
    return [{ rule: 'target_cpa', label: error, hint: '', status: 'error', detail: '', ads: [], sets: [],
      field: {sel: choice.value === CAP ? '[name$="_target_cpa"]' : '[name$="_bid_strategy"]', level: 'campaign'}, side: 'client', severity: 'error', topic: 'budget' }];
  }
  window.cbBidStrategy = { html: html, sync: sync, lines: lines };
})();
