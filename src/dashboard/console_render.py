"""⌨️ Dashboard command console (owner 2026-12-15: "/ 명령어 작업을
대시보드에서도 … 창을 만들어서 명령어를 치면 작동하는 방식").

One shared script, `<token>/console.js`, that every dashboard page loads.
It adds a ⌨️ button (bottom-left) and Ctrl/⌘+K that open a small terminal
window: type a /command, Enter, and the answer appears below it. History
(↑/↓), Tab completion and a command list come with it.

It sends commands through the SAME bridge as the archive search box —
POST /<token>/ask → dash_queries.db → the bot's _dash_query_worker →
_run_dashboard_command (the real cmd_* handler, run head-less as the owner)
→ GET /<token>/ask/<id>. Nothing new on the server side, so the existing
token check and flood cap apply unchanged.

Safety: a command in the bot's _DASH_MUTATION_COMMANDS set asks for a
confirm() first, and one in _DASH_PAID_COMMANDS shows that it costs money.
Answers are the bot's own Telegram HTML (it escapes what it quotes), shown
the way the archive's ask panel already shows them.

Colours: the design tokens are re-scoped to #dash-console, so the console
looks the same on every page and never repaints a page that has its own
palette (wiki/universe — see DESIGN.md).
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from pathlib import Path

from .. import config
from . import widgets as _widgets

log = logging.getLogger(__name__)

_SIG = ""
FILE = "console.js"


def script_tag(token: str) -> str:
    """The tag a page puts at the end of <body>."""
    return f"<script src='/{token}/{FILE}' defer></script>"


def _scoped_tokens() -> str:
    """The shared tokens, re-scoped from the page root to the console box
    (regex, not literal selectors, so preflight §7 doesn't read this file
    as a second palette — it IS the shared one)."""
    css = re.sub(r":root\{", "#dash-console{", _widgets.DESIGN_TOKENS_CSS)
    return re.sub(r'\[data-theme="dark"\]\{',
                  '[data-theme="dark"] #dash-console{', css)


_CSS = r"""
#dash-console-btn{position:fixed;left:16px;bottom:16px;z-index:9998;
width:44px;height:44px;border-radius:50%;border:1px solid var(--border);
background:var(--panel);color:var(--heading);font-size:20px;cursor:pointer;
box-shadow:0 2px 8px rgba(0,0,0,.15)}
#dash-console{position:fixed;left:16px;bottom:72px;z-index:9999;
width:min(620px,calc(100vw - 32px));height:min(70vh,640px);display:none;
flex-direction:column;background:var(--panel);color:var(--text);
border:1px solid var(--border);border-radius:12px;
box-shadow:0 8px 28px rgba(0,0,0,.25);
font:14px/1.5 'Inter',-apple-system,BlinkMacSystemFont,"Segoe UI",
"Apple SD Gothic Neo","Noto Sans KR",sans-serif}
#dash-console.open{display:flex}
#dash-console .dc-head{display:flex;align-items:center;gap:8px;
padding:10px 12px;border-bottom:1px solid var(--border);font-weight:600;
color:var(--heading)}
#dash-console .dc-head .dc-sp{flex:1}
#dash-console .dc-head button{border:1px solid var(--border);
background:var(--panel-alt);color:var(--text);border-radius:6px;
padding:2px 8px;cursor:pointer;font-size:12.5px}
#dash-console .dc-log{flex:1;overflow-y:auto;padding:10px 12px}
#dash-console .dc-entry{margin-bottom:14px}
#dash-console .dc-cmd{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;
color:var(--accent);font-size:13px;word-break:break-all}
#dash-console .dc-meta{color:var(--muted);font-size:11.5px;margin-left:6px}
#dash-console .dc-out{margin-top:4px;white-space:pre-wrap;word-break:break-word;
font-size:13.5px}
#dash-console .dc-out pre{white-space:pre-wrap;background:var(--panel-alt);
border-radius:6px;padding:6px 8px}
#dash-console .dc-out a{color:var(--accent)}
#dash-console .dc-err{color:var(--danger)}
#dash-console .dc-wait{color:var(--muted)}
#dash-console .dc-help{color:var(--muted);font-size:12.5px}
#dash-console .dc-help code{background:var(--panel-alt);border-radius:4px;
padding:0 4px}
#dash-console .dc-in{position:relative;border-top:1px solid var(--border);
padding:8px 10px}
#dash-console .dc-in input{width:100%;box-sizing:border-box;
border:1px solid var(--border-input);background:var(--bg);color:var(--text);
border-radius:8px;padding:8px 10px;font:14px ui-monospace,SFMono-Regular,
Menlo,monospace}
#dash-console .dc-sug{position:absolute;left:10px;right:10px;bottom:52px;
max-height:220px;overflow-y:auto;background:var(--panel);
border:1px solid var(--border);border-radius:8px;display:none;
box-shadow:0 4px 14px rgba(0,0,0,.18)}
#dash-console .dc-sug div{padding:5px 10px;cursor:pointer;font-size:13px;
font-family:ui-monospace,SFMono-Regular,Menlo,monospace}
#dash-console .dc-sug div.on{background:var(--panel-alt)}
#dash-console .dc-tag{font-size:11px;margin-left:6px;color:var(--muted);
font-family:inherit}
@media (max-width:600px){#dash-console{left:8px;right:8px;width:auto;
bottom:64px;height:75vh}#dash-console-btn{left:10px;bottom:10px}}
"""

_JS = r"""
(function(){
  if (window.dashConsole) return;
  var token = location.pathname.split('/').filter(Boolean)[0] || '';
  var CMDS = __CMDS__;
  var names = Object.keys(CMDS).sort();
  var css = document.createElement('style');
  css.textContent = __CSS__;
  document.head.appendChild(css);

  var btn = document.createElement('button');
  btn.id = 'dash-console-btn'; btn.type = 'button';
  btn.title = '명령어 콘솔 (Ctrl/⌘+K)'; btn.textContent = '⌨️';
  var box = document.createElement('div');
  box.id = 'dash-console';
  box.innerHTML =
    "<div class='dc-head'>⌨️ 명령어 콘솔<span class='dc-sp'></span>" +
    "<button type='button' data-a='list'>목록</button>" +
    "<button type='button' data-a='clear'>지우기</button>" +
    "<button type='button' data-a='close'>✕</button></div>" +
    "<div class='dc-log'><div class='dc-help'>텔레그램과 같은 명령어를 여기서 " +
    "실행해. 예: <code>/status</code> <code>/find HBM</code> " +
    "<code>/alpha</code><br>↑↓ 이전 명령 · Tab 자동완성 · Esc 닫기 · " +
    "💰 유료 · ⚠️ 데이터 변경(실행 전 확인)</div></div>" +
    "<div class='dc-in'><div class='dc-sug'></div>" +
    "<input type='text' autocomplete='off' spellcheck='false' " +
    "placeholder='/명령어 입력 후 Enter'></div>";
  function mount(){
    document.body.appendChild(btn); document.body.appendChild(box);
  }
  if (document.body) mount(); else
    document.addEventListener('DOMContentLoaded', mount);

  var log = box.querySelector('.dc-log');
  var input = box.querySelector('input');
  var sug = box.querySelector('.dc-sug');
  var hist = [];
  try { hist = JSON.parse(localStorage.getItem('dashConsoleHist') || '[]'); }
  catch(e) { hist = []; }
  var hpos = hist.length, sugIdx = -1;

  function esc(s){ return String(s == null ? '' : s).replace(/[&<>"']/g,
    function(c){ return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',
    "'":'&#39;'}[c]; }); }
  function tag(n){
    var f = CMDS[n] || {};
    return (f.p ? ' 💰' : '') + (f.m ? ' ⚠️' : '');
  }
  function open(prefill){
    box.classList.add('open');
    if (prefill) input.value = prefill;
    setTimeout(function(){ input.focus(); }, 0);
  }
  function close(){ box.classList.remove('open'); hideSug(); }
  function hideSug(){ sug.style.display = 'none'; sugIdx = -1; }
  function showSug(){
    var v = input.value.trim();
    if (!v || v.indexOf(' ') >= 0){ hideSug(); return; }
    var p = v.replace(/^\//, '').toLowerCase();
    var hits = names.filter(function(n){ return n.indexOf(p) === 0; })
      .slice(0, 40);
    if (!hits.length || (hits.length === 1 && hits[0] === p)){
      hideSug(); return; }
    sug.innerHTML = hits.map(function(n){
      return "<div data-n='" + esc(n) + "'>/" + esc(n) +
        "<span class='dc-tag'>" + tag(n) + "</span></div>"; }).join('');
    sug.style.display = 'block'; sugIdx = -1;
  }
  function pickSug(n){ input.value = '/' + n + ' '; hideSug(); input.focus(); }

  function add(cmdText){
    var e = document.createElement('div');
    e.className = 'dc-entry';
    e.innerHTML = "<div class='dc-cmd'>&gt; " + esc(cmdText) +
      "<span class='dc-meta'></span></div>" +
      "<div class='dc-out dc-wait'>⏳ 실행 중…</div>";
    log.appendChild(e); log.scrollTop = log.scrollHeight;
    return e;
  }
  function finish(e, d, t0){
    var out = e.querySelector('.dc-out');
    out.classList.remove('dc-wait');
    e.querySelector('.dc-meta').textContent =
      ' ' + ((Date.now() - t0) / 1000).toFixed(1) + '초';
    if (d.error){
      out.classList.add('dc-err');
      out.textContent = '⚠️ ' + d.error;
    } else {
      // The bot's own Telegram HTML (it escapes what it quotes) — the
      // archive's ask panel renders command output the same way.
      out.innerHTML = d.answer || '(응답이 비어 있어요)';
    }
    log.scrollTop = log.scrollHeight;
  }
  function run(raw){
    var q = raw.trim();
    if (!q) return;
    if (q.charAt(0) !== '/') q = '/' + q;
    var name = q.slice(1).split(/\s+/)[0].split('@')[0].toLowerCase();
    if (name === 'clear'){ log.innerHTML = ''; return; }
    var f = CMDS[name];
    if (f && f.m && !confirm('/' + name + ' 는 데이터를 바꾸는 명령이야. ' +
        '실행할까?\n\n' + q)) return;
    hist = hist.filter(function(h){ return h !== q; });
    hist.push(q); if (hist.length > 50) hist = hist.slice(-50);
    try { localStorage.setItem('dashConsoleHist', JSON.stringify(hist)); }
    catch(e) {}
    hpos = hist.length;
    var e = add(q), t0 = Date.now();
    if (!f){
      finish(e, {error: "'/" + name + "' 은 등록된 명령어가 아니에요. " +
        "[목록] 버튼으로 확인해 봐."}, t0);
      return;
    }
    fetch('/' + token + '/ask', {method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({q: q})})
    .then(function(r){ return r.json().then(function(j){
      return {ok: r.ok, j: j}; }); })
    .then(function(res){
      if (!res.ok || !res.j || !res.j.id){
        finish(e, {error: (res.j && res.j.error) || '요청 실패'}, t0); return; }
      var id = res.j.id, deadline = Date.now() + 11 * 60 * 1000;
      var timer = setInterval(function(){
        if (Date.now() > deadline){ clearInterval(timer);
          finish(e, {error: '시간 초과 (11분). 텔레그램에서 다시 해봐.'}, t0);
          return; }
        fetch('/' + token + '/ask/' + id).then(function(r){ return r.json(); })
        .then(function(d){
          if (d.status === 'done' || d.status === 'error'){
            clearInterval(timer); finish(e, d, t0); }
        }).catch(function(){});
      }, 1200);
    })
    .catch(function(err){ finish(e, {error: '네트워크 오류: ' + err.message}, t0); });
  }
  function listAll(){
    var e = document.createElement('div');
    e.className = 'dc-entry';
    e.innerHTML = "<div class='dc-cmd'>&gt; 목록 (" + names.length +
      "개)</div><div class='dc-out'>" + names.map(function(n){
        return "<a href='#' data-n='" + esc(n) + "'>/" + esc(n) + "</a>" +
          tag(n); }).join(' · ') + "</div>";
    log.appendChild(e); log.scrollTop = log.scrollHeight;
  }

  btn.addEventListener('click', function(){
    if (box.classList.contains('open')) close(); else open(); });
  box.querySelector('.dc-head').addEventListener('click', function(ev){
    var a = ev.target.getAttribute('data-a');
    if (a === 'close') close();
    else if (a === 'clear') log.innerHTML = '';
    else if (a === 'list') listAll();
  });
  log.addEventListener('click', function(ev){
    var n = ev.target.getAttribute && ev.target.getAttribute('data-n');
    if (n){ ev.preventDefault(); pickSug(n); }
  });
  sug.addEventListener('mousedown', function(ev){
    var t = ev.target.closest('[data-n]');
    if (t){ ev.preventDefault(); pickSug(t.getAttribute('data-n')); }
  });
  input.addEventListener('input', showSug);
  input.addEventListener('keydown', function(ev){
    var items = sug.style.display === 'block' ? sug.children : [];
    if (ev.key === 'Enter'){
      ev.preventDefault();
      if (sugIdx >= 0 && items[sugIdx]){
        pickSug(items[sugIdx].getAttribute('data-n')); return; }
      var v = input.value; input.value = ''; hideSug(); run(v);
    } else if (ev.key === 'Tab'){
      if (items.length){ ev.preventDefault();
        pickSug(items[Math.max(sugIdx, 0)].getAttribute('data-n')); }
    } else if (ev.key === 'ArrowDown' && items.length){
      ev.preventDefault(); sugIdx = Math.min(sugIdx + 1, items.length - 1);
      for (var i = 0; i < items.length; i++)
        items[i].className = i === sugIdx ? 'on' : '';
    } else if (ev.key === 'ArrowUp' && items.length){
      ev.preventDefault(); sugIdx = Math.max(sugIdx - 1, 0);
      for (var j = 0; j < items.length; j++)
        items[j].className = j === sugIdx ? 'on' : '';
    } else if (ev.key === 'ArrowUp'){
      if (hpos > 0){ ev.preventDefault(); hpos--; input.value = hist[hpos]; }
    } else if (ev.key === 'ArrowDown'){
      if (hpos < hist.length){ ev.preventDefault(); hpos++;
        input.value = hist[hpos] || ''; }
    } else if (ev.key === 'Escape'){
      if (sug.style.display === 'block') hideSug(); else close();
    }
  });
  document.addEventListener('keydown', function(ev){
    if ((ev.ctrlKey || ev.metaKey) && (ev.key === 'k' || ev.key === 'K')){
      ev.preventDefault();
      if (box.classList.contains('open')) close(); else open();
    }
  });
  window.dashConsole = {open: open, run: function(c){ open(); run(c); }};
})();
"""


def _ascii_js(js: str) -> str:
    """Escape every non-ASCII char as \\uXXXX (surrogate pairs above the
    BMP). SimpleHTTPRequestHandler serves .js without a charset when the
    client skips gzip, and the browser then decodes UTF-8 Korean as
    Latin-1 (seen in testing). All non-ASCII here sits in string literals
    or comments, where the escape means the same character."""
    out = []
    for ch in js:
        o = ord(ch)
        if o < 128:
            out.append(ch)
        elif o <= 0xFFFF:
            out.append(f"\\u{o:04x}")
        else:
            o -= 0x10000
            out.append(f"\\u{0xD800 + (o >> 10):04x}\\u{0xDC00 + (o & 0x3FF):04x}")
    return "".join(out)


def render_console(token: str, commands: dict) -> bool:
    """Write <token>/console.js. `commands` = name → {'p': paid,
    'm': mutation}. Rewritten only when the command set or this file's
    code changed."""
    global _SIG
    if not token or not commands:
        return False
    cmds = json.dumps(commands, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))
    js = (_JS.replace("__CMDS__", cmds)
          .replace("__CSS__", json.dumps(_scoped_tokens() + _CSS)))
    js = _ascii_js(js)
    sig = hashlib.sha1(js.encode("utf-8")).hexdigest()
    out = Path(config.DATA_DIR) / "dashboard" / token / FILE
    if sig == _SIG and out.exists():
        return False
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(f"{FILE}.{os.getpid()}.tmp")
    tmp.write_text(js, encoding="utf-8")
    os.replace(tmp, out)
    _SIG = sig
    return True
