"""Financial workbench: use the existing owner-authenticated /ask bridge."""
from __future__ import annotations

import html
import json
import os
from pathlib import Path

from .. import config
from ..analysis.finance import GUIDE
from . import widgets
from .alpha_render import _THEME_JS

_SIG = ""
_VERSION = "1"
_CSS = widgets.DESIGN_TOKENS_CSS + """
*{box-sizing:border-box}
body{margin:24px auto;padding:0 16px;max-width:1050px;background:var(--bg);
color:var(--text);font:15px/1.6 -apple-system,BlinkMacSystemFont,sans-serif}
h1{color:var(--heading)}a{color:var(--accent);margin-right:14px}
textarea{width:100%;min-height:330px;background:var(--panel);color:var(--text);
border:1px solid var(--border-input);padding:12px;font:14px/1.5 monospace}
button,select{background:var(--panel);color:var(--text);border:1px solid var(--border);
border-radius:6px;padding:8px;margin:8px 8px 8px 0}
pre{white-space:pre-wrap;overflow-wrap:anywhere;background:var(--panel-alt);padding:12px}
.note{color:var(--muted)}
"""

SAMPLES = {
    "dcf": {
        "source": "가상 예시 — 실제 기업 자료로 교체", "as_of": "2027-01-01",
        "currency": "USD", "unit": "백만 (shares도 백만 주)",
        "fcf": [90, 100, 110, 120, 130], "equity": 1000, "debt": 200,
        "cash": 400, "shares": 100, "cost_equity": 0.10, "cost_debt": 0.05,
        "tax": 0.25, "terminal_growth": 0.02, "convention": "year_end",
    },
    "risk": {
        "source": "가상 예시 — 실제 수정주가로 교체", "as_of": "2027-01-01",
        "currency": "USD", "unit": "주당 가격", "weights": {"A": 0.6, "B": 0.2},
        "prices": [
            {"date": "2026-12-28", "close": {"A": 100, "B": 80}},
            {"date": "2026-12-29", "close": {"A": 95, "B": 82}},
            {"date": "2026-12-30", "close": {"A": 103, "B": 79}},
        ],
    },
    "audit": {
        "source": "가상 예시 — 실제 백테스트 원장으로 교체", "as_of": "2027-01-01",
        "currency": "USD", "unit": "달러",
        "equity_curve": [
            {"date": "2026-12-28", "value": 1000},
            {"date": "2026-12-29", "value": 990},
            {"date": "2026-12-30", "value": 1020},
        ],
        "trades": [{
            "available_at": "2026-12-28T08:00:00-05:00",
            "signal_at": "2026-12-28T16:00:00-05:00",
            "executed_at": "2026-12-29T09:30:00-05:00",
            "fee": 1, "slippage_cost": 2,
        }],
        "train_end": "2026-12-28", "test_start": "2026-12-29",
    },
    "sec": {
        "source": "SEC EDGAR — 사용자 명시 조회", "as_of": "2027-01-01",
        "currency": "USD", "unit": "공시 1건",
        "identity": "Example Research <research@example.com>",
        "ticker": "AAPL", "form": "10-K", "limit": 5,
    },
    "optimize": {
        "source": "가상 예시 — 실제 기대수익과 공분산으로 교체", "as_of": "2027-01-01",
        "currency": "USD", "unit": "비중 합계",
        "objective": "max_sharpe", "risk_free_rate": 0.04,
        "expected_returns": {"A": 0.12, "B": 0.08, "C": 0.06},
        "covariance": {
            "A": {"A": 0.040, "B": 0.010, "C": 0.005},
            "B": {"A": 0.010, "B": 0.025, "C": 0.008},
            "C": {"A": 0.005, "B": 0.008, "C": 0.020},
        },
    },
    "analytics": {
        "source": "가상 예시 — 실제 일별 수익률로 교체", "as_of": "2027-01-01",
        "currency": "USD", "unit": "일별 비율",
        "returns": [0.01, -0.02, 0.015, 0.005, -0.003],
    },
    "aggregate": {
        "source": "가상 예시 — 실제 시계열로 교체", "as_of": "2027-01-01",
        "currency": "USD", "unit": "관측값",
        "metric": "avg", "rows": [
            {"date": "2026-12-28", "value": 100},
            {"date": "2026-12-29", "value": 102},
            {"date": "2026-12-30", "value": 101},
        ],
    },
}

