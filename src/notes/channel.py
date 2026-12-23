"""Orchestration: study-channel item → parsed text → note → vault.

Reuses the existing thesis loaders (`src/ingest/loaders.py`) for every
source type the user studies (PDF, web, YouTube, PPTX, DOCX, XLSX) so we
add no new parsing dependency in Phase 0. Each entry point returns the
saved note id (or None when the source yields no usable text).

Wiring into the live bot (a handler that routes the dedicated study
channel's messages here) is the integration step — these functions are
the stable surface that handler calls.
"""
from __future__ import annotations

import asyncio
import contextvars
import hashlib
import logging
import os
from pathlib import Path

from ..ingest import loaders
from . import store, synth, triage

# Notes PDF triage: most pages that get Gemini Vision OCR per file.
_NOTES_OCR_CAP = int(os.getenv("NOTES_OCR_CAP", "7"))

log = logging.getLogger(__name__)


async def _triaged_pdf_extract(p: Path) -> tuple[str, str | None]:
    """Phase 1 cost gate: per-page triage so we spend on OCR only where
    needed. TEXT_ONLY/LLM_NEEDED pages → free get_text; OCR_NEEDED pages →
    Gemini Vision; SKIP (blank) pages ignored. Raises on hard failure so
    the caller can fall back to the full loader (never makes ingest worse).
    """
    import fitz  # PyMuPDF
    report = await asyncio.to_thread(triage.triage_document, str(p))
    routes = report.routes()
    dpi = getattr(loaders, "OCR_DPI", 150)
    doc = await asyncio.to_thread(fitz.open, str(p))
    try:
        title = ((doc.metadata or {}).get("title") or "").strip() or p.stem
        page_text: dict[int, str] = {}

        def _native_text() -> dict[int, str]:
            # In a thread: one get_text per page is CPU work, and a
            # 300-page PDF ran it all on the event loop.
            out: dict[int, str] = {}
            for i in routes["text"] + routes["llm"]:    # free native text
                try:
                    out[i] = doc[i].get_text("text") or ""
                except Exception:
                    out[i] = ""
            return out
        page_text.update(await asyncio.to_thread(_native_text))
        # OCR is paid + slow (one Gemini Vision call/page). Cap it so a
        # fully-scanned PDF can't trigger N Vision calls — mirrors the
        # loader's image-only cap. Pages past the cap are skipped.
        ocr_pages = sorted(routes["ocr"])
        # 7 pages. This used to read getattr(loaders, "OCR_AUTO_CAP", 7) —
        # loaders has no such name (its knob is SPARSE_OCR_AUTO_CAP, the
        # RAG sparse-PDF auto-OCR, default 0), so the fallback 7 was the
        # real value and the .env OCR_AUTO_CAP never reached notes. Made
        # explicit 2026-12-24 with the same value.
        cap = _NOTES_OCR_CAP
        if len(ocr_pages) > cap:
            log.info("notes pdf triage: capping OCR %d→%d pages (%s)",
                     len(ocr_pages), cap, p.name)
            ocr_pages = ocr_pages[:cap]
        for i in ocr_pages:
            try:
                png = await asyncio.to_thread(
                    lambda idx=i: doc[idx].get_pixmap(dpi=dpi).tobytes("png"))
                page_text[i] = await loaders.ocr_image_async(png, "image/png") or ""
            except Exception:
                page_text[i] = ""
        # Table/chart-dense pages: native get_text garbles tables, so render
        # the page and let Gemini Vision rebuild it (markdown tables + the
        # surrounding prose) — the PixelRAG "see the page" insight, done
        # cheaply with our existing flash-lite Vision. Targets only real
        # table pages (PyMuPDF find_tables), capped to bound cost. Replaces
        # that page's garbled get_text only when Vision returns something.
        table_pages = sorted(
            r.page_number for r in report.results
            if r.bucket is triage.Bucket.LLM_NEEDED and r.has_tables)
        vcap = getattr(loaders, "VISION_TABLE_CAP", 8)
        n_table_vis = 0
        if len(table_pages) > vcap:
            log.info("notes pdf triage: capping table-vision %d→%d pages (%s)",
                     len(table_pages), vcap, p.name)
            table_pages = table_pages[:vcap]
        for i in table_pages:
            try:
                png = await asyncio.to_thread(
                    lambda idx=i: doc[idx].get_pixmap(dpi=dpi).tobytes("png"))
                vis = await loaders.ocr_image_async(png, "image/png")
                if vis and vis.strip():
                    page_text[i] = vis.strip()
                    n_table_vis += 1
            except Exception:
                pass  # keep the get_text already captured for this page
    finally:
        doc.close()
    log.info("notes pdf triage %s: %d pages → text=%d ocr=%d llm=%d skip=%d "
             "(table-vision=%d)",
             p.name, report.page_count, len(routes["text"]),
             len(routes["ocr"]), len(routes["llm"]), len(routes["skip"]),
             n_table_vis)
    body = "\n\n".join(page_text[i] for i in sorted(page_text)
                       if page_text[i].strip())
    return body.strip(), title


