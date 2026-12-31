"""🔟 텐배거 dashboard page (owner 2026-12-27).

Static shell + the collector's data/tenbagger/report.json inlined; every
number on the page is recomputed in the browser from those rows, so the
market / 저유동성 / sector filters apply to all sections at once. Rewritten
only when report.json changed. One hue only (--accent; the multiple buckets
are steps of it) — markets are told apart by the filter, not by colour.
Explanations sit in closed folds, like 🧪 Alpha (owner 2026-12-24).
"""
from __future__ import annotations

import html as _html
import json
import os
import re
from pathlib import Path

from .. import config
from . import widgets as _widgets
from ..analysis.tenbagger import MARKETS
from .alpha_render import _THEME_JS

_SIG = ""

_CSS = _widgets.DESIGN_TOKENS_CSS + """
*{box-sizing:border-box}
body{margin:0;font:15px/1.55 'Inter',-apple-system,BlinkMacSystemFont,"Segoe UI",
"Apple SD Gothic Neo","Noto Sans KR",sans-serif;background:var(--bg);
color:var(--text);-webkit-font-smoothing:antialiased;word-break:keep-all}
.layout{max-width:1180px;margin:0 auto;padding:24px 16px 80px}
header h1{margin:0 0 4px;font-size:24px;color:var(--heading)}
header .sub{color:var(--muted);font-size:13px}
a{color:var(--accent);text-decoration:none} a.nav{margin-right:10px}
.lead{margin:14px 0 0}
.note{font-size:13px;color:var(--muted);margin:6px 0 0}
.bar{position:sticky;top:0;z-index:5;background:var(--bg);display:flex;flex-wrap:wrap;
gap:8px;align-items:center;padding:12px 0}
.seg{display:inline-flex;max-width:100%;overflow-x:auto!important;border:1px solid var(--border-input);border-radius:8px;overflow:hidden}
.seg button{border:0;background:var(--panel);color:var(--text);padding:7px 11px;font:inherit;
font-size:13.5px;cursor:pointer;white-space:nowrap}
.seg button.on{background:var(--primary);color:var(--panel)}
[data-theme="dark"] .seg button.on{color:var(--heading)}
.bar label{font-size:13.5px;display:inline-flex;gap:5px;align-items:center}
.chip{border:1px solid var(--accent);background:var(--panel);color:var(--accent);
border-radius:99px;padding:4px 11px;font:inherit;font-size:13px;cursor:pointer}
input[type=search]{border:1px solid var(--border-input);background:var(--panel);
color:var(--text);border-radius:8px;padding:7px 10px;font:inherit;font-size:13.5px;
min-width:170px;flex:1 1 170px;max-width:280px}
.kpi{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:10px;margin:4px 0 0}
section,.kpi>div,details.sec{background:var(--panel);border:1px solid var(--border);
border-radius:12px;box-shadow:var(--shadow)}
.kpi>div{padding:12px 14px}
.kpi .l{font-size:12.5px;color:var(--muted)}
.kpi .v{font-size:23px;font-weight:600;color:var(--heading);line-height:1.35}
.kpi .d{font-size:12.5px;color:var(--muted)}
section{padding:16px 18px;margin:14px 0}
h2{font-size:17px;margin:0 0 10px;color:var(--heading)}
.two{display:grid;grid-template-columns:1fr 1fr;gap:14px}
.two section{margin:0} .two{margin:14px 0}
@media(max-width:860px){.two{grid-template-columns:1fr}}
.dots{display:flex;flex-wrap:wrap;gap:3px;margin:0 0 14px}
.dots i{width:10px;height:10px;border-radius:50%}
.bk{display:grid;grid-template-columns:repeat(5,1fr);gap:8px}
.bk div{font-size:13px} .bk b{display:block;font-size:20px;color:var(--heading)}
.bk i{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:5px}
.b0{background:color-mix(in srgb,var(--accent) 26%,var(--panel))}
.b1{background:color-mix(in srgb,var(--accent) 46%,var(--panel))}
.b2{background:color-mix(in srgb,var(--accent) 68%,var(--panel))}
.b3{background:var(--accent)}
.b4{background:color-mix(in srgb,var(--accent) 52%,var(--heading))}
@media(max-width:560px){.bk{grid-template-columns:repeat(2,1fr)}}
.cols{display:flex;align-items:flex-end;gap:2px;height:170px;border-bottom:1px solid var(--border)}
.cols div{flex:1;display:flex;flex-direction:column;justify-content:flex-end;align-items:center;
height:100%;min-width:0;font-size:12px;color:var(--text)}
.cols i{display:block;width:100%;max-width:24px;background:var(--accent);
border-radius:4px 4px 0 0;margin-top:3px}
.cx{display:flex;gap:2px;font-size:11.5px;color:var(--muted);margin-top:4px}
.cx span{flex:1;text-align:center;min-width:0}
[data-f],[data-w]{cursor:pointer} td.k:hover,tr.k:hover td{background:var(--panel-alt)} td[aria-pressed=true]{box-shadow:inset 0 0 0 1px var(--accent)}
#ins ul{margin:0;padding-left:18px} #ins li{margin:6px 0} #ins h3{margin:16px 0 6px;font-size:15px;color:var(--heading)}
#ins .hb td{vertical-align:top} .k:focus-visible{outline:2px solid var(--accent);border-radius:6px}
.cols .k:hover,.bk .k:hover{background:var(--panel-alt)} .cols .dim i,.bk .dim i,.dots .dim{opacity:.3}
.hb{width:100%;border-collapse:collapse;font-size:13.5px}
.hb td,.hb th{padding:5px 6px;text-align:right;white-space:nowrap}
.hb td:first-child,.hb th:first-child{text-align:left;white-space:normal}
.hb td.g{width:38%;text-align:left}
.hb td.g i{display:block;height:12px;background:var(--accent);border-radius:0 4px 4px 0}
.hb tr[data-f]{cursor:pointer} .hb tr[data-f]:hover td{background:var(--panel-alt)}
th{color:var(--muted);font-weight:500;font-size:12px}
.hb tr+tr td{border-top:1px solid var(--border-soft)}
.tw{overflow-x:auto}
table.list{border-collapse:collapse;width:100%;font-size:13.5px}
table.list td,table.list th{padding:7px 8px;border-bottom:1px solid var(--border-soft);
text-align:right;white-space:nowrap}
table.list .n{text-align:left;white-space:normal;min-width:130px}
table.list .w{text-align:left;white-space:normal;min-width:90px;max-width:170px}
table.list th button{all:unset;cursor:pointer} table.list th button:focus-visible{outline:2px solid var(--accent)}
table.list th[aria-sort] button{color:var(--heading);font-weight:600}
tr.r{cursor:pointer} tr.r:hover td{background:var(--panel-alt)}
.n b{color:var(--heading);font-weight:600} .n small,.w small{display:block;color:var(--muted);font-size:12px}
.tag{font-size:11.5px;border:1px solid var(--border);border-radius:5px;padding:0 5px;color:var(--muted);
white-space:nowrap}
tr.x td{background:var(--panel-alt);text-align:left!important;white-space:normal!important}
.dt{display:grid;grid-template-columns:minmax(280px,1.3fr) 1fr;gap:18px;padding:6px 2px}
@media(max-width:760px){.dt{grid-template-columns:minmax(0,1fr);max-width:calc(100vw - 72px)}}
.dt p{margin:0 0 8px} .dt dl{display:grid;grid-template-columns:auto 1fr;gap:3px 12px;margin:0;font-size:13px}
.dt dt{color:var(--muted)} .dt dd{margin:0}
svg text{fill:var(--muted);font-size:11px} svg .hv{fill:var(--heading)}
details.sec{padding:0 18px;margin:10px 0} details.sec[open]{padding-bottom:16px}
details.sec>summary{padding:13px 0;cursor:pointer;font-weight:600;color:var(--heading)}
details.sec summary span{font-weight:400;font-size:12.5px;color:var(--muted);margin-left:8px}
details.sec li{margin:5px 0}
.btn{border:1px solid var(--border-input);background:var(--panel);color:var(--text);
border-radius:8px;padding:7px 14px;font:inherit;font-size:13.5px;cursor:pointer}
.head{display:flex;justify-content:space-between;gap:10px;align-items:center;flex-wrap:wrap}
.warn{border-left:3px solid var(--due);padding:6px 12px;background:var(--panel-alt);
border-radius:0 8px 8px 0;font-size:13.5px;margin:12px 0 0}
#flow .fr{display:grid;grid-template-columns:minmax(110px,190px) 1fr;gap:10px;align-items:center;
font-size:13px;padding:3px 0;cursor:pointer} #flow .fr:hover{background:var(--panel-alt)}
#flow .fr.h{cursor:default;background:none;color:var(--muted);font-size:11.5px}
#flow .tk{position:relative;height:16px} #flow .tk i{position:absolute;top:4px;height:8px;border-radius:4px;background:var(--accent)}
#flow .tk u{position:absolute;top:7px;height:2px;background:color-mix(in srgb,var(--accent) 46%,var(--panel))}
#flow .tk span{position:absolute;transform:translateX(-50%)}
.lk{display:flex;flex-wrap:wrap;gap:6px;margin:4px 0 10px}
#nations td{white-space:normal} #flowbox{scroll-margin-top:120px}
@media(max-width:560px){#flow .fr{grid-template-columns:112px 1fr}#flow .tk .o{display:none}
.lk{max-width:calc(100vw - 84px)}#nations td:first-child{min-width:92px}}
#tip{position:fixed;pointer-events:none;background:var(--panel);border:1px solid var(--border);
border-radius:8px;padding:5px 9px;font-size:12.5px;box-shadow:var(--shadow);display:none;z-index:9}
"""

