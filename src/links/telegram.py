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

_LINKS_GUIDE_TEXT = """🔖 <b>링크 보관함 사용법</b>

<b>1. 왜 따로 있나</b>
학습노트·RAG는 자료를 <b>요약·재구성</b>해서 저장한다. 그런데 나중에 꼭
<b>원본 그대로</b> 다시 봐야 하는 자료가 있고, 봇이 아예 못 읽는 페이지
(로그인·차단·JS 사이트)도 있다. 보관함은 그런 것을 <b>학습하지 않고 원본만</b>
모아 두고, 대시보드에서 카테고리별로 정리해 쉽게 다시 찾는 곳이다.

<b>2. 처음 한 번 (채널 연결)</b>
① 텔레그램에서 채널을 만들고 이 봇을 관리자로 추가
② 그 채널에 <code>/links_bind</code> 입력
③ 봇 개인 대화창에 온 [✅ 연결] 누르기 → 채널에 안내가 올라오면 끝
(.env 수정 필요 없음)

<b>3. 올리는 법</b> (보관함 채널)
• <b>링크</b>: 그냥 붙여넣기. 여러 개도 한 번에.
• <b>파일</b>: PDF·워드·PPT·엑셀·한글·사진·영상·음성을 그냥 올리기.
• 같이 적은 글은 <b>메모</b>로 저장(선택). 태그·형식 필요 없음.
• 같은 링크(추적용 ?utm 꼬리표만 다른 것 포함)·같은 파일을 또 올리면 새로
  만들지 않고 메모만 합친다.

<b>4. 무엇이 보관되나</b>
• 링크 → 🗄 archive.org 사본(원문이 지워져도 열림) + 📄 VM 본문 사본
  (PDF 링크는 파일 그대로, 유튜브는 자막이 있을 때만). 실패하면 30분마다
  최대 3번 다시 시도하고 채널 답장에 결과를 고쳐 적는다.
• 파일 → 📎 원본 파일 그대로 VM에 영구 보관(자동 삭제 없음) + ✈ 이 채널의
  글 자체가 두 번째 원본. 한 파일 500MB 초과면 VM에는 안 받고 텔레그램
  글만 원본으로 둔다.

<b>5. 대시보드 🔖 Links에서 정리·찾기</b>
• 새 항목은 모두 <b>미분류</b>로 들어온다.
• <b>＋ 카테고리</b>로 칸을 직접 만들고, 카테고리 버튼을 누르면 ✏ 이름 변경 ·
  🗑 삭제(삭제해도 안의 링크는 미분류로 돌아갈 뿐).
• 옮기기: 줄마다 드롭다운, 또는 ☐ 여러 개 체크 → 아래 막대에서 한꺼번에.
• ✏ 제목 · ✏ 메모 · ★ 중요 · 🗑 보관함에서 삭제.
• 검색창: 제목·주소·메모. 영문은 단어 앞부분 기준이라 "SEA"가 research에는
  안 걸림. 출처(🔖·📝·🧠)·종류(유튜브·노션·PDF·파일…) 필터.
• 학습노트·RAG로 보낸 링크·파일도 같은 목록에 📝·🧠로 함께 보인다(같은 것은
  한 줄). 단, 그쪽 파일 원본은 남아 있는 동안만 열린다(RAG 원본은 90일 뒤
  자동 삭제) — 꼭 남길 파일은 여기 채널에 올릴 것.

<b>6. 자동으로 들어오는 것</b>
학습노트 채널에 올린 링크를 봇이 못 읽으면 그 링크가 자동으로 여기
(미분류, #학습실패)에 보관된다. RAG 채널 실패는 양이 많아 넣지 않는다.

<b>7. 명령어</b>
• /links — 보관함 개수 + 최근 15개
• /links &lt;검색어&gt; — 보관함·학습노트·RAG의 원문 링크를 한 번에 찾기
• /links_guide — 이 설명서 (보관함 채널에서 /help 를 쳐도 나옴)
• /links_bind — 채널 연결(채널 안에서 입력)

<b>8. 비용</b>
저장·사본 만들기에 AI 호출이 없어 <b>₩0</b>. archive.org·본문 가져오기도 무료.
VM 디스크는 이미 잡혀 있는 용량을 쓰므로 파일이 아주 많아지기 전엔 추가
요금 없음(주간 스냅샷에는 늘어난 만큼 조금 반영).

<b>9. 알아둘 점</b>
• archive.org 사본은 <b>공개</b>된다 — 비공개로 둘 링크는 올리지 말 것.
• 로그인해야 보이는 페이지는 archive.org도 못 담을 수 있다. 그럴 땐 브라우저
  인쇄(Ctrl+P)→PDF 저장 후 파일로 올리면 확실하다."""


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


