/* ACL-2899: аккаунты юзера с хаба. Только по событиям: открытие страницы и возврат вкладки.
   Без таймеров. Ответ тихий; единственное, что видит человек, это один раз на машину
   предложение войти в Google заново (старый токен без прав на email). «Один раз» помнит
   сервер дешборда (j.prompt), а не вкладка. */
(function () {
  'use strict';
  if (window.__aclUserAccountsSync) return;  // сохранённая страница и свежая оба подключают файл
  window.__aclUserAccountsSync = true;
  var busy = false;

  // Ревью ACL-2899: сравнение периодов (compare= в адресе) — режим только для просмотра,
  // синхронизация пишет в карту, поэтому там не запускается. Обычное открытие догонит.
  function readOnlyView() {
    try { return new URLSearchParams(location.search).has('compare'); } catch (e) { return false; }
  }

  // ACL-3514: на сайте Home показывает новые аккаунты на месте. Сервер отдаёт отметку состояния аккаунтов; если она не
  // та, что у страницы, карта перечитывается. Пока человек что-то вводит на карте, её не трогаем: перерисуем при
  // следующем возврате на вкладку.
  var latest = '', drawing = false, retries = 0;
  function editing() {
    var slot = document.getElementById('amap-slot'), on = document.activeElement;
    if (!slot) return true;
    if (on && slot.contains(on) && /^(INPUT|TEXTAREA|SELECT)$/.test(on.tagName)) return true;
    return Array.prototype.some.call(slot.querySelectorAll('input, textarea, select'), function (el) {
      // Этот текст перерисовка переносит сама; две галочки — запомненные настройки вида, их ставит скрипт.
      if (el.id === 'ual-text' || el.type === 'hidden' || /amap-avail-show-inactive|warm-auto-reopen/.test(el.className)) return false;
      if (el.tagName === 'SELECT') {
        var o = el.options[el.selectedIndex];
        return /amap-known/.test(el.className) || el.id === 'amap-new-country-acc' ? !!(o && el.selectedIndex > 0 && !o.defaultSelected) : false;
      }
      return el.type === 'checkbox' || el.type === 'radio' ? el.checked !== el.defaultChecked : el.value !== el.defaultValue;
    });
  }
  function redrawHome() {
    if (!window.ACL_WEB || drawing || !latest || latest === window.ACL_ACCOUNTS_REVISION) return;
    if (typeof window.aclRefreshHomeMap !== 'function' || editing()) return;
    drawing = true;
    Promise.resolve(window.aclRefreshHomeMap(editing))
      .then(function (done) { if (done) window.ACL_ACCOUNTS_REVISION = done; }, function () {})
      .then(function () { drawing = false; });
  }

  // ACL-3603: the older version's files cannot be copied, or some accounts still wait for the Hub. One line says so;
  // the next answer without it takes the line away.
  function notKept(text) {
    var line = document.getElementById('acl-not-kept');
    if (!text) { if (line) line.remove(); return; }
    if (!line) {
      line = document.createElement('div');
      line.id = 'acl-not-kept';
      line.setAttribute('role', 'status');
      line.style.cssText = 'position:fixed;left:50%;bottom:1rem;transform:translateX(-50%);z-index:9000;'
        + 'max-width:calc(100vw - 2rem);padding:.5rem .8rem;border:1px solid var(--border);border-radius:8px;'
        + 'background:var(--bg-elev,#fff);color:var(--text);font-size:var(--adopy-text-sm)';
      document.body.appendChild(line);
    }
    line.textContent = text;
  }

  function sync() {
    if (busy || readOnlyView()) return;
    busy = true;
    fetch('/api/user-accounts/sync', { method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' }, body: '{}' })
      .then(function (r) { return r.json(); })
      .then(function (j) {
        if (!j) return;
        if (j.status !== 'busy') notKept(j.status === 'signin_required' ? '' : j.message);
        if (j.status === 'signin_required' && j.prompt && window.aclConnections) window.aclConnections.open();
        // ACL-3603: в другой вкладке вошёл другой человек (или вышли): эта страница показывает не его аккаунты.
        if (typeof j.person === 'string' && window.ACL_BUILDER_BUYER
            && j.person !== (window.ACL_BUILDER_BUYER.person || '')) {
          if (window.aclPersonChanged) window.aclPersonChanged(false); else location.reload();
          return;
        }
        latest = j.revision || '';
        redrawHome();
        // Сервер ещё получает назначения для этой страницы: спросить ещё раз, недолго.
        if (window.ACL_WEB && j.status === 'busy' && retries < 5) { retries += 1; setTimeout(sync, 3000); }
        // Карта изменилась: если открыта вкладка Accounts, пусть перечитает себя на месте, без перезагрузки страницы
        if (j.changed && location.hash === '#accounts') {
          document.dispatchEvent(new CustomEvent('acl:viewchange', { detail: { view: 'accounts' } }));
        }
      })
      .catch(function () { /* тихо: офлайн или хаб недоступен */ })
      .then(function () { busy = false; });
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', sync);
  else sync();
  document.addEventListener('visibilitychange', function () { if (document.visibilityState === 'visible') sync(); });
})();
