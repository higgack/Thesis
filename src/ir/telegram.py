"""🎤 KIND IR → 학습 노트(IR) + RAG: the daily 18:00 KST job + /ir (owner).

The owner's PC uploads the PDFs during the day (src/ir/inbox.py says why
the PC and not the VM). At 18:00 KST this job learns every parked PDF,
one at a time: a study note filed under 「IR」 and a RAG document. One
Telegram summary per run; a run with nothing parked sends nothing.
"""
from __future__ import annotations

import asyncio
import html
import logging
import re
import shutil
from datetime import datetime, time, timedelta, timezone
from pathlib import Path

from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes

from .. import config
from . import inbox

log = logging.getLogger(__name__)
_KST = timezone(timedelta(hours=9))
_RUN_AT = time(18, 0, tzinfo=_KST)
_ITEM_TIMEOUT_SEC = 1500
_LOCK = asyncio.Lock()
_SAFE = re.compile(r"[^0-9A-Za-z가-힣._()\-]+")


def _dest_name(m: dict) -> str:
    base = f"IR_{m.get('company') or ''}_{m.get('date') or ''}_{m['id']}"
    return (_SAFE.sub("_", base).strip("_") or f"IR_{m['id']}")[:150] + ".pdf"


async def _learn_one(m: dict) -> tuple[bool, str]:
    """→ (ok, detail). ok only when BOTH the note and the RAG doc exist
    (new or already there), so a half-done item is retried next run; both
    sides dedup, so a retry never pays twice for the half that worked."""
    from ..ingest import pipeline
    from ..notes import channel, store

    src = Path(m["_pdf"])
    dest = Path(config.DATA_DIR) / "files" / _dest_name(m)
    dest.parent.mkdir(parents=True, exist_ok=True)
    await asyncio.to_thread(shutil.copyfile, src, dest)

    channel.begin_dup_tracking()
    nid = await channel.ingest_file(dest)
    if nid and nid not in channel.duplicates():
        # Only a note made here is filed as IR — an existing note the
        # owner already filed keeps the owner's category.
        await asyncio.to_thread(store.set_category, nid, "IR")

    r = await pipeline.ingest_pdf(dest, f"kind-ir:{m['id']}:{dest.name}")
    st = (r or {}).get("status")
    rag_ok = st in ("ok", "duplicate")
    if nid and rag_ok:
        return True, "📝🧠" if st == "ok" else "📝🧠(기존)"
    # The PDF stays in the inbox for the retry; a copy left in data/files
    # would show up in the orphan scan (/recover_orphans) as an unlearned
    # file.
    if st not in ("ok", "duplicate"):
        dest.unlink(missing_ok=True)
    return False, f"노트={'ok' if nid else '실패'} RAG={st or '실패'}"


async def run(bot=None) -> dict:
    """Learn every parked PDF. Serial on purpose (big IR decks are OCR-
    heavy; see AGENTS.md on ingest slots and GIL starvation)."""
    if _LOCK.locked():
        return {"busy": True}
    async with _LOCK:
        items = await asyncio.to_thread(inbox.pending, config.DATA_DIR)
        done, failed, retry = [], [], []
        for m in items:
            label = f"{m.get('company') or '?'} — {m.get('title') or m['id']}"
            try:
                ok, detail = await asyncio.wait_for(
                    _learn_one(m), timeout=_ITEM_TIMEOUT_SEC)
            except asyncio.TimeoutError:
                ok, detail = False, f"{_ITEM_TIMEOUT_SEC}s 초과"
            except Exception as e:
                log.exception("ir learn failed for %s", m["id"])
                ok, detail = False, str(e)[:120]
            if ok:
                await asyncio.to_thread(inbox.mark_done, config.DATA_DIR, m)
                done.append(f"{label} {detail}")
            else:
                gave_up = await asyncio.to_thread(
                    inbox.mark_attempt, config.DATA_DIR, m, detail)
                (failed if gave_up else retry).append(f"{label} ({detail})")
        res = {"done": done, "retry": retry, "failed": failed}
        if bot and (done or retry or failed):
            await _notify(bot, res)
        return res


