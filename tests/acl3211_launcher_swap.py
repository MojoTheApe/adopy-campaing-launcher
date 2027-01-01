"""ACL-3211: запускатель последнего выпуска обновляется до этой ветки, пока работает.

Обновление (`git merge --ff-only`) заменяет start_dashboard.bat/.sh, который сейчас
выполняется. cmd.exe перечитывает .bat по имени и продолжает со старого байтового
смещения уже в новом файле, поэтому всё до точек продолжения должно стоять на тех
же байтах, что и в выпуске. Здесь общие помощники: тег выпуска, точки продолжения
и настоящий git-клон, в котором «выпуск» обновляется до «новой версии».
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TAG_PATTERN = "acl-release-*"
# Вызов помощника появился в start_dashboard.sh с ACL-3211; выпуски до него — база сравнения.
HELPER = "scripts/acl_launcher_git_fetch.sh"
RUNNER = "scripts/acl_git_fetch.py"  # the fetch time limit (ACL-3222)
# Конец работы запуска в симуляции: порт «занят» — дашборд не стартует, скрипт выходит.
PORT_BUSY = "ERROR: port 9090 is used by another application."
UPDATED = "updated and smoke-verified; awaiting dashboard health confirmation."
_IDENTITY = ("-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false",
             "-c", "core.autocrlf=false")


def _git(*args: str, cwd: Path = ROOT, env: dict[str, str] | None = None) -> str:
    result = subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, check=True)
    return result.stdout.decode("utf-8", errors="replace").strip()


def _release_tags() -> list[str]:
    """Теги выпусков в истории этой ветки, от нового к старому."""
    return _git("tag", "--merged", "HEAD", "-l", TAG_PATTERN, "--sort=-creatordate").splitlines()


def _no_release(message: str) -> None:
    """В CI отсутствие выпуска — ошибка, а не пропуск: иначе проверка прошла бы, ничего не проверив."""
    if os.environ.get("CI"):
        pytest.fail(message)
    pytest.skip(message)


# A launcher with its mark cannot be shifted by its own update (ACL-3262): the .bat
# runs from a copy, the .sh is one brace group.
SAFE_MARKS = {"start_dashboard.bat": b"\n:from_copy", "start_dashboard.sh": b"\n{\n"}


def is_safe(name: str, data: bytes) -> bool:
    return SAFE_MARKS[name] in data


def pre_safe_release_tag(name: str) -> str:
    """The newest release whose launcher still reads itself at byte offsets."""
    for tag in _release_tags():
        if not is_safe(name, released(name, tag)):
            return tag
    _no_release(f"no {TAG_PATTERN} tag with a pre-ACL-3262 {name} is reachable from HEAD")


def release_tag() -> str:
    """Последний тег выпуска, входящий в историю этой ветки.

    Тег печатается, чтобы в выводе было видно, с чем сравнивали.
    """
    tags = _release_tags()
    if not tags:
        _no_release(f"no {TAG_PATTERN} tag is reachable from HEAD: fetch tags (fetch-depth: 0) to compare launchers")
    print(f"ACL-3211 launcher contract: comparing with release tag {tags[0]}")
    return tags[0]


def pick_pre_helper(tags: list[str], launcher_of) -> str | None:
    """Первый (самый новый) тег, чей start_dashboard.sh ещё не вызывает помощника.

    Выпуски после ACL-3211 все его вызывают, поэтому выбор не зависит от того, сколько
    их вышло: новый тег с помощником лишь пропускается.
    """
    for tag in tags:
        if HELPER.encode() not in launcher_of(tag):
            return tag
    return None


def pre_helper_release_tag() -> str:
    """Последний выпуск без помощника (до ACL-3211): с ним и сравнивают обновление «на ходу».

    Машины на таком выпуске обновляются старым запускателем, который помощника не знает;
    последний выпуск после ACL-3211 уже совпадает с веткой, и сравнение с ним ничего не
    доказывает.
    """
    tag = pick_pre_helper(_release_tags(), lambda t: released("start_dashboard.sh", t))
    if tag is None:
        _no_release(f"no {TAG_PATTERN} tag without {HELPER} is reachable from HEAD: fetch tags "
                    "(fetch-depth: 0) to compare with a pre-ACL-3211 launcher")
    print(f"ACL-3211 launcher contract: comparing with pre-helper release tag {tag}")
    return tag


def released(name: str, tag: str) -> bytes:
    """Файл выпуска в том виде, в каком он лежит на машине (.bat — с CRLF)."""
    data = subprocess.run(["git", "show", f"{tag}:{name}"], cwd=ROOT, capture_output=True,
                          check=True).stdout
    return crlf(data) if name.endswith(".bat") else data


def released_launcher(name: str, tag: str) -> dict[str, bytes]:
    """Запускатель выпуска вместе с помощником, если он в этом выпуске уже есть.

    Так «установленный» коммит симуляции совпадает с машиной на этом выпуске: запускатель
    после ACL-3211 вызывает помощника ещё до обновления.
    """
    files = {name: released(name, tag)}
    for extra in (HELPER, RUNNER):
        if subprocess.run(["git", "cat-file", "-e", f"{tag}:{extra}"], cwd=ROOT,
                          capture_output=True).returncode == 0:
            files[extra] = released(extra, tag)
    return files


def current(name: str) -> bytes:
    data = (ROOT / name).read_bytes()
    return crlf(data) if name.endswith(".bat") else data


def crlf(data: bytes) -> bytes:
    return data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")


def _line_end(data: bytes, start: int) -> int:
    return data.index(b"\n", start) + 1


def continuation_points(name: str, data: bytes) -> dict[str, int]:
    """Байтовые смещения, с которых интерпретатор читает дальше после замены файла.

    .bat: строка после `git merge --ff-only` (cmd читает построчно) и строка после
    блока `if defined UPDATE_NOW ( … )`, из которого вызван :update — туда cmd
    возвращается после `exit /b`.
    .sh: строка после `fi`, закрывающего блок `if [ -n "$UPDATE_NOW" ]` — bash
    разбирает блок целиком и потом читает дальше.
    """
    if name.endswith(".bat"):
        merge = data.index(b"git merge --ff-only")
        block = data.index(b"\nif defined UPDATE_NOW (") + 1
        close = data.index(b"\n)", block) + 1
        return {"after the ff-merge line": _line_end(data, merge),
                "after the block that calls :update": _line_end(data, close)}
    block = data.index(b'\nif [ -n "$UPDATE_NOW" ]') + 1
    close = data.index(b"\nfi\n", block) + 1
    return {"after the update block": _line_end(data, close)}


def make_update(tmp_path: Path, env: dict[str, str], old: dict[str, bytes],
                new: dict[str, bytes]) -> tuple[Path, str, str]:
    """Клон с файлами `old`; origin/main уже ушёл вперёд с файлами `new`.

    Всё — настоящий git с локальным origin: fetch и `merge --ff-only` в запускателе
    работают как на машине покупателя (git пересоздаёт заменяемый файл, а не пишет
    поверх). Возвращает папку клона и SHA «до» и «после».
    """
    origin = tmp_path / "origin.git"
    seed = tmp_path / "seed"
    checkout = tmp_path / "acl"
    _git("init", "-q", "--bare", "-b", "main", str(origin), cwd=tmp_path, env=env)
    _git("init", "-q", "-b", "main", str(seed), cwd=tmp_path, env=env)

    def commit(files: dict[str, bytes], message: str) -> str:
        for rel, data in files.items():
            path = seed / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        _git(*_IDENTITY, "add", "-A", cwd=seed, env=env)
        _git(*_IDENTITY, "commit", "-q", "-m", message, cwd=seed, env=env)
        _git("push", "-q", str(origin), "main", cwd=seed, env=env)
        return _git("rev-parse", "HEAD", cwd=seed, env=env)

    before = commit({"requirements.txt": b"", "release.txt": b"installed\n", **old}, "installed release")
    _git(*_IDENTITY, "clone", "-q", str(origin), str(checkout), cwd=tmp_path, env=env)
    _git("config", "core.autocrlf", "false", cwd=checkout, env=env)
    after = commit({"release.txt": b"candidate\n", **new}, "candidate release")
    return checkout, before, after


def normalized(text: str, before: str, after: str) -> str:
    return text.replace(after, "<after>").replace(before, "<before>")
