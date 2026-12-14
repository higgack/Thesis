"""Free background copies of a 🔖 saved link (owner choice 2026-12-06: 나+다).

  (나) archive.org "Save Page Now" — a public snapshot that survives the
       original being deleted. Anonymous SPN is slow (often 30–90s) and
       rate-limited, so requests are serialised (one at a time). When the
       save itself fails, the newest EXISTING capture is used instead.
  (다) a copy on the VM — the page text as data/bookmarks/<id>.md, or the
       file itself as <id>.pdf. Uses only free paths: load_url(free_only=
       True) never reaches Gemini (no PDF OCR, no YouTube transcription).

Neither copy calls an LLM; the whole path is ₩0. Failures are recorded
per link and retried by the 30-minute job up to bookmarks.MAX_ATTEMPTS.
Nothing here sends Telegram messages — the caller edits its own reply.
"""
from __future__ import annotations

import asyncio
import logging

import httpx

from ..ingest import loaders
from ..store import bookmarks

log = logging.getLogger(__name__)

_WAYBACK_SEM = asyncio.Semaphore(1)
_SNAP_SEM = asyncio.Semaphore(2)
_PDF_MAX = 30 * 1024 * 1024
_MIN_TEXT = 80
# Ids currently being processed in this process, so the periodic retry
# job and a fresh capture never work on the same link at once.
_IN_FLIGHT: set[int] = set()


async def wayback(url: str) -> str:
    """archive.org snapshot URL for `url`, or '' when none could be made
    or found."""
    headers = {"User-Agent": loaders._BROWSER_UA}
    async with _WAYBACK_SEM:
        try:
            async with httpx.AsyncClient(timeout=150, follow_redirects=True,
                                         headers=headers) as c:
                r = await c.get("https://web.archive.org/save/" + url)
                final = str(r.url)
                if r.status_code < 400 and "/web/" in final:
                    return final
                loc = r.headers.get("content-location") or ""
                if loc.startswith("/web/"):
                    return "https://web.archive.org" + loc
                log.info("wayback save %s → HTTP %s", url[:120], r.status_code)
        except Exception as e:
            log.info("wayback save failed for %s: %s", url[:120], str(e)[:160])
        # The save did not produce a snapshot — fall back to the newest
        # existing one (many popular pages were already captured).
        try:
            async with httpx.AsyncClient(timeout=30, headers=headers) as c:
                r = await c.get("https://archive.org/wayback/available",
                                params={"url": url})
                snap = ((r.json() or {}).get("archived_snapshots") or {}
                        ).get("closest") or {}
                if snap.get("available") and snap.get("url"):
                    return str(snap["url"]).replace("http://", "https://", 1)
        except Exception as e:
            log.info("wayback lookup failed for %s: %s", url[:120],
                     str(e)[:160])
    return ""


async def _sniff_pdf(url: str) -> bytes | None:
    """PDF bytes when `url` serves a PDF (≤ _PDF_MAX), else None. Reads
    only the headers for anything that is not a PDF."""
    headers = {"User-Agent": loaders._BROWSER_UA}
    try:
        async with httpx.AsyncClient(timeout=60, follow_redirects=True,
                                     headers=headers) as c:
            async with c.stream("GET", url) as r:
                ct = (r.headers.get("content-type") or "").lower()
                if r.status_code >= 400 or "application/pdf" not in ct:
                    return None
                buf = bytearray()
                async for chunk in r.aiter_bytes():
                    buf += chunk
                    if len(buf) > _PDF_MAX:
                        log.info("bookmark pdf too large (>%dMB): %s",
                                 _PDF_MAX >> 20, url[:120])
                        return None
                return bytes(buf) if bytes(buf[:5]) == b"%PDF-" else None
    except Exception:
        return None


async def snapshot(row: dict) -> dict:
    """Make the VM copy. Returns the fields to store:
    snap_state ok|fail, snap_file, snap_len, and title when one was found."""
    url = row["url"]
    lid = int(row["id"])
    out: dict = {"snap_state": "fail"}
    async with _SNAP_SEM:
        if not loaders.is_youtube(url):
            pdf = await _sniff_pdf(url)
            if pdf:
                name = f"{lid}.pdf"
                await asyncio.to_thread(
                    (bookmarks.SNAP_DIR / name).write_bytes, pdf)
                return {"snap_state": "ok", "snap_file": name,
                        "snap_len": len(pdf), "kind": "pdf"}
        try:
            title, body, _hint, _links = await loaders.load_url(
                url, free_only=True)
        except Exception as e:
            log.info("bookmark snapshot load failed for %s: %s", url[:120],
                     str(e)[:160])
            return out
    body = (body or "").strip()
    if title and not title.startswith(("http://", "https://")):
        out["title"] = title[:300]
    if len(body) < _MIN_TEXT:
        return out
    name = f"{lid}.md"
    text = (f"# {title or url}\n\n원문: {url}\n"
            f"보관: {bookmarks._now()}\n\n---\n\n{body}\n")
    await asyncio.to_thread(
        (bookmarks.SNAP_DIR / name).write_text, text, "utf-8")
    out.update(snap_state="ok", snap_file=name, snap_len=len(body))
    return out


async def process(link_id: int) -> dict | None:
    """Fill whatever copy is still missing for one link; returns the
    updated row (None when it vanished or is already being processed)."""
    if link_id in _IN_FLIGHT:
        return None
    _IN_FLIGHT.add(link_id)
    try:
        row = await asyncio.to_thread(bookmarks.get, link_id)
        if not row:
            return None
        if (row.get("url_key") or "").startswith(("tgfile:", "tgtext:")):
            return row          # a stored file / text post — no copies to make
        await asyncio.to_thread(bookmarks.SNAP_DIR.mkdir,
                                parents=True, exist_ok=True)
        fields: dict = {}
        snap_task = None
        if row["snap_state"] != "ok":
            snap_task = asyncio.create_task(snapshot(row))
        if row["archive_state"] != "ok":
            au = await wayback(row["url"])
            fields.update(archive_state="ok" if au else "fail",
                          archive_url=au or row.get("archive_url") or "")
        if snap_task is not None:
            try:
                sf = await snap_task
            except Exception:
                log.exception("bookmark snapshot crashed for #%s", link_id)
                sf = {"snap_state": "fail"}
            # Keep the title already shown (it may be the owner's own
            # edit) unless it is only a site's generic shell title.
            if sf.get("title") and not bookmarks.is_generic_title(
                    row.get("title") or ""):
                sf.pop("title")
            fields.update(sf)
        if "fail" in (fields.get("archive_state"), fields.get("snap_state")):
            fields["attempts"] = int(row.get("attempts") or 0) + 1
        if fields:
            await asyncio.to_thread(bookmarks.set_fields, link_id, **fields)
        return await asyncio.to_thread(bookmarks.get, link_id)
    finally:
        _IN_FLIGHT.discard(link_id)
