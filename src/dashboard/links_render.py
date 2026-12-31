"""🔖 Links — one page for every original link (2026-12-06 owner request).

Lists 🔖 saved links (data/bookmarks.db) together with the http sources of
학습노트 and RAG documents, so "where was that article?" never depends on
remembering which pipeline it went through. See src/store/bookmarks.py.

Unlike the other pages this one is a static SHELL: the rows come from the
dashboard server's `/<token>/links/api` (bookmarks.search_all) at view
time. RAG alone holds tens of thousands of URLs — embedding them would
make a multi-MB page that is stale by the next ingest.

Colours: tokens from widgets.DESIGN_TOKENS_CSS only (DESIGN.md — never
invent a colour; preflight section 7 ratchets that).
"""
from __future__ import annotations

import html as _html
import json
import logging
import os
from pathlib import Path

from .. import config
from . import widgets as _widgets

log = logging.getLogger(__name__)


def _esc(s) -> str:
    return _html.escape(str(s or ""), quote=True)


_THEME_JS = """(function(){function a(){var h=parseInt(new Date().toLocaleString(
'en-US',{timeZone:'Asia/Seoul',hour:'numeric',hour12:false}),10);
document.documentElement.dataset.theme=(h>=19||h<7)?'dark':'light';}
a();setInterval(a,60000);})();"""

