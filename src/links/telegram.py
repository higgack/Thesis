"""Telegram side of the 🔖 link archive.

  • A post in the bound 🔖 channel → each URL saved (₩0, no learning),
    one reply listing them, then that reply is edited once the free
    background copies (archive.org + VM text) are done.
  • Binding: the owner creates a channel, adds the bot as admin and
    posts /links_bind there. The bot then asks the OWNER in a private
    chat to confirm — a channel post carries no sender, so the private
    confirmation is what proves it was the owner. No .env edit needed
    (`.env LINKS_CHANNEL_ID` still overrides, see bookmarks.bound_channel).
  • /links [검색어] (private chat or the 🔖 channel) → merged list over
    🔖 links + 학습노트 + RAG, each with its original URL.
"""
from __future__ import annotations

import asyncio
import html as _html
import logging
import os

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (Application, CallbackQueryHandler, CommandHandler,
                          ContextTypes)

from .. import config
from ..store import bookmarks
from . import archive

log = logging.getLogger(__name__)

_SRC_BADGE = {"bm": "🔖", "note": "📝", "rag": "🧠"}
_PENDING_BIND: dict[str, str] = {}      # chat_id → channel title
_BG_TASKS: set[asyncio.Task] = set()
_MAX_URLS = 20


def _is_owner(update: Update) -> bool:
    u = update.effective_user
    return bool(u and u.id == config.TELEGRAM_OWNER_ID)


def _dash_base() -> str:
    token = (os.getenv("DASHBOARD_TOKEN", "") or "").strip()
    base = (os.getenv("DASHBOARD_BASE_URL", "") or "").strip().rstrip("/")
    return f"{base}/{token}" if token and base else ""


def _spawn(coro) -> None:
    t = asyncio.create_task(coro)
    _BG_TASKS.add(t)
    t.add_done_callback(_BG_TASKS.discard)


def _esc(s) -> str:
    # quote=True: values also land inside href="…" (a text_link URL may
    # carry a quote); Telegram HTML accepts &quot; and numeric entities.
    return _html.escape(str(s or ""), quote=True)


# ------------------------------------------------------------ capture ---

def _post_urls(msg) -> list[str]:
    """Telegram text_link targets — a link hidden behind anchor text
    never shows up in msg.text, so parse_post can't see it."""
    out: list[str] = []
    for ents in (msg.entities or [], msg.caption_entities or []):
        for e in ents:
            u = getattr(e, "url", None)
            if getattr(e, "type", None) == "text_link" and u and u not in out:
                out.append(u)
    return out


def _status_line(row: dict) -> str:
    """One link's line in the channel reply."""
    kind = bookmarks.KIND_LABELS.get(row.get("kind") or "web", "🌐 웹")
    title = (row.get("title") or row["url"])[:90]
    tags = " ".join("#" + t for t in (row.get("tags") or "").split())
    line = (f"🔖 <b>#{row['id']}</b> {_esc(kind)} · "
            f"<a href=\"{_esc(row['url'])}\">{_esc(title)}</a>")
    if tags:
        line += f"\n   🏷 {_esc(tags)}"
    a, s = row.get("archive_state"), row.get("snap_state")
    if a == "pending" and s == "pending":
        line += "\n   ⏳ 원본 사본 만드는 중 (archive.org · 본문)"
        return line
    parts = []
    if a == "ok" and row.get("archive_url"):
        parts.append(f"<a href=\"{_esc(row['archive_url'])}\">🗄 archive.org</a>")
    elif a == "fail":
        parts.append("🗄 archive.org ✗")
    if s == "ok":
        size = int(row.get("snap_len") or 0)
        what = (f"📎 PDF {size / 1048576:.1f}MB" if
                (row.get("snap_file") or "").endswith(".pdf")
                else f"📄 본문 {size:,}자")
        base = _dash_base()
        parts.append(f"<a href=\"{_esc(base)}/links/snap/{row['id']}\">{what}</a>"
                     if base else what)
    elif s == "fail":
        parts.append("📄 본문 ✗")
    if parts:
        line += "\n   " + " · ".join(parts)
    return line


async def _finish(ids: list[int], chat_id, reply_id: int, bot) -> None:
    """Background: make the copies, then edit the channel reply once."""
    for lid in ids:
        try:
            await archive.process(lid)
        except Exception:
            log.exception("bookmark process failed for #%s", lid)
    if not reply_id:
        return
    # The reply may list several links (one post, many URLs) — redraw
    # all of them, not just the ones processed now.
    rows = await asyncio.to_thread(bookmarks.by_reply, str(chat_id), reply_id)
    if not rows:
        return
    try:
        await bot.edit_message_text(
            chat_id=chat_id, message_id=reply_id,
            text="\n".join(_status_line(r) for r in rows),
            parse_mode="HTML", disable_web_page_preview=True)
    except Exception as e:
        log.info("bookmark reply edit failed: %s", str(e)[:160])


