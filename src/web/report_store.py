"""The last finished dashboard page, kept on disk (ACL-2207).

After a restart the in-memory report cache is empty and the first page used to
be the "getting your dashboard ready" screen for 3-5 minutes. This module keeps
the last finished page per view (campaign manager + period + compare inputs)
under the machine config folder so a restart can show it at once while the real
report is rebuilt in the background.

What is stored is the rendered page (text), not the report object: the report
holds DataFrames of tens of thousands of statistics rows, the page is what the buyer saw. The
file is gzip-compressed JSON with a SHA-256 of the page, so a damaged or foreign
file is just "no stored page"; nothing in it is ever executed or unpickled.

A stored page is never presented as current when it may not be. Every stored
page carries the key it was built under:

  code      the running version (release tag / git sha) and the template files
  source    BI revision, or the local stats archive's version without BI
  settings  currencies / timezones, removed accounts, the account map

``compare`` lists the parts that differ from now. Nothing differs -> "cached"
(badge "from cache, refreshing"); anything differs -> "outdated" with a red
marker that names why. Either way the caller rebuilds in the background.
"""
from __future__ import annotations

import gzip
import hashlib
import html as html_lib
import json
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from config.paths import _atomic_write, get_local_config_dir

SCHEMA = 1

# Caps. A page with every country is a few MB of HTML, ~10x smaller gzipped.
# ACL-2668 (решение владельца 16.11): мгновенно показываем только свежую копию,
# не старше суток. Более старая не показывается и удаляется — байер ждёт сборку.
DEFAULT_MAX_AGE_DAYS = 1
MAX_ENTRIES = 12                    # distinct views kept on disk
MAX_ENTRY_BYTES = 40 * 1024 * 1024  # compressed file; bigger pages are not stored
MAX_TOTAL_BYTES = 150 * 1024 * 1024  # all stored files together
MAX_PAGE_CHARS = 200 * 1024 * 1024   # decompressed guard against a gzip bomb

_SUFFIX = ".json.gz"
_LOCK = threading.Lock()  # one writer/pruner at a time inside this process

# Which differing key part says what to the person looking at the page.
REASON_TEXT = {
    "code": "the dashboard has been updated since",
    "source": "newer statistics may be available",
    "settings": "currency, timezone, removed accounts or the account map changed",
}


def enabled() -> bool:
    return (os.environ.get("ACL_REPORT_DISK_CACHE") or "1").strip().lower() not in {"0", "false", "off", "no"}


def max_age_seconds() -> float:
    try:
        days = float(os.environ.get("ACL_REPORT_CACHE_DAYS") or DEFAULT_MAX_AGE_DAYS)
    except ValueError:
        days = DEFAULT_MAX_AGE_DAYS
    return max(days, 0.0) * 86400.0


def cache_dir() -> Path:
    """Next to the other machine files, never inside the checkout."""
    return Path(get_local_config_dir()) / "report_cache"


def _normalize(value: Any) -> Any:
    """What a value looks like after a JSON round trip (tuples -> lists)."""
    return json.loads(json.dumps(value, default=str, sort_keys=True))


def entry_name(inputs: Dict[str, str]) -> str:
    raw = json.dumps(_normalize(inputs), sort_keys=True, ensure_ascii=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32] + _SUFFIX


def compare(stored: Dict[str, Any], current: Dict[str, Any]) -> List[str]:
    """Names of the key parts that differ; empty means the stored page is current."""
    reasons = []
    for part in ("code", "source", "settings"):
        now = current.get(part)
        # A part that could not be determined now cannot vouch for the page.
        if now is None or _normalize(stored.get(part)) != _normalize(now):
            reasons.append(part)
    return reasons


@dataclass
class StoredPage:
    html: str
    saved_at: float
    reasons: List[str] = field(default_factory=list)

    @property
    def outdated(self) -> bool:
        return bool(self.reasons)


def _read_file(path: Path) -> Optional[Dict[str, Any]]:
    """The decoded entry, or None for anything that is not a valid one."""
    try:
        if path.stat().st_size > MAX_ENTRY_BYTES:
            return None
        with gzip.open(path, "rb") as fh:
            raw = fh.read(MAX_PAGE_CHARS + 1)
        if len(raw) > MAX_PAGE_CHARS:
            return None
        doc = json.loads(raw.decode("utf-8"))
        page = doc["html"]
        if (
            not isinstance(doc, dict) or doc.get("schema") != SCHEMA
            or not isinstance(page, str) or not isinstance(doc.get("key"), dict)
            or not isinstance(doc.get("inputs"), dict)
            or not isinstance(doc.get("saved_at"), (int, float))
            or hashlib.sha256(page.encode("utf-8")).hexdigest() != doc.get("html_sha256")
        ):
            return None
        return doc
    except Exception:  # noqa: BLE001 — damaged, truncated, foreign: rebuild instead
        return None


