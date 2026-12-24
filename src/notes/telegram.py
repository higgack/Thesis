"""Telegram surface for the study-notes subsystem.

- handle_study_post(): a message in the dedicated study channel →
  parse (reusing loaders) → synthesise a note → notify the owner.
- /notes       : count + dashboard link.
- /notes_guide : detailed usage (also repliable in-channel for pinning).

No spaced-repetition review UI — the user browses notes daily on the
dashboard. The SRS data layer (note_srs, srs.py) stays dormant in case
it's wanted again.

Owner-gated. Registered from bot.py via register(app); on_channel_post
routes the study channel here (config.STUDY_CHANNEL_ID) before the
normal brain-ingest path, so study material never pollutes the wiki.
"""
from __future__ import annotations

import html as _html
import logging
import os
import re

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (Application, CallbackQueryHandler, CommandHandler,
                          ContextTypes)

from .. import config
from . import channel, store

log = logging.getLogger(__name__)

_URL_RE = re.compile(r"https?://[^\s<>\")]+")

# 노트 방식(일반/책) 질문의 대기 항목: pid → payload dict.
# 처음엔 메모리 전용이었는데, 대형 파일 여러 개를 올린 사이 배포/워치독
# 재시작이 끼면 버튼 전부가 "만료"로 죽어 사용자가 파일을 전부 다시
# 찾아 올려야 했다 (2026-08-27 실제 발생, 8건 유실). 이제 디스크에
# 저장해 재시작을 넘긴다 — 봇 file_id 는 같은 토큰이면 재시작 후에도
# 유효하므로 파일 본문이 아니라 file_id 만 저장하면 된다.
_PENDING_MODE: dict[str, dict] = {}
_PENDING_TTL_SEC = 48 * 3600     # 이틀 — 이제 재시작에도 살아남으니 넉넉히
_PENDING_PATH = config.DATA_DIR / "notes_pending_mode.json"
_PENDING_LOADED = False


def _persist_pending() -> None:
    import json as _j
    import os as _os
    try:
        tmp = _PENDING_PATH.with_suffix(".tmp")
        tmp.write_text(_j.dumps(_PENDING_MODE, ensure_ascii=False),
                       encoding="utf-8")
        _os.replace(tmp, _PENDING_PATH)
    except Exception:
        log.warning("notes pending persist failed", exc_info=True)


