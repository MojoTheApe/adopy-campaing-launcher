"""ACL-3062: одна строка карты на аккаунт под правилом имён.

Книга зовёт аккаунт `FacebookMKTOBFL021`, Multilogin и дешборд — `KLD_BFL_021` (config/account_name_rules.json).
Карта хранит строку на точное имя, поэтому аккаунт, добавленный списком под книжным именем рядом с уже
подключённым `KLD_…`, жил двумя строками с одним кабинетом: две строки на Home и Accounts, обе с Open.

Здесь такие пары («близнецы») сводятся в одну строку. Только данные этой машины: Multilogin не открывается,
Meta не читается. Близнецы — только имена, равные по явному правилу; имена вне правил не сводятся никогда.

Что сохраняется у оставшейся строки: её поля, а пустые — из второй строки (профиль, кабинет, страница…),
связи со странами и активами, лендинги, заметка. Черновики билдера не переписываются: остаётся та строка,
на чьё имя они ссылаются. Пару не трогаем, если свести её нельзя без потери: разные кабинеты, разные профили
у строк без общего кабинета, черновики или лендинги у обоих имён, разные заметки.
"""
from __future__ import annotations

import csv
import logging
import re
from pathlib import Path
from typing import Any, Iterable, Mapping

from config import paths as _paths

_LOG = logging.getLogger(__name__)
#: Поля, которые не могут различаться у двух строк одного аккаунта (иначе это не дубль, а вопрос человеку).
_MUST_AGREE = ("ad_account_id",)


def _name(row: Mapping[str, Any]) -> str:
    return str(row.get("account_name") or "").strip()


def _val(row: Mapping[str, Any], field: str) -> str:
    return str(row.get(field) or "").strip()


def _rule_key(name: str):
    from src.analysis_agent.account_names import rule_split

    return rule_split(name)


def twins(rows: Iterable[Mapping[str, Any]]) -> list[list[str]]:
    """Группы имён карты (2+), равных по явному правилу имён; в порядке строк файла. Вне правил — ничего."""
    groups: dict[tuple, list[str]] = {}
    for r in rows:
        name = _name(r)
        hit = _rule_key(name) if name else None
        if hit is None:
            continue
        names = groups.setdefault(hit, [])
        if all(n.casefold() != name.casefold() for n in names):
            names.append(name)
    return [g for g in groups.values() if len(g) > 1]


def _drafts_text() -> str:
    """Все черновики билдера этой машины (у каждого байера свой файл) одной строкой, в нижнем регистре."""
    parts: list[str] = []
    for p in sorted(Path(_paths.get_local_config_dir()).glob("builder_drafts*.json")):
        if ".older." in p.name or ".corrupt" in p.name:
            continue
        # непрочитанный черновик — исключение наружу: не зная, на кого он ссылается, ничего не сводим
        parts.append(p.read_text(encoding="utf-8"))
    return "\n".join(parts).casefold()


def _in_drafts(name: str, text: str) -> bool:
    return bool(re.search(r"(?<![0-9a-z_])" + re.escape(name.casefold()) + r"(?![0-9a-z_])", text))


class _Side:
    """Данные строки вне карты: лендинги, заметка, ссылки из черновиков, спрятанность."""

    def __init__(self) -> None:
        from src.web import account_landings, account_notes, hidden_accounts

        self.drafts = _drafts_text()
        self.landings = account_landings
        self.notes = account_notes.load()
        self.hidden = hidden_accounts.load()
        self._hidden_mod = hidden_accounts

    def drafted(self, name: str) -> bool:
        return _in_drafts(name, self.drafts)

    def is_hidden(self, name: str) -> bool:
        return self._hidden_mod.is_hidden(name, self.hidden)


def _pick_keeper(names: list[str], side: _Side) -> "str | None":
    """Чьё имя остаётся: на кого ссылаются черновики, иначе видимая строка, иначе первая в файле.
    None — черновики есть у двух имён: свести без правки черновиков нельзя."""
    drafted = [n for n in names if side.drafted(n)]
    if len(drafted) > 1:
        return None
    if drafted:
        return drafted[0]
    shown = [n for n in names if not side.is_hidden(n)]
    return (shown or names)[0]