_CSS = _widgets.DESIGN_TOKENS_CSS + """
*{box-sizing:border-box}
body{margin:0;font:15px/1.5 'Inter',-apple-system,BlinkMacSystemFont,"Segoe UI",
"Apple SD Gothic Neo","Noto Sans KR",sans-serif;-webkit-font-smoothing:antialiased;
background:var(--bg);color:var(--text)}
a{color:var(--accent);text-decoration:none}a:hover{text-decoration:underline}
.layout{max-width:900px;margin:0 auto;padding:28px 16px 80px}
header h1{font-size:22px;margin:0 0 4px;color:var(--heading)}
header .sub{color:var(--muted);font-size:13px;line-height:2}
.nav{display:inline-flex;align-items:center;padding:2px 10px;border-radius:12px;
background:var(--accent);color:#fff!important;font-weight:600;font-size:13px}
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));
gap:12px;margin:18px 0}
.card{background:var(--panel);border:1px solid var(--border);border-radius:12px;
padding:14px 16px;box-shadow:var(--shadow)}
.card .label{font-size:11px;color:var(--muted);margin-bottom:6px}
.card .value{font-size:22px;font-weight:700;font-variant-numeric:tabular-nums}
.help{font-size:12.5px;color:var(--muted);background:var(--panel-alt);
border:1px solid var(--border-soft);border-radius:8px;padding:10px 12px;
margin-bottom:12px;line-height:1.6}
.controls{display:flex;gap:8px;margin:6px 0}
.controls input{flex:1;min-width:0;background:var(--panel);
border:1px solid var(--border-input);color:var(--text);padding:10px 14px;
border-radius:8px;font-size:14px;outline:none}
.controls input:focus{border-color:var(--primary)}
.fbar{display:flex;gap:6px;flex-wrap:wrap;margin:8px 0}
.fbtn{background:var(--panel);border:1px solid var(--border);color:var(--text);
font-size:12.5px;padding:5px 12px;border-radius:16px;cursor:pointer}
.fbtn.active{background:var(--primary);border-color:var(--primary);color:#fff}
.count{font-size:12.5px;color:var(--muted);margin:10px 2px}
.row{background:var(--panel);border:1px solid var(--border);border-radius:10px;
padding:12px 14px;margin-bottom:8px;box-shadow:var(--shadow)}
.row .top{display:flex;gap:8px;align-items:baseline;flex-wrap:wrap}
.row .src{white-space:nowrap}
.row .kind{font-size:11.5px;color:var(--muted);white-space:nowrap}
.row .t{font-weight:600;flex:1;min-width:0;word-break:break-word}
.catsel{font-size:11.5px;padding:1px 4px;border-radius:8px;
background:var(--panel-alt);border:1px solid var(--border);color:var(--text)}
.cat{font-size:11.5px;padding:1px 8px;border-radius:8px;
background:var(--panel-alt);border:1px solid var(--border);color:var(--muted)}
.addcat{border-style:dashed;color:var(--accent)}
#cattools{display:flex;gap:6px;flex-wrap:wrap;margin:-2px 0 6px}
.pick{width:17px;height:17px;margin:0;align-self:center;cursor:pointer}
#bulk{position:fixed;left:0;right:0;bottom:0;z-index:20;display:none;gap:8px;
align-items:center;flex-wrap:wrap;justify-content:center;padding:10px 16px;
background:var(--panel);border-top:1px solid var(--border);box-shadow:var(--shadow)}
#bulk .bn{font-weight:700;font-size:13px}
.row .date{font-size:11.5px;color:var(--muted);white-space:nowrap}
.row .url{font-size:11.5px;color:var(--muted);word-break:break-all;margin-top:2px}
.row .tags{margin-top:6px;display:flex;gap:4px;flex-wrap:wrap}
.tag{font-size:11.5px;padding:1px 8px;border-radius:10px;cursor:pointer;
background:var(--panel-alt);border:1px solid var(--border);color:var(--accent)}
.row .memo{margin-top:6px;font-size:13px;white-space:pre-wrap;
word-break:break-word;padding:7px 10px;border-radius:8px;
background:var(--panel-alt);border-left:3px solid var(--memo)}
.row .acts{margin-top:8px;display:flex;gap:6px;flex-wrap:wrap;align-items:center}
.act{font-size:12px;padding:3px 9px;border-radius:12px;cursor:pointer;
background:var(--panel);border:1px solid var(--border);color:var(--text)}
.act.on{border-color:var(--important);color:var(--important)}
.act.del{color:var(--danger)}
.act.off{color:var(--muted);cursor:default}
.row[data-imp="1"]{border-color:var(--important)}
.more{display:block;margin:14px auto;padding:9px 22px;border-radius:8px;
border:0;background:var(--primary);color:#fff;font-weight:600;cursor:pointer}
.empty{color:var(--muted);text-align:center;padding:30px}
/* 월/일 접기 섹션 — 학습노트(notes_render)와 같은 모양 (owner 2026-12-06). */
.m-sec,.d-sec{margin:0 0 6px}
.m-sec>summary,.d-sec>summary{cursor:pointer;list-style:none;display:flex;
align-items:center;gap:8px;border-radius:8px;user-select:none}
.m-sec>summary::-webkit-details-marker,
.d-sec>summary::-webkit-details-marker{display:none}
.m-sec>summary::before,.d-sec>summary::before{content:'▸';
color:var(--muted);font-size:11px;transition:transform .15s}
.m-sec[open]>summary::before,.d-sec[open]>summary::before{transform:rotate(90deg)}
.m-sec>summary{background:var(--panel-alt);border:1px solid var(--border);
padding:9px 12px;font-weight:700;font-size:14px;color:var(--heading)}
.m-sec>summary:hover{border-color:var(--accent)}
.d-sec>summary{padding:6px 10px;font-size:12.5px;color:var(--muted);
font-weight:600}
.d-sec>summary:hover{color:var(--accent)}
.m-body{padding:8px 0 2px 10px}
.d-body{padding:2px 0 6px}
.g-count{margin-left:auto;font-size:11px;color:var(--muted);
background:var(--panel);border:1px solid var(--border);border-radius:999px;
padding:1px 8px;font-weight:600}
.m-sec.g-empty,.d-sec.g-empty{display:none}
"""

