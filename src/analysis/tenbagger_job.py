"""🔟 텐배거 in the bot: start the collector, ask Claude what drove each
rise, and /tenbagger (owner only).

The collector (tenbagger.py) is a separate process. The stories use the
owner's Claude plan in bundles of 12; when Claude gives nothing usable,
Gemini (ANSWER_MODEL, paid) writes that bundle (owner 2026-12-27).
"""
from __future__ import annotations

import asyncio
import html
import json
import logging
import re
import sys
import time

from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes

from .. import config
from ..llm import claude_sub, gemini
from . import tenbagger as T
from .telegram import _dash_base

log = logging.getLogger(__name__)

BUNDLE = 12
_TRIES = 3
_child_lock = asyncio.Lock()
_gemini_off_until = 0.0
_round_task: asyncio.Task | None = None   # keeps the task alive

CATS = ("기술·제품 수요", "신약·임상", "원자재·업황", "실적 회복·구조조정",
        "정책·규제", "인수·지배구조", "테마·수급", "판단 불가")

# A fixed list: free wording would give "AI칩" and "AI 반도체" and nothing
# would link up. Same names for both countries on purpose.
THEMES = ("AI 반도체", "HBM·메모리", "반도체 장비·소재", "AI 데이터센터·서버",
          "광통신·네트워크", "전력기기·전력망", "원자력·SMR", "AI 소프트웨어",
          "클라우드·SaaS", "사이버보안", "양자컴퓨터", "로봇·자동화", "자율주행",
          "전기차", "2차전지", "태양광·풍력", "수소", "ESS", "우주항공", "방산",
          "드론·eVTOL", "조선", "비만치료제", "항암·신약", "유전자·세포치료",
          "의료기기·디지털헬스", "코로나 백신·진단", "가상자산·비트코인",
          "핀테크·플랫폼", "이커머스", "게임", "콘텐츠·엔터", "K-뷰티", "K-푸드",
          "석유·가스", "금·은", "구리·리튬·희토류", "우라늄", "해운", "건설·인프라",
          "밈주식", "정치 테마")

_SYSTEM = f"""너는 주식 시장을 오래 본 애널리스트다. 미국·한국·일본·대만·중국·홍콩 상장사가 저점에서 10배 오른 구간을 보고, 그 구간에 주가를 움직인 가장 큰 이유를 회사마다 한 줄로 적는다.

규칙
- 네가 확실히 아는 사실만 쓴다. 그 회사나 그 시기를 잘 모르면 분류는 「판단 불가」, 이유는 「-」로 둔다. 짐작으로 채우지 않는다.
- 함께 준 숫자(매출·순이익 변화)와 어긋나는 이유를 쓰지 않는다.
- 이유는 60자 안팎의 한국어 한 문장. 무슨 제품·사건·업황이었는지 구체적으로 쓴다. 투자 의견은 쓰지 않는다.
- 분류는 다음 중 하나를 그대로 쓴다: {" / ".join(CATS)}
- 테마는 그 상승 구간에 시장이 그 종목을 묶어 부르던 이름을 다음 목록에서 그대로 골라 쉼표로 1~2개 쓴다. 맞는 것이 없거나 모르면 「-」: {" / ".join(THEMES)}

출력은 회사마다 한 줄, 다른 말은 쓰지 않는다.
번호 | 분류 | 테마 | 이유

예시
1 | 기술·제품 수요 | AI 반도체 | 데이터센터용 AI GPU 수요가 폭증하며 매출과 이익이 함께 급증
2 | 판단 불가 | - | -"""

_LINE = re.compile(r"^\s*(\d+)\s*\|\s*([^|]+?)\s*\|\s*([^|]+?)\s*"
                   r"\|\s*(.+?)\s*$")


def _parse(text: str, n: int) -> dict[int, tuple[str, str, str]]:
    out: dict[int, tuple[str, str, str]] = {}
    for line in (text or "").splitlines():
        m = _LINE.match(line)
        if m and 1 <= int(m[1]) <= n and m[2] in CATS:
            th = [x for x in (y.strip() for y in m[3].split(","))
                  if x in THEMES][:2]
            out[int(m[1])] = (m[2], ",".join(th),
                              "" if m[4] == "-" else m[4][:160])
    return out


