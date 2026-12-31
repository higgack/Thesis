"""🧪 Alpha Lab — the analysis-only dashboard page (owner 2026-12-14).

Separate from the browse pages on purpose ("이건 분석용이라서 따로 다루고
싶어"): it shows numbers derived from the KG, not the documents
themselves. Static `<token>/alpha/index.html`, rewritten only when
data/alpha/signals.db moved or the KST hour changed (the windows are
date-relative). All numbers come from src/analysis/signals.py; this file
only lays them out. Colours are design tokens only (DESIGN.md).

Layout (owner 2026-12-24: "유효한 것만 보여지게, 설명은 모두 접는 방식"): only
⭐ 지금 유효한 것 is open. Everything else is a closed <details>, and its
summary line carries the state (counts, ⚠️), so nothing that needs a look
is hidden without a trace. Don't put prose back outside a fold.
"""
from __future__ import annotations

import hashlib
import html as _html
import logging
import os
from datetime import datetime
from pathlib import Path

from .. import config
from . import widgets as _widgets

log = logging.getLogger(__name__)

_SIG = ""

_THEME_JS = """(function(){function a(){var h=parseInt(new Date().toLocaleString(
'en-US',{timeZone:'Asia/Seoul',hour:'numeric',hour12:false}),10);
document.documentElement.dataset.theme=(h>=19||h<7)?'dark':'light';}
a();setInterval(a,60000);})();"""

_CSS = _widgets.DESIGN_TOKENS_CSS + """
*{box-sizing:border-box}
body{margin:0;font:15px/1.55 'Inter',-apple-system,BlinkMacSystemFont,"Segoe UI",
"Apple SD Gothic Neo","Noto Sans KR",sans-serif;background:var(--bg);
color:var(--text);-webkit-font-smoothing:antialiased}
.layout{max-width:1080px;margin:0 auto;padding:24px 16px 80px}
header h1{margin:0 0 4px;font-size:24px;color:var(--heading)}
header .sub{color:var(--muted);font-size:13px}
a{color:var(--accent);text-decoration:none}
a.nav{margin-right:10px}
.badge{display:inline-block;font-size:11.5px;padding:1px 8px;border-radius:99px;
border:1px solid var(--border);color:var(--muted);margin-left:6px}
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));
gap:10px;margin:18px 0}
.card{background:var(--panel);border:1px solid var(--border);border-radius:12px;
padding:12px 14px;box-shadow:var(--shadow)}
.card .label{font-size:12px;color:var(--muted)}
.card .value{font-size:20px;font-weight:600;color:var(--heading);margin-top:2px}
.camp{margin:8px 0;box-shadow:none}
details.sec{background:var(--panel);border:1px solid var(--border);border-radius:12px;
padding:0 18px;margin:10px 0;box-shadow:var(--shadow)}
details.sec[open]{padding-bottom:16px}
details.sec>summary,details.camp>summary{color:var(--heading);font-size:15px;
font-weight:600}
details.sec>summary{padding:13px 0}
details.camp>summary{font-size:14px}
.peek{font-size:12.5px;font-weight:400;color:var(--muted);margin-left:8px}
td.sum{text-align:left;color:var(--muted);font-size:12px;padding-top:14px;
white-space:normal}
td.off{color:var(--muted)}
@media(max-width:560px){section,details.sec{padding-left:12px;padding-right:12px}
table.valid td,table.valid th{padding-left:4px;padding-right:4px}
table.valid td.name{min-width:90px}}
section{background:var(--panel);border:1px solid var(--border);border-radius:12px;
padding:16px 18px;margin:16px 0;box-shadow:var(--shadow)}
section h2{font-size:17px;margin:0 0 4px;color:var(--heading)}
section .help,details.sec .help{font-size:12.5px;color:var(--muted);margin:0 0 12px}
.tw{overflow-x:auto}
table{border-collapse:collapse;width:100%;font-size:13.5px}
th,td{padding:6px 8px;border-bottom:1px solid var(--border-soft);text-align:right;
white-space:nowrap}
th{color:var(--muted);font-weight:500;font-size:12px}
td.name,th.name{text-align:left;white-space:normal;word-break:keep-all;min-width:120px}
td.name .badge{white-space:nowrap}
td.rank{color:var(--muted)}
.spark{display:block}
.spark path{fill:none;stroke:var(--accent);stroke-width:1.5}
.spark .base{stroke:var(--border);stroke-width:1}
ul.chk{list-style:none;margin:0;padding:0}
ul.chk li{padding:7px 0;border-bottom:1px solid var(--border-soft);font-size:13.5px}
ul.chk li b{display:inline-block;min-width:110px}
ul.chk.plain li b{display:inline;min-width:0}
.st-ok{color:var(--memo)} .st-warn{color:var(--danger)} .st-info{color:var(--muted)}
.cov{display:block;width:100%;height:90px}
.cov .in{fill:var(--border)} .cov .kg{fill:var(--accent)}
.cov .gap{fill:var(--danger)} .cov .low{fill:var(--due)}
.legend{font-size:12px;color:var(--muted);margin-top:6px}
.legend i{display:inline-block;width:10px;height:10px;border-radius:2px;
margin:0 4px 0 10px;vertical-align:middle}
code,pre{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12.5px;
background:var(--panel-alt);border-radius:6px}
code{padding:1px 5px} pre{padding:10px 12px;overflow-x:auto;margin:6px 0}
.empty{color:var(--muted);font-size:13.5px}
section h3,details.sec h3{font-size:14.5px;margin:16px 0 6px;color:var(--heading)}
details{margin-top:10px} summary{cursor:pointer;color:var(--accent);font-size:13.5px}
pre.doc{white-space:pre-wrap;word-break:break-word;max-height:480px;overflow-y:auto}
.flag{display:inline-block;font-size:11px;font-weight:600;color:var(--warning-text);
border:1px solid var(--due);background:var(--panel-alt);border-radius:4px;padding:0 5px;
margin-left:4px;white-space:nowrap}
.flag-why{display:block;font-size:11px;color:var(--warning-text);font-weight:400}
tr.flagged td.dim{opacity:.4}
"""


def _esc(s) -> str:
    return _html.escape(str(s if s is not None else ""), quote=True)


def _backfill_progress(st: dict, done: int) -> str:
    """The 과거 데이터 적재 card: where the pre-KG backfill (kg_backfill →
    signals.rebuild) stands, from the same state backfill_status() reads.
    Until rebuild() folds it in, the 데이터 시작일 card and coverage.csv
    stay at the KG start — saying 추출 중/반영 대기 here explains why."""
    if st.get("bf_rebuilt_at"):
        return f"완료 ({_esc(st['bf_rebuilt_at'][:10])} 반영)"
    pend = int(st.get("bf_pending") or 0)
    if st.get("bf_complete") == "1" and done:
        return "추출 완료 · 반영 대기"
    if not done and not pend:
        return "대기"
    return f"추출 중 {done * 100 // (done + pend)}%"