def _load_pending() -> None:
    global _PENDING_LOADED
    if _PENDING_LOADED:
        return
    _PENDING_LOADED = True
    import json as _j
    try:
        if _PENDING_PATH.exists():
            d = _j.loads(_PENDING_PATH.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                for k, v in d.items():
                    _PENDING_MODE.setdefault(k, v)
    except Exception:
        log.warning("notes pending load failed", exc_info=True)


def _prune_pending(now: float) -> None:
    for k in [k for k, v in _PENDING_MODE.items()
              if now - float(v.get("ts", 0)) > _PENDING_TTL_SEC]:
        _PENDING_MODE.pop(k, None)


def _stash_pending(msg) -> str:
    import time as _t
    import uuid as _u
    _load_pending()
    now = _t.time()
    _prune_pending(now)
    doc = getattr(msg, "document", None)
    payload = {
        "ts": now,
        "text": (msg.text or msg.caption or ""),
        "doc_file_id": getattr(doc, "file_id", None) if doc else None,
        "doc_file_name": getattr(doc, "file_name", None) if doc else None,
    }
    pid = _u.uuid4().hex[:12]
    _PENDING_MODE[pid] = payload
    _persist_pending()
    return pid


# 클릭된 작업의 영속 큐. 클릭 즉시 여기 기록되고, 워커가 한 건씩
# 처리 완료 후에만 지운다 — 대기 중 재시작이 와도 부팅 때 이어서 처리
# ("앞에 꺼 끝나면 내가 명령한 거 순차적으로, 신경 안 쓰게" — 사용자
# 요청 2026-08-27; 직전 버전은 큐가 메모리라 재시작에 또 잃었다).
_MODE_QUEUE: list[dict] = []
_QUEUE_PATH = config.DATA_DIR / "notes_mode_queue.json"
_QUEUE_LOADED = False
_DRAINING = False


def _persist_queue() -> None:
    import json as _j
    import os as _os
    try:
        tmp = _QUEUE_PATH.with_suffix(".tmp")
        tmp.write_text(_j.dumps(_MODE_QUEUE, ensure_ascii=False),
                       encoding="utf-8")
        _os.replace(tmp, _QUEUE_PATH)
    except Exception:
        log.warning("notes mode queue persist failed", exc_info=True)


def _load_queue() -> None:
    global _QUEUE_LOADED
    if _QUEUE_LOADED:
        return
    _QUEUE_LOADED = True
    import json as _j
    try:
        if _QUEUE_PATH.exists():
            d = _j.loads(_QUEUE_PATH.read_text(encoding="utf-8"))
            if isinstance(d, list):
                _MODE_QUEUE.extend(x for x in d if isinstance(x, dict))
    except Exception:
        log.warning("notes mode queue load failed", exc_info=True)


async def _drain_mode_queue(bot) -> None:
    """큐를 앞에서부터 한 건씩. 완료 후에만 큐에서 제거하므로 처리 중
    재시작이 와도 그 건부터 다시 시작한다. 한 건의 실패는 표시만 하고
    다음 건으로 넘어간다 — 큐 전체가 한 건에 볼모잡히지 않게."""
    global _DRAINING
    if _DRAINING:
        return
    _DRAINING = True
    import types as _types
    try:
        while _MODE_QUEUE:
            job = _MODE_QUEUE[0]
            prog = None
            if job.get("q_message_id"):
                prog = _types.SimpleNamespace(
                    chat_id=job.get("q_chat_id") or config.TELEGRAM_OWNER_ID,
                    message_id=job["q_message_id"])
                try:
                    await bot.edit_message_text(
                        f"📒 노트 만드는 중… "
                        f"({'📚 책 모드' if job.get('mode') == 'book' else '📝 일반'})",
                        chat_id=prog.chat_id, message_id=prog.message_id)
                except Exception:
                    pass
            try:
                await _process_study_post(
                    _msg_from_payload(job),
                    _types.SimpleNamespace(bot=bot),
                    mode="book" if job.get("mode") == "book" else "normal",
                    progress_msg=prog)
            except Exception:
                log.exception("notes mode queue item failed")
                if prog is not None:
                    try:
                        await bot.edit_message_text(
                            "⚠️ 처리 실패 — 이 자료만 다시 올려줘. (뒤 항목은 계속 진행)",
                            chat_id=prog.chat_id, message_id=prog.message_id)
                    except Exception:
                        pass
            _MODE_QUEUE.pop(0)
            _persist_queue()
    finally:
        _DRAINING = False


async def _resume_queue_job(context) -> None:
    """부팅 후 남은 큐 재개 (register 에서 예약)."""
    _load_queue()
    if _MODE_QUEUE:
        log.info("notes mode queue: resuming %d item(s) after restart",
                 len(_MODE_QUEUE))
        await _drain_mode_queue(context.bot)


def _msg_from_payload(payload: dict):
    """디스크에서 복원한 payload 를 _process_study_post 가 읽는 msg 형태로.
    질문은 문서/URL/텍스트에만 던지므로 그 세 필드만 있으면 된다."""
    import types as _types
    doc = None
    if payload.get("doc_file_id"):
        doc = _types.SimpleNamespace(file_id=payload["doc_file_id"],
                                     file_name=payload.get("doc_file_name"))
    return _types.SimpleNamespace(
        text=payload.get("text") or None, caption=None, document=doc,
        voice=None, audio=None, video=None, photo=None,
        chat_id=config.TELEGRAM_OWNER_ID)
_DOC_EXTS = ("pdf", "pptx", "docx", "xlsx", "xls", "hwp", "hwpx")
# 파일 첨부로 온 오디오(msg.document)도 음성 경로로 재라우팅하기 위한 확장자.
_AUDIO_EXTS = ("mp3", "m4a", "wav", "ogg", "oga", "flac", "aac", "opus",
               "wma")

_NOTES_GUIDE_TEXT = """📒 <b>학습 노트 사용법</b>

내가 공부한 자료를 다시 읽고 되새김질하는 개인 노트 시스템.

<b>1. 자료 넣기</b>
전용 학습 채널에 그냥 올리면 자동 노트화 (두뇌 학습과 동일 타입):
• URL · 유튜브 · PDF · PPTX · DOCX · XLSX · HWP/HWPX(한글) · 텍스트
• 🎙 <b>음성/오디오</b> (mp3·m4a·wav 등, 파일 첨부도 OK) — Gemini STT
  전사 → 노트. 캡션을 달면 전사문 앞에 붙음.
• 🎬 <b>영상</b> (20MB, 영상 버킷 설정 시 2GB·60분까지) — Gemini가
  화면(텍스트/차트)+음성을 통째로 읽어서 노트. 긴 영상은 15분 구간별로
  정리(입력 1분 ≈ ₩9). 한도를 넘으면 짧게 잘라서 다시.
• 🖼 <b>사진</b> — 캡션 ≥80자면 캡션으로(무료), 짧으면 Vision OCR.
  캡션에 [OCR] 넣으면 강제 OCR.
• 문서·URL·텍스트는 올리면 먼저 <b>[📝 일반 / 📚 책 모드]</b> 버튼으로
  방식을 물어봄 — 책 모드는 장문 자료(책·긴 리포트)용으로
  핵심 모델 → 장별 핵심 → 용어집 → 치트시트 구조로 정리
  (음성·영상·사진은 묻지 않고 일반). 호출은 동일 1회, 비용 거의 같음.
• 선택하면 DM으로 <i>📒 노트 만드는 중…</i> → 완료/실패 알림
• <b>중복은 합성 전에 걸러짐</b>(비용 0): 같은 URL·파일명이거나 본문이 같으면 새 노트를 안 만들고 <b>♻️ 이미 노트가 있어 건너뜀</b>으로 알려줌. 추적 파라미터만 다른 URL·이름만 바꾼 파일도 본문 해시로 잡고, <b>붙여넣은 글도 길이와 상관없이</b> 같은 글이면 잡음(2026-09-19 수정 — 그 전에는 짧은 글이 그냥 통과했음). 두뇌(RAG)에 이미 있는 자료는 <b>막지 않음</b> — 보관용과 되새김질용은 별개라 일부러 그렇게 뒀음.
• 텍스트 살아있는 자료가 최적 (스캔 PDF는 OCR, 최대 7p)

<b>2. 노트 = 요약이 아님</b>
🎯 한 줄 요지 · 🧠 개념 지도(Mermaid 다이어그램) · 📖 정리(표·수식 보존) · 🔑 핵심 용어. 수식은 $...$로 렌더링.

<b>3. 명령어</b>
• /notes — 노트 개수 + 대시보드 링크
• /notes_guide — 이 도움말

<b>4. 대시보드</b>
노트 본문(KaTeX 수식·마크다운 표·Mermaid 다이어그램) + 노트별 💰비용·⏱시간 + 오늘/이번달 노트 비용 + 🗑 삭제. Archive·Wiki·Commands와 상호 연결.
목록은 <b>월 → 일로 접혀</b> 나오고 최신 날짜만 펼쳐져 있어(⊕ 전체 펼치기로 한 번에). 검색·필터를 걸면 해당 섹션이 자동으로 펼쳐지고 0건인 날짜는 숨는다. 종류별·유형별 정렬을 고르면 날짜 묶음 없이 평탄하게 보인다.
<b>종류(카테고리) 고치기</b>: 노트 줄의 종류 배지를 누르면 목록이 떠서 바로 고른다(한 번에). 자동 분류는 없다 — 새 노트는 모두 <b>미분류</b>로 들어오고(예외: KIND IR 자동 수집 노트는 <b>IR</b>, /ir), 내가 배지를 눌러 직접 옮긴다(대시보드 「📥 미분류」 버튼으로 아직 안 옮긴 것만 모아 보기).
<b>제목 바꾸기</b>: 노트 줄의 ✏ 버튼을 누르고 새 제목을 넣는다. 노트 본문 맨 위 제목줄도 같이 바뀌고, 재학습해도 유지된다.

<b>5. 비용</b>
노트 합성은 <b>Claude 구독</b>으로 ₩0. 한도가 찼거나 오류면 Gemini flash가 대신 씀(~₩수십) · 파싱 무료(로컬) · OCR 페이지만 유료.
드물게 모델이 같은 문자를 반복하며 폭주하면 1회만 다시 합성해(비용 2배,
노트별 💰에 합산). 재시도도 폭주하면 더 나은 쪽을 저장하고 멈춘다."""


def _is_owner(update: Update) -> bool:
    u = update.effective_user
    return bool(u and u.id == config.TELEGRAM_OWNER_ID)


def _dash_link(note_id: str | None = None) -> str:
    token = (os.getenv("DASHBOARD_TOKEN", "") or "").strip()
    base = (os.getenv("DASHBOARD_BASE_URL", "") or "").strip().rstrip("/")
    if not token or not base:
        return ""
    if note_id:
        return f"{base}/{token}/notes/note-{note_id}.html"
    return f"{base}/{token}/notes/"


# ----------------------------------------------------------- ingest ---

async def _channel_command(cmd: str, chat_id, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Reply to a command posted *in* the study channel (so the guide can
    be pinned). Telegram never echoes the bot's own channel posts back,
    so this can't re-trigger handle_study_post."""
    if cmd in ("notes_guide", "help", "guide", "start", "notes_help"):
        await ctx.bot.send_message(chat_id, _NOTES_GUIDE_TEXT,
                                   parse_mode="HTML", disable_web_page_preview=True)
    elif cmd == "notes":
        st = store.stats()
        await ctx.bot.send_message(
            chat_id, f"📒 <b>학습 노트</b> · 총 {st['notes']}개\n"
            "ℹ️ 사용법: /notes_guide", parse_mode="HTML")
    else:
        await ctx.bot.send_message(
            chat_id, f"알 수 없는 명령: /{cmd}\nℹ️ 사용법: /notes_guide")


async def handle_study_post(msg, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Route one study-channel message to the notes pipeline, with a
    live progress message so the owner is never left in the dark
    (success, empty-extraction, or error all get surfaced)."""
    owner = config.TELEGRAM_OWNER_ID
    text = msg.text or msg.caption or ""

    # Commands typed in the channel → reply in the channel (pinnable),
    # never ingested as study material.
    stripped = text.strip()
    if stripped.startswith("/"):
        cmd = stripped[1:].split()[0].split("@")[0].lower() if len(stripped) > 1 else ""
        log.info("study channel command: /%s", cmd)
        try:
            await _channel_command(cmd, msg.chat_id, ctx)
        except Exception:
            log.warning("study channel command reply failed: /%s", cmd)
        return

    doc = getattr(msg, "document", None)
    voice = getattr(msg, "voice", None)
    audio = getattr(msg, "audio", None)
    video = getattr(msg, "video", None)
    photo = getattr(msg, "photo", None)
    # 오디오가 일반 파일 첨부(document)로 오면 음성 경로로 재라우팅 —
    # 두뇌(RAG) 학습과 동일하게 모든 인입 타입을 지원한다 (2026-07 요청).
    if doc and not audio and \
            (doc.file_name or "").lower().rsplit(".", 1)[-1] in _AUDIO_EXTS:
        audio, doc = doc, None
    url_m = _URL_RE.search(text)
    src_label = (doc.file_name if doc else None) or \
        ("음성 메모" if voice else None) or \
        ((getattr(audio, "file_name", None) or getattr(audio, "title", None)
          or "오디오") if audio else None) or \
        ("영상" if video else None) or \
        ("사진" if photo else None) or \
        (url_m.group(0) if url_m else "텍스트")
    log.info("study post received: %s", src_label)

    # 일반/책 모드 질문 (사용자 요청 2026-08-27): 문서·URL·순수 텍스트만.
    # 음성·영상·사진은 장 구조가 없어 책 모드가 무의미 → 묻지 않고 일반.
    bookable = bool(doc or url_m
                    or (text.strip() and not (voice or audio or video or photo)))
    if bookable:
        pid = _stash_pending(msg)
        try:
            await ctx.bot.send_message(
                owner,
                f"📒 <b>{_html.escape(src_label)}</b>\n노트 방식을 골라줘:",
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("📝 일반",
                                         callback_data=f"notemode:{pid}:normal"),
                    InlineKeyboardButton("📚 책 모드",
                                         callback_data=f"notemode:{pid}:book"),
                ]]))
            return
        except Exception:
            # 질문 전송 실패(네트워크 등) → 기존 동작(일반)으로 진행,
            # 자료가 조용히 사라지는 일은 없게.
            log.warning("note mode ask failed — falling back to normal")
            _PENDING_MODE.pop(pid, None)

    await _process_study_post(msg, ctx, mode="normal")


async def on_notemode_callback(update: Update,
                               ctx: ContextTypes.DEFAULT_TYPE) -> None:
    q = update.callback_query
    if not q or not _is_owner(update):
        return
    try:
        _, pid, mode = (q.data or "").split(":", 2)
    except ValueError:
        await q.answer()
        return
    _load_pending()
    entry = _PENDING_MODE.pop(pid, None)
    _persist_pending()
    await q.answer()
    if entry is None:
        # 중복 전달 방어. 텔레그램은 answerCallbackQuery 응답이 늦으면
        # 같은 콜백을 다시 보내고, 이 봇은 실제로 2시간에 21건씩
        # httpx.ConnectTimeout 을 낸다(2026-09-09 확인). 재전달이 오면
        # pid 는 1차 전달이 이미 소비해서 없는데, 예전 코드는 그걸
        # 무조건 "만료(48시간 경과)"라고 단정하고 **같은 메시지를 다시
        # 편집**했다 — 1차가 써둔 "대기열 N번째"를 거짓 오류로 덮어써서,
        # 5분 전에 넣은 자료가 이틀 지난 것처럼 보였다. 접수는 정상이고
        # 큐에서 처리되는 중인데도.
        #
        # 그래서 단정하지 말고 큐를 먼저 본다. 나이를 알 방법이 없으니
        # 만료라고 말할 근거도 없다.
        _load_queue()
        pos = next((i + 1 for i, e in enumerate(_MODE_QUEUE)
                    if e.get("pid") == pid), 0)
        try:
            if pos:
                label = "📚 책 모드" if mode == "book" else "📝 일반"
                await q.edit_message_text(
                    f"{label} 선택됨 — 대기열 {pos}번째 (순서대로 자동 처리)")
            else:
                await q.edit_message_text(
                    "이미 접수된 요청이야 — 처리 중이거나 끝났어.\n"
                    "결과가 안 왔으면 자료를 다시 올려줘. "
                    "(오래된 버튼이면 48시간이 지나 정리된 것일 수도 있어)")
        except Exception:
            pass
        return
    label = "📚 책 모드" if mode == "book" else "📝 일반"
    # 직접 처리하지 않고 영속 큐에 적재 — 순서 보장 + 재시작 생존.
    _load_queue()
    qmsg = getattr(q, "message", None)
    entry["mode"] = "book" if mode == "book" else "normal"
    entry["q_chat_id"] = getattr(qmsg, "chat_id", None)
    entry["q_message_id"] = getattr(qmsg, "message_id", None)
    # 큐에도 pid 를 남긴다 — 같은 콜백이 다시 전달됐을 때 위쪽 분기가
    # "이미 큐에 있음"을 확인할 수 있는 유일한 단서다.
    entry["pid"] = pid
    _MODE_QUEUE.append(entry)
    _persist_queue()
    pos = len(_MODE_QUEUE)
    try:
        await q.edit_message_text(
            f"{label} 선택됨 — 대기열 {pos}번째 (순서대로 자동 처리)")
    except Exception:
        pass
    import asyncio as _aio
    _aio.get_running_loop().create_task(_drain_mode_queue(ctx.bot))


# 대형 자료 여러 개가 동시에 돌면 2 vCPU 에서 서로 밟고 재시작을
# 부른다 — 사용자 요청(2026-08-27 "천천히 하나씩")대로 노트 처리는
# 한 번에 하나만. 나머지는 이 락에서 순서를 기다리고, 기다리는 동안
# 진행 메시지에 대기 중임을 표시한다.
_PROCESS_LOCK = None


def _get_process_lock():
    global _PROCESS_LOCK
    import asyncio as _aio
    if _PROCESS_LOCK is None:
        _PROCESS_LOCK = _aio.Lock()
    return _PROCESS_LOCK


async def _process_study_post(msg, ctx: ContextTypes.DEFAULT_TYPE,
                              mode: str = "normal",
                              progress_msg=None) -> None:
    lock = _get_process_lock()
    if lock.locked() and progress_msg is not None:
        try:
            await ctx.bot.edit_message_text(
                "⏳ 앞 노트 작업이 끝나면 시작할게 (순서 대기 중)",
                chat_id=progress_msg.chat_id,
                message_id=progress_msg.message_id)
        except Exception:
            pass
    async with lock:
        await _process_study_post_inner(msg, ctx, mode, progress_msg)


async def _process_study_post_inner(msg, ctx: ContextTypes.DEFAULT_TYPE,
                                    mode: str = "normal",
                                    progress_msg=None) -> None:
    owner = config.TELEGRAM_OWNER_ID
    text = msg.text or msg.caption or ""
    doc = getattr(msg, "document", None)
    voice = getattr(msg, "voice", None)
    audio = getattr(msg, "audio", None)
    video = getattr(msg, "video", None)
    photo = getattr(msg, "photo", None)
    if doc and not audio and \
            (doc.file_name or "").lower().rsplit(".", 1)[-1] in _AUDIO_EXTS:
        audio, doc = doc, None
    url_m = _URL_RE.search(text)
    src_label = (doc.file_name if doc else None) or \
        ("음성 메모" if voice else None) or \
        ((getattr(audio, "file_name", None) or getattr(audio, "title", None)
          or "오디오") if audio else None) or \
        ("영상" if video else None) or \
        ("사진" if photo else None) or \
        (url_m.group(0) if url_m else "텍스트")

    progress = progress_msg
    if progress is None:
        try:
            progress = await ctx.bot.send_message(
                owner, f"📒 노트 만드는 중… ({src_label})")
        except Exception:
            progress = None

    urls = _URL_RE.findall(text)
    note_ids: list[str] = []
    err: str | None = None
    # 이번 요청에서 중복으로 건너뛴 노트를 구분해 보여주려면 반드시
    # 여기서 시작해야 한다 (channel._DUP_NOTES 주석 참조).
    channel.begin_dup_tracking()
    try:
        # 0) 음성/오디오 → 두뇌 경로와 같은 Gemini STT → 전사문으로 노트.
        #    임시 파일로 받고 전사 후 즉시 삭제 (노트는 텍스트만 보존;
        #    1.5h 강의 mp3를 data/files에 쌓아둘 이유가 없다).
        if voice or audio:
            import asyncio as _aio
            import tempfile
            from pathlib import Path as _P
            from ..ingest.loaders import transcribe_audio_async
            from ..ingest.pipeline import STT_MAX_BYTES
            media = voice or audio
            size = int(getattr(media, "file_size", 0) or 0)
            if size > STT_MAX_BYTES:
                # 다운로드조차 하지 않는다 — 128MB를 RAM에 올렸다 실패하는
                # 경로가 봇을 메모리 한계로 몰았음 (2026-07-04).
                raise ValueError(
                    f"오디오 {size // (1024 * 1024)}MB — STT 한도 20MB 초과. "
                    "20분 안팎(≈15-20MB)으로 분할해서 올려줘.")
            mime = getattr(media, "mime_type", None) or (
                "audio/ogg" if voice else "audio/mpeg")
            with tempfile.TemporaryDirectory(prefix="note_audio_") as td:
                tmp = _P(td) / "audio.bin"
                tf = await ctx.bot.get_file(media.file_id)
                await tf.download_to_drive(str(tmp))
                data = await _aio.to_thread(tmp.read_bytes)
            transcript = await transcribe_audio_async(
                data, mime_type=mime, purpose="notes")
            if transcript:
                cap = (msg.caption or "").strip()
                body = (cap + "\n\n" + transcript).strip() if cap \
                    else transcript
                ref = f"tg-audio:{media.file_unique_id}"
                nid = await channel.ingest_text(
                    "audio", ref, body,
                    title=None if src_label in ("음성 메모", "오디오")
                    else src_label)
                if nid:
                    note_ids.append(nid)
        # 0-a) 영상 → 두뇌 경로와 같은 Gemini 네이티브 비디오 이해(화면+
        #      음성 한 번에) → 텍스트로 노트. 20MB 이하는 inline, 그보다
        #      크면(VIDEO_BUCKET 설정 시, 2026-12-13) 로컬 Bot API 파일 →
        #      GCS → Vertex. 다운로드 전에 file_size로 먼저 거른다.
        #      한도 초과·길이 초과는 ValueError(VideoRefused)로 사용자에게.
        elif video:
            from ..ingest.loaders import (transcribe_video_async,
                                          transcribe_video_file_async)
            from ..ingest.pipeline import VIDEO_MAX_BYTES, video_size_limit
            limit = video_size_limit()
            size = int(getattr(video, "file_size", 0) or 0)
            if size > limit:
                log.warning("notes video refused: %dMB > limit %dMB",
                            size // (1024 * 1024), limit // (1024 * 1024))
                raise ValueError(
                    f"영상 {size // (1024 * 1024)}MB — 처리 한도 "
                    f"{limit // (1024 * 1024)}MB 초과. "
                    "짧게 잘라서 다시 올리거나, 긴 영상은 유튜브 업로드 후 "
                    "링크로 보내줘.")
            mime = getattr(video, "mime_type", None) or "video/mp4"
            if size > VIDEO_MAX_BYTES:
                # read_timeout: the local Bot API fetches the file inside
                # getFile; the 180s default is short for a big video.
                tf = await ctx.bot.get_file(video.file_id, read_timeout=900)
                path = await tf.download_to_drive()
                transcript = await transcribe_video_file_async(
                    str(path), mime_type=mime)
            else:
                tf = await ctx.bot.get_file(video.file_id)
                data = bytes(await tf.download_as_bytearray())
                transcript = await transcribe_video_async(data, mime_type=mime)
            if transcript:
                cap = (msg.caption or "").strip()
                body = (cap + "\n\n" + transcript).strip() if cap \
                    else transcript
                ref = f"tg-video:{video.file_unique_id}"
                nid = await channel.ingest_text("video", ref, body)
                if nid:
                    note_ids.append(nid)
        # 0-b) 사진 → 캡션 우선, 부족하면 Vision OCR (두뇌 경로와 동일
        #      정책: 캡션 ≥80자는 무료 경로, "[OCR]" 태그로 강제 OCR).
        elif photo:
            from ..ingest.loaders import ocr_image_async
            p = photo[-1]  # 최대 해상도
            tf = await ctx.bot.get_file(p.file_id)
            data = bytes(await tf.download_as_bytearray())
            cap = (msg.caption or "").strip()
            force_ocr = "[OCR]" in cap.upper()
            cap_clean = cap.replace("[OCR]", "").replace("[ocr]", "").strip()
            if len(cap_clean) >= 80 and not force_ocr:
                body = cap_clean
            else:
                ocr_text = await ocr_image_async(
                    data, mime_type="image/jpeg") or ""
                body = (cap_clean + "\n\n" + ocr_text).strip() \
                    if cap_clean else ocr_text
            if body.strip():
                nid = await channel.ingest_text(
                    "image", f"tg-photo:{p.file_unique_id}", body)
                if nid:
                    note_ids.append(nid)
        # 1) Attached document (pdf/office) → download + ingest.
        if doc and (doc.file_name or "").lower().rsplit(".", 1)[-1] in _DOC_EXTS:
            # Final component only — a sender-controlled "../" name would
            # otherwise write outside data/files.
            from pathlib import Path as _SafeP
            dest = config.DATA_DIR / "files" / (
                _SafeP(doc.file_name or "").name or f"{doc.file_id}.bin")
            tf = await ctx.bot.get_file(doc.file_id)
            await tf.download_to_drive(str(dest))
            nid = await channel.ingest_file(dest, mode=mode)
            if nid:
                note_ids.append(nid)
        # 2) URLs in the body (blog/web/youtube/arxiv) → learn the LINKED
        #    content (the actual article), not the message text.
        for url in urls:
            nid = await channel.ingest_url(url, mode=mode)
            if nid:
                note_ids.append(nid)
        # 3) Plain text only — ONLY when there is no doc AND no URL. A URL
        #    that failed extraction must NOT fall back to the message text:
        #    that built a misleading note from the Telegram link preview
        #    snippet instead of the real article (blog/news divergence bug).
        if not note_ids and text.strip() and not doc and not urls:
            nid = await channel.ingest_text("text", "study-text", text,
                                            mode=mode)
            if nid:
                note_ids.append(nid)
    except Exception as e:
        log.exception("study post failed")
        err = str(e)[:160]

    # Build the outcome message (success / empty / error).
    if note_ids:
        # ingest_text() 는 중복일 때 **기존 노트 id 를 그대로 반환**하므로
        # note_ids 만으로는 새 노트와 구분이 안 된다. 둘을 갈라서 보여준다
        # — 안 그러면 중복이 실제로 걸러졌는지 화면으로 확인할 수 없고,
        # 그게 사용자가 "중복 잘 잡는 거 맞지?" 라고 되묻게 된 이유다
        # (2026-09-18). RAG 쪽의 "🚫 학습 안 함 (duplicate)" 와 같은 역할.
        dups = channel.duplicates()
        fresh = [x for x in note_ids if x not in dups]
        skipped = [x for x in note_ids if x in dups]

        def _entry(nid: str) -> str:
            n = store.get_note(nid)
            title = (n or {}).get("title") or nid
            link = _dash_link(nid)
            # Escaped: an LLM/source title like "P/E < 10 전략" made
            # Telegram reject the edit — the owner stayed on "노트 만드는
            # 중…" although the note was saved.
            return (f"• <b>{_html.escape(str(title))}</b>"
                    + (f"\n  🔗 {_html.escape(link, quote=False)}" if link else ""))

        lines: list[str] = []
        if fresh:
            lines.append("📒 <b>학습 노트 생성 완료</b>")
            lines.extend(_entry(x) for x in fresh)
        if skipped:
            if fresh:
                lines.append("")
            lines.append("♻️ <b>이미 노트가 있어 건너뜀</b> "
                         "(LLM 합성 안 함 → 비용 0)")
            lines.extend(_entry(x) for x in skipped)
        out = "\n".join(lines)
    elif err:
        out = f"⚠️ 노트 생성 실패: {_html.escape(err)}"
    elif urls:
        # A link was given but its content couldn't be extracted — say so
        # honestly rather than fabricating a note from the link preview.
        from ..ingest.loaders import login_only_hint
        hint = next((h for u in urls if (h := login_only_hint(u))), None)
        out = (f"⚠️ 링크 본문을 못 가져왔어 ({_html.escape(src_label)})\n" + (
               f"{hint}." if hint else
               "JS 렌더링/로그인 전용/차단 페이지일 수 있어. 잠시 후 다시 "
               "시도하거나, 원문 본문을 복사해서 텍스트로 붙여넣어줘. "
               "(미리보기 요약으로 가짜 노트를 만들지 않으려고 일부러 중단함)"))
    elif voice or audio or video:
        out = (f"⚠️ 노트를 못 만들었어 ({_html.escape(src_label)})\n"
               "음성 전사(STT)/영상 분석이 비었어 — 무음/음악 위주거나 "
               "전사 실패일 수 있어. 다시 보내보거나 짧게 잘라서 시도해봐.")
    else:
        out = (f"⚠️ 노트를 못 만들었어 ({_html.escape(src_label)})\n"
               "본문이 너무 짧거나 추출 실패 — 스캔 PDF/이미지거나 차단 호스트일 수 "
               "있어. 텍스트가 살아있는 자료/URL로 다시 시도해봐.")
    log.info("study post done: %s → %d note(s)%s",
             src_label, len(note_ids), f" err={err}" if err else "")
    try:
        if progress is not None:
            await ctx.bot.edit_message_text(
                out, chat_id=owner, message_id=progress.message_id,
                parse_mode="HTML", disable_web_page_preview=True)
        else:
            await ctx.bot.send_message(owner, out, parse_mode="HTML",
                                       disable_web_page_preview=True)
    except Exception:
        log.warning("study post outcome notify failed")


# --------------------------------------------------------- commands ---

async def cmd_notes(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_owner(update):
        return
    st = store.stats()
    lines = ["📒 <b>학습 노트</b>", f"• 총 노트: {st['notes']}개"]
    link = _dash_link()
    if link:
        lines.append(f"🔗 대시보드: {link}")
    lines.append("ℹ️ 상세 사용법: /notes_guide")
    await update.message.reply_text("\n".join(lines), parse_mode="HTML",
                                    disable_web_page_preview=True)


async def cmd_notes_guide(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_owner(update):
        return
    await update.message.reply_text(_NOTES_GUIDE_TEXT, parse_mode="HTML",
                                    disable_web_page_preview=True)


def register(app: Application) -> None:
    """Wire the study-notes commands into the bot."""
    app.add_handler(CommandHandler("notes", cmd_notes))
    app.add_handler(CommandHandler("notes_guide", cmd_notes_guide))
    app.add_handler(CallbackQueryHandler(on_notemode_callback,
                                         pattern=r"^notemode:"))
    # 재시작 시 남은 방식 큐 이어서 처리 (부팅 안정화 뒤 15초).
    # misfire_grace_time=None: `when` counts from registration, and the
    # scheduler starts only after the slow boot — APScheduler's 1s default
    # dropped this job ("was missed by 0:01:33", 2026-12-07), so a queue
    # left over from a restart never resumed. Same as bot._RUN_LATE.
    app.job_queue.run_once(_resume_queue_job, when=15,
                           name="notes_mode_queue_resume",
                           job_kwargs={"misfire_grace_time": None})
    log.info("study-notes telegram handlers registered")
