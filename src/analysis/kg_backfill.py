"""🧪 Alpha: extract the docs that arrived before the KG went live.

Owner request 2026-12-16: pull the Alpha data start date back. The KG's
first edge is 2026-06-24 but meta.db holds docs from 2026-05-06 (45,575
docs before the KG, none extracted — VM 실측 2026-12-16). This job runs
them through the same Flash-Lite extractor as live ingest, paced and
capped by its OWN daily budget (cost purpose `kg_backfill`, so the live
KG budget and its /usage row are untouched).

Point-in-time: signals dates these docs by ARRIVAL (meta.db ingested_at),
not by the day we re-read them — see signals.live_start(). They stay out
of the Alpha tables until everything is extracted, then signals.rebuild()
folds the whole history in date order at once (a half-done backfill would
read as a "quiet" May).

A doc is marked done only after a SUCCESSFUL call (extract(strict=True)
raises on failure) — "no facts in it" and "never asked" are different.
"""
from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime

from . import signals

log = logging.getLogger(__name__)

PURPOSE = "kg_backfill"
# ≈ ₩0.5/doc (Flash-Lite, summary ≤8k chars) → 45,575 docs ≈ ₩23k total.
# No daily cap by default (owner 2026-12-18: "한도를 두지 말고 끝날 때까지 쭉,
# 끝나면 텔레그램") — it was ₩5,000/day via KG_BACKFILL_DAILY_KRW, which
# .env.example set to 5000, so a host .env copied from it would keep the
# cap. The knob is renamed so that old line is inert: set
# KG_BACKFILL_CAP_KRW to a number to cap again; 0 stops the job.
_CAP = (os.getenv("KG_BACKFILL_CAP_KRW", "") or "").strip()
DAILY_BUDGET_KRW = float(_CAP) if _CAP else float("inf")
PER_RUN = 60
CONCURRENCY = 4
INTERVAL_SEC = 120      # was 300 while capped; overlapping runs are skipped by the job queue
MIN_BODY = 40           # same floor as kg_extract.extract
# A doc that fails this many runs is marked done with n=-2 ("gave up").
# Without a cap one bad doc (the model keeps returning junk, strict=True
# raises) was re-sent — and re-paid — every 2 minutes forever, and the
# backfill could never reach "complete" (2026-12-23).
MAX_FAILS = 5


def _candidates(live: str) -> list[str]:
    """Pre-live doc ids with a usable summary, newest first, not yet done."""
    ids = signals._prelive_docs(live)
    if not ids:
        return []
    with signals._ro(signals._META_DB) as m:
        short = set()
        for i in range(0, len(ids), 900):
            part = ids[i:i + 900]
            q = ",".join("?" * len(part))
            short.update(r[0] for r in m.execute(
                f"SELECT id FROM documents WHERE id IN ({q}) AND "
                f"length(trim(COALESCE(summary,''))) < {MIN_BODY}", part))
    done = set()
    if signals.DB.exists():
        with signals._rconn() as c:
            done = {r[0] for r in c.execute("SELECT doc FROM bf_done")}
    return [d for d in reversed(ids) if d not in short and d not in done]


def _pick(live: str, n: int) -> tuple[list[dict], int]:
    cand = _candidates(live)
    if not cand:
        return [], 0
    picked = cand[:n]
    q = ",".join("?" * len(picked))
    with signals._ro(signals._META_DB) as m:
        rows = {r[0]: (r[1], r[2]) for r in m.execute(
            f"SELECT id, title, summary FROM documents WHERE id IN ({q})",
            picked)}
    out = []
    with signals._ro(signals._KG_DB) as k:
        for d in picked:
            has = k.execute("SELECT 1 FROM edges WHERE doc_id=? LIMIT 1",
                            (d,)).fetchone()
            t, s = rows.get(d, ("", ""))
            out.append({"id": d, "title": t or "", "summary": s or "",
                        "has_edges": bool(has)})
    return out, len(cand)


def _record(done: list[tuple[str, int]], pending: int, note: str) -> None:
    now = datetime.now(signals.KST).isoformat(timespec="seconds")
    with signals._conn() as c:
        c.executemany("INSERT OR REPLACE INTO bf_done(doc,n,at) VALUES(?,?,?)",
                      [(d, n, now) for d, n in done])
        signals._set_state(c, "bf_pending", pending)
        signals._set_state(c, "bf_note", note)
        signals._set_state(c, "bf_complete", "1" if pending == 0 else "0")


