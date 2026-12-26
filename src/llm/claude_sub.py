"""Write a text on the owner's Claude subscription, else on Gemini.

Owner request 2026-12-24: notes and wiki rewrites use the Pro plan's
unused quota instead of paid Gemini. `complete_ex` runs Claude Code
(`claude -p`) once, signed in with the plan's token, and falls back to
`gemini.complete_ex` whenever that gives no usable text: CLI or token
missing, login refused, quota spent, timeout, cut-off or badly shaped
output. So nothing here can make a note or page fail that Gemini would
have written. `try_claude` is the same without the fallback, for a caller that
already holds a Gemini text (the Q&A agent).

Needs CLAUDE_CODE_OAUTH_TOKEN in `.env` (from `claude setup-token`; the
same token the stock bot uses) and the host's Claude Code install mounted
at /opt/claude (docker-compose.yml). Off switch: CLAUDE_SUB_ENABLED=0.

The child gets an environment built from scratch: an ANTHROPIC_API_KEY
would be used — and billed — before the plan, and the bot's other secrets
are none of its business. Tools, settings, MCP and CLAUDE.md are all off:
the source text is other people's writing and must not be able to act.
Never add `--bare`: it ignores the subscription login.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import shutil
import signal
import tempfile
import time
from pathlib import Path
from typing import Callable

from ..store import cost
from . import gemini

log = logging.getLogger(__name__)

MODEL = os.getenv("CLAUDE_SUB_MODEL", "claude-sonnet-5-6")
# Q&A answers only (owner 2026-12-24): few calls, and quality shows there.
ANSWER_MODEL = os.getenv("CLAUDE_SUB_ANSWER_MODEL", "claude-opus-5-6")
EFFORT = os.getenv("CLAUDE_SUB_EFFORT", "medium")
TIMEOUT_SEC = float(os.getenv("CLAUDE_SUB_TIMEOUT_SEC", "420"))
_WAIT_SEC = 300          # longest wait for a free slot, then Gemini
_LIMIT_PAUSE_SEC = 1800  # quota spent: ask again in 30 min
_LOGIN_PAUSE_SEC = 6 * 3600
_MIN_OUTPUT_TOKENS = 32768  # thinking counts against the output cap too

_SLOTS = asyncio.Semaphore(2)  # ~125MB and little CPU per process
# A person is waiting on an answer: don't queue it behind a note or wiki page.
_ANSWER_SLOT = asyncio.Semaphore(1)
# Translations also have a person waiting, but come several at a time.
_LIVE_SLOTS = asyncio.Semaphore(2)
# Per model: Opus can run out while Sonnet still has quota.
_paused_until: dict[str, float] = {}
_login_failed_for = ""   # fingerprint of a refused token, for the alert

_LOGIN_RE = re.compile(r"/login|logged? ?in|authenticat|oauth", re.I)
_LIMIT_RE = re.compile(
    r"(usage|session|weekly|rate|spend\w*|\d-hour)[ -]limit|limit reached"
    r"|hit your|extra usage|credit", re.I)


class _Unusable(Exception):
    """Claude gave nothing we can use; the message says why. `retry` = the
    API refused this model, so another one may still answer."""

    def __init__(self, why: str, retry: bool = False):
        super().__init__(why)
        self.retry = retry


def _token() -> str:
    return (os.getenv("CLAUDE_CODE_OAUTH_TOKEN") or "").strip()


def _binary() -> str | None:
    """Newest version in the mounted install (the host updates it), else
    whatever is on PATH."""
    root = Path(os.getenv("CLAUDE_SUB_DIR", "/opt/claude")) / "versions"
    try:
        found = [p for p in root.iterdir()
                 if p.is_file() and os.access(p, os.X_OK)]
        if found:
            return str(max(found, key=lambda p: p.stat().st_mtime))
    except OSError:
        pass
    return shutil.which("claude")


def login_problem() -> str:
    """Id of a token that was refused (stable per token), or ''."""
    return _login_failed_for


def available(answer: bool = False) -> bool:
    """Would a call be tried now (configured, not paused)? No promise that
    it succeeds."""
    return bool(_token() and os.getenv("CLAUDE_SUB_ENABLED", "1") != "0"
                and any(map(_ready, _models(answer))) and _binary())


def busy() -> bool:
    """Both background slots taken (a note or wiki page is being written)."""
    return _SLOTS.locked()


def _models(answer: bool) -> list[str]:
    return list(dict.fromkeys([ANSWER_MODEL, MODEL] if answer else [MODEL]))


def _pause(model: str, sec: float) -> None:
    _paused_until[model] = time.monotonic() + sec


def _ready(model: str) -> bool:
    return time.monotonic() >= _paused_until.get(model, 0.0)


async def _run(system: str, user: str, max_tokens: int, purpose: str,
               limit: float | None = None, model: str = MODEL,
               effort: str = EFFORT) -> str:
    global _login_failed_for
    limit = TIMEOUT_SEC if limit is None else limit
    exe, token = _binary(), _token()
    if not exe:
        raise _Unusable("Claude Code install not found")
    with tempfile.TemporaryDirectory(prefix="claude_sub_") as td:
        home, cwd = Path(td) / "home", Path(td) / "cwd"
        home.mkdir()
        cwd.mkdir()
        sysfile = Path(td) / "system.txt"
        sysfile.write_text(system, encoding="utf-8")
        env = {"HOME": str(home), "PATH": "/usr/local/bin:/usr/bin:/bin",
               "LANG": "C.UTF-8", "CLAUDE_CODE_OAUTH_TOKEN": token,
               "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
               "DISABLE_AUTOUPDATER": "1",
               "CLAUDE_CODE_MAX_OUTPUT_TOKENS":
                   str(max(max_tokens, _MIN_OUTPUT_TOKENS))}
        if os.getenv("CLAUDE_SUB_TEST_BASE_URL"):  # stub server, tests only
            env["ANTHROPIC_BASE_URL"] = os.environ["CLAUDE_SUB_TEST_BASE_URL"]
        proc = await asyncio.create_subprocess_exec(
            exe, "-p", "--output-format", "json", "--model", model,
            "--effort", effort, "--system-prompt-file", str(sysfile),
            "--tools", "", "--strict-mcp-config", "--setting-sources", "",
            "--disable-slash-commands", "--no-session-persistence",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, env=env, cwd=str(cwd),
            start_new_session=True)
        try:
            out, err = await asyncio.wait_for(
                proc.communicate(user.encode("utf-8")), limit)
        except asyncio.TimeoutError:
            raise _Unusable(f"no answer in {limit:.0f}s") from None
        finally:
            # Also reached when the caller is cancelled: never leave the
            # child running and spending quota.
            if proc.returncode is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                await proc.wait()
    try:
        d = json.loads(out)
        text = str(d.get("result") or "").strip()
    except (ValueError, AttributeError):
        raise _Unusable(
            f"unreadable reply (exit {proc.returncode}): "
            + (err or out).decode("utf-8", "replace").strip()[:160]) from None
    if d.get("is_error") or proc.returncode:
        status = d.get("api_error_status")
        login = False
        if status == 429 or _LIMIT_RE.search(text):
            _pause(model, _LIMIT_PAUSE_SEC)
        elif status in (401, 403) or _LOGIN_RE.search(text):
            login = True
            for m in {MODEL, ANSWER_MODEL}:
                _pause(m, _LOGIN_PAUSE_SEC)
            _login_failed_for = hashlib.sha256(token.encode()).hexdigest()[:8]
        raise _Unusable(f"{text[:160] or 'error'} (HTTP {status or '-'})",
                        retry=not login)
    _login_failed_for = ""
    u = d.get("usage") or {}
    # Priced at ₩0 (it is the plan's quota); recorded for the call counts.
    await asyncio.to_thread(
        cost.record, model,
        sum(int(u.get(k) or 0) for k in (
            "input_tokens", "cache_creation_input_tokens",
            "cache_read_input_tokens")),
        int(u.get("output_tokens") or 0), purpose)
    if d.get("stop_reason") not in ("end_turn", "stop_sequence"):
        raise _Unusable(f"stopped early ({d.get('stop_reason')})")
    return text


async def try_claude(
    system: str, user: str, max_tokens: int = 1024, purpose: str = "unknown",
    ok: Callable[[str], bool] | None = None, *, answer: bool = False,
    live: bool = False, wait: float = _WAIT_SEC, limit: float | None = None,
    effort: str = EFFORT,
) -> tuple[str, str] | None:
    """(text, model that wrote it), or None when Claude gave nothing usable
    (logged). `answer` = a live question: its own slot, and ANSWER_MODEL
    first, then MODEL when that one is refused (quota, unavailable). `live` =
    a translation someone waits for: its own slots, MODEL. `wait` and
    `limit` cap the seconds spent queueing and writing."""
    models = _models(answer)
    if (not _token() or os.getenv("CLAUDE_SUB_ENABLED", "1") == "0"
            or not any(map(_ready, models))):
        return None
    slots = _ANSWER_SLOT if answer else _LIVE_SLOTS if live else _SLOTS
    limit = TIMEOUT_SEC if limit is None else limit
    try:
        try:
            await asyncio.wait_for(slots.acquire(), wait)
        except asyncio.TimeoutError:
            raise _Unusable("no free slot") from None
        try:
            t0 = time.monotonic()
            last = _Unusable("paused while waiting")
            for model in models:
                if not _ready(model):
                    continue
                try:
                    text = await _run(system, user, max_tokens, purpose,
                                      limit - (time.monotonic() - t0), model,
                                      effort)
                    break
                except _Unusable as e:
                    last = _Unusable(f"{model}: {e}")
                    if not e.retry:
                        raise last from None
                    log.warning("claude_sub: %s %s", purpose, last)
            else:
                raise last
        finally:
            slots.release()
        if not text or (ok and not ok(text)):
            raise _Unusable(f"{model}: wrong format ({len(text)} chars)")
        log.info("claude_sub: %s done by %s in %.0fs (%d chars)", purpose,
                 model, time.monotonic() - t0, len(text))
        return text, model
    except _Unusable as e:
        log.warning("claude_sub: %s → Gemini: %s", purpose, e)
    except Exception:
        log.exception("claude_sub: %s → Gemini", purpose)
    return None


async def complete_ex(
    model: str, system: str, user: str, max_tokens: int = 1024,
    temperature: float = 0.2, purpose: str = "unknown", timeout: float = 60,
    ok: Callable[[str], bool] | None = None, **claude,
) -> tuple[str, bool]:
    """Same contract as gemini.complete_ex. `model`, `temperature` and
    `timeout` describe the Gemini fallback; `ok` rejects a Claude reply
    that lacks the format the caller needs; `claude` goes to try_claude."""
    got = await try_claude(system, user, max_tokens, purpose, ok, **claude)
    if got:
        return got[0], False
    return await gemini.complete_ex(
        model, system, user, max_tokens=max_tokens, temperature=temperature,
        purpose=purpose, timeout=timeout)