def _spark(vals: list[int], w: int = 120, h: int = 26) -> str:
    if not vals:
        return ""
    top = max(vals) or 1
    n = len(vals)
    step = w / max(n - 1, 1)
    pts = " L".join(f"{i * step:.1f},{h - 2 - (v / top) * (h - 4):.1f}"
                    for i, v in enumerate(vals))
    return (f"<svg class='spark' width='{w}' height='{h}' viewBox='0 0 {w} {h}' "
            f"role='img' aria-label='최근 {n}일 일별 문서 수, 최고 {top}'>"
            f"<path class='base' d='M0,{h - 2} L{w},{h - 2}'/>"
            f"<path d='M{pts}'/></svg>")


def _coverage_svg(cov: list[dict]) -> str:
    if not cov:
        return "<div class='empty'>데이터 없음</div>"
    n = len(cov)
    w, h = 900, 90
    bw = w / n
    top = max(max(r["ingested"], r["kg_docs"]) for r in cov) or 1
    bars = []
    for i, r in enumerate(cov):
        x = i * bw
        tip = (f"{r['date']} 수집 {r['ingested']} · KG {r['kg_docs']}"
               f" (늦게 {r['late_docs']})"
               + {"gap": " · 수집 공백", "low": " · 추출 부족"}.get(r["flag"], ""))
        if r["flag"] == "before":
            continue
        if r["flag"] == "gap":
            bars.append(f"<rect class='gap' x='{x:.1f}' y='{h - 6}' "
                        f"width='{max(bw - 1, 1):.1f}' height='6'><title>{_esc(tip)}"
                        "</title></rect>")
            continue
        hi = (r["ingested"] / top) * (h - 4)
        hk = (max(r["kg_docs"] - r["late_docs"], 0) / top) * (h - 4)
        cls = "low" if r["flag"] == "low" else "kg"
        bars.append(
            f"<g><title>{_esc(tip)}</title>"
            f"<rect class='in' x='{x:.1f}' y='{h - hi:.1f}' "
            f"width='{max(bw - 1, 1):.1f}' height='{hi:.1f}'/>"
            f"<rect class='{cls}' x='{x + bw * 0.25:.1f}' y='{h - hk:.1f}' "
            f"width='{max(bw * 0.5 - 1, 1):.1f}' height='{hk:.1f}'/></g>")
    return (f"<svg class='cov' viewBox='0 0 {w} {h}' preserveAspectRatio='none' "
            f"role='img' aria-label='최근 {n}일 수집 대비 KG 추출'>"
            + "".join(bars) + "</svg>"
            "<div class='legend'><i style='background:var(--border)'></i>수집 문서"
            "<i style='background:var(--accent)'></i>KG 추출(제때)"
            "<i style='background:var(--due)'></i>추출 부족일"
            "<i style='background:var(--danger)'></i>수집 공백일 · 막대에 마우스를 "
            "올리면 숫자</div>")


_STATUS_KO = {"proposed": "제안", "to_implement": "구현 대기",
              "implemented": "구현됨", "checked": "점검 통과",
              "queued": "대기열", "running": "실행 중", "finished": "실행 끝",
              # analyzed = the runner got no result for it (owner's runner
              # 2026-12-17) — "분석됨" read as the opposite.
              "analyzed": "판정 불가", "done": "완료", "failed": "실패",
              "cancelled": "취소"}


def _fmt(v) -> str:
    if v is None:
        return "–"
    return f"{v:,.4f}".rstrip("0").rstrip(".") if abs(v) < 1000 else f"{v:,.0f}"


# One pointer, no copy — two copies of the strategy notes would drift.
_STRAT_NOTE = ("전략·묶음 설명: stock 레포 "
               "<code>research/alpha_lab/STRATEGIES.md</code>")


def _fold(title: str, peek: str, body: str) -> str:
    """One closed section. `peek` (HTML) is all that shows until it is opened."""
    return (f"<details class='sec'><summary>{title}<span class='peek'>{peek}</span>"
            f"</summary>{body}</details>")


def _lab_html() -> str:
    """🧪 언급 신호 실험 — never lets odd runner data stop the whole page."""
    try:
        return _lab_html_body()
    except Exception:
        log.exception("alpha lab section render failed")
        return _fold("🧪 언급 신호 실험", "⚠️ 읽기 실패 (로그 확인)", "")