# 중복으로 건너뛴 노트 id 모음. ingest_text() 는 중복일 때 **기존 노트
# id 를 그대로 반환**하므로, 호출부에서 "새로 만든 것"과 구분할 방법이
# 없었다 — 그래서 텔레그램에는 둘 다 "📒 학습 노트 생성 완료" 로 나갔고,
# 사용자는 중복이 실제로 걸러졌는지 화면으로 확인할 수 없었다
# (RAG 쪽은 "🚫 학습 안 함 (duplicate)" 로 알려주는데, 2026-09-18).
#
# 반환 타입을 바꾸면 호출부 8곳을 손대야 해서 ContextVar 로 옆길을 냈다.
# asyncio.create_task 가 컨텍스트를 복사하므로 핸들러마다 자기 집합을
# 갖는다 — 단, **핸들러 시작에서 begin_dup_tracking() 을 반드시 호출**할
# 것. 그 set() 대입이 태스크 로컬을 만드는 지점이다.
_DUP_NOTES: "contextvars.ContextVar[set[str] | None]" = contextvars.ContextVar(
    "notes_dup_ids", default=None)


def begin_dup_tracking() -> None:
    """이번 요청에서 중복으로 건너뛴 노트를 기록하기 시작한다."""
    _DUP_NOTES.set(set())


def duplicates() -> set[str]:
    """begin_dup_tracking() 이후 중복으로 건너뛴 노트 id."""
    return set(_DUP_NOTES.get() or ())


def _mark_duplicate(nid: str) -> None:
    cur = _DUP_NOTES.get()
    if cur is not None and nid:
        cur.add(nid)