def _discard(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def exists(inputs: Dict[str, str]) -> bool:
    """Cheap stat-only check, safe on the event loop: is there a stored page at all."""
    try:
        return enabled() and (cache_dir() / entry_name(inputs)).is_file()
    except OSError:
        return False


def load(inputs: Dict[str, str], current_key: Dict[str, Any]) -> Optional[StoredPage]:
    """The stored page for this view, with what differs from now, or None."""
    if not enabled():
        return None
    path = cache_dir() / entry_name(inputs)
    if not path.is_file():
        return None
    doc = _read_file(path)
    if doc is None:
        _discard(path)
        return None
    if _normalize(doc["inputs"]) != _normalize(inputs):  # name clash or a swapped file
        return None
    if time.time() - float(doc["saved_at"]) > max_age_seconds():
        _discard(path)
        return None
    from src.analysis_agent import web_bi_mapping
    with web_bi_mapping.pinned():
        mapping_key = web_bi_mapping.cache_key()
        if mapping_key is not None:
            try:
                web_bi_mapping.load()
            except (OSError, ValueError):
                return None
            source = doc["key"].get("source")
            if not isinstance(source, list) or len(source) != 3 or source[-1] != mapping_key:
                return None
            current_source = current_key.get("source")
            if (not isinstance(current_source, (list, tuple)) or len(current_source) != 3
                    or current_source[-1] != mapping_key):
                return None
        return StoredPage(doc["html"], float(doc["saved_at"]), compare(doc["key"], current_key))


def save(inputs: Dict[str, str], key: Dict[str, Any], page: str) -> bool:
    """Store the finished page atomically; False when skipped or failed.

    Never raises: losing the on-disk copy must not break the page that was
    just rendered.
    """
    if not enabled() or not page or any(key.get(p) is None for p in ("code", "source", "settings")):
        return False
    try:
        doc = {
            "schema": SCHEMA,
            "inputs": _normalize(inputs),
            "key": _normalize(key),
            "saved_at": time.time(),
            "html_sha256": hashlib.sha256(page.encode("utf-8")).hexdigest(),
            "html": page,
        }
        blob = gzip.compress(json.dumps(doc, ensure_ascii=False).encode("utf-8"), compresslevel=5)
        if len(blob) > MAX_ENTRY_BYTES:
            return False
        directory = cache_dir()
        with _LOCK:
            directory.mkdir(parents=True, exist_ok=True)
            try:
                os.chmod(directory, 0o700)  # no-op on Windows; the profile ACL applies there
            except OSError:
                pass
            _atomic_write(directory / entry_name(inputs), blob)
            _prune(directory)
        return True
    except Exception:  # noqa: BLE001
        return False


def _prune(directory: Path) -> None:
    """Drop expired and surplus entries and leftover temp files (oldest first)."""
    now = time.time()
    limit = max_age_seconds()
    kept = []
    for path in directory.iterdir():
        try:
            st = path.stat()
        except OSError:
            continue
        if path.name.endswith(".tmp"):
            if now - st.st_mtime > 3600:
                _discard(path)
        elif path.name.endswith(_SUFFIX):
            if now - st.st_mtime > limit:
                _discard(path)
            else:
                kept.append((st.st_mtime, st.st_size, path))
    kept.sort(key=lambda item: item[0], reverse=True)  # newest first
    total = 0
    for index, (_mtime, size, path) in enumerate(kept):
        total += size
        if index >= MAX_ENTRIES or total > MAX_TOTAL_BYTES:
            _discard(path)
            total -= size


# ── The marker injected into a stored page ─────────────────────────────

# ACL-2782: вместо большой красной плашки внизу слева и красной рамки страницы —
# одна короткая строка в верхней строке статуса (рядом с Last updated / Version).
# Если сохранённая страница отрисована старой сборкой и такой строки в шапке нет,
# маленький фиксированный чип сверху. Id элементов прежние: на них опираются скрипт и тесты.
_CHIP_STYLE = (
    "display:inline-flex;flex-wrap:wrap;align-items:center;gap:2px 10px;box-sizing:border-box;"
    "padding:1px 8px;border-radius:5px;font:500 11px/1.5 system-ui,sans-serif;"
    "border:1px solid {border};background:{bg};color:{fg};"
)
_FLOATING_STYLE = "position:fixed;top:6px;right:8px;z-index:870;max-width:calc(100vw - 16px);"
_STYLES = {
    "cached": dict(bg="#fff4d6", fg="#5c4300", border="#d9a400"),
    "outdated": dict(bg="#ffe9c7", fg="#7a3d00", border="#d98200"),
    "error": dict(bg="#fde2e2", fg="#8f1111", border="#b91c1c"),
}

_SCRIPT = """
<script>
(function () {
  var RELOAD_ON_READY = __RELOAD_ON_READY__;
  var bar = document.getElementById('acl-stored-bar');
  var note = document.getElementById('acl-stored-note');
  if (!bar || !note) { return; }
  var timer = null;
  function stop() { if (timer) { clearInterval(timer); timer = null; } }
  function plural(n, one, many) { return n + ' ' + (n === 1 ? one : many); }
  function age() {
    var sec = Math.max(0, Math.round(Date.now() / 1000 - Number(bar.getAttribute('data-saved-at'))));
    if (sec < 90) { return 'just now'; }
    if (sec < 5400) { return Math.round(sec / 60) + ' min ago'; }
    if (sec < 172800) { return Math.round(sec / 3600) + ' h ago'; }
    return Math.round(sec / 86400) + ' days ago';
  }
  // Что держит пересборку: публикации (с именами) и открытые окна профилей; тот же текст собирает Python.
  function waits(slots) {
    // Открытые окна профилей пересборку не откладывают (ACL-2668) - не называем их.
    var jobs = (slots && slots.accounts) || [], names = [];
    jobs.forEach(function (j) { if (j.account) { names.push(j.account); } });
    if (!jobs.length) { return null; }
    var shown = names.slice(0, 3).join(', ') + (names.length > 3 ? ' +' + (names.length - 3) : '');
    return plural(jobs.length, 'publish', 'publishes') + (shown ? ' (' + shown + ')' : '');
  }
  function compose(slots) {
    var why = bar.getAttribute('data-why');
    var parts = ['Saved ' + age()];
    if (why) { parts.push(why); }
    var w = waits(slots);
    parts.push(w ? 'waiting for ' + w : 'rebuild is waiting for the computer', 'updates by itself');
    return parts.join(' · ');
  }
  var original = note.textContent;
  function deferredNote() {
    fetch('/publish-jobs/slots', {cache: 'no-store'})
      .then(function (r) { return r.json(); })
      .then(function (slots) { note.textContent = compose(slots); })
      .catch(function () { note.textContent = compose(null); });
  }
  // Свежий фрагмент /account-map вместо перезагрузки: черновики билдера и идущие задания не трогаем.
  // Любая ошибка — опрос уже остановлен, страница остаётся как была.
  function swapInPlace(s) {
    fetch('/account-map' + window.location.search, {cache: 'no-store', credentials: 'same-origin'})
      .then(function (r) { if (!r.ok) { throw new Error('account-map'); } return r.text(); })
      .then(function (html) {
        if (typeof window.aclSwapAccountMap !== 'function') { return; }
        window.aclSwapAccountMap(html);
        var at = document.getElementById('acl-built-at');
        if (at && s.built_at) { at.textContent = s.built_at; }
        var b = document.getElementById('acl-stored-bar');
        if (b) { b.remove(); }
      })
      .catch(function () {});
  }
  function poll() {
    fetch('/report/status' + window.location.search, {cache: 'no-store'})
      .then(function (r) { return r.json(); })
      .then(function (s) {
        if (s.ready) { stop(); if (RELOAD_ON_READY) { window.location.reload(); } else { swapInPlace(s); } }
        else if (s.deferred) { deferredNote(); }
        else if (s.error) {
          stop();
          bar.setAttribute('data-state', 'error');
          bar.style.cssText = bar.getAttribute('data-error-style');
          note.textContent = 'Saved ' + age() + ' · refresh failed: ' + s.error;
        }
        else { note.textContent = original; }
      })
      .catch(function () {});
  }
  if (bar.getAttribute('data-polling') === '1') {
    timer = setInterval(poll, 3000);
    poll();
  }
})();
</script>
"""


def _age_text(saved_at: float) -> str:
    seconds = max(0, int(time.time() - saved_at))
    if seconds < 90:
        return "just now"
    if seconds < 5400:
        return f"{round(seconds / 60)} min ago"
    if seconds < 172800:
        return f"{round(seconds / 3600)} h ago"
    return f"{round(seconds / 86400)} days ago"


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def waiting_text(slots: Optional[Dict[str, Any]]) -> Optional[str]:
    """Publishes (with names) that hold the rebuild back; None when there are none.

    Open profile windows are not named: they do not defer the rebuild (ACL-2668).
    """
    jobs = (slots or {}).get("accounts") or []
    if not jobs:
        return None
    names = [str(j.get("account")) for j in jobs if j.get("account")]
    shown = ", ".join(names[:3]) + (f" +{len(names) - 3}" if len(names) > 3 else "")
    return _plural(len(jobs), "publish", "publishes") + (f" ({shown})" if shown else "")


def _load_slots() -> Optional[Dict[str, Any]]:
    try:
        from src.web.publish_jobs import slots_snapshot

        return slots_snapshot()
    except Exception:  # noqa: BLE001 - the line must render without the queue data
        return None


def _why(stored: StoredPage) -> str:
    return "; ".join(REASON_TEXT[r] for r in stored.reasons if r in REASON_TEXT)


def status_text(stored: StoredPage, *, error: Optional[str] = None, deferred: bool = False,
                slots: Optional[Dict[str, Any]] = None) -> str:
    """One short line: how old the saved numbers are and why they are not rebuilt yet."""
    parts = [f"Saved {_age_text(stored.saved_at)}"]
    if error:
        parts.append(f"refresh failed: {error}")
        return " · ".join(parts)
    if stored.outdated:
        parts.append(_why(stored))
    if deferred:
        waits = waiting_text(slots)
        parts.append(f"waiting for {waits}" if waits else "rebuild is waiting for the computer")
    elif stored.outdated:
        parts.append("rebuilding")
    else:
        parts.append("refreshing")
    parts.append("updates by itself")
    return " · ".join(parts)


def decorate(stored: StoredPage, *, error: Optional[str] = None, deferred: bool = False,
             slots: Optional[Dict[str, Any]] = None) -> str:
    """The stored page with a compact state line; the stored text is untouched.

    The line goes into the header status line (next to Last updated / Version);
    a page from an older build has no such place, so a small fixed chip is used.
    ``error`` is a failed rebuild: shown in red, polling stops.
    ``deferred``: the rebuild waits for free memory (ACL-2668); polling
    goes on and the numbers update in place once the new report is ready; a full
    reload happens only when the stored page was rendered by different code (ACL-2671).
    """
    if deferred and not error and slots is None:
        slots = _load_slots()
    state = "error" if error else "outdated" if stored.outdated else "cached"
    text = status_text(stored, error=error, deferred=deferred, slots=slots)
    # ACL-3217: a page saved before the per-employee localStorage namespace gets it now.
    from src.web.web_child import with_web_storage

    page = with_web_storage(stored.html)
    lower = page.lower()
    meta = lower.find('class="brand-meta"')
    dl_end = lower.find("</dl>", meta) if meta != -1 else -1
    style = _CHIP_STYLE.format(**_STYLES[state])
    error_style = _CHIP_STYLE.format(**_STYLES["error"])
    if dl_end == -1:
        style, error_style = _FLOATING_STYLE + style, _FLOATING_STYLE + error_style
    why = html_lib.escape(_why(stored)) if stored.outdated else ""
    chip = (
        f'<div id="acl-stored-bar" data-state="{state}" data-polling="{0 if error else 1}" '
        f'data-saved-at="{stored.saved_at:.0f}" data-why="{why}" '
        f'data-error-style="{html_lib.escape(error_style, quote=True)}" '
        f'role="status" style="{style}">'
        f'<span id="acl-stored-note">{html_lib.escape(text)}</span>'
        # ACL-2311: the saved page is from the previous build and may not have the
        # Connections button; the dialog code comes from /static (always current).
        '<a href="#" id="acl-stored-connections" style="color:inherit;text-decoration:underline" '
        'onclick="if(window.aclConnections){window.aclConnections.open()}return false;">Connections</a>'
        "</div>"
    )
    reload_on_ready = "true" if "code" in stored.reasons else "false"
    tail = (
        '<script src="/static/connections.js"></script>'
        # ACL-2899: синхронизация аккаунтов юзера нужна и на сохранённой странице (скрипт сам не дублируется)
        '<script src="/static/user_accounts_sync.js"></script>'
        + _SCRIPT.replace("__RELOAD_ON_READY__", reload_on_ready)
    )
    if dl_end != -1:
        page = page[:dl_end] + chip + page[dl_end:]
    else:  # шапки нет: чип сразу после <body>
        body = lower.find("<body")
        end = lower.find(">", body) + 1 if body != -1 else 0
        page = page[:end] + chip + page[end:]
    # Скрипты — в конец: чип в шапке разбирается позже начала <body>.
    close = page.lower().rfind("</body>")
    return page[:close] + tail + page[close:] if close != -1 else page + tail