async def _notify(bot, res: dict) -> None:
    lines = [f"🎤 <b>KIND IR 학습</b> — {len(res['done'])}건 완료"]
    for s in res["done"][:30]:
        lines.append(f"• {html.escape(s)}")
    if len(res["done"]) > 30:
        lines.append(f"… 외 {len(res['done']) - 30}건")
    if res["retry"]:
        lines.append(f"\n⏳ 내일 18:00 다시 시도 {len(res['retry'])}건")
        lines += [f"• {html.escape(s)}" for s in res["retry"][:10]]
    if res["failed"]:
        lines.append(f"\n❌ {inbox.MAX_ATTEMPTS}회 실패로 중단 {len(res['failed'])}건"
                     " (data/ir_inbox/failed/)")
        lines += [f"• {html.escape(s)}" for s in res["failed"][:10]]
    lines.append("\n📝 노트는 종류 「IR」로 들어가 있어.")
    try:
        await bot.send_message(config.TELEGRAM_OWNER_ID, "\n".join(lines)[:4000],
                               parse_mode="HTML",
                               disable_web_page_preview=True)
    except Exception:
        log.exception("ir summary send failed")


async def _job(ctx: ContextTypes.DEFAULT_TYPE) -> None:
    try:
        await run(ctx.bot)
    except Exception:
        log.exception("ir daily job failed")


def _status() -> str:
    r = inbox.root(config.DATA_DIR)
    pend = len(list((r / "pending").glob("*.json"))) if (r / "pending").exists() else 0
    done_dir = r / "done"
    done = list(done_dir.glob("*.json")) if done_dir.exists() else []
    failed = len(list((r / "failed").glob("*.json"))) if (r / "failed").exists() else 0
    last = ""
    if done:
        newest = max(done, key=lambda p: p.stat().st_mtime)
        last = datetime.fromtimestamp(newest.stat().st_mtime, _KST).strftime(
            "%m-%d %H:%M")
    return (f"🎤 KIND IR 자동 학습 (매일 18:00)\n"
            f"• 대기 {pend}건 · 완료 누적 {len(done)}건 · 실패 {failed}건\n"
            f"• 마지막 완료: {last or '아직 없음'}\n"
            f"• 지금 바로 학습: /ir now")


async def cmd_ir(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    u = update.effective_user
    if not (u and u.id == config.TELEGRAM_OWNER_ID):
        return
    if ctx.args and ctx.args[0].lower() == "now":
        await update.message.reply_text("🎤 대기 중인 IR 자료 학습 시작…")
        res = await run(ctx.bot)
        if res.get("busy"):
            await update.message.reply_text("이미 학습이 돌고 있어.")
        elif not (res["done"] or res["retry"] or res["failed"]):
            await update.message.reply_text("대기 중인 IR 자료가 없어.")
        return
    await update.message.reply_text(await asyncio.to_thread(_status))


def register(app: Application) -> None:
    app.add_handler(CommandHandler("ir", cmd_ir))
    # A restart across 18:00 must not drop the day's run (AGENTS.md
    # 「Boot-time run_once jobs need _RUN_LATE」 — same misfire trap).
    app.job_queue.run_daily(_job, time=_RUN_AT, name="ir_inbox_daily",
                            job_kwargs={"misfire_grace_time": 6 * 3600})
    # A bot that was down at 18:00 never schedules that day's run (the job
    # didn't exist yet). Booting in the evening → catch up once; a run
    # with nothing parked is silent, so this can't spam on restarts.
    if datetime.now(_KST).hour >= 18:
        app.job_queue.run_once(_job, when=600, name="ir_inbox_catchup",
                               job_kwargs={"misfire_grace_time": None})
    log.info("🎤 KIND IR inbox registered (daily 18:00 KST)")
