"""图标字体冷启动加载策略的静态回归契约。"""
from __future__ import annotations

import re
from urllib.parse import urljoin

from backend.app import config


def _source(relative: str) -> str:
    return (config.FRONTEND_DIR / relative).read_text(encoding="utf-8")


def test_preloaded_icon_font_matches_effective_font_face_source():
    html = _source("index.html")
    components = _source("css/components.css")

    preload_match = re.search(
        r'<link\s+rel="preload"\s+href="([^"]*tabler-icons\.woff2[^"]*)"',
        html,
    )
    face_match = re.search(
        r'@font-face\s*\{[^}]*font-family:"jdo-tabler-icons";[^}]*\}',
        components,
        re.DOTALL,
    )
    assert preload_match is not None
    assert face_match is not None

    source_match = re.search(
        r'url\("([^"]*tabler-icons\.woff2[^"]*)"\)',
        face_match.group(0),
    )
    assert source_match is not None

    preload_url = urljoin("http://test/index.html", preload_match.group(1))
    font_face_url = urljoin(
        "http://test/css/components.css",
        source_match.group(1),
    )
    assert preload_url == font_face_url


def test_icons_are_revealed_only_after_font_is_ready():
    components = _source("css/components.css")
    main = _source("js/main.js")

    assert '.jdo .ti{font-family:"jdo-tabler-icons" !important;}' in components
    assert 'html:not(.icon-font-ready) .jdo .ti::before{visibility:hidden;}' in components
    assert 'document.fonts.load(\'16px "jdo-tabler-icons"\')' in main
    assert (
        ".then(() => document.documentElement.classList.add('icon-font-ready'))"
        in main
    )