_JS = r"""
(function(){
var D=JSON.parse(document.getElementById('data').textContent);
var MK=D.mk,MS=Object.keys(MK).filter(function(m){return D.count[m]&&D.count[m].list});
var R=D.rows,st={mk:'',thin:true,sec:'',ind:'',drv:'',th:'',b:'',yr:'',du:'',of:'',sp:'',cb:'',val:'',blip:true,iss:true,q:'',sort:'x',dir:-1,n:50,open:''};
var $=function(i){return document.getElementById(i)};
// Windows has no flag glyphs and shows "us" instead: use the name there
var FG=(function(){try{var c=document.createElement('canvas').getContext('2d',{willReadFrequently:true});c.font='20px sans-serif';c.fillText('🇺🇸',0,22);
var p=c.getImageData(0,0,40,30).data;for(var i=0;i<p.length;i+=4)if(p[i+3]&&(p[i]!==p[i+1]||p[i+1]!==p[i+2]))return true}catch(e){return true}return false})();
if(!FG)document.querySelectorAll('[data-m]').forEach(function(b){if(b.dataset.m)b.textContent=MK[b.dataset.m].n});
function mkn(m){return (FG?MK[m].f+' ':'')+MK[m].n}
function esc(s){return String(s==null?'':s).replace(/[&<>"']/g,function(c){
return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]})}
function med(a){a=a.filter(function(v){return v!=null}).sort(function(x,y){return x-y});
var n=a.length;return n?(n%2?a[(n-1)/2]:(a[n/2-1]+a[n/2])/2):null}
function num(v){return v.toLocaleString('ko-KR')}
function pct(v,s){if(v==null)return '–';var p=Math.round(v*100);return (s&&p>0?'+':p<0?'−':'')+Math.abs(p)+'%'}
function X(v){return v==null?'–':(v>=100?v.toFixed(0):v>=10?v.toFixed(1):v.toFixed(2)).replace(/\.0+$/,'')+'배'}
function mon(m){return m==null?'–':m<24?Math.round(m)+'개월':(m/12).toFixed(1)+'년'}
function cash(v,mk,fc){if(v==null)return '–';var a=Math.abs(v),g=v<0?'−':'';if(fc)return g+num(Math.round(a/1e8))+'억 '+esc(fc);
if(mk==='US')return g+(a>=1e12?'$'+(a/1e12).toFixed(2)+'T':a>=1e9?'$'+(a/1e9).toFixed(1)+'B':'$'+(a/1e6).toFixed(0)+'M');
var c=MK[mk].won;return g+(a>=1e12?(a/1e12).toFixed(1)+'조'+c:num(Math.round(a/1e8))+'억'+c)}
var BK=[[10,'10배 이상','20배 미만'],[20,'20배 이상','30배 미만'],[30,'30배 이상','50배 미만'],
[50,'50배 이상','100배 미만'],[100,'100배 이상','']];
function bk(x){return x>=100?4:x>=50?3:x>=30?2:x>=20?1:0}
function base(f){var n=0;for(var k in D.base){var p=k.split('|');
if((!st.mk||p[0]===st.mk)&&f(p))n+=D.base[k]}return n}
var DU=[[6,'6개월 이내'],[12,'~1년'],[24,'~2년'],[36,'~3년'],[60,'~5년'],[999,'5년 넘게']];
function du(m){for(var i=0;i<DU.length-1;i++)if(m<=DU[i][0])break;return i}
var OF=[[-.1,'고점 근처 (−10% 이내)'],[-.3,'−10~30%'],[-.5,'−30~50%'],[-.7,'−50~70%'],[-.9,'−70~90%'],[-9,'−90% 넘게']];
function of(v){for(var i=0;i<OF.length-1;i++)if(v>=OF[i][0])break;return i}
var SP=['1년 이내 달성','1~3년 만에 달성','3년 넘게 걸림'];function sp(m){return m<=12?0:m<=36?1:2}
function cb(r){if(!r.cap0)return '';for(var i=0;i<4;i++)if(r.cap0<CB[r.mk][i][0])return r.mk+i}
var FW=[['m1','1개월'],['m3','3개월'],['m6','6개월'],['m12','1년'],['m24','2년']];
var FK=['th','sec','ind','drv','b','yr','du','of','sp','cb'];
function lab(k){var v=st[k];return k==='b'?BK[v][1]+(BK[v][2]?' '+BK[v][2]:''):k==='yr'?v+'년에 달성':k==='du'?'걸린 기간 '+DU[v][1]:k==='of'?'고점 대비 '+OF[v][1]:k==='sp'?SP[v]:k==='cb'?'저점 시총 '+CB[v.slice(0,2)][v[2]][1]:v}
function plain(){return !st.drv&&!st.th&&!st.b&&!st.yr&&!st.du&&!st.of&&!st.sp&&!st.cb&&!st.q&&st.thin&&st.blip&&st.iss}
// skip = leave that one filter out, so its own chart keeps the other bars
function rows(all,skip){var q=st.q.toLowerCase();return R.filter(function(r){
return (all||!st.mk||r.mk===st.mk)&&(skip==='th'||!st.th||(r.th||[]).indexOf(st.th)>=0)
&&(skip==='b'||!st.b||bk(r.x)===+st.b)&&(skip==='yr'||!st.yr||r.ach.slice(0,4)===st.yr)&&(skip==='du'||!st.du||du(r.mo)===+st.du)&&(skip==='of'||!st.of||of(r.off)===+st.of)&&(skip==='sp'||!st.sp||sp(r.mo)===+st.sp)&&(skip==='cb'||!st.cb||cb(r)===st.cb)&&(st.thin||!r.thin)&&(st.blip||!r.blip)&&(st.iss||!(r.sl>=1.5))&&(!st.sec||r.sec===st.sec)&&(!st.ind||r.ind===st.ind)
&&(!st.drv||r.d===st.drv||r.cat===st.drv)&&(!q||(r.nm+' '+r.s+' '+r.ind+' '+(r.th||[]).join(' ')).toLowerCase().indexOf(q)>=0)})}
function group(a,k){var m={};a.forEach(function(r){var v=r[k];if(v)(m[v]=m[v]||[]).push(r)});return m}
function fwd(a,k){var v=a.map(function(r){return r[k]}).filter(function(x){return x!=null});
return {n:v.length,m:med(v),up:v.length?v.filter(function(x){return x>0}).length/v.length:null}}
function hit(k,v,n){return n?" class='k"+(st[k]&&st[k]!==v?' dim':'')+"' tabindex='0' role='button' aria-pressed='"+(st[k]===v)+"' data-f='"+k+"' data-v='"+v+"'":''}
function cols(id,L,V,k,I){var t=Math.max.apply(null,V.concat([1])),s=V.reduce(function(a,b){return a+b},0)||1;
$(id).innerHTML="<div class='cols'>"+V.map(function(v,i){return "<div"+hit(k,I[i],v)+" data-t='"+esc(L[i])+' · '+num(v)+'개 ('+
pct(v/s)+")'>"+(v||'')+"<i style='height:"+(v/t*140)+"px'></i></div>"}).join('')+
"</div><div class='cx'>"+L.map(function(l,i){return '<span'+(V[i]?" data-f='"+k+"' data-v='"+I[i]+"'":'')+'>'+(st[k]===I[i]?'<b>'+esc(l)+' ✓</b>':esc(l))+'</span>'}).join('')+'</div>'}
function kpis(a){var n=a.length,m12=fwd(a,'m12'),ex=fwd(a,'ex'),b=base(function(p){
return (!st.sec||p[1]===st.sec)&&(!st.ind||p[2]===st.ind)});
var still=a.filter(function(r){return r.now>=10}).length,pl=plain();
var K=[['텐배거',num(n)+'개',pl&&b?num(b)+'종목 중 '+(n/b*100).toFixed(1)+'%':'현재 필터 기준'],
['저점에서 10배까지',mon(med(a.map(function(r){return r.mo}))),'중앙값'],
['지금도 10배 이상',n?pct(still/n):'–',num(still)+'개'],
['달성 1년 뒤 주가',pct(m12.m,1),'중앙값 · 지수 대비 '+(ex.m==null?'–':(ex.m>0?'+':ex.m<0?'−':'')+Math.abs(ex.m*100).toFixed(0)+'%p')+' · '+num(m12.n)+'개'],
['달성 후 1년 안 최대 하락',pct(med(a.map(function(r){return r.dd}))),'고점 대비, 중앙값'],
['지금 고점 대비',pct(med(a.map(function(r){return r.off})),1),'중앙값 · 반토막 이하 '+num(a.filter(function(r){return r.off<=-.5}).length)+'개']];
$('kpi').innerHTML=K.map(function(k){return "<div><div class='l'>"+k[0]+"</div><div class='v'>"+k[1]+
"</div><div class='d'>"+k[2]+'</div></div>'}).join('')}
function dots(a){var c=[0,0,0,0,0],u=Math.ceil(a.length/700)||1;a.forEach(function(r){c[bk(r.x)]++});
$('dotn').textContent=u>1?'점 하나 = '+u+'개 · 누르면 종목이 나온다':'점 하나 = 1개 · 누르면 종목이 나온다';
$('dots').innerHTML=c.map(function(n,i){return new Array(Math.ceil(n/u)+1).join("<i class='b"+i+(st.b&&+st.b!==i?' dim':'')+"' data-f='b' data-v='"+i+"'></i>")}).join('');
$('bk').innerHTML=BK.map(function(b,i){return '<div'+hit('b',String(i),c[i])+"><i class='b"+i+"'></i>"+b[1]+(b[2]?' '+b[2]:'')+'<b>'+num(c[i])+'개'+(+st.b===i&&st.b?' ✓':'')+'</b></div>'}).join('')}
function years(a){var m={};a.forEach(function(r){var y=r.ach.slice(0,4);m[y]=(m[y]||0)+1});
var y1=+D.at.slice(0,4),L=[];for(var y=y1-10;y<=y1;y++)L.push(y);
cols('years',L.map(function(y){return "'"+String(y).slice(2)}),L.map(function(y){return m[y]||0}),'yr',L.map(String))}
function dur(a){var c=DU.map(function(){return 0});a.forEach(function(r){c[du(r.mo)]++});
cols('dur',DU.map(function(d){return d[1]}),c,'du',DU.map(function(d,i){return String(i)}))}
function offs(a){var c=OF.map(function(){return 0});a.forEach(function(r){c[of(r.off)]++});
cols('off',['10% 이내','10~30%','30~50%','50~70%','70~90%','90% 넘게'],c,'of',OF.map(function(o,i){return String(i)}))}
// ── 패턴: 1년 뒤 성과(지수 대비)를 두 무리로 갈라 비교. z = 순위합 검정
function ranks(x,y){var v=x.map(function(k){return [k,0]}).concat(y.map(function(k){return [k,1]})).sort(function(p,q){return p[0]-q[0]}),n=v.length,s=0,t=0;
for(var i=0;i<n;){var j=i;while(j<n&&v[j][0]===v[i][0])j++;for(var k=i;k<j;k++)if(!v[k][1])s+=(i+j+1)/2;t+=Math.pow(j-i,3)-(j-i);i=j}
var a=x.length,b=y.length,sd=Math.sqrt(a*b/12*(n+1-t/(n*(n-1))));return sd?(s-a*(n+1)/2)/sd:0}
function insight(a){var n=a.length,h=[];if(n<30){$('ins').innerHTML="<p class='note'>종목이 30개보다 적어 패턴을 말하기 어렵다. 필터를 줄이면 나온다.</p>";return}
function sh(f){return pct(a.filter(f).length/n)}
var q={};a.forEach(function(r){var k=r.lo.slice(0,4)+'년 '+Math.ceil(+r.lo.slice(5,7)/3)+'분기';q[k]=(q[k]||0)+1});
var T=Object.keys(q).sort(function(x,y){return q[y]-q[x]}).slice(0,3),tn=T.reduce(function(s,k){return s+q[k]},0);
h.push('<b>저점은 몰려서 나온다.</b> '+pct(tn/n)+'가 세 분기('+T.join(', ')+')에 바닥을 찍었다. 10년은 약 40분기라, 고르게 나왔다면 8%쯤이다.');
var d=a.filter(function(r){return r.dip!=null});if(d.length>=30)h.push('<b>10배까지 가는 길도 험하다.</b> 저점에서 10배가 되기 전에 중간 고점 대비 '+pct(med(d.map(function(r){return r.dip})),1)+'(중앙값)까지 밀렸고, '+
pct(d.filter(function(r){return r.dip<=-.3}).length/d.length)+'는 한 번 이상 30% 넘게 빠졌다.');
h.push('<b>10배 다음.</b> '+sh(function(r){return r.x>=20})+'는 20배, '+sh(function(r){return r.x>=50})+'는 50배까지 갔다. 지금은 '+sh(function(r){return r.off<=-.5})+'가 고점의 절반 아래다.');
if(plain()){var g=group(a,'ind'),av=n/base(function(){return 1}),L=Object.keys(g).map(function(k){var b=base(function(p){return p[2]===k});return {k:k,n:g[k].length,b:b,r:g[k].length/b/av}}).filter(function(o){return o.b>=30&&o.n>=8&&o.r>=1.5}).sort(function(x,y){return y.r-x.r}).slice(0,5);
if(L.length)h.push('<b>잘 나오는 산업.</b> 같은 산업 안에서 텐배거가 된 비율이 평균('+(av*100).toFixed(1)+'%)보다 높은 곳: '+L.map(function(o){return "<button class='chip' data-f='ind' data-v='"+esc(o.k)+"'>"+esc(o.k)+' '+(o.n/o.b*100).toFixed(0)+'%</button>'}).join(' '))}
var big=function(r){var c=cb(r);return c?+c[2]>=2:null},F=[['실적','이익이 받쳐 준 상승 (이익 성장·흑자 전환)','기대로 오른 상승 (기대·재평가)',function(r){return r.d==='이익 성장'||r.d==='흑자 전환'?1:r.d==='기대·재평가'?0:null}],
['매출','10배까지 매출이 2배 이상','매출이 2배 미만',function(r){return r.rx==null?null:r.rx>=2?1:0}],
['속도','3년 넘게 걸림','1년 안에 달성',function(r){return r.mo>36?1:r.mo<=12?0:null}],
['크기','저점 때 큰 회사 (위 두 구간)','저점 때 작은 회사 (아래 두 구간)',function(r){var b=big(r);return b==null?null:b?1:0}],
['거래','거래가 활발','저유동성',function(r){return r.thin?0:1}],
['중간 하락','중간에 30% 넘게 밀린 적 있음','없음',function(r){return r.dip==null?null:r.dip<=-.3?1:0}]];
var y=a.filter(function(r){return r.ex!=null}),W=F.map(function(f){var x=[],z=[];y.forEach(function(r){var k=f[3](r);if(k===1)x.push(r.ex);else if(k===0)z.push(r.ex)});
if(x.length<20||z.length<20)return '';var s=ranks(x,z),up=function(v){return v.filter(function(e){return e>0}).length/v.length},c=function(v){var m=med(v);return '<td><b>'+(m>0?'+':m<0?'−':'')+Math.abs(m*100).toFixed(0)+"%p</b><br><span class='note'>이긴 비율 "+pct(up(v))+' · '+num(v.length)+'개</span></td>'};
return '<tr><td>'+f[1]+"<br><span class='note'>비교: "+f[2]+'</span></td>'+c(x)+c(z)+'<td>'+(Math.abs(s)>=2.6?'<b>'+(s>0?'앞이 나음':'뒤가 나음')+'</b>':"<span class='note'>차이 불분명</span>")+'</td></tr>'}).join('');
$('ins').innerHTML='<ul>'+h.map(function(x){return '<li>'+x+'</li>'}).join('')+'</ul>'+(W?"<h3>10배가 된 뒤 1년, 어떤 종목이 지수를 이겼나</h3><div class='tw'><table class='hb'><thead><tr><th>나눈 기준</th><th>앞 무리</th><th>비교 무리</th><th>판정</th></tr></thead><tbody>"+W+"</tbody></table></div><p class='note'>달성 1년 뒤 수익률에서 그 나라 지수 수익률을 뺀 값의 중앙값. 우연으로 이만한 차이가 날 확률이 1% 미만일 때만 낫다고 적는다. "+
'같은 시기에 오른 종목이 많아 실제 확실성은 이보다 낮고, 상장폐지된 회사가 빠져 있어 전체 수치는 실제보다 좋다. 원인을 증명하는 것은 아니다.</p>':'')}
var full={};
function rank(id,a,key,pi,lim,min){var g=group(a,key),pl=plain(),L=Object.keys(g).map(function(k){
var b=base(function(p){return p[pi]===k&&(pi===1||!st.sec||p[1]===st.sec)});return {k:k,n:g[k].length,b:b,a:g[k]}});
L.sort(function(x,y){return y.n-x.n});var t=L.length?L[0].n:1,all=L.length;if(!full[id])L=L.slice(0,lim);
$(id).innerHTML="<table class='hb'><thead><tr><th>"+(pi===1?'업종':'산업')+"</th><th></th><th>개수</th><th>비율</th><th>달성까지</th><th>1년 뒤</th></tr></thead><tbody>"+
L.map(function(o){return "<tr data-f='"+key+"' data-v='"+esc(o.k)+"'><td>"+esc(o.k)+"</td><td class='g'><i style='width:"+
(o.n/t*100)+"%'></i></td><td>"+num(o.n)+"</td><td>"+(pl&&o.b>=min?(o.n/o.b*100).toFixed(1)+'%':'–')+"</td><td>"+
mon(med(o.a.map(function(r){return r.mo})))+"</td><td>"+pct(fwd(o.a,'m12').m,1)+"</td></tr>"}).join('')+
"</tbody></table>"+(all>lim?"<p class='note'>"+(full[id]?'전체 '+all+'개':'많은 순 '+L.length+'개 (전체 '+all+'개)')+" <button type='button' class='chip' data-all='"+id+"' aria-expanded='"+!!full[id]+"'>"+(full[id]?'접기':'전체 '+all+'개 펼치기')+'</button></p>':'')}
var DO=['이익 성장','흑자 전환','매출 성장','기대·재평가','실적 자료 없음'];
function drv(id,a,key,order){var g=group(a,key),n=a.length||1,L=(order||Object.keys(g)).filter(function(k){return g[k]});
if(!order)L.sort(function(x,y){return g[y].length-g[x].length});
$(id).innerHTML=L.length?"<div class='tw'><table class='hb'><thead><tr><th>유형</th><th>개수</th><th>달성까지</th><th>1년 뒤</th><th>지금도 10배</th></tr></thead><tbody>"+
L.map(function(k){var x=g[k];return "<tr data-f='d' data-v='"+esc(k)+"'><td>"+esc(k)+'</td><td>'+num(x.length)+'</td><td>'+
mon(med(x.map(function(r){return r.mo})))+'</td><td>'+pct(fwd(x,'m12').m,1)+'</td><td>'+
pct(x.filter(function(r){return r.now>=10}).length/x.length)+'</td></tr>'}).join('')+'</tbody></table></div>'
:"<p class='note'>아직 없음. 주가와 실적 수집이 끝난 뒤 10분에 12개씩 채워진다.</p>"}
function after(a){var G=[['전체',a,'']].concat(SP.map(function(n,i){return [n,a.filter(function(r){return sp(r.mo)===i}),String(i)]}));
$('after').innerHTML="<div class='tw'><table class='hb'><thead><tr><th>달성 속도</th>"+FW.map(function(h){return '<th>'+h[1]+' 뒤</th>'}).join('')+
'</tr></thead><tbody>'+G.map(function(g){return '<tr><td>'+(g[2]&&st.sp===g[2]?'<b>'+g[0]+' ✓</b>':g[0])+'</td>'+FW.map(function(h){var f=fwd(g[1],h[0]);
return f.n?"<td class='k' tabindex='0' role='button' aria-pressed='"+(st.val===h[0]&&st.sp===g[2])+"' data-w='"+h[0]+"' data-v='"+g[2]+"'>"+(f.n<5?"<span class='note'>표본 부족 · "+f.n+'개</span>':'<b>'+pct(f.m,1)+"</b><br><span class='note'>오른 비율 "+pct(f.up)+' · '+num(f.n)+'개</span>')+'</td>':"<td><span class='note'>없음</span></td>"}).join('')+'</tr>'}).join('')+'</tbody></table></div>'}
var CB={US:[[3e8,'$3억 미만'],[2e9,'$3억~20억'],[1e10,'$20억~100억'],[1e99,'$100억 이상']],
KR:[[1e11,'1천억원 미만'],[5e11,'1천억~5천억'],[2e12,'5천억~2조'],[1e99,'2조원 이상']],
JP:[[3e10,'300억엔 미만'],[3e11,'300억~3천억'],[1.5e12,'3천억~1.5조'],[1e99,'1.5조엔 이상']],
TW:[[1e10,'100억 대만달러 미만'],[6e10,'100억~600억'],[3e11,'600억~3천억'],[1e99,'3천억 이상']],
CN:[[2e9,'20억위안 미만'],[1.5e10,'20억~150억'],[7e10,'150억~700억'],[1e99,'700억위안 이상']],
HK:[[2e9,'20억 홍콩달러 미만'],[1.5e10,'20억~150억'],[8e10,'150억~800억'],[1e99,'800억 이상']]};
function caps(a){var h='';MS.forEach(function(mk){if(st.mk&&st.mk!==mk)return;
var x=a.filter(function(r){return r.mk===mk&&r.cap0}),c=[0,0,0,0];x.forEach(function(r){c[+cb(r)[2]]++});
var t=Math.max.apply(null,c.concat([1]));h+="<table class='hb'><thead><tr><th>"+mkn(mk)+"</th><th></th><th>개수</th></tr></thead><tbody>"+
c.map(function(n,i){return '<tr'+(n?" data-f='cb' data-v='"+mk+i+"' class='k' tabindex='0' role='button'":'')+'><td>'+(st.cb===mk+i?'<b>'+CB[mk][i][1]+' ✓</b>':CB[mk][i][1])+"</td><td class='g'><i style='width:"+(n/t*100)+"%'></i></td><td>"+num(n)+'</td></tr>'}).join('')+'</tbody></table>'});$('caps').innerHTML=h}
var C=[['nm','기업','n'],['ind','산업','w'],['lo','저점'],['ach','10배 달성'],['mo','걸린 기간'],['x','최고'],['now','지금'],
['m1','1개월 뒤'],['m3','3개월 뒤'],['m6','6개월 뒤'],['m12','1년 뒤'],['off','고점 대비'],['d','실적 유형','w'],['cat','이유 분류','w']];
function list(a){var k=st.sort,d=st.dir;a=a.slice().sort(function(p,q){var u=p[k],v=q[k];if(u==null)return v==null?0:1;if(v==null)return -1;
return (typeof u==='string'?u.localeCompare(v,'ko'):u-v)*d});
$('cnt').textContent=num(a.length)+'개';
$('list').innerHTML='<thead><tr>'+C.map(function(c){return "<th class='"+(c[2]||'')+"'"+(k===c[0]?" aria-sort='"+(d>0?'ascending':'descending')+"'":'')+
"><button data-s='"+c[0]+"'>"+c[1]+(k===c[0]?(d>0?' ▲':' ▼'):'')+'</button></th>'}).join('')+'</tr></thead><tbody>'+
a.slice(0,st.n).map(function(r){return "<tr class='r' tabindex='0' data-o='"+esc(r.s)+"'><td class='n'><b>"+esc(r.nm)+'</b> '+(r.thin?"<span class='tag'>저유동성</span> ":'')+(r.blip?"<span class='tag' data-t='10배 위에 머문 기간이 4주도 안 된다'>반짝</span> ":'')+(r.sl>=1.5?"<span class='tag' data-t='저점에서 10배까지 가는 동안 주식 수가 "+more(r.sl)+" 늘었다(분할·무상증자 제외)'>증자 많음</span> ":'')+fls(r).map(function(k){return "<span class='tag' data-t='"+FL[k][1]+"'>"+FL[k][0]+'</span>'}).join(' ')+
'<small>'+flag(r)+esc(r.s)+"</small></td><td class='w'>"+esc(r.ind)+'<small>'+esc(r.sec)+'</small></td><td>'+r.lo.slice(0,7)+'</td><td>'+r.ach.slice(0,7)+
'</td><td>'+mon(r.mo)+'</td><td><b>'+X(r.x)+'</b></td><td>'+X(r.now)+'</td><td>'+['m1','m3','m6','m12','off'].map(function(k){return pct(r[k],1)}).join('</td><td>')+
"</td><td class='w'>"+esc(r.d)+"</td><td class='w'>"+esc(r.cat||'–')+'</td></tr>'+(st.open===r.s?"<tr class='x'><td colspan='"+C.length+"'>"+detail(r)+'</td></tr>':'')}).join('')+'</tbody>';
$('more').style.display=a.length>st.n?'':'none'}
var mc=document.createElement('canvas').getContext('2d');function tw(s){mc.font='11px '+getComputedStyle(document.body).fontFamily;return mc.measureText(s).width+1}
function chart(r){var W=560,H=230,l=40,rt=14,t=22,b=22,n=r.ln.length,T=r.lt[n-1]||1,hi=Math.log(Math.max.apply(null,r.ln)*1.15),lo=Math.log(Math.min.apply(null,r.ln)*.55);
function x(v){return l+v/T*(W-l-rt)}function y(v){return t+(hi-Math.log(v))/(hi-lo)*(H-t-b)}
var g='';[.1,1,10,100,1000,10000].forEach(function(v){var q=Math.log(v);if(q>lo&&q<hi)g+="<line x1='"+l+"' x2='"+(W-rt)+"' y1='"+y(v)+"' y2='"+y(v)+"' stroke='var(--border)'"+(v===10?" stroke-dasharray='6 4' stroke-width='1.5'":'')+"/><text x='"+(l-9)+"' y='"+(y(v)+4)+"' text-anchor='end'>"+(v>=1e4?v/1e4+'만':v>=1e3?v/1e3+'천':v)+'배</text>'});
var t0=Date.parse(r.l0),y0=+r.l0.slice(0,4),y1=y0+Math.ceil(T/365)+1,sp=T>1500?2:1;for(var Y=y0+1;Y<=y1;Y+=sp){var dd=(Date.parse(Y+'-01-01')-t0)/864e5;if(dd<T&&x(dd)<W-24)g+="<text x='"+x(dd)+"' y='"+(H-5)+"' text-anchor='middle'>"+Y+'</text>'}
var p='';for(var i=0;i<n;i++)p+=(i?'L':'M')+x(r.lt[i]).toFixed(1)+','+y(r.ln[i]).toFixed(1);
function at(d){var v=(Date.parse(d)-t0)/864e5,j=0;for(var i=0;i<n;i++)if(Math.abs(r.lt[i]-v)<Math.abs(r.lt[j]-v))j=i;return [x(r.lt[j]),y(r.ln[j])]}
/* 글자 자리: 위·아래·왼쪽·오른쪽 가운데 다른 글자·점·선과 가장 덜 겹치는 곳. 10배와 최고가 거의 같은 점이면 한 이름으로 */
var A=at(r.ach),K=at(r.pk),same=r.pk===r.ach,one=same||Math.abs(A[0]-K[0])+Math.abs(A[1]-K[1])<26,top='최고 '+X(r.x);
var P=[[K,one?(X(r.x)==='10배'?'10배(최고)':'10배 → '+top):top,1],[at(r.lo),'저점',0]];if(!one)P.push([A,'10배',1]);
var dots=P.map(function(q){return q[0]}).concat([A]),put=[];
P.forEach(function(q){var w=tw(q[1]),X0=q[0][0],Y=q[0][1],best=null;
[[X0-w/2,q[2]?Y-9:Y+18],[X0-w-9,Y+4],[X0+9,Y+4],[X0-w-5,Y-8],[X0+5,Y-8],[X0-w-5,Y+17],[X0+5,Y+17],[X0-w/2,q[2]?Y+18:Y-9]].forEach(function(c,i){
var L=Math.min(Math.max(c[0],l+3),W-w-2),B={a:L,b:L+w,c:c[1]-10,d:c[1]+3},s=i+Math.abs(L-c[0])*2+(B.c<0||B.d>H-b+2?300:0);
put.forEach(function(o){if(B.a<o.b+4&&B.b>o.a-4&&B.c<o.d+1&&B.d>o.c-1)s+=1000});
dots.forEach(function(o){if(o[0]>B.a-6&&o[0]<B.b+6&&o[1]>B.c-6&&o[1]<B.d+6)s+=200});
for(var i2=1;i2<n;i2++){var ax=x(r.lt[i2-1]),ay=y(r.ln[i2-1]),bx=x(r.lt[i2]),by=y(r.ln[i2]);if(bx<B.a||ax>B.b)continue;
for(var f=0;f<=1;f+=.25){var fx=ax+(bx-ax)*f,fy=ay+(by-ay)*f;if(fx>B.a-1&&fx<B.b+1&&fy>B.c-1&&fy<B.d+1){s+=12;break}}}
if(!best||s<best.s)best={s:s,x:L,y:c[1],a:B.a,b:B.b,c:B.c,d:B.d}});
put.push(best);q[3]=best});
function dot(q){return "<circle cx='"+q[0]+"' cy='"+q[1]+"' r='4.5' fill='var(--accent)' stroke='var(--panel-alt)' stroke-width='2'/>"}
return "<svg class='ch' data-o='"+esc(r.s)+"' viewBox='0 0 "+W+' '+H+"' width='100%' role='img' aria-label='저점을 1로 둔 주가 배수, 로그 눈금'>"+g+"<path d='"+p+"' fill='none' stroke='var(--accent)' stroke-width='2' stroke-linejoin='round'/>"+
dot(at(r.lo))+dot(A)+(same?'':dot(K))+P.map(function(q){return "<text class='hv' x='"+q[3].x.toFixed(1)+"' y='"+q[3].y.toFixed(1)+"'>"+q[1]+'</text>'}).join('')+"<g class='cur' style='display:none'><line y1='"+t+"' y2='"+(H-b)+"' stroke='var(--muted)' stroke-dasharray='2 3'/><circle r='3.5' fill='var(--heading)'/></g></svg><div class='note'>저점을 1배로 둔 주봉 종가(로그 눈금)</div>"}
function more(v){return v>=3?X(v)+'로':Math.round((v-1)*100)+'%'}
function chg(v){return Math.abs(v-1)<.005?'그대로':v>=3?X(v):pct(v-1,1)}
function detail(r){var L=[];function add(a,b){L.push('<dt>'+a+'</dt><dd>'+b+'</dd>')}
add('저점 → 10배',r.lo+' → '+r.ach+' ('+mon(r.mo)+')');add('최고',X(r.x)+' ('+r.pk+')');add('지금',X(r.now)+' (고점 대비 '+pct(r.off,1)+')');
add('10배 달성 뒤',FW.map(function(f){return f[1]+' '+pct(r[f[0]],1)}).join(' · '));
if(r.dip!=null)add('10배 가는 길','가장 크게 밀린 폭 '+pct(r.dip,1)+' · 10배 위에 머문 기간 '+num(r.hold)+'주');
add('시가총액',r.cap0?[['저점',r.cap0],['10배',r.cap0*r.ax*(r.sl||1)],['고점',r.cap0*r.x*(r.sp||1)],['지금',r.cap]].map(function(c){return c[0]+' '+cash(c[1],r.mk)}).join(' → ')+" <span class='note'>"+(r.sn?'그때 주식 수로 계산':'추정: 그때 주식 수를 몰라 지금 주식 수로 계산')+'</span>':'지금 '+cash(r.cap,r.mk));
if(r.sn){add('주식 수 변화','저점 → 10배 '+chg(r.sl)+' · 저점 → 지금 '+chg(r.sn)+" <span class='note'>분할·무상증자는 뺌</span>");add('시총 기준 최고',X(r.x*r.sp)+" <span class='note'>주가 "+X(r.x)+' × 주식 수 '+X(r.sp)+'</span>')}
if(r.li)add('정식 상장',r.li+' <span class="note">그 전 장외 가격은 뺌</span>');
var gx=function(a,b){return a>0&&b>0?' · 저점 때의 '+X(b/a):''};
/* 저점 → 10배 → 최고 → 지금. 최고 때와 지금이 같은 기간이면 한 번만 적는다 */
function flow(k,y,g){var P=[],same=r.py&&r.py===r.cy,yr=function(v){return y?' ('+esc(v)+')':''},m=function(v){return r.by&&g?gx(r[k+0],v):''};
if(r.by){P.push('저점 때 '+cash(r[k+0],r.mk,r.fc)+yr(r.by));P.push('10배 때 '+cash(r[k+1],r.mk,r.fc)+yr(r.ey)+(r[k==='r'?'rx':'nx']?' · '+X(r[k==='r'?'rx':'nx']):''))}
if(r.py)P.push('최고 때'+(same?'·지금 ':' ')+cash(r[k+2],r.mk,r.fc)+yr(r.py)+m(r[k+2]));
if(r.cy&&!same)P.push('<b>지금 '+cash(r[k+3],r.mk,r.fc)+'</b>'+yr(r.cy)+m(r[k+3]));return P.join(' → ')}
if(r.by||r.py||r.cy){add('매출',flow('r',1,r.rx));add('순이익',flow('n',0,1))}
if(r.n>1)add('10배 상승 횟수','10년 안에 '+r.n+'번 (가장 큰 것만 표시)');
if((r.acts||[]).length)add('상승 중 공시',r.acts.slice(0,8).map(esc).join(' · ')+(r.acts.length>8?' 외 '+(r.acts.length-8)+'건':''));
fls(r).forEach(function(k){add(FL[k][0],FL[k][1])});
add('우리 자료',r.kb?'최근 90일 언급 '+num(r.kb)+'건':'최근 90일 언급 없음');
return "<div class='dt'><div>"+chart(r)+"</div><div><p><b>"+esc(r.d)+'</b>'+(r.cat?' · '+esc(r.cat):'')+'</p><p>'+
(r.why?esc(r.why)+" <span class='tag'>"+esc(r.ai||'클로드')+" 의견</span>":"<span class='note'>이유 설명은 아직 없음</span>")+'</p><dl>'+L.join('')+
"</dl><p class='note'><a href='"+url(r)+"' target='_blank' rel='noopener'>"+(D.stock?'종목분석·차트 열기':'야후 차트 열기')+"</a></p></div></div>"+peers(r)}
function url(r){return (D.stock?esc(D.stock)+'lookup/':'https://finance.yahoo.com/quote/')+encodeURIComponent(r.y||r.s)}
var FL={rs:['주식병합','10년 안에 주식병합이 있었다. 병합을 반영한 주가로 계산했다'],fix:['분할 보정','야후가 반영하지 않은 분할·병합을 여기서 반영했다'],
odd:['시세 확인 필요','분할·병합처럼 보이는데 확인되지 않은 급등락이 있다. 그 급등락을 뺀 배수가 더 작으면 작은 쪽을 적었다'],nv:['주가 보정','야후와 네이버 주가가 갈라진 곳이 있어 분할·감자가 반영된 쪽으로 고쳤다'],
spac:['스팩 출신','상장 초기 반년 주가가 공모가에 머물러 스팩이었던 것으로 추정된다. 합병 전 주가가 이어져 있을 수 있다']};
var OUT={pre:'정식 상장 전에 오른 것을 빼면 10배 아님',ipo:'상장 직후 연속 상한가를 빼면 10배 아님',merge:'병합·감자 미반영 의심',split:'분할 미반영 의심',src:'분할·감자를 반영하면 10배 아님',jump:'시세 급변',reverse:'주식병합 (다시 확인 예정)'};
function fls(r){return (r.fl||[]).filter(function(k){return FL[k]})}
function flag(r){return FG?MK[r.mk].f+' ':"<span class='tag'>"+MK[r.mk].n+'</span> '}
function nations(){var a=rows(1),G=MS.map(function(m){return a.filter(function(r){return r.mk===m})}),pl=plain();
function top(x){var g=group(x,'ind'),k=Object.keys(g).sort(function(p,q){return g[q].length-g[p].length}).slice(0,3);return k.map(function(v){return esc(v)+' '+g[v].length}).join('<br>')||'–'}
var M=[['텐배거',function(x){return '<b>'+num(x.length)+'개</b>'}],['종목 중 비율',function(x,m){var n=0;for(var k in D.base){var p=k.split('|');if(p[0]===m&&(!st.sec||p[1]===st.sec)&&(!st.ind||p[2]===st.ind))n+=D.base[k]}return pl&&n>=20?(x.length/n*100).toFixed(1)+'%':'–'}],
['저유동성·반짝 빼면',function(x){return num(x.filter(function(r){return !r.thin&&!r.blip}).length)+'개'}],['증자 많음',function(x){return num(x.filter(function(r){return r.sl>=1.5}).length)+'개'}],['저점에서 10배까지 *',function(x){return mon(med(x.map(function(r){return r.mo})))}],['최고 배수 *',function(x){return X(med(x.map(function(r){return r.x})))}],
['지금도 10배 이상',function(x){return x.length?pct(x.filter(function(r){return r.now>=10}).length/x.length):'–'}],
['달성 1년 뒤 주가 *',function(x){return pct(fwd(x,'m12').m,1)}],['달성 후 1년 안 최대 하락 *',function(x){return pct(med(x.map(function(r){return r.dd})))}],['지금 고점 대비 *',function(x){return pct(med(x.map(function(r){return r.off})),1)}],
['이익 성장·흑자 전환 비중',function(x){var y=x.filter(function(r){return r.d!=='실적 자료 없음'});return y.length>=5?pct(y.filter(function(r){return r.d==='이익 성장'||r.d==='흑자 전환'}).length/y.length):'–'}],['많은 산업',top]];
$('nations').innerHTML="<div class='tw'><table class='hb'><thead><tr><th></th>"+MS.map(function(m){return '<th>'+mkn(m)+'</th>'}).join('')+"</tr></thead><tbody>"+M.map(function(m){return '<tr><td>'+m[0]+'</td>'+MS.map(function(k,i){return '<td>'+m[1](G[i],k)+'</td>'}).join('')+'</tr>'}).join('')+"</tbody></table></div><p class='note'>* 그 나라 텐배거를 줄 세웠을 때 한가운데 값(중앙값).</p>"}
function themes(){var g={};rows(0,'th').forEach(function(r){(r.th||[]).forEach(function(t){(g[t]=g[t]||[]).push(r)})});
var L=Object.keys(g).sort(function(p,q){return g[q].length-g[p].length});
$('themes').innerHTML=L.length?"<div class='tw'><table class='hb'><thead><tr><th>테마</th><th>개수</th><th>나라별</th><th>달성까지</th><th>1년 뒤</th><th>가장 먼저 10배</th></tr></thead><tbody>"+L.map(function(t){var x=g[t],f=x.reduce(function(p,q){return q.ach<p.ach?q:p}),u=MS.map(function(m){var n=x.filter(function(r){return r.mk===m}).length;return n?(FG?MK[m].f:MK[m].n+' ')+n:''}).filter(Boolean).join(' ');
return "<tr data-f='th' data-v='"+esc(t)+"'><td>"+(st.th===t?'<b>'+esc(t)+' ✓</b>':esc(t))+'</td><td>'+x.length+'</td><td>'+u+'</td><td>'+mon(med(x.map(function(r){return r.mo})))+'</td><td>'+pct(fwd(x,'m12').m,1)+'</td><td>'+flag(f)+esc(f.nm)+' '+f.ach.slice(0,7)+'</td></tr>'}).join('')+'</tbody></table></div>'
:"<p class='note'>아직 없음. 주가와 실적 수집이 끝난 뒤 10분에 12개씩 채워진다. 그 전에는 위의 산업을 누르면 같은 산업끼리 이어 볼 수 있다.</p>"}
function flow(a){var name=[st.th?'th':st.ind?'ind':st.sec?'sec':'','b','yr','du','of','sp','cb'].filter(function(k){return st[k]}).map(lab).join(' · '),V=st.val||(st.of?'off':''),W=FW.filter(function(f){return f[0]===V})[0];if(W)name=(name||'전체')+' · '+W[1]+' 뒤';$('flowbox').style.display=name&&a.length?'':'none';if(!name||!a.length)return;
if(V)a=a.filter(function(r){return r[V]!=null});a=a.slice().sort(V?function(p,q){return (p[V]-q[V])*(V==='off'?1:-1)}:function(p,q){return p.ach<q.ach?-1:p.ach>q.ach?1:0});var all=a.length;a=a.slice(0,60);
var y0=+a.reduce(function(m,r){return r.lo<m?r.lo:m},'9').slice(0,4),t0=Date.parse(y0+'-01-01'),T=Date.parse(D.at.slice(0,10))-t0;function p(d){return (Date.parse(d)-t0)/T*100}
var h='',o=0;for(var y=y0+1;p(y+'-01-01')<97;y+=(T>6*3.2e10?2:1))h+="<span"+(o++%2?" class='o'":'')+" style='left:"+p(y+'-01-01')+"%'>"+y+'</span>';
$('flowt').textContent=name+(V==='off'?': 많이 빠진 순서':V?': 많이 오른 순서':': 10배가 된 순서');
$('flow').innerHTML="<div class='fr h'><div>"+(V==='off'?'많이 빠진 순':V?'많이 오른 순':'먼저 달성한 순')+"</div><div class='tk'>"+h+'</div></div>'+a.map(function(r){var l=p(r.lo),c=p(r.ach),k=p(r.pk);
return "<div class='fr' tabindex='0' data-j='"+esc(r.s)+"' data-t='"+esc(r.nm)+' · 저점 '+r.lo.slice(0,7)+' → 10배 '+r.ach.slice(0,7)+' → 최고 '+r.pk.slice(0,7)+' ('+X(r.x)+")'><div>"+flag(r)+esc(r.nm)+(V?' <b>'+pct(r[V],1)+'</b>':'')+"</div><div class='tk'><u style='left:"+c+'%;width:'+Math.max(0,k-c)+"%'></u><i style='left:"+l+'%;width:'+Math.max(.8,c-l)+"%'></i></div></div>"}).join('')+
(all>60?"<p class='note'>앞의 60개까지 표시 (전체 "+all+'개). 나머지는 맨 아래 전체 목록에 있다.</p>':'')}
function peers(r){function some(f){return R.filter(function(x){return x.s!==r.s&&f(x)}).sort(function(p,q){return p.ach<q.ach?-1:1})}
function links(a){var n=a.length;return "<div class='lk'>"+a.slice(0,14).map(function(x){return "<button class='chip' data-j='"+esc(x.s)+"'>"+flag(x)+esc(x.nm)+' '+x.ach.slice(0,7)+'</button>'}).join('')+(n>14?"<span class='note'>외 "+(n-14)+'개</span>':'')+'</div>'}
var h=(r.th||[]).map(function(t){var a=some(function(x){return (x.th||[]).indexOf(t)>=0});return "<div class='note'>같은 테마 <button class='chip' data-f='th' data-v='"+esc(t)+"'>"+esc(t)+' 이어 보기</button></div>'+(a.length?links(a):"<p class='note'>다른 종목 없음</p>")}).join('');
if(!h){var a=some(function(x){return x.ind===r.ind});if(a.length)h="<div class='note'>같은 산업 ("+esc(r.ind)+')</div>'+links(a)}return h}
function jump(s){var r=R.filter(function(x){return x.s===s})[0];if(!r)return;if(rows().indexOf(r)<0){st.mk=st.sec=st.ind=st.drv=st.b=st.yr=st.du=st.of=st.sp=st.cb=st.val=st.q='';$('q').value='';st.thin=st.blip=st.iss=true;$('thin').checked=$('blip').checked=$('iss').checked=false;if((r.th||[]).indexOf(st.th)<0)st.th='';marks();side()}
st.open=s;st.n=Math.max(st.n,rows().length);draw();var e=[].filter.call(document.querySelectorAll('tr.r'),function(x){return x.dataset.o===s})[0];if(e)e.scrollIntoView({block:'center'})}
function marks(){document.querySelectorAll('[data-m]').forEach(function(b){b.className=b.dataset.m===st.mk?'on':'';b.setAttribute('aria-pressed',b.dataset.m===st.mk)})}
function chips(){$('chips').innerHTML=FK.filter(function(k){return st[k]}).map(function(k){return "<button class='chip' data-c='"+k+"'>"+esc(lab(k))+' ✕</button>'}).join(' ')+(st.val&&!st.sp?" <button class='chip' data-c='val'>"+FW.filter(function(f){return f[0]===st.val})[0][1]+' 뒤 ✕</button>':'')}
function draw(){var a=rows();chips();nations();themes();flow(a);kpis(a);dots(rows(0,'b'));years(rows(0,'yr'));dur(rows(0,'du'));offs(rows(0,'of'));insight(a);rank('sec',a,'sec',1,12,20);rank('ind',a,'ind',2,12,20);drv('drv',a,'d',DO);drv('cat',a,'cat');after(rows(0,'sp'));caps(rows(0,'cb'));list(a)}
function peek(){var y=$('flowbox').getBoundingClientRect().top-innerHeight*.6;if(y>0)scrollBy(0,y)}
function side(){var f=function(r){return !st.mk||r.mk===st.mk};
function tb(a,w){return a.length?"<div class='tw'><table class='hb'><thead><tr><th>기업</th><th>산업</th><th>최고</th><th>지금</th>"+(w?'<th>뺀 이유</th>':'')+'</tr></thead><tbody>'+a.map(function(r){
return '<tr><td>'+flag(r)+"<a href='"+url(r)+"' target='_blank' rel='noopener'>"+esc(r.nm)+'</a> <span class="note">'+esc(r.s)+'</span></td><td>'+esc(r.ind)+'</td><td>'+X(r.x)+'</td><td>'+X(r.now)+'</td>'+(w?'<td>'+(OUT[r.why]||'')+'</td>':'')+'</tr>'}).join('')+'</tbody></table></div>':"<p class='note'>없음</p>"}
var nr=D.near.filter(f),o=D.out.filter(f);$('near').innerHTML=tb(nr);$('nearn').textContent=nr.length+'개';
$('out').innerHTML=tb(o.slice(0,200),1)+(o.length>200?"<p class='note'>200개까지만 표시</p>":'');
$('outn').textContent=Object.keys(OUT).map(function(k){var n=o.filter(function(r){return r.why===k}).length;return n?OUT[k]+' '+n+'개':''}).filter(Boolean).join(' · ')||'없음'}
document.addEventListener('click',function(e){$('tip').style.display='none';var w=e.target.closest('[data-all]');if(w){full[w.dataset.all]=!full[w.dataset.all];draw();return}var t=e.target.closest('[data-m],[data-j],[data-c],[data-w],[data-f],[data-s],[data-o]');if(!t||t.tagName==='svg')return;var d=t.dataset;
if('m' in d){st.mk=d.m;st.sec=st.ind=st.cb='';marks();side();draw()}
else if(d.j)jump(d.j);
else if(d.c){st[d.c]='';if(d.c==='sp'||d.c==='val')st.val='';if(d.c==='sp')st.sp='';draw()}
else if(d.w){var same=st.val===d.w&&st.sp===d.v;st.val=same?'':d.w;st.sp=same?'':d.v;st.n=50;if(!same){st.sort=d.w;st.dir=-1}$('after').closest('section').after($('flowbox'));draw();if(!same)peek()}
else if(d.f){var k=d.f==='d'?'drv':d.f;st[k]=st[k]===d.v?'':d.v;st.n=50;st.val='';if(k==='of'&&st.of){st.sort='off';st.dir=1}
// the stocks open right under the chart that was clicked
var F=$('flowbox'),near=/^(b|yr|du|of|cb)$/.test(k);(near?(k==='cb'?null:t.closest('.two'))||t.closest('section'):$('themes').parentNode).after(F);draw();
if(near&&st[k])peek()
else if(k==='th'&&st.th)F.scrollIntoView({block:'start'})}
else if(d.s){if(st.sort===d.s)st.dir=-st.dir;else{st.sort=d.s;st.dir=/^(nm|ind|d|cat|mo)$/.test(d.s)?1:-1}list(rows())}
else if(d.o){st.open=st.open===d.o?'':d.o;list(rows())}});
document.addEventListener('keydown',function(e){if(e.key==='Enter'&&/^(r|fr|k)( |$)/.test(e.target.className))e.target.click()});
$('thin').onchange=function(){st.thin=!this.checked;draw()};
$('blip').onchange=function(){st.blip=!this.checked;draw()};$('iss').onchange=function(){st.iss=!this.checked;draw()};
$('q').oninput=function(){st.q=this.value.trim();st.n=50;draw()};
$('more').onclick=function(){st.n+=100;list(rows())};
$('csv').onclick=function(){var H=['시장','종목','기업','업종','산업','저점일','10배 달성일','걸린 개월','최고일','최고 배수','현재 배수','달성 1개월 뒤','3개월 뒤','6개월 뒤','1년 뒤','2년 뒤','지수 대비 1년','1년 안 최대 하락','고점 대비','10배 전 최대 하락','10배 위 주 수','반짝','정식 상장','저점→10배 주식 수(배)','저점→고점 주식 수(배)','저점→지금 주식 수(배)','저점 시총','지금 시총','실적 유형','매출 배수','순이익 배수','최고 때 기준','최고 때 매출','최고 때 순이익','지금 기준','지금 매출','지금 순이익','이유 분류','테마','이유(AI)','작성','저유동성','주의','상승 중 공시'],
K=['mk','s','nm','sec','ind','lo','ach','mo','pk','x','now','m1','m3','m6','m12','m24','ex','dd','off','dip','hold','blip','li','sl','sp','sn','cap0','cap','d','rx','nx','py','r2','n2','cy','r3','n3','cat','th','why','ai','thin','fl','acts'];
var s=[H].concat(rows().map(function(r){return K.map(function(k){return k==='fl'?fls(r).map(function(f){return FL[f][0]}).join(', '):k==='acts'?(r.acts||[]).join(', '):r[k]})})).map(function(l){return l.map(function(v){v=v==null?'':String(v);
if(/^[=+@]/.test(v))v="'"+v;return '"'+v.replace(/"/g,'""')+'"'}).join(',')}).join('\r\n');
var a=document.createElement('a');a.href=URL.createObjectURL(new Blob(['\ufeff'+s],{type:'text/csv'}));a.download='tenbagger_'+D.at.slice(0,10)+'.csv';a.click()};
var tip=$('tip'),cur=null;document.addEventListener('mousemove',function(e){var c=e.target.closest('[data-t]'),s=e.target.closest('svg.ch'),h='';if(cur){cur.style.display='none';cur=null}
if(c)h=esc(c.dataset.t);else if(s){var r=R.filter(function(r){return r.s===s.dataset.o})[0],b=s.getBoundingClientRect(),v=((e.clientX-b.left)/b.width*560-40)/506*r.lt[r.lt.length-1],j=0;
for(var i=0;i<r.lt.length;i++)if(Math.abs(r.lt[i]-v)<Math.abs(r.lt[j]-v))j=i;
h=new Date(Date.parse(r.l0)+r.lt[j]*864e5).toISOString().slice(0,10)+' · <b>'+X(r.ln[j])+'</b>';
/* 점은 그래프 안에, 값은 그래프 아래에: 축·점 이름을 가리지 않는다 */
var d=s.querySelector('path').getAttribute('d').slice(1).split('L')[j].split(','),cc=s.querySelector('.cur');cur=cc;cc.style.display='';
var ln=cc.firstChild,ci=cc.lastChild;ln.setAttribute('x1',d[0]);ln.setAttribute('x2',d[0]);ci.setAttribute('cx',d[0]);ci.setAttribute('cy',d[1])}
tip.style.display=h?'block':'none';if(h){tip.innerHTML=h;if(s&&!c){var bb=s.getBoundingClientRect(),lx=bb.left+d[0]/560*bb.width-tip.offsetWidth/2;tip.style.left=Math.max(8,Math.min(lx,innerWidth-tip.offsetWidth-8))+'px';tip.style.top=(bb.bottom+tip.offsetHeight+4<innerHeight?bb.bottom+2:Math.max(4,bb.top-tip.offsetHeight-2))+'px'}
else{tip.style.left=Math.min(e.clientX+12,innerWidth-tip.offsetWidth-8)+'px';tip.style.top=(e.clientY+14)+'px'}}});
side();draw();
// still collecting: reload for newer rows, unless the reader is using the page
if(!D.done){var used=0;['click','input','scroll','keydown'].forEach(function(n){addEventListener(n,function(){used=Date.now()},{passive:true})});
setInterval(function(){if(!document.hidden&&Date.now()-used>12e4&&!st.open&&!st.q&&!st.mk&&!FK.some(function(k){return st[k]}))location.reload()},3e5)}
})();
"""