_JS = r"""
(function(){
var TOKEN = document.body.dataset.token;
var API = '/' + TOKEN + '/links/';
var st = {q:'', src:'all', kind:'', cat:'', offset:0, total:0};
var list = document.getElementById('list');
var cnt = document.getElementById('cnt');
var more = document.getElementById('more');
var BADGE = {bm:'🔖', note:'📝', rag:'🧠'};
var KIND = __KINDS__;
var CATS = [];   // [{name,count}] — the owner's own, from the API
var seq = 0;

function el(tag, cls, text){
  var e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text != null) e.textContent = text;
  return e;
}
function post(path, body){
  return fetch(API + path, {method:'POST', headers:{'content-type':'application/json'},
    body: JSON.stringify(body || {})}).then(function(r){
      if (!r.ok) throw new Error('HTTP ' + r.status); return r.json();});
}
function row(it){
  var bm = it.bm || null;
  var d = el('div', 'row');
  d.dataset.imp = bm && bm.important ? '1' : '0';
  var top = el('div', 'top');
  if (bm) {
    var ck = el('input', 'pick'); ck.type = 'checkbox';
    ck.checked = !!picked[bm.id]; ck.title = '여러 개 골라 한꺼번에 옮기기';
    ck.onchange = function(){
      if (ck.checked) picked[bm.id] = d; else delete picked[bm.id];
      drawBulk();
    };
    top.appendChild(ck);
  }
  top.appendChild(el('span', 'src', it.srcs.map(function(s){return BADGE[s];}).join('')));
  top.appendChild(el('span', 'kind', KIND[it.kind] || it.kind));
  if (bm) {
    var sel = el('select', 'catsel');
    CATS.forEach(function(c){ var o = el('option', null, c.name);
      o.value = c.name; if (c.name === it.category) o.selected = true;
      sel.appendChild(o); });
    sel.title = '카테고리 변경';
    sel.onchange = function(){
      post(bm.id + '/edit', {category: sel.value}).then(function(){
        it.category = sel.value;
        if (st.cat && st.cat !== sel.value) { d.remove(); recount(); }
        refreshCats();
      }).catch(function(e){ alert('실패: ' + e.message); });
    };
    top.appendChild(sel);
  }
  // it.open: an http URL, or a path under /links/ (snap/<id>, learned?…)
  // for files; '' when nothing can be opened (e.g. a pruned learned file).
  var href = it.open ? (/^https?:/.test(it.open) ? it.open : API + it.open)
                     : (it.tg || '');
  var a = el(href ? 'a' : 'span', 't', it.title || it.sub || it.url);
  if (href) { a.href = href; a.target = '_blank'; a.rel = 'noopener'; }
  top.appendChild(a);
  top.appendChild(el('span', 'date', (it.date || '').slice(0, 10)));
  d.appendChild(top);
  d.appendChild(el('div', 'url', it.sub || it.url));
  if (bm && bm.tags) {
    var tg = el('div', 'tags');
    bm.tags.split(' ').forEach(function(t){
      if (!t) return;
      var c = el('span', 'tag', '#' + t);
      c.onclick = function(){ q.value = '#' + t; go(); };
      tg.appendChild(c);
    });
    d.appendChild(tg);
  }
  if (bm && bm.memo) d.appendChild(el('div', 'memo', bm.memo));
  var acts = el('div', 'acts');
  if (it.url) {
    var o = el('a', 'act', '↗ 원문'); o.href = it.url; o.target = '_blank';
    o.rel = 'noopener'; acts.appendChild(o);
  } else if (it.open) {
    var f = el('a', 'act', bm && bm.is_text ? '📄 전문 보기' : '📎 파일 열기');
    f.href = API + it.open;
    f.target = '_blank'; acts.appendChild(f);
  } else if (!it.tg) {
    acts.appendChild(el('span', 'act off',
      bm ? '📎 열 수 있는 원본 없음' : '📎 원본 없음(보관 기간 지남)'));
  }
  if (it.tg) {
    var g = el('a', 'act', '✈ 텔레그램에서 열기'); g.href = it.tg;
    g.target = '_blank'; g.rel = 'noopener'; acts.appendChild(g);
  }
  if (it.note_id) {
    var n = el('a', 'act', '📝 학습노트');
    n.href = '/' + TOKEN + '/notes/note-' + encodeURIComponent(it.note_id) + '.html';
    acts.appendChild(n);
  }
  if (bm && !bm.is_file && !bm.is_text) {
    if (bm.archive_url) {
      var w = el('a', 'act', '🗄 archive.org'); w.href = bm.archive_url;
      w.target = '_blank'; w.rel = 'noopener'; acts.appendChild(w);
    } else {
      acts.appendChild(el('span', 'act off',
        bm.archive_state === 'fail' ? '🗄 사본 실패' : '🗄 만드는 중'));
    }
    if (bm.snap) {
      var s = el('a', 'act', /\.pdf$/.test(bm.snap_file || '')
        ? '📎 PDF 보관본' : '📄 본문 보관본');
      s.href = API + 'snap/' + bm.id; s.target = '_blank'; acts.appendChild(s);
    } else {
      acts.appendChild(el('span', 'act off',
        bm.snap_state === 'fail' ? '📄 본문 없음' : '📄 만드는 중'));
    }
  }
  if (bm) {
    var star = el('button', 'act' + (bm.important ? ' on' : ''), bm.important ? '★' : '☆');
    star.onclick = function(){
      var v = !bm.important;
      post(bm.id + '/edit', {important: v}).then(function(){
        bm.important = v ? 1 : 0; star.textContent = v ? '★' : '☆';
        star.className = 'act' + (v ? ' on' : ''); d.dataset.imp = v ? '1' : '0';
      }).catch(function(e){ alert('실패: ' + e.message); });
    };
    acts.appendChild(star);
    var tt = el('button', 'act', '✏ 제목');
    tt.onclick = function(){
      var v = prompt('제목', it.title === it.url ? '' : it.title);
      if (v === null || !v.trim()) return;
      post(bm.id + '/edit', {title: v.trim()}).then(function(){
        it.title = v.trim(); a.textContent = it.title;
      }).catch(function(e){ alert('실패: ' + e.message); });
    };
    acts.appendChild(tt);
    var ed = el('button', 'act', '✏ 메모');
    ed.onclick = function(){
      var m = prompt('메모', bm.memo || '');
      if (m === null) return;
      post(bm.id + '/edit', {memo: m}).then(function(){ load(true); })
        .catch(function(e){ alert('실패: ' + e.message); });
    };
    acts.appendChild(ed);
    var del = el('button', 'act del', '🗑');
    del.onclick = function(){
      if (!confirm('보관함에서 지울까? (학습노트·RAG 쪽은 그대로)')) return;
      post(bm.id + '/delete').then(function(){ d.remove(); recount(); })
        .catch(function(e){ alert('실패: ' + e.message); });
    };
    acts.appendChild(del);
  }
  d.appendChild(acts);
  return d;
}
// ---- 여러 개 골라 한꺼번에 카테고리 옮기기 ----
var picked = {};            // link id → row element
var bulk = document.getElementById('bulk');
function drawBulk(){
  var ids = Object.keys(picked);
  bulk.innerHTML = '';
  bulk.style.display = ids.length ? 'flex' : 'none';
  if (!ids.length) return;
  bulk.appendChild(el('span', 'bn', ids.length + '개 선택'));
  var sel = el('select', 'catsel');
  CATS.forEach(function(c){ var o = el('option', null, c.name);
    o.value = c.name; sel.appendChild(o); });
  bulk.appendChild(sel);
  var go = el('button', 'act', '→ 이 카테고리로 옮기기');
  go.onclick = function(){
    var target = sel.value;
    Promise.all(ids.map(function(id){
      return post(id + '/edit', {category: target}); }))
      .then(function(){ picked = {}; drawBulk(); load(true); })
      .catch(function(e){ alert('일부 실패: ' + e.message); load(true); });
  };
  bulk.appendChild(go);
  var clr = el('button', 'act', '선택 해제');
  clr.onclick = function(){
    picked = {}; document.querySelectorAll('.pick').forEach(function(x){
      x.checked = false; }); drawBulk(); };
  bulk.appendChild(clr);
}

// ---- 월 → 일 접기 (학습노트와 같은 모양, owner 2026-12-06) ----
// 서버가 올린 순서(최신 먼저)로 내려주므로, 행이 오는 대로 그 달·그 날
// 섹션을 만들어 붙이면 '더 보기'로 이어 받은 행도 제자리에 들어간다.
// 처음엔 가장 최근 날짜(와 그 달)만 펼친다. 건수는 불러온 행 기준.
var groups = {}, newestDay = null;
function sec(cls, label){
  var s = el('details', cls);
  var sm = el('summary', null, label);
  var c = el('span', 'g-count'); sm.appendChild(c); s.appendChild(sm);
  var b = el('div', cls === 'm-sec' ? 'm-body' : 'd-body'); s.appendChild(b);
  return {sec: s, cnt: c, body: b, days: {}};
}
function slot(date){
  var day = (date || '').slice(0, 10), mon = day.slice(0, 7);
  if (newestDay === null) newestDay = day;
  var m = groups[mon];
  if (!m) {
    m = groups[mon] = sec('m-sec', '📅 ' + (mon || '(날짜 없음)'));
    if (day === newestDay) m.sec.open = true;
    list.appendChild(m.sec);
  }
  var g = m.days[day];
  if (!g) {
    g = m.days[day] = sec('d-sec', day || '(날짜 없음)');
    if (day === newestDay) g.sec.open = true;
    m.body.appendChild(g.sec);
  }
  return g.body;
}
function recount(){
  Object.keys(groups).forEach(function(mk){
    var m = groups[mk], mn = 0;
    Object.keys(m.days).forEach(function(dk){
      var g = m.days[dk], n = g.body.querySelectorAll('.row').length;
      g.cnt.textContent = n + '건'; g.sec.classList.toggle('g-empty', !n);
      mn += n;
    });
    m.cnt.textContent = mn + '건'; m.sec.classList.toggle('g-empty', !mn);
  });
  if (window.__yrFold) window.__yrFold();        // 새로 붙은 달을 연도 안으로
}

function load(reset){
  if (reset) { st.offset = 0; list.innerHTML = ''; picked = {}; drawBulk();
               groups = {}; newestDay = null; }
  var my = ++seq;
  var u = API + 'api?q=' + encodeURIComponent(st.q) + '&src=' + st.src +
          '&kind=' + st.kind + '&cat=' + encodeURIComponent(st.cat) + '&offset=' + st.offset + '&limit=100';
  cnt.textContent = '불러오는 중…';
  fetch(u).then(function(r){ if (!r.ok) throw new Error('HTTP ' + r.status);
    return r.json(); }).then(function(j){
    if (my !== seq) return;
    if (reset && !j.items.length)
      list.appendChild(el('div', 'empty', '매칭되는 링크가 없어요.'));
    if (j.cats) { CATS = j.cats; drawCats(); }
    j.items.forEach(function(it){ slot(it.date).appendChild(row(it)); });
    recount();
    st.offset += j.items.length; st.total = j.total;
    var c = j.counts;
    cnt.textContent = j.total.toLocaleString() +
      '개 (🔖 ' + c.bm.toLocaleString() + ' · 📝 ' + c.note.toLocaleString() +
      ' · 🧠 ' + c.rag.toLocaleString() + ') · ' + st.offset.toLocaleString() + '개 표시';
    more.style.display = j.has_more ? 'block' : 'none';
    if (reset && !st.q && !st.kind && !st.cat && st.src === 'all') {
      document.getElementById('n-bm').textContent = c.bm.toLocaleString();
      document.getElementById('n-note').textContent = c.note.toLocaleString();
      document.getElementById('n-rag').textContent = c.rag.toLocaleString();
    }
  }).catch(function(e){ cnt.textContent = '불러오기 실패: ' + e.message; });
}
var q = document.getElementById('q');
var timer = null;
function go(){ st.q = q.value.trim(); load(true); }
q.addEventListener('input', function(){ clearTimeout(timer); timer = setTimeout(go, 350); });
function chips(id, key){
  document.querySelectorAll('#' + id + ' .fbtn').forEach(function(b){
    b.onclick = function(){
      document.querySelectorAll('#' + id + ' .fbtn').forEach(function(x){
        x.classList.remove('active'); });
      b.classList.add('active'); st[key] = b.dataset.v; load(true);
    };
  });
}
chips('fsrc', 'src'); chips('fkind', 'kind');

// ---- owner-defined categories (학습노트 같은 칩 줄, 내용은 직접 만든 것) ----
var fcat = document.getElementById('fcat');
var catTools = document.getElementById('cattools');
function catBtn(label, v, n){
  var b = el('button', 'fbtn' + (st.cat === v ? ' active' : ''),
             label + (n != null ? ' ' + n : ''));
  b.onclick = function(){
    st.cat = v;
    if (v) { st.src = 'all'; document.querySelectorAll('#fsrc .fbtn')
      .forEach(function(x){ x.classList.toggle('active', x.dataset.v === 'all'); }); }
    load(true);
  };
  return b;
}
function drawCats(){
  fcat.innerHTML = '';
  fcat.appendChild(catBtn('모든 카테고리', '', null));
  CATS.forEach(function(c){ fcat.appendChild(catBtn(c.name, c.name, c.count)); });
  var add = el('button', 'fbtn addcat', '＋ 카테고리');
  add.onclick = function(){
    var n = prompt('새 카테고리 이름');
    if (!n || !n.trim()) return;
    catPost({action:'add', name:n.trim()});
  };
  fcat.appendChild(add);
  catTools.innerHTML = '';
  if (st.cat && st.cat !== '미분류') {
    var rn = el('button', 'act', '✏ 「' + st.cat + '」 이름 변경');
    rn.onclick = function(){
      var n = prompt('새 이름', st.cat);
      if (!n || !n.trim() || n.trim() === st.cat) return;
      catPost({action:'rename', name:st.cat, new:n.trim()}, n.trim());
    };
    var dl = el('button', 'act del', '🗑 「' + st.cat + '」 삭제');
    dl.onclick = function(){
      if (!confirm('「' + st.cat + '」 카테고리를 지울까? 안의 링크는 미분류로 옮겨져 (링크는 안 지워짐).')) return;
      catPost({action:'delete', name:st.cat}, '');
    };
    catTools.appendChild(rn); catTools.appendChild(dl);
  }
}
function catPost(body, nextCat){
  post('cats', body).then(function(j){
    CATS = j.cats;
    if (nextCat !== undefined) st.cat = nextCat;
    load(true);
  }).catch(function(e){ alert('실패: ' + e.message); });
}
function refreshCats(){
  fetch(API + 'api?limit=1&src=bm').then(function(r){ return r.json(); })
    .then(function(j){ if (j.cats) { CATS = j.cats; drawCats(); } });
}
more.onclick = function(){ load(false); };
var h = new URLSearchParams(location.search).get('q');
if (h) { q.value = h; st.q = h; }
load(true);
})();
"""


