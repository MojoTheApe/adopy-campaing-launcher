"""ACL-3098: машинный координатор мест профилей для веб-режима.

Каждый процесс ACL сам решает, сколько профилей Multilogin поднять (`ProfileSlots`). На общем
сервере это N детей-процессов, и каждый решал бы за всю машину: RAM переподписалась бы в N раз.
Здесь одно решение на машину, его держит процесс шлюза:

* место даётся, только когда разом выполнено: идущих меньше потолка, предел Multilogin не взят,
  тот же профиль никем не занят, память проходит ту же проверку, что `profile_slots.decide`;
* очередь честная между людьми: следующим идёт ждущий с наименьшим числом идущих мест, при
  равенстве — более ранний запрос; у одного человека не больше `per_holder_max` мест;
* место живёт, пока ребёнок шлёт heartbeat: упавший ребёнок за `lease_ttl_s` отдаёт всё;
* «тёплый» профиль (задание кончилось, окно открыто) места не держит, но память держит. Остыв
  (`warm_idle_close_s` без заданий), он закрывается; при нехватке памяти первым закрывается самый
  холодный. Окна «на проверку» и «с проблемой» по памяти не вытесняются никогда, а остывают за
  `kept_idle_close_s`; окно, удержанное «у байера» (`held`), координатор не трогает вовсе.

Состояние только в памяти. После перезапуска шлюза дети пере-регистрируют свои места
(`reattach`); первые `reattach_grace_s` новых мест не выдаётся.
Чистая логика: часы, память и замер профилей подаются снаружи, сети здесь нет.
"""
from __future__ import annotations

import logging
import math
import secrets
import threading
import time
from dataclasses import replace
from typing import Any, Callable

from src.web.profile_slots import (
    EVICT_REASONS,
    KEPT_CONVENIENCE,
    KEPT_PROBLEM,
    KEPT_REVIEW,
    MemoryReading,
    SlotSettings,
    decide,
    load_settings,
    measure_profiles,
    read_memory,
)

log = logging.getLogger(__name__)

LEASE_TTL_S = 60.0
WAITER_TTL_S = 15.0
REATTACH_GRACE_S = 20.0
HEARTBEAT_S = 15
WARM_IDLE_CLOSE_S = 15 * 60.0
KEPT_IDLE_CLOSE_S = 60 * 60.0
MEASURE_TTL_S = 5.0
#: Окно, которое попросили закрыть ради места, не закрылось за это время (окно занято, стоп MLX
#: не прошёл): просьба снимается, окно больше не выбирается жертвой, и вытеснение идёт дальше.
#: Иначе одно зависшее окно навсегда остановило бы вытеснение для всех сотрудников.
PRESSURE_CLOSE_TIMEOUT_S = 120.0
SERVER_PROFILE_GB = 3.5
RUNNING = "running"
WARM = "warm"
#: ACL-3199 N1: ответ на поздний возврат места, которое уже не помещается: ребёнок закрывает окно.
REATTACH_REFUSED = "reattach_refused"


def default_server_ceiling(total_mb: int | None, max_children: int) -> int:
    """floor((0.92·RAM − 8 − 0.4·детей) / 3.5 ГБ), в пределах 1–32 (ACL-3098 G-B)."""
    from src.web.run_limits import SERVER_CEILING_BOUNDS

    low, high = SERVER_CEILING_BOUNDS
    total_gb = max(0.0, float(total_mb or 0) / 1024.0)
    raw = math.floor((0.92 * total_gb - 8.0 - 0.4 * max(0, int(max_children))) / SERVER_PROFILE_GB)
    return int(min(high, max(low, raw)))


def _norm(profile: str) -> str:
    return str(profile or "").strip().lower()


#: ACL-3173: how long a dropped ("gone") lease id is remembered, so a lost heartbeat reply or a late
#: reattach of it is answered "gone" and never brought back.
GONE_KEEP_S = 600.0


#: `is_held` answers: a real hold (refuse for good) or an unreadable/damaged record (wait, ask again).
HELD = "held"
UNSURE = "unsure"


def _profile_held(profile_id: str) -> str:
    """ACL-3173: "held" — with a buyer on their own PC; "unsure" — its hold record cannot be read; "" — free."""
    from src.web import buyer_holds

    hold = buyer_holds.held_profile_id(profile_id)
    if hold is None:
        return ""
    return UNSURE if hold.damaged else HELD


