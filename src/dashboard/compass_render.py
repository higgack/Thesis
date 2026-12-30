"""🧭 논문나침반 dashboard page (owner 2026-12-31).

The contest app 「근거나침반」 lives on Cloud Run with its own code. This page
only FRAMES that one site, so ours is always the same version as the contest's
(owner: "똑같이 업데이트되게"). Don't copy the app in here: two copies drift.
A `#<run id>` or `#ask=<question>` on this page is handed to the frame.
"""
from __future__ import annotations

import html as _html
import os
from pathlib import Path

from .. import config
from . import widgets as _widgets
from .alpha_render import _THEME_JS

_SIG = ""

_CSS = _widgets.DESIGN_TOKENS_CSS + """
*{box-sizing:border-box}
html,body{height:100%}
body{margin:0;display:flex;flex-direction:column;font:15px/1.55 'Inter',-apple-system,
BlinkMacSystemFont,"Segoe UI","Apple SD Gothic Neo","Noto Sans KR",sans-serif;
background:var(--bg);color:var(--text);word-break:keep-all}
header{padding:14px 16px 10px}
header h1{margin:0 0 4px;font-size:22px;color:var(--heading)}
header .sub,.note{color:var(--muted);font-size:13px}
.note{margin:4px 0 0}
a{color:var(--accent);text-decoration:none} a.nav{margin-right:10px}
iframe{flex:1 1 auto;width:100%;min-height:70vh;border:0;
border-top:1px solid var(--border)}
"""

_JS = """(function(){var f=document.getElementById('app'),o=document.getElementById('out');
function go(){var t=document.documentElement.getAttribute('data-theme')==='dark'?'dark':'light';
f.src=f.dataset.src+'/?theme='+t+location.hash;o.href=f.dataset.src+'/'+location.hash;}
addEventListener('hashchange',go);go();})();"""


def _page(token: str, url: str) -> str:
    t, u = _html.escape(token, quote=True), _html.escape(url, quote=True)
    nav = " ".join(
        f"<a class='nav' href='/{t}/{p}'>{label}</a>" for p, label in (
            ("", "🧠 Archive"), ("kg/", "🕸 KG"), ("wiki/", "📚 Wiki"),
            ("notes/", "📒 Note"), ("links/", "🔖 Links"), ("alpha/", "🧪 Alpha"),
            ("universe/", "🌌 Universe"), ("tenbagger/", "🔟 텐배거"),
            ("commands/", "📋 Commands")))
    return (
        "<!DOCTYPE html><html lang='ko'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<title>🧭 논문나침반</title><style>{_CSS}</style>"
        f"<script>{_THEME_JS}</script></head><body>"
        f"<header><h1>🧭 논문나침반</h1><div class='sub'>{nav}</div>"
        "<p class='note'>공모전 앱 「근거나침반」과 같은 화면이다. 결과는 24시간 뒤 지워지니 "
        "남길 것은 워드나 엑셀로 받아 둘 것. "
        f"<a id='out' href='{u}/' target='_blank' rel='noopener'>새 창으로 열기</a></p></header>"
        f"<iframe id='app' title='논문나침반' data-src='{u}'></iframe>"
        f"<script>{_JS}</script>"
        f"<script src='/{t}/console.js' defer></script></body></html>")


def render_compass(token: str) -> bool:
    """Write <token>/compass/index.html once per process (the page is fixed)."""
    global _SIG
    if not token:
        return False
    sig = f"{token}:{config.COMPASS_URL}"
    out_dir = Path(config.DATA_DIR) / "dashboard" / token / "compass"
    idx = out_dir / "index.html"
    if sig == _SIG and idx.exists():
        return False
    out_dir.mkdir(parents=True, exist_ok=True)
    tmp = out_dir / f"index.html.{os.getpid()}.tmp"
    tmp.write_text(_page(token, config.COMPASS_URL), encoding="utf-8")
    os.replace(tmp, idx)
    _SIG = sig
    return True