def _page(token: str) -> str:
    import json
    from ..store.bookmarks import KIND_LABELS
    t = _esc(token)
    nav = " ".join(
        f"<a class='nav' href='/{t}/{p}'>{label}</a>" for p, label in (
            ("", "🧠 Archive"), ("kg/", "🕸 KG"), ("wiki/", "📚 Wiki"),
            ("notes/", "📒 Note"), ("alpha/", "🧪 Alpha"), ("universe/", "🌌 Universe"),
            ("tenbagger/", "🔟 텐배거"), ("compass/", "🧭 연구나침반"),
            ("commands/", "📋 Commands")))
    kinds = "".join(
        f"<button class='fbtn' data-v='{k}'>{_esc(v)}</button>"
        for k, v in KIND_LABELS.items())
    js = _JS.replace("__KINDS__", json.dumps(KIND_LABELS, ensure_ascii=False))
    return (
        "<!DOCTYPE html><html lang='ko'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<title>🔖 Links</title><style>{_CSS}</style>"
        f"<script>{_THEME_JS}</script></head>"
        f"<body data-token='{t}'><div class='layout'>"
        f"<header><h1>🔖 Links</h1><div class='sub'>{nav}</div></header>"
        "<div class='stats'>"
        "<div class='card'><div class='label'>🔖 보관한 것</div>"
        "<div class='value' id='n-bm'>–</div></div>"
        "<div class='card'><div class='label'>📝 그중 학습노트에도</div>"
        "<div class='value' id='n-note'>–</div></div>"
        "<div class='card'><div class='label'>🧠 그중 RAG에도</div>"
        "<div class='value' id='n-rag'>–</div></div></div>"
        "<div class='help'>링크 보관함 채널에 올린 것만 모이는 곳 — 꼭 원본을 다시 "
        "봐야 하는 링크·파일. 같은 것을 학습노트·RAG 채널에도 올렸다면 📝·🧠 "
        "표시로 연결돼(그쪽에만 올린 건 여기 안 나와).<br>"
        "정리: ＋ 카테고리로 칸을 만들고, 미분류의 항목을 드롭다운이나 "
        "☐ 여러 개 체크 → 아래 막대로 옮겨. 제목은 ✏.</div>"
        "<div class='controls'><input id='q' type='search' "
        "placeholder='제목·주소·메모 검색 (예: SEA, fmkorea)'></div>"
        "<div class='fbar' id='fsrc'>"
        "<button class='fbtn active' data-v='all'>전체</button>"

        "<button class='fbtn' data-v='note'>📝 학습노트에도 있는 것</button>"
        "<button class='fbtn' data-v='rag'>🧠 RAG에도 있는 것</button>"
        "<button class='fbtn' data-v='imp'>★ 중요</button></div>"
        "<div class='fbar' id='fcat'></div><div id='cattools'></div>"
        "<div class='fbar' id='fkind'>"
        "<button class='fbtn active' data-v=''>모든 종류</button>"
        f"{kinds}</div>"
        "<div class='count' id='cnt'></div><div id='list'></div>"
        "<button class='more' id='more' style='display:none'>더 보기</button>"
        "<div id='bulk'></div>"
        f"</div><script>{js}</script>{_widgets.YEAR_FOLD}"
        f"<script src='/{t}/console.js' defer></script></body></html>"
    )