def _holds_of(holder: str) -> int:
    """ACL-3173: how many accounts this employee has taken to their own PC from this machine."""
    from src.web import buyer_holds
    from src.web_gateway.children import holder_of

    return sum(1 for hold in buyer_holds.active() if not hold.damaged and holder_of(hold.by_email) == holder)


class SlotCoordinator:
    """Места профилей на всю машину. Потокобезопасен; сеть — в `slots_server`."""

    def __init__(
        self,
        *,
        ceiling: int,
        per_holder_max: int | None = None,
        multilogin_limit: int | None = None,
        memory: Callable[[], MemoryReading | None] = read_memory,
        measure: Callable[[list[str]], dict[str, int]] | None = None,
        settings: Callable[[], SlotSettings] = load_settings,
        clock: Callable[[], float] = time.monotonic,
        lease_ttl_s: float = LEASE_TTL_S,
        waiter_ttl_s: float = WAITER_TTL_S,
        reattach_grace_s: float = REATTACH_GRACE_S,
        warm_idle_close_s: float = WARM_IDLE_CLOSE_S,
        kept_idle_close_s: float = KEPT_IDLE_CLOSE_S,
        is_held: Callable[[str], Any] = _profile_held,
        holds_of: Callable[[str], int] = _holds_of,
    ) -> None:
        self.ceiling = max(1, int(ceiling))
        self.per_holder_max = (max(1, int(per_holder_max)) if per_holder_max
                               else max(1, math.ceil(self.ceiling / 2)))
        self.multilogin_limit = int(multilogin_limit) if multilogin_limit else None
        self._memory = memory
        self._measure = measure if measure is not None else measure_profiles
        self._settings = settings
        self._clock = clock
        self._lease_ttl_s = float(lease_ttl_s)
        self._waiter_ttl_s = float(waiter_ttl_s)
        self._warm_idle_close_s = float(warm_idle_close_s)
        self._kept_idle_close_s = float(kept_idle_close_s)
        self._lock = threading.RLock()
        self._leases: dict[str, dict[str, Any]] = {}
        self._waiters: dict[str, dict[str, Any]] = {}
        self._grace_until = clock() + float(reattach_grace_s)
        self._measured: tuple[float, int | None] = (-1e18, None)
        self._last_decision: dict[str, Any] = {}
        self._is_held = is_held
        self._holds_of = holds_of
        #: ACL-3173 B3: lease id → (reason, when) of leases dropped because the profile went to a buyer.
        self._gone: dict[str, tuple[str, float]] = {}
        #: ACL-3173 M5: a waiter refused for good (held profile): its next poll gets this answer once.
        self._final: dict[str, dict[str, Any]] = {}

    # ── подсчёты (под замком) ─────────────────────────────────────────

    @staticmethod
    def _holds_slot(lease: dict[str, Any]) -> bool:
        # Окно «на проверку» держит место, как и на десктопе (ACL-1603); удобное и проблемное — нет.
        return lease["state"] == RUNNING or (lease["state"] == WARM and lease["kind"] == KEPT_REVIEW)

    def _slots_used(self, *, except_lease: str = "") -> int:
        return sum(1 for lid, lease in self._leases.items() if lid != except_lease and self._holds_slot(lease))

    def _holder_running(self, holder: str) -> int:
        return sum(1 for lease in self._leases.values() if lease["holder"] == holder and self._holds_slot(lease))

    def _busy_profiles(self) -> set[str]:
        return {_norm(lease["profile_id"]) for lease in self._leases.values()
                if lease["state"] == RUNNING or lease.get("close")}

    def _warm_on(self, profile: str) -> dict[str, Any] | None:
        for lease in self._leases.values():
            if lease["state"] == WARM and not lease.get("close") and _norm(lease["profile_id"]) == _norm(profile):
                return lease
        return None

    def _by_job(self, job_id: str) -> dict[str, Any] | None:
        for lease in self._leases.values():
            if lease["job_id"] == job_id and lease["state"] == RUNNING:
                return lease
        return None

    def _measured_mb(self) -> int | None:
        now = self._clock()
        at, value = self._measured
        if now - at < MEASURE_TTL_S:
            return value
        profiles = sorted({lease["profile_id"] for lease in self._leases.values()})
        value = None
        if profiles:
            try:
                per = self._measure(profiles) or {}
            except Exception:
                log.warning("Could not measure open profiles", exc_info=True)
                per = {}
            settle = self._settings().settle_s
            floor = self._settings().profile_mb
            values: list[int] = []
            for lease in self._leases.values():
                mb = per.get(lease["profile_id"])
                if mb is None:
                    continue
                # Молодой профиль ещё не открыл кабинет — не легче оценки (как в ProfileSlots).
                values.append(max(int(mb), floor) if now - lease["started"] < settle else int(mb))
            if values:
                value = int(sum(values) / len(values))
        self._measured = (now, value)
        return value

    # ── просрочки и остывание (под замком) ─────────────────────────────

    def _expire(self) -> None:
        now = self._clock()
        for lid in [lid for lid, lease in self._leases.items() if now - lease["last_hb"] >= self._lease_ttl_s]:
            gone = self._leases.pop(lid)
            log.info("Slot lease of %s expired without heartbeat (holder %s)", gone["job_id"], gone["holder"])
        for jid in [jid for jid, w in self._waiters.items() if now - w["last_poll"] >= self._waiter_ttl_s]:
            del self._waiters[jid]

    def _cool(self) -> None:
        now = self._clock()
        for lease in self._leases.values():
            if lease.get("close") == "pressure" and now - lease.get("close_at", now) >= PRESSURE_CLOSE_TIMEOUT_S:
                lease["close"] = None
                lease["evict_failed"] = True
                log.warning("Warm profile of holder %s did not close for room; trying another", lease["holder"])
            if lease["state"] != WARM or lease.get("close") or lease.get("held"):
                continue
            limit = (self._kept_idle_close_s if lease["kind"] in (KEPT_REVIEW, KEPT_PROBLEM)
                     else self._warm_idle_close_s)
            if limit > 0 and now - lease["last_used"] >= limit:
                lease["close"] = "cold"

    def _evictable(self, for_profile: str) -> dict[str, Any] | None:
        """Самое холодное удобное тёплое окно (LRU): не на проверке, не с проблемой, не «у байера»."""
        best = None
        for lease in self._leases.values():
            if (lease["state"] != WARM or lease.get("close") or lease.get("held") or lease.get("evict_failed")
                    or lease["kind"] not in ("", KEPT_CONVENIENCE)
                    or _norm(lease["profile_id"]) == _norm(for_profile)):
                continue
            if best is None or lease["last_used"] < best["last_used"]:
                best = lease
        return best

    def _closing(self) -> int:
        return sum(1 for lease in self._leases.values() if lease.get("close") == "pressure")

    # ── решение (под замком) ──────────────────────────────────────────

    def _order(self) -> list[str]:
        return sorted(self._waiters, key=lambda j: (self._holder_running(self._waiters[j]["holder"]),
                                                   self._waiters[j]["since"]))

    def _grant(self, job_id: str, reuse: dict[str, Any] | None) -> dict[str, Any]:
        w = self._waiters.pop(job_id)
        now = self._clock()
        if reuse is not None:
            self._leases.pop(reuse["lease_id"], None)
        lid = secrets.token_hex(12)
        self._leases[lid] = {"lease_id": lid, "holder": w["holder"], "job_id": job_id,
                             "profile_id": w["profile_id"], "account": w["account"], "state": RUNNING,
                             "kind": "", "held": False, "started": now if reuse is None else reuse["started"],
                             "granted_at": now, "last_hb": now, "last_used": now, "close": None,
                             "reused_warm": reuse is not None}
        return self._leases[lid]

    def _evaluate(self) -> dict[str, dict[str, Any]]:
        """Выдать всё, что можно, по честному порядку. Ответ: job_id ждущего → причина ожидания."""
        self._expire()
        self._cool()
        held: dict[str, dict[str, Any]] = {}
        if self._clock() < self._grace_until:
            for pos, jid in enumerate(self._order(), 1):
                held[jid] = {"reason": "reattach_grace", "position": pos}
            return held
        while True:
            busy = self._busy_profiles()
            head_reason: dict[str, Any] | None = None
            head = None
            for jid in self._order():
                w = self._waiters[jid]
                verdict = self._held(w["profile_id"])
                if verdict == UNSURE:
                    # A record that cannot be read (damaged, or a passing read error): never started, never
                    # failed for good — this waiter is skipped and asked about again.
                    held[jid] = {"reason": "held"}
                    continue
                if verdict:
                    # ACL-3173 M5: refused for good, never parked at the head of the queue.
                    self._waiters.pop(jid)
                    self._final[jid] = {"granted": False, "reason": "held", "final": True}
                    held.pop(jid, None)
                    continue
                if _norm(w["profile_id"]) in busy:
                    held[jid] = {"reason": "profile"}
                    continue
                if self._holder_running(w["holder"]) >= self.per_holder_max:
                    held[jid] = {"reason": "holder_cap"}
                    continue
                head = jid
                break
            if head is None:
                break
            w = self._waiters[head]
            reuse = self._warm_on(w["profile_id"])
            verdict = self._decide(reuse)
            self._last_decision = dict(verdict)
            if verdict.get("allow"):
                held.pop(head, None)
                self._grant(head, reuse)
                continue
            reason = str(verdict.get("reason") or "")
            out = {"reason": reason}
            if reason in EVICT_REASONS or reason in ("memory_unknown_full", "multilogin_limit"):
                if not self._closing():
                    victim = self._evictable(w["profile_id"])
                    if victim is not None:
                        victim["close"] = "pressure"
                        victim["close_at"] = self._clock()
                        log.info("Closing the coldest warm profile of holder %s for room", victim["holder"])
                out["closing"] = self._closing()
            head_reason = out
            held[head] = out
            break
        order = self._order()
        for pos, jid in enumerate(order, 1):
            entry = held.setdefault(jid, {"reason": "order"})
            if entry["reason"] == "order" and head_reason and head_reason["reason"] in (
                    "ceiling", "multilogin_limit"):
                entry["reason"] = head_reason["reason"]
            entry["position"] = pos
        return held

    def _held(self, profile_id: str) -> str:
        """HELD, UNSURE or "" (a bool from a test double counts as HELD / "")."""
        try:
            got = self._is_held(str(profile_id or ""))
        except Exception:
            # Fail closed for this profile only: a broken hold check never starts it (and never fails it).
            log.exception("Could not check the buyer hold of a profile; it waits")
            return UNSURE
        if got in (HELD, UNSURE):
            return got
        return HELD if got else ""

    def _prune_gone(self) -> None:
        now = self._clock()
        for lid in [lid for lid, (_, at) in self._gone.items() if now - at >= GONE_KEEP_S]:
            del self._gone[lid]

    def _decide(self, reuse: dict[str, Any] | None) -> dict[str, Any]:
        slots = self._slots_used(except_lease=reuse["lease_id"] if reuse and reuse["kind"] == KEPT_REVIEW else "")
        if slots >= self.ceiling:
            return {"allow": False, "reason": "ceiling", "running": slots, "cap": self.ceiling}
        if reuse is None and self.multilogin_limit is not None and len(self._leases) >= self.multilogin_limit:
            return {"allow": False, "reason": "multilogin_limit", "open": len(self._leases),
                    "limit": self.multilogin_limit}
        settings = replace(self._settings(), ceiling=self.ceiling, override=None)
        now = self._clock()
        warming = sum(1 for lease in self._leases.values()
                      if lease["state"] == RUNNING and not lease["reused_warm"]
                      and now - lease["granted_at"] < settings.warmup_s)
        return decide(slots, warming, self._memory(), settings, self._measured_mb(),
                      profile_open=reuse is not None)

    # ── интерфейс ─────────────────────────────────────────────────────

    def acquire(self, *, holder: str, job_id: str, profile_id: str, account: str = "") -> dict[str, Any]:
        """Место для задания или место в очереди. Повтор с тем же `job_id` безопасен."""
        holder, job_id = str(holder or ""), str(job_id or "")
        if not holder or not job_id:
            return {"granted": False, "reason": "bad_request"}
        with self._lock:
            final = self._final.pop(job_id, None)
            if final is not None:
                return dict(final)
            lease = self._by_job(job_id)
            if lease is None and self._held(str(profile_id or "")) == HELD:
                self._waiters.pop(job_id, None)
                return {"granted": False, "reason": "held", "final": True}
            if lease is None:
                now = self._clock()
                w = self._waiters.get(job_id)
                if w is None:
                    self._waiters[job_id] = {"holder": holder, "profile_id": str(profile_id or job_id),
                                             "account": str(account or ""), "since": now, "last_poll": now}
                else:
                    w["last_poll"] = now
                held = self._evaluate()
                lease = self._by_job(job_id)
                if lease is None:
                    ans = {"granted": False, **held.get(job_id, {"reason": "order"})}
                    ans.setdefault("position", len(self._waiters))
                    return ans
            else:
                lease["last_hb"] = self._clock()
            return {"granted": True, "lease_id": lease["lease_id"], "heartbeat_s": HEARTBEAT_S,
                    "reused_warm": bool(lease["reused_warm"])}

    def heartbeat(self, lease_id: str) -> dict[str, Any]:
        """Место ещё нужно. Ответ `close` — координатор просит закрыть тёплое окно (cold/pressure)."""
        with self._lock:
            self._expire()
            self._cool()
            lease = self._leases.get(str(lease_id or ""))
            if lease is None:
                self._prune_gone()
                gone = self._gone.get(str(lease_id or ""))
                if gone is not None:
                    return {"ok": False, "gone": gone[0]}
                return {"ok": False, "unknown": True}
            lease["last_hb"] = self._clock()
            ans: dict[str, Any] = {"ok": True}
            if lease.get("close"):
                ans["close"] = lease["close"]
            return ans

    def release(self, lease_id: str = "", job_id: str = "") -> dict[str, Any]:
        """Место свободно (повтор безопасен). Ждущий запрос с этим `job_id` тоже снимается."""
        with self._lock:
            gone = self._leases.pop(str(lease_id or ""), None)
            if gone is None and job_id:
                lease = self._by_job(str(job_id))
                gone = self._leases.pop(lease["lease_id"]) if lease else None
            dropped = self._waiters.pop(str(job_id), None) if job_id else None
            if job_id:
                self._final.pop(str(job_id), None)
            self._evaluate()
            return {"released": gone is not None, "dropped_waiter": dropped is not None}

    def warm(self, lease_id: str, *, kind: str = KEPT_CONVENIENCE, held: bool = False) -> dict[str, Any]:
        """Задание кончилось, окно оставлено открытым: место отдано (кроме окна на проверку), память — нет."""
        with self._lock:
            lease = self._leases.get(str(lease_id or ""))
            if lease is None:
                return {"ok": False, "unknown": True}
            now = self._clock()
            lease.update(state=WARM, kind=kind if kind in (KEPT_CONVENIENCE, KEPT_REVIEW, KEPT_PROBLEM)
                         else KEPT_CONVENIENCE, held=bool(held), last_used=now, last_hb=now)
            self._evaluate()
            return {"ok": True}

    def touch(self, lease_id: str) -> dict[str, Any]:
        """Окно только что использовали: остывание с нуля."""
        with self._lock:
            lease = self._leases.get(str(lease_id or ""))
            if lease is None:
                return {"ok": False, "unknown": True}
            lease["last_used"] = lease["last_hb"] = self._clock()
            lease.pop("evict_failed", None)   # окно снова в работе: в следующий раз его можно закрыть
            return {"ok": True}

    def reattach(self, *, lease_id: str, holder: str, job_id: str, profile_id: str, account: str = "",
                 state: str = RUNNING, kind: str = "", held: bool = False) -> dict[str, Any]:
        """После перезапуска координатора ребёнок возвращает своё место (идущее или тёплое)."""
        lease_id, holder, job_id = str(lease_id or ""), str(holder or ""), str(job_id or "")
        if not lease_id or not holder or not job_id:
            return {"ok": False, "reason": "bad_request"}
        with self._lock:
            now = self._clock()
            self._prune_gone()
            if lease_id in self._gone:
                # ACL-3173 B3: dropped because the profile went to a buyer; never brought back.
                return {"ok": False, "gone": self._gone[lease_id][0]}
            if lease_id not in self._leases and self._held(str(profile_id or job_id)) == HELD:
                log.warning("Refused a reattach of a profile that is with a buyer (holder %s)", holder)
                return {"ok": False, "refused": "held", "close": REATTACH_REFUSED}
            if lease_id not in self._leases and now >= self._grace_until:
                # ACL-3199 N1: после льготного окна место могло уйти другому заданию. Возврат, который
                # не помещается, отклоняется — ребёнок закрывает окно (или останавливает задание).
                refused = self._reattach_refusal(str(profile_id or job_id), state, kind)
                if refused:
                    log.warning("Refused a late reattach (%s) for holder %s", refused, holder)
                    return {"ok": False, "refused": refused, "close": REATTACH_REFUSED}
            if lease_id not in self._leases:
                self._leases[lease_id] = {
                    "lease_id": lease_id, "holder": holder, "job_id": job_id, "profile_id": str(profile_id or job_id),
                    "account": str(account or ""), "state": WARM if state == WARM else RUNNING,
                    "kind": kind if state == WARM else "", "held": bool(held), "started": now - 3600.0,
                    "granted_at": now - 3600.0, "last_hb": now, "last_used": now, "close": None,
                    "reused_warm": False}
            self._waiters.pop(job_id, None)
            return {"ok": True}

    def _reattach_refusal(self, profile_id: str, state: str, kind: str) -> str:
        """Причина отказа позднему возврату места или пусто. Под замком."""
        self._expire()
        if _norm(profile_id) in self._busy_profiles() or self._warm_on(profile_id) is not None:
            return "profile_busy"
        holds = state != WARM or kind == KEPT_REVIEW
        if holds and self._slots_used() >= self.ceiling:
            return "ceiling"
        return ""

    def drop_profile(self, profile_id: str, reason: str = "taken") -> dict[str, Any]:
        """ACL-3173: the profile went to a buyer's own PC (already stopped): forget its warm windows now.

        They leave the lease table at once (so no count, the Multilogin limit or a warm reuse sees them)
        and are remembered as "gone" so the owning child forgets them instead of reattaching.
        """
        with self._lock:
            now = self._clock()
            self._prune_gone()
            dropped = [lid for lid, lease in self._leases.items()
                       if lease["state"] == WARM and _norm(lease["profile_id"]) == _norm(profile_id)]
            for lid in dropped:
                self._leases.pop(lid)
                self._gone[lid] = (str(reason or "taken"), now)
            self._evaluate()
            return {"dropped": len(dropped)}

    def profile_status(self, profile_id: str) -> dict[str, int]:
        """ACL-3173: what this machine does with one profile right now (any child)."""
        with self._lock:
            self._expire()
            mine = [lease for lease in self._leases.values() if _norm(lease["profile_id"]) == _norm(profile_id)]
            return {"running": sum(1 for lease in mine if lease["state"] == RUNNING),
                    "warm": sum(1 for lease in mine if lease["state"] == WARM),
                    "waiting": sum(1 for w in self._waiters.values()
                                   if _norm(w["profile_id"]) == _norm(profile_id))}

    def free_slots(self) -> int:
        """ACL-3184: free profile slots of this machine right now (a review window counts as used)."""
        with self._lock:
            self._expire()
            return max(0, self.ceiling - self._slots_used())

    def holder_busy(self, holder: str) -> dict[str, Any]:
        """ACL-3184: is this employee doing something on this machine (an admin move must wait)?

        Running lease, a waiting request, a kept REVIEW/PROBLEM (or held) window, or (ACL-3173) an
        account this employee has taken to their own PC from this machine.
        """
        with self._lock:
            self._expire()
            mine = [lease for lease in self._leases.values() if lease["holder"] == holder]
            running = sum(1 for lease in mine if lease["state"] == RUNNING)
            kept = sum(1 for lease in mine if lease["state"] == WARM
                       and (lease["kind"] in (KEPT_REVIEW, KEPT_PROBLEM) or lease.get("held")))
            waiting = sum(1 for w in self._waiters.values() if w.get("holder") == holder)
        try:
            holds = int(self._holds_of(holder))
        except Exception:
            log.exception("Could not count the buyer holds of an employee; treating them as busy")
            holds = 1
        return {"busy": bool(running or kept or waiting or holds), "running": running, "waiting": waiting,
                "kept": kept, "holds": holds}

    def tick(self) -> None:
        """Раз в несколько секунд: просрочки, остывание, выдача ждущим."""
        with self._lock:
            self._evaluate()

    def snapshot(self) -> dict[str, Any]:
        """Для страницы админа (PR2): кто держит, кто ждёт, тёплые окна и последнее решение."""
        with self._lock:
            now = self._clock()
            leases = [{k: v for k, v in lease.items() if k in ("lease_id", "holder", "job_id", "state", "kind",
                                                                 "held", "close")}
                      for lease in self._leases.values()]
            return {
                "ceiling": self.ceiling,
                "per_holder_max": self.per_holder_max,
                "multilogin_limit": self.multilogin_limit,
                "running": sum(1 for lease in self._leases.values() if lease["state"] == RUNNING),
                "leases": leases,
                "warm": [{"lease_id": lease["lease_id"], "holder": lease["holder"], "kind": lease["kind"],
                          "held": lease["held"], "idle_min": round((now - lease["last_used"]) / 60.0, 1)}
                         for lease in self._leases.values() if lease["state"] == WARM],
                "waiting": [{"job_id": jid, "holder": self._waiters[jid]["holder"]} for jid in self._order()],
                "decision": dict(self._last_decision),
            }
