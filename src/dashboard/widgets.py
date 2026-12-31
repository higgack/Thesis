"""Shared dashboard widgets — currently the alarm setter row, used by all
four item surfaces (notes / Q&A / wiki / KG).

Two ways to set an alarm (all KST):
  • 매일: a time (HH:MM) → fires daily until acked.
  • 특정일: a single typed datetime `MM.DD.HH:MM` (e.g. 06.26.04:30 =
    6월 26일 04:30) → starts firing on that date, daily until acked. The year
    is resolved client-side (this year, or next year if the date already
    passed). No calendar picker.

The wiring JS is generic: it reads kind + item_id off each .alarm-row's data
attributes, so one ALARM_JS block works on every page (no per-surface JS).
Values rendered into attributes are validated time/date formats; item_id is
HTML-escaped for the attribute. Over the wire the date is still YYYY-MM-DD
(server unchanged); only the input UI uses the MM.DD.HH:MM shorthand.
"""
from __future__ import annotations

import html as _html


def live_reload_js(page_key: str) -> str:
    """A tiny <script> that makes an open dashboard page surface new content
    WITHOUT a manual refresh and WITHOUT disrupting active work.

    Checks /<token>/version quietly every 1min and reacts ONLY when this
    page's section signature actually changed (user-specified behaviour,
    2026-07-02):
      • BASELINE — the automatic refresh fires at most once per 30min
        per page, and only when idle (no scroll/key/click ~15s, nothing
        being typed, no editor open, tab visible). View state survives:
        scroll position AND filter state (search text, active toggle
        buttons, active data-tool chips) are saved → restored.
      • IN BETWEEN — a change shows the two-button prompt
        '🆕 새 내용 도착  [바로 반영] [그대로 보기]'. 바로 반영 =
        instant refresh (state preserved). 그대로 보기 = dismiss THIS
        version only — no re-prompt until a newer update arrives, but
        the 30min baseline still auto-applies it.

    page_key ∈ {"qna","notes","kg","wiki","universe"} — /version JSON keys.
    """
    k = repr(str(page_key))
    return (
        "<script>(function(){"
        "var token=location.pathname.split('/').filter(Boolean)[0]||'';"
        "var KEY=" + k + ",cur=null,dismissed=null,SK='dash_scroll_'+KEY,"
        "AK='dash_auto_'+KEY,FK='dash_filters_'+KEY,pending=false,"
        "last=Date.now(),IDLE=15000,AUTO=1800000;"
        # ── restore after OUR reload: filters FIRST (they hide/show items
        #    and change page height), then scroll to the saved spot.
        "try{var f=sessionStorage.getItem(FK);if(f){f=JSON.parse(f);"
        "sessionStorage.removeItem(FK);"
        "Object.keys(f.v||{}).forEach(function(id){"
        "var el=document.getElementById(id);if(el){el.value=f.v[id];"
        "el.dispatchEvent(new Event('input',{bubbles:true}));}});"
        "(f.on||[]).forEach(function(id){var el=document.getElementById(id);"
        "if(el&&!el.classList.contains('active')"
        "&&!el.classList.contains('on'))el.click();});"
        "(f.chips||[]).forEach(function(t){var el=document.querySelector("
        "'.chip[data-tool=\"'+t+'\"]');"
        "if(el&&!el.classList.contains('active'))el.click();});}}catch(e){}"
        "try{var s=sessionStorage.getItem(SK);"
        "if(s!==null){window.scrollTo(0,parseInt(s,10)||0);"
        "sessionStorage.removeItem(SK);}}catch(e){}"
        "['scroll','keydown','mousedown','touchstart','wheel'].forEach("
        "function(ev){window.addEventListener(ev,function(){last=Date.now();},"
        "{passive:true});});"
        # busy = actively reading/editing (incl. memo/alarm typing) → skip
        "function busy(){if(document.hidden)return true;"
        "if(Date.now()-last<IDLE)return true;"
        "if(document.querySelector('.edge-editor'))return true;"
        "var a=document.activeElement;"
        "if(a&&(a.tagName==='TEXTAREA'||a.tagName==='INPUT'))return true;"
        "return false;}"
        # save search text (#q/#search/#wiki-search), active toggle buttons
        # (by id, class active/on) and active category chips (data-tool) —
        # restored above after the reload, so the view comes back as-was.
        "function saveState(){try{var st={v:{},on:[],chips:[]};"
        "['q','search','wiki-search'].forEach(function(id){"
        "var el=document.getElementById(id);if(el&&el.value)st.v[id]=el.value;});"
        "document.querySelectorAll('.active[id],.on[id]').forEach("
        "function(el){if(el.tagName==='BUTTON')st.on.push(el.id);});"
        "document.querySelectorAll('.chip.active').forEach(function(el){"
        "if(el.dataset.tool)st.chips.push(el.dataset.tool);});"
        "sessionStorage.setItem(FK,JSON.stringify(st));}catch(e){}}"
        "function go(){try{saveState();sessionStorage.setItem(SK,String("
        "window.scrollY||window.pageYOffset||0));"
        "sessionStorage.setItem(AK,String(Date.now()));}catch(e){}"
        "location.reload();}"
        # baseline: the AUTOMATIC refresh fires at most once / 30min
        "function canAuto(){try{var t=parseInt("
        "sessionStorage.getItem(AK)||'0',10);"
        "return (Date.now()-t)>=AUTO;}catch(e){return true;}}"
        # two-button prompt; '그대로 보기' mutes THIS version only (a newer
        # update pops again; the 30min baseline still auto-applies)
        "function rmpill(){var p=document.getElementById('dash-newpill');"
        "if(p)p.remove();}"
        "function pill(){if(document.getElementById('dash-newpill'))return;"
        "var b=document.createElement('div');b.id='dash-newpill';"
        "b.style.cssText='position:fixed;left:50%;bottom:24px;"
        "transform:translateX(-50%);z-index:100000;background:#5e6ad2;"
        "color:#fff;padding:9px 14px;border-radius:20px;"
        "font:600 13px/1.2 -apple-system,BlinkMacSystemFont,sans-serif;"
        "box-shadow:0 6px 20px rgba(0,0,0,.4);display:flex;gap:8px;"
        "align-items:center';"
        "var t=document.createElement('span');"
        "t.textContent='\\uD83C\\uDD95 \\uC0C8 \\uB0B4\\uC6A9 \\uB3C4\\uCC29';"
        "var y=document.createElement('button');"
        "y.textContent='\\uBC14\\uB85C \\uBC18\\uC601';"
        "y.style.cssText='background:#fff;color:#5e6ad2;border:none;"
        "border-radius:12px;padding:5px 10px;font:700 12px/1 inherit;"
        "cursor:pointer';y.addEventListener('click',go);"
        "var n=document.createElement('button');"
        "n.textContent='\\uADF8\\uB300\\uB85C \\uBCF4\\uAE30';"
        "n.style.cssText='background:transparent;color:#dfe3ff;"
        "border:1px solid rgba(255,255,255,.5);border-radius:12px;"
        "padding:5px 10px;font:600 12px/1 inherit;cursor:pointer';"
        "n.addEventListener('click',function(){dismissed=cur;rmpill();});"
        "b.appendChild(t);b.appendChild(y);b.appendChild(n);"
        "document.body.appendChild(b);}"
        "function tick(){if(!pending)return;"
        "if(!busy()&&canAuto()){go();return;}"
        "if(dismissed!==cur)pill();}"
        "function chk(){fetch('/'+token+'/version',{cache:'no-store'})"
        ".then(function(r){return r.ok?r.json():null;})"
        ".then(function(d){if(!d||!(KEY in d))return;var v=d[KEY];"
        "if(cur===null){cur=v;return;}"
        "if(v!==cur){cur=v;pending=true;tick();}}).catch(function(){});}"
        "setInterval(chk,60000);setInterval(tick,3000);chk();"
        "})();</script>"
    )