_FILE_MAX = int(os.getenv("LINKS_FILE_MAX_MB", "500")) * 1024 * 1024


def _tg_link(msg) -> str:
    """t.me link to the post itself — Telegram keeps the original even if
    the VM copy is lost (private channel → t.me/c/<id>/<msg>)."""
    try:
        uname = getattr(msg.chat, "username", None)
        if uname:
            return f"https://t.me/{uname}/{msg.message_id}"
        cid = str(msg.chat.id)
        if cid.startswith("-100"):
            return f"https://t.me/c/{cid[4:]}/{msg.message_id}"
    except Exception:
        pass
    return ""


def _attachment(msg) -> dict | None:
    """The file in a post (document / photo / video / audio / voice) as
    {file_id, uid, name, size}, or None."""
    d = getattr(msg, "document", None)
    if d:
        return {"file_id": d.file_id, "uid": d.file_unique_id,
                "name": d.file_name or f"{d.file_unique_id}.bin",
                "size": d.file_size or 0}
    ph = getattr(msg, "photo", None)
    if ph:
        p = ph[-1]                                   # largest size
        return {"file_id": p.file_id, "uid": p.file_unique_id,
                "name": f"photo_{p.file_unique_id}.jpg",
                "size": p.file_size or 0}
    for attr, ext in (("video", ".mp4"), ("audio", ".mp3"), ("voice", ".ogg")):
        v = getattr(msg, attr, None)
        if v:
            return {"file_id": v.file_id, "uid": v.file_unique_id,
                    "name": getattr(v, "file_name", None)
                    or f"{attr}_{v.file_unique_id}{ext}",
                    "size": v.file_size or 0}
    return None


async def _save_attachment(att: dict, memo: str, msg, tg: str, ctx):
    """Keep the file itself in data/bookmarks/files/<id><ext> — never
    pruned, never learned (₩0). Over LINKS_FILE_MAX_MB (default 500) or
    on a failed download only the Telegram link is kept: the post still
    holds the original."""
    from pathlib import Path
    row, created = await asyncio.to_thread(
        bookmarks.add_file, att["uid"], att["name"], size=att["size"],
        memo=memo, chat_id=str(msg.chat.id), msg_id=msg.message_id,
        tg_link=tg)
    if row["snap_state"] == "ok" and bookmarks.snap_path(row):
        return row, created
    fields: dict = {"snap_state": "fail"}
    if att["size"] and att["size"] > _FILE_MAX:
        log.info("bookmark file too large (%d bytes) — link only", att["size"])
    else:
        ext = Path(att["name"]).suffix.lower()
        ext = ext if 1 < len(ext) <= 11 and ext[1:].isalnum() else ""
        rel = f"files/{row['id']}{ext}"
        dest = bookmarks.SNAP_DIR / rel
        try:
            await asyncio.to_thread(dest.parent.mkdir, parents=True,
                                    exist_ok=True)
            tf = await ctx.bot.get_file(att["file_id"])
            await tf.download_to_drive(custom_path=dest)
            size = await asyncio.to_thread(lambda: dest.stat().st_size)
            fields = {"snap_state": "ok", "snap_file": rel, "snap_len": size,
                      "file_size": size}
        except Exception as e:
            log.warning("bookmark file download failed: %s", str(e)[:160])
    await asyncio.to_thread(bookmarks.set_fields, row["id"], **fields)
    row.update(fields)
    return row, created