async def handle_post(msg, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    text = msg.text or msg.caption or ""
    head = text.strip().split(maxsplit=1)
    cmd = head[0].split("@", 1)[0].lower() if head else ""
    if cmd == "/links" and not getattr(msg, "forward_origin", None):
        for piece in _pieces(
                await _search_text(head[1] if len(head) > 1 else "")):
            await msg.reply_text(piece, parse_mode="HTML",
                                 disable_web_page_preview=True)
        return
    urls, tags, memo = bookmarks.parse_post(text, _post_urls(msg))
    if not urls:
        if text.strip() and not cmd.startswith("/"):
            await msg.reply_text("🔖 링크가 없어서 저장하지 않았어 "
                                 "(이 채널은 링크 보관 전용).")
        return
    urls = urls[:_MAX_URLS]
    from ..ingest import loaders
    rows, todo = [], []
    for u in urls:
        row, created = await asyncio.to_thread(
            bookmarks.add, u, tags=tags, memo=memo,
            chat_id=str(msg.chat.id), msg_id=msg.message_id)
        if created:
            try:
                pv = await loaders.fetch_link_preview(u)
            except Exception:
                pv = {}
            if pv.get("title"):
                await asyncio.to_thread(bookmarks.set_fields, row["id"],
                                        title=pv["title"])
                row["title"] = pv["title"]
        if row["archive_state"] != "ok" or row["snap_state"] != "ok":
            todo.append(row["id"])
        rows.append((row, created))
    lines = [(_status_line(r) if c else
              _status_line(r) + "\n   ♻️ 이미 보관된 링크 — 메모만 합쳤어")
             for r, c in rows]
    try:
        reply = await msg.reply_text("\n".join(lines), parse_mode="HTML",
                                     disable_web_page_preview=True)
        reply_id = reply.message_id
    except Exception:
        log.exception("bookmark reply failed")
        reply_id = 0
    for r, _c in rows:
        if reply_id:
            await asyncio.to_thread(bookmarks.set_fields, r["id"],
                                    reply_id=reply_id)
    if todo:
        _spawn(_finish(todo, msg.chat.id, reply_id, ctx.bot))


async def stash_links(urls: list[str], *, tags: list[str] | None = None,
                      memo: str = "") -> int:
    """Save links into the 🔖 archive from another pipeline (e.g. a study
    note whose page couldn't be read) and start their free copies in the
    background. No channel reply exists for these, so nothing is edited
    later; the dashboard shows the result. Returns links saved."""
    from ..ingest import loaders
    n = 0
    for u in urls[:_MAX_URLS]:
        row, created = await asyncio.to_thread(
            bookmarks.add, u, tags=tags or [], memo=memo)
        if created:
            try:
                pv = await loaders.fetch_link_preview(u)
            except Exception:
                pv = {}
            if pv.get("title"):
                await asyncio.to_thread(bookmarks.set_fields, row["id"],
                                        title=pv["title"])
        if row["archive_state"] != "ok" or row["snap_state"] != "ok":
            _spawn(_finish([row["id"]], "", 0, None))
        n += 1
    return n


async def maybe_handle_channel_post(msg, ctx: ContextTypes.DEFAULT_TYPE) -> bool:
    """Called first by bot.on_channel_post. True = handled here."""
    cid = str(msg.chat.id)
    bound = await asyncio.to_thread(bookmarks.bound_channel)
    if bound and cid == bound:
        await handle_post(msg, ctx)
        return True
    text = (msg.text or "").strip()
    if (text.split("@", 1)[0].split(maxsplit=1)[:1] == ["/links_bind"]
            and not getattr(msg, "forward_origin", None)):
        if cid in {c for c in (config.TELEGRAM_CHANNEL_ID,
                               config.STUDY_CHANNEL_ID) if c}:
            await msg.reply_text("이 채널은 이미 수집/학습노트용이라 "
                                 "보관함으로 연결할 수 없어.")
            return True
        title = msg.chat.title or cid
        _PENDING_BIND[cid] = title
        kb = InlineKeyboardMarkup([[
            InlineKeyboardButton("✅ 연결", callback_data=f"lkbind:{cid}"),
            InlineKeyboardButton("취소", callback_data="lkbind:no"),
        ]])
        note = (f"\n\n지금 연결된 보관함 채널({_esc(bound)})은 해제돼."
                if bound else "")
        await ctx.bot.send_message(
            chat_id=config.TELEGRAM_OWNER_ID,
            text=(f"🔖 채널 <b>{_esc(title)}</b>을 링크 보관함으로 연결할까?\n"
                  "연결하면 이 채널에 올린 링크는 학습하지 않고 원본만 "
                  f"보관해.{note}"),
            parse_mode="HTML", reply_markup=kb)
        await msg.reply_text("🔖 개인 대화창에서 [✅ 연결]을 눌러줘.")
        return True
    return False


async def on_bind_callback(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if not _is_owner(update):
        await q.answer("권한 없음", show_alert=True)
        return
    cid = (q.data or "").split(":", 1)[1] if ":" in (q.data or "") else ""
    if cid == "no" or not cid:
        await q.answer("취소")
        await q.edit_message_text("🔖 연결 취소.")
        return
    title = _PENDING_BIND.pop(cid, None)
    if title is None:
        await q.answer("만료된 요청 — 채널에서 /links_bind 다시", show_alert=True)
        return
    await asyncio.to_thread(bookmarks.bind_channel, cid, title)
    await q.answer("연결됨")
    await q.edit_message_text(f"✅ 🔖 링크 보관함 연결: {title}")
    try:
        await ctx.bot.send_message(
            chat_id=cid,
            text=("🔖 이 채널은 이제 링크 보관함이야.\n"
                  "링크를 올리면 학습하지 않고 원본만 보관해 "
                  "(archive.org 사본 + 본문 사본, 비용 ₩0).\n"
                  "링크만 붙여넣으면 돼 (같이 적은 글은 메모로 저장).\n"
                  "정리·찾기는 대시보드 🔖 Links — 카테고리를 직접 만들고 "
                  "링크를 옮겨."))
    except Exception as e:
        log.info("bookmark channel greet failed: %s", str(e)[:160])


# ------------------------------------------------------------- search ---

async def _search_text(q: str) -> str:
    q = (q or "").strip()
    base = _dash_base()
    foot = (f"\n\n🔗 <a href=\"{_esc(base)}/links/\">대시보드 🔖 Links</a>"
            if base else "")
    if not q:
        st = await asyncio.to_thread(bookmarks.stats)
        rows = await asyncio.to_thread(bookmarks.recent, 15)
        head = (f"🔖 <b>링크 보관함</b> — {st['links']:,}개 "
                f"(archive.org {st['archived']:,} · 본문 {st['snapped']:,})\n"
                "찾기: <code>/links 검색어</code>"
                " — 학습노트·RAG 링크까지 같이 찾아")
        if not rows:
            return head + "\n\n아직 보관한 링크가 없어." + foot
        return head + "\n\n" + "\n".join(_status_line(r) for r in rows) + foot
    res = await asyncio.to_thread(bookmarks.search_all, q, limit=30)
    items = res["items"]
    if not items:
        return f"🔍 '{_esc(q)}' — 매칭 없음" + foot
    c = res["counts"]
    lines = [f"🔍 '{_esc(q)}' — {res['total']}개 "
             f"(🔖{c['bm']} · 📝{c['note']} · 🧠{c['rag']})"]
    for it in items:
        badges = "".join(_SRC_BADGE[s] for s in it["srcs"])
        title = (it["title"] or it["url"])[:80]
        line = (f"{badges} <a href=\"{_esc(it['url'])}\">{_esc(title)}</a> "
                f"· {_esc((it['date'] or '')[:10])}")
        bm = it.get("bm") or {}
        if bm.get("archive_url"):
            line += f" · <a href=\"{_esc(bm['archive_url'])}\">🗄</a>"
        if bm.get("snap") and base:
            line += f" · <a href=\"{_esc(base)}/links/snap/{bm['id']}\">📄</a>"
        lines.append(line)
    if res["has_more"]:
        lines.append(f"… 외 {res['total'] - len(items)}개 — 대시보드에서 전체 보기")
    return "\n".join(lines) + foot


def _pieces(text: str, limit: int = 3900) -> list[str]:
    """Split on line boundaries. Every line of _search_text is
    self-contained (its tags open and close on that line), so a split
    never leaves an HTML tag open across messages."""
    out, cur = [], ""
    for ln in text.split("\n"):
        if cur and len(cur) + 1 + len(ln) > limit:
            out.append(cur)
            cur = ln
        else:
            cur = f"{cur}\n{ln}" if cur else ln
    if cur:
        out.append(cur)
    return out


async def cmd_links(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not _is_owner(update):
        return
    text = await _search_text(" ".join(ctx.args or []))
    for piece in _pieces(text):
        await update.message.reply_text(piece, parse_mode="HTML",
                                        disable_web_page_preview=True)


# -------------------------------------------------------------- retry ---

async def _retry_job(ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Every 30 min (and once after boot): finish copies left 'pending'
    by a restart or 'fail' by a flaky archive.org. Silent — it only
    edits the original channel reply, never sends a new message."""
    try:
        rows = await asyncio.to_thread(bookmarks.needs_work, 10)
    except Exception:
        log.exception("bookmark retry query failed")
        return
    for row in rows:
        await _finish([row["id"]], row.get("chat_id") or "",
                      int(row.get("reply_id") or 0), ctx.bot)


def register(app: Application) -> None:
    bookmarks.init()
    app.add_handler(CommandHandler("links", cmd_links))
    app.add_handler(CallbackQueryHandler(on_bind_callback, pattern=r"^lkbind:"))
    app.job_queue.run_repeating(_retry_job, interval=1800, first=90,
                                name="bookmark_copy_retry")
    log.info("🔖 link archive registered (channel=%s)",
             bookmarks.bound_channel() or "미연결")