def _lab_html_body() -> str:
    """🧪 언급 신호 실험 — the ~/stock AlphaLab campaign on our signals."""
    from ..analysis import lab as L
    try:
        d = L.summary()
    except Exception:
        log.exception("alpha lab summary failed")
        d = {"connected": False, "reason": "읽기 실패 (로그 확인)"}
    title = "🧪 언급 신호 실험"
    head = ("<p class='help'>stock 쪽 알파랩이 아래 언급 신호로 돌린 실험. "
            "이 캠페인 결과는 여기에만 보여. 진짜 결과표는 📝 마일스톤 리포트 — "
            "데이터가 28일 늘 때 번호가 오르고, 그 전엔 돌 때마다 같은 번호를 덮어써. "
            f"{_STRAT_NOTE}</p>")
    if not d.get("connected"):
        return _fold(title, _esc(d.get("reason", "")), head
                + f"<div class='empty'>{_esc(d.get('reason', ''))} — stock 쪽 "
                "알파랩을 <code>--workspace ~/alpha_mentions</code> 로 돌리면 "
                "여기에 실험 현황·순위·플레이북이 나타나.</div>")
    m = d["metric"]
    cnt = d["counts"]
    order = ["running", "queued", "checked", "implemented", "to_implement",
             "proposed", "finished", "analyzed", "done", "failed", "cancelled"]
    chips = " · ".join(f"{_STATUS_KO.get(k, k)} {cnt[k]}"
                       for k in order + sorted(set(cnt) - set(order)) if cnt.get(k))
    if d["best"] is not None:
        best = _fmt(d["best"])
    elif d.get("flagged_scored"):
        best = "— (전부 표본 부족)"
    else:
        best = "–"
    canc = d.get("cancelled") or 0
    cards = ("<div class='stats'>"
             f"<div class='card'><div class='label'>실험 수"
             f"{f' (취소 {canc} 제외)' if canc else ''}</div>"
             f"<div class='value'>{d['total']}</div></div>"
             f"<div class='card'><div class='label'>최고 {_esc(m['name'])}"
             f" ({'클수록' if m['maximize'] else '작을수록'} 좋음 · FLAGGED 제외)</div>"
             f"<div class='value'>{_esc(best)}</div></div>"
             "</div>"
             f"<p class='help'>상태: {_esc(chips) or '–'}</p>")
    if d["board"]:
        board = ("<div class='tw'><table><thead><tr><th>#</th>"
                 "<th class='name'>실험 · 가설</th>"
                 f"<th>{_esc(m['name'])}</th><th>실효 n</th><th>판정</th>"
                 "<th>끝난 시각</th></tr></thead><tbody>"
                 + "".join(
                     f"<tr><td class='rank'>{i}</td><td class='name'><b>"
                     f"{_esc(r['name'])}</b><br><span class='help'>"
                     f"{_esc((r.get('hypothesis') or r.get('description') or '')[:160])}"
                     f"</span></td><td><b>{_fmt(r['metric'])}</b></td>"
                     f"<td>{_esc(_cell(r.get('eff_n')))}</td>"
                     f"<td>{_esc(r.get('verdict', '—'))}</td>"
                     f"<td>{_esc(r.get('finished', ''))}</td></tr>"
                     for i, r in enumerate(d["board"], 1))
                 + "</tbody></table></div>")
    elif d.get("flagged_scored"):
        board = (f"<div class='empty'>결과 {d['flagged_scored']}개가 전부 "
                 "FLAGGED(표본&lt;30) — 순위에 올리지 않음</div>")
    else:
        board = "<div class='empty'>아직 결과가 나온 실험 없음</div>"
    att = "".join(
        f"<li><b>{_esc(_STATUS_KO.get(r['status'], r['status']))}</b> "
        f"{_esc(r['name'])} <span class='help'>{_esc(r.get('finished', ''))}"
        f" · {_esc(str(r.get('error') or (r.get('res') or {}).get('reason') or '사유 기록 없음')[:120])}"
        "</span></li>" for r in d["attention"])
    att_html = (f"<h3>⚠️ 판정 불가 · 실패</h3><ul class='chk'>{att}</ul>"
                if att else "")
    extra = ""
    if d.get("playbook"):
        extra += ("<details><summary>📘 플레이북 — 판정 요약(매 실행 갱신)</summary>"
                  f"<pre class='doc'>{_esc(d['playbook'])}</pre></details>")
    if d.get("milestone"):
        extra += (f"<details><summary>📝 최신 마일스톤 리포트 "
                  f"({_esc(d['milestone_name'])})</summary>"
                  f"<pre class='doc'>{_esc(d['milestone'])}</pre></details>")
    peek = (f"{d['total']}개 · 최고 {_esc(m['name'])} {_esc(best)}"
            + (f" · ⚠️ 판정 불가·실패 {len(d['attention'])}" if att else ""))
    return _fold(title, peek, cards + "<h3>🏆 순위 Top 10</h3>" + board + att_html
                 + extra + head)


def _cell(v, fmt: str = "{:,.0f}") -> str:
    if v is None or v == "":
        return "—"
    try:
        f = float(v)
    except (TypeError, ValueError):
        return str(v)
    if f != f:
        return "—"
    return fmt.format(f)


def _pct(bp) -> str:
    """bp → % (100bp = 1%) — the owner reads percent, not basis points."""
    c = _cell(bp)
    return "—" if c == "—" else f"{float(bp) / 100:+.2f}%"


def _ok(x: dict) -> bool:
    r = x["res"]
    return r.get("status", "ok") == "ok" and _cell(r.get("vs_base_bp")) != "—"


def _bundle(x: dict) -> tuple[str, str]:
    """`<bundle>__h<N>` → (bundle, N)."""
    n = str(x.get("name") or "")
    b, sep, h = n.rpartition("__h")
    return (b, h) if sep and h.isdigit() else (n, str(x["res"].get("h") or "?"))


def _strength(x: dict) -> str:
    """How far to trust one row, in words — same gates as the runner."""
    r = x["res"]
    if x.get("flagged"):
        # Stock alpha_events v6 (2026-12-23) names the reason, e.g.
        # "겹치지 않는 20일 구간 6 < 30"; older results carry none.
        why = str(x["res"].get("flag_reason") or "사건 날짜가 30일 미만")
        return f"{why} — 판단 보류"
    if x.get("significant"):
        return "우연일 가능성 낮음(유의)"
    at = _abs_t(x)
    if at >= 3:
        return "차이는 크지만 기간 전반·후반 방향이 달라 판정 보류"
    if at >= 2:
        return "약한 신호 — 아직 우연과 구별되지 않음"
    return "우연 범위"


def _abs_t(x: dict) -> float:
    c = _cell(x["res"].get("t_vs_base"), "{}")
    try:
        return abs(float(c))
    except ValueError:
        return 0.0


def _plain(x: dict) -> str:
    """One row as a sentence: '20거래일 동안 … 3.25% 덜 오름 · 우연 범위'."""
    r = x["res"]
    b, h = _bundle(x)
    bp = float(r["vs_base_bp"])
    word = "더 오름" if bp > 0 else "덜 오름(또는 더 내림)" if bp < 0 else "차이 없음"
    return (f"{b}: 다음 거래일 시가에 사서 {h}거래일 보유하면 같은 캠페인의 "
            f"다른 종목들 평균보다 {abs(bp) / 100:.2f}% {word} — {_strength(x)}")


