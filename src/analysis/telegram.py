"""🧪 Alpha Lab on Telegram: the hourly signal job + /alpha (owner only).

Dashboard ⇄ Telegram parity (AGENTS.md): the 🧪 Alpha page and /alpha
show the same surge list. Both are ₩0 — no LLM anywhere in this path.
"""
from __future__ import annotations

import asyncio
import html
import logging
import os
import threading

from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes

from .. import config
from . import signals

log = logging.getLogger(__name__)

_RUNNING = threading.Lock()
# 15 min while the one-off backfill of the whole graph is in progress
# (100k edges per run, paced); cheap once caught up.
_INTERVAL_SEC = 900


def _dash_base() -> str:
    token = (os.getenv("DASHBOARD_TOKEN", "") or "").strip()
    base = (os.getenv("DASHBOARD_BASE_URL", "") or "").strip().rstrip("/")
    return f"{base}/{token}" if token and base else ""


def _run_locked() -> dict | None:
    if not _RUNNING.acquire(blocking=False):
        return None  # a previous run is still going
    try:
        return signals.run_once()
    finally:
        _RUNNING.release()


async def _job(ctx: ContextTypes.DEFAULT_TYPE) -> None:
    try:
        await asyncio.to_thread(_run_locked)
    except Exception:
        log.exception("alpha signal job failed")
    # signals.run_once() folds the finished past-doc backfill in (rebuild) —
    # tell the owner once, on the run that did it (owner 2026-12-18).
    from . import kg_backfill
    await kg_backfill.notify_if_done(ctx.bot, config.TELEGRAM_OWNER_ID)


def _text() -> str:
    today = signals._today()
    cov = signals.coverage(90, today)
    chk = signals.checks(today, cov)
    sur = signals.surges(10, today)
    lines = ["<b>🧪 알파랩 — 언급 급증 Top 10</b> (최근 7일 vs 직전 28일, ₩0)"]
    if sur:
        for i, r in enumerate(sur, 1):
            lines.append(
                f"{i}. {html.escape(r['name'], quote=False)} — {r['recent']}건 "
                f"(평소 {r['base']}/28일) · 점수 {r['score']:.1f}")
    else:
        lines.append("아직 급증 대상 없음 (과거 데이터 적재가 끝나면 채워져)")
    try:
        from . import lab
        d = lab.summary()
        if d.get("connected") and d.get("total"):
            best = d["board"][0] if d["board"] else None
            # analyzed = no result (판정 불가), not "done" (owner 2026-12-17).
            done = d["counts"].get("done", 0)
            na = d["counts"].get("analyzed", 0)
            lines.append("")
            lines.append(
                f"<b>🧪 실험</b> {d['total']}개 (완료 {done}"
                + (f" · 판정 불가 {na}" if na else "") + ")"
                + (f" · 최고 {html.escape(d['metric']['name'], quote=False)} "
                   f"{best['metric']:.4g} — {html.escape(best['name'], quote=False)}"
                   if best else ""))
    except Exception:
        log.warning("alpha lab summary failed", exc_info=True)
    warns = [c for c in chk if c["status"] == "warn"]
    if warns:
        lines.append("")
        lines.append("<b>⚠️ 검증 체크</b>")
        lines += [f"• {html.escape(c['name'], quote=False)}: {html.escape(c['detail'], quote=False)}"
                  for c in warns]
    base = _dash_base()
    if base:
        lines.append("")
        lines.append(f"📊 {base}/alpha/")
    return "\n".join(lines)


async def cmd_alpha(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    u = update.effective_user
    if not (u and u.id == config.TELEGRAM_OWNER_ID):
        return
    try:
        text = await asyncio.to_thread(_text)
    except Exception:
        log.exception("/alpha failed")
        text = "🧪 알파랩 집계를 읽지 못했어 (로그 확인)"
    await update.message.reply_text(text[:4000], parse_mode="HTML",
                                    disable_web_page_preview=True)


def register(app: Application) -> None:
    app.add_handler(CommandHandler("alpha", cmd_alpha))
    # misfire_grace_time=None: the first run is due ~3 min after
    # registration but the scheduler only starts after the slow boot
    # (AGENTS.md「Boot-time run_once jobs need _RUN_LATE」).
    app.job_queue.run_repeating(_job, interval=_INTERVAL_SEC, first=180,
                                name="alpha_signals",
                                job_kwargs={"misfire_grace_time": None})
    # Past-doc KG backfill (2026-12-16): uncapped since 2026-12-18, see module.
    from . import kg_backfill
    app.job_queue.run_repeating(kg_backfill.job,
                                interval=kg_backfill.INTERVAL_SEC, first=240,
                                name="alpha_kg_backfill",
                                job_kwargs={"misfire_grace_time": None})
    log.info("🧪 alpha lab registered")
