"""Токен Ads Manager остаётся во вкладке, и мы НИЧЕГО на странице не оборачиваем.

Решение владельца и координатора (ревью r8): после случая с разлогином на 5265
обёртки `fetch`/XHR убраны вовсе. Патч этих функций — самый правдоподобный
способ потревожить проверки целостности Facebook, поэтому его больше нет.

Как это работает
----------------
1. Помощник живёт в ОТДЕЛЬНОМ мире нашей вкладки (`Page.createIsolatedWorld`
   + `Runtime.evaluate` с `contextId`): скрипты страницы его не видят, в
   главном мире не появляется ни одного свойства. DOM и таймлайн у миров
   общие, поэтому помощник читает то, что страница УЖЕ сделала.
2. Токен берётся без единого запроса и без обёрток:
   - из адресов `performance.getEntriesByType('resource')` — Ads Manager уже
     сходил на Graph, и в адресе такого запроса бывает `access_token=` (имя
     ресурса в Resource Timing содержит строку запроса целиком);
   - из встроенного HTML и текста инлайновых скриптов (`"accessToken":"EAA…"`).
   Токен остаётся в замыкании отдельного мира.
3. Python шлёт помощнику только описание запроса `{method, path, params}`.
   Помощник сам добавляет токен, зовёт `fetch()` ИЗ ОТДЕЛЬНОГО МИРА (у него
   источник страницы, те же куки) и возвращает JSON ответа (токены вырезаны) и
   выбранные заголовки лимитов. `fetch` отдельного мира — родной, мимо любых
   обёрток самой страницы.

Токен НИКОГДА не возвращается в Python: ни значением, ни в исключении, ни в
логе. Python видит только `has_token: true/false` и откуда он взят. Помощник
принимает обычные чтения GET без `method`/`_method`/`batch`/`suppress_http_code`/
`access_token` в параметрах, и не идёт по перенаправлениям. Python проверяет то
же до вызова.

ACL-2105: отдельный validatePage строит только фиксированный no-creation creative
с validate_only для закреплённого кабинета. Он не включает обычные POST; токен и
параметры выбора validate_only остаются внутри того же защищённого помощника.

Переснять токен (ошибка 190) — перезагрузить вкладку: новый документ, новый
отдельный мир, нового помощника Python создаёт заново (`InPageGraph.reacquire`).
"""
from __future__ import annotations

import json
import re
import secrets
import sys
import time
import urllib.parse
from contextlib import contextmanager
from typing import Any, Callable

from src.fb_api.cdp import (CdpError, CdpTimeout, PageError, StaleContextError,
                            SessionLostError, PageIdentityError, host_and_path)
from src.fb_api.graph import (LOCK_FIRST_SEGMENTS, LOCK_HOSTS, LOCK_LOCALE_HOST_RE, Checkpoint, GraphStop, LoggedOut, PageFailed,
                              PageUnresponsive, classify_stop_url, stop_signal)
from src.fb_api.telemetry import strip_tokens

ADS_MANAGER_URL = "https://adsmanager.facebook.com/adsmanager/manage/campaigns?act={act}"

#: Ключи, которыми Graph подменяет глагол или пакует запросы; токен — только у
#: страницы. Тот же список стоит в помощнике (`FORBIDDEN`).
FORBIDDEN_PARAMS = frozenset({"method", "_method", "batch", "suppress_http_code", "access_token"})
#: Имя параметра — только ASCII-буквы, цифры и `_` (тот же `KEY_RE` в помощнике):
#: пробелы, управляющие символы, `[]`, полноширинные буквы не проходят, и
#: сервер не нормализует их в запретное имя.
PARAM_KEY_RE = re.compile(r"[A-Za-z0-9_]+", re.ASCII)

#: Куда идёт наш вызов: 'captured' — хост Graph, которым ходил сам Ads Manager
#: (например, adsmanager-graph.facebook.com), 'public' — graph.facebook.com.
GRAPH_HOST_MODES = frozenset({"captured", "public"})
#: Режим куки: 'captured' — как у запроса Ads Manager (по адресу его не узнать,
#: поэтому по умолчанию 'include': Graph и Ads Manager на одном facebook.com).
CREDENTIAL_MODES = frozenset({"captured", "include", "omit"})