def _conflict(keep: Mapping[str, Any], drop: Mapping[str, Any], side: _Side) -> str:
    """Почему пару нельзя свести без потери ("" — можно)."""
    for field in _MUST_AGREE:
        a, b = _val(keep, field), _val(drop, field)
        if a and b and a.casefold() != b.casefold():
            return f"different {field}"
    same_act = bool(_val(keep, "ad_account_id")) and _val(keep, "ad_account_id") == _val(drop, "ad_account_id")
    pa, pb = _val(keep, "profile_id"), _val(drop, "profile_id")
    if pa and pb and pa != pb and not same_act:
        # два разных профиля и нет общего кабинета: не доказано, что это один аккаунт
        return "different profiles"
    ka, kb = side.landings.get_landings(_name(keep)), side.landings.get_landings(_name(drop))
    if ka and kb:
        return "landings on both names"
    na, nb = side.notes.get(_name(keep), "").strip(), side.notes.get(_name(drop), "").strip()
    if na and nb and na != nb:
        return "different notes"
    return ""


def _move_side_data(keep: str, drop: str, side: _Side) -> None:
    """Связи, лендинги и заметка второй строки переходят к оставшейся (до того, как строка уйдёт из карты)."""
    from src.web import account_links, account_notes

    for r in account_links.load():
        if r.get("account_name", "").casefold() != drop.casefold() or r.get("kind") not in account_links.KINDS:
            continue
        account_links.link(keep, r["kind"], r["value"])      # сначала связь у оставшейся: страна не пустеет
        account_links.unlink(drop, r["kind"], r["value"])
    moved = side.landings.get_landings(drop)
    if moved and not side.landings.get_landings(keep):
        side.landings._commit(keep, moved)
        side.landings._commit(drop, [])
    note = side.notes.get(drop, "").strip()
    if note and not side.notes.get(keep, "").strip():
        account_notes.set_note(keep, side.notes[drop], if_empty=True)


def collapse(map_path: "str | Path", only: "str | None" = None) -> list[tuple[str, str]]:
    """Свести близнецов карты в одну строку. `only` — только группу этого имени (Add списком).

    Возвращает [(оставшееся имя, убранное имя)]. Ничего не открывает и не читает из сети."""
    path = Path(map_path)
    if not path.is_file():
        return []
    with open(path, encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        fieldnames = list(reader.fieldnames or [])
        rows = list(reader)
    groups = twins(rows)
    if only is not None:
        groups = [g for g in groups if any(n.casefold() == only.strip().casefold() for n in g)]
    if not groups:
        return []
    side = _Side()
    by_name = {_name(r).casefold(): r for r in rows}
    done: list[tuple[str, str]] = []
    dropped: set[str] = set()
    for names in groups:
        keep_name = _pick_keeper(names, side)
        if keep_name is None:
            _LOG.warning("ACL-3062: %s not joined: builder drafts use more than one of the names", ", ".join(names))
            continue
        keep = by_name[keep_name.casefold()]
        for drop_name in names:
            if drop_name == keep_name:
                continue
            drop = by_name[drop_name.casefold()]
            why = _conflict(keep, drop, side)
            if why:
                _LOG.warning("ACL-3062: %s and %s not joined: %s", keep_name, drop_name, why)
                continue
            lost = _val(drop, "profile_id")
            if lost and _val(keep, "profile_id") and lost != _val(keep, "profile_id"):
                # один кабинет, два профиля: остаётся профиль оставшейся строки, второй — в лог, чтобы его можно было найти
                _LOG.info("ACL-3062: %s keeps its profile; %s had profile %s", keep_name, drop_name, lost)
            for field in fieldnames:
                if not _val(keep, field) and _val(drop, field) and field != "account_name":
                    keep[field] = drop[field]
            _move_side_data(keep_name, drop_name, side)
            dropped.add(drop_name.casefold())
            done.append((keep_name, drop_name))
    if dropped:
        _paths.write_csv_atomic(path, fieldnames, [r for r in rows if _name(r).casefold() not in dropped])
    return done