def _camp_row(x: dict) -> str:
    r = x["res"]
    if not _ok(x):
        why = _esc(x.get("reason") or "결과 없음")
        return (f"<tr><td class='name'>{_esc(x['name'])}</td>"
                f"<td colspan='9'>— <span class='help'>({why})</span></td></tr>")
    t, tn = _cell(r.get("t_vs_base"), "{:+.2f}"), _cell(r.get("t_vs_base_naive"), "{:+.2f}")
    q = _cell(r.get("q_bh"), "{:.2f}")
    # Stock alpha_events v7 (#1497): size-matched comparison, domestic only.
    # Reference column — the ⭐/FLAGGED verdict does not use it.
    sz = _pct(r.get("vs_size_bp"))
    if sz != "—":
        sz += (f" <span class='help'>(t {_esc(_cell(r.get('t_vs_size'), '{:+.2f}'))}"
               f" · {_esc(_cell(r.get('n_dates_size')))}일)</span>")
    period = (f"{r.get('sample_from') or '—'} ~ {r.get('sample_to') or '—'}")
    # Owner 2026-12-23 (via Stock): FLAGGED rows went unnoticed — badge +
    # reason on screen (phones show no tooltip) + dimmed numbers. Display only.
    fl = bool(x.get("flagged"))
    flag = (f" <span class='flag'>⚠ FLAGGED</span><span class='flag-why'>"
            f"{_esc(r.get('flag_reason') or '사건 날짜가 30일 미만')}</span>" if fl else "")
    cls = " class='flagged'" if fl else ""
    return (f"<tr{cls} title='{_esc(_plain(x))}'>"
            f"<td class='name'>{_esc(x['name'])}{flag}</td>"
            f"<td>{_esc(_cell(r.get('h')))}</td>"
            f"<td class='dim'><b>{_esc(_pct(r.get('vs_base_bp')))}</b></td>"
            f"<td class='dim'>{_esc(t)} <span class='help'>({_esc(tn)})</span></td>"
            f"<td class='dim'>{_esc(q)}</td>"
            f"<td class='dim'>{sz}</td>"
            f"<td>{_esc(_cell(r.get('n_dates')))}</td>"
            f"<td>{_esc(_cell(r.get('n_indep')))}</td>"
            f"<td>{_esc(_cell(r.get('n_events')))}</td>"
            f"<td>{_esc(period)}</td></tr>")


_CAMP_HEAD = ("<div class='tw'><table><thead><tr><th class='name'>묶음</th>"
              "<th>h(일)</th><th>전체 대비 %</th><th>t (보정 전)</th><th>q</th>"
              "<th>규모 맞춤</th><th>날짜 수</th><th>독립 구간</th><th>사건 수</th><th>기간</th></tr></thead><tbody>")

# What each campaign compares, in plain words. Facts from the runner
# (stock bot/alpha_events.py); one line each so a wrong line is easy to spot.
_CAMP_PLAIN = {
    "dart_events": "어떤 <b>종류의 공시</b>가 난 종목이, 같은 날 공시가 난 다른 종목들 평균보다 "
                   "그 뒤 더 올랐나·덜 올랐나를 본다. 공시 날 다음 거래일 시가에 사서 h거래일 뒤 시가에 판다고 친다.",
    "research_targets": "증권사 리포트가 <b>목표가를 올린·내린·유지한</b> 종목이, 같은 날 리포트가 나온 "
                        "다른 종목들보다 더 올랐나를 본다. 상향·하향은 같은 증권사의 직전 목표가와 비교한다.",
    "kg_propagation": "관계로 엮인 회사 A 가 하루에 ±5% 넘게 움직였을 때, 연결된 회사 B 를 그 뒤에 사면 "
                      "B 가 A 를 따라가나를 본다(공급·거래 / 경쟁 / 기타 관계별).",
    "inst_persistence": "기관이 많이 사들인 종목(순매수 강도·전환·5일 연속 TOP 10, 시총 구간별)이 그 뒤 "
                        "더 오르나를 본다. 대조군 = 기관이 가장 많이 판 하위 10.",
    "mention_contrarian": "내 종목(보유·관심) 중 그날 <b>뉴스 언급이 가장 많은 10%</b>와 <b>가장 적은 10%</b>를 "
                          "비교한다. 가설 = 많이 언급된 쪽은 덜 오르고 적게 언급된 쪽은 더 오른다. "
                          "가설을 2026-12-15 에 미리 적었으므로 그 뒤 자료인 '확인(등록 후)' 줄로만 판정한다.",
    "export_yoy": "수출입 대시보드의 <b>관세청 품목 수출 YoY</b>(그 품목의 그 달 수출이 작년 같은 달보다 몇 % 늘었나)로 "
                  "그 품목의 관련 상장사를 나눠, 관세청 확정치가 나오는 날(다음 달 15일로 추정) 다음 거래일부터 더 올랐나를 "
                  "본다. 품목→회사 연결은 수출입 대시보드의 관련기업 목록 그대로라, 그 품목이 회사 매출에서 얼마인지는 모른다. "
                  "과거 몇 년치는 관세청에서 한 번에 받아 채운다(백필). 다만 품목→회사 목록은 <b>지금</b> 고른 것이라 과거에 "
                  "대 보면 실제보다 좋아 보일 수 있다 — 그래서 '탐색(과거)' 줄과 목록을 고정한 뒤의 '확인(이후)' 줄을 따로 본다.",
    "mention_market": "⑤ 와 같은 가설을 <b>내가 안 보는 상장사</b>로 다시 시험한다. ⑤ 의 가설은 내 종목을 보다 "
                      "세웠으므로 내 종목으로 확인하면 답을 보고 문제를 낸 셈이다 — 그래서 '유니버스 밖' 줄로 판정한다.",
    "ir_events": "<b>IR(기업설명회)을 한 종목</b>이 그 뒤 더 올랐나를 본다. 날짜 = KIND IR자료실에 그 IR 이 "
                 "올라온 날(집 PC 가 목록을 받아 온다, 2018년부터). 비교 대상은 <b>같은 날 IR 이 없던 IR 기업</b>"
                 "(최근 30일 IR 없음, 날마다 20곳 고정 추첨) — 그래서 'IR 전체' 줄이 + 면 IR 자체가 효과가 있다는 뜻이다. "
                 "IR 을 <b>알린</b> 공시일 기준은 ① 의 '분류:IR' 줄이다.",
    # Checked against Stock bot/alpha_events.py `_flow_events` (2026-12-24):
    # 외국인·기관 separate groups, strength = net buy ÷ market cap, three
    # cap tiers, 250 sessions filled 150 KRX tables per run.
    "foreign_flow": "<b>외국인이(또는 기관이) 많이 사들인 종목</b>이 그 뒤 더 오르나를 본다. 외국인과 기관은 "
                    "따로 잰다. 많이 샀다 = <b>순매수대금 ÷ 시가총액</b>이 큰 순서로 TOP 10, 시가총액 3구간"
                    "(1조 이상 · 5천억~1조 · 5천억 미만)마다 따로 뽑는다. 대조군 = 같은 날·같은 구간에서 "
                    "가장 많이 판 하위 10. 자료는 KRX 최근 약 1년(250거래일)인데, 한 번 실행에 KRX 표를 "
                    "150개까지만 받아서(하루치 = 표 3개) 1년이 다 차려면 대여섯 번 실행이 필요하다 — "
                    "그 전 결과는 최근 날짜만으로 잰 것이다.",
}
# Campaigns that test a pre-written hypothesis: which rows judge it.
_HYPO_ROWS = {"mention_contrarian": "확인(등록 후)", "mention_market": "유니버스 밖"}


