"""🧭 논문나침반 dashboard page (owner 2026-12-31).

The contest app 「근거나침반」 lives on Cloud Run with its own code. This page
only FRAMES a site: the owner's private copy of it (COMPASS_URL in `.env`,
secret `/k/<key>` path, Claude plan first), else the public contest site.
Don't copy the app in here: two copies drift.
The contest site keeps its own look; in this frame it wears ours. The page reads
the live design tokens and hands their colours over in the address (`skin=`,
read by the app's theme.js), so a token change here carries over by itself.
The frame is the only thing that scrolls: the outer page never does, and the frame
takes the keyboard focus so Space/PageDown/End work without a click (2026-12-31,
owner: "끝까지 안 내려가"). Keep the header short; every pixel is taken from the app.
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
html,body{height:100%;overflow:hidden}
body{height:100dvh;margin:0;display:flex;flex-direction:column;font:15px/1.55 'Inter',-apple-system,
BlinkMacSystemFont,"Segoe UI","Apple SD Gothic Neo","Noto Sans KR",sans-serif;
background:var(--bg);color:var(--text);word-break:keep-all}
header{flex:none;width:100%;max-width:1180px;margin:0 auto;padding:12px 16px 0;
display:flex;flex-wrap:wrap;align-items:baseline;gap:2px 18px}
header h1{margin:0;font-size:20px;color:var(--heading)}
header .sub,.note{color:var(--muted);font-size:13px}
.note{margin:0;flex-basis:100%}
a{color:var(--accent);text-decoration:none} a.nav{margin-right:10px}
iframe{flex:1 1 0;width:100%;min-height:0;border:0;background:var(--bg)}
@media(max-width:760px),(max-height:560px){.note span{display:none}
header .sub{white-space:nowrap;overflow-x:auto;max-width:100%}}
"""

_JS = """(function(){var f=document.getElementById('app'),o=document.getElementById('out'),
root=document.documentElement;
function go(){var dark=root.dataset.theme==='dark',c=getComputedStyle(root),skin=[
['bg','--bg'],['card','--panel'],['ink','--text'],['head','--heading'],['soft','--muted'],
['line','--border'],['main','--accent'],['main-soft','--panel-alt'],['btn','--primary'],
['btn-ink',dark?'--heading':'--panel']].map(function(p){
return p[0]+'-'+c.getPropertyValue(p[1]).trim().slice(1);}).join('_');
f.onload=function(){if(document.activeElement===document.body)f.focus();};
f.src=f.dataset.src+'/?theme='+(dark?'dark':'light')+'&skin='+skin+location.hash;
o.href=f.dataset.src+'/'+location.hash;}
addEventListener('hashchange',go);go();})();"""


def _page(token: str, url: str) -> str:
    who = ("공모전 앱 「근거나침반」을 나만 쓰게 따로 띄운 것이다. Claude 구독이 먼저 "
           "답하고, 안 되면 Gemini가 답한다. " if "/k/" in url
           else "공모전 앱 「근거나침반」과 같은 화면이다. ")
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
        f"<p class='note'><span>{who}조사한 것은 "
        "「지식창고」에 계속 남는다. </span>"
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