def _esc(s) -> str:
    return _html.escape(str(s if s is not None else ""), quote=True)


def _stock_url() -> str:
    """The Stock dashboard's address with its own token: only from .env,
    this repo is public. Unset = the links go to Yahoo."""
    u = os.getenv("STOCK_DASHBOARD_URL", "").strip()
    return u.rstrip("/") + "/" if u.startswith(("http://", "https://")) else ""


def _plain(err: str) -> str:
    """'대만 상장일 ReadTimeout' in words."""
    for name, word in ((r"\w*Timeout\w*", "응답이 늦어 끊김"),
                       (r"HTTP(?:Status)?Error", "접속을 거절함"),
                       (r"(?:Connect|Connection|Read|RemoteProtocol)Error",
                        "연결이 끊김")):
        err = re.sub(rf" {name}(?= ·|$)", f"({word})", err)
    return err


def _progress(d: dict | None) -> str:
    if d is None:
        return ("<div class='warn'>첫 수집이 아직 시작되지 않았거나 진행 중이야. "
                "종목이 약 2만 개라 몇 시간 걸리고, 몇 분 뒤부터 찾은 종목이 여기에 차례로 나온다.</div>")
    out = []
    seen = sum(c["seen"] for c in d["count"].values())
    total = sum(c["list"] for c in d["count"].values())
    if not d["done"] and total:
        out.append(
            (f"<b>첫 수집 중 {seen / total:.0%}</b> ({seen:,}/{total:,}종목). "
             "미국·한국부터, 시총이 큰 종목부터 보므로 개수와 비율은 계속 바뀐다. "
             if seen < total else
             "<b>주가는 모두 확인했고 실적을 받는 중.</b> ")
            + "실적과 상승 이유는 들어오는 대로 채워지고, 화면은 5분쯤마다 새로 고쳐진다.")
    if d.get("redo"):
        out.append(f"분할·병합·감자 검사를 강화해 <b>{d['redo']:,}종목을 다시 확인하는 중.</b> "
                   "그때까지 이 종목들은 옛 기준의 값이다.")
    if d["err"]:
        out.append(f"수집 문제: {_esc(d['err'])} (한 시간 안에 다시 시도)"
                   if not d["done"] or "중단" in d["err"] else
                   f"마지막 수집에서 못 받은 것: {_esc(_plain(d['err']))}. "
                   "전에 받아 둔 값은 그대로 쓰고, "
                   + ("몇 시간 안에 이것만 다시 받는다." if d.get("again")
                      else "다음 일요일 수집 때 다시 받는다."))
    return "".join(f"<div class='warn'>{x}</div>" for x in out)