#: Помощник ОТДЕЛЬНОГО мира. `__NAME__` — имя свойства `globalThis` (со
#: случайным хвостом). Ничего на странице не оборачивает; `fetch` зовёт только
#: по явному `call()`.
_HELPER_JS = r"""
(() => {
  const NAME = __NAME__;
  // ACL-1761: политика записи (null — только чтение). Вшита при установке,
  // страница её не видит и не меняет.
  const WRITE = __WRITE__;
  // ACL-2639: the patterns that validate the upload page's values. Separate from the write policy ON PURPOSE: the
  // read-only helper of a capture tab (light mode) has no write policy, yet it must find and pass the values on.
  const UPLOAD = __UPLOAD__;
  // ACL-2105: separate no-creation capability, pinned to the navigated account.
  const VALIDATE_ACT = __VALIDATE_ACT__;
  const g = (typeof globalThis !== 'undefined') ? globalThis : self;
  if (g[NAME]) return;

  const TOKEN_RE = /^EAA[A-Za-z0-9]{20,}$/;
  const TOKEN_ANY = /EAA[A-Za-z0-9]{20,}/g;
  // Хост Graph — только graph.facebook.com или <слово>-graph.facebook.com
  // (adsmanager-graph); якорь на начале нормализованного адреса, сразу за
  // хостом — `/` (ни порта, ни userinfo, ни поддоменов, ни http:). Ревью r5.
  const GRAPH_RE = /^https:\/\/((?:[a-z0-9]+-)?graph\.facebook\.com)(?:\/(v\d+\.\d+))?(?:\/|$)/i;
  const PARAM_RE = /((?:access_token|fb_dtsg(?:_ag)?)(?:=|%3D|\\u003d))[^&"'\s\\]+/gi;
  const HEADERS = ['x-business-use-case-usage', 'x-ad-account-usage', 'x-app-usage',
                   'x-fb-ads-insights-throttle'];
  const FORBIDDEN = ['method', '_method', 'batch', 'suppress_http_code', 'access_token'];
  const KEY_RE = /^[A-Za-z0-9_]+$/;

  let token = null;
  let source = '';
  let host = 'graph.facebook.com';
  let version = '';
  let retired = false;
  let amRequest = null;
  // ACL-2639: the upload page's session values (a secret: never logged, never returned, masked in every answer):
  // `async_get_token` of DTSGInitData and the resumable service of AdsVideoUploadConfig.
  let dtsgAg = '';
  let rsvc = null;

  // Разобрать адрес Graph: если в строке запроса есть access_token — это он.
  function consider(url) {
    if (token || retired) return;
    let u;
    try { u = new URL(String(url), location.href); } catch (e) { return; }
    const m = GRAPH_RE.exec(u.href);
    if (!m) return;
    let t = null;
    try { t = u.searchParams.get('access_token'); } catch (e) { t = null; }
    if (t && TOKEN_RE.test(t)) {
      token = t; host = m[1].toLowerCase(); version = m[2] || ''; source = 'resource_timing';
      let keys = [];
      try {
        u.searchParams.forEach((v, k) => { if (k !== 'access_token' && KEY_RE.test(k)) keys.push(k); });
      } catch (e) { keys = []; }
      amRequest = { via: 'resource_timing', method: 'GET', credentials: 'include',
                    path: u.pathname.slice(0, 120), params: keys.sort().slice(0, 40) };
    }
  }

  // Дешёвый опрос (ревью r9-2): только Resource Timing, без сериализации DOM.
  function scanFast() {
    if (token || retired) return;
    try {
      const entries = performance.getEntriesByType('resource');
      for (let i = 0; i < entries.length; i++) { consider(entries[i].name); if (token) return; }
    } catch (e) {}
  }

  // Полный поиск (только в финальном probe): HTML и инлайновые скрипты. Токен
  // берём лишь из контекста ключа `"accessToken":"EAA…"` — голый /(EAA…)/
  // убран (ревью r9-2, O5): он мог подхватить не тот токен и стоил перезагрузки.
  function scanHtml() {
    if (token || retired) return;
    const KEY = /"accessToken"\s*:\s*"(EAA[A-Za-z0-9]{20,})"/;
    try {
      const html = document.documentElement ? document.documentElement.innerHTML : '';
      const m = KEY.exec(html);
      if (m && TOKEN_RE.test(m[1])) { token = m[1]; source = 'html'; return; }
    } catch (e) {}
    try {
      for (const s of document.scripts) {
        if (s.src) continue;
        const m = KEY.exec(s.textContent || '');
        if (m && TOKEN_RE.test(m[1])) { token = m[1]; source = 'html'; return; }
      }
    } catch (e) {}
  }

  // ACL-2639: the Ads Manager upload values from the page's inline scripts (only on the full Ads Manager page; a light
  // or clean tab gets them by the hand-over). Validated here with the policy's own patterns.
  function rsvcOk(name, domain) {
    const U = UPLOAD;
    return !!U && typeof name === 'string' && new RegExp(U.name_re).test(name) && domain === U.domain;
  }
  function dtsgOk(v) {
    const U = UPLOAD;
    return !!U && typeof v === 'string' && new RegExp(U.dtsg_re).test(v);
  }
  function scanUpload() {
    if ((dtsgAg && rsvc) || retired || !UPLOAD) return;
    try {
      for (const sc of document.scripts) {
        if (sc.src) continue;
        const t = sc.textContent || '';
        if (t.length < 20 || t.length > 3000000) continue;
        let m;
        if (!dtsgAg && (m = /\["DTSGInitData",\[\],\{"token":"[^"]*","async_get_token":"([^"]{20,100})"/.exec(t)) && dtsgOk(m[1])) dtsgAg = m[1];
        if (!rsvc) {
          const at = t.indexOf('["AdsVideoUploadConfig",[],{');
          if (at >= 0) {
            const part = t.slice(at, at + 8000);
            const n = /"resumable_service_name":"([^"]{1,60})"/.exec(part);
            const d = /"resumable_service_domain":"([^"]{1,60})"/.exec(part);
            if (n && d && rsvcOk(n[1], d[1])) rsvc = { name: n[1], domain: d[1] };
          }
        }
        if (dtsgAg && rsvc) return;
      }
    } catch (e) {}
  }

  // ACL-3106: the lock rule of graph.classify_stop_url, from the same Python table: a lock page only by its FIRST
  // path segment (/hacked-protection except its /details notice, ACL-3068) and only on a lock host. A settings page
  // that mentions two_factor (Accounts Center, 2FA setup) is not a lock.
  const LOCK_HOSTS = __LOCK_HOSTS__;
  const LOCK_FIRST = __LOCK_FIRST__;
  const LOCK_LOCALE = new RegExp(__LOCK_LOCALE__);
  function lockPage(h, p) {
    const host = String(h).toLowerCase().replace(/\.$/, '');
    if (LOCK_HOSTS.indexOf(host) < 0 && !LOCK_LOCALE.test(host)) return false;
    const segs = String(p).toLowerCase().split('/').filter(function (s) { return s; });
    const first = segs[0] || '';
    return LOCK_FIRST.indexOf(first) >= 0 || (first === 'hacked-protection' && (segs[1] || '') !== 'details');
  }
  function state() {
    scanFast();
    const h = location.hostname || '';
    const p = location.pathname || '';
    let kind = 'other';
    const am = /(^|\.)adsmanager\.facebook\.com$/i.test(h) || p.indexOf('/adsmanager') === 0;
    // ACL-3106: a password field inside a dialog on the Ads Manager host is a re-enter-password prompt, not a logout.
    // Only that host: a "log in to continue" dialog on www.facebook.com (even under /adsmanager) is still a logout.
    const amHost = /^adsmanager\.facebook\.com$/i.test(h);
    const pass = document.querySelector('input[name="pass"]');
    const passLogin = !!pass && !(amHost && typeof pass.closest === 'function' && !!pass.closest('[role="dialog"]'));
    if (lockPage(h, p)) kind = 'checkpoint';
    else if (/\/login(\.php)?(\/|$)/i.test(p) || /^\/recover(\/|$)/i.test(p) || passLogin) kind = 'login';
    else if (am) kind = 'ads_manager';
    // ACL-2344: the light work tab is on the Ads Manager host but the app is NOT open there
    const light = kind === 'ads_manager' && /^adsmanager\.facebook\.com$/i.test(h) && p === '/__acl_work';
    return { kind: kind, light: light, host: h, path: p.slice(0, 120), ready_state: document.readyState,
             has_token: !!token, source: source, version: version, retired: retired,
             graph_host: host, credentials: credentialsFor('captured'), am_request: amRequest };
  }

  function clean(text) {
    let out = String(text);
    if (token) out = out.split(token).join('<token>');
    if (dtsgAg) {
      out = out.split(dtsgAg).join('<hidden>');
      try { out = out.split(encodeURIComponent(dtsgAg)).join('<hidden>'); } catch (e) {}
    }
    return out.replace(PARAM_RE, '$1<hidden>').replace(TOKEN_ANY, '<token>');
  }

  function credentialsFor(mode) {
    if (mode === 'include' || mode === 'omit') return mode;
    return 'include';  // адрес не говорит о куки; Graph и Ads Manager — один сайт
  }

  // ── ACL-1761: запись (только при вшитой политике) ──
  // Файл копится здесь кусками (без сети, можно повторять), потом уходит ОДНИМ
  // POST. Ни токен, ни файл наружу не возвращаются.
  const staged = {};
  const STAGE_MAX = 200 * 1024 * 1024;
  function stagedBytes() {
    let n = 0;
    for (const k of Object.keys(staged)) for (const c of staged[k]) n += c.length;
    return n;
  }
  function stage(id, b64) {
    if (!WRITE || retired) return { error: 'read_only' };
    if (!/^[a-z0-9_]{1,40}$/.test(String(id))) return { error: 'bad_stage' };
    let bin;
    try { bin = atob(String(b64)); } catch (e) { return { error: 'bad_stage' }; }
    if (stagedBytes() + bin.length > STAGE_MAX) return { error: 'too_large' };
    const arr = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
    (staged[id] = staged[id] || []).push(arr);
    let total = 0;
    for (const c of staged[id]) total += c.length;
    return { ok: true, bytes: total };
  }
  function unstage(id) { delete staged[String(id)]; return true; }

  // Вложенные строки — обычный текст (ревью R2-B1): разбираются только
  // JSON-ключи верхнего уровня, в `write()` до проверок.
  function statusOk(value, depth) {
    depth = depth || 0;
    if (Array.isArray(value)) { for (const v of value) if (!statusOk(v, depth + 1)) return false; return true; }
    if (value && typeof value === 'object') {
      for (const k of Object.keys(value)) {
        const low = String(k).toLowerCase();
        if (WRITE.forbidden.indexOf(low) >= 0) return false;
        // Ревью R6: degrees_of_freedom_spec — только на верхнем уровне креатива.
        if ((low === 'degrees_of_freedom_spec' || low === WRITE.multi_ads_key
             || low === WRITE.asset_feed.key) && depth > 0) return false;
        if (WRITE.opt_out_keys.indexOf(low) >= 0) { if (value[k] !== 'OPT_OUT') return false; }
        else if (low.indexOf('status') >= 0 && value[k] !== 'PAUSED') return false;
        if (!statusOk(value[k], depth + 1)) return false;
      }
    }
    return true;
  }

  // ACL-1896: зеркало write_policy._check_instagram — одно числовое поле, прямой ключ object_story_spec.
  function isObj(v) { return v !== null && typeof v === 'object' && !Array.isArray(v); }
  function IGK() { return (WRITE.instagram || {}).key || 'instagram_user_id'; }
  function countKey(v, key) {
    if (Array.isArray(v)) return v.reduce((n, x) => n + countKey(x, key), 0);
    if (isObj(v)) return Object.keys(v).reduce((n, k) => n + (k === key ? 1 : 0) + countKey(v[k], key), 0);
    return 0;
  }
  function instagramOk(edge, checked) {
    const key = IGK();
    const seen = countKey(checked, key);
    if (!seen) return true;
    const story = edge === 'adcreatives' ? checked.object_story_spec : null;
    if (seen !== 1 || !isObj(story) || !(key in story)) return false;
    return typeof story[key] === 'string' && new RegExp((WRITE.instagram || {}).id_re || '^$').test(story[key]);
  }


  // ACL-1891: зеркало write_policy._check_upload - фазы загрузки видео кусками.
  function digitsOf(v) {
    const U = WRITE.upload;
    if (typeof v === 'number') return (Number.isSafeInteger(v) && v >= 0) ? v : null;
    if (typeof v === 'string' && new RegExp(U.number_re).test(v)) return Number(v);
    return null;
  }
  function uploadOk(params, spec) {
    const U = WRITE.upload;
    if (!U) return 'upload';
    const phase = params.upload_phase;
    if (typeof phase !== 'string' || U.phases.indexOf(phase) < 0) return 'upload_phase';
    const allowed = U.keys[phase];
    for (const k of Object.keys(params)) if (allowed.indexOf(k) < 0) return 'upload_key';
    if ('waterfall_id' in params && !(typeof params.waterfall_id === 'string' && /^[0-9a-f]{32}$/.test(params.waterfall_id))) return 'upload_waterfall';
    if (phase === 'start') {
      const n = digitsOf(params.file_size);
      if (!n || n > U.file_max) return 'upload_size';
    } else {
      const sid = params.upload_session_id;
      if (typeof sid !== 'string' || !new RegExp(U.id_re).test(sid)) return 'upload_session';
    }
    if (phase === 'transfer') {
      const off = digitsOf(params.start_offset);
      if (off === null || off >= U.file_max) return 'upload_offset';
    }
    if (phase === 'finish') {
      for (const k of ['title', 'name']) {
        if (k in params && !(typeof params[k] === 'string' && params[k].length > 0 && params[k].length <= 200)) return 'upload_text';
      }
    }
    const fk = Object.keys(spec.files || {});
    if (phase === 'transfer') { if (fk.length !== 1 || fk[0] !== U.chunk_field) return 'file'; }
    else if (fk.length) return 'file';
    if (spec.source !== undefined && phase !== 'transfer') return 'source';
    return null;
  }
  // ACL-2639: the Ads Manager file-API upload (mirror of write_policy._check_file_api): closed keys per phase, exact values.
  function fileApiMarked(params) {
    const F = WRITE.file_api;
    return !!F && F.markers.some((k) => k in params);
  }
  function fileApiOk(params, spec) {
    const F = WRITE.file_api;
    if (!F) return 'file_api';
    const phase = params.upload_phase;
    if (typeof phase !== 'string' || Object.keys(F.keys).indexOf(phase) < 0) return 'upload_phase';
    const allowed = F.keys[phase];
    const pk = Object.keys(params);
    for (const k of pk) if (allowed.indexOf(k) < 0) return 'upload_key';
    for (const k of allowed) if (pk.indexOf(k) < 0) return 'upload_key';
    if (Object.keys(spec.files || {}).length || spec.source !== undefined) return 'file';
    const U = WRITE.upload;
    const idOk = (v) => typeof v === 'string' && new RegExp(U.id_re).test(v);
    if (phase === 'start') {
      const n = typeof params.file_size === 'string' ? digitsOf(params.file_size) : null;
      if (!n || n > U.file_max) return 'upload_size';
      if (!(typeof params.waterfall_id === 'string' && /^[0-9a-f]{32}$/.test(params.waterfall_id))) return 'upload_waterfall';
      if (params.file_extension !== 'mp4' || params.supports_chunking !== 'true' || params.supports_file_api !== 'true'
          || params.partition_start_offset !== '0' || params.partition_end_offset !== params.file_size) return 'upload_partition';
      return null;
    }
    if (!idOk(params.upload_session_id)) return 'upload_session';
    if (!idOk(params.video_id)) return 'video_id';
    if (phase === 'transfer') {
      const end = typeof params.end_offset === 'string' ? digitsOf(params.end_offset) : null;
      if (params.start_offset !== '0' || params.partition_start_offset !== '0' || !end || end > U.file_max
          || params.partition_end_offset !== params.end_offset) return 'upload_partition';
      const h = params.fbuploader_video_file_chunk;
      if (typeof h !== 'string' || h.length > F.handle_max || !new RegExp(F.handle_re).test(h)) return 'upload_handle';
      return null;
    }
    if (typeof params.title !== 'string' || !new RegExp(WRITE.video_title_re || '^$').test(params.title)) return 'upload_text';
    return null;
  }
  // ACL-2639: one request to the resumable service (mirror of write_policy.check_rupload). The address is built HERE
  // from the service the page itself announced (validated at capture) and its session token: Python never sends either.
  function ruploadOk(spec) {
    const R = WRITE.rupload;
    if (!R) return 'rupload';
    // The request carries no address, host, query or credentials of its own: only what the policy lists.
    const SPEC_KEYS = ['kind', 'method', 'path', 'headers', 'files', 'source', 'expect', 'filename', 'referrer', 'piece_ms', 'timeout_ms', 'host_kind', 'stream'];
    for (const k of Object.keys(spec)) if (SPEC_KEYS.indexOf(k) < 0) return 'key';
    const method = spec.method;
    if ('host_kind' in spec && spec.host_kind !== 'generic' && spec.host_kind !== 'regional') return 'host_kind';
    if (R.methods.indexOf(method) < 0) return 'method';
    if (typeof spec.path !== 'string' || !new RegExp(R.path_re).test(spec.path)) return 'path';
    const total = Number(spec.path.slice(spec.path.lastIndexOf('-') + 1));
    if (!Number.isSafeInteger(total) || total < 1 || total > WRITE.upload.file_max) return 'path';
    const hk = Object.keys(spec.headers || {});
    const fk = Object.keys(spec.files || {});
    if (method === 'GET') return (hk.length || fk.length || spec.source !== undefined) ? 'file' : null;
    if (hk.length !== R.headers.length || !R.headers.every((k) => hk.indexOf(k) >= 0)) return 'headers';
    const off = digitsOf(spec.headers.offset);
    if (off === null || off >= total) return 'upload_offset';
    if (digitsOf(spec.headers['X-Entity-Length']) !== total) return 'upload_size';
    if (spec.headers['X-Entity-Type'] !== R.type) return 'headers';
    if (fk.length !== 1 || fk[0] !== R.field || spec.source === undefined) return 'source';
    const n = (spec.expect || {}).bytes;
    if (typeof n !== 'number' || n < 1 || n > R.segment_max || off + n > total) return 'chunk_size';
    return null;
  }
  // ACL-2629: a chunk served to the page's Web Worker piece by piece (instead of staged as base64). Same limits as
  // write_policy.ServedChunk: the chunk is 1..served_chunk_max bytes, the pieces are contiguous, each 1..piece_max
  // bytes with its SHA-256, and the token is the controller's random one. `bytes` (when given) must equal the sum.
  function sourceOk(src, bytes, cap) {
    const U = WRITE && WRITE.upload;
    if (!U || typeof U.served_chunk_max !== 'number' || typeof U.piece_max !== 'number') return 'source';
    if (!src || typeof src !== 'object' || Array.isArray(src)) return 'source';
    const sk = Object.keys(src);
    if (sk.length !== 2 || sk.indexOf('token') < 0 || sk.indexOf('pieces') < 0) return 'source';
    if (typeof src.token !== 'string' || !new RegExp('^(?:' + U.serve_token_re + ')$').test(src.token)) return 'source';
    const ps = src.pieces;
    if (!Array.isArray(ps) || !ps.length || ps.length > 512) return 'source';
    let at = 0;
    for (const x of ps) {
      if (!x || typeof x !== 'object' || Object.keys(x).length !== 3) return 'source';
      if (!Number.isSafeInteger(x.o) || x.o !== at) return 'source';
      if (!Number.isSafeInteger(x.n) || x.n < 1 || x.n > U.piece_max) return 'source';
      if (typeof x.h !== 'string' || !/^[0-9a-f]{64}$/.test(x.h)) return 'source';
      at += x.n;
    }
    if (at < 1 || at > (typeof cap === 'number' ? cap : U.served_chunk_max)) return 'chunk_size';
    if (typeof bytes === 'number' && bytes !== at) return 'file_size';
    return null;
  }
  // ACL-1775, ACL-2528: места, где разрешён lead_gen_form_id (зеркало
  // write_policy._without_lead_form): кнопка link_data|video_data и кнопка ленты ассетов
  // (asset_feed_spec.call_to_actions[0].value). Возвращает копию без ключа, null — отказ,
  // исходный объект — формы нет. Ключ в другом месте остаётся и ловится statusOk.
  function withoutLeadForm(edge, checked, onAd) {
    const LF = WRITE.lead_form;
    if (!LF || edge !== LF.edge) return checked;
    let out = checked;
    const verify = (value, extra) => {
      if (!onAd) return false;
      const form = value[LF.key];
      if (typeof form !== 'string' || !new RegExp(LF.id_re).test(form)) return false;
      return Object.keys(value).every((k) => k === LF.key || extra.indexOf(k) >= 0);
    };
    const spec = checked.object_story_spec;
    if (spec && typeof spec === 'object' && !Array.isArray(spec)) {
      for (const fmt of LF.formats) {
        const data = spec[fmt];
        const cta = data && typeof data === 'object' ? data.call_to_action : null;
        const value = cta && typeof cta === 'object' ? cta.value : null;
        if (!value || typeof value !== 'object' || Array.isArray(value) || !(LF.key in value)) continue;
        if (!verify(value, [])) return null;
        out = JSON.parse(JSON.stringify(checked));
        delete out.object_story_spec[fmt].call_to_action.value[LF.key];
        break;
      }
    }
    const feed = checked[WRITE.asset_feed.key];
    const buttons = feed && typeof feed === 'object' ? feed[LF.feed_key] : null;
    if (Array.isArray(buttons) && buttons.length === 1 && buttons[0] && typeof buttons[0] === 'object') {
      const value = buttons[0].value;
      if (value && typeof value === 'object' && !Array.isArray(value) && LF.key in value) {
        if (!verify(value, ['link'])) return null;
        if (out === checked) out = JSON.parse(JSON.stringify(checked));
        delete out[WRITE.asset_feed.key][LF.feed_key][0].value[LF.key];
      }
    }
    return out;
  }

  // ACL-1774: зеркало write_policy._check_asset_feed (закрытая схема ленты ассетов).
  function sameSet(a, b) {
    if (a.length !== b.length) return false;
    const x = a.slice().sort(), y = b.slice().sort();
    return x.every((v, i) => v === y[i]);
  }
  function textListOk(items, kind, required, cap) {
    const AF = WRITE.asset_feed;
    if (typeof cap !== 'number' || !Array.isArray(items) || items.length > cap || (required && !items.length)) return false;
    return items.every((x) => isObj(x) && Object.keys(x).length === 1 && typeof x.text === 'string'
      && x.text.trim() !== '' && x.text.length <= AF.text_max[kind]);
  }
  function labelsOf(item) {
    const AF = WRITE.asset_feed;
    if (!('adlabels' in item)) return [];
    const raw = item.adlabels;
    if (!(Array.isArray(raw) && raw.length === 1 && isObj(raw[0]) && Object.keys(raw[0]).length === 1
      && typeof raw[0].name === 'string' && new RegExp(AF.label_re).test(raw[0].name))) return null;
    return [raw[0].name];
  }
  // ACL-2528: кнопка ленты Instant Form (зеркало write_policy._check_feed_form_button).
  function feedButtonOk(spec, ctas) {
    const LF = WRITE.lead_form;
    const items = spec[LF.feed_key];
    if (!(Array.isArray(items) && items.length === 1 && isObj(items[0]))) return false;
    const bk = Object.keys(items[0]);
    if (!(bk.length === 2 && bk.indexOf('type') >= 0 && bk.indexOf('value') >= 0)) return false;
    if (!(Array.isArray(ctas) && ctas.length === 1 && items[0].type === ctas[0])) return false;
    const value = items[0].value;
    if (!(isObj(value) && LF.key in value && Object.keys(value).every((k) => k === LF.key || k === 'link'))) return false;
    if (!(typeof value[LF.key] === 'string' && new RegExp(LF.id_re).test(value[LF.key]))) return false;
    return !('link' in value) || value.link === WRITE.asset_feed.form_link;
  }
  function assetFeedOk(spec, creative, onAd) {
    const AF = WRITE.asset_feed;
    if (!isObj(spec)) return false;
    const allowed = ['bodies', 'titles', 'descriptions', 'images', 'videos', 'link_urls',
                     'call_to_action_types', 'ad_formats', 'asset_customization_rules', AF.instant.optimization_key];
    if (!onAd) for (const k of Object.keys(spec)) if (allowed.indexOf(k) < 0) return false;
    const story = creative.object_story_spec;
    if (!(isObj(story) && Object.keys(story).every(k => ['page_id', IGK()].includes(k))
      && typeof story.page_id === 'string')) return false;
    if (onAd) return instantFeedOk(spec);  // ACL-2584: the only Instant Form feed shape
    const hasImages = Array.isArray(spec.images) && spec.images.length > 0;
    const hasVideos = Array.isArray(spec.videos) && spec.videos.length > 0;
    if (hasImages === hasVideos || ('images' in spec && 'videos' in spec)) return false;
    const kind = hasImages ? 'images' : 'videos';
    const media = spec[kind];
    if (!(Array.isArray(media) && media.length >= 1 && media.length <= AF.max_media)) return false;
    // ACL-2611: Website, тексты с метками правил + два файла (зеркало write_policy._check_website_labelled_feed);
    // ACL-3080 (BC-1): или один файл с обеими метками.
    if (['bodies', 'titles', 'descriptions'].some((k) => Array.isArray(spec[k])
      && spec[k].some((x) => isObj(x) && 'adlabels' in x))) return websiteLabelledOk(spec, kind);
    if (AF.instant.optimization_key in spec) return false;  // ACL-2845: only the labelled Website feed sends it
    const cap = media.length > 1 ? AF.max_texts_with_rules : AF.max_texts;
    // ACL-2474: основной текст можно не давать (зеркало write_policy); заголовок обязателен.
    // ACL-3030: без заголовка - ровно один пустой `[{text: ''}]`, как у Ads Manager.
    const noHeadline = Array.isArray(spec.titles) && spec.titles.length === 1 && isObj(spec.titles[0])
      && Object.keys(spec.titles[0]).length === 1 && spec.titles[0].text === '';
    if (('bodies' in spec && !textListOk(spec.bodies, 'bodies', true, cap))
      || (!noHeadline && !textListOk(spec.titles, 'titles', true, cap))) return false;
    if ('descriptions' in spec && !textListOk(spec.descriptions, 'descriptions', true, cap)) return false;
    let names = [];
    for (const item of media) {
      if (!isObj(item)) return false;
      let ok;
      if (kind === 'images') {
        ok = Object.keys(item).every((k) => k === 'hash' || k === 'adlabels')
          && typeof item.hash === 'string' && new RegExp(AF.hash_re).test(item.hash);
      } else {
        ok = Object.keys(item).every((k) => k === 'video_id' || k === 'thumbnail_url' || k === 'adlabels')
          && typeof item.video_id === 'string' && new RegExp(AF.video_id_re).test(item.video_id)
          && typeof item.thumbnail_url === 'string' && item.thumbnail_url.indexOf('https://') === 0;
      }
      const labels = ok ? labelsOf(item) : null;
      if (!ok || labels === null) return false;
      names = names.concat(labels);
    }
    if (new Set(names).size !== names.length) return false;
    if ('link_urls' in spec) {
      const l = spec.link_urls;
      if (!(Array.isArray(l) && l.length === 1 && isObj(l[0]) && Object.keys(l[0]).length === 1
        && typeof l[0].website_url === 'string' && l[0].website_url.indexOf('https://') === 0)) return false;
    }
    const ctas = spec.call_to_action_types;
    if (!(Array.isArray(ctas) && ctas.length === 1 && WRITE.cta_website.indexOf(ctas[0]) >= 0)) return false;
    const want = kind === 'images' ? 'SINGLE_IMAGE' : 'SINGLE_VIDEO';
    if (!(Array.isArray(spec.ad_formats) && spec.ad_formats.length === 1 && spec.ad_formats[0] === want)) return false;
    const rules = spec.asset_customization_rules;
    if (media.length === 1) return rules === undefined && names.length === 0;
    if (names.length !== 2) return false;
    if (!(Array.isArray(rules) && rules.length === 2)) return false;
    const labelKey = kind === 'images' ? 'image_label' : 'video_label';
    const used = [];
    for (const rule of rules) {
      if (!isObj(rule)) return false;
      const rk = Object.keys(rule);
      if (rk.length !== 2 || rk.indexOf('customization_spec') < 0 || rk.indexOf(labelKey) < 0) return false;
      const lab = rule[labelKey];
      if (!(isObj(lab) && Object.keys(lab).length === 1 && names.indexOf(lab.name) >= 0)) return false;
      used.push(lab.name);
      if (!csOk(rule.customization_spec)) return false;
    }
    return sameSet(used, names);
  }
  function websiteLabelledOk(spec, mediaKind) {
    const AF = WRITE.asset_feed, I = AF.instant;
    if (!('titles' in spec)) return false;
    const present = ['bodies', 'titles', 'descriptions'].filter((k) => k in spec).concat(['link_urls', mediaKind]);
    for (const kind of ['bodies', 'titles', 'descriptions']) {
      if (!(kind in spec)) continue;
      const items = instantList(spec, kind, true);
      if (!items) return false;
      for (const it of items) {
        const ks = Object.keys(it);
        if (!(ks.length === 2 && ks.indexOf('text') >= 0 && ks.indexOf('adlabels') >= 0)) return false;
        // ACL-3121 (as ACL-2584): the one empty text allowed is a lone title "" (no headline, as Ads Manager sent it).
        const noHeadline = kind === 'titles' && items.length === 1 && it.text === '';
        if (typeof it.text !== 'string' || (it.text.trim() === '' && !noHeadline) || it.text.length > AF.text_max[kind]) return false;
      }
    }
    const files = instantList(spec, mediaKind, false, true);
    if (!files || (files.length !== 1 && files.length !== 2)) return false;
    for (const m of files) {
      const mk = Object.keys(m);
      if (mediaKind === 'images') {
        if (!(mk.length === 2 && typeof m.hash === 'string' && new RegExp(AF.hash_re).test(m.hash))) return false;
      } else if (!(mk.length === 3 && typeof m.video_id === 'string' && new RegExp(AF.video_id_re).test(m.video_id)
        && typeof m.thumbnail_url === 'string' && m.thumbnail_url.indexOf('https://') === 0)) return false;
    }
    const llist = instantList(spec, 'link_urls', false);
    if (!llist) return false;
    const l = llist[0];
    if (!(Object.keys(l).length === 2 && typeof l.website_url === 'string' && l.website_url.indexOf('https://') === 0)) return false;
    const ctas = spec.call_to_action_types;
    if (!(Array.isArray(ctas) && ctas.length === 1 && WRITE.cta_website.indexOf(ctas[0]) >= 0)) return false;
    const want = mediaKind === 'images' ? 'SINGLE_IMAGE' : 'SINGLE_VIDEO';
    if (!(Array.isArray(spec.ad_formats) && spec.ad_formats.length === 1 && spec.ad_formats[0] === want)) return false;
    if (spec[I.optimization_key] !== I.optimization) return false;  // ACL-2845
    const rules = spec.asset_customization_rules;
    if (!(Array.isArray(rules) && rules.length === 2)) return false;
    for (let n = 0; n < 2; n++) {
      const rule = rules[n];
      if (!isObj(rule)) return false;
      const keys = {};
      for (const k of present) keys[I.kinds[k].rule_key] = I.kinds[k].labels[n];
      const rk = Object.keys(rule);
      if (rk.length !== Object.keys(keys).length + 1 || rk.indexOf('customization_spec') < 0) return false;
      for (const k of Object.keys(keys)) {
        const lab = rule[k];
        if (!(isObj(lab) && Object.keys(lab).length === 1 && lab.name === keys[k])) return false;
      }
      if (n === 0) { if (isObj(rule.customization_spec) && Object.keys(rule.customization_spec).length === 0) continue; return false; }  // main rule: empty catch-all only
      if (!csOk(rule.customization_spec)) return false;
    }
    return true;
  }
  // Площадки одного правила (зеркало write_policy._check_customization_spec).
  function csOk(cs) {
    const AF = WRITE.asset_feed;
    if (!isObj(cs) || !Object.keys(cs).length) return false;
    const sets = { publisher_platforms: AF.platforms, facebook_positions: AF.facebook_positions,
                   instagram_positions: AF.instagram_positions };
    for (const k of Object.keys(cs)) if (!(k in sets)) return false;
    for (const k of Object.keys(sets)) {
      if (k in cs && !(Array.isArray(cs[k]) && cs[k].length > 0
        && cs[k].every((x) => typeof x === 'string' && sets[k].indexOf(x) >= 0))) return false;
    }
    return true;
  }
  // ACL-2584: зеркало write_policy._instant_labelled_list.
  function instantList(spec, kind, texts, files) {
    const AF = WRITE.asset_feed;
    const lab = AF.instant.kinds[kind].labels;
    const items = spec[kind];
    const cap = texts ? AF.max_texts : (files ? AF.max_media : 1);
    if (!(Array.isArray(items) && items.length >= 1 && items.length <= cap)) return null;
    for (let n = 0; n < items.length; n++) {
      const it = items[n];
      if (!isObj(it)) return null;
      let want = n === 0 ? lab : [lab[0]];
      if (files && items.length === 2) want = [lab[n]];  // ACL-2611: two files, one label each
      const got = it.adlabels;
      if (!(Array.isArray(got) && got.length === want.length
        && got.every((g, i) => isObj(g) && Object.keys(g).length === 1 && g.name === want[i]))) return null;
    }
    return items;
  }
  // ACL-2584: зеркало write_policy._check_instant_feed (единственная форма ленты Instant Form).
  function instantFeedOk(spec) {
    const AF = WRITE.asset_feed, I = AF.instant;
    const allowed = ['bodies', 'titles', 'descriptions', 'images', 'videos', 'link_urls', 'call_to_action_types',
                     WRITE.lead_form.feed_key, 'ad_formats', I.optimization_key, 'asset_customization_rules'];
    for (const k of Object.keys(spec)) if (allowed.indexOf(k) < 0) return false;
    if (spec[I.optimization_key] !== I.optimization) return false;
    const hasImages = Array.isArray(spec.images) && spec.images.length > 0;
    const hasVideos = Array.isArray(spec.videos) && spec.videos.length > 0;
    if (hasImages === hasVideos || ('images' in spec && 'videos' in spec)) return false;
    const mediaKind = hasImages ? 'images' : 'videos';
    if (!('titles' in spec)) return false;
    const present = ['bodies', 'titles', 'descriptions'].filter((k) => k in spec).concat(['link_urls', mediaKind]);
    for (const kind of ['bodies', 'titles', 'descriptions']) {
      if (!(kind in spec)) continue;
      const items = instantList(spec, kind, true);
      if (!items) return false;
      for (const it of items) {
        const ks = Object.keys(it);
        if (!(ks.length === 2 && ks.indexOf('text') >= 0 && ks.indexOf('adlabels') >= 0)) return false;
        // ACL-2584: the one empty text allowed is a lone title "" (no headline, as Ads Manager sent it).
        const noHeadline = kind === 'titles' && items.length === 1 && it.text === '';
        if (typeof it.text !== 'string' || (it.text.trim() === '' && !noHeadline) || it.text.length > AF.text_max[kind]) return false;
      }
    }
    const mlist = instantList(spec, mediaKind, false, true);
    if (!mlist) return false;
    for (const m of mlist) {
      const mk = Object.keys(m);
      if (mediaKind === 'images') {
        if (!(mk.length === 2 && typeof m.hash === 'string' && new RegExp(AF.hash_re).test(m.hash))) return false;
      } else if (!(mk.length === 3 && typeof m.video_id === 'string' && new RegExp(AF.video_id_re).test(m.video_id)
        && typeof m.thumbnail_url === 'string' && m.thumbnail_url.indexOf('https://') === 0)) return false;
    }
    const llist = instantList(spec, 'link_urls', false);
    if (!llist) return false;
    const lk = Object.keys(llist[0]);
    if (!(lk.length === 2 && llist[0].website_url === AF.form_link)) return false;
    const ctas = spec.call_to_action_types;
    if (!(Array.isArray(ctas) && ctas.length === 1 && WRITE.cta_form.indexOf(ctas[0]) >= 0)) return false;
    if (!(WRITE.lead_form.feed_key in spec) || !feedButtonOk(spec, ctas)) return false;
    const want = mediaKind === 'images' ? 'SINGLE_IMAGE' : 'SINGLE_VIDEO';
    if (!(Array.isArray(spec.ad_formats) && spec.ad_formats.length === 1 && spec.ad_formats[0] === want)) return false;
    const rules = spec.asset_customization_rules;
    if (!(Array.isArray(rules) && rules.length === 2)) return false;
    for (let n = 0; n < 2; n++) {
      const rule = rules[n];
      if (!isObj(rule)) return false;
      const keys = {};
      for (const k of present) keys[I.kinds[k].rule_key] = I.kinds[k].labels[n];
      const rk = Object.keys(rule);
      if (rk.length !== Object.keys(keys).length + 1 || rk.indexOf('customization_spec') < 0) return false;
      for (const k of Object.keys(keys)) {
        const lab = rule[k];
        if (!(isObj(lab) && Object.keys(lab).length === 1 && lab.name === keys[k])) return false;
      }
      const cs = rule.customization_spec;
      if (n === 0) { if (isObj(cs) && Object.keys(cs).length === 0) continue; return false; }  // main rule: empty catch-all only
      if (!csOk(cs)) return false;
      if (!((cs.facebook_positions || []).length || (cs.instagram_positions || []).length)) return false;  // platforms alone overlap fully
      for (const k of Object.keys(I.vertical_positions)) {
        const values = cs[k] || [];
        const inside = values.filter((x) => I.vertical_positions[k].indexOf(x) >= 0);
        if ((n === 1 && inside.length !== values.length) || (n === 0 && inside.length)) return false;
      }
    }
    return true;
  }

  // ACL-1767: зеркало write_policy._check_multi_ads / _check_cta / _check_targeting.
  function isObj(v) { return v !== null && typeof v === 'object' && !Array.isArray(v); }
  function multiAdsOk(v) {
    return isObj(v) && Object.keys(v).length === 1 && v.enroll_status === 'OPT_OUT';
  }
  function ctaOk(spec, onAd) {
    if (!isObj(spec)) return true;
    const allowed = onAd ? WRITE.cta_form : WRITE.cta_website;
    for (const fmt of WRITE.lead_form.formats) {
      const data = spec[fmt];
      if (!isObj(data) || !('call_to_action' in data)) continue;
      const cta = data.call_to_action;
      if (!isObj(cta) || allowed.indexOf(cta.type) < 0) return false;
    }
    return true;
  }
  function listOf(v, ok) { return Array.isArray(v) && v.length > 0 && v.every(ok); }
  function targetingOk(t) {
    if (!isObj(t)) return false;
    const T = WRITE.targeting;
    for (const k of Object.keys(t)) if (T.keys.indexOf(k) < 0) return false;
    if ('genders' in t && !listOf(t.genders, (x) => Number.isInteger(x) && T.genders.indexOf(x) >= 0)) return false;
    if ('device_platforms' in t && !listOf(t.device_platforms, (x) => T.devices.indexOf(x) >= 0)) return false;
    if ('user_os' in t && !listOf(t.user_os, (x) => typeof x === 'string' && new RegExp(T.user_os_re).test(x))) return false;
    if ('locales' in t && !listOf(t.locales, (x) => Number.isInteger(x) && x > 0)) return false;
    return true;
  }

  // ACL-1776: отдельная цепочка создания формы лидов (зеркало
  // write_policy.check_form_create). Возвращает null (можно) или короткую причину.
  function checkForm(spec) {
    const F = WRITE && WRITE.form_create;
    if (!F || !Array.isArray(F.bool_keys) || typeof F.photo_id_re !== 'string') return 'form_policy';
    const m = new RegExp('^/([0-9]{1,25})/' + F.edge + '$').exec(String(spec.path || ''));
    if (!m) return 'form_path';
    // Страница закреплена на сессию (WRITE.form_create.page), а не берётся у вызывающего.
    if (!F.page || !/^[0-9]{1,25}$/.test(String(F.page))) return 'form_no_page';
    if (m[1] !== String(F.page)) return 'form_page';
    if (String(spec.form_page || '') !== m[1]) return 'form_page';
    if (spec.files && Object.keys(spec.files).length) return 'form_file';
    const params = spec.params || {};
    const txt = (x) => typeof x === 'string' && x.trim().length > 0 && x.length <= F.max_text;
    const url = (x) => typeof x === 'string' && new RegExp(F.url_re, 'i').test(x.trim());
    const bad = (value) => {
      if (Array.isArray(value)) return value.some(bad);
      if (value && typeof value === 'object') {
        return Object.keys(value).some((k) => {
          const low = String(k).toLowerCase();
          const parts = low.split(/[^a-z0-9]+/);
          return F.forbidden.indexOf(low) >= 0 || parts.indexOf('tos') >= 0
            || parts.indexOf('terms') >= 0 || low.indexOf('tos_accepted') >= 0 || bad(value[k]);
        });
      }
      return false;
    };
    if (bad(params)) return 'form_forbidden';
    const keys = Object.keys(params);
    for (const k of keys) if (!KEY_RE.test(k) || F.keys.indexOf(k) < 0) return 'form_key';
    for (const k of ['name', 'questions', 'locale']) if (!(k in params)) return 'form_key';
    const c = Object.assign({}, params);
    for (const k of F.json_keys) {
      if (!(k in params)) continue;
      let v = params[k];
      if (typeof v === 'string') { try { v = JSON.parse(v); } catch (e) { return 'form_json'; } }
      c[k] = v;
    }
    if (bad(c)) return 'form_forbidden';
    const only = (obj, kind) => obj && typeof obj === 'object' && !Array.isArray(obj)
      && Object.keys(obj).every((k) => F.nested[kind].indexOf(k) >= 0);
    if (!txt(c.name) || c.name.length > 200 || !new RegExp(F.name_re).test(c.name)) return 'form_name';
    if (!new RegExp(F.locale_re).test(String(c.locale))) return 'form_locale';
    const qs = c.questions;
    if (!Array.isArray(qs) || qs.length < 1 || qs.length > F.max_questions) return 'form_questions';
    for (const q of qs) {
      if (!only(q, 'question') || F.question_types.indexOf(q.type) < 0) return 'form_questions';
      if (q.type === 'CUSTOM') { if (!txt(q.key) || !txt(q.label)) return 'form_questions'; }
      else if (Object.keys(q).length !== 1) return 'form_questions';
      if ('options' in q) {
        if (q.type !== 'CUSTOM' || !Array.isArray(q.options) || q.options.length < 1
            || q.options.length > F.max_options) return 'form_questions';
        for (const o of q.options) if (!only(o, 'option') || !txt(o.key) || !txt(o.value)) return 'form_questions';
      }
    }
    if ('question_page_custom_headline' in c && !txt(c.question_page_custom_headline)) return 'form_headline';
    if ('follow_up_action_url' in c && (!url(c.follow_up_action_url) || c.follow_up_action_url.length > F.max_text)) return 'form_url';
    for (const k of F.bool_keys) if (k in c && typeof c[k] !== 'boolean') return 'form_bool';
    if ('privacy_policy' in c) {
      const p = c.privacy_policy;
      if (!only(p, 'privacy_policy') || !url(p.url) || !txt(p.link_text)) return 'form_privacy';
    }
    if ('thank_you_page' in c) {
      const t = c.thank_you_page;
      if (!only(t, 'thank_you_page') || !txt(t.title)) return 'form_thanks';
      if ('body' in t && !txt(t.body)) return 'form_thanks';
      if ('button_text' in t && !txt(t.button_text)) return 'form_thanks';
      if ('button_type' in t && F.button_types.indexOf(t.button_type) < 0) return 'form_thanks';
      if ('website_url' in t && !url(t.website_url)) return 'form_thanks';
    }
    if ('context_card' in c) {
      const x = c.context_card;
      if (!only(x, 'context_card') || !txt(x.title) || F.card_styles.indexOf(x.style) < 0) return 'form_card';
      if (!Array.isArray(x.content) || !x.content.length || !x.content.every(txt)) return 'form_card';
      if ('cover_photo_id' in x && !(typeof x.cover_photo_id === 'string' && new RegExp(F.photo_id_re).test(x.cover_photo_id))) return 'form_card';
    }
    // ACL-2178: answer conditions (mirror of write_policy._check_form_logic). Fail closed on an old table.
    if ('conditional_logic' in c || 'end_pages' in c) {
      const L = F.logic;
      if (!L || !Array.isArray(L.dest_types) || typeof L.key_re !== 'string') return 'form_logic';
      if (!('conditional_logic' in c) || !('end_pages' in c) || 'thank_you_page' in c) return 'form_logic';
      const cl = c.conditional_logic;
      if (!only(cl, 'conditional_logic') || cl.version !== L.version) return 'form_logic';
      const custom = qs.filter((q) => q.type === 'CUSTOM');
      const data = cl.logic_data;
      if (!data || typeof data !== 'object' || Array.isArray(data)) return 'form_logic';
      const want = custom.map((_, n) => 'customized_' + n);
      const have = Object.keys(data);
      if (have.length !== want.length || !want.every((k) => have.indexOf(k) >= 0)) return 'form_logic';
      const used = [];
      for (let n = 0; n < custom.length; n++) {
        const dests = data['customized_' + n];
        const count = Math.max(1, (custom[n].options || []).length);
        if (!Array.isArray(dests) || dests.length !== count) return 'form_logic';
        for (const d of dests) {
          if (!only(d, 'destination') || L.dest_types.indexOf(d.destination_type) < 0) return 'form_logic';
          if (d.destination_type === 'QUESTION') {
            const t = typeof d.destination_id === 'string' && new RegExp(L.key_re).test(d.destination_id)
              ? parseInt(d.destination_id.slice('customized_'.length), 10) : -1;
            if (!(t > n && t < custom.length)) return 'form_logic';
          } else if (d.destination_id !== (d.destination_type === 'THANK_YOU_PAGE' ? L.thanks_id : L.disqualified_id)) {
            return 'form_logic';
          }
          if (used.indexOf(d.destination_type) < 0) used.push(d.destination_type);
        }
      }
      const ep = c.end_pages;
      if (!only(ep, 'end_pages')) return 'form_logic';
      const page = (p, kind) => only(p, kind) && txt(p.name) && txt(p.title)
        && (!('body' in p) || txt(p.body)) && (!('button_text' in p) || txt(p.button_text))
        && (!('button_type' in p) || F.button_types.indexOf(p.button_type) >= 0)
        && (!('website_url' in p) || url(p.website_url));
      const ty = ep.thank_you_pages;
      if (!Array.isArray(ty) || ty.length !== 1 || !page(ty[0], 'thank_you_end_page')) return 'form_logic';
      const dq = ep.disqualified_end_components;
      if (used.indexOf('DISQUALIFIED_END_COMPONENT') >= 0) {
        if (!Array.isArray(dq) || dq.length !== 1 || !page(dq[0], 'non_lead_end_page')) return 'form_logic';
      } else if ('disqualified_end_components' in ep) {
        return 'form_logic';
      }
    }
    // ACL-2579: the intro background choice; only "UPLOAD", only with a cover photo; an old table fails closed.
    if ('background_image_option' in c) {
      if (!Array.isArray(F.background_options) || F.background_options.indexOf(c.background_image_option) < 0
          || !c.context_card || typeof c.context_card !== 'object' || !('cover_photo_id' in c.context_card)) return 'form_card';
    }
    return null;
  }

  // ACL-2457: зеркало write_policy._check_update_targeting.
  function targetingUpdateOk(raw, T) {
    let t = raw;
    if (typeof t === 'string') { try { t = JSON.parse(t); } catch (e) { return false; } }
    if (!t || typeof t !== 'object' || Array.isArray(t) || !Object.keys(t).length || !T) return false;
    if (JSON.stringify(t).length > T.max_chars) return false;
    const bad = (x) => {
      if (Array.isArray(x)) return x.some(bad);
      if (x && typeof x === 'object') {
        return Object.keys(x).some((k) => WRITE.forbidden.indexOf(k.toLowerCase()) >= 0 || bad(x[k]));
      }
      return false;
    };
    if (bad(t)) return false;
    for (const k of ['age_min', 'age_max']) {
      if (k in t && !(Number.isInteger(t[k]) && t[k] >= 13 && t[k] <= 65)) return false;
    }
    if ('age_min' in t && 'age_max' in t && t.age_min > t.age_max) return false;
    if ('genders' in t) {
      const g = t.genders;
      if (!Array.isArray(g) || !g.length || !g.every((x) => Number.isInteger(x) && T.genders.indexOf(x) >= 0)) return false;
    }
    if ('locales' in t) {
      const l = t.locales;
      if (!Array.isArray(l) || !l.length || l.length > 50 || !l.every((x) => Number.isInteger(x) && x > 0)) return false;
    }
    const sets = { publisher_platforms: T.platforms, facebook_positions: T.facebook_positions, instagram_positions: T.instagram_positions };
    for (const k of Object.keys(sets)) {
      if (!(k in t)) continue;
      const v = t[k];
      if (!Array.isArray(v) || !v.length || !v.every((x) => typeof x === 'string' && sets[k].indexOf(x) >= 0)) return false;
    }
    return true;
  }

  async function write(spec, job) {
    const refused = (why) => ({ error: 'write_refused', why: why });
    if (!WRITE) return { error: 'read_only' };
    // ACL-2533: a helper installed only for the form-background upload has no Graph write chain at all.
    if (WRITE.form_photo_only) return { error: 'read_only' };
    // ACL-2639: the bytes of a video go to the resumable service of the page (not Graph); only a job may send them.
    if (spec.kind === 'rupload') return spec.method === 'POST' ? ruploadPost(spec, job) : refused('method');
    if (spec.method !== 'POST') return { error: 'read_only' };
    const path = String(spec.path || '');
    // ACL-2629: a served chunk exists only for a video upload chunk (act_X/advideos, transfer, video_file_chunk).
    if (spec.source !== undefined && !/^\/act_[0-9]{5,}\/advideos$/.test(path)) return refused('source');
    // ACL-1776: путь Страницы идёт ТОЛЬКО по цепочке форм; путь act_X - только по своей.
    if (/\/leadgen_forms$/.test(path)) {
      const why = checkForm(spec);
      if (why) return refused(why);
      return post(path, spec.params || {}, undefined, null, spec, {}, null);
    }
    // ACL-1800: правка существующего объекта — отдельная узкая политика. Помощник
    // создателя (без `object_update`) пути объекта не принимает; помощник правок
    // (без рёбер) пути создания не принимает.
    const objMatch = /^\/[1-9][0-9]{4,}$/.exec(path);
    if (objMatch && !WRITE.object_update) {
      // (ACL-2639: a video is titled by its finish; no other write goes to an object path of a creation.)
      return refused('path');
    }
    if (!objMatch && WRITE.object_update) return refused('path');
    const params = spec.params || {};
    let want = null;
    let files = {};
    let checked = null;
    if (objMatch) {
      const ou = WRITE.object_update;
      if (spec.files && Object.keys(spec.files).length) return refused('file');
      const pk = Object.keys(params);
      if (pk.length !== 1) return refused('key');
      const k = pk[0];
      if (!KEY_RE.test(k) || ou.fields.indexOf(k) < 0 || WRITE.forbidden.indexOf(k.toLowerCase()) >= 0) return refused('key');
      const v = params[k];
      if (k === 'status') {
        if (typeof v !== 'string' || ou.statuses.indexOf(v) < 0) return refused('status');
      } else if (k === 'targeting') {
        // ACL-2457: targeting существующего набора - прочитанный объект; ключи правки проверяются строго.
        if (!targetingUpdateOk(v, ou.targeting)) return refused('targeting');
      } else {
        const okNum = typeof v === 'number' && Number.isSafeInteger(v) && v > 0 && v < 1e15;
        const okStr = typeof v === 'string' && /^[1-9][0-9]{0,14}$/.test(v);
        if (!okNum && !okStr) return refused('amount');
      }
    } else {
    const m = /^\/(act_[0-9]{5,})\/([a-z_]+)$/.exec(path);
    if (!m || m[1] !== WRITE.act) return refused('path');
    const edge = m[2];
    const keys = Object.keys(WRITE.edges).indexOf(edge) >= 0 ? WRITE.edges[edge] : null;   // own keys only (N4)
    if (!keys) return refused('edge');
    if (edge === 'advideos' && 'upload_phase' in params && fileApiMarked(params)) {
      // ACL-2639: the Ads Manager file-API phases; no file in any of them (the bytes go to the resumable service).
      const why = fileApiOk(params, spec);
      if (why) return refused(why);
    } else if (edge === 'advideos' && 'upload_phase' in params) {
      // ACL-1891: своя закрытая схема на каждую фазу; файл только у transfer.
      const why = uploadOk(params, spec);
      if (why) return refused(why);
      files = spec.files || {};
      want = params.upload_phase === 'transfer' ? WRITE.upload.chunk_field : null;
    } else {
    for (const k of Object.keys(params)) {
      if (!KEY_RE.test(String(k)) || keys.indexOf(String(k)) < 0) return refused('key');
    }
    // ACL-2114: ACTIVE только у набора/объявления и только при children_active (кампания подтверждена PAUSED).
    if (edge === 'adsets' && 'bid_amount' in params) {
      const value = params.bid_amount;
      if (!((typeof value === 'number' && Number.isSafeInteger(value) && value > 0)
          || (typeof value === 'string' && /^[1-9]\d*$/.test(value) && Number.isSafeInteger(Number(value))))) return refused('bid_amount');
    }
    const childActive = spec.children_active === true && (WRITE.child_edges || []).indexOf(edge) >= 0
      && params.status === 'ACTIVE';
    if (WRITE.paused_required.indexOf(edge) >= 0 && params.status !== 'PAUSED' && !childActive) return refused('status');
    checked = Object.assign({}, params);
    if (childActive) checked.status = 'PAUSED';
    for (const k of WRITE.json_keys) {
      if (!(k in params)) continue;
      let v = params[k];
      if (typeof v === 'string') { try { v = JSON.parse(v); } catch (e) { return refused('json'); } }
      if (v === null || typeof v !== 'object') return refused('json');
      checked[k] = v;
    }
    // Ревью R5-M1: degrees_of_freedom_spec — только выключение функций из списка.
    if ('degrees_of_freedom_spec' in checked) {
      const d = checked.degrees_of_freedom_spec;
      if (!d || typeof d !== 'object' || Array.isArray(d)) return refused('dof');
      const dk = Object.keys(d);
      if (dk.length !== 1 || dk[0] !== 'creative_features_spec') return refused('dof');
      const spec = d.creative_features_spec;
      if (!spec || typeof spec !== 'object' || Array.isArray(spec) || !Object.keys(spec).length) return refused('dof');
      for (const f of Object.keys(spec)) {
        if (WRITE.dof_features.indexOf(f) < 0) return refused('dof');
        const it = spec[f];
        if (!it || typeof it !== 'object' || Array.isArray(it)) return refused('dof');
        const ik = Object.keys(it);
        if (ik.length !== 1 || ik[0] !== 'enroll_status' || it.enroll_status !== 'OPT_OUT') return refused('dof');
      }
    }
    if ('contextual_multi_ads' in checked && !multiAdsOk(checked.contextual_multi_ads)) return refused('multi_ads');
    if (WRITE.asset_feed.key in checked && !assetFeedOk(checked[WRITE.asset_feed.key], checked, spec.on_ad === true)) return refused('asset_feed');
    if (edge === 'adcreatives' && !ctaOk(checked.object_story_spec, spec.on_ad === true)) return refused('cta');
    if (edge === 'adsets' && 'targeting' in checked && !targetingOk(checked.targeting)) return refused('targeting');
    if (WRITE.asset_feed.dynamic_key in checked && checked[WRITE.asset_feed.dynamic_key] !== true) return refused('dynamic');
    // ACL-2584: an Instant Form (ON_AD) ad set is never Dynamic Creative (mirror of write_policy.check).
    if (edge === 'adsets' && checked[WRITE.asset_feed.dynamic_key] === true && checked.destination_type === 'ON_AD') return refused('dynamic');
    // Объявление — только ссылка на готовый креатив.
    if (edge === 'ads' && 'creative' in checked) {
      const c = checked.creative;
      if (!c || typeof c !== 'object' || Array.isArray(c)) return refused('creative');
      const ck = Object.keys(c);
      if (ck.length !== 1 || ck[0] !== 'creative_id'
          || (typeof c.creative_id !== 'string' && typeof c.creative_id !== 'number')) return refused('creative');
    }
    if (!instagramOk(edge, checked)) return refused('instagram');
    const walked = withoutLeadForm(edge, checked, spec.on_ad === true);
    if (walked === null) return refused('lead_form');
    if (!statusOk(walked)) return refused('status');
    want = WRITE.files[edge] || null;
    files = spec.files || {};
    const fk = Object.keys(files);
    if (want) { if (fk.length !== 1 || fk[0] !== want) return refused('file'); }
    else if (fk.length) return refused('file');
    }
    }
    let blob = null;
    const served = want === (WRITE.upload || {}).chunk_field;
    if (spec.source !== undefined && !served) return refused('source');
    if (want && spec.source !== undefined) {
      // ACL-2629: nothing is staged here; the worker pulls the bytes. Only a job (startCall) may do it.
      if (!job || !served) return refused('source');
      const why = sourceOk(spec.source, (spec.expect || {}).bytes);
      if (why) return refused(why);
    } else if (want) {
      const parts = staged[String(files[want])];
      if (!parts || !parts.length) return { error: 'no_file' };
      blob = new Blob(parts);
      // ACL-1891: кусок загрузки - не больше потолка и не пустой.
      if (want === (WRITE.upload || {}).chunk_field && (blob.size < 1 || blob.size > WRITE.upload.chunk_max)) return refused('chunk_size');
      // Ревью M1: ушло бы не то, что положил Python — отказ ДО отправки.
      const expect = spec.expect || {};
      if (typeof expect.bytes !== 'number' || blob.size !== expect.bytes) return refused('file_size');
      try {
        const digest = await crypto.subtle.digest('SHA-256', await blob.arrayBuffer());
        const hex = Array.from(new Uint8Array(digest)).map((b) => b.toString(16).padStart(2, '0')).join('');
        if (hex !== String(expect.sha256 || '')) return refused('file_hash');
      } catch (e) { return refused('file_hash'); }
    }
    return post(path, params, want, blob, spec, files, job || null);
  }

  // ACL-2344: the light work tab sends the Ads Manager campaigns URL of the act as the referrer of every
  // fetch (same origin, so `fetch` accepts it). Absent / foreign values are ignored: default mode unchanged.
  function refOpt(spec) {
    const r = spec && spec.referrer;
    if (typeof r !== 'string' || !r) return {};
    try {
      const u = new URL(r);
      if (u.origin !== location.origin || !/^\/adsmanager\/manage\/campaigns$/.test(u.pathname)) return {};
    } catch (e) { return {}; }
    return { referrer: r };
  }

  // ACL-1899: отправка файла (XHR: abort и проверка перенаправления). Без собственного таймаута: ждём ответ,
  // сетевую ошибку или `abort()` (Stop у покупателя).
  function sendXhr(url, body, cred, job) {
    return new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      job.xhr = xhr;
      xhr.open('POST', url, true);
      xhr.withCredentials = (cred === 'include');
      // ВАЖНО: на `xhr.upload` НЕ вешаем ни одного слушателя (ни onprogress, ни addEventListener).
      // Любой слушатель загрузки по спецификации включает CORS-preflight; Graph отвечает на
      // OPTIONS с `Access-Control-Allow-Origin: *` без `Allow-Credentials`, и запрос с
      // куками (`withCredentials`) браузер режет: тело не уходит, приходит `network`.
      // Поэтому байтового прогресса нет - Python показывает прошедшее время.
      // Остаточный риск: XHR сам идёт по 307/308 и мог УЖЕ переотправить тело (с токеном)
      // по новому адресу до этой проверки. Рвём запрос, как только заголовки пришли не с
      // нашего адреса, и считаем результат НЕИЗВЕСТНЫМ. Graph-хосты не перенаправляют.
      const wrongUrl = () => !!xhr.responseURL && xhr.responseURL !== url;
      xhr.onreadystatechange = () => {
        if (xhr.readyState === 2 && wrongUrl()) {
          reject(new Error('redirect'));
          try { xhr.abort(); } catch (e) {}
        }
      };
      xhr.onload = () => {
        if (wrongUrl()) { reject(new Error('redirect')); return; }
        resolve({ status: xhr.status, text: String(xhr.responseText || ''), url: xhr.responseURL || '' });
      };
      xhr.onerror = () => reject(new Error('network'));
      xhr.onabort = () => reject(new Error('aborted'));
      xhr.send(body);
    });
  }

  // ── ACL-2629: Web Worker of this world. The page's main thread never sees the file bytes: the worker fetches
  // them piece by piece from `<origin>/__acl_upload/<token>/<offset>/<length>` (answered by the controller through
  // CDP Fetch), checks each piece's SHA-256, builds the multipart body and sends the Graph POST itself.
  // The token of the session goes to the worker in a message of this world only (the page cannot reach it).
  // The runner is self-contained (it is stringified into the worker): `fetch`, `crypto` and `emit` are parameters, so
  // the very same code also runs INLINE in this world when no worker can be started (see `transport`).
  function makeRunner(fetch, crypto, emit, guard) {
    const jobs = {};
    const halts = {};
    const TAKEN = 'a service worker took control of the page during the upload';
    const hex = (buf) => Array.from(new Uint8Array(buf)).map((b) => b.toString(16).padStart(2, '0')).join('');
    const HEADERS = ['x-business-use-case-usage', 'x-ad-account-usage', 'x-app-usage', 'x-fb-ads-insights-throttle'];
    // One piece: fetched from the controller, size and SHA-256 checked. { blob, buf } or { error, why }.
    async function onePiece(m, ac, st, p) {
      // ACL-2637: inline mode re-checks the controller before EVERY piece (a service worker may claim the page
      // mid-upload via clients.claim()); in a worker the page sends `stopPieces` on 'controllerchange' instead.
      if (st.stopped || (guard && guard())) return { error: 'no_file', why: TAKEN };
      if (ac.signal.aborted) return { error: 'no_file', why: 'aborted' };
      // Every piece has a deadline: a request the controller never answers must not hang the upload.
      const pc = new AbortController();
      let late = false;
      const onAbort = () => pc.abort();
      ac.signal.addEventListener('abort', onAbort);
      const timer = setTimeout(() => { late = true; pc.abort(); }, m.pieceMs || 60000);
      st.pc = pc;
      const done = () => { clearTimeout(timer); ac.signal.removeEventListener('abort', onAbort); st.pc = null; };
      let r;
      let blob;
      let buf;
      try {
        r = await fetch(m.base + p.o + '/' + p.n, { method: 'GET', cache: 'no-store', credentials: 'omit',
                                                    redirect: 'error', signal: pc.signal });
        if (r.status !== 200) { done(); return { error: 'no_file', why: 'worker piece refused ' + r.status }; }
        blob = await r.blob();
        buf = await blob.arrayBuffer();
      } catch (e) {
        done();
        return { error: 'no_file', why: st.stopped ? TAKEN : ac.signal.aborted ? 'aborted' : (late ? 'worker piece request timed out' : 'worker piece request failed') };
      }
      done();
      if (buf.byteLength !== p.n) return { error: 'no_file', why: 'worker piece has the wrong size' };
      let digest;
      try { digest = hex(await crypto.subtle.digest('SHA-256', buf)); } catch (e) { return { error: 'no_file', why: 'worker cannot hash' }; }
      if (digest !== p.h) return { error: 'no_file', why: 'worker piece does not match the file' };
      return { blob: blob, buf: buf };
    }
    async function pieces(m, ac, st) {
      const parts = [];
      let got = 0;
      for (const p of m.src.pieces) {
        const r = await onePiece(m, ac, st, p);
        if (r.error) return r;
        parts.push(r.blob);
        got += p.n;
        emit({ id: m.id, progress: got });
      }
      return { parts: parts, bytes: got };
    }
    // ACL-2639: can this context send a ReadableStream as a request body (Chrome 105+, HTTP/2 or 3)?
    function streamSupported() {
      try {
        if (typeof ReadableStream !== 'function' || typeof Request !== 'function') return false;
        let dup = false;
        const hasType = new Request('https://stream-check.invalid/', { method: 'POST', body: new ReadableStream(),
                                    get duplex() { dup = true; return 'half'; } }).headers.has('Content-Type');
        return dup && !hasType;
      } catch (e) { return false; }
    }
    // The whole remainder of the file as ONE request body, pulled piece by piece (never more than a piece or two in
    // memory): each piece is checked when it is pulled; a bad piece errors the stream (the request fails, the caller
    // asks the offset and resumes).
    function streamBody(m, ac, st) {
      const ps = m.src.pieces;
      let i = 0;
      let got = 0;
      const sb = m.sb || {};
      return new ReadableStream({
        async pull(ctrl) {
          if (i >= ps.length) { emit({ id: m.id, progress: got, drained: true }); ctrl.close(); return; }   // every piece is in the request
          const p = ps[i++];
          const r = await onePiece(m, ac, st, p);
          if (r.error) { ctrl.error(new Error(String(r.why || r.error))); return; }
          sb.pulled = true;
          ctrl.enqueue(new Uint8Array(r.buf));
          got += p.n;
          emit({ id: m.id, progress: got });
        },
      }, { highWaterMark: 0 });
    }
    // A body this large may be built as one Blob of the checked pieces only below this size (Chrome backs blobs by memory
    // up to a limit, then by disk; beyond this the streaming body is required).
    const BLOB_SAFE = 256 * 1024 * 1024;
    async function run(m) {
      const ac = new AbortController();
      const st = { stopped: false, done: false, pc: null };
      jobs[m.id] = ac;
      halts[m.id] = st;
      try {
        // ACL-2639: the rupload POST sends the whole remainder as ONE request. A streaming body keeps memory flat; where
        // the context cannot stream, a Blob is used only up to BLOB_SAFE, and a larger body is refused before any byte.
        let streaming = false;
        const sb = { pulled: false };
        m.sb = sb;
        if (m.url && m.raw && m.stream) {
          const total = m.src.pieces.reduce((a, p) => a + p.n, 0);
          if (streamSupported()) streaming = true;
          else if (total > Math.min(BLOB_SAFE, Number(m.blobMax) || BLOB_SAFE)) return { error: 'stream_unsupported' };
        }
        const made = streaming ? { parts: [], bytes: 0 } : await pieces(m, ac, st);
        // Non-streaming: from here on `stopPieces` is ignored (all pieces are in), it never touches the POST.
        // Streaming: pieces are pulled DURING the POST, so a service worker taking control (`stopPieces`) errors the
        // stream and the request fails; the caller then asks the service for its offset and resumes.
        if (!streaming) st.done = true;
        if (made.error) return made;
        if (!m.url) return { ok: true, bytes: made.bytes };       // probe: no request to Meta
        if (st.stopped) return { error: 'no_file', why: TAKEN };                  // nothing posted yet
        if (ac.signal.aborted) return { error: 'no_file', why: 'aborted' };        // nothing posted yet
        let body;
        if (m.raw) {
          // ACL-2639: the rupload POST - the bytes are the body (a stream, or a Blob of the checked pieces), headers as documented.
          if (streaming) emit({ id: m.id, progress: 0, streaming: true });
          body = streaming ? streamBody(m, ac, st) : new Blob(made.parts, { type: 'application/octet-stream' });
        } else {
          body = new FormData();
          for (const k of Object.keys(m.fields)) body.append(k, m.fields[k]);
          body.append(m.field, new Blob(made.parts), m.filename);
        }
        let resp;
        let text;
        try {
          resp = await fetch(m.url, Object.assign({ method: 'POST', body: body, credentials: m.cred, mode: 'cors',
                                      cache: 'no-store', redirect: 'error', signal: ac.signal },
                                      m.raw ? { headers: m.raw } : {},
                                      streaming ? { duplex: 'half' } : {},
                                      m.ref ? { referrer: m.ref } : {}));
          text = await resp.text();
        } catch (e) {
          // a streamed POST that fails before ONE piece was pulled was rejected at once (typically: not HTTP/2)
          return { error: ac.signal.aborted ? 'aborted' : 'network', sent: true, ...(streaming && !sb.pulled ? { stream_rejected: true } : {}) };
        }
        const headers = {};
        for (const n of HEADERS) { try { const v = resp.headers.get(n); if (v) headers[n] = v; } catch (e) {} }
        return { status: resp.status, text: text, headers: headers };
      } finally { delete jobs[m.id]; delete halts[m.id]; }
    }
    function abort(id) { const ac = jobs[id]; if (ac) ac.abort(); }
    // ACL-2637: a service worker took control - stop fetching pieces (no_file); a POST already started is left alone.
    function stopPieces(id) {
      const st = halts[id];
      if (!st || st.done) return;
      st.stopped = true;
      try { if (st.pc) st.pc.abort(); } catch (e) {}
    }
    return { run: run, abort: abort, stopPieces: stopPieces };
  }
  const WORKER_GLUE = 'const r = make(fetch, crypto, (d) => self.postMessage(d));'
    + 'self.onmessage = (e) => { const m = e.data || {};'
    + ' if (m.abort !== undefined) { r.abort(m.abort); return; }'
    + ' if (m.stopPieces !== undefined) { r.stopPieces(m.stopPieces); return; }'
    + ' if (m.quit) { self.close(); return; }'
    + ' r.run(m).then((x) => self.postMessage(Object.assign({ id: m.id, done: true }, x)),'
    + ' () => self.postMessage({ id: m.id, done: true, error: "network", sent: true })); };'
    + 'self.postMessage({ ready: true });';
  function workerSource() { return 'const make = ' + makeRunner.toString() + ';' + WORKER_GLUE; }
  let transport = '';              // 'worker' | 'inline' | '' (not probed yet: a worker is tried)
  let inlineRunner = null;
  let worker = null;
  const waiting = {};
  let waitSeq = 0;
  function dropWorker(why) {
    const w = worker;
    worker = null;
    try { if (w) { w.onmessage = null; w.postMessage({ quit: true }); } } catch (e) {}   // the worker closes itself
    try { if (w) w.terminate(); } catch (e) {}                                             // ... or is ended here
    for (const k of Object.keys(waiting)) {
      const f = waiting[k];
      delete waiting[k];
      f({ id: Number(k), done: true, error: 'no_worker', why: why, sent: false });
    }
  }
  // Returns '' when a worker is running, otherwise the reason (CSP, missing API, no answer): the caller decides.
  function ensureWorker() {
    if (worker) return Promise.resolve('');
    if (typeof Worker !== 'function' || typeof Blob !== 'function' || !URL || typeof URL.createObjectURL !== 'function') {
      return Promise.resolve('no worker API');
    }
    return new Promise((resolve) => {
      let url = null;
      let w = null;
      let timer = null;
      const finish = (why) => {
        if (timer !== null) clearTimeout(timer);
        try { if (url) URL.revokeObjectURL(url); } catch (e) {}
        // ACL-2637: a worker the controller left paused (its interception could not be turned on) never reads a
        // message, so `quit` alone would leave it: the Web Worker API call below ends it from this side.
        if (why && w) { try { w.onmessage = null; w.postMessage({ quit: true }); } catch (e) {} try { w.terminate(); } catch (e) {} if (worker === w) worker = null; }
        resolve(why);
      };
      try {
        url = URL.createObjectURL(new Blob([workerSource()], { type: 'text/javascript' }));
        w = new Worker(url);
      } catch (e) {
        finish('worker construct failed: ' + String((e && e.name) || 'error') + ': ' + String((e && e.message) || '').slice(0, 100));
        return;
      }
      w.onmessage = (ev) => {
        const d = ev.data || {};
        if (d.ready) { worker = w; finish(''); return; }
        const f = waiting[d.id];
        if (!f) return;
        if (d.done) { delete waiting[d.id]; f(d); } else if (typeof f.onprogress === 'function') f.onprogress(d.progress, d);
      };
      w.onerror = (ev) => {
        const msg = String((ev && ev.message) || '').slice(0, 100);
        if (worker === w) dropWorker('worker crashed: ' + msg); else finish('worker error event before ready: ' + msg);
      };
      timer = setTimeout(() => finish('worker created but sent no ready message in 8 s (no error event)'), 8000);
    });
  }
  // A page controlled by a service worker may have our same-origin piece requests answered (or passed on) by it, outside
  // the CDP Fetch interception: neither the worker nor the inline mode may run then (the run compresses instead).
  function swControlled() {
    try { return typeof navigator !== 'undefined' && !!(navigator.serviceWorker && navigator.serviceWorker.controller); }
    catch (e) { return false; }
  }
  // Inline mode: the same runner in this world. Bytes still never go through base64 or the main thread's decoder:
  // each piece is a fetch() answered by the controller (CDP Fetch), kept as a Blob; only one piece at a time is hashed.
  const inlineJobs = Object.create(null);
  async function runInline(m, job) {
    if (swControlled()) return { error: 'no_worker', why: 'page is controlled by a service worker' };
    if (job && job.aborted) return { error: 'aborted' };
    if (typeof fetch !== 'function' || typeof crypto === 'undefined' || !crypto.subtle) return { error: 'no_worker', why: 'inline: no fetch/crypto' };
    if (!inlineRunner) {
      inlineRunner = makeRunner(fetch, crypto, (d) => {
        const j = inlineJobs[d.id];
        if (j) { if (typeof d.progress === 'number') j.progress = d.progress; if (d.streaming) j.streaming = true; if (d.drained) j.drained = true; }
      }, swControlled);
    }
    const id = ++waitSeq;
    if (job) { job.wid = id; inlineJobs[id] = job; }
    const base = location.origin + WRITE.upload.serve_prefix + m.src.token + '/';
    try { return await inlineRunner.run(Object.assign({ id: id, base: base }, m)); } finally { delete inlineJobs[id]; }
  }
  async function runInWorker(m, job) {
    if (swControlled()) return { error: 'no_worker', why: 'page is controlled by a service worker' };
    if (transport === 'inline') return runInline(m, job);
    const why = await ensureWorker();
    if (why) return { error: 'no_worker', why: why };
    if (job && job.aborted) return { error: 'aborted' };
    const id = ++waitSeq;
    const base = location.origin + WRITE.upload.serve_prefix + m.src.token + '/';
    const msg = Object.assign({ id: id, base: base }, m);
    // ACL-2637: a service worker that takes control while pieces are still being fetched stops the job before any
    // more pieces move (nothing was posted yet: no_file). `stopPieces` is not `abort`: the worker ignores it once the
    // pieces are in, so a POST that has started is never cancelled by it (no 'aborted, sent' -> no unknown result).
    const onTake = () => { try { if (worker) worker.postMessage({ stopPieces: id }); } catch (e) {} };
    const sw = (typeof navigator !== 'undefined' && navigator.serviceWorker) || null;
    try { if (sw && typeof sw.addEventListener === 'function') sw.addEventListener('controllerchange', onTake); } catch (e) {}
    const r = await new Promise((resolve) => {
      const f = resolve;
      if (job) f.onprogress = (n, d) => { if (typeof n === 'number') job.progress = n; if (d && d.streaming) job.streaming = true; if (d && d.drained) job.drained = true; };
      waiting[id] = f;
      if (job) job.wid = id;
      try { worker.postMessage(msg); } catch (e) { delete waiting[id]; resolve({ error: 'no_worker', why: 'worker refused the job' }); }
    });
    try { if (sw && typeof sw.removeEventListener === 'function') sw.removeEventListener('controllerchange', onTake); } catch (e) {}
    return r;
  }
  // Local self-test of the worker data path (CSP, worker session interception, piece hash): no request to Meta.
  async function probeWorker(spec) {
    if (retired || !WRITE || WRITE.form_photo_only) return { error: 'no_worker', why: 'read only' };
    const why = sourceOk(spec && spec.source);
    if (why) return { error: 'no_worker', why: why };
    // Stage 1: a Web Worker (CSP worker-src, creation, start, session interception, piece hash). Every reason is kept
    // (and any CSP violation the document reports meanwhile), so a failed probe says exactly where it stopped.
    const csp = [];
    const onCsp = (ev) => { if (csp.length < 3) csp.push(String(ev.effectiveDirective || ev.violatedDirective || '?').slice(0, 30) + ' blocked ' + String(ev.blockedURI || '?').slice(0, 20)); };
    try { if (document && typeof document.addEventListener === 'function') document.addEventListener('securitypolicyviolation', onCsp); } catch (e) {}
    const notes = [];
    let result = null;
    try {
      transport = '';
      // ACL-2637: a light document (the clean upload tab, `/__acl_work`) runs no app on its main thread, so the
      // inline runner is the intended mode there: no worker is started (no worker session to intercept, no wait).
      const inlineOnly = !!(spec && spec.inline_only);
      const got = inlineOnly ? { error: 'skipped' } : await runInWorker({ src: spec.source }, null);
      if (!got.error) { transport = 'worker'; result = { ok: true, bytes: got.bytes, mode: 'worker' }; }
      else if (!inlineOnly) notes.push('worker: ' + String(got.why || got.error).slice(0, 140));
      if (!result) {
        // Stage 2: the same runner in this world (no worker needed; pieces are still fetch() answers from the controller).
        transport = 'inline';
        const inl = await runInline({ src: spec.source }, null);
        if (!inl.error) result = { ok: true, bytes: inl.bytes, mode: 'inline', intended: inlineOnly,
                                   worker_why: notes.join('; ') + (csp.length ? ' [CSP: ' + csp.join(', ') + ']' : '') };
        else { transport = ''; notes.push('inline: ' + String(inl.why || inl.error).slice(0, 140)); }
      }
    } finally {
      try { if (document && typeof document.removeEventListener === 'function') document.removeEventListener('securitypolicyviolation', onCsp); } catch (e) {}
    }
    if (result) return result;
    // ACL-2637: `controlled` tells Python that THIS page is controlled by a service worker (a clean tab may help).
    return { error: 'no_worker', controlled: swControlled(),
             why: (notes.join('; ') + (csp.length ? ' [CSP: ' + csp.join(', ') + ']' : '')).slice(0, 400) };
  }

  // Задания записи с файлом: `startCall` сразу отдаёт id, `poll` читает прогресс
  // (локально, к Meta не ходит), `abort` рвёт отправку. Проверки политики — те же
  // (`write(spec, job)`), здесь ничего не ослаблено.
  const jobs = {};
  let jobSeq = 0;
  function startCall(spec) {
    if (retired) return { error: 'retired' };
    if (!WRITE || !spec || spec.method !== 'POST') return { error: 'read_only' };
    if (!spec.files || !Object.keys(spec.files).length) return { error: 'bad_option' };
    for (const k of Object.keys(jobs)) {
      if (jobs[k].state !== 'running' && Object.keys(jobs).length > 8) delete jobs[k];
    }
    for (const k of Object.keys(jobs)) if (jobs[k].state === 'running') return { error: 'bad_option' };
    const id = 'j' + (++jobSeq);
    const job = { state: 'running', xhr: null, aborted: false, result: null };
    jobs[id] = job;
    write(spec, job).then(
      (r) => { job.result = r; job.state = (r && r.error) ? 'error' : 'done'; },
      () => { job.result = { error: 'network' }; job.state = 'error'; });
    return { job: id };
  }
  function poll(id) {
    const j = jobs[String(id)];
    if (!j) return { state: 'error', result: { error: 'no_job' } };
    if (j.state === 'running') return { state: 'running', progress: j.progress || 0, stream: j.streaming === true, drained: j.drained === true };
    return { state: j.state, result: j.result };
  }
  function abort(id) {
    const j = jobs[String(id)];
    if (!j) return { ok: false };
    j.aborted = true;
    try { if (j.xhr) j.xhr.abort(); } catch (e) {}
    try { if (j.wid && transport !== 'inline' && worker) worker.postMessage({ abort: j.wid }); } catch (e) {}
    try { if (j.wid && inlineRunner) inlineRunner.abort(j.wid); } catch (e) {}
    return { ok: true };
  }

  // ACL-2533: загрузка фона формы лидов - НЕ Graph, а тот же запрос, что шлёт сам Ads Manager
  // (`/ads/leadgen/upload/photo/`), с этой вкладки, по сессии пользователя, от имени закреплённой Страницы.
  // Зеркало write_policy.check_form_photo_upload. fb_dtsg/lsd читаются здесь и наружу не выходят.
  function checkPhoto(P, spec) {
    if (!P || typeof P.url !== 'string' || typeof P.host !== 'string' || !Array.isArray(P.mimes)
        || typeof P.max_bytes !== 'number' || typeof P.page_re !== 'string') return 'photo_policy';
    if (location.hostname !== P.host || location.protocol !== 'https:') return 'photo_host';
    const pageRe = new RegExp(P.page_re);
    if (!P.page || !pageRe.test(String(P.page))) return 'photo_no_page';
    if (!spec || typeof spec.av !== 'string' || !pageRe.test(spec.av)) return 'photo_av';
    if (spec.av !== String(P.page)) return 'photo_page';
    if (P.mimes.indexOf(spec.mime) < 0) return 'photo_type';
    const expect = spec.expect || {};
    if (typeof expect.bytes !== 'number' || expect.bytes < 1 || expect.bytes > P.max_bytes) return 'photo_size';
    if (!/^[a-z0-9_]{1,40}$/.test(String(spec.stage || ''))) return 'photo_stage';
    return null;
  }

  function pageSecrets() {
    let dtsg = '';
    let lsd = '';
    let user = '';
    try {
      const el = document.querySelector('input[name="fb_dtsg"]');
      if (el && el.value) dtsg = String(el.value);
    } catch (e) {}
    const scripts = document.scripts || [];
    for (let i = 0; i < scripts.length && !(dtsg && lsd && user); i++) {
      const t = scripts[i].textContent || '';
      if (t.length < 20 || t.length > 3000000) continue;
      let m;
      if (!dtsg && (m = /\["DTSGInitialData",\[\],\{"token":"([^"]{8,200})"/.exec(t))) dtsg = m[1];
      if (!lsd && (m = /\["LSD",\[\],\{"token":"([^"]{4,100})"/.exec(t))) lsd = m[1];
      if (!user && (m = /"USER_ID":"([0-9]{1,25})"/.exec(t))) user = m[1];
    }
    if (!/^[A-Za-z0-9_:\-]{8,200}$/.test(dtsg) || !/^[A-Za-z0-9_\-]{4,100}$/.test(lsd)
        || !/^[1-9][0-9]{0,24}$/.test(user)) return null;
    return { dtsg: dtsg, lsd: lsd, user: user };
  }

  async function uploadFormPhoto(spec) {
    if (retired) return { error: 'retired' };
    const refused = (why) => ({ error: 'write_refused', why: why });
    const P = WRITE && WRITE.form_photo;
    const why = checkPhoto(P, spec);
    if (why) return refused(why);
    const id = String(spec.stage);
    const parts = staged[id];
    if (!parts || !parts.length) return { error: 'no_file' };
    try {
      const blob = new Blob(parts, { type: spec.mime });
      if (blob.size !== spec.expect.bytes || blob.size > P.max_bytes) return refused('file_size');
      try {
        const digest = await crypto.subtle.digest('SHA-256', await blob.arrayBuffer());
        const hex = Array.from(new Uint8Array(digest)).map((b) => b.toString(16).padStart(2, '0')).join('');
        if (hex !== String(spec.expect.sha256 || '')) return refused('file_hash');
      } catch (e) { return refused('file_hash'); }
      const sec = pageSecrets();
      if (!sec) return { error: 'no_session' };
      if (typeof fetch !== 'function') return { error: 'no_fetch' };
      let sum = 0;
      for (let i = 0; i < sec.dtsg.length; i++) sum += sec.dtsg.charCodeAt(i);
      const q = new URLSearchParams();
      q.set('av', P.page); q.set('__user', sec.user); q.set('__a', '1');
      q.set('fb_dtsg', sec.dtsg); q.set('jazoest', '2' + sum); q.set('lsd', sec.lsd);
      const body = new FormData();
      body.append('fb_dtsg', sec.dtsg);
      const rnd = Array.from(crypto.getRandomValues(new Uint8Array(8))).map((b) => b.toString(16).padStart(2, '0')).join('');
      body.append('file', blob, rnd + (spec.mime === 'image/png' ? '.png' : '.jpg'));
      const scrub = (text) => {
        let out = clean(text);
        for (const v of [sec.dtsg, sec.lsd]) out = out.split(v).join('<hidden>');
        return out;
      };
      const controller = typeof AbortController === 'function' ? new AbortController() : null;
      const timer = controller ? setTimeout(() => controller.abort(), 120000) : null;
      let resp;
      let text;
      try {
        // One request: no redirects, no retry; the cookies are the page's own (same origin).
        resp = await fetch(P.url + '?' + q.toString(), {
          method: 'POST', body: body, credentials: 'same-origin', cache: 'no-store', redirect: 'error',
          headers: { 'x-fb-lsd': sec.lsd }, ...(controller ? { signal: controller.signal } : {}) });
        text = await resp.text();
      } catch (e) {
        return { error: (controller && controller.signal.aborted) ? 'network_timeout' : 'network' };
      } finally {
        if (timer !== null) clearTimeout(timer);
      }
      text = scrub(text).replace(/^\s*for\s*\(;;\);\s*/, '');
      let parsed;
      try { parsed = JSON.parse(text); } catch (e) { parsed = null; }
      const photo = parsed && parsed.payload && parsed.payload.photo;
      if (photo && /^[0-9]{1,25}$/.test(String(photo.id))) {
        const num = (v) => (typeof v === 'number' && isFinite(v) && v > 0 ? Math.floor(v) : 0);
        // Only the id and the size leave the helper; the CDN address (`src`) is dropped.
        return { ok: true, photo_id: String(photo.id), width: num(photo.width), height: num(photo.height) };
      }
      let reason = '';
      if (parsed && typeof parsed === 'object') {
        reason = [parsed.errorSummary, parsed.errorDescription].filter((x) => typeof x === 'string' && x).join(': ');
      }
      if (!reason) reason = 'HTTP ' + resp.status + ', unexpected reply';
      return { error: 'upload_refused', text: reason.slice(0, 300), status: resp.status };
    } finally {
      unstage(id);
    }
  }

  // Общая отправка записи: политика уже проверена (цепочка act_X или цепочка форм).
  async function post(path, params, want, blob, spec, files, job) {
    scanFast(); scanHtml();
    if (!token) return { error: 'no_token', state: state() };
    if (typeof fetch !== 'function') return { error: 'no_fetch' };
    const hostMode = spec.host === undefined ? 'captured' : spec.host;
    const credMode = spec.credentials === undefined ? 'captured' : spec.credentials;
    if (['captured', 'public'].indexOf(hostMode) < 0) return { error: 'bad_option' };
    if (['captured', 'include', 'omit'].indexOf(credMode) < 0) return { error: 'bad_option' };
    const useHost = hostMode === 'public' ? 'graph.facebook.com' : host;
    const cred = credentialsFor(credMode);
    let body;
    if (spec.source !== undefined && !blob) {
      body = null;                       // the worker builds the multipart body from the pieces it fetched
    } else if (blob) {
      body = new FormData();
      for (const k of Object.keys(params)) {
        const v = params[k];
        body.append(k, typeof v === 'string' ? v : JSON.stringify(v));
      }
      body.append('access_token', token);
      body.append(want, blob, String(spec.filename || 'upload').replace(/[^A-Za-z0-9_.\-]/g, '_').slice(0, 80));
    } else {
      body = new URLSearchParams();
      for (const k of Object.keys(params)) {
        const v = params[k];
        body.set(k, typeof v === 'string' ? v : JSON.stringify(v));
      }
      body.set('access_token', token);
    }
    // Токен — в теле, не в адресе. Один запрос, без повтора и перенаправлений.
    const url = 'https://' + useHost + (version ? '/' + version : '') + path;
    const endpoint = { host: useHost, version: version, credentials: cred };
    let resp = null;
    let text = '';
    if (job && spec.source !== undefined && !blob) {
      // ACL-2629: the Web Worker fetches the pieces from the controller, checks them and sends the POST itself.
      if (job.aborted) return { error: 'aborted' };
      const fields = {};
      for (const k of Object.keys(params)) {
        const v = params[k];
        fields[k] = typeof v === 'string' ? v : JSON.stringify(v);
      }
      fields.access_token = token;
      const got = await runInWorker({ url: url, cred: cred, fields: fields, field: want, raw: null,
                                      pieceMs: Math.max(1000, Math.min(120000, Number(spec.piece_ms) || 60000)),
                                      ref: refOpt(spec).referrer || '',
                                      filename: String(spec.filename || 'chunk').replace(/[^A-Za-z0-9_.\-]/g, '_').slice(0, 80),
                                      src: spec.source }, job);
      if (got.error) {
        if (got.error === 'no_file' || got.error === 'no_worker') return { error: 'no_file', why: String(got.why || got.error).slice(0, 120), endpoint: endpoint };
        const why = job.aborted ? 'aborted' : (got.error === 'redirected' ? 'redirected' : 'network');
        return { error: why, state: state(), endpoint: endpoint };
      }
      resp = { status: got.status, headers: { get: (n) => (got.headers || {})[String(n).toLowerCase()] || null } };
      text = got.text;
    } else if (job && blob) {
      // ACL-1899: файл уходит через XMLHttpRequest — он отдаёт `upload.onprogress`.
      // Те же правила, что у fetch: один запрос, без повтора, без перенаправлений.
      if (typeof XMLHttpRequest !== 'function') { unstage(files[want]); return { error: 'no_fetch' }; }
      if (job.aborted) { unstage(files[want]); return { error: 'aborted' }; }
      let got = null;
      try { got = await sendXhr(url, body, cred, job); }
      catch (e) {
        unstage(files[want]);
        const why = job.aborted ? 'aborted' : (e && e.message === 'redirect' ? 'redirected' : 'network');
        return { error: why, state: state(), endpoint: endpoint };
      }
      unstage(files[want]);
      resp = { status: got.status };
      text = got.text;
    } else {
      // ACL-2338: a write without a file has its own deadline, shorter than the CDP one (`post_timeout_ms`).
      // At the deadline the request is ABORTED in the page, so the first POST is finished (cancelled) before
      // Python reads back and, if nothing is there, sends once more; the answer is `network_timeout`.
      const limitMs = Number(spec.post_timeout_ms) || 0;
      const controller = limitMs > 0 && typeof AbortController === 'function' ? new AbortController() : null;
      const expired = {};
      let timer = null;
      const deadline = limitMs > 0 ? new Promise((resolve) => {
        timer = setTimeout(() => { resolve(expired); if (controller) controller.abort(); }, limitMs);
      }) : null;
      const within = (p) => deadline ? Promise.race([p, deadline]) : p;
      try {
        try {
          resp = await within(fetch(url, { method: 'POST', body: body, credentials: cred, mode: 'cors',
                                           cache: 'no-store', redirect: 'error', ...refOpt(spec),
                                           ...(controller ? { signal: controller.signal } : {}) }));
          if (resp === expired) return { error: 'network_timeout', endpoint: endpoint };
        } catch (e) {
          if (want) unstage(files[want]);
          if (controller && controller.signal.aborted) return { error: 'network_timeout', endpoint: endpoint };
          return { error: 'network', state: state(), endpoint: endpoint };
        }
        if (want) unstage(files[want]);
        try {
          text = await within(resp.text());
          if (text === expired) return { error: 'network_timeout', endpoint: endpoint };
        } catch (e) {
          if (controller && controller.signal.aborted) return { error: 'network_timeout', endpoint: endpoint };
          return { error: 'network', status: resp.status };
        }
      } finally {
        if (timer !== null) clearTimeout(timer);
        if (controller) controller.abort();
      }
    }
    text = clean(text);
    let parsed;
    try { parsed = JSON.parse(text); } catch (e) { parsed = { non_json: text.slice(0, 300) }; }
    const headers = {};
    for (const name of HEADERS) {
      try { const v = resp.headers.get(name); if (v) headers[name] = clean(v); } catch (e) {}
    }
    return { status: resp.status, body: parsed, headers: headers, endpoint: endpoint };
  }

  // ACL-2639: the address of one request to the resumable service; '' when the page gave no service or session token.
  // The host of one upload is PINNED by its path on the first request: a regional service that shows up later must not
  // switch an upload already started on the generic host (and vice versa). `want` (a continuation) names the host kind
  // an earlier run used. Returns { url, kind, host } or null.
  const hostPin = Object.create(null);
  function ruploadUrl(path, want) {
    scanUpload();
    if (!dtsgAg || !dtsgOk(dtsgAg) || !UPLOAD) return null;
    const regional = (rsvc && rsvcOk(rsvc.name, rsvc.domain)) ? rsvc.name + '.' + rsvc.domain : '';
    const pin = hostPin[path];
    const kind = pin ? pin.kind : ((want === 'regional' || want === 'generic') ? want : (regional ? 'regional' : 'generic'));
    // a pinned upload keeps the very host STRING it started on, whatever the page announces later
    const host = pin ? pin.host : (kind === 'regional' ? regional : UPLOAD.generic_host);
    if (typeof host !== 'string' || !/^rupload(?:-[a-z0-9-]{1,30}\.up)?\.facebook\.com$/.test(host)) return null;
    if (!pin) hostPin[path] = { kind: kind, host: host };
    return { url: 'https://' + host + path + '?fb_dtsg_ag=' + encodeURIComponent(dtsgAg) + '&__a=1', kind: kind, host: host };
  }
  function uploadService() {
    scanUpload();
    return { ok: !!dtsgAg };          // the regional service is optional: the generic host works with the token
  }
  // ACL-2639: which of the two upload values the helper has (booleans only, never the values).
  function uploadParts() {
    scanUpload();
    return { service: !!rsvc, token: !!dtsgAg, generic: !!dtsgAg && !rsvc };
  }
  // ACL-2639: the page's module registry is invisible to this isolated world; Python reads two fixed values in the main
  // world and hands them in here. Only values that pass the policy's own patterns are kept; anything else is ignored.
  function setUploadService(name, domain, dtsg) {
    if (retired || !UPLOAD) return uploadParts();
    if (!rsvc && rsvcOk(name, domain)) rsvc = { name: name, domain: domain };
    if (!dtsgAg && dtsgOk(dtsg)) dtsgAg = dtsg;
    return uploadParts();
  }
  // Read the page's upload values again (the old ones stay if the page shows none: a light or clean tab).
  function refreshUpload() {
    const keepD = dtsgAg;
    const keepR = rsvc;
    let d = '';
    let r = null;
    // The page's live module values (only where `require` is visible: the page's own world); validated like a scan.
    try {
      if (typeof require === 'function') {
        const t = require('DTSGInitData');
        if (t && dtsgOk(t.async_get_token)) d = t.async_get_token;
        const c = require('AdsVideoUploadConfig');
        if (c && rsvcOk(c.resumable_service_name, c.resumable_service_domain)) r = { name: c.resumable_service_name, domain: c.resumable_service_domain };
      }
    } catch (e) {}
    dtsgAg = d;
    rsvc = r;
    scanUpload();                          // inline scripts of the page for what the modules did not give
    if (!dtsgAg) dtsgAg = keepD;           // a tab without the Ads Manager page keeps its current values
    if (!rsvc) rsvc = keepR;
    return { ok: !!dtsgAg };
  }
  async function ruploadReply(resp, text, u) {
    text = clean(text);
    let parsed;
    try { parsed = JSON.parse(text.replace(/^\s*for\s*\(;;\);\s*/, '')); } catch (e) { parsed = { non_json: text.slice(0, 300) }; }
    return { status: resp.status, body: parsed, headers: {}, host_kind: u ? u.kind : '', endpoint: { host: u ? u.host : '', credentials: 'include' } };
  }
  // GET: how many bytes Meta holds of this upload (the resume point). One request, no redirect, own deadline.
  async function ruploadGet(spec) {
    const refused = (why) => ({ error: 'write_refused', why: why });
    if (retired) return { error: 'retired' };
    if (!WRITE || WRITE.form_photo_only) return { error: 'read_only' };
    if (spec.method !== 'GET') return refused('method');
    const why = ruploadOk(spec);
    if (why) return refused(why);
    const u = ruploadUrl(spec.path, spec.host_kind);
    if (!u) return refused('upload_service');
    const url = u.url;
    if (typeof fetch !== 'function') return { error: 'no_fetch' };
    const controller = typeof AbortController === 'function' ? new AbortController() : null;
    const limit = Math.max(1, Math.min(30000, Number(spec.timeout_ms) || 15000));
    const timer = controller ? setTimeout(() => controller.abort(), limit) : null;
    let resp;
    let text;
    try {
      resp = await fetch(url, { method: 'GET', credentials: 'include', mode: 'cors', cache: 'no-store', redirect: 'error',
                                ...refOpt(spec), ...(controller ? { signal: controller.signal } : {}) });
      text = await resp.text();
    } catch (e) {
      return { error: (controller && controller.signal.aborted) ? 'network_timeout' : 'network' };
    } finally {
      if (timer !== null) clearTimeout(timer);
    }
    return ruploadReply(resp, text, u);
  }
  // POST: one segment of the file (pieces served by the controller, checked, sent by the worker) with the session cookies.
  async function ruploadPost(spec, job) {
    const refused = (why) => ({ error: 'write_refused', why: why });
    if (!job) return refused('source');                         // a served body may only be sent by a job
    const why = ruploadOk(spec);
    if (why) return refused(why);
    const R = WRITE.rupload;
    const bad = sourceOk(spec.source, (spec.expect || {}).bytes, R.segment_max);
    if (bad) return refused(bad);
    const u = ruploadUrl(spec.path, spec.host_kind);
    if (!u) return refused('upload_service');
    const url = u.url;
    const raw = { 'offset': String(spec.headers.offset), 'X-Entity-Length': String(spec.headers['X-Entity-Length']),
                  'X-Entity-Type': R.type };
    if (job.aborted) return { error: 'aborted' };
    const got = await runInWorker({ url: url, cred: 'include', fields: {}, field: R.field, raw: raw, stream: true, blobMax: R.blob_safe,
                                    pieceMs: Math.max(1000, Math.min(120000, Number(spec.piece_ms) || 60000)),
                                    ref: refOpt(spec).referrer || '', filename: '', src: spec.source }, job);
    if (got.error) {
      if (got.error === 'no_file' || got.error === 'no_worker') return { error: 'no_file', why: String(got.why || got.error).slice(0, 120) };
      if (got.error === 'stream_unsupported') return refused('stream_unsupported');
      return { error: job.aborted ? 'aborted' : (got.error === 'redirected' ? 'redirected' : 'network'), state: state(),
               ...(got.stream_rejected ? { stream_rejected: true } : {}) };
    }
    return ruploadReply({ status: got.status }, got.text, u);
  }

  async function call(spec) {
    if (retired) return { error: 'retired' };
    if (spec && spec.kind === 'rupload') return spec.method === 'GET' ? ruploadGet(spec) : write(spec);
    if (spec && spec.method === 'POST') return write(spec);
    if (!spec || spec.method !== 'GET') return { error: 'read_only' };
    const path = String(spec.path || '');
    if (!/^\/[A-Za-z0-9_\/.\-]*$/.test(path) || path.indexOf('..') >= 0) return { error: 'bad_path' };
    const params = spec.params || {};
    for (const k of Object.keys(params)) {
      if (!KEY_RE.test(String(k))) return { error: 'forbidden_param' };
      if (FORBIDDEN.indexOf(String(k).toLowerCase()) >= 0) return { error: 'forbidden_param' };
    }
    const hostMode = spec.host === undefined ? 'captured' : spec.host;
    const credMode = spec.credentials === undefined ? 'captured' : spec.credentials;
    if (['captured', 'public'].indexOf(hostMode) < 0) return { error: 'bad_option' };
    if (['captured', 'include', 'omit'].indexOf(credMode) < 0) return { error: 'bad_option' };
    scanFast();
    if (!token) scanHtml();
    if (!token) return { error: 'no_token', state: state() };
    if (typeof fetch !== 'function') return { error: 'no_fetch' };
    const useHost = hostMode === 'public' ? 'graph.facebook.com' : host;
    const cred = credentialsFor(credMode);
    const q = new URLSearchParams();
    for (const k of Object.keys(params)) {
      const v = params[k];
      q.set(k, typeof v === 'string' ? v : JSON.stringify(v));
    }
    q.set('access_token', token);
    const url = 'https://' + useHost + (version ? '/' + version : '') + path + '?' + q.toString();
    const endpoint = { host: useHost, version: version, credentials: cred };
    // Один запрос, без повтора; перенаправления не идём (`redirect: 'error'`):
    // ответ — только сам Graph. `fetch` отдельного мира — родной, мимо обёрток
    // страницы.
    let resp = null, text = '', timer = null;
    const controller = typeof AbortController === 'function' ? new AbortController() : null;
    const expired = {};
    const limit = Math.max(1, Math.min(30000, Number(spec.timeout_ms) || 15000));
    const deadline = new Promise((resolve) => {
      timer = setTimeout(() => { resolve(expired); if (controller) controller.abort(); }, limit);
    });
    try {
      resp = await Promise.race([fetch(url, { method: 'GET', credentials: cred, mode: 'cors',
                         cache: 'no-store', redirect: 'error', ...refOpt(spec),
                         ...(controller ? {signal: controller.signal} : {}) }), deadline]);
      if (resp === expired) return {error: 'network_timeout', endpoint: endpoint};
      text = await Promise.race([resp.text(), deadline]);
      if (text === expired) return {error: 'network_timeout', endpoint: endpoint};
    } catch (e) {
      return { error: 'network', state: state(), endpoint: endpoint };
    } finally {
      if (timer !== null) clearTimeout(timer);
      if (controller) controller.abort();
    }
    text = clean(text);
    let body;
    try { body = JSON.parse(text); } catch (e) { body = { non_json: text.slice(0, 300) }; }
    const headers = {};
    for (const name of HEADERS) {
      try { const v = resp.headers.get(name); if (v) headers[name] = clean(v); } catch (e) {}
    }
    return { status: resp.status, body: body, headers: headers, endpoint: endpoint };
  }

  async function validatePage(spec) {
    const refused = (why) => ({ error: 'validation_refused', why: why });
    if (retired) return { error: 'retired' };
    if (!VALIDATE_ACT || !/^act_[0-9]{5,}$/.test(VALIDATE_ACT)) return refused('account');
    if (!spec || Object.keys(spec).some((k) => !['page_id', 'link', 'host', 'credentials', 'referrer'].includes(k))) return refused('key');
    if (typeof spec.page_id !== 'string' || !/^[0-9]{1,25}$/.test(spec.page_id)) return refused('page');
    const link = spec.link || 'https://www.facebook.com/';
    if (typeof link !== 'string' || link.length > 2048 || /[\s\x00-\x1f]/.test(link)) return refused('link');
    let url;
    try { url = new URL(link); } catch (e) { return refused('link'); }
    if (!['http:', 'https:'].includes(url.protocol) || !url.hostname || url.username || url.password) return refused('link');
    const params = { name: 'ACL Page access validation',
      object_story_spec: { page_id: spec.page_id, link_data: { link: link } },
      execution_options: ['validate_only'] };
    // Fixed edge/option; no files, object creation, forms or caller-supplied params.
    return post('/' + VALIDATE_ACT + '/adcreatives', params, null, null, spec, {}, null);
  }

  // ACL-2344: hand the captured token to the helper of ANOTHER world of the same origin (a light work
  // tab, or a new world of that tab). Channel name, nonce and ack name are random per hand-over and known
  // only to Python; neither the token nor the channel names leave this world - only status codes do.
  // The receiver listens once, for a limited time: the first message with the right nonce closes the
  // channel whether it is valid or not; a timeout or `stopListen()` closes it too.
  const HOST_RE = /^(?:[a-z0-9]+-)?graph\.facebook\.com$/i;
  const VER_RE = /^(v\d+\.\d+)?$/;
  const SECRET_RE = /^[A-Za-z0-9_-]{16,64}$/;
  let listening = null;
  let listenResult = 'idle';
  function stopListening(result) {
    if (!listening) return;
    try { listening.ch.close(); } catch (x) {}
    if (listening.timer !== null) clearTimeout(listening.timer);
    listening = null;
    listenResult = result;
  }
  function listen(name, nonce, ack, ttlMs, uploadOnly) {
    if (retired) return 'retired';
    if (token && uploadOnly !== true) return 'has_token';
    if (!token && uploadOnly === true) return 'no_token';
    if (listening) return 'busy';
    if (typeof BroadcastChannel !== 'function') return 'no_channel';
    if (![name, nonce, ack].every((v) => typeof v === 'string' && SECRET_RE.test(v))) return 'bad_args';
    const ttl = Math.max(1000, Math.min(30000, Number(ttlMs) || 15000));
    const ch = new BroadcastChannel(name);
    listening = { ch: ch, timer: null };
    listenResult = 'listening';
    listening.timer = setTimeout(() => stopListening('expired'), ttl);
    ch.onmessage = (e) => {
      const d = e.data;
      if (!d || typeof d !== 'object' || d.n !== nonce) return;      // not this hand-over: ignore
      // upload-only: the SAME session token comes again with fresh upload values; nothing else is replaced
      if (uploadOnly === true && !retired && token && d.t === token) {
        if (dtsgOk(d.d)) dtsgAg = d.d;
        if (d.r && typeof d.r === 'object' && rsvcOk(d.r.name, d.r.domain)) rsvc = { name: d.r.name, domain: d.r.domain };
        stopListening('received');
        try { const a = new BroadcastChannel(ack); a.postMessage({ ack: nonce }); a.close(); } catch (x) {}
        return;
      }
      const ok = !token && !retired && typeof d.t === 'string' && TOKEN_RE.test(d.t)
        && typeof d.h === 'string' && HOST_RE.test(d.h) && typeof d.v === 'string' && VER_RE.test(d.v);
      if (ok) {
        token = d.t; host = d.h.toLowerCase(); version = d.v; source = 'handover';
        // ACL-2639: the upload page's values come along (optional; each is validated by the policy's own pattern).
        if (dtsgOk(d.d)) dtsgAg = d.d;
        if (d.r && typeof d.r === 'object' && rsvcOk(d.r.name, d.r.domain)) rsvc = { name: d.r.name, domain: d.r.domain };
        amRequest = { via: 'handover', method: 'GET', credentials: 'include', path: '', params: [] };
      }
      stopListening(ok ? 'received' : 'rejected');                   // the nonce is used once, either way
      if (ok) { try { const a = new BroadcastChannel(ack); a.postMessage({ ack: nonce }); a.close(); } catch (x) {} }
    };
    return 'listening';
  }
  function listenStatus() { return listening ? 'listening' : listenResult; }
  function stopListen() { stopListening('stopped'); return listenResult; }
  async function handOver(name, nonce, ack, waitMs) {
    scanFast(); scanHtml(); scanUpload();
    if (retired) return 'retired';
    if (!token) return 'no_token';
    if (typeof BroadcastChannel !== 'function') return 'no_channel';
    if (![name, nonce, ack].every((v) => typeof v === 'string' && SECRET_RE.test(v))) return 'bad_args';
    const wait = Math.max(500, Math.min(15000, Number(waitMs) || 8000));
    let timer = null;
    let a = null;
    const acked = new Promise((resolve) => {
      a = new BroadcastChannel(ack);
      a.onmessage = (e) => { if (e.data && e.data.ack === nonce) resolve('acked'); };
      timer = setTimeout(() => resolve('no_ack'), wait);
    });
    const ch = new BroadcastChannel(name);
    try { ch.postMessage({ n: nonce, t: token, h: host, v: version, d: dtsgAg || undefined, r: rsvc || undefined }); } finally { ch.close(); }
    const result = await acked;
    if (timer !== null) clearTimeout(timer);
    try { a.close(); } catch (x) {}
    return result;
  }

  function probe() { scanFast(); scanHtml(); return state(); }
  function retire() { retired = true; token = null; dtsgAg = ''; rsvc = null; for (const k of Object.keys(hostPin)) delete hostPin[k]; stopListening('retired'); return true; }

  g[NAME] = Object.freeze({ call: call, state: state, probe: probe, retire: retire,
                          listen: listen, listenStatus: listenStatus, stopListen: stopListen,
                          handOver: handOver,
                          validatePage: validatePage, uploadFormPhoto: uploadFormPhoto,
                          stage: stage, unstage: unstage, probeWorker: probeWorker, uploadService: uploadService, refreshUpload: refreshUpload,
                          uploadParts: uploadParts, setUploadService: setUploadService,
                          startCall: startCall, poll: poll, abort: abort });
})();
"""