def render_links(token: str) -> bool:
    """Write <token>/links/index.html when its content changed. The page
    is a fixed shell (data comes from the API), so after the first boot
    this is a read + compare per tick."""
    if not token:
        return False
    out_dir = Path(config.DATA_DIR) / "dashboard" / token / "links"
    out_dir.mkdir(parents=True, exist_ok=True)
    idx = out_dir / "index.html"
    html = _page(token)
    try:
        if idx.read_text(encoding="utf-8") == html:
            return False
    except OSError:
        pass
    tmp = out_dir / f"index.html.{os.getpid()}.tmp"
    tmp.write_text(html, encoding="utf-8")
    os.replace(tmp, idx)
    return True


# ---------------------------------------------------------------------------
# 📄 본문 보관본 — a readable page for one saved link's text copy
# (owner request 2026-12-06: the raw text/plain view was hard to read).
# Served live by server.py (`/<token>/links/snap/<id>`); `?raw=1` keeps the
# plain-text view. The text is EXTERNAL web content, so the client renders
# it with marked and then DOMPurify before it touches the DOM — this page
# shares an origin with the dashboard's edit/delete endpoints.

_SNAP_CSS = _widgets.DESIGN_TOKENS_CSS + """
*{box-sizing:border-box}
body{margin:0;font:16px/1.75 'Inter',-apple-system,BlinkMacSystemFont,"Segoe UI",
"Apple SD Gothic Neo","Noto Sans KR",sans-serif;background:var(--bg);
color:var(--text);-webkit-font-smoothing:antialiased}
main{max-width:760px;margin:0 auto;padding:28px 16px 80px}
a{color:var(--accent)}
.meta{background:var(--panel);border:1px solid var(--border);border-radius:12px;
padding:16px 18px;margin-bottom:22px;box-shadow:var(--shadow)}
.meta h1{font-size:21px;line-height:1.4;margin:0 0 8px;color:var(--heading);
word-break:break-word}
.meta .src{font-size:12.5px;color:var(--muted);word-break:break-all}
.meta .acts{display:flex;gap:6px;flex-wrap:wrap;margin-top:10px}
.act{font-size:12.5px;padding:4px 11px;border-radius:12px;text-decoration:none;
background:var(--panel-alt);border:1px solid var(--border);color:var(--text)}
.note{font-size:12.5px;color:var(--muted);margin-top:10px}
article{word-break:break-word}
article h1,article h2,article h3,article h4{color:var(--heading);line-height:1.4;
margin:1.6em 0 .6em}
article p{margin:.8em 0}
article img{max-width:100%;height:auto;border-radius:8px;display:block;
margin:12px 0;border:1px solid var(--border-soft)}
article table{border-collapse:collapse;display:block;overflow-x:auto;margin:12px 0}
article th,article td{border:1px solid var(--border);padding:6px 10px;
font-size:14px}
article pre{background:var(--panel-alt);padding:12px;border-radius:8px;
overflow-x:auto;font-size:13px}
article code{background:var(--panel-alt);padding:1px 5px;border-radius:4px;
font-size:.92em}
article blockquote{border-left:3px solid var(--border);margin:1em 0;
padding:2px 14px;color:var(--muted)}
.img-missing{font-size:12px;color:var(--muted);border:1px dashed var(--border);
border-radius:8px;padding:8px 10px;margin:10px 0}
"""