async def ingest_text(source_type: str, source_ref: str, raw_text: str,
                      title: str | None = None,
                      mode: str = "normal") -> str | None:
    """Core path: synthesise a note from already-extracted text, persist
    it. Returns the note id or None."""
    # Invisible-Unicode 정리 — content_hash dedup 이 zero-width 문자
    # 하나 차이로 같은 글을 두 번 합성(과금)하지 않게. RAG 쪽은
    # pipeline._ingest 에서 같은 정리를 한다 (textnorm docstring 참조).
    from ..ingest.textnorm import strip_invisible
    raw_text = strip_invisible(raw_text)
    if title:
        title = strip_invisible(title)
    # 붙여넣기 글에는 중복 방어가 **두 겹 다 꺼져 있었다** (2026-09-19).
    # ① 출처 대조: 붙여넣기는 전부 "study-text" 한 값을 쓰므로 그대로
    #    비교하면 서로 다른 글까지 같은 것으로 잡힌다 — 그래서 일부러
    #    제외했는데, 제외만 하고 대체 수단을 안 뒀다.
    # ② 본문 해시: compute_body_hash 는 정규화 후 200자 미만이면 '' 를
    #    돌려주고, '' 면 조회 자체를 건너뛴다.
    # 짧은 글은 둘 다 빠져나가 매번 새 노트 + LLM 합성 비용이 나갔다.
    # 라이브 실측: 붙여넣기 노트 275개 중 148개(54%)가 본문 해시 없음.
    # 고침은 RAG 가 pipeline.ingest_text 에서 이미 쓰는 `<label>:<hash8>`
    # 모양을 그대로 가져온 것이다 — 그쪽엔 길이 하한이 없다. 글마다 출처가
    # 달라지므로 ①이 되살아나고, 서로 다른 글이 엉길 일도 없다.
    # **compute_body_hash 의 200자 하한은 건드리지 않는다**: 그건 서로 다른
    # 짧은 *문서*가 같다고 잡히는 것을 막는 장치라 목적이 다르고, 내리면
    # RAG 쪽 dedup 까지 같이 헐거워진다.
    if source_type == "text":
        hash8 = hashlib.sha1(
            (raw_text or "").strip().encode("utf-8")).hexdigest()[:8]
        source_ref = f"{source_ref}:{hash8}"
    # RAG-style dedup: if this source (URL/file/pasted text) already has a
    # note, skip — no duplicate note, no wasted LLM synth.
    if source_ref:
        dup = await asyncio.to_thread(store.note_id_by_source, source_ref)
        if dup:
            log.info("notes ingest: duplicate source '%s' → skip (note %s)",
                     source_ref, dup)
            _mark_duplicate(dup)
            return dup
    # Content-level dedup fallback (2026-08-09): the source_ref check above
    # only catches an exact URL/filename repeat — it misses the same
    # article reposted under a tracking-param URL variant, or the same
    # file re-uploaded under a different name. Checked before synth() so
    # a hit skips the LLM call entirely, not just the duplicate note file.
    from ..store import meta as _meta
    content_hash = _meta.compute_body_hash(raw_text or "")
    if content_hash:
        dup = await asyncio.to_thread(store.note_id_by_content_hash, content_hash)
        if dup:
            log.info("notes ingest: duplicate content (hash=%s) → skip (note %s)",
                     content_hash, dup)
            _mark_duplicate(dup)
            return dup
    log.info("notes ingest: %s '%s' (%d chars)",
             source_type, source_ref, len((raw_text or "")))
    note = await synth.synthesize(source_type, source_ref, raw_text, title,
                                  mode=mode)
    if not note:
        log.info("notes ingest: no note (synth skipped/failed) for %s",
                 source_ref)
        return None
    note["content_hash"] = content_hash or None
    # to_thread: DDL + md fsync + sqlite inserts — the write lock and the
    # fsync could stall the bot's event loop for seconds.
    nid = await asyncio.to_thread(store.save_note, note)
    log.info("notes ingest: saved note %s from %s", nid, source_ref)
    return nid


async def resync_one(note: dict) -> str:
    """Re-fetch + re-synthesise an existing URL/YouTube note IN PLACE.
    Used to repair notes synthesised from the title (the title/body bug).
    Returns: 'ok' | 'skip' (non-url) | 'empty' (fetch failed) |
    'synthfail' | 'runaway' (model looped — see below). Non-destructive:
    the old note is kept on any failure."""
    ref = (note.get("source_ref") or "").strip()
    stype = note.get("source_type") or "web"
    if not ref.startswith("http"):
        return "skip"
    vid = loaders.is_youtube(ref)
    if vid:
        title, body, _ = await loaders.load_youtube(vid, ref)
    else:
        title, body, _h, _l = await loaders.load_url(ref)
    if not (body or "").strip() or len((body or "").strip()) < 40:
        return "empty"
    # mode must survive the resync — a 책 모드 note re-synthesised as
    # "normal" silently loses its 장별 색인/치트시트 structure.
    new = await synth.synthesize(stype, ref, body, title,
                                 mode=note.get("mode") or "normal")
    if not new:
        return "synthfail"
    if new.get("runaway"):
        # The model looped. The sanitizer salvaged something readable,
        # but it is worse than what is already on disk — and a runaway
        # usually truncates before ===QUESTIONS===, so saving it would
        # also wipe the note's SRS questions (2026-09-06, the DCF note).
        log.warning("notes resync: runaway output for %s — keeping the "
                    "existing note", note.get("id"))
        return "runaway"
    ok = await asyncio.to_thread(
        store.resync_note,
        note["id"], title=new.get("title") or title or note.get("title") or "",
        md=new.get("md") or "", questions=new.get("questions") or [],
        cost_krw=new.get("cost_krw"), gen_seconds=new.get("gen_seconds"))
    return "ok" if ok else "synthfail"


async def _known_source(ref: str) -> str | None:
    """ingest_text's source_ref check, run BEFORE loading: the URL is the
    ref, so a repost no longer pays for the fetch ladder / YouTube
    transcription (Gemini) first only to be dropped as a duplicate."""
    if not ref:
        return None
    dup = await asyncio.to_thread(store.note_id_by_source, ref)
    if dup:
        log.info("notes ingest: duplicate source '%s' → skip before load "
                 "(note %s)", ref, dup)
        _mark_duplicate(dup)
    return dup