def _hypo_html(c: dict, tag: str) -> str:
    """⑤⑦ hypothesis check: top 10% should be −, bottom 10% +."""
    rows = [x for x in c["rows"] if tag in str(x.get("name") or "")]
    ok = [x for x in rows if _ok(x)]
    if not ok:
        return (f"<li>가설 판정: <b>아직 표본 없음</b> — '{_esc(tag)}' 줄이 {len(rows)}개 있지만 "
                "h거래일 뒤 시세가 아직 없다(시간이 지나면 채워진다).</li>")

    def want(x):
        b = _bundle(x)[0]
        return -1 if "상위" in b else 1 if "하위" in b else 0
    sgn = lambda x: (float(x["res"]["vs_base_bp"]) > 0) - (float(x["res"]["vs_base_bp"]) < 0)
    aimed = [x for x in ok if want(x)]
    match = [x for x in aimed if sgn(x) == want(x)]
    sig_ok = [x for x in match if x.get("significant")]
    sig_bad = [x for x in aimed if x.get("significant") and sgn(x) != want(x)]
    if sig_bad:
        verdict = f"<b>가설과 반대</b> 방향의 유의한 줄 {len(sig_bad)}개"
    elif sig_ok:
        verdict = f"<b>가설 지지</b> — 가설 방향으로 유의한 줄 {len(sig_ok)}개"
    else:
        verdict = "<b>아직 확인 안 됨</b> — 유의한 줄 없음(우연과 구별 안 됨)"
    return (f"<li>가설 판정('{_esc(tag)}' 줄 {len(ok)}개): 방향이 가설대로인 줄 {len(match)}/{len(aimed)} · "
            f"{verdict}</li>")


def _glossary_html() -> str:
    """How to read the columns — once for all campaigns, not on every card."""
    li = []
    li.append("<li>'전체 대비 %' = 같은 캠페인에서 <b>같은 날 다른 사건으로 산 종목 평균</b>(그 묶음 "
              "종목은 뺌)보다 몇 % 더(+)·덜(−) 올랐나. 시장 전체가 아니라 같은 캠페인 안의 비교다. "
              "같은 날 다른 사건이 없으면 그날은 판정에서 빠진다.</li>")
    li.append("<li>'독립 구간' = 서로 겹치지 않는 h일 구간 수(30 미만이면 FLAGGED). "
              "'q' = 여러 묶음을 한꺼번에 시험한 걸 감안한 우연 확률(작을수록 믿을 만함).</li>")
    li.append("<li><span class='flag'>⚠ FLAGGED</span> = 표본(판정 날짜 또는 서로 겹치지 않는 "
              "구간)이 30개 미만이라 아직 판단하지 않음. 수치가 커도 우연일 수 있다(그 줄 숫자는 흐리게 표시).</li>")
    li.append("<li>'규모 맞춤' = 같은 날·같은 시총 5분위 다른 사건 대비(국내만, 괄호는 t · 날짜 수). "
              "'전체 대비'와 방향이 같으면 소형주 쏠림으로 설명되지 않는다. 판정(⭐) 조건은 아니다.</li>")
    # Owner 2026-12-18: "왜 기간이 다 달라? 오늘이나 어제가 마지막이어야 하지 않아?"
    # sample_from/to are entry dates of events whose h-day exit bar already exists
    # (stock bot/alpha_events.py event_returns), so a longer h ends earlier.
    li.append("<li>'기간' = <b>산 날</b>(사건 다음 거래일)의 처음 ~ 마지막. h거래일 뒤 시세가 이미 나온 "
              "사건만 넣으므로 h 가 길수록 끝 날짜가 이르다(h20 은 약 한 달 전까지). 최근 사건은 "
              "h거래일이 지나면 자동으로 들어간다.</li>")
    return ("<details><summary>📖 용어·판정 기준</summary>"
            "<p class='help'>판정 기준 = 전체 대비 % (100bp = 1%) · "
            "유의 = |t(겹침 보정)|≥3 · 판정 날짜≥30 · 서로 겹치지 않는 h일 구간≥30 · "
            "전반/후반 같은 부호 (러너 판정). " + _STRAT_NOTE + "</p>"
            "<ul class='chk plain'>" + "".join(li) + "</ul></details>")


def _camp_plain_html(c: dict) -> str:
    """💬 쉬운 해석 — what the card compares and what it says so far."""
    li = []
    intro = _CAMP_PLAIN.get(c["name"])
    if intro:
        li.append(f"<li>무엇을 보나: {intro}</li>")
    if c["name"] in _HYPO_ROWS:
        li.append(_hypo_html(c, _HYPO_ROWS[c["name"]]))
    ok = [x for x in c["rows"] if _ok(x)]
    if c["sig_rows"]:
        li += [f"<li>⭐ {_esc(_plain(x))}</li>" for x in c["sig_rows"][:5]]
        if len(c["sig_rows"]) > 5:
            li.append(f"<li>… 유의 묶음 {len(c['sig_rows']) - 5}개 더(표)</li>")
        # Bundles with no significant horizon are still measured — name them,
        # or a card listing 5 stars reads as "only these exist" (owner
        # 2026-12-18: "계약이나 신규투자 등등 더 있지 않아?").
        sig_b = {_bundle(x)[0] for x in c["sig_rows"]}
        rest = sorted({_bundle(x)[0] for x in ok} - sig_b)
        if rest:
            li.append(f"<li>그 밖에 잰 묶음 {len(rest)}개는 아직 우연 범위: "
                      f"{_esc(' · '.join(rest[:20]))}{' …' if len(rest) > 20 else ''}"
                      f" — 숫자는 아래 '전체 {c.get('total', len(c['rows']))}행'을 펼쳐 보기</li>")
    elif ok:
        live = [x for x in ok if not x.get("flagged")]
        if live:
            x = max(live, key=_abs_t)
            li.append("<li>지금까지 결론: 우연과 구별되는 차이 <b>없음</b>. 가장 큰 쪽도 "
                      f"{_esc(_plain(x))}</li>")
        else:
            li.append("<li>지금까지 결론: 모든 줄이 판정 날짜나 독립 구간 30 미만이라 <b>판단 보류</b>"
                      " — 숫자가 커 보여도 며칠치라 믿을 수 없다.</li>")
    return ("<details><summary>💬 쉬운 해석</summary><ul class='chk plain'>"
            + "".join(li) + "</ul></details>")


