"""Owner-only /finance, also run by the existing dashboard command bridge."""
from __future__ import annotations

import asyncio
import html
import json
import logging

from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes

from .. import config
from . import finance
from .telegram import _dash_base

log = logging.getLogger(__name__)

GUIDE = finance.GUIDE


async def cmd_finance(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not (user and user.id == config.TELEGRAM_OWNER_ID):
        return
    raw = update.message.text or ""
    parts = raw.split(None, 2)
    if len(parts) < 3:
        base = _dash_base()
        text = GUIDE + (f"\n{base}/finance/" if base else "")
        await update.message.reply_text(text, disable_web_page_preview=True)
        return
    try:
        if len(raw) > 4000:
            raise ValueError("명령은 4000자 이하. 자료를 줄여 실행해 주세요")
        data = json.loads(parts[2])
        result = await asyncio.to_thread(finance.run, parts[1], data)
        text = finance.report(result)
    except (ValueError, TypeError, KeyError) as exc:
        log.warning("/finance invalid input: %s", type(exc).__name__)
        await update.message.reply_text(
            "금융검증 입력 오류: " + html.escape(str(exc)), parse_mode="HTML")
        return
    except Exception:
        log.exception("/finance failed")
        await update.message.reply_text("금융검증 계산 실패: 운영 로그를 확인해 주세요")
        return
    # Escape each chunk independently so Telegram never splits an HTML tag.
    for start in range(0, len(text), 600):
        await update.message.reply_text(
            "<pre>" + html.escape(text[start:start + 600]) + "</pre>",
            parse_mode="HTML", disable_web_page_preview=True)


def register(app: Application) -> None:
    app.add_handler(CommandHandler("finance", cmd_finance))