def _upload_value_policy() -> dict:
    """ACL-2639: only the patterns that validate the upload service name/domain and the session token."""
    from src.fb_api import write_policy as _wp

    return {"name_re": _wp.RUPLOAD_NAME_RE.pattern, "domain": _wp.RUPLOAD_DOMAIN, "dtsg_re": _wp.RUPLOAD_DTSG_RE.pattern,
            "generic_host": _wp.RUPLOAD_GENERIC_HOST}


def _state_signal(state: Any) -> str:
    """ACL-3106: the sanitized page address of a helper state (host + path), for a stop's signal."""
    if not isinstance(state, dict):
        return ""
    return stop_signal(host=str(state.get("host") or ""), path=str(state.get("path") or ""))


def helper_source(name: str, write_policy: dict | None = None, validation_act: str | None = None) -> str:
    """Исходник помощника. `write_policy` — только у создателя кампаний (ACL-1761)."""
    return (_HELPER_JS.replace("__NAME__", json.dumps(name))
            .replace("__WRITE__", json.dumps(write_policy) if write_policy else "null")
            .replace("__UPLOAD__", json.dumps(_upload_value_policy()))
            .replace("__VALIDATE_ACT__", json.dumps(validation_act))
            .replace("__LOCK_HOSTS__", json.dumps(list(LOCK_HOSTS)))
            .replace("__LOCK_FIRST__", json.dumps(list(LOCK_FIRST_SEGMENTS)))
            .replace("__LOCK_LOCALE__", json.dumps(LOCK_LOCALE_HOST_RE)))