def _method(d: dict) -> str:
    cov = d.get("cov") or {"li": 0, "lin": 0, "sh": 0, "n": 0}
    li = "".join(
        f"<li>{name}: 목록 {c['list']:,} · 확인 {c['seen']:,} · 분석 {c['ok']:,} · "
        f"상장 반년 미만 {c['short']:,} · 분할·병합 의심 제외 {c['split'] + c['merge'] + c['src']:,} · "
        f"시세 급변 제외 {c['jump']:,} · 시세 없음 {c['none'] + c['mismatch']:,}</li>"
        for name, c in ((MARKETS[mk]["name"], c)
                        for mk, c in d["count"].items() if c["list"]))
    return (
        "<ul><li><b>텐배거</b>: 최근 10년 주봉 종가(액면분할 반영, 배당 제외)가 그때까지의 "
        "최저가보다 10배 이상 오른 종목. 여러 번이면 가장 크게 오른 한 번만 센다.</li>"
        "<li><b>상장폐지된 종목은 없다.</b> 지금 상장된 종목만 보므로, 10배 오른 뒤 사라진 회사가 "
        "빠져 「달성 뒤 주가」는 실제보다 좋게 보인다.</li>"
        "<li><b>비율</b>: 같은 업종에서 반년 이상 시세가 있는 종목 중 텐배거의 비중. 종목이 20개 "
        "미만인 업종은 비워 둔다.</li>"
        "<li><b>실적 유형</b>: 저점 전 해와 달성한 해를 비교. 순이익 증가가 주가 상승의 절반 이상을 "
        "설명하면 이익 성장, 적자에서 흑자가 됐으면 흑자 전환, 매출이 절반 이상을 설명하면 매출 성장, "
        "그 외는 기대·재평가(실적보다 주가가 앞서감).</li>"
        "<li><b>이유 분류·설명·테마</b>: 구독 클로드가 아는 것을 쓴 의견이고, 클로드를 못 쓸 때는 Gemini가 대신 쓴다(종목 상세에 표시). 기사로 확인한 것이 아니므로 "
        "투자 판단 전에는 따로 확인해야 한다.</li>"
        "<li><b>정식 상장 뒤 가격만 센다</b>: 미국 장외시장(OTC), 코넥스, 대만 흥궤, 중국 신삼판 시절 가격은 뺀다. "
        "상장일은 미국 SEC 상장 신청서(직전 사업보고서에 거래소가 없던 경우), 한국투자증권 종목 정보, 대만 거래소 기준. "
        "코스닥에서 코스피로 옮긴 종목은 코스닥 시절부터 센다. 거래소에서 쫓겨났다 돌아온 종목은 다시 상장한 날부터 센다. "
        f"확인한 종목 {cov['li']:,}/{cov['lin']:,}개(미국·한국·대만). 일본·홍콩은 확인할 자료가 없어 그대로 센다.</li>"
        "<li><b>저점·10배·고점 시총</b>: 그때의 주식 수로 계산한다(지금 시총 ÷ 주가 배수 ÷ 주식 수 증가 배수). "
        "주식 수는 미국 SEC, 한국 DART, 일본 EDINET, 대만 FinMind, 중국·홍콩 동방재부. 보고 시점 사이는 이어서 추정하고, "
        "미국 일부와 홍콩은 기간 평균 주식 수라 조금 늦게 반영된다. "
        f"확인한 종목 {cov['sh']:,}/{cov['n']:,}개. 나머지는 지금 주식 수로 되돌린 값이라 증자가 많았으면 실제보다 크게 나온다.</li>"
        "<li><b>증자 많음</b>: 저점에서 10배까지 가는 동안 주식 수가 50% 넘게 늘어난 종목. "
        "액면분할·무상증자로 는 것은 뺀다. 합병이나 전환사채로 늘어난 것도 들어간다.</li>"
        "<li><b>매출·순이익</b>: 저점 때 = 저점 전 해, 10배 때 = 10배가 된 해, 최고 때 = 주가가 가장 높았던 해(그 해 실적이 아직 없으면 최근 12개월이나 전 해), 지금 = 최근 12개월(없으면 2년 안의 가장 최근 연간 실적).</li>"
        "<li><b>반짝</b>: 10배 이상에서 끝난 주가 모두 합쳐 4주가 안 되는 종목(달성 후 3개월이 지난 것만). 개수에는 들어가고, 위의 체크로 뺄 수 있다.</li>"
        "<li><b>저유동성</b>: 저점 무렵 한 주 거래대금이 나라별로 약 100만 달러(한국 10억원) 미만.</li>"
        "<li><b>액면분할·병합·감자</b>: 야후의 조정된 주가를 쓰고, 분할 기록이 있는데 주가에 안 들어간 것은 여기서 "
        "반영한다. 기록 없이 주가만 1/2, 1/5, 5배처럼 바뀌고 거래대금은 그대로인 주는 분할·병합을 의심한다. "
        "10배 여부가 거기에 달려 있으면 빼서 아래 제외 목록에 두고, 아니면 「시세 확인 필요」로 표시하고 그 구간을 뺀 배수와 비교해 작은 쪽을 적는다.</li>"
        "<li><b>중국 새 상장주</b>: 상장 직후 연속 상한가 구간(주간 40% 이상 상승이 이어진 주)은 살 수 없던 가격이라 저점으로 쓰지 않는다.</li>"
        "<li><b>두 번째 확인</b>: 10배에 가깝거나 의심스러운 종목은 한 번 더 본다. 한국은 네이버 수정주가에 맞추고, 미국·일본·중국·홍콩은 "
        "네이버 주가와 갈라진 주에서 덜 튄 쪽을 따른다(분할을 빠뜨린 쪽이 튀기 때문). 대만은 거래소의 분할·액면변경·감자 기록(FinMind)을 쓴다. "
        "네이버에 없는 종목은 야후 값 그대로다.</li>"
        "<li><b>공시</b>: 한국 종목은 상승 구간의 감자·합병·증자 공시(OpenDART)가 종목 상세에 나온다.</li>"
        "<li><b>스팩 출신</b>: 미국·한국에서 상장 초기 반년 주가가 공모가(10달러·2,000원)에 머문 종목. 추정이다.</li>"
        "<li><b>아직 못 잡는 것</b>: 한국 밖의 유상증자·회사 분할(스핀오프)은 두 자료가 모두 조정하지 않았으면 배수가 실제와 다를 수 있다.</li>"
        "<li><b>시세 급변</b>: 한 주에 미국·일본·홍콩 6배, 한국·중국 3.75배, 대만 2.5배 넘게 뛴 구간이 있는 종목. 거래정지·감자 "
        "같은 사건이나 시세 오류일 수 있어 뺐다.</li>"
        f"{li}"
        "<li><b>유럽을 넣지 않은 이유</b>: 전 종목 목록이 없고 큰 회사 500여 곳만 받을 수 있다. 이미 커진 "
        "회사만 모으면 텐배거 비율이 실제보다 높게 나와 다른 나라와 견줄 수 없다.</li>"
        "<li>출처: TradingView(종목·업종, Stock과 같은 분류) · Yahoo Finance(주가) · 네이버(두 번째 확인) · SEC EDGAR(미국 "
        "실적) · OpenDART(한국 실적) · EDINET(일본 실적) · FinMind(대만 실적) · 동방재부(중국·홍콩 실적). 여기서 빠진 곳은 야후가 최근 4년쯤을 채우고, 그래도 없으면 「실적 자료 없음」이다. 매주 일요일 "
        "10시 이후 종목 목록부터 전부 새로 받는다. 새로 상장한 종목과 새로 10배가 된 종목이 들어오고, 10년 창도 한 주씩 밀린다.</li></ul>")


