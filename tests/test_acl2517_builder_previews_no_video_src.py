"""ACL-2517: у скрытых и видимых превью билдера нет <video src> до клика Play.

Поэтому «ленивое видео» из snapshot d1941c1d9 не нужно: на текущем main превью
видео несёт только кнопку-заглушку, байты видео не грузятся.
"""
import re
from pathlib import Path

TPL = Path(__file__).resolve().parents[1] / "src" / "web" / "templates" / "report.html"


def _render_previews_body() -> str:
    src = TPL.read_text(encoding="utf-8")
    start = src.index("function cbRenderPreviews(slot)")
    end = src.index("\n  function ", start + 10)
    return src[start:end]


def test_builder_preview_video_is_placeholder_only():
    body = _render_previews_body()
    assert "aclVideoPlaceholder(url, 'cbp-media')" in body
    assert not re.search(r"<video[^>]*\bsrc=", body)


def test_placeholder_creates_video_only_on_click():
    src = TPL.read_text(encoding="utf-8")
    ph = src[src.index("window.aclVideoPlaceholder = function"):]
    ph = ph[:ph.index("document.addEventListener('click'")]
    assert "<video" not in ph and "data-acl-vsrc" in ph