_MARKS = "①②③④⑤⑥⑦⑧⑨"
_CAMP_SHORT = {
    "dart_events": "공시 종류별", "research_targets": "증권사 목표가 변경",
    "kg_propagation": "연결된 회사가 크게 움직인 뒤", "inst_persistence": "기관 순매수",
    "mention_contrarian": "뉴스 언급 많은·적은 내 종목", "export_yoy": "품목 수출 증가율",
    "mention_market": "뉴스 언급 많은·적은 다른 종목", "ir_events": "IR(기업설명회) 이후",
    "foreign_flow": "외국인·기관 순매수 강도"}
_VALID_MAX = 6  # bundles per campaign on the open table; the rest are in the card


def _camp_label(i: int, c: dict) -> str:
    mk = _MARKS[i] if i < len(_MARKS) else ""
    return f"{mk} {_esc(_CAMP_SHORT.get(c['name']) or c.get('title') or c['name'])}"


def _bundle_ko(camp: str, b: str) -> str:
    """'톤:호재' → '호재 공시'. Unknown names pass through unchanged."""
    if camp != "dart_events":
        return b
    if b == "톤:없음":
        return "호재·악재 표시 없는 공시"
    kind, sep, rest = b.partition(":")
    if not sep or kind not in ("톤", "분류"):
        return b
    return rest if rest.endswith(("공시", "보고서")) else f"{rest} 공시"


def _judged(camp: str, x: dict) -> bool:
    """False for 탐색 rows: the hypothesis was written from that sample (⑤⑦)
    or the item list was picked with hindsight (⑥), so a ⭐ there proves
    nothing — it stays in the card but not on the open table."""
    tag = _HYPO_ROWS.get(camp)
    return "탐색" not in x["name"] and (not tag or tag in x["name"])


def _valid_html(camps: list[dict] | None) -> str:
    """⭐ 지금 유효한 것 — the only open section: one row per bundle that
    passed the runner's gates, one column per holding period."""
    head = "<section><h2>⭐ 지금 유효한 것</h2>"
    if camps is None:
        return head + "<div class='empty'>⚠️ 읽기 실패 (로그 확인)</div></section>"
    groups, none, wait, bad = [], [], [], []
    explore = 0
    for i, c in enumerate(camps):
        mk = _MARKS[i] if i < len(_MARKS) else c["name"]
        if not c.get("ran"):
            wait.append(mk)
            continue
        if c.get("read_error") and not c.get("rows"):
            bad.append(mk)
            continue
        good = [x for x in c["sig_rows"] if _ok(x) and _judged(c["name"], x)]
        explore += sum(1 for x in c["sig_rows"] if not _judged(c["name"], x))
        if not good:
            none.append(mk)
            continue
        by: dict[str, dict[str, dict]] = {}
        for x in good:  # sig_rows is |t|-sorted, so bundles keep that order
            b, h = _bundle(x)
            by.setdefault(b, {})[h] = x
        groups.append((i, c, by))
    foot = []
    if none:
        foot.append(f"아직 없음 {''.join(none)}")
    if wait:
        foot.append(f"실행 전 {''.join(wait)}")
    if explore:
        foot.append(f"탐색용이라 뺀 줄 {explore}개")
    if bad:
        foot.append(f"⚠️ 읽기 실패 {''.join(bad)}")
    foot_html = f"<div class='legend'>{' · '.join(foot)}</div>" if foot else ""
    if not groups:
        return (head + "<div class='empty'>우연과 구별되는 결과가 아직 없어.</div>"
                + foot_html + "</section>")
    hs = sorted({h for _, _, by in groups for r in by.values() for h in r},
                key=lambda h: int(h) if h.isdigit() else 999)
    body, small = [], False
    for i, c, by in groups:
        body.append(f"<tr><td class='sum' colspan='{len(hs) + 1}'>"
                    f"{_camp_label(i, c)}</td></tr>")
        for b, r in list(by.items())[:_VALID_MAX]:
            tds = []
            for h in hs:
                x = r.get(h)
                if not x:
                    tds.append("<td class='off'>·</td>")
                    continue
                # size-matched result pointing the other way = maybe just a
                # small-cap tilt; say so on the number itself.
                sz = x["res"].get("vs_size_bp")
                flip = (_cell(sz) != "—"
                        and float(sz) * float(x["res"]["vs_base_bp"]) < 0)
                small = small or flip
                tds.append(f"<td title='{_esc(_plain(x))}'><b>"
                           f"{_esc(_pct(x['res']['vs_base_bp']))}</b>"
                           f"{' △' if flip else ''}</td>")
            body.append(f"<tr><td class='name'>{_esc(_bundle_ko(c['name'], b))}</td>"
                        + "".join(tds) + "</tr>")
        if len(by) > _VALID_MAX:
            body.append(f"<tr><td class='name off' colspan='{len(hs) + 1}'>외 "
                        f"{len(by) - _VALID_MAX}개 — 아래 캠페인 상세</td></tr>")
    how = ("<details><summary>읽는 법</summary><ul class='chk plain'>"
           "<li>숫자 = 다음 거래일 시가에 사서 그 기간 보유했을 때, <b>같은 날 같은 캠페인의 "
           "다른 종목 평균</b>보다 몇 % 더(+)·덜(−) 올랐나. 시장 지수 대비가 아니다.</li>"
           "<li>'1일 뒤' = 거래일 기준. '·' = 그 기간은 아직 우연과 구별되지 않거나 표본이 부족함.</li>"
           "<li>과거 평균이라 다음에도 같다는 보장은 없다. 여러 묶음을 한꺼번에 시험했으므로 "
           "일부는 우연히 통과했을 수 있다(q 값은 캠페인 상세에).</li>"
           + ("<li>△ = 시가총액이 비슷한 종목끼리 비교하면 방향이 반대. 소형주 쏠림일 수 "
              "있다.</li>" if small else "")
           + ("<li>탐색용 줄 = 가설이나 목록을 만드는 데 쓴 자료(⑤⑥⑦)라 증거로 치지 "
              "않는다.</li>" if explore else "") + "</ul></details>")
    return (head + "<div class='tw'><table class='valid'><thead><tr><th class='name'>묶음</th>"
            + "".join(f"<th>{_esc(h)}일 뒤</th>" for h in hs)
            + "</tr></thead><tbody>" + "".join(body) + "</tbody></table></div>"
            + foot_html + how + "</section>")


def _load_campaigns() -> list[dict] | None:
    from ..analysis import lab as L
    try:
        return L.campaigns()
    except Exception:
        log.exception("alpha campaigns failed")
        return None


def _guard(fn, camps, title: str) -> str:
    """Odd runner data must not stop the whole page."""
    try:
        return fn(camps)
    except Exception:
        log.exception("alpha section render failed: %s", title)
        return f"<section><h2>{title}</h2><div class='empty'>읽기 실패 (로그 확인)</div></section>"