_SNAP_JS = r"""
(function(){
  var body = JSON.parse(document.getElementById('md').textContent);
  var out = document.getElementById('article');
  if (!window.marked || !window.DOMPurify) {
    out.textContent = body;               // libraries blocked → plain text
    out.style.whiteSpace = 'pre-wrap';
    return;
  }
  var html = window.marked.parse(body, {gfm: true, breaks: true});
  out.innerHTML = window.DOMPurify.sanitize(html, {
    FORBID_TAGS: ['style', 'form', 'input', 'button', 'iframe'],
    FORBID_ATTR: ['style']});
  out.querySelectorAll('a').forEach(function(a){
    a.target = '_blank'; a.rel = 'noopener noreferrer'; });
  // Saved image links often expire (Notion signs them). Show a small
  // note instead of a broken-image icon.
  out.querySelectorAll('img').forEach(function(img){
    img.loading = 'lazy'; img.referrerPolicy = 'no-referrer';
    img.addEventListener('error', function(){
      var d = document.createElement('div');
      d.className = 'img-missing';
      d.textContent = '🖼 이미지를 불러올 수 없음 (원본에서 만료됐을 수 있음)';
      img.replaceWith(d);
    });
  });
})();
"""


def snap_page(row: dict, text: str, token: str) -> str:
    """HTML for one text copy. The copy starts with the header archive.py
    writes ("# title / 원문: / 보관: / ---"); that header is replaced by
    the meta card built from the DB row, so only the body is rendered."""
    body = text
    # A text post has no archive.py header — its own "---" line is content.
    text_post = (row.get("url_key") or "").startswith("tgtext:")
    if not text_post and "\n---\n" in text[:2000]:
        body = text.split("\n---\n", 1)[1]
    title = row.get("title") or row.get("url") or "본문 보관본"
    url = row.get("url") or ""
    saved = (row.get("created") or "")[:16].replace("T", " ")
    acts = []
    if url.startswith(("http://", "https://")):
        acts.append(f"<a class='act' href='{_esc(url)}' target='_blank' "
                    "rel='noopener noreferrer'>"
                    f"{'✈ 텔레그램에서 열기' if text_post else '↗ 원문'}</a>")
    au = row.get("archive_url") or ""
    if au.startswith("https://"):
        acts.append(f"<a class='act' href='{_esc(au)}' target='_blank' "
                    "rel='noopener noreferrer'>🗄 archive.org</a>")
    acts.append(f"<a class='act' href='/{_esc(token)}/links/'>🔖 Links</a>")
    acts.append("<a class='act' href='?raw=1'>글자 그대로 보기</a>")
    payload = json.dumps(body, ensure_ascii=False).replace("</", "<\\/")
    return (
        "<!DOCTYPE html><html lang='ko'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<title>📄 {_esc(title[:80])}</title><style>{_SNAP_CSS}</style>"
        f"<script>{_THEME_JS}</script>"
        "<script src='https://cdn.jsdelivr.net/npm/marked@12.0.0/marked.min.js'>"
        "</script>"
        "<script src='https://cdn.jsdelivr.net/npm/dompurify@3.1.6/dist/"
        "purify.min.js'></script></head><body><main>"
        f"<div class='meta'><h1>{_esc(title)}</h1>"
        f"<div class='src'>{_esc(url)}</div>"
        f"<div class='src'>{'✍ 보관함에 올린 글' if text_post else '📄 본문 보관본'}"
        f" · 보관 {_esc(saved)}</div>"
        f"<div class='acts'>{''.join(acts)}</div>"
        + ("<div class='note'>보관함 채널에 올린 글 그대로야.</div></div>"
           if text_post else
           "<div class='note'>봇이 페이지에서 읽어 둔 글자 사본이야. 표·차트가 "
           "이미지인 페이지는 그림이 빠지거나 만료될 수 있어.</div></div>") +
        "<article id='article'>불러오는 중…</article>"
        f"<script type='application/json' id='md'>{payload}</script>"
        f"<script>{_SNAP_JS}</script></main></body></html>"
    )
