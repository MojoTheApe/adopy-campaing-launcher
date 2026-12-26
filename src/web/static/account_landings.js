/* Лендинги аккаунта из JCloudFront (ACL-2852): поиск по Variant / пути / URL, выбор до трёх,
   проценты. Поиск и хранение — на сервере (/api/jcloud/landings/search, /api/account-landings);
   токен JCloud в браузер не попадает. Логика процентов тоже на сервере: здесь только отрисовка. */
(function () {
  'use strict';
  var MAX = 3;
  var PREVIEW_DELAY_MS = 400;
  // ACL-2881: `pending` повторяем раз в секунду (JCloud обычно готов за 1–2 с), а не по retry_after_seconds.
  var PENDING_POLL_MS = 1000;

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }
  function postFields(url, fields) {
    var body = new FormData();
    Object.keys(fields).forEach(function (k) { if (fields[k] != null) body.append(k, fields[k]); });
    return fetch(url, {method: 'POST', body: body}).then(function (r) { return r.json(); });
  }

  function init(root) {
    var account = root.getAttribute('data-landings-account') || '';
    var revision = root.getAttribute('data-workspace-revision') || '';
    if (!/^[a-f0-9]{64}$/.test(revision)) revision = '';
    function post(url, fields) {
      if (revision) fields.workspace_revision = revision;
      return postFields(url, fields);
    }
    var list = root.querySelector('[data-landings-list]');
    var openBtn = root.querySelector('[data-landings-open]');
    var statusEl = root.querySelector('[data-landings-status]');
    var search = root.querySelector('[data-landings-search]');
    var query = root.querySelector('[data-landings-query]');
    var results = root.querySelector('[data-landings-results]');
    var preview = root.querySelector('[data-landings-preview]');
    var assetInput = root.querySelector('[data-landings-asset]');
    var assetList = root.querySelector('[data-landings-asset-list]');
    var assetChip = root.querySelector('[data-landings-asset-chip]');
    var assetName = root.querySelector('[data-landings-asset-name]');
    var asset = null;       // выбранный ассет {id, name} или null
    var assetToken = 0;
    var assetTimer = null;
    var chosen = [];
    var token = 0;         // номер поиска: устаревшие ответы и повторы при pending отбрасываются
    // ACL-3110: текст|ассет последнего начатого и не упавшего поиска — повторное «Use landing» с тем же
    // Variant не шлёт второй запрос. Кнопка Search и Enter этим не ограничены.
    var ranFor = null;
    var previewTimer = null;

    function say(text) { statusEl.textContent = text || ''; }

    // ACL-3537: ожидание ответа показывает сама кнопка Search, отдельной строки нет. Узлы кнопки создаются
    // один раз и не пересоздаются между повторами `pending`, поэтому ничего не мигает.
    var go = root.querySelector('[data-landings-go]');
    var goText = go.textContent;
    var spin = el('span', 'cbd-pf-spin');
    spin.setAttribute('aria-hidden', 'true');
    var goLabel = el('span');
    var goTime = el('span');
    goTime.setAttribute('aria-hidden', 'true');   // секунды не читаются вслух
    var live = el('span', 'cb-landing-sr');        // состояние читается один раз при смене
    live.setAttribute('role', 'status');
    root.querySelector('.cb-landings-val').appendChild(live);
    var wait = null;       // {key, since, preparing, clock, retry} — пока ждём ответ

    function paintWait() {
      var label = wait.preparing ? 'Preparing catalog' : 'Searching…';
      var time = '';
      if (wait.preparing) {
        var sec = Math.floor((performance.now() - wait.since) / 1000);
        time = ' ' + Math.floor(sec / 60) + ':' + ('0' + sec % 60).slice(-2);
      }
      if (goLabel.textContent !== label) { goLabel.textContent = label; live.textContent = label; }
      if (goTime.textContent !== time) goTime.textContent = time;
    }
    // Часы не тикают у блока, убранного из документа; следующий ответ `pending` запустит их снова.
    function startClock() {
      var w = wait;
      if (w.clock) return;
      w.clock = setInterval(function () {
        if (!root.isConnected) { clearInterval(w.clock); w.clock = null; return; }
        paintWait();
      }, 200);
    }
    function startWait(key) {
      stopWait();
      wait = {key: key, since: performance.now(), preparing: false, clock: null, retry: null};
      goLabel.textContent = '';
      goTime.textContent = '';
      go.replaceChildren(spin, goLabel, goTime);
      go.setAttribute('aria-busy', 'true');
      paintWait();
    }
    function stopWait() {
      if (!wait) return;
      clearInterval(wait.clock);
      clearTimeout(wait.retry);
      wait = null;
      go.textContent = goText;
      go.removeAttribute('aria-busy');
      live.textContent = '';
    }

    function paintChosen() {
      list.replaceChildren();
      chosen.forEach(function (l) {
        var row = el('div', 'cb-landing-chosen');
        row.appendChild(el('span', 'cb-landing-chosen-name', l.title || ('#' + l.id)));
        row.appendChild(el('span', 'cb-landing-chosen-meta cb-landing-chosen-path', [l.domain, l.path].filter(Boolean).join('')));
        var pct = el('input', 'cb-input cb-landing-pct');
        pct.type = 'number'; pct.min = '0'; pct.max = '100'; pct.value = l.percent == null ? '' : l.percent;
        pct.title = 'Share of traffic, %';
        pct.addEventListener('change', function () { apply({op: 'percent', id: l.id, percent: pct.value}); });
        row.appendChild(pct);
        row.appendChild(el('span', 'cb-landing-chosen-meta', '%'));
        var rm = el('button', 'cb-landing-remove', 'Remove');
        rm.type = 'button';
        rm.addEventListener('click', function () { apply({op: 'remove', id: l.id}); });
        row.appendChild(rm);
        list.appendChild(row);
      });
      var total = chosen.reduce(function (s, l) { return s + (Number(l.percent) || 0); }, 0);
      if (chosen.length > 1 && total !== 100) say('Shares add up to ' + total + '%, not 100%.');
      openBtn.textContent = chosen.length ? '+ Add landing' : 'Pick landing';
      openBtn.hidden = chosen.length >= MAX;
    }

    function apply(fields) {
      fields.account_label = account;
      return post('/api/account-landings', fields).then(function (data) {
        if (data && data.landings) chosen = data.landings;
        say(data && data.ok === false ? (data.message || '') : '');
        paintChosen();
        if (!results.hidden) markChosen();
        return data;
      }).catch(function () { say('Could not save. Try again.'); });
    }

    function isChosen(id) { return chosen.some(function (l) { return String(l.id) === String(id); }); }
    function markChosen() {
      results.querySelectorAll('[data-landing-id]').forEach(function (row) {
        var b = row.querySelector('[data-landing-select]');
        if (!b) return;
        var done = isChosen(row.getAttribute('data-landing-id')) || chosen.length >= MAX;
        b.disabled = done;
        b.textContent = isChosen(row.getAttribute('data-landing-id')) ? 'Added' : 'Select';
      });
    }

    function hidePreview() {
      clearTimeout(previewTimer);
      preview.hidden = true;
      preview.replaceChildren();
    }
    function showPreview(item, anchor) {
      if (!/^https?:\/\//i.test(item.url || '')) return;
      var frame = document.createElement('iframe');
      // Скрипты страницы разрешены (лендинг рендерится на JS). allow-same-origin оставляет лендингу его
      // собственный origin (без него его запросы и хранилище падают, и он показывает страницу ошибки);
      // к ACL доступа нет: origin другой. Переходы верхнего окна, формы и всплывающие окна запрещены.
      frame.setAttribute('sandbox', 'allow-scripts allow-same-origin');
      frame.setAttribute('referrerpolicy', 'no-referrer');
      frame.setAttribute('loading', 'lazy');
      frame.src = item.url;
      preview.replaceChildren(frame);
      preview.hidden = false;
      placePreview(anchor);
    }
    // ACL-2876: окно привязано к окну браузера, а не к блоку: справа от списка, если влезает,
    // иначе слева, иначе у правого края; по вертикали всегда внутри окна.
    function placePreview(anchor) {
      var box = preview.getBoundingClientRect();
      var list = (anchor || results).closest('[data-landings-results]') || results;
      var lr = list.getBoundingClientRect();
      var vw = document.documentElement.clientWidth, vh = document.documentElement.clientHeight, gap = 8;
      var left = lr.right + gap;
      if (left + box.width > vw - gap) left = lr.left - box.width - gap;
      if (left < gap) left = Math.max(gap, vw - box.width - gap);
      var ar = (anchor || list).getBoundingClientRect();
      var top = Math.min(Math.max(gap, ar.top), Math.max(gap, vh - box.height - gap));
      preview.style.left = Math.round(left) + 'px';
      preview.style.top = Math.round(top) + 'px';
    }

    function addRows(items) {
      items.forEach(function (item) {
        var row = el('div', 'cb-landing-row');
        row.setAttribute('data-landing-id', item.id);
        var main = el('div', 'cb-landing-main');
        main.appendChild(el('div', 'cb-landing-title', item.title || ('#' + item.id)));
        var pages = Number(item.count) > 1 ? item.count + ' pages' : '';
        main.appendChild(el('div', 'cb-landing-sub',
          [(item.domain || '') + (item.path || ''), item.template, item.language, item.status, pages].filter(Boolean).join(' · ')));
        row.appendChild(main);
        var open = el('a', 'cb-landing-sub', 'Open ↗');
        open.href = /^https?:\/\//i.test(item.url || '') ? item.url : '#'; open.target = '_blank'; open.rel = 'noopener noreferrer';
        row.appendChild(open);
        var pick = el('button', 'cb-field-save-btn', 'Select');
        pick.type = 'button'; pick.setAttribute('data-landing-select', '');
        pick.addEventListener('click', function () {
          var chosenItem = asset ? Object.assign({}, item, {asset: asset.name}) : item;
          apply({op: 'add', landing: JSON.stringify(chosenItem)}).then(function (data) {
            if (data && data.ok) closeSearch();
          });
        });
        row.appendChild(pick);
        row.addEventListener('mouseenter', function () {
          clearTimeout(previewTimer);
          previewTimer = setTimeout(function () { showPreview(item, row); }, PREVIEW_DELAY_MS);
        });
        row.addEventListener('mouseleave', hidePreview);
        results.appendChild(row);
      });
      markChosen();
    }

    function searchKey() { return (query.value || '').trim() + '|' + (asset ? asset.id : ''); }

    function note(text) {
      results.hidden = false;
      var n = el('div', 'cb-landing-note', text);
      n.setAttribute('data-landing-note', '');
      results.appendChild(n);
    }
    function clearNotes() {
      results.querySelectorAll('[data-landing-note]').forEach(function (n) { n.remove(); });
    }

    // mode/snapshot держат способ поиска и каталог при листании и ожидании `pending`.
    function run(text, page, mode, snapshot, mine, stock) {
      post('/api/jcloud/landings/search', {query: text, page: page, mode: mode, snapshot_id: snapshot, stock_id: stock, account_label: account})
        .then(function (data) {
          if (mine !== token) return;
          if (data && data.ok !== false && data.state === 'pending') {
            wait.preparing = true;
            paintWait();
            startClock();
            wait.retry = setTimeout(function () {
              if (mine === token && !search.hidden) run(text, page, data.searched_as, snapshot, mine, stock);
            }, PENDING_POLL_MS);
            return;
          }
          stopWait();
          clearNotes();
          if (!data || data.ok === false) {
            if (page === 1) ranFor = null;
            note((data && data.message) || 'Search failed. Try again.');
            return;
          }
          results.hidden = false;
          if (page === 1 && !data.items.length) { note('Nothing found.'); return; }
          if (page === 1) {
            // Выдача сгруппирована: total — уникальные конфигурации, matching_landings — все лендинги в них.
            var sum = el('div', 'cb-landing-note', data.total + ' unique configurations · ' + data.matching_landings + ' landings');
            sum.setAttribute('data-landings-summary', '');
            results.appendChild(sum);
          }
          addRows(data.items);
          if (!data.complete) note(data.unclassified_count + ' landings could not be checked.');
          if (data.has_more) {
            var more = el('button', 'cb-field-save-btn cb-landing-secondary', 'Load more');
            more.type = 'button';
            more.setAttribute('data-landing-note', '');
            more.addEventListener('click', function () {
              more.remove();
              startWait(ranFor);
              run(text, page + 1, data.searched_as, data.snapshot_id, mine, stock);
            });
            results.appendChild(more);
          }
        })
        .catch(function (err) {
          if (window.console) console.error('Landing search failed', err);
          if (mine !== token) return;
          if (page === 1) ranFor = null;
          stopWait();
          clearNotes();
          note('Search failed. Try again.');
        });
    }

    function doSearch() {
      var text = (query.value || '').trim();
      var key = searchKey();
      // Тот же текст и ассет уже ищутся — второй поиск не начинаем.
      if (wait && wait.key === key) return;
      token += 1;
      stopWait();
      results.replaceChildren();
      results.hidden = true;
      hidePreview();
      if (!text && !asset) { ranFor = null; return; }
      ranFor = key;
      startWait(key);
      run(text, 1, null, null, token, asset ? asset.id : null);
    }

    // Фильтр «Asset»: подсказки по началу названия (сток JCloudFront), выбранный ассет — чип.
    function pickAsset(stock) {
      asset = stock;
      assetList.hidden = true; assetList.replaceChildren();
      assetInput.value = '';
      assetInput.hidden = !!stock;
      assetChip.hidden = !stock;
      assetName.textContent = stock ? stock.name : '';
      if (stock) doSearch();
    }
    function suggestAssets() {
      var text = (assetInput.value || '').trim();
      assetToken += 1;
      var mineA = assetToken;
      if (text.length < 2) { assetList.hidden = true; assetList.replaceChildren(); return; }
      post('/api/jcloud/stocks/search', {query: text, account_label: account}).then(function (data) {
        if (mineA !== assetToken) return;
        assetList.replaceChildren();
        assetList.hidden = false;
        var stocks = (data && data.ok !== false && data.stocks) || [];
        if (!stocks.length) {
          assetList.appendChild(el('div', 'cb-landing-note', data && data.ok === false ? data.message : 'No such asset.'));
          return;
        }
        stocks.forEach(function (s) {
          var b = el('button', 'cb-landing-row cb-landing-asset-option', s.name);
          b.type = 'button';
          b.setAttribute('data-asset-id', s.id);
          b.addEventListener('click', function () { pickAsset(s); });
          assetList.appendChild(b);
        });
      }).catch(function () { if (mineA === assetToken) { assetList.hidden = true; } });
    }

    // Выбранные лендинги читаем один раз и только когда блок аккаунта виден: свёрнутые блоки
    // не создают запросов при загрузке страницы.
    var loaded = false;
    function load() {
      if (loaded) return;
      loaded = true;
      post('/api/account-landings', {account_label: account, op: 'get'})
        .then(function (data) { chosen = (data && data.landings) || []; paintChosen(); })
        .catch(function () { loaded = false; paintChosen(); });
    }

    function openSearch(prefill) {
      load();
      var wasOpen = !search.hidden;
      search.hidden = false;
      var text = prefill == null ? null : String(prefill).trim();
      // ACL-3110: тот же Variant, поиск уже открыт и идёт или показал ответ — второй запрос не нужен.
      var same = text != null && wasOpen && (query.value || '').trim() === text &&
        ranFor === text + '|' + (asset ? asset.id : '');
      if (prefill != null && !same) query.value = prefill;
      query.focus();
      if (prefill && !same) doSearch();
    }
    function closeSearch() {
      token += 1;
      stopWait();
      ranFor = null;
      assetToken += 1;
      assetList.hidden = true;
      search.hidden = true;
      results.hidden = true;
      results.replaceChildren();
      hidePreview();
    }

    openBtn.addEventListener('click', function () { openSearch(); });
    go.addEventListener('click', doSearch);
    root.querySelector('[data-landings-close]').addEventListener('click', closeSearch);
    query.addEventListener('keydown', function (e) { if (e.key === 'Enter') { e.preventDefault(); doSearch(); } });
    assetInput.addEventListener('input', function () {
      clearTimeout(assetTimer);
      assetTimer = setTimeout(suggestAssets, 250);
    });
    root.querySelector('[data-landings-asset-clear]').addEventListener('click', function () {
      pickAsset(null);
      doSearch();
      assetInput.focus();
    });
    root._landingsOpen = openSearch;

    paintChosen();
    if (typeof IntersectionObserver === 'function') {
      var seen = new IntersectionObserver(function (entries) {
        if (entries.some(function (e) { return e.isIntersecting; })) { seen.disconnect(); load(); }
      });
      seen.observe(root);
    } else {
      load();
    }
  }

  // Для кнопки «Use landing» в статистике: открыть выбор у аккаунта и сразу найти Variant.
  window.cbUseLanding = function (account, variant) {
    var roots = document.querySelectorAll('.cb-landings');
    for (var i = 0; i < roots.length; i++) {
      if (roots[i].getAttribute('data-landings-account') === account && roots[i]._landingsOpen) {
        roots[i]._landingsOpen(variant);
        return true;
      }
    }
    return false;
  };

  // ACL-3110: короткая неблокирующая подсказка внизу экрана (без alert): что открыть, чтобы «Use landing» сработал.
  var noteTimer = null;
  function useNote(text) {
    var n = document.querySelector('.cb-landing-use-note');
    if (!n) {
      n = el('div', 'cb-landing-use-note');
      n.setAttribute('role', 'status');
      n.setAttribute('aria-live', 'polite');
      n.style.cssText = 'position:fixed;left:50%;bottom:1.5rem;transform:translateX(-50%);z-index:10000;pointer-events:none;' +
        'max-width:min(40rem,90vw);padding:0.6rem 1rem;border-radius:8px;background:#1f2937;color:#fff;' +
        'font-size:0.9rem;box-shadow:0 4px 16px rgba(0,0,0,0.25)';
      document.body.appendChild(n);
    }
    n.textContent = text;
    n.hidden = false;
    clearTimeout(noteTimer);
    noteTimer = setTimeout(function () { n.hidden = true; }, 8000);
  }
  function hideUseNote() {
    clearTimeout(noteTimer);
    var n = document.querySelector('.cb-landing-use-note');
    if (n) n.hidden = true;
  }
  function countryLabel(cid) {
    var sel = window.CSS && CSS.escape ? CSS.escape(String(cid)) : String(cid).replace(/[^\w-]/g, '');
    var btn = document.querySelector('.sidebar-country-btn[data-country="' + sel + '"]');
    var name = btn ? (btn.textContent || '').trim() : '';
    return name || cid;
  }

  // «Use landing» в таблице Landings статистики страны (ACL-3110): выбор лендинга открывается у аккаунта
  // кампании, открытой сейчас в ящике билдера (cbTree.active(), ACL-1799), — в её же форме, не по имени
  // аккаунта. Нет открытой кампании этой страны — подсказка; другой аккаунт молча не берём.
  window.cbUseLandingFromStats = function (country, variant) {
    var openFirst = 'Open a ' + countryLabel(country) + " campaign in the builder first. Use landing searches for that campaign's account.";
    // ACL-2672: у ещё не построенного билдера страны нет открытых кампаний — ensure() не нужен.
    var lazy = window.aclBuilderLazy;
    if (lazy && typeof lazy.isLazy === 'function' && lazy.isLazy(country)) { useNote(openFirst); return false; }
    var tree = window.cbTree;
    var act = null;
    try {
      act = tree && typeof tree.active === 'function' ? tree.active() : null;
    } catch (e) {
      if (window.console) console.error('Use landing: the builder could not report the open campaign', e);
      useNote('The builder could not report the open campaign. Reload the page and try again.');
      return false;
    }
    if (!act) { useNote(openFirst); return false; }
    if (act.country !== country) {
      useNote('The builder has a ' + (act.countryName || act.country) + ' campaign open. Open a ' +
        countryLabel(country) + ' campaign, then press Use landing again.');
      return false;
    }
    var form = act.slot && act.slot.closest ? act.slot.closest('form.open-account-form') : null;
    var root = form ? form.querySelector('.cb-landings') : null;
    if (!root || !root._landingsOpen) { useNote('The landing picker is not available for ' + (act.account || 'this account') + '.'); return false; }
    if (window.cbDrawer && typeof window.cbDrawer.open === 'function') window.cbDrawer.open();
    // Блок Account виден только на уровне кампании (на ad set / ad он скрыт CSS ящика).
    try {
      if (typeof tree.level === 'function' && typeof tree.setLevel === 'function' && tree.level() !== 'campaign') {
        tree.setLevel('campaign');
      }
    } catch (e) {
      // уровень — только вид; поиск всё равно открываем, причину пишем в консоль
      if (window.console) console.warn('Use landing: could not switch the builder to the campaign level', e);
    }
    var pre = root.closest('.cb-preflight');
    if (pre) pre.classList.remove('cb-preflight-collapsed');
    hideUseNote();
    root._landingsOpen(variant);
    if (!root.getClientRects().length) useNote('Turn off «names only» in the builder to see the landing picker.');
    else root.scrollIntoView({block: 'center'});
    return true;
  };

  document.querySelectorAll('.cb-landings').forEach(init);
  // ACL-2672: блоки Landings страны, билдер которой построен после загрузки.
  document.addEventListener('acl:builder-hydrated', function () {
    document.querySelectorAll('.cb-landings').forEach(function (root) { if (!root._landingsOpen) init(root); });
  });
}());