def _campaigns_html(camps: list[dict] | None) -> str:
    """①~⑨ event campaigns (~/alpha_campaigns/<name>), one fold each."""
    title = "🎯 이벤트 캠페인 ①~⑨ 상세"
    if camps is None:
        return _fold(title, "⚠️ 읽기 실패 (로그 확인)", "")
    out = []
    for i, c in enumerate(camps):
        label = _camp_label(i, c)
        full = f"<p class='help'>{_esc(c.get('title') or c['name'])} ({_esc(c['name'])})</p>"
        if not c.get("ran"):
            peek, body = "아직 실행 전", full
        elif c.get("read_error") and not c.get("rows"):
            peek, body = "⚠️ 읽기 실패", full + ("<div class='help'>experiments.db 를 "
                                            "읽지 못함 (로그 확인)</div>")
        else:
            n, fn = len(c["sig_rows"]), c["flagged_n"]
            ok = sum(1 for x in c["sig_rows"] if _judged(c["name"], x))
            peek = ((f"⭐ {ok}" if ok else "유의 없음") + f" / {c['total']}행"
                    + (f" · 탐색용 유의 {n - ok}" if n > ok else "")
                    + (f" · 표본 부족 {fn}" if fn else ""))
            body = full
            if n:
                body += (_CAMP_HEAD + "".join(_camp_row(x) for x in c["sig_rows"])
                         + "</tbody></table></div>")
            body += _camp_plain_html(c)
            if c["rows"]:
                body += (f"<details><summary>전체 {c['total']}행</summary>"
                         + _CAMP_HEAD + "".join(_camp_row(x) for x in c["rows"])
                         + "</tbody></table></div></details>")
            if c.get("milestone"):
                body += (f"<details><summary>📝 최신 마일스톤 "
                         f"({_esc(c['milestone_name'])})</summary>"
                         f"<pre class='doc'>{_esc(c['milestone'])}</pre></details>")
        out.append(f"<details class='card camp'><summary>{label}"
                   f"<span class='peek'>{peek}</span></summary>{body}</details>")
    ran = sum(1 for c in camps if c.get("ran"))
    return _fold(title, f"{ran}/{len(camps)}개 실행됨", "".join(out) + _glossary_html())


def _dropped_html(dropped: list) -> str:
    """What the Alpha filters took out of this table, and why (2026-12-15)."""
    if not dropped:
        return ""
    by: dict[str, list[str]] = {}
    for name, why in dropped:
        kind = "한/영 중복" if why.startswith("한/영 중복") else why
        by.setdefault(kind, []).append(
            f"{name} → {why.split('→', 1)[1].strip()}" if kind == "한/영 중복"
            else name)
    parts = [f"{k} {len(v)}개({', '.join(v[:4])}{' …' if len(v) > 4 else ''})"
             for k, v in by.items()]
    return ("<p class='help'>제외: " + _esc(" · ".join(parts))
            + " — 날짜·금액·보고서·분류명은 종목이 아니라 빼고, 한글·영문으로 "
            "같은 대상은 순위가 높은 쪽만 남김.</p>")


def _names(rows: list[dict], n: int = 3) -> str:
    """Fold peek: the first few names, so the list is worth opening or not."""
    if not rows:
        return "없음"
    return (_esc(" · ".join(r["name"][:20] for r in rows[:n]))
            + (f" 외 {len(rows) - n}" if len(rows) > n else ""))