def _todo() -> list[dict]:
    """The biggest rises still without a story for their current episode.
    During the first round only companies whose figures have arrived: the
    prompt needs them."""
    if not T.REPORT.exists():
        return []
    rep = json.loads(T.REPORT.read_text(encoding="utf-8"))
    rows = [r for r in rep["rows"] if rep["done"] or r["d"] != T.D_NONE]
    with T.conn() as c:
        have = {r["sym"]: (r["key"], r["text"], r["tries"])
                for r in c.execute("SELECT sym, key, text, tries FROM story")}
    out = []
    for r in rows:
        k, text, tries = have.get(r["s"], ("", "", 0))
        if k == T.ep_key(r) and (text or tries >= _TRIES):
            continue
        out.append(r)
        if len(out) == BUNDLE:
            break
    return out


def _describe(i: int, r: dict) -> str:
    def money(v):
        if v is None:
            return "?"
        return (f"{v / 1e6:,.0f}백만달러" if r["mk"] == "US"
                else f"{v / 1e8:,.0f}억 {r.get('fc') or T.MARKETS[r['mk']]['cur']}")
    s = (f"{i}. {r['nm']} ({r['s']}, {T.MARKETS[r['mk']]['name']}, "
         f"{r['ind']}) 저점 {r['lo'][:7]} → 10배 {r['ach'][:7]}, "
         f"고점 {r['pk'][:7]} {r['x']}배")
    if r.get("by"):
        s += (f"; 매출 {money(r['r0'])}({r['by']}) → {money(r['r1'])}({r['ey']})"
              f", 순이익 {money(r['n0'])} → {money(r['n1'])}")
    return s


def _save(rows: list[dict], got: dict, model: str) -> None:
    with T.conn() as c:
        for i, r in enumerate(rows, 1):
            key = T.ep_key(r)
            if i in got:
                cat, themes, text = got[i]
                c.execute("INSERT OR REPLACE INTO story VALUES (?,?,?,?,?,0,?)",
                          (r["s"], key, cat,
                           text or "확실한 이유를 모른다고 답함", model,
                           themes))
            else:
                c.execute(
                    "INSERT INTO story VALUES (?,?,'','','',1,'')"
                    " ON CONFLICT(sym) DO UPDATE SET tries="
                    " CASE WHEN key=excluded.key THEN tries+1 ELSE 1 END,"
                    " key=excluded.key, cat='', text='', themes=''", (r["s"], key))


async def _spawn(*args: str) -> int:
    """Run the collector as a child; its log lines go to the bot's log."""
    p = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "src.analysis.tenbagger", *args)
    try:
        return await p.wait()
    finally:
        if p.returncode is None:     # bot is shutting down
            p.kill()


async def _round(bot) -> None:
    try:
        async with _child_lock:
            first = not (await asyncio.to_thread(T.get_state)).get("done")
            rc = await _spawn()
        log.info("tenbagger round ended (exit %s)", rc)
        if rc == 0 and first:
            await bot.send_message(
                config.TELEGRAM_OWNER_ID, await asyncio.to_thread(_text),
                parse_mode="HTML", disable_web_page_preview=True)
    except Exception:
        log.exception("tenbagger round failed")


def _old_report() -> bool:
    try:
        with open(T.REPORT, encoding="utf-8") as f:     # "v" comes first
            return f'{{"v":{T._REP_VER},' != f.read(6 + len(str(T._REP_VER)))
    except OSError:
        return False


async def _collect_job(ctx: ContextTypes.DEFAULT_TYPE) -> None:
    global _round_task
    if _child_lock.locked():
        return
    if not await asyncio.to_thread(T.due):
        # nothing to fetch, but the page's file predates a new field
        if await asyncio.to_thread(_old_report):
            async with _child_lock:
                await _spawn("publish")
        return
    # Not awaited: a round takes hours, and PTB waits for running jobs when
    # it stops, which would hold up every deploy.
    _round_task = asyncio.create_task(_round(ctx.bot))