def alarm_row(kind: str, item_id: str, cur: dict | None = None) -> str:
    """HTML for the alarm setter. `cur` = {'hhmm','date'} (current alarm)."""
    cur = cur or {}
    hhmm = (cur.get("hhmm") or "").strip()
    date = (cur.get("date") or "").strip()
    daily_v = hhmm if (hhmm and not date) else ""
    # specific-day input echoes MM.DD.HH:MM built from the stored YYYY-MM-DD.
    dt_v = ""
    if date and hhmm and len(date) == 10:
        dt_v = f"{date[5:7]}.{date[8:10]}.{hhmm}"
    if not hhmm:
        status = ""
    elif date:
        status = f"{date[5:7]}.{date[8:10]} {hhmm} KST부터"
    else:
        status = f"매일 {hhmm} KST"
    kid = _html.escape(str(item_id), quote=True)
    return (
        f"<div class='alarm-row' data-kind='{_html.escape(kind)}' data-id=\"{kid}\">"
        "<span class='alm-l'>⏰ 매일</span>"
        f"<input type='time' class='alarm-time' value='{daily_v}'>"
        "<button type='button' class='alarm-set'>설정</button>"
        "<button type='button' class='alarm-clear'>해제</button>"
        "<span class='alm-l'>· 📅 특정일</span>"
        f"<input type='text' class='alarm-dt' placeholder='06.26.04:30' maxlength='11' value='{dt_v}'>"
        "<button type='button' class='alarm-setdt'>설정</button>"
        "<button type='button' class='alarm-clear'>해제</button>"
        f"<span class='alarm-status'>{status}</span></div>"
    )