def _page(token: str) -> str:
    from ..analysis import signals as S
    t = _esc(token)
    today = S._today()
    cov = S.coverage(90, today)
    chk = S.checks(today, cov)
    drop_sur: list = []
    drop_new: list = []
    sur = S.surges(20, today, dropped=drop_sur)
    new = S.newcomers(15, 7, today, dropped=drop_new)
    ser = S.series([r["key"] for r in sur], 35, today)
    st: dict = {}
    n_ent = 0
    first = ""
    bf_done = 0
    if S.DB.exists():
        with S._rconn() as c:
            st = {r["k"]: r["v"] for r in c.execute("SELECT k, v FROM state")}
            n_ent = c.execute("SELECT COUNT(*) FROM ent WHERE docs >= ?",
                              (S.EXPORT_MIN_DOCS,)).fetchone()[0]
            first = c.execute("SELECT MIN(date) FROM daily").fetchone()[0] or ""
            bf_done = c.execute("SELECT COUNT(*) FROM bf_done").fetchone()[0]
    last_id = int(st.get("last_edge_id", "0") or 0)
    max_id = int(st.get("max_seen_id", "0") or 0)
    # 새 문서 집계 = live KG edges folded so far (last_edge_id/max_seen_id).
    # It used to sit under the 과거 데이터 적재 label and read 완료 while the
    # pre-KG backfill was still extracting (2026-12-18, user: "라벨 고쳐줘").
    prog = "–" if not max_id else (
        "완료" if last_id >= max_id else f"{last_id * 100 // max_id}%")
    bf_prog = _backfill_progress(st, bf_done)
    upd = (st.get("updated_at", "") or "–")[:16].replace("T", " ")

    nav = " ".join(
        f"<a class='nav' href='/{t}/{p}'>{label}</a>" for p, label in (
            ("", "🧠 Archive"), ("kg/", "🕸 KG"), ("wiki/", "📚 Wiki"),
            ("notes/", "📒 Note"), ("links/", "🔖 Links"),
            ("universe/", "🌌 Universe"), ("tenbagger/", "🔟 텐배거"),
            ("compass/", "🧭 연구나침반"),
            ("commands/", "📋 Commands")))

    # 신규 = first seen inside the 35-day sparkline window.
    new_cut = (S._date.fromisoformat(today)
               - S.timedelta(days=34)).isoformat()
    if sur:
        rows = "".join(
            f"<tr><td class='rank'>{i}</td><td class='name'>{_esc(r['name'])}"
            f"{' <span class=badge>신규</span>' if r['first_date'] >= new_cut else ''}"
            f"</td><td>{r['recent']}</td><td>{r['base']}</td>"
            f"<td><b>{r['score']:.1f}</b></td><td>{r['new_links']}</td>"
            f"<td>{_spark(ser.get(r['key'], []))}</td></tr>"
            for i, r in enumerate(sur, 1))
        surge_html = (
            "<div class='tw'><table><thead><tr><th>#</th>"
            "<th class='name'>대상</th><th>최근 7일</th><th>직전 28일</th>"
            "<th>급증 점수</th><th>새 연결</th><th>35일 추이</th></tr></thead>"
            f"<tbody>{rows}</tbody></table></div>")
    else:
        surge_html = ("<div class='empty'>아직 급증 대상이 없어 — 새 문서 집계가 "
                      "끝나면 채워져.</div>")
    if new:
        new_html = "<div class='tw'><table><thead><tr><th class='name'>대상</th>" \
            "<th>처음 본 날</th><th>문서</th></tr></thead><tbody>" + "".join(
                f"<tr><td class='name'>{_esc(r['name'])}</td>"
                f"<td>{_esc(r['first_date'])}</td><td>{r['docs']}</td></tr>"
                for r in new) + "</tbody></table></div>"
    else:
        new_html = "<div class='empty'>최근 7일에 처음 등장한 대상(문서 2건 이상) 없음</div>"
    icon = {"ok": "✅", "warn": "⚠️", "info": "ℹ️"}
    chk_html = "<ul class='chk'>" + "".join(
        f"<li><span class='st-{_esc(c['status'])}'>{icon.get(c['status'], '•')}</span> "
        f"<b>{_esc(c['name'])}</b> {_esc(c['detail'])}</li>" for c in chk) + "</ul>"
    warn = [c["name"] for c in chk if c["status"] == "warn"]
    chk_peek = f"⚠️ {_esc(' · '.join(warn))}" if warn else "✅ 이상 없음"
    camps = _load_campaigns()
    exp = f"/{t}/alpha/export"
    return (
        "<!DOCTYPE html><html lang='ko'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<title>🧪 Alpha Lab</title><style>{_CSS}</style>"
        f"<script>{_THEME_JS}</script></head><body><div class='layout'>"
        "<header><h1>🧪 Alpha Lab <span class='badge'>분석 전용 · ₩0</span></h1>"
        f"<div class='sub'>{nav}</div></header>"
        f"{_guard(_valid_html, camps, '⭐ 지금 유효한 것')}"
        f"{_guard(_campaigns_html, camps, '🎯 이벤트 캠페인')}"
        f"{_lab_html()}"
        + _fold("🔥 언급 급증 Top 20", _names(sur), f"{surge_html}"
                "<p class='help'>최근 7일 동안 언급한 문서 수를 직전 28일 평소 수준과 비교. "
                "점수 = 최근 7일 ÷ (평소 7일치 + 1), 1.5 이상만. 늦게 읽은 옛 문서는 빼고 셈. "
                f"새 연결 = 처음 보는 상대와 엮인 횟수.</p>{_dropped_html(drop_sur)}")
        + _fold("🌱 처음 등장 (최근 7일)", _names(new), f"{new_html}"
                "<p class='help'>KG에 처음 나타난 이름 중 문서 2건 이상.</p>"
                f"{_dropped_html(drop_new)}")
        + _fold("🛡 데이터 상태", chk_peek,
                f"<h3>검증 체크</h3>{chk_html}"
                "<p class='help'>분석 전에 \"미래를 몰래 보지 않았나, 빠진 날을 0으로 "
                "착각하지 않았나\"를 데이터로 확인한 결과.</p>"
                f"<h3>수집 커버리지 (최근 90일)</h3>{_coverage_svg(cov)}"
                "<p class='help'>그날 들어온 문서와 KG가 실제로 읽은 문서. 빨강·주황인 날의 "
                "숫자는 '조용한 날'이 아니라 '빠진 날'이야.</p>"
                "<div class='stats'>"
                "<div class='card'><div class='label'>추적 대상(문서 3건+)</div>"
                f"<div class='value'>{n_ent:,}</div></div>"
                "<div class='card'><div class='label'>데이터 시작일</div>"
                f"<div class='value'>{_esc(first or '–')}</div></div>"
                "<div class='card'><div class='label'>과거 데이터 적재 "
                "(KG 시작 이전 문서)</div>"
                f"<div class='value'>{bf_prog}</div></div>"
                "<div class='card'><div class='label'>새 문서 집계</div>"
                f"<div class='value'>{prog}</div></div>"
                "<div class='card'><div class='label'>마지막 집계 (KST)</div>"
                f"<div class='value' style='font-size:15px'>{_esc(upd)}</div></div></div>")
        + _fold("📤 stock 연결", "CSV 내려받기",
                f"<p><a href='{exp}/mentions_daily.csv'>mentions_daily.csv</a> · "
                f"<a href='{exp}/coverage.csv'>coverage.csv</a> · "
                f"<a href='{exp}/checks.json'>checks.json</a></p>"
                "<p class='help'>stock 쪽 알파랩은 위 CSV를 입력으로 읽어. 매시 갱신(과거 "
                "적재가 끝난 뒤부터). 같은 VM이면 파일을 바로 읽으면 돼:</p>"
                "<pre>~/Thesis/data/alpha/mentions_daily.csv\n"
                "~/Thesis/data/alpha/coverage.csv\n"
                "~/Thesis/data/alpha/signals.db   (읽기 전용으로만 열 것)</pre>"
                "<p class='help'>열: <code>date, entity, docs, late_docs, edges, new_links, "
                "first_seen</code>. 규칙: <b>t일 숫자는 t+1 거래일 시가부터</b> 사용 · "
                "coverage의 flag가 gap/low인 날은 결측 처리 · <code>docs - late_docs</code>를 "
                "신호로.</p>") +
        f"<div class='legend'>생성 {datetime.now(S.KST).strftime('%Y-%m-%d %H:%M')} "
        f"KST</div></div><script src='/{t}/console.js' defer></script>"
        "</body></html>")


def _signature(token: str) -> str:
    from ..analysis import signals as S
    parts = [token, datetime.now(S.KST).strftime("%Y-%m-%d %H")]
    try:
        from ..analysis import lab as L
        parts.append(L.signature())
    except Exception:
        parts.append("lab?")
    for p in (S.DB, Path(str(S.DB) + "-wal")):
        try:
            s = p.stat()
            parts.append(f"{s.st_mtime_ns}:{s.st_size}")
        except OSError:
            parts.append("-")
    return hashlib.sha1("|".join(parts).encode()).hexdigest()


def render_alpha(token: str) -> bool:
    """Write <token>/alpha/index.html when its inputs moved."""
    global _SIG
    if not token:
        return False
    out_dir = Path(config.DATA_DIR) / "dashboard" / token / "alpha"
    idx = out_dir / "index.html"
    sig = _signature(token)
    if sig == _SIG and idx.exists():
        return False
    out_dir.mkdir(parents=True, exist_ok=True)
    html = _page(token)
    tmp = out_dir / f"index.html.{os.getpid()}.tmp"
    tmp.write_text(html, encoding="utf-8")
    os.replace(tmp, idx)
    _SIG = sig
    return True
