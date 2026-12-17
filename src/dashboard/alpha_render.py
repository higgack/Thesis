"""🧪 Alpha Lab — the analysis-only dashboard page (owner 2026-12-14).

Separate from the browse pages on purpose ("이건 분석용이라서 따로 다루고
싶어"): it shows numbers derived from the KG, not the documents
themselves. Static `<token>/alpha/index.html`, rewritten only when
data/alpha/signals.db moved or the KST hour changed (the windows are
date-relative). All numbers come from src/analysis/signals.py; this file
only lays them out. Colours are design tokens only (DESIGN.md).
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
.camp{margin:10px 0}
section{background:var(--panel);border:1px solid var(--border);border-radius:12px;
padding:16px 18px;margin:16px 0;box-shadow:var(--shadow)}
section h2{font-size:17px;margin:0 0 4px;color:var(--heading)}
section .help{font-size:12.5px;color:var(--muted);margin:0 0 12px}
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
section h3{font-size:14.5px;margin:16px 0 6px;color:var(--heading)}
details{margin-top:10px} summary{cursor:pointer;color:var(--accent);font-size:13.5px}
pre.doc{white-space:pre-wrap;word-break:break-word;max-height:480px;overflow-y:auto}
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


def _lab_html() -> str:
    """🧪 실험 결과 — never lets odd runner data stop the whole page."""
    try:
        return _lab_html_body()
    except Exception:
        log.exception("alpha lab section render failed")
        return ("<section><h2>🧪 실험 결과 (stock 알파랩)</h2>"
                "<div class='empty'>읽기 실패 (로그 확인)</div></section>")


def _lab_html_body() -> str:
    """🧪 실험 결과 — the ~/stock AlphaLab campaign on our signals."""
    from ..analysis import lab as L
    try:
        d = L.summary()
    except Exception:
        log.exception("alpha lab summary failed")
        d = {"connected": False, "reason": "읽기 실패 (로그 확인)"}
    head = ("<section><h2>🧪 실험 결과 (stock 알파랩)</h2>"
            "<p class='help'>stock 쪽 알파랩이 아래 언급 신호로 돌린 실험. "
            "이 캠페인 결과는 여기에만 보여. 진짜 결과표는 📝 마일스톤 리포트 — "
            "데이터가 28일 늘 때 번호가 오르고, 그 전엔 같은 번호를 매일 덮어써. "
            f"{_STRAT_NOTE}</p>")
    if not d.get("connected"):
        return (head + f"<div class='empty'>{_esc(d.get('reason', ''))} — stock 쪽 "
                "알파랩을 <code>--workspace ~/alpha_mentions</code> 로 돌리면 "
                "여기에 실험 현황·순위·플레이북이 나타나.</div>"
                + _campaigns_html() + "</section>")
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
    return (head + cards + "<h3>🏆 순위 Top 10</h3>" + board + att_html
            + extra + _campaigns_html() + "</section>")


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


def _camp_row(x: dict) -> str:
    r = x["res"]
    if r.get("status", "ok") != "ok" or _cell(r.get("vs_base_bp")) == "—":
        why = _esc(x.get("reason") or "결과 없음")
        return (f"<tr><td class='name'>{_esc(x['name'])}</td>"
                f"<td colspan='6'>— <span class='help'>({why})</span></td></tr>")
    t, tn = _cell(r.get("t_vs_base"), "{:+.2f}"), _cell(r.get("t_vs_base_naive"), "{:+.2f}")
    period = (f"{r.get('sample_from') or '—'} ~ {r.get('sample_to') or '—'}")
    flag = " <span class='help'>FLAGGED</span>" if x.get("flagged") else ""
    return (f"<tr><td class='name'>{_esc(x['name'])}{flag}</td>"
            f"<td>{_esc(_cell(r.get('h')))}</td>"
            f"<td><b>{_esc(_cell(r.get('vs_base_bp'), '{:+.1f}'))}</b></td>"
            f"<td>{_esc(t)} <span class='help'>({_esc(tn)})</span></td>"
            f"<td>{_esc(_cell(r.get('n_dates')))}</td>"
            f"<td>{_esc(_cell(r.get('n_events')))}</td>"
            f"<td>{_esc(period)}</td></tr>")


_CAMP_HEAD = ("<div class='tw'><table><thead><tr><th class='name'>묶음</th>"
              "<th>h(일)</th><th>전체 대비 bp</th><th>t (보정 전)</th>"
              "<th>날짜 수</th><th>사건 수</th><th>기간</th></tr></thead><tbody>")


def _campaigns_html() -> str:
    """①~⑦ event campaigns (~/alpha_campaigns/<name>)."""
    from ..analysis import lab as L
    try:
        camps = L.campaigns()
    except Exception:
        log.exception("alpha campaigns failed")
        return ("<h3>🎯 이벤트 캠페인 ①~⑦</h3>"
                "<div class='empty'>읽기 실패 (로그 확인)</div>")
    marks = "①②③④⑤⑥⑦"
    out = ["<h3>🎯 이벤트 캠페인 ①~⑦</h3><p class='help'>판정 기준 = 전체 대비 bp · "
           "유의 = |t(겹침 보정)|≥3 · 날짜≥30 · 전반/후반 같은 부호 (러너 판정). "
           "기본은 유의 묶음만, 전체 행은 펼쳐 보기. " + _STRAT_NOTE + "</p>"]
    for i, c in enumerate(camps):
        mk = marks[i] if i < len(marks) else ""
        out.append(f"<div class='card camp'><div class='label'>{mk} "
                   f"<b>{_esc(c.get('title') or c['name'])}</b> "
                   f"<span class='help'>({_esc(c['name'])})</span></div>")
        if not c.get("ran"):
            out.append("<div class='help'>아직 실행 전</div></div>")
            continue
        if c.get("read_error") and not c.get("rows"):
            out.append("<div class='help'>⚠️ experiments.db 를 읽지 못함 "
                       "(로그 확인)</div></div>")
            continue
        if c["sig_rows"]:
            out.append(_CAMP_HEAD + "".join(_camp_row(x) for x in c["sig_rows"])
                       + "</tbody></table></div>")
        else:
            out.append(f"<div class='help'>유의 묶음 없음 (총 {c['total']}행 · "
                       f"FLAGGED {c['flagged_n']}행)</div>")
        if c["rows"]:
            out.append(f"<details><summary>전체 {c['total']}행</summary>"
                       + _CAMP_HEAD + "".join(_camp_row(x) for x in c["rows"])
                       + "</tbody></table></div></details>")
        if c.get("milestone"):
            out.append(f"<details><summary>📝 최신 마일스톤 "
                       f"({_esc(c['milestone_name'])})</summary>"
                       f"<pre class='doc'>{_esc(c['milestone'])}</pre></details>")
        out.append("</div>")
    return "".join(out)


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
            ("universe/", "🌌 Universe"), ("commands/", "📋 Commands")))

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
    exp = f"/{t}/alpha/export"
    return (
        "<!DOCTYPE html><html lang='ko'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<title>🧪 Alpha Lab</title><style>{_CSS}</style>"
        f"<script>{_THEME_JS}</script></head><body><div class='layout'>"
        "<header><h1>🧪 Alpha Lab <span class='badge'>분석 전용 · ₩0</span></h1>"
        f"<div class='sub'>{nav}</div></header>"
        "<div class='stats'>"
        f"<div class='card'><div class='label'>추적 대상(문서 3건+)</div>"
        f"<div class='value'>{n_ent:,}</div></div>"
        f"<div class='card'><div class='label'>데이터 시작일</div>"
        f"<div class='value'>{_esc(first or '–')}</div></div>"
        f"<div class='card'><div class='label'>과거 데이터 적재 "
        "(KG 시작 이전 문서)</div>"
        f"<div class='value'>{bf_prog}</div></div>"
        f"<div class='card'><div class='label'>새 문서 집계</div>"
        f"<div class='value'>{prog}</div></div>"
        f"<div class='card'><div class='label'>마지막 집계 (KST)</div>"
        f"<div class='value' style='font-size:15px'>{_esc(upd)}</div></div></div>"
        f"{_lab_html()}"
        "<section><h2>🔥 언급 급증 Top 20</h2>"
        "<p class='help'>최근 7일 동안 언급한 문서 수를 직전 28일 평소 수준과 비교. "
        "점수 = 최근 7일 ÷ (평소 7일치 + 1), 1.5 이상만. 늦게 읽은 옛 문서는 빼고 셈. "
        "새 연결 = 처음 보는 상대와 엮인 횟수.</p>"
        f"{surge_html}{_dropped_html(drop_sur)}</section>"
        "<section><h2>🌱 처음 등장 (최근 7일)</h2>"
        "<p class='help'>KG에 처음 나타난 이름 중 문서 2건 이상.</p>"
        f"{new_html}{_dropped_html(drop_new)}</section>"
        "<section><h2>🛡 검증 체크</h2>"
        "<p class='help'>분석 전에 \"미래를 몰래 보지 않았나, 빠진 날을 0으로 "
        "착각하지 않았나\"를 데이터로 확인한 결과.</p>"
        f"{chk_html}</section>"
        "<section><h2>📅 수집 커버리지 (최근 90일)</h2>"
        "<p class='help'>그날 들어온 문서와 KG가 실제로 읽은 문서. 빨강·주황인 날의 "
        "숫자는 '조용한 날'이 아니라 '빠진 날'이야.</p>"
        f"{_coverage_svg(cov)}</section>"
        "<section><h2>📤 stock 연결</h2>"
        "<p class='help'>stock 쪽 알파랩은 아래 CSV를 입력으로 읽어. 매시 갱신(과거 "
        "적재가 끝난 뒤부터).</p>"
        f"<p><a href='{exp}/mentions_daily.csv'>mentions_daily.csv</a> · "
        f"<a href='{exp}/coverage.csv'>coverage.csv</a> · "
        f"<a href='{exp}/checks.json'>checks.json</a></p>"
        "<p class='help'>같은 VM이면 파일을 바로 읽으면 돼:</p>"
        "<pre>~/Thesis/data/alpha/mentions_daily.csv\n"
        "~/Thesis/data/alpha/coverage.csv\n"
        "~/Thesis/data/alpha/signals.db   (읽기 전용으로만 열 것)</pre>"
        "<p class='help'>열: <code>date, entity, docs, late_docs, edges, new_links, "
        "first_seen</code>. 규칙: <b>t일 숫자는 t+1 거래일 시가부터</b> 사용 · "
        "coverage의 flag가 gap/low인 날은 결측 처리 · <code>docs - late_docs</code>를 "
        "신호로.</p></section>"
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