ALARM_JS = r"""
(function(){
  var token=location.pathname.split('/').filter(Boolean)[0]||'';
  var DTR=/^(\d{2})\.(\d{2})\.([01]\d|2[0-3]):([0-5]\d)$/;
  function parseDT(s){
    var m=DTR.exec((s||'').trim()); if(!m)return null;
    var mo=+m[1], da=+m[2]; if(mo<1||mo>12||da<1||da>31)return null;
    var now=new Date(), yr=now.getFullYear();
    var cand=new Date(yr, mo-1, da, +m[3], +m[4]);
    if(cand.getTime() < now.getTime()-60000) yr+=1;
    return {date:yr+'-'+m[1]+'-'+m[2], hhmm:m[3]+':'+m[4]};
  }
  function wire(row){
    var kind=row.dataset.kind, id=row.dataset.id;
    if(!kind||!id||row.__wired)return;
    row.__wired=true;
    var atime=row.querySelector('.alarm-time'), aset=row.querySelector('.alarm-set');
    var adt=row.querySelector('.alarm-dt'), asetd=row.querySelector('.alarm-setdt');
    var aclrs=row.querySelectorAll('.alarm-clear'), ast=row.querySelector('.alarm-status');
    function post(hhmm,date){
      fetch('/'+token+'/alarm',{method:'POST',
        headers:{'content-type':'application/json'},
        body:JSON.stringify({kind:kind,id:id,hhmm:hhmm,date:date})})
        .then(function(r){if(!r.ok)throw new Error('HTTP '+r.status);return r.json();})
        .then(function(){ if(ast)ast.textContent=!hhmm?'해제됨':
          (date?(date.slice(5).replace('-','.')+' '+hhmm+' KST부터'):('매일 '+hhmm+' KST')); })
        .catch(function(e){ if(ast)ast.textContent='실패: '+e.message; });
    }
    if(aset)aset.addEventListener('click',function(e){e.preventDefault();e.stopPropagation();
      if(atime&&atime.value)post(atime.value,''); else if(ast)ast.textContent='시간을 넣어줘';});
    if(asetd)asetd.addEventListener('click',function(e){e.preventDefault();e.stopPropagation();
      var p=parseDT(adt&&adt.value);
      if(p)post(p.hhmm,p.date);
      else if(ast)ast.textContent='형식 확인 (예 06.26.04:30)';});
    aclrs.forEach(function(aclr){aclr.addEventListener('click',function(e){
      e.preventDefault();e.stopPropagation();
      if(atime)atime.value=''; if(adt)adt.value=''; post('','');});});
  }
  window.wireAlarmRow=wire;
  document.querySelectorAll('.alarm-row').forEach(wire);
})();
"""


ALARM_CSS = """
.alarm-row{display:flex;align-items:center;gap:6px;margin-top:8px;flex-wrap:wrap}
.alarm-row .alm-l{color:var(--muted);font-size:11px}
.alarm-row input{background:var(--panel);border:1px solid var(--border);
color:var(--text);border-radius:6px;padding:4px 6px;font-size:12px}
.alarm-row input.alarm-dt{width:108px}
.alarm-row button{border:0;border-radius:6px;cursor:pointer;font-size:11.5px;
padding:5px 10px;font-weight:600}
.alarm-set,.alarm-setdt{background:#6366f1;color:#fff}
.alarm-clear{background:rgba(148,163,184,.25);color:var(--muted)}
.alarm-status{font-size:11px;color:#818cf8}
"""