def _page(token: str, d: dict | None) -> str:
    t = _esc(token)
    nav = " ".join(
        f"<a class='nav' href='/{t}/{p}'>{label}</a>" for p, label in (
            ("", "🧠 Archive"), ("kg/", "🕸 KG"), ("wiki/", "📚 Wiki"),
            ("notes/", "📒 Note"), ("links/", "🔖 Links"), ("alpha/", "🧪 Alpha"),
            ("universe/", "🌌 Universe"), ("compass/", "🧭 논문나침반"),
            ("commands/", "📋 Commands")))
    head = (
        "<!DOCTYPE html><html lang='ko'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<title>🔟 텐배거</title><style>{_CSS}</style>"
        f"<script>{_THEME_JS}</script></head><body><div class='layout'>"
        f"<header><h1>🔟 텐배거</h1><div class='sub'>{nav}</div></header>"
        "<p class='lead'>최근 10년 안에 저점에서 10배 이상 오른 미국·한국·일본·대만·중국·홍콩 상장 종목. "
        "지금 상장된 종목만 있어서 달성 뒤 성과는 실제보다 좋게 보인다.</p>"
        f"{_progress(d)}")
    tail = f"</div><script src='/{t}/console.js' defer></script></body></html>"
    if d is None or not d["rows"]:      # nothing yet: look again by itself
        return head + "<script>setTimeout(function(){location.reload()},12e4)</script>" + tail
    won = {"US": "", "KR": "원", "JP": "엔", "TW": " 대만달러",
           "CN": "위안", "HK": " 홍콩달러"}
    d = d | {"mk": {k: {"f": m["flag"], "n": m["name"], "won": won[k]}
                    for k, m in MARKETS.items()}}
    d["stock"] = _stock_url()
    data = json.dumps(d, ensure_ascii=False,
                      separators=(",", ":")).replace("<", "\\u003c")
    return (
        head +
        "<div class='bar'><div class='seg' role='group' aria-label='시장'>"
        "<button data-m='' class='on' aria-pressed='true'>전체</button>"
        + "".join(f"<button data-m='{k}' aria-pressed='false'>{m['flag']} "
                  f"{m['name']}</button>" for k, m in MARKETS.items()
                  if d["count"].get(k, {}).get("list")) + "</div>"
        "<label><input type='checkbox' id='thin'> 저유동성 빼기</label>"
        "<label data-t='10배 위에 머문 기간이 4주 미만인 종목'><input type='checkbox' id='blip'> 반짝 빼기</label>"
        "<label data-t='저점에서 10배까지 가는 동안 주식 수가 50% 넘게 늘어난 종목(분할·무상증자 제외)'><input type='checkbox' id='iss'> 증자 많은 종목 빼기</label>"
        "<input type='search' id='q' placeholder='기업·티커·산업·테마 검색' aria-label='검색'>"
        "<span id='chips'></span></div>"
        "<div class='kpi' id='kpi'></div>"
        "<section><h2>패턴 <span class='note'>지금 필터에 맞춰 다시 계산</span></h2><div id='ins'></div></section>"
        "<section><h2>나라별 비교</h2><div id='nations'></div></section>"
        "<section><h2>얼마나 올랐나 <span class='note' id='dotn'></span></h2><div class='dots' id='dots' aria-hidden='true'></div>"
        "<div class='bk' id='bk'></div></section>"
        "<div class='two'><section><h2>언제 10배가 됐나 <span class='note'>막대를 누르면 종목이 나온다</span></h2><div id='years'></div></section>"
        "<section><h2>저점에서 10배까지 걸린 기간 <span class='note'>막대를 누르면 종목이 나온다</span></h2><div id='dur'></div></section></div>"
        "<section><h2>지금 고점에서 얼마나 빠졌나 <span class='note'>막대를 누르면 많이 빠진 순으로 나온다</span></h2><div id='off'></div></section>"
        "<div class='two'><section><h2>업종</h2><div class='tw' id='sec'></div></section>"
        "<section><h2>산업</h2><div class='tw' id='ind'></div></section></div>"
        "<section><h2>테마 <span class='tag'>AI 의견</span></h2>"
        "<p class='note' style='margin:0 0 8px'>테마를 누르면 여러 나라 종목이 달성 순서로 이어진다.</p>"
        "<div id='themes'></div></section>"
        "<section id='flowbox' style='display:none'><h2 id='flowt'></h2>"
        "<p class='note' style='margin:0 0 8px'>굵은 막대 = 저점에서 10배까지, 가는 선 = 최고점까지. "
        "줄을 누르면 그 종목 상세로 간다.</p><div id='flow'></div></section>"
        "<div class='two'><section><h2>실적으로 본 상승 이유</h2><div id='drv'></div></section>"
        "<section><h2>사건으로 본 상승 이유 <span class='tag'>AI 의견</span></h2>"
        "<div id='cat'></div></section></div>"
        "<section><h2>10배가 된 뒤 주가 (달성 시점 대비, 중앙값) <span class='note'>칸을 누르면 종목이 나온다</span></h2><div id='after'></div></section>"
        "<section><h2>저점일 때 회사 크기 (시가총액) <span class='note'>줄을 누르면 종목이 나온다</span></h2><div class='two' id='caps' "
        "style='margin:0'></div></section>"
        "<section><div class='head'><h2>전체 목록 <span id='cnt' class='note'></span></h2>"
        "<button class='btn' id='csv'>CSV 내려받기</button></div>"
        "<p class='note' style='margin:0 0 8px'>줄을 누르면 차트와 상세가 열린다.</p>"
        "<div class='tw'><table class='list' id='list'></table></div>"
        "<p><button class='btn' id='more'>100개 더 보기</button></p></section>"
        "<details class='sec'><summary>10배에 다가가는 종목 <span id='nearn'></span></summary>"
        "<p class='note'>아직 10배가 된 적 없고, 지금 저점 대비 6배 이상인 종목(나라마다 많이 오른 순 60개까지)."
        " 이름을 누르면 종목분석이 열린다.</p><div id='near'></div></details>"
        "<details class='sec'><summary>10배로 보이지만 뺀 종목 <span id='outn'></span></summary>"
        "<div id='out'></div></details>"
        "<details class='sec'><summary>기준·출처·한계</summary>"
        f"{_method(d)}</details>"
        f"<p class='note'>기준 {_esc(d['at'])} KST</p>"
        "<div id='tip'></div>"
        f"<script type='application/json' id='data'>{data}</script>"
        f"<script>{_JS}</script>" + tail)


def render_tenbagger(token: str) -> bool:
    """Write <token>/tenbagger/index.html when report.json moved."""
    global _SIG
    if not token:
        return False
    src = Path(config.DATA_DIR) / "tenbagger" / "report.json"
    try:
        s = src.stat()
        sig = f"{token}:{s.st_mtime_ns}:{s.st_size}"
    except OSError:
        sig = f"{token}:none"
    out_dir = Path(config.DATA_DIR) / "dashboard" / token / "tenbagger"
    idx = out_dir / "index.html"
    if sig == _SIG and idx.exists():
        return False
    d = None if sig.endswith(":none") else json.loads(
        src.read_text(encoding="utf-8"))
    out_dir.mkdir(parents=True, exist_ok=True)
    tmp = out_dir / f"index.html.{os.getpid()}.tmp"
    tmp.write_text(_page(token, d), encoding="utf-8")
    os.replace(tmp, idx)
    _SIG = sig
    return True