async def _gemini(user: str) -> tuple[str, str] | None:
    """Backup for a bundle Claude did not deliver. A failed call (outage,
    timeout) pauses the backup for an hour instead of paying every 10 min."""
    global _gemini_off_until
    if time.monotonic() < _gemini_off_until:
        return None
    model = config.ANSWER_MODEL
    try:
        text = await gemini.complete(model, _SYSTEM, user, max_tokens=4000,
                                     purpose="tenbagger", timeout=120)
    except Exception as e:
        _gemini_off_until = time.monotonic() + 3600
        log.warning("tenbagger: gemini backup failed (%s), pausing 1h",
                    type(e).__name__)
        return None
    return text, model


async def _story_job(ctx: ContextTypes.DEFAULT_TYPE) -> None:
    # Claude merely busy with a note = wait for the next turn, not Gemini.
    if claude_sub.available() and claude_sub.busy():
        return
    rows = await asyncio.to_thread(_todo)
    if not rows:
        return
    user = "\n".join(_describe(i, r) for i, r in enumerate(rows, 1))
    got = await claude_sub.try_claude(
        _SYSTEM, user, max_tokens=4000, purpose="tenbagger",
        ok=lambda t: bool(_parse(t, len(rows))))
    if not got:
        got = await _gemini(user)
    if not got:      # neither answered: not the companies' fault, no try spent
        return
    await asyncio.to_thread(_save, rows, _parse(got[0], len(rows)), got[1])
    if not _child_lock.locked():     # a running round publishes by itself
        async with _child_lock:
            await _spawn("publish")


def _text() -> str:
    e = lambda s: html.escape(str(s), quote=False)  # noqa: E731
    if not T.REPORT.exists():
        return ("<b>🔟 텐배거</b>\n아직 첫 수집 중이야. 종목이 약 2만 개라 "
                "몇 시간 걸리고, 끝나면 여기로 알려줄게.")
    d = json.loads(T.REPORT.read_text(encoding="utf-8"))
    lines = ["<b>🔟 텐배거</b> 최근 10년, 저점에서 10배 이상 오른 종목"]
    for mk, m in T.MARKETS.items():
        name = f"{m['flag']} {m['name']}"
        rows, n = [r for r in d["rows"] if r["mk"] == mk], d["count"][mk]
        if not rows:
            continue
        mo = sorted(r["mo"] for r in rows)[len(rows) // 2]
        still = sum(r["now"] >= T.X for r in rows)
        lines.append(f"\n<b>{name}</b> {len(rows)}개 (확인 {n['seen']:,}/"
                     f"{n['list']:,}종목) · 달성까지 보통 {mo:.0f}개월 · "
                     f"지금도 10배 이상 {still}개")
        new = sorted(rows, key=lambda r: r["ach"], reverse=True)[:3]
        lines.append("최근 달성: " + ", ".join(
            f"{e(r['nm'])}({r['ach'][:7]})" for r in new))
    lines.append(f"\n기준 {e(d['at'])}" + (f" · ⚠️ {e(d['err'])}" if d["err"]
                                          else ""))
    base = _dash_base()
    if base:
        lines.append(f"📊 {base}/tenbagger/")
    return "\n".join(lines)


async def cmd_tenbagger(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    u = update.effective_user
    if not (u and u.id == config.TELEGRAM_OWNER_ID):
        return
    try:
        text = await asyncio.to_thread(_text)
    except Exception:
        log.exception("/tenbagger failed")
        text = "🔟 텐배거 자료를 읽지 못했어 (로그 확인)"
    await update.message.reply_text(text[:4000], parse_mode="HTML",
                                    disable_web_page_preview=True)


def register(app: Application) -> None:
    app.add_handler(CommandHandler("tenbagger", cmd_tenbagger))
    late = {"misfire_grace_time": None}
    # Hourly look; a round starts only when one is owed (weekly, Sunday
    # 10:00 KST) or an interrupted one is waiting.
    app.job_queue.run_repeating(_collect_job, interval=3600, first=420,
                                name="tenbagger_collect", job_kwargs=late)
    app.job_queue.run_repeating(_story_job, interval=600, first=500,
                                name="tenbagger_story", job_kwargs=late)
