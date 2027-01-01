"""Everything the dashboard shows is in English (ACL-1462).

01.10 владелец увидел русский текст в окне перед Publish. Правило проекта —
всё, что видит человек, по-английски; комментарии в коде остаются русскими.
Сторож ищет кириллицу в шаблонах и в static/*.js (ACL-3278) вне комментариев.
Разрешены только проверки, которые узнают старые сохранённые ошибки со словом «профил».
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

TEMPLATES = Path(__file__).resolve().parents[1] / "src" / "web" / "templates"
STATIC = TEMPLATES.parent / "static"
CYR = re.compile(r"[А-Яа-яЁё]")
#: Не текст для человека, а распознавание старых русских ошибок в хранилище.
ALLOWED = (re.compile(r"/профил\|profile/i\.test"), re.compile(r"'профил' in sr\.error"))


def _blank(m: re.Match) -> str:
    return "\n" * m.group(0).count("\n")


def _visible_lines(text: str):
    text = re.sub(r"\{#.*?#\}", _blank, text, flags=re.S)
    text = re.sub(r"<!--.*?-->", _blank, text, flags=re.S)
    text = re.sub(r"/\*.*?\*/", _blank, text, flags=re.S)
    for no, line in enumerate(text.splitlines(), 1):
        yield no, re.sub(r"(^|\s)//.*$", "", line)


def test_no_russian_text_reaches_the_screen():
    found = []
    for tpl in sorted(TEMPLATES.glob("*.html")):
        for no, line in _visible_lines(tpl.read_text(encoding="utf-8")):
            if CYR.search(line) and not any(a.search(line) for a in ALLOWED):
                found.append(f"{tpl.name}:{no}: {line.strip()[:100]}")
    assert not found, "русский текст на экране:\n" + "\n".join(found)


#: Комментарий, строка или regex-литерал JS. Строки и regex разбираются, чтобы `//`, `/*` и кавычки
#: внутри них не сошли за комментарий или начало строки; убираются только комментарии.
JS_TOKEN = re.compile(
    r"""(?P<comment>//[^\n]*|/\*.*?\*/)"""
    r"""|'(?:\\.|[^'\\\n])*'|"(?:\\.|[^"\\\n])*"|`(?:\\.|[^`\\])*`"""
    r"""|(?<=[(,=:\[!&|?{};])[ \t]*/(?![/*])(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\n])+/""",
    re.S)


def _russian_in_js(text: str) -> list[tuple[int, str]]:
    code = JS_TOKEN.sub(lambda m: _blank(m) if m["comment"] else m[0], text)
    return [(no, line.strip()) for no, line in enumerate(code.splitlines(), 1) if CYR.search(line)]


def test_no_russian_text_is_set_from_javascript():
    found = [f"{js.name}:{no}: {line[:100]}" for js in sorted(STATIC.glob("*.js"))
             for no, line in _russian_in_js(js.read_text(encoding="utf-8"))]
    assert not found, "русский текст на экране:\n" + "\n".join(found)


@pytest.mark.parametrize("code", [
    "b.textContent = 'Снять';",
    'b.innerText = "Снять";',
    "b.title = `Снять ${name}`;",
    "b.setAttribute('aria-label', 'Снять');",
    "input.placeholder = 'Поиск';",
    "row.appendChild(el('button', 'Снять'));",
    "a.href = 'https://example.invalid/x'; a.title = 'Снять';",
    "s = x.replace(/'\\/\\/*/g, ''); b.textContent = 'Снять';",
])
def test_the_js_guard_catches_a_russian_string(code):
    assert _russian_in_js(code), code


@pytest.mark.parametrize("code", [
    "// Снять кнопку\nb.textContent = 'Remove';",
    "b.textContent = 'Remove'; // Снять",
    "/* Снять\n   кнопку */\nb.title = 'Remove';",
    "/** Снять */ function f(u) { return u.replace(/\\/*$/, ''); }  // Снять",
])
def test_the_js_guard_ignores_russian_comments(code):
    assert not _russian_in_js(code), code


def test_the_publish_popup_speaks_english():
    page = (TEMPLATES / "report.html").read_text(encoding="utf-8")
    assert "Do not lock the screen while the build runs" in page
    assert "confirmLabel: (warn || lostTargeting.length || nameDiffers.length) ? 'Build anyway'" in page