# ── Shared design tokens (Linear palette) ─────────────────────────────
# One definition for the three dashboards that use this look: the Q&A
# index/detail (regenerate.py), KG and Note. They carried three
# byte-identical copies of these 24 light + 24 dark tokens, which is
# the state a palette drifts out of — a colour tweaked in one file and
# not the others reads as a rendering bug rather than an edit.
#
# Deliberately NOT shared with two dashboards that look different on
# purpose: wiki_render uses a Wikipedia palette (--link,
# --link-visited, --toc-bg, serif-ish chrome) and universe_render uses
# a graph-canvas vocabulary (--ink, --sub, --lk, --node) with values
# interpolated per render. Folding either in would change a design,
# not fix a duplication.
DESIGN_TOKENS_CSS = """
:root{--bg:#f7f8f9;--panel:#ffffff;--panel-alt:#f0f1f3;--border:#e8e8ea;
--border-input:#e0e1e4;--border-soft:#eef0f2;--text:#282a30;--heading:#16171a;
--muted:#8a8f98;--accent:#5e6ad2;--accent-hover:#515dc4;--primary:#5e6ad2;
--due:#f5a623;--important:#f5a623;--memo:#2faf6a;--danger:#e5484d;
--warning-text:#92400e;
--tool-brain:#ec4899;--tool-paper:#a855f7;--tool-patent:#5e6ad2;
--tool-report:#14b8a6;--tool-web:#2faf6a;--tool-ingest:#f5a623;
--shadow:0 1px 2px rgba(0,0,0,0.03)}
[data-theme="dark"]{--bg:#0b0c0e;--panel:#141518;--panel-alt:#1c1d21;
--border:#26272b;--border-input:#2a2c31;--border-soft:#1f2024;--text:#e2e3e6;
--heading:#f7f8f8;--muted:#8a8f98;--accent:#7c84e8;--accent-hover:#9aa2f0;
--primary:#5e6ad2;
--due:#f5a623;--important:#f5a623;--memo:#3fbf7a;--danger:#f2555a;
--warning-text:#fcd34d;
--tool-brain:#f472b6;--tool-paper:#c084fc;--tool-patent:#7c84e8;
--tool-report:#2dd4bf;--tool-web:#3fbf7a;--tool-ingest:#f5a623;
--shadow:none}
"""