def _count_failures(ids: list[str]) -> list[str]:
    """+1 failure for each id; return the ones that reached MAX_FAILS."""
    with signals._conn() as c:
        c.execute("CREATE TABLE IF NOT EXISTS bf_fail("
                  "doc TEXT PRIMARY KEY, n INTEGER NOT NULL)")
        c.executemany(
            "INSERT INTO bf_fail(doc,n) VALUES(?,1) "
            "ON CONFLICT(doc) DO UPDATE SET n=n+1", [(d,) for d in ids])
        q = ",".join("?" * len(ids))
        return [r[0] for r in c.execute(
            f"SELECT doc FROM bf_fail WHERE doc IN ({q}) AND n >= ?",
            (*ids, MAX_FAILS))]


def _already_complete() -> bool:
    if not signals.DB.exists():
        return False
    try:
        with signals._rconn() as c:
            return signals._state(c, "bf_complete") == "1"
    except Exception:
        return False


def _spent_today() -> float:
    from ..store import cost
    return float(cost.purpose_today_month(PURPOSE).get("today_krw", 0.0))


async def run_once() -> dict:
    """One paced slice. Returns counts for logs/tests."""
    from ..agent import kg_extract
    from ..store import kg
    if DAILY_BUDGET_KRW <= 0:
        return {"skipped": "disabled"}
    if await asyncio.to_thread(_already_complete):
        # The pre-live set is fixed, so once it's empty it stays empty.
        # Every 2 min this used to rescan all ~45k ids + bf_done AND write
        # signals.db — whose mtime the Alpha page fingerprints, so the
        # page re-rendered every 2 min for nothing. (Delete signals.db to
        # start over; the state goes with it.)
        return {"skipped": "complete"}
    live = await asyncio.to_thread(signals.live_start)
    if not live:
        return {"skipped": "no live KG yet"}
    spent = await asyncio.to_thread(_spent_today)
    todo, pending = await asyncio.to_thread(_pick, live, PER_RUN)
    if spent >= DAILY_BUDGET_KRW:
        await asyncio.to_thread(
            _record, [], pending,
            f"오늘 예산 ₩{DAILY_BUDGET_KRW:,.0f} 소진 — 자정(KST) 이후 재개")
        return {"skipped": "budget", "pending": pending}
    if not todo:
        await asyncio.to_thread(_record, [], 0, "")
        return {"done": 0, "pending": 0}
    sem = asyncio.Semaphore(CONCURRENCY)
    done: list[tuple[str, int]] = []
    failed = 0

    async def one(d: dict) -> None:
        nonlocal failed
        if d["has_edges"]:          # extracted some other way — count it
            done.append((d["id"], -1))
            return
        async with sem:
            try:
                triples = await kg_extract.extract(
                    d["title"], d["summary"], purpose=PURPOSE, strict=True)
                n = await asyncio.to_thread(kg.add_edges, d["id"], triples)
            except Exception as e:
                failed += 1
                log.warning("kg backfill %s failed: %s", d["id"], str(e)[:120])
                return
        done.append((d["id"], n))

    await asyncio.gather(*(one(d) for d in todo))
    ok_ids = {d for d, _n in done}
    bad = [d["id"] for d in todo if d["id"] not in ok_ids]
    gave_up = await asyncio.to_thread(_count_failures, bad) if bad else []
    done += [(d, -2) for d in gave_up]
    left = pending - len(done)
    note = f"이번 회차 실패 {failed}건(다음 회차에 다시)" if failed else ""
    if gave_up:
        note += f" · {MAX_FAILS}회 실패로 포기 {len(gave_up)}건"
        log.warning("kg backfill: gave up on %s", gave_up)
    await asyncio.to_thread(_record, done, left, note)
    log.info("kg backfill: +%d docs (%d failed) · %d left", len(done),
             failed, left)
    return {"done": len(done), "failed": failed, "pending": left}


def done_notice() -> str:
    """Telegram text once the backfill is folded in (signals.rebuild set
    bf_rebuilt_at), then never again for that rebuild — '' otherwise."""
    if not signals.DB.exists():
        return ""
    with signals._conn() as c:
        at = signals._state(c, "bf_rebuilt_at")
        if not at or signals._state(c, "bf_notified") == at:
            return ""
        n = c.execute("SELECT COUNT(*) FROM bf_done").fetchone()[0]
        signals._set_state(c, "bf_notified", at)
    live = signals.live_start(store=False) or "?"
    return (f"🧪 과거 데이터 적재 완료 — KG 시작({live}) 이전 문서 {n:,}건 추출 · "
            f"도착일 기준으로 반영({at[:10]}). 이제 Alpha 데이터 시작일이 앞당겨졌습니다.")


async def notify_if_done(bot, chat_id) -> None:
    try:
        msg = await asyncio.to_thread(done_notice)
        if msg and chat_id:
            await bot.send_message(chat_id, msg)
    except Exception:
        log.exception("kg backfill done notice failed")


async def job(ctx) -> None:
    try:
        await run_once()
    except Exception:
        log.exception("kg backfill job failed")