def _status_line(row: dict) -> str:
    """One link's line in the channel reply."""
    if (row.get("url_key") or "").startswith("tgfile:"):
        size = int(row.get("file_size") or 0)
        mb = f" ({size / 1048576:.1f}MB)" if size else ""
        state = ("✅ 원본 파일 보관" if row.get("snap_state") == "ok" else
                 "⚠️ VM 저장 실패 — 이 텔레그램 글이 원본")
        return (f"📎 <b>#{row['id']}</b> {_esc(row.get('title') or '')}{mb}"
                f"\n   {state}")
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
    if (cmd in ("/links_guide", "/help", "/start", "/guide")
            and not getattr(msg, "forward_origin", None)):
        await msg.reply_text(_LINKS_GUIDE_TEXT, parse_mode="HTML",
                             disable_web_page_preview=True)
        return
    if cmd == "/links" and not getattr(msg, "forward_origin", None):
        for piece in _pieces(
                await _search_text(head[1] if len(head) > 1 else "")):
            await msg.reply_text(piece, parse_mode="HTML",
                                 disable_web_page_preview=True)
        return
    urls, tags, memo = bookmarks.parse_post(text, _post_urls(msg))
    att = _attachment(msg)
    if not urls and not att:
        if text.strip() and not cmd.startswith("/"):
            await msg.reply_text("🔖 링크나 파일이 없어서 저장하지 않았어 "
                                 "(이 채널은 원본 보관 전용).")
        return
    urls = urls[:_MAX_URLS]
    tg = _tg_link(msg)
    from ..ingest import loaders
    rows, todo = [], []
    if att:
        rows.append(await _save_attachment(att, memo, msg, tg, ctx))
    for u in urls:
        row, created = await asyncio.to_thread(
            bookmarks.add, u, tags=tags, memo=memo,
            chat_id=str(msg.chat.id), msg_id=msg.message_id, tg_link=tg)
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
              _status_line(r) + "\n   ♻️ 이미 보관된 것 — 메모만 합쳤어")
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
        log.info("🔖 /links_bind from channel %s (%s)", cid, title)
        _PENDING_BIND[cid] = title
        kb = InlineKeyboardMarkup([[
            InlineKeyboardButton("✅ 연결", callback_data=f"lkbind:{cid}"),
            InlineKeyboardButton("취소", callback_data="lkbind:no"),
        ]])
        note = (f"\n\n지금 연결된 보관함 채널({_esc(bound)})은 해제돼."
                if bound else "")
        try:
            await ctx.bot.send_message(
                chat_id=config.TELEGRAM_OWNER_ID,
                text=(f"🔖 채널 <b>{_esc(title)}</b>을 링크 보관함으로 "
                      "연결할까?\n연결하면 이 채널에 올린 링크·파일은 학습하지 "
                      f"않고 원본만 보관해.{note}"),
                parse_mode="HTML", reply_markup=kb)
        except Exception as e:
            log.exception("🔖 bind confirmation DM failed")
            await msg.reply_text(
                "🔖 개인 대화창으로 확인 버튼을 못 보냈어 "
                f"({str(e)[:120]}). 봇과의 개인 대화창에서 /start 를 한 번 "
                "누른 뒤 여기서 /links_bind 를 다시 보내줘.")
            return True
        await msg.reply_text("🔖 개인 대화창에서 [✅ 연결]을 눌러줘.")
        log.info("🔖 bind confirmation sent for %s", cid)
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


async def cmd_links_guide(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not _is_owner(update):
        return
    for piece in _pieces(_LINKS_GUIDE_TEXT):
        await update.message.reply_text(piece, parse_mode="HTML",
                                        disable_web_page_preview=True)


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
    app.add_handler(CommandHandler("links_guide", cmd_links_guide))
    app.add_handler(CallbackQueryHandler(on_bind_callback, pattern=r"^lkbind:"))
    app.job_queue.run_repeating(_retry_job, interval=1800, first=90,
                                name="bookmark_copy_retry")
    log.info("🔖 link archive registered (channel=%s)",
             bookmarks.bound_channel() or "미연결")