def ads_manager_url(act_id: str) -> str:
    return ADS_MANAGER_URL.format(act=act_digits(act_id))


def act_digits(act_id: str) -> str:
    text = (act_id or "").strip()
    return text[4:] if text.startswith("act_") else text


class InPageGraph:
    """Транспорт Graph API: `fetch()` из отдельного мира, токен — только там.

    Всё, что возвращается в Python, проходит `strip_tokens` (вторая линия:
    помощник вырезает токены сам).
    """

    #: ACL-2533: class-level defaults, so a helper built without `__init__` (test doubles) reads as "not a photo session".
    form_photo = False
    form_photo_page: str | None = None

    def __init__(self, tab: Any, *, name: str | None = None,
                 graph_host: str = "captured", credentials: str = "captured",
                 allow_writes: bool = False, write_act: str | None = None,
                 write_page: str | None = None,
                 allow_object_updates: bool = False,
                 form_photo: bool = False,
                 sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic):
        # ACL-1761: запись — только явно и только в один проверенный кабинет.
        # ACL-1800: `allow_object_updates` — другой режим записи: только правка
        # существующих объектов (статус/бюджет/ставка), создание невозможно.
        if allow_writes and allow_object_updates:
            raise ValueError("creation writes and object updates are separate modes")
        # ACL-2533: `form_photo` - a third, separate mode: ONLY the form-background upload (a web-session
        # request, not Graph). It never enables Graph writes or object edits.
        if form_photo and (allow_writes or allow_object_updates):
            raise ValueError("the form-photo upload is a separate mode")
        self.form_photo = bool(form_photo)
        self.form_photo_page: str | None = None
        self.object_updates = bool(allow_object_updates)
        self.allow_writes = bool(allow_writes) or self.object_updates
        self.write_act = None
        self.validation_act: str | None = None
        self.write_page: str | None = None
        self._write_policy: dict | None = None
        if self.form_photo:
            from src.fb_api import write_policy as _wp

            self._write_policy = _wp.policy_for_form_photo_only("")
        if self.allow_writes:
            from src.fb_api import write_policy as _wp

            m = re.fullmatch(r"act_\d{5,}", str(write_act or ""))
            if not m:
                raise ValueError("allow_writes needs the verified act_<id>")
            self.write_act = str(write_act)
            if not self.object_updates:
                self.validation_act = self.write_act
            if write_page and not re.fullmatch(r"[0-9]{1,25}", str(write_page)):
                raise ValueError("write_page must be the numeric Page id of the plan")
            self.write_page = str(write_page) if write_page else None
            self._write_policy = (_wp.policy_for_commands(self.write_act) if self.object_updates
                                  else _wp.policy_for_page(self.write_act, self.write_page or ""))
        if graph_host not in GRAPH_HOST_MODES:
            raise ValueError(f"graph_host must be one of {sorted(GRAPH_HOST_MODES)}")
        if credentials not in CREDENTIAL_MODES:
            raise ValueError(f"credentials must be one of {sorted(CREDENTIAL_MODES)}")
        self.graph_host = graph_host
        self.credentials = credentials
        self.tab = tab
        self.name = name or f"__acl_graph_{secrets.token_hex(6)}"
        self.world_name = f"acl_{secrets.token_hex(6)}"
        self._sleep = sleep
        self._clock = clock
        self._ctx: int | None = None
        self._injected = False
        # Warm reuse can replace the helper mode without navigating the tab.
        # Inherit only ACL's prior navigation intent, never the current page URL.
        self._expected_url = getattr(tab, "navigation_url", "")
        self._session_recovered = bool(getattr(tab, "recovery_attempted", False))
        self._connection_stop: GraphStop | None = None

    # -- таймаут вкладки: что на самом деле с ней (F1, ACL-1761)
    def _timeout_stop(self, exc: BaseException) -> GraphStop | None:
        """Вкладка не ответила в срок: спросить у БРАУЗЕРА, где она сейчас.

        Логин → `LoggedOut`, checkpoint → `Checkpoint`, иначе `PageUnresponsive`.
        Браузер тоже молчит (или у вкладки нет такого метода) — `None`, и
        вызывающий поднимает исходный `CdpTimeout`. Повторов нет.
        """
        ask = getattr(self.tab, "browser_url", None)
        if not callable(ask):
            return None
        try:
            url = str(ask() or "")
        except Exception:
            return None
        if not url:
            return None
        parts = urllib.parse.urlsplit(url)
        path = parts.path.lower()
        where = host_and_path(url) or "an unknown page"
        seen = classify_stop_url(path, parts.hostname or "")    # ACL-3106: host and first segment
        if seen == "login":
            return LoggedOut("the profile was logged out while the job ran; log in inside "
                             "Multilogin, then retry. Nothing more was sent.", page_seen=True,
                             signal=stop_signal(url))
        if seen == "checkpoint":
            return Checkpoint("the profile is on a Facebook checkpoint", signal=stop_signal(url))
        return PageUnresponsive(f"the Ads Manager tab stopped answering (now at {where}); "
                                "nothing more was sent")

    @contextmanager
    def _timeouts_as_stops(self):
        """`CdpTimeout` вкладки → осмысленный стоп; не удалось выяснить — как был."""
        try:
            yield
        except CdpTimeout as exc:
            stop = self._timeout_stop(exc)
            if stop is None:
                raise
            # ACL-2341: a login/checkpoint tab is never probed. Otherwise: does the tab answer in a new world? Then
            # Ads Manager reloaded itself and the old context id was stale - not a freeze; callers re-attach
            # (the retry boundary of `_eval_helper` / `_read_once` / `_ensure`).
            if isinstance(stop, PageUnresponsive) and self._context_replaced():
                raise StaleContextError(f"the page document was replaced ({exc})") from exc
            raise stop from exc

    #: ACL-2341: how many timeouts in a row may be explained as "the document was replaced" before it is a freeze.
    MAX_REPLACED_PROBES = 2
    _replaced_probes = 0

    def _context_replaced(self) -> bool:
        """After a timeout: does a fresh world of the same tab answer at once? Local CDP only, nothing goes to Meta."""
        if self._ctx is None or self._replaced_probes >= self.MAX_REPLACED_PROBES:
            return False
        self._replaced_probes += 1
        try:
            fresh = self.tab.create_isolated_world(self.world_name)
            self.tab.evaluate_in(fresh, "1", timeout=5.0)
        except Exception:  # noqa: BLE001 - the tab is silent for real
            return False
        self._reset_world()
        return True

    # -- отдельный мир и помощник
    def pin_page(self, page: str, *, timeout: float = 30.0) -> dict:
        """Закрепить Страницу плана на сессию (ACL-1776), как `write_act` закреплён на кабинет.

        Один раз: повторно - только то же значение. Помощник переустанавливается
        в новом мире уже с этой Страницей в политике форм. После сброса мира ждём токен
        (`wait_ready`): свежий мир мог не найти его в буфере Resource Timing. Возвращает
        состояние страницы; без токена вызывающий не пишет.
        """
        if not self.allow_writes:
            raise ValueError("read-only: writes are not enabled for this page")
        page = str(page or "")
        if not re.fullmatch(r"[0-9]{1,25}", page):
            raise ValueError("the Page to pin must be a numeric Page id")
        if self.write_page:
            if self.write_page != page:
                raise ValueError("a different Page is already pinned for this session")
            return {"kind": "ads_manager", "has_token": True, "pinned": True}
        from src.fb_api import write_policy as _wp

        if self.light:
            return self._pin_page_light(page, timeout=timeout)
        self.write_page = page
        self._write_policy = _wp.policy_for_page(self.write_act, page)
        # ACL-2194: the helper from the preflight (no Page) still lives in the world with this name and
        # `if (g[NAME]) return` would not install a new one - the old policy would stay and a form write
        # is refused as form_no_page. A new world name = a fresh helper with the Page policy.
        self.world_name = f"acl_{secrets.token_hex(6)}"
        self._reset_world()
        return self.wait_ready(timeout=timeout)

    def pin_photo_page(self, page: str, *, timeout: float = 30.0) -> dict:
        """ACL-2533: pin the Page of the form-photo upload to the session (once; the same value again is a no-op)."""
        if not self.form_photo:
            raise ValueError("this page is not in the form-photo mode")
        page = str(page or "")
        if not re.fullmatch(r"[0-9]{1,25}", page):
            raise ValueError("the Page to pin must be a numeric Page id")
        if self.form_photo_page:
            if self.form_photo_page != page:
                raise ValueError("a different Page is already pinned for this session")
            return {"kind": "ads_manager", "has_token": True, "pinned": True}
        from src.fb_api import write_policy as _wp

        self.form_photo_page = page
        self._write_policy = _wp.policy_for_form_photo_only(page)
        self.world_name = f"acl_{secrets.token_hex(6)}"     # a fresh helper with the Page in its policy
        self._reset_world()
        return self.wait_ready(timeout=timeout)

    def _pin_page_light(self, page: str, *, timeout: float) -> dict:
        """ACL-2344 (spec 5.3): the new world gets the token from the old world of the SAME tab, then the old
        one is retired. No Ads Manager load; if the hand-over fails - one re-capture, else the action stops."""
        import copy

        from src.fb_api import write_policy as _wp

        old = copy.copy(self)                         # same tab, old world and old policy
        self.write_page = page
        self._write_policy = _wp.policy_for_page(self.write_act, page)
        self.world_name = f"acl_{secrets.token_hex(6)}"
        self._reset_world()
        reason = self.receive_from(old)
        try:
            old._eval_helper(".retire()", timeout=10.0)
        except Exception:  # noqa: BLE001 - the old world may already be gone
            pass
        if reason:
            if reason == "work_tab_dead":
                raise self._stop_connection(PageIdentityError())
            got = self._recapture_until_settled(timeout)
            if got.get("kind") in ("login", "checkpoint"):
                raise self._stop_connection(PageIdentityError(got["kind"], signal=_state_signal(got)))
        state = self.state()
        return {**state, "pinned": True} if state.get("has_token") else state

    def _reset_world(self) -> None:
        self._ctx = None
        self._injected = False

    def _ensure(self) -> int:
        for attempt in (0, 1):
            try:
                return self._ensure_once()
            except StaleContextError as exc:
                # ACL-2341: injection timed out but a fresh world answers - the document was replaced; once more
                self._reset_world()
                if attempt:
                    raise PageUnresponsive("the Ads Manager tab kept replacing its page and did not settle; "
                                           "nothing more was sent") from exc
        raise CdpError("isolated world creation failed")  # недостижимо

    def _ensure_once(self) -> int:
        with self._timeouts_as_stops():
            if self._ctx is None:
                self._ctx = self.tab.create_isolated_world(self.world_name)
                self._injected = False
            if not self._injected:
                # Повторный вызов безвреден: помощник сам выходит, если уже стоит.
                self.tab.evaluate_in(self._ctx, helper_source(self.name, self._write_policy, self.validation_act), timeout=10.0)
                self._injected = True
            return self._ctx

    def _eval_helper(self, tail: str, *, timeout: float = 60.0) -> Any:
        """Не-Meta вызов помощника (`state`/`probe`/`retire`): можно повторить.

        Retry local work once after a stale world or a detached session. A
        detached session must reattach to the same verified owned target first.
        Graph calls never pass through this retry boundary.
        """
        expr = f"globalThis[{json.dumps(self.name)}]{tail}"
        if self._connection_stop is not None:
            raise self._connection_stop
        for attempt in (0, 1):
            try:
                with self._timeouts_as_stops():
                    if self._session_recovered:
                        self.tab.verify_url(self._expected_url)
                ctx = self._ensure()
                with self._timeouts_as_stops():
                    return strip_tokens(self.tab.evaluate_in(ctx, expr, timeout=timeout))
            except SessionLostError as exc:
                self._reset_world()
                if attempt:
                    raise self._stop_connection(exc) from exc
                try:
                    self.tab.recover_session(self._expected_url)
                    self._session_recovered = True
                except (CdpError, OSError) as recovery:
                    raise self._stop_connection(recovery) from recovery
            except PageIdentityError as exc:
                raise self._stop_connection(exc) from exc
            except StaleContextError:
                self._reset_world()
                if attempt:
                    raise
        raise CdpError("isolated world evaluation failed")  # недостижимо

    def _stop_connection(self, exc: BaseException) -> GraphStop:
        kind = getattr(exc, "kind", "")
        signal = str(getattr(exc, "signal", "") or "")     # ACL-3106: the address the owned tab was found on
        if kind == "checkpoint":
            stop = Checkpoint("the profile is on a Facebook checkpoint", signal=signal)
        elif kind == "login":
            stop = LoggedOut("the profile is logged out of Facebook", page_seen=True, signal=signal)
        else:
            stop = PageFailed("connection to the owned Ads Manager tab was lost or its account changed; "
                              "recovery stopped without replaying the interrupted request")
        self._connection_stop = stop
        return stop

    #: ACL-2299 (B): set by the warm lease (`warm.TabPatience`): how a tab frozen in the middle of a job is treated.
    patience: Any = None
    _patience_depth = 0
    _read_sent = False
    _read_replaced = False

    #: ACL-2299: a GET whose answer may already have been asked for is resent at most this many times per call.
    MAX_READ_RESENDS = 2

    def _patiently(self, op: Callable[[], Any], *, max_runs: int | None = None) -> Any:
        """Run `op`; if the tab stops answering and the machine is busy (or this is a read-only Check plan), wait
        and run it again until it answers or the patient limit passes. Idle machine: the stop is raised at once.

        Only used for steps where nothing of THIS call has reached Meta (readiness, a read): a write that
        was already sent is never run again here - its unknown result is reconciled by the caller as before.
        Nested uses share the outermost wait, so the limit is never doubled.
        """
        patience = self.patience
        if patience is None or self._patience_depth:
            return op()
        episode = None
        runs = 0
        self._patience_depth += 1
        try:
            while True:
                self._read_sent = False
                try:
                    result = op()
                except PageUnresponsive as stop:
                    # only a run that got as far as sending the GET is a resend; waiting for a tab that was
                    # not ready yet (nothing sent) is limited by the budget alone
                    if self._read_sent:
                        runs += 1
                    if max_runs is not None and runs >= max_runs:
                        if episode is not None:
                            episode.finish(stop)
                        else:
                            patience.begin(stop, writes=bool(self.allow_writes or self.form_photo))      # readings only
                        raise
                    if episode is None:
                        episode = patience.begin(stop, writes=bool(self.allow_writes or self.form_photo))
                        if episode is None:
                            raise
                    if not episode.wait(self._sleep):
                        episode.finish(stop)
                        raise
                    continue
                if episode is not None:
                    episode.finish(None)
                    episode = None
                return result
        finally:
            self._patience_depth -= 1
            if episode is not None:
                episode.settle()          # any other exit: the time already waited still counts in the budget

    def _ready_for_call(self, *, timeout: float = 10.0) -> None:
        """Приготовить отдельный мир к Graph-вызову: помощник на месте, мир живой.

        ACL-2299: тихая вкладка на занятой машине ждётся (`_patiently`); ничего к Meta не уходит.
        """
        self._patiently(lambda: self._ready_once(timeout=timeout))

    def _ready_once(self, *, timeout: float = 10.0) -> None:
        """Один заход: повторы допустимы — сюда ничего к Meta не уходит. `.state()` заодно
        подтверждает, что контекст отвечает (иначе `_eval_helper` его пересоздаст).
        """
        try:
            state = self._eval_helper(".state()", timeout=timeout)
            self._replaced_probes = 0
            if (self._session_recovered and not self.light and isinstance(state, dict)
                    and not state.get("has_token")):
                state = self._eval_helper(".probe()", timeout=timeout)
        except (CdpError, OSError) as exc:
            raise self._stop_connection(exc) from exc
        if isinstance(state, dict) and state.get("kind") in ("login", "checkpoint"):
            raise self._stop_connection(PageIdentityError(state["kind"], signal=_state_signal(state)))
        if self.light:
            self._light_check(state, timeout=timeout)
            return
        if self._session_recovered and (not isinstance(state, dict) or
                state.get("kind") != "ads_manager" or not state.get("has_token")):
            raise self._stop_connection(PageIdentityError())

    # -- жизненный цикл
    def install(self) -> None:
        """Совместимость с пилотом: помощник ставится лениво в отдельном мире."""
        self._reset_world()

    def navigate(self, act_id: str, *, timeout: float = 60.0) -> None:
        """Открыть Ads Manager кабинета в своей вкладке. Одна загрузка, ни одного клика."""
        with self._timeouts_as_stops():
            self.tab.navigate(ads_manager_url(act_id), timeout=timeout)
        self._expected_url = ads_manager_url(act_id)
        act = "act_" + act_digits(act_id)
        self.validation_act = (act if not self.object_updates and re.fullmatch(r"act_[0-9]{5,}", act)
                               and (not self.write_act or self.write_act == act) else None)
        self._reset_world()

    def start(self, act_id: str, *, timeout: float = 90.0) -> dict:
        """Помощник → Ads Manager → дождаться токена. Состояние страницы — без токена."""
        self.install()
        self.navigate(act_id, timeout=min(60.0, timeout))
        return self.wait_ready(timeout=timeout)

    def wait_ready(self, *, timeout: float = 90.0, poll_s: float = 1.0) -> dict:
        """Дождаться токена опросом `state()` из Python — без обещаний внутри страницы.

        Ждать обещание внутри страницы нельзя: в фоновой вкладке свёрнутого окна
        таймеры душатся, и обещание висит дольше срока чтения (живой пилот 5265:
        «CDP read timed out»). Здесь каждые `poll_s` — короткий `state()`
        (он сам сканирует Resource Timing и HTML); к Meta цикл не ходит. Мир
        пересоздаётся при смене документа. Браузер не ответил в срок
        (`CdpTimeout`) — стоп с именем шага, без повторов. Не дождались токена —
        один раз `probe()` и ответ.
        """
        deadline = self._clock() + timeout
        loaded = False
        silent = None
        while True:
            try:
                got = self._eval_helper(".state()", timeout=10.0)
            except CdpTimeout:
                # ACL-2283 (B): on a busy machine a tab that has not answered yet is waited for.
                from src.fb_api import cdp as _cdp

                if not _cdp.patient_active():
                    raise
                got, silent = None, sys.exc_info()[1]
            except (PageError, CdpError):
                got = None  # документ ещё меняется
            if isinstance(got, dict):
                loaded = True
                if got.get("has_token") or got.get("kind") in ("login", "checkpoint"):
                    return got
            if self._clock() >= deadline:
                break
            self._sleep(poll_s)
        if not loaded:
            if silent is not None:
                raise silent        # ACL-2283: patient wait over - the tab never answered
            return {"kind": "not_loaded", "has_token": False}
        try:
            got = self._eval_helper(".probe()", timeout=10.0)
        except CdpTimeout:
            raise
        except (PageError, CdpError):
            got = None
        return got if isinstance(got, dict) else {"kind": "other", "has_token": False}

    def live_state(self, *, timeout: float = 10.0) -> dict:
        """Дешёвая проверка прогретой вкладки перед действием (ACL-1812).

        Один `.state()` помощника; токена в нём нет, а вкладка на Ads Manager —
        один полный `.probe()` (Resource Timing мог переполниться за часы, токен
        остаётся в HTML). К Meta ничего не уходит. Зависшая вкладка поднимает
        `GraphStop` (вход, checkpoint, не отвечает), мёртвая — `CdpError`: решает
        вызывающий (заменить вкладку один раз).
        """
        got = self._eval_helper(".state()", timeout=timeout)
        # ACL-2344: the light page has no HTML to scan - no token there means "take it again", not probe()
        if (isinstance(got, dict) and got.get("kind") == "ads_manager" and not got.get("has_token")
                and not got.get("light")):
            got = self._eval_helper(".probe()", timeout=timeout)
        return got if isinstance(got, dict) else {"kind": "unknown", "has_token": False}

    def state(self) -> dict:
        try:
            got = self._eval_helper(".state()", timeout=10.0)
        except (PageError, CdpError, TimeoutError):
            return {"kind": "unknown", "has_token": False}
        return got if isinstance(got, dict) else {"kind": "unknown", "has_token": False}

    def set_dispatch_guard(self, authorize: Callable[[], None] | None) -> None:
        """Bind the caller's authorization to the existing transport's dispatch boundary."""
        self._dispatch_guard = authorize
        upload_graph = getattr(self, "_upload_graph", None)
        if upload_graph is not None:
            upload_graph.set_dispatch_guard(authorize)

    def _guard_dispatch(self) -> None:
        authorize = getattr(self, "_dispatch_guard", None)
        if authorize is not None:
            authorize()

    def request(self, method: str, path: str, params: dict | None = None, *,
                timeout: float = 60.0) -> dict:
        if method != "GET":
            raise ValueError("read-only: only GET requests are allowed")
        bad = [k for k in (params or {})
               if not isinstance(k, str) or not PARAM_KEY_RE.fullmatch(k) or k.lower() in FORBIDDEN_PARAMS]
        if bad:
            raise ValueError(f"read-only: parameter {bad[0]!r} is not allowed")
        spec = {"method": method, "path": path, "params": params or {},
                "host": self.graph_host, "credentials": self.credentials}
        self._add_referrer(spec)
        # Bounded read: the in-page deadline aborts fetch/body before the CDP deadline.
        timeout = min(float(timeout), 15.0)
        spec["timeout_ms"] = max(1, int(timeout * 1000))
        # ACL-2299: a GET changes nothing in Meta, so a silent tab (busy machine / Check plan) is waited for and
        # the read is simply asked again; the wait is bounded and ends with the same stop as before.
        return self._patiently(lambda: self._read_once(spec, timeout), max_runs=1 + self.MAX_READ_RESENDS)

    def _read_once(self, spec: dict, timeout: float) -> dict:
        # Сначала готовим мир (повторы без обращения к Meta)…
        self._ready_for_call()
        ctx = self._ensure()
        expr = f"globalThis[{json.dumps(self.name)}].call({json.dumps(spec)})"
        # …потом Graph-вызов РОВНО ОДИН раз. Любая ошибка после отправки —
        # результат неизвестен и НЕ повторяется (ревью r9-1): это стоп.
        self._read_sent = True
        try:
            self._guard_dispatch()
            with self._timeouts_as_stops():
                got = strip_tokens(self.tab.evaluate_in(ctx, expr, timeout=timeout + 5.0))
        except GraphStop:
            raise
        except CdpTimeout:
            raise
        except StaleContextError:
            # ACL-2341: a GET changes nothing in Meta; the document was replaced under it (Ads Manager refreshed
            # itself) - ask again once in the new document instead of reporting an unknown result.
            if self._read_replaced:
                return {"error": "call_unknown"}
            self._read_replaced = True
            self._reset_world()
            try:
                return self._read_once(spec, timeout)
            finally:
                self._read_replaced = False
        except (PageError, CdpError):
            return {"error": "call_unknown"}
        return got if isinstance(got, dict) else {"error": "bad_reply"}

    # -- запись (ACL-1761)
    def validate_page(self, act: str, page_id: str, link: str = "", *, timeout: float = 60.0) -> dict:
        """One account-bound creative validate_only call; never enables ordinary writes."""
        from src.fb_api.page_validation import params

        checked = params(act, page_id, link)
        if act != self.validation_act or self.object_updates:
            raise ValueError("Page validation is not bound to this ad account")
        self._ready_for_call()
        ctx = self._ensure()
        spec = {"page_id": page_id, "link": checked["object_story_spec"]["link_data"]["link"],
                "host": self.graph_host, "credentials": self.credentials}
        self._add_referrer(spec)
        expr = f"globalThis[{json.dumps(self.name)}].validatePage({json.dumps(spec)})"
        self._guard_dispatch()
        try:
            got = strip_tokens(self.tab.evaluate_in(ctx, expr, timeout=timeout))
        except (CdpTimeout, StaleContextError, PageError, CdpError, TimeoutError):
            return {"error": "validation_unknown"}
        return got if isinstance(got, dict) else {"error": "validation_unknown"}

    #: Размер куска файла, который кладётся в помощник за один вызов CDP.
    STAGE_CHUNK = 768 * 1024
    #: ACL-2000: срок одного куска складывания файла в страницу при записи (раньше 30 с: на медленной
    #: вкладке «browser did not answer within 35 s» останавливал загрузку на 91/251 МБ).
    STAGE_CALL_S = 90.0

    def _stage_once(self, ctx: int, data: bytes, timeout: float) -> str:
        """Один проход складывания файла в помощник. Устаревший мир — исключение."""
        import base64

        stage_id = "f" + secrets.token_hex(8)
        total = 0
        for start in range(0, max(1, len(data)), self.STAGE_CHUNK):
            chunk = base64.b64encode(data[start:start + self.STAGE_CHUNK]).decode("ascii")
            expr = (f"globalThis[{json.dumps(self.name)}].stage("
                    f"{json.dumps(stage_id)}, {json.dumps(chunk)})")
            got = self.tab.evaluate_in(ctx, expr, timeout=timeout)
            if not isinstance(got, dict) or not got.get("ok"):
                err = got.get("error") if isinstance(got, dict) else "bad_reply"
                raise PageError(f"could not stage the file in the page ({err})")
            total = int(got.get("bytes") or 0)
        if total != len(data):
            raise PageError(f"staged {total} bytes instead of {len(data)}")
        return stage_id

    def stage_file(self, data: bytes, *, timeout: float = 30.0) -> tuple[int, str]:
        """Положить файл в помощник кусками. К Meta ничего не уходит (ревью M1).

        Мир исчез посреди складывания — начинаем С НУЛЯ в новом мире (один
        раз): кусок не переотправляется в пустой новый мир под старым id.
        Итоговое число байт сверяется с `len(data)`. Возвращает (мир, id).
        """
        if (not self.allow_writes and not self.form_photo) or self.object_updates:
            raise ValueError("read-only: staging a file needs allow_writes")
        for attempt in (0, 1):
            self._ready_for_call()
            ctx = self._ensure()
            try:
                return ctx, self._stage_once(ctx, data, timeout)
            except StaleContextError:
                self._reset_world()
                if attempt:
                    raise
        raise CdpError("staging failed")  # недостижимо

    def write(self, path: str, params: dict | None = None, *, files: dict | None = None,
              filename: str = "", timeout: float = 120.0, on_ad: bool = False,
              children_active: bool = False, form_page: str = "", progress: Callable[[float], None] | None = None,
              cancelled: Callable[[], bool] | None = None) -> dict:
        """POST в разрешённое ребро. РОВНО один раз; сбой после отправки — `call_unknown`.

        `files` — {поле: bytes}. Файл складывается в помощник прямо перед
        вызовом, в том же мире; помощник сверяет размер и SHA-256 перед
        отправкой. Политика проверяется здесь (`write_policy.check`) и ещё раз
        в помощнике.

        ACL-1899: запись С ФАЙЛОМ не имеет общего срока (`timeout` к ней не
        относится): задание стартует в помощнике, а Python раз в `UPLOAD_POLL_S`
        спрашивает состояние (только локальный CDP, к Meta не ходит) и отдаёт
        прошедшие секунды в `progress` (байтового прогресса нет: слушатель
        `xhr.upload` включил бы CORS-preflight, который Graph не пропускает). Кончается ответом, ошибкой сети или
        пропажей страницы (`call_unknown`); на `cancelled()` рвём отправку.
        Запись без файла — прежний короткий `timeout`.
        """
        if not self.allow_writes:
            raise ValueError("read-only: writes are not enabled for this page")
        import hashlib

        from src.fb_api import write_policy as _wp

        if form_page:
            # ACL-1776: цепочка форм - Страница плана; цепочка act_X для такого пути не годится.
            _wp.check_form_create(form_page, "POST", path, params, files, self.write_page or "")
        elif self.object_updates:
            _wp.check_object_update("POST", path, params, files)
        else:
            _wp.check(self.write_act, "POST", path, params, files, on_ad=on_ad,
                      children_active=children_active)
        spec: dict[str, Any] = {"method": "POST", "path": path, "params": params or {}, "files": {},
                                "filename": filename, "host": self.graph_host,
                                "credentials": self.credentials}
        self._add_referrer(spec)
        if form_page:
            spec["form_page"] = str(form_page)
        if on_ad:
            # ACL-1775: набор плана ON_AD — вторая линия политики пропустит форму в креативе.
            spec["on_ad"] = True
        if children_active:
            # ACL-2114: кампания-родитель подтверждена PAUSED - вторая линия пропустит ACTIVE у набора/объявления.
            spec["children_active"] = True
        if files:
            (field_name, data), = files.items()
            if isinstance(data, _wp.ServedChunk):
                # ACL-2629: the Web Worker of the page pulls the bytes; nothing is copied into the page.
                return self._write_served(spec, field_name, data, progress, cancelled)
            if not isinstance(data, (bytes, bytearray)):
                raise ValueError("file content must be bytes")
            try:
                ctx, stage_id = self.stage_file(bytes(data), timeout=self.STAGE_CALL_S)
            except (PageError, CdpError) as exc:
                # Ничего не отправлено: отказ страницы до записи.
                return {"error": "no_file", "why": str(exc)[:120]}
            spec["files"] = {field_name: stage_id}
            spec["expect"] = {"bytes": len(data), "sha256": hashlib.sha256(bytes(data)).hexdigest()}
        else:
            # ACL-2338: the page aborts the POST itself before the CDP wait ends (see `post_timeout_ms` in the helper).
            spec["post_timeout_ms"] = self.post_deadline_ms(timeout)
            self._ready_for_call()
            ctx = self._ensure()
        if files:
            return self._write_file_job(ctx, spec, progress, cancelled)
        expr = f"globalThis[{json.dumps(self.name)}].call({json.dumps(spec)})"
        self._guard_dispatch()
        try:
            got = strip_tokens(self.tab.evaluate_in(ctx, expr, timeout=timeout))
        except (CdpTimeout, TimeoutError):
            # ACL-2338: вызов в странице не вернулся за срок - как сетевой таймаут: запрос мог уйти или нет.
            return {"error": "call_unknown", "reason": "cdp_timeout"}
        except StaleContextError:
            return {"error": "call_unknown", "reason": "context_stale"}
        except (PageError, CdpError):
            return {"error": "call_unknown", "reason": "page_closed"}
        return got if isinstance(got, dict) else {"error": "call_unknown"}

    # -- ACL-2629: file bytes through the page's Web Worker
    #: One request of the worker is at most this many bytes (it holds the piece in memory while it checks it).
    SERVE_PIECE = 8 * 1024 * 1024
    #: One piece request of the worker gets this long (then `no_file`: nothing sent, the retry/back-off takes over).
    SERVE_PIECE_S = 60.0
    #: Overall deadline of one served chunk: base + length at the slowest rate still accepted (100 KiB/s).
    SERVE_BASE_S = 120.0
    SERVE_MIN_BPS = 100 * 1024
    PROBE_CALL_S = 25.0
    _upload_server = None
    #: Result of the last successful probe: 'worker' | 'inline' ('' - not probed) and why a worker was not used.
    upload_mode = ""
    upload_mode_note = ""

    def _server(self):
        from src.fb_api.upload_server import UploadServer

        if self._upload_server is None or self._upload_server.tab is not self.tab:
            self._upload_server = UploadServer(self.tab)
        return self._upload_server

    #: The transport can serve a file to the worker (the creator checks `probe_worker` before it relies on it).
    serves_chunks = True

    #: ACL-2637: where the upload runs - '' (this tab) or 'clean_tab' (a separate tab without a service worker).
    upload_context = ""
    #: ACL-2637: `callable() -> tab` opening a new own tab of the same profile (default: `PageTab.open` on the
    #: browser of this tab). Tests inject a fake.
    upload_tab_factory: Callable[[], Any] | None = None
    _upload_graph: "InPageGraph | None" = None

    def probe_worker(self) -> tuple[bool, str]:
        """Local self-test of the worker data path: CSP lets the worker start, its requests are intercepted and
        answered from here, and the bytes arrive intact. No request to Meta. Returns (ok, reason).

        ACL-2637: when THIS page is controlled by a service worker (the Ads Manager tab always is), the upload
        moves to a separate tab of the same profile whose document is checked to be uncontrolled
        (`light_tab.open_upload_document`); the token goes there world-to-world. Both reasons are kept.
        """
        if not self.allow_writes or self.object_updates or self.form_photo:
            return False, "writes are not enabled for this page"
        self.close_upload_context()
        ok, why, controlled = self._probe_here()
        if ok or not controlled:
            return ok, why
        up, reason = self._open_upload_context()
        if up is None:
            return False, f"{why}; clean upload tab: {reason}"[:1000]
        ok2, why2, _ = up._probe_here()
        if not ok2:
            self.close_upload_context()
            return False, f"{why}; clean upload tab: {why2}"[:1000]
        self.upload_context = "clean_tab"
        self.upload_mode, self.upload_mode_note = up.upload_mode, up.upload_mode_note
        return True, up.upload_mode_note

    def _open_upload_context(self) -> tuple["InPageGraph | None", str]:
        """A new tab of THIS profile (same browser, same proxy) with the uncontrolled light document, a helper
        with the same write policy, and the token handed over. (graph, '') or (None, reason); closed on failure."""
        from src.fb_api import light_tab

        factory = self.upload_tab_factory
        if factory is None:
            cdp_url = str(getattr(self.tab, "_cdp_url", "") or "")
            if not cdp_url:
                return None, "no way to open a tab of this profile"
            from src.fb_api.cdp import PageTab

            def factory():          # the same browser = the same profile and its proxy
                return PageTab.open(cdp_url)
        tab = None
        try:
            tab = factory()
            doc, reason = light_tab.open_upload_document(tab)
            if doc is None:
                light_tab.settle_and_close(tab)
                return None, reason
            up = InPageGraph(tab, graph_host=self.graph_host, credentials=self.credentials, allow_writes=True,
                             write_act=self.write_act, write_page=self.write_page,
                             sleep=self._sleep, clock=self._clock)
            up.set_dispatch_guard(getattr(self, "_dispatch_guard", None))
            up._write_policy = self._write_policy           # exactly the policy of this session
            up.install()
            up.bind_act(self.light_act_id or self.write_act or "")
            got = up.receive_from(self)
            if got:
                light_tab.settle_and_close(tab)
                return None, f"token hand-over failed ({got})"
        except GraphStop:
            light_tab.settle_and_close(tab)
            raise
        except Exception as exc:  # noqa: BLE001 - a clean tab that cannot be prepared is a fallback, not a stop
            light_tab.settle_and_close(tab)
            return None, f"could not be opened ({type(exc).__name__}: {str(exc)[:80]})"
        self._upload_graph = up
        return up, ""

    def _ready_or_drop(self, up: "InPageGraph | None") -> "InPageGraph | None":
        """ACL-2746: the reopened clean tab must itself answer; if not, drop it (the caller falls back to this tab).
        A real Meta stop (checkpoint / login / wrong origin) still propagates."""
        if up is None:
            return None
        try:
            up._ready_for_call()
            return up
        except GraphStop as exc:
            if type(exc) is not PageFailed:
                raise
            why = type(exc).__name__
        except Exception as exc:  # noqa: BLE001
            why = type(exc).__name__
        self._note_loss("clean_tab_reopen_failed:" + why)
        self.close_upload_context()
        return None

    def _reopen_clean_tab(self) -> "InPageGraph | None":
        """ACL-2746: close the lost clean upload tab and open a new one (same checks as `probe_worker`). None when
        none can be opened - the caller then uploads from this tab."""
        self.close_upload_context()
        try:
            up, reason = self._open_upload_context()
        except GraphStop as exc:
            if type(exc) is not PageFailed:
                raise
            up, reason = None, "PageFailed"
        if up is not None:
            try:
                ok, why, _ = up._probe_here()
            except GraphStop as exc:
                if type(exc) is not PageFailed:
                    raise
                ok, why = False, "PageFailed"
            if not ok:
                self.close_upload_context()
                up, reason = None, why
        if up is None:
            self._note_loss("clean_tab_reopen_failed:" + str(reason)[:60])
            return None
        self.upload_context = "clean_tab"
        self.upload_mode, self.upload_mode_note = up.upload_mode, up.upload_mode_note
        return up

    def adopt_upload_context(self, old: "InPageGraph") -> None:
        """ACL-2637: take over the clean upload tab of `old` (a light lease switched to Ads Manager, ACL-2593).
        The clean tab holds its own token and the same session policy; nothing is re-opened or sent."""
        self.close_upload_context()
        up = getattr(old, "_upload_graph", None)
        if up is None:
            return
        up.set_dispatch_guard(getattr(self, "_dispatch_guard", None))
        self._upload_graph, old._upload_graph = up, None
        self.upload_context, old.upload_context = getattr(old, "upload_context", "") or "clean_tab", ""
        self.upload_mode, self.upload_mode_note = old.upload_mode, old.upload_mode_note

    def close_upload_context(self) -> bool:
        """ACL-2637: close the separate upload tab (if any). True when none is left open. Never raises."""
        up, self._upload_graph = self._upload_graph, None
        self.upload_context = ""
        if up is None:
            return True
        from src.fb_api import light_tab

        try:
            up._eval_helper(".retire()", timeout=5.0)
        except Exception:  # noqa: BLE001 - closing anyway
            pass
        return light_tab.settle_and_close(up.tab)

    def _probe_here(self) -> tuple[bool, str, bool]:
        """The probe in THIS tab. (ok, reason, page_is_controlled_by_a_service_worker)."""
        from src.fb_api import write_policy as _wp
        from src.fb_api.upload_server import MemorySource

        server = None
        token = ""
        try:
            self._ready_for_call()
            ctx = self._ensure()
            server = self._server()
            inline_only = self.light
            server.arm(attach_workers=not inline_only)
            probe = _wp.ServedChunk(MemorySource(secrets.token_bytes(4096)), 0, 4096)
            token, pieces = server.register(probe, piece=1024)
            spec = {"source": {"token": token, "pieces": pieces}}
            if inline_only:
                spec["inline_only"] = True
            expr = f"globalThis[{json.dumps(self.name)}].probeWorker({json.dumps(spec)})"
            got = strip_tokens(self.tab.evaluate_in(ctx, expr, timeout=self.PROBE_CALL_S))
        except GraphStop:
            raise
        except (CdpTimeout, TimeoutError):
            return False, "the worker probe timed out | " + (server.summary() if server is not None else ""), False
        except (StaleContextError, PageError, CdpError) as exc:
            return False, f"worker probe failed ({type(exc).__name__}: {str(exc)[:100]}) | " + (
                server.summary() if server is not None else ""), False
        finally:
            if server is not None:
                if token:
                    server.unregister(token)
                server.disarm()
        trace = server.summary() if server is not None else ""
        if isinstance(got, dict) and got.get("ok") and got.get("bytes") == 4096:
            # `mode`: 'worker' (Web Worker) or 'inline' (same runner in the helper's world when no worker could start);
            # for 'inline' the worker's failure is kept so the log tells why the worker was not used.
            self.upload_mode = str(got.get("mode") or "worker")
            note = str(got.get("worker_why") or "")
            if self.upload_mode == "inline" and got.get("intended"):
                # ACL-2637: the light document has no app on its main thread - inline is the plan, not a fallback.
                self.upload_mode_note = ""
                return True, "", False
            if self.upload_mode == "inline":
                self.upload_mode_note = f"worker not used: {note[:300]}; {trace}"
                return True, self.upload_mode_note, False
            self.upload_mode_note = ""
            return True, "", False
        why = str(got.get("why") or got.get("error")) if isinstance(got, dict) else "bad reply"
        controlled = isinstance(got, dict) and got.get("controlled") is True
        return False, f"{why[:400]} | {trace}"[:700], controlled

    @staticmethod
    def _hash_tick(cancelled: Callable[[], bool] | None) -> Callable[[], None]:
        """ACL-2639: called after every piece the controller hashes before a big upload: a heartbeat for the run's
        silence watchdog, and the Stop button works while a multi-GB file is read."""
        def tick() -> None:
            try:
                # (no local heartbeat exists in fb_api: `GraphClient._beat` uses this same module the same way)
                from src.fb_ads_rpa import run_telemetry

                run_telemetry.beat()
            except Exception:  # noqa: BLE001
                pass
            if cancelled is not None and cancelled():
                raise ValueError("cancelled")
        return tick

    def _write_served(self, spec: dict, field_name: str, chunk, progress, cancelled, deadline_s: float | None = None) -> dict:
        """One transfer call whose chunk is a window of a file: announced to the interception, pulled by the worker.

        ACL-2637: with a clean upload tab (see `probe_worker`) the call runs there; Python policy was checked in
        `write` (one call, one check), the helper of that tab checks it again. A lost clean tab: `no_file`.
        """
        up = self._upload_graph
        if up is not None:
            try:
                up._ready_for_call()
            except GraphStop as exc:
                if not type(exc) is PageFailed:         # checkpoint / login / wrong origin: a real Meta stop
                    raise
                self._note_loss("clean_tab_lost:PageFailed")
                up = self._reopen_clean_tab()
                up = self._ready_or_drop(up)
            except Exception as exc:  # noqa: BLE001 - nothing was sent; the tab is not used again
                # ACL-2746: a lost clean tab is reopened (as `probe_worker` does) and the call retried here; if no
                # clean tab can be opened, the upload continues in this (light) tab's own path below.
                self._note_loss(f"clean_tab_lost:{type(exc).__name__}")
                up = self._reopen_clean_tab()
                up = self._ready_or_drop(up)
            if up is not None:
                up._add_referrer(spec)
                return up._write_served(spec, field_name, chunk, progress, cancelled, deadline_s)
        server = None
        token = ""
        try:
            try:
                self._ready_for_call()
                ctx = self._ensure()
                server = self._server()
                server.arm(attach_workers=not self.light)
                token, pieces = server.register(chunk, piece=self.SERVE_PIECE, tick=self._hash_tick(cancelled))
            except GraphStop:
                raise
            except (PageError, CdpError, OSError, ValueError) as exc:
                return {"error": "no_file", "why": f"worker setup failed: {str(exc)[:80]}"}      # nothing was sent
            spec["files"] = {field_name: "served"}
            spec["source"] = {"token": token, "pieces": pieces}
            spec["expect"] = {"bytes": len(chunk)}
            spec["piece_ms"] = int(self.SERVE_PIECE_S * 1000)
            return self._write_file_job(ctx, spec, progress, cancelled, serving=True,
                                        deadline_s=deadline_s or self.SERVE_BASE_S + len(chunk) / self.SERVE_MIN_BPS)
        finally:
            # Every exit once the server exists (arm may have raised half-way): auto-attach and the pattern go off.
            if server is not None:
                if token:
                    server.unregister(token)
                server.disarm()

    # -- ACL-2639: the resumable service of Ads Manager (the bytes of a large video; not Graph)
    #: ACL-2639: fixed read-only expressions for the page's MAIN world (module registry). Nothing else of those modules
    #: is ever read (never an access token), and the values are never logged.
    _MAIN_SERVICE_JS = ("(() => { try { if (typeof require !== 'function') return ''; "
                        "const c = require('AdsVideoUploadConfig'); "
                        "return c ? String(c.resumable_service_name || '') + '|' + String(c.resumable_service_domain || '') : ''; "
                        "} catch (e) { return ''; } })()")
    _MAIN_TOKEN_JS = ("(() => { try { if (typeof require !== 'function') return ''; "
                      "const t = require('DTSGInitData'); return t ? String(t.async_get_token || '') : ''; "
                      "} catch (e) { return ''; } })()")

    def _upload_parts(self) -> dict | None:
        try:
            got = self._eval_helper(".uploadParts()", timeout=10.0)
        except (PageError, CdpError, TimeoutError):
            return None
        return got if isinstance(got, dict) else None

    def fill_upload_from_page(self, *, wait_s: float = 3.0) -> bool:
        """ACL-2639: the upload service address (and, only when the inline-script scan found none, the session token)
        live in the page's module registry, which the isolated helper cannot see. Read them in the main world (fixed
        read-only expressions), validate, hand them to the helper. If the module is not loaded yet, once more after a
        short wait (at most 3 s). True when the helper has both afterwards. Never logs a value."""
        from src.fb_api import write_policy as _wp

        main = getattr(self.tab, "evaluate_main", None)
        if not callable(main):
            return False
        for attempt in (0, 1):
            parts = self._upload_parts()
            if parts is None:
                return False
            if parts.get("service") and parts.get("token"):
                return True
            name = dom = tok = ""
            try:
                if not parts.get("service"):
                    raw = main(self._MAIN_SERVICE_JS)
                    pair = raw.split("|") if isinstance(raw, str) else []
                    if len(pair) == 2 and _wp.rupload_service_ok(pair[0], pair[1]):
                        name, dom = pair
                if not parts.get("token"):
                    t = main(self._MAIN_TOKEN_JS)
                    if isinstance(t, str) and _wp.RUPLOAD_DTSG_RE.fullmatch(t):
                        tok = t
                if name or tok:
                    self._eval_helper(f".setUploadService({json.dumps(name)},{json.dumps(dom)},{json.dumps(tok)})",
                                      timeout=10.0)
            except (PageError, CdpError, TimeoutError):
                return False
            finally:
                tok = ""
            parts = self._upload_parts() or {}
            if parts.get("service") and parts.get("token"):
                return True
            if attempt == 0 and wait_s > 0:
                self._sleep(min(float(wait_s), 3.0))
        return False

    def upload_service_ready(self) -> tuple[bool, str]:
        """The page that will send the bytes (the clean upload tab, else this one) knows the resumable service and
        its session token. Local only: no request to Meta. (ok, reason); the reason names the missing piece."""
        from src.fb_api import light_tab

        target = self._upload_graph or self
        parts = target._upload_parts()
        if parts is None:
            return False, "the page did not answer"
        light_tab._note_upload_parts("ready_check", target, clean_tab=target is not self)
        if not (parts.get("service") and parts.get("token")):
            target.fill_upload_from_page(wait_s=0.0)
            parts = target._upload_parts() or {}
            light_tab._note_upload_parts("ready_after_fill", target)
        if not parts.get("token"):
            return False, "session token for the upload not available on this page"
        if not parts.get("service"):
            return True, "generic upload host"       # the regional service is not known (yet): rupload.facebook.com
        return True, ""

    def refresh_upload_service(self) -> bool:
        """ACL-2639: read the upload service address and token again: this page re-scans its scripts, and the clean
        upload tab (if any) gets them again by an upload-only hand-over. Local only. True if the sender has them."""
        from src.fb_api import light_tab

        try:
            self.fill_upload_from_page(wait_s=0.0)         # an Ads Manager page tab: its main-world modules first
            got = self._eval_helper(".refreshUpload()", timeout=10.0)
        except (PageError, CdpError, TimeoutError):
            return False
        if not (isinstance(got, dict) and got.get("ok") is True):
            return False
        up = self._upload_graph
        if up is None:
            return True
        return light_tab.hand_over(self, up, upload_only=True) == ""

    #: ACL-2639: the whole remainder goes in ONE POST: 60 s + size at 0.5 MB/s, never more than 2 hours.
    RUPLOAD_BASE_S = 60.0
    RUPLOAD_MIN_BPS = 512 * 1024
    RUPLOAD_MAX_S = 7200.0

    @classmethod
    def rupload_deadline_s(cls, size: int) -> float:
        return min(cls.RUPLOAD_MAX_S, cls.RUPLOAD_BASE_S + size / cls.RUPLOAD_MIN_BPS)

    #: One GET of the resumable service (the resume offset) has this long.
    RUPLOAD_READ_S = 15.0

    def rupload(self, method: str, path: str, *, headers: dict | None = None, chunk=None,
                progress: Callable[[float], None] | None = None,
                cancelled: Callable[[], bool] | None = None, host_kind: str | None = None) -> dict:
        """ONE request to the resumable service: GET the offset, or POST one served segment. Policy first
        (`write_policy.check_rupload`), the helper checks again and builds the address and the session token itself.
        A GET changes nothing and is asked again by the caller; a POST is never repeated here."""
        from src.fb_api import write_policy as _wp

        files = {_wp.RUPLOAD_BODY_FIELD: chunk} if chunk is not None else None
        _wp.check_rupload(method, path, headers=headers, files=files, host_kind=host_kind)
        spec: dict[str, Any] = {"kind": "rupload", "method": method, "path": path}
        if host_kind:
            spec["host_kind"] = host_kind              # a continuation keeps the host kind of the first request
        if method == "POST":
            spec["headers"] = dict(headers or {})
            spec["stream"] = True                        # the whole remainder in ONE request, streamed from the pieces
            return self._write_served(spec, _wp.RUPLOAD_BODY_FIELD, chunk, progress, cancelled,
                                      self.rupload_deadline_s(len(chunk)))
        target = self._upload_graph or self
        target._add_referrer(spec)
        spec["timeout_ms"] = int(self.RUPLOAD_READ_S * 1000)
        try:
            return target._patiently(lambda: target._read_once(spec, self.RUPLOAD_READ_S),
                                     max_runs=1 + self.MAX_READ_RESENDS)
        except (PageError, CdpError):
            return {"error": "call_unknown", "reason": "page_closed"}

    #: ACL-2533: the in-page upload has its own 120 s deadline; the CDP wait is a little longer.
    FORM_PHOTO_CALL_S = 150.0

    def upload_form_photo(self, page_id: str, data: bytes, *, mime: str) -> dict:
        """Upload ONE background image for a lead form as the pinned Page (web session, not Graph).

        Policy first (`write_policy.check_form_photo_upload`), then the file goes into the helper (size +
        SHA-256 are checked there again), then one request. Exactly once: a failure after sending is
        `call_unknown`. Returns the helper's reply: `{ok, photo_id, width, height}` or `{error, ...}`.
        """
        # ACL-2571: also allowed in a creation session (it has the verified Page of the plan); never in an
        # object-update session.
        creation = bool(self.allow_writes and not self.object_updates and self.write_page)
        if not (self.form_photo or creation):
            raise ValueError("read-only: the form-background upload is not enabled for this page")
        import hashlib

        from src.fb_api import write_policy as _wp

        pinned = (self.form_photo_page or "") if self.form_photo else str(self.write_page or "")
        if not isinstance(data, (bytes, bytearray)):
            raise ValueError("file content must be bytes")
        _wp.check_form_photo_upload(_wp.FORM_PHOTO_HOST, page_id, pinned, mime, len(data))
        try:
            ctx, stage_id = self.stage_file(bytes(data), timeout=self.STAGE_CALL_S)
        except (PageError, CdpError) as exc:
            return {"error": "no_file", "why": str(exc)[:120]}      # nothing was sent
        spec = {"av": str(page_id), "mime": mime, "stage": stage_id,
                "expect": {"bytes": len(data), "sha256": hashlib.sha256(bytes(data)).hexdigest()}}
        expr = f"globalThis[{json.dumps(self.name)}].uploadFormPhoto({json.dumps(spec)})"
        self._guard_dispatch()
        try:
            got = strip_tokens(self.tab.evaluate_in(ctx, expr, timeout=self.FORM_PHOTO_CALL_S))
        except (CdpTimeout, TimeoutError):
            return {"error": "call_unknown", "reason": "cdp_timeout"}
        except StaleContextError:
            return {"error": "call_unknown", "reason": "context_stale"}
        except (PageError, CdpError):
            return {"error": "call_unknown", "reason": "page_closed"}
        return got if isinstance(got, dict) else {"error": "call_unknown"}

    #: ACL-2338: floor of the in-page POST deadline, so a short `timeout` never aborts a healthy write.
    POST_DEADLINE_MIN_S = 5.0

    @classmethod
    def post_deadline_ms(cls, timeout: float) -> int:
        """In-page deadline of a no-file POST: about 85 % of the CDP wait, 10 s before it, never below the floor."""
        return int(max(cls.POST_DEADLINE_MIN_S, min(timeout - 10.0, timeout * 0.85)) * 1000)

    def tab_load(self) -> dict:
        """ACL-2338: CPU % and page_count of the profile for a telemetry row. Never raises; {} when unknown."""
        try:
            patience = self.patience
            if patience is None:
                return {}
            from types import SimpleNamespace

            stub = SimpleNamespace()
            load = patience.registry.annotate_stop(stub, patience.sess)
            return {"cpu_pct": load.get("cpu_pct"), "page_count": load.get("page_count_after")}
        except Exception:  # noqa: BLE001
            return {}

    #: Как часто спрашивать у помощника прогресс отправки файла (ACL-1899).
    UPLOAD_POLL_S = 1.0
    #: Срок ОДНОГО локального опроса/старта/обрыва; общего срока у загрузки нет.
    UPLOAD_CDP_TIMEOUT_S = 15.0
    #: Сколько таймаутов ОПРОСА подряд терпим (повторно файл не шлём никогда).
    MAX_POLL_TIMEOUTS = 3
    #: ACL-2639: a streamed upload whose byte count does not grow for this long is aborted (then resumed).
    UPLOAD_STALL_S = 180.0
    #: ... and the time the service gets to answer once every piece is in the request.
    UPLOAD_DRAIN_S = 600.0

    def _wait(self, seconds: float, serving: bool) -> None:
        """Pause between two polls. While a worker is being served the events of the tab (its piece requests)
        are handled during the pause, so a request waits milliseconds, not a whole poll interval."""
        if serving and hasattr(self.tab, "pump"):
            self.tab.pump(seconds)
        else:
            self._sleep(seconds)

    def _write_file_job(self, ctx: int, spec: dict, progress, cancelled, serving: bool = False,
                        deadline_s: float = 0.0) -> dict:
        """Запись с файлом без общего срока: старт, опрос раз в секунду, обрыв по Stop."""
        def run(method: str, arg: str = "") -> Any:
            expr = f"globalThis[{json.dumps(self.name)}].{method}({arg})"
            return strip_tokens(self.tab.evaluate_in(ctx, expr, timeout=self.UPLOAD_CDP_TIMEOUT_S))

        self._guard_dispatch()
        try:
            started = run("startCall", json.dumps(spec))
        except (CdpTimeout, StaleContextError, PageError, CdpError, TimeoutError):
            return {"error": "call_unknown"}
        if not isinstance(started, dict):
            return {"error": "call_unknown"}
        if started.get("error"):
            return started                              # отказ ДО отправки (политика/состояние)
        job = started.get("job")
        if not isinstance(job, str) or not re.fullmatch(r"j[0-9]{1,6}", job):
            return {"error": "call_unknown"}
        poll_timeouts = 0
        began = self._clock()
        last_count, last_change = -1, began
        drained_at = None
        while True:
            try:
                self._guard_dispatch()
            except GraphStop:
                # A previously authorized request may have been sent. Abort best-effort and stop
                # this operation without automatic continuation on the revoked grant.
                try:
                    run("abort", json.dumps(job))
                except (CdpTimeout, StaleContextError, PageError, CdpError, TimeoutError):
                    pass
                raise
            if deadline_s and self._clock() - began > deadline_s:
                # Overall deadline: the request may or may not have been sent -> unknown, reconciled by readback.
                try:
                    run("abort", json.dumps(job))
                except (CdpTimeout, StaleContextError, PageError, CdpError, TimeoutError):
                    pass
                return {"error": "call_unknown", "reason": "cdp_timeout"}
            if cancelled is not None and cancelled():
                try:
                    run("abort", json.dumps(job))
                except (CdpTimeout, StaleContextError, PageError, CdpError, TimeoutError):
                    pass
                # Результат неизвестен: дальше обычная сверка чтением, повторной загрузки нет.
                return {"error": "call_unknown", "why": "cancelled"}
            def unknown(reason: str = "") -> dict:
                # ACL-2639 (N3): the request may still be running in the page; abort it (best effort) so the caller's
                # resume never runs a second POST of the same upload session next to it.
                try:
                    run("abort", json.dumps(job))
                except (CdpTimeout, StaleContextError, PageError, CdpError, TimeoutError):
                    pass
                return {"error": "call_unknown", **({"reason": reason} if reason else {})}

            try:
                got = run("poll", json.dumps(job))
            except (CdpTimeout, TimeoutError):
                # Один опрос не ответил - не конец загрузки: терпим подряд до MAX_POLL_TIMEOUTS.
                poll_timeouts += 1
                if poll_timeouts > self.MAX_POLL_TIMEOUTS:
                    return unknown()
                self._wait(self.UPLOAD_POLL_S, serving)
                continue
            except (StaleContextError, PageError, CdpError):
                return unknown()
            poll_timeouts = 0
            if not isinstance(got, dict):
                return unknown()
            state = got.get("state")
            if state == "running":
                # ACL-2639: a streamed POST whose byte count has not grown for STALL_S is stuck: abort it (the caller
                # asks the service for its offset and resumes).
                count = got.get("progress")
                if got.get("stream") is True and got.get("drained") is True:
                    # every piece is in the request: the counter stops by design while the request drains and the
                    # service answers; only the overall deadline and this own allowance apply
                    if drained_at is None:
                        drained_at = self._clock()
                    elif self._clock() - drained_at > self.UPLOAD_DRAIN_S:
                        return unknown("stalled")
                elif got.get("stream") is True and isinstance(count, int) and not isinstance(count, bool):
                    if count > last_count:
                        last_count, last_change = count, self._clock()
                    elif self._clock() - last_change > self.UPLOAD_STALL_S:
                        return unknown("stalled")
                if progress is not None:
                    try:
                        progress(max(0.0, self._clock() - began))
                    except Exception:                    # noqa: BLE001 — показ не должен ронять запись
                        pass
                self._wait(self.UPLOAD_POLL_S, serving)
                continue
            result = got.get("result")
            if state in ("done", "error") and isinstance(result, dict):
                return result
            return {"error": "call_unknown"}

    def reacquire(self, *, timeout: float = 90.0) -> dict:
        """Переснять токен: гасим помощника, перезагружаем вкладку, новый мир.

        ACL-2344: лёгкая вкладка не перезагружается (токен там взять негде) - токен заново
        снимает отдельная вкладка захвата (`light_recapture`) и передаёт в новый мир этой вкладки.
        """
        try:
            self._eval_helper(".retire()", timeout=10.0)
        except (PageError, CdpError, TimeoutError):
            pass
        except GraphStop:
            # Default mode: a connection stop ends the re-acquire as before (no reload of a stopped tab).
            # Light mode: the work tab is not the page that stopped; the capture tab decides below.
            if not self.light:
                raise
        if self.light:
            self.world_name = f"acl_{secrets.token_hex(6)}"
            self._reset_world()
            return self._light_recapture(timeout)
        self.tab.reload()
        self._reset_world()
        return self.wait_ready(timeout=timeout)

    # -- ACL-2344: the light work tab
    #: `callable(graph, timeout) -> state`: opens a capture tab, loads Ads Manager once, hands the token into
    #: `graph` (set by the warm lease). None - a lost token cannot be taken again (the action stops).
    light_recapture: Callable[["InPageGraph", float], dict] | None = None
    #: ACL-2593: set by the lease owner; switches the lease to an Ads Manager tab and returns its graph
    #: (a form-background upload needs the page secrets, which a light tab does not have).
    leave_light: Callable[[], Any] | None = None
    #: ACL-2746: how many times the token was taken again within this lease - telemetry only (each = one Ads Manager
    #: load). There is NO limit: a lost session is re-captured as often as needed (owner rule: no agent-made stops).
    light_recaptures = 0
    #: Per-attempt wait of ONE capture (not a bound on the run: a failed attempt is followed by another).
    LIGHT_CAPTURE_WAIT_S = 90.0

    @property
    def light(self) -> bool:
        return getattr(getattr(self, "tab", None), "light", None) is not None

    light_act_id = ""

    def _add_referrer(self, spec: dict) -> None:
        """Light mode: every fetch of the work tab carries the act's campaigns URL as `referrer` (spec 5)."""
        if self.light and self.light_act_id:
            spec["referrer"] = ads_manager_url(self.light_act_id)

    def bind_act(self, act_id: str) -> None:
        """Light mode: the account of the next calls, WITHOUT navigating (the light tab serves every act)."""
        from src.fb_api.light_tab import LIGHT_URL

        act = "act_" + act_digits(act_id)
        self.light_act_id = act
        self.validation_act = (act if not self.object_updates and re.fullmatch(r"act_[0-9]{5,}", act)
                               and (not self.write_act or self.write_act == act) else None)
        self._expected_url = LIGHT_URL

    def receive_from(self, src: "InPageGraph", *, wait_s: float = 8.0) -> str:
        """Take the token from the helper of `src` (another tab or another world). '' or a reason code."""
        from src.fb_api import light_tab

        return light_tab.hand_over(src, self, wait_s=wait_s)

    def _light_recapture(self, timeout: float) -> dict:
        if self.light_recapture is None:
            return {"kind": "ads_manager", "light": True, "has_token": False}
        self.light_recaptures += 1
        got = self.light_recapture(self, timeout)
        return got if isinstance(got, dict) else {"kind": "unknown", "has_token": False}

    def _light_check(self, state: Any, *, timeout: float) -> None:
        """Before a call on the light tab: our document, our token - else take it again (no limit) or stop on a real Meta stop.

        Only local CDP; a re-capture is one Ads Manager load in a separate tab (counted in telemetry).
        """
        doc = getattr(self.tab, "light", None)
        reason = doc.document_intact(timeout=timeout) if doc is not None else "work_tab_dead"
        if reason in ("light_doc_wrong_origin", "work_tab_dead"):
            raise self._stop_connection(PageIdentityError())
        if not reason and isinstance(state, dict) and state.get("has_token"):
            return
        self._note_loss("session_lost:" + (reason or "no_token"))
        self.world_name = f"acl_{secrets.token_hex(6)}"
        self._reset_world()
        got = self._recapture_until_settled(timeout)
        if got.get("kind") == "checkpoint":
            raise self._stop_connection(PageIdentityError("checkpoint", signal=_state_signal(got)))
        if got.get("kind") == "login":
            raise self._stop_connection(PageIdentityError("login", signal=_state_signal(got)))

    def _recapture_until_settled(self, timeout: float) -> dict:
        """ACL-2746: take the Graph session again until it is back - no count limit, no overall time bound. Only a
        real Meta stop (login / checkpoint) or a light tab that is gone ends it; a plain miss is tried again."""
        while True:
            self._raise_if_job_stopped()
            got = self._light_recapture(self.LIGHT_CAPTURE_WAIT_S)
            if got.get("has_token") or got.get("kind") in ("login", "checkpoint"):
                return got
            if self.light_recapture is None:
                raise PageFailed("the lightweight page lost its Graph session and there is no way to take it "
                                 "again; nothing more was sent")
            if got.get("lost"):             # no capture tab can be opened: the browser / profile is gone
                self._note_loss("capture_tab_unavailable")
                raise self._stop_connection(PageIdentityError())
            doc = getattr(self.tab, "light", None)
            gone = doc.document_intact(timeout=5.0) if doc is not None else "work_tab_dead"
            if gone in ("light_doc_wrong_origin", "work_tab_dead"):
                self._note_loss("work_tab_lost:" + gone)
                raise self._stop_connection(PageIdentityError())
            self._note_loss("recapture_no_token:" + str(got.get("kind") or "unknown"))
            self._raise_if_job_stopped()
            self._sleep(1.0)

    def _raise_if_job_stopped(self) -> None:
        """ACL-2746: the user's Stop ends the wait (the job's cancel, as every other patient wait does)."""
        try:
            from src.fb_api import warm

            job = warm._JOB_WAIT.get()
        except Exception:  # noqa: BLE001
            job = None
        if job is not None and job.cancelled():
            self._note_loss("job_stopped")
            raise PageFailed("stopped by the user while the lightweight page took its Graph session again; "
                             "nothing more was sent")

    def _note_loss(self, reason: str) -> None:
        """ACL-2746: one telemetry row with the reason code of a lost session / tab (codes only, never raises)."""
        try:
            from src.fb_api import light_tab

            light_tab._record({"event": "fb_api_tab_context", "phase": "light_lost", "mode": "light",
                               "lost_reason": reason[:80], "recapture_count": self.light_recaptures})
        except Exception:  # noqa: BLE001
            pass