# Year level above the month groups (owner 2027-01-01). Wraps neighbouring month
# <details> in the browser, so the renderers and their filter JS stay as they are.
# Newest year (and any year holding an open month) starts open; a month opened by a
# search or filter opens its year. Same script as Stock's bot/year_fold.py: edit both.
# A page that adds months later calls window.__yrFold() again (links_render).
YEAR_FOLD = "<style>" + """
.yr-fold{margin:0 0 10px}
.yr-fold>summary{cursor:pointer;list-style:none;display:flex;align-items:baseline;gap:8px;
  padding:10px 4px;margin:0 0 8px;font-size:17px;font-weight:700;border-bottom:2px solid var(--border)}
.yr-fold>summary::-webkit-details-marker{display:none}
.yr-fold>summary::before{content:'\\25B8';font-size:13px;opacity:.6}
.yr-fold[open]>summary::before{content:'\\25BE'}
.yr-fold>summary .yr-n{margin-left:auto;font-size:13px;font-weight:400;opacity:.7}
""" + "</style><script>" + r"""
(function(){
  if(window.__yrFold){ window.__yrFold(); return; }
  var MONTH='details.month,.df-month,details.di-month,details.hn-month,details.cn-month,'+
    'details.archive-month,details.month-section,details.m-sec';
  var BADGE='.count,.cnt,.df-month-cnt,.g-count,.month-count,.hn-meta';
  function head(m){ return m.querySelector(':scope>summary,:scope>.df-month-hd'); }
  function yearOf(m){
    var h=head(m), t=(m.getAttribute('data-month')||'')+' '+(h?h.textContent:'');
    var r=/(20\d\d)\s*[-\/.년]\s*\d{1,2}/.exec(t); return r?r[1]:'';
  }
  function num(m){
    var h=head(m), b=h&&h.querySelector(BADGE), t=b?b.textContent:(h?h.textContent:'');
    var r=/([\d,]+)\s*(건|일|개)/.exec(t)||/\(([\d,]+)\)/.exec(t);
    return r?{n:+r[1].replace(/,/g,''),u:r[2]||'건'}:null;
  }
  function months(y){ return [].slice.call(y.children).filter(function(m){return m.matches(MONTH);}); }
  function shown(m){ return getComputedStyle(m).display!=='none'; }
  function isOpen(m){
    return m.tagName==='DETAILS'?m.open:(!m.classList.contains('collapsed')||!!m.closest('.df-searching'));
  }
  function setOpen(m,on){ if(m.tagName==='DETAILS') m.open=on; else m.classList.toggle('collapsed',!on); }
  function sync(y){
    var ms=months(y).filter(shown), any=ms.some(isOpen), n=0, u='', ok=ms.length>0;
    ms.forEach(function(m){ var c=num(m); if(c){n+=c.n;u=c.u;} else ok=false; });
    y.style.display=ms.length?'':'none';
    y.querySelector('.yr-n').textContent=ok?n.toLocaleString('en-US')+u:ms.length+'개월';
    if(any&&!y.open){ y.__auto=true; y.open=true; }
    else if(!any&&y.__auto&&y.open){ y.open=false; }
  }
  var years=[], mo=new MutationObserver(function(list){
    var hit=[];
    list.forEach(function(r){
      var e=r.target.nodeType===1?r.target:r.target.parentElement;
      var y=e&&e.closest?e.closest('.yr-fold'):null;
      if(y){ if(hit.indexOf(y)<0) hit.push(y); } else hit=years.slice();
    });
    hit.forEach(sync);
  });
  function make(parent,before,yr){
    var y=document.createElement('details'), s=document.createElement('summary');
    y.className='yr-fold'; y.setAttribute('data-year',yr);
    s.innerHTML='<span>🗂 '+yr+'년</span><span class="yr-n"></span>';
    y.appendChild(s); parent.insertBefore(y,before); years.push(y);
    y.addEventListener('toggle',function(){
      if(!y.open){                     // 사람이 접었다 — 안의 달도 접어 둬야 다음 검색이 다시 펼친다
        y.__auto=false;
        months(y).forEach(function(m){ if(isOpen(m)){ m.__yrWas=true; setOpen(m,false);} });
      }else months(y).forEach(function(m){
        if(m.__yrWas&&!y.__auto) setOpen(m,true);
        m.__yrWas=false;
      });
    });
    return y;
  }
  function scan(){
    years=years.filter(function(y){return y.isConnected;});
    var fresh=[], roots=[];
    [].slice.call(document.querySelectorAll(MONTH)).forEach(function(m){
      var p=m.parentNode, yr=yearOf(m), y;
      if(!yr||p.classList.contains('yr-fold')) return;
      y=[].slice.call(p.children).filter(function(c){
        return c.classList.contains('yr-fold')&&c.getAttribute('data-year')===yr;})[0];
      if(!y){ y=make(p,m,yr); fresh.push(y); }
      y.appendChild(m);
      mo.observe(m,{attributes:true,attributeFilter:['open','class','style']});
      if(head(m)) mo.observe(head(m),{childList:true,characterData:true,subtree:true});
      if(roots.indexOf(p)<0) roots.push(p);
    });
    fresh.forEach(function(y){
      var prev=y.previousElementSibling;
      while(prev&&!prev.classList.contains('yr-fold')) prev=prev.previousElementSibling;
      if(!prev||months(y).some(isOpen)) y.open=true;
    });
    roots.concat([document.documentElement,document.querySelector('.wrap')]).forEach(function(r){
      if(r) mo.observe(r,{attributes:true,attributeFilter:['class']});
    });
    years.forEach(sync);
  }
  window.__yrFold=scan;
  if(document.readyState==='loading') document.addEventListener('DOMContentLoaded',scan); else scan();
})();
""" + "</script>"
