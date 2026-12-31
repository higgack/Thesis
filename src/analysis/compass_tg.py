"""🧭 /compass — opens 연구나침반 (owner only, ₩0 here).

The run itself happens in the web app, because the owner has to read and
approve the search plan there (dashboard page: dashboard/compass_render.py).
"""
from __future__ import annotations

import html
from urllib.parse import quote

from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes

from .. import config
from .telegram import _dash_base

_MAX_Q = 300  # a longer question makes a link Telegram may refuse


def _text(q: str) -> str:
    base = _dash_base()
    url = f"{base}/compass/" if base else f"{config.COMPASS_URL}/"
    q = " ".join(q.split())
    head = "🧭 <b>연구나침반</b>\n논문과 특허를 찾아 근거 문장을 붙이고 다섯 번 점검한다.\n\n"
    if not q:
        return (f"{head}{html.escape(url)}\n\n질문을 바로 넣으려면: "
                "<code>/compass 하이브리드 본딩 불량의 원인은 무엇인가</code>")
    if len(q) > _MAX_Q:
        return f"{head}질문이 {_MAX_Q}자를 넘어 링크에 담지 못했어. 화면에 직접 붙여 넣어 줘.\n{html.escape(url)}"
    link = html.escape(url + "#ask=" + quote(q, safe=""), quote=True)
    return (f"{head}질문: {html.escape(q)}\n<a href=\"{link}\">질문을 채운 화면 열기</a>\n"
            "계획을 보고 승인하면 검색을 시작한다.")


async def cmd_compass(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    u = update.effective_user
    if not (u and u.id == config.TELEGRAM_OWNER_ID):
        return
    await update.message.reply_text(_text(" ".join(ctx.args or [])),
                                    parse_mode="HTML",
                                    disable_web_page_preview=True)


def register(app: Application) -> None:
    app.add_handler(CommandHandler("compass", cmd_compass))