async def ingest_url(url: str, mode: str = "normal") -> str | None:
    vid = loaders.is_youtube(url)
    if vid:
        return await ingest_youtube(url, vid, mode=mode)
    if dup := await _known_source(url):
        return dup
    # 재시도 사이클 1회(RAG와 동일): 처음 + 1회 재시도 = 총 2번. load_url이
    # 내부 폴백 사다리를 가지므로 짧게만(이전 3회는 그 사다리를 통째로 3번
    # 돌려 학습 지연 주범이었음). 정상 페이지는 1차 성공이라 영향 없음.
    title = body = ""
    for attempt in range(2):
        title, body, _hint, _links = await loaders.load_url(url)
        if (body or "").strip():
            break
        if attempt == 0:
            log.info("study ingest_url: empty body for %s — 1회 재시도", url)
            await asyncio.sleep(2)
    if not (body or "").strip():
        log.info("study ingest_url: empty body for %s (2회 시도 후)", url)
        return None
    stype = "blog" if loaders.is_blog(url) else "web"
    return await ingest_text(stype, url, body, title, mode=mode)


async def ingest_youtube(url: str, video_id: str | None = None,
                         mode: str = "normal") -> str | None:
    vid = video_id or loaders.is_youtube(url)
    if not vid:
        return None
    if dup := await _known_source(url):
        return dup
    title, body, _ = await loaders.load_youtube(vid, url)
    if not (body or "").strip():
        log.info("study ingest_youtube: no transcript for %s", url)
        return None
    return await ingest_text("youtube", url, body, title, mode=mode)


async def ingest_file(path: str | Path, source_type: str | None = None,
                      mode: str = "normal") -> str | None:
    """Dispatch a local file to the right loader by extension.

    Dedup is NOTES-INTERNAL ONLY (source_ref + content_hash inside
    notes.db, both checked in ingest_text). There used to be a
    cross-system check here — "already in the RAG archive (meta.db file
    hash) → skip the note too", added 사용자 요청 2026-07-24 — but the
    same user REVERSED it on 2026-08-20: the archive is for retrieval and
    the 체화 notes are for re-reading/recall, so a doc learned into RAG
    but never noted must still be noteable by sending it to the study
    channel. Being in one system must not block the other; only a
    duplicate within notes itself is skipped. Don't re-add the archive
    check without asking."""
    p = Path(path)
    ext = p.suffix.lower().lstrip(".")
    stype = source_type or ext
    try:
        if ext == "pdf":
            # Phase 1: triage-gated extraction; fall back to the full
            # loader on any failure or empty result so triage can never
            # make ingest worse than before.
            try:
                body, title = await _triaged_pdf_extract(p)
            except Exception as e:
                log.warning("notes pdf triage failed (%s) — fallback: %s",
                            p.name, str(e)[:120])
                body = ""
                title = None
            if not (body or "").strip():
                title, body, _src, _ocr = await loaders.load_pdf_async(p)
        elif ext == "pptx":
            title, body, _ = await loaders.load_pptx_async(p)
        elif ext == "docx":
            title, body, _ = await loaders.load_docx_async(p)
        elif ext in ("xlsx", "xls"):
            title, body, _ = await loaders.load_xlsx_async(p)
        elif ext in ("hwp", "hwpx"):
            title, body, _ = await loaders.load_hwp_async(p)
        else:
            log.info("study ingest_file: unsupported ext '%s'", ext)
            return None
    except ValueError as e:
        if ext in ("hwp", "hwpx"):
            # load_hwp's ValueError text is a user-facing reason (password,
            # distribution copy, HWP 3.x); re-raise so the handler shows it
            # instead of the generic "추출 실패" message.
            raise
        log.warning("study ingest_file load failed (%s): %s", p.name, str(e)[:160])
        return None
    except Exception as e:
        log.warning("study ingest_file load failed (%s): %s", p.name, str(e)[:160])
        return None
    if not (body or "").strip():
        log.info("study ingest_file: empty body for %s", p.name)
        return None
    return await ingest_text(stype, p.name, body, title, mode=mode)