_JS = r"""
(function(){
const samples=__SAMPLES__,token=location.pathname.split('/').filter(Boolean)[0];
const kind=document.getElementById('kind'),input=document.getElementById('input'),
out=document.getElementById('result'),button=document.getElementById('run');
function sample(){input.value=JSON.stringify(samples[kind.value],null,2);}
document.getElementById('sample').onclick=sample;kind.onchange=sample;sample();
const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
button.onclick=async function(){
 button.disabled=true;out.textContent='계산 요청 중…';
 try{
  const data=JSON.parse(input.value);
  if(!data||Array.isArray(data)||typeof data!=='object')throw Error('JSON 객체가 필요합니다');
  const q='/finance '+kind.value+' '+JSON.stringify(data);
  if(q.length>4000)throw Error('명령은 4000자 이하. 자료를 줄여 주세요');
  let r=await fetch('/'+token+'/ask',{method:'POST',
   headers:{'Content-Type':'application/json'},body:JSON.stringify({q})});
  let d=await r.json();if(!r.ok||!d.id)throw Error(d.error||'요청 실패');
  const id=d.id,deadline=Date.now()+120000;
  while(Date.now()<deadline){
   await sleep(1200);
   r=await fetch('/'+token+'/ask/'+id);d=await r.json();
   if(!r.ok)throw Error(d.error||'결과 조회 실패');
   if(d.status==='done'||d.status==='error'){
    if(d.error||d.status==='error')throw Error(d.error||'계산 실패');
    const doc=new DOMParser().parseFromString(d.answer||'','text/html');
    out.textContent=doc.body.textContent||'응답이 비어 있습니다';return;
   }
  }
  throw Error('2분 동안 결과를 받지 못했습니다. /finance로 확인해 주세요');
 }catch(e){out.textContent='오류: '+e.message;}
 finally{button.disabled=false;}
};
})();"""


def _page(token: str) -> str:
    t = html.escape(token, quote=True)
    script = _JS.replace("__SAMPLES__", json.dumps(SAMPLES, ensure_ascii=True))
    return (
        "<!doctype html><html lang='ko'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<title>금융검증</title><style>{_CSS}</style><script>{_THEME_JS}</script>"
        "</head><body><h1>금융검증 · DCF / 위험 / 백테스트 감사</h1>"
        f"<nav><a href='/{t}/'>Archive</a><a href='/{t}/alpha/'>Alpha</a>"
        f"<a href='/{t}/commands/'>Commands</a></nav>"
        "<p>외부 API·LLM·주문 없이 입력 자료만 계산합니다. "
        "원문 확인·자동 재무 수집·Excel 생성·실거래 백테스트 엔진은 포함하지 않습니다.</p>"
        "<p class='note'>가상 예시를 실제 자료로 교체하세요. 이 화면은 투자 권고가 아닙니다. "
        "자료는 기존 명령 처리 DB에 기록되므로 민감한 개인정보를 넣지 마세요.</p>"
        "<label for='kind'>계산 종류</label> <select id='kind'>"
        "<option value='dcf'>DCF 가치평가</option><option value='risk'>포트폴리오 위험</option>"
        "<option value='audit'>백테스트 감사</option>"
        "<option value='sec'>SEC 공시 조회</option>"
        "<option value='optimize'>포트폴리오 최적화</option>"
        "<option value='analytics'>수익률 분석</option>"
        "<option value='aggregate'>시계열 집계</option></select>"
        "<button id='sample' type='button'>가상 예시 불러오기</button>"
        "<label for='input'>입력 JSON (비율 10% = 0.10)</label>"
        "<textarea id='input' spellcheck='false'></textarea>"
        "<button id='run' type='button'>계산하기 (₩0)</button>"
        "<pre id='result' role='status' aria-live='polite'>결과가 여기에 표시됩니다.</pre>"
        f"<details><summary>사용법·한계</summary><pre>{html.escape(GUIDE)}</pre>"
        "<p>DCF의 fcf는 이자 차감 전 예상 현금흐름입니다. 통화·금액 단위를 "
        "통일하고 shares에도 같은 배율을 사용하세요. equity와 debt는 시장가치입니다. "
        "mid_year는 예상 FCF만 반년 앞당기고 영구가치는 마지막 연도 말에 할인합니다.</p>"
        "<p>위험 계산은 모든 종목의 공통 거래일 자료가 필요하며 누락 가격을 보간하지 않습니다. "
        "현금은 이자 0, 변동성 연환산은 252거래일 기준입니다.</p>"
        "<p>감사는 전체 구간과 평가 구간 수익률을 구분합니다. 재현성 확인용 "
        "snapshot_sha256은 snapshot 객체를 키 정렬·공백 없이 JSON으로 직렬화한 "
        "UTF-8 바이트의 SHA256입니다. 제출한 snapshot과 실제 실행 입력의 일치나 "
        "미래정보 사용 여부는 검증하지 않습니다. 체결일은 executed_at의 현지 날짜이므로 "
        "자산 곡선 날짜의 시간대와 맞춰야 합니다.</p>"
        "<p>SEC 조회는 identity와 ticker/form/limit를 입력해 명시 호출할 때만 실행합니다. "
        "최적화는 기대수익과 공분산 제출값만 사용하고, 수익률 분석은 외부 가격 수집 없이 "
        "QuantStats 지표를 계산하며, 시계열 집계는 메모리 DuckDB에서만 처리합니다.</p>"
        "</details>"
        f"<script>{script}</script><script src='/{t}/console.js' defer></script></body></html>"
    )


def render_finance(token: str) -> bool:
    global _SIG
    if not token:
        return False
    sig = token + ":" + _VERSION
    folder = Path(config.DATA_DIR) / "dashboard" / token / "finance"
    target = folder / "index.html"
    if sig == _SIG and target.exists():
        return False
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / f"index.html.{os.getpid()}.tmp"
    tmp.write_text(_page(token), encoding="utf-8")
    os.replace(tmp, target)
    _SIG = sig
    return True
