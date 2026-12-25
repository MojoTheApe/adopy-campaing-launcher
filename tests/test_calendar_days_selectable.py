"""День без строк в книге бледнее обычного, но выбирается как любой другой.

9 сентября приглушённый день прочли как запрет, и приглушение заменили точкой.
24.12.2026 владелец решил иначе: точек нет, дни без данных бледнее (ACL-3528).
Язык запрета — зачёркивание — остаётся только за `:disabled`, а курсор, наведение
и клик у бледного дня обычные. Почему нельзя гасить по книге: она говорит, что знает
дешборд, а Read ходит в Ads Manager, где вчера и сегодня есть всегда.
"""
from __future__ import annotations

import re
from pathlib import Path

TPL = Path(__file__).resolve().parent.parent / "src" / "web" / "templates" / "report.html"


def _css(selector: str) -> str:
    """Тело правила для селектора — или пустая строка."""
    t = TPL.read_text(encoding="utf-8")
    m = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", t)
    return m.group(1) if m else ""


def test_a_day_without_workbook_rows_is_faded_without_a_dot():
    body = _css(".amap-cal-grid button.thin")
    assert "color:" in body, "день без данных не отличить от дня с данными"
    assert "opacity" not in body and "cursor" not in body and "pointer-events" not in body
    assert not _css(".amap-cal-grid button.thin::after"), "точка под днём вернулась"
    assert "No statistics for this day" in TPL.read_text(encoding="utf-8")


def test_a_faded_day_answers_to_hover_like_any_other():
    assert _css(".amap-cal-grid button:not(:disabled):hover")


def test_a_preset_without_workbook_rows_is_not_dimmed():
    body = _css(".amap-cal-presets button.thin")
    assert "color:" not in body, "пресет снова красится как выключенный"


def test_a_preset_without_data_is_still_marked():
    assert "dashed" in _css(".amap-cal-presets button.thin i"), "у пресета пропал пунктир"


def test_the_selected_day_keeps_its_own_colour():
    """Правило `.sel` стоит ниже `.thin`: выбранный день без данных читается на акцентном фоне."""
    t = TPL.read_text(encoding="utf-8")
    assert t.index(".amap-cal-grid button.thin {") < t.index(".amap-cal-grid button.sel")


def test_only_disabled_looks_disabled():
    """Единственный язык запрета — зачёркнутый серый. Он остаётся за `:disabled`."""
    for selector in (".amap-cal-grid button:disabled", ".amap-cal-presets button:disabled"):
        assert "line-through" in _css(selector), f"{selector} перестал выглядеть запретом"
    for selector in (".amap-cal-grid button.thin", ".amap-cal-presets button.thin"):
        assert "line-through" not in _css(selector), f"{selector} заговорил языком запрета"


def test_no_preset_or_day_is_rendered_disabled():
    """Тот же вопрос, но про разметку: гасить по книге нельзя вовсе.

    Подрезку по книге уже убирали однажды; проверка держит её убранной.
    """
    t = TPL.read_text(encoding="utf-8")
    block = t[t.index("function amapPresets"): t.index("function amapCalendar")]
    assert "disabled" not in block, "пресеты снова гасятся"
    grid = t[t.index("function monthHtml"): t.index("function draw()")]
    assert "disabled" not in grid, "дни снова гасятся"
