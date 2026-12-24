"""Per-call Gemini cost tracker.

Every Gemini call (text gen, embedding, web grounding) feeds its
usage_metadata through `record()`, which writes a row to SQLite and
returns the rough KRW cost. Aggregation helpers (today/period) power
the /usage display so the user can see real spend without hitting the
Google Cloud Billing API.

The KRW conversion is hard-coded to a sane default; pricing per model
mirrors Gemini 2.5 public list rates as of late 2025."""
from __future__ import annotations

import contextvars
import logging
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, time, timedelta, timezone
from pathlib import Path

from .. import config

log = logging.getLogger(__name__)

# Rate the Google bill actually applied: Nov 2026 Flash output SKU,
# ₩67,283 for 20,035,834 tokens at $2.50/1M → ₩1,343/$. Was 1400, which
# over-stated every row ~4% (2026-12-05).
USD_TO_KRW = 1343

# Gemini 2.5 on Vertex bills cached input tokens at 0.10× the normal
# input rate (Flash $0.03 vs $0.30, Flash-Lite $0.01 vs $0.10, Pro $0.125
# vs $1.25 — Vertex pricing page, read 2026-12-05; this was 0.25), for
# both implicit (automatic, default-on) and explicit caching. usage_metadata.prompt_token_count INCLUDES the
# cached tokens, so we split them out and price the cached portion
# cheaper. Without this, /usage over-reports spend on every query —
# the agent loop re-sends a stable system + tool-schema prefix that
# Gemini caches automatically across the loop's steps and same-day
# queries.
CACHED_INPUT_RATE = 0.10

# All UI-facing aggregates are bucketed by Korean local time so the
# user's "today" matches their wall clock. Storage stays in UTC ISO
# strings (ts column) for portability — only the boundaries differ.
KST = timezone(timedelta(hours=9))

# Gemini 2.5 list price ($/1M tokens). Audio INPUT is billed higher than
# text/image/video on flash and flash-lite ("audio_in"); record_resp reads
# the AUDIO slice from usage_metadata.prompt_tokens_details and prices it
# there (2026-12-23 — it used to be priced as text, ~3.3× low for voice
# notes / audio files). in_tokens itself stays the true token count.
_PRICES_USD = {
    "gemini-2.5-pro":          {"in": 1.25,  "out": 10.00},
    "gemini-2.5-flash":        {"in": 0.30,  "out":  2.50, "audio_in": 1.00},
    "gemini-2.5-flash-lite":   {"in": 0.10,  "out":  0.40, "audio_in": 0.30},
    "gemini-embedding-001":    {"in": 0.15,  "out":  0.00},
    # Claude runs on the owner's subscription (llm/claude_sub.py): no bill.
    "claude-sonnet-5-6":       {"in": 0.0,   "out":  0.00},
    "claude-opus-5-6":         {"in": 0.0,   "out":  0.00},
    "claude-haiku-5-5":        {"in": 0.0,   "out":  0.00},
}

_DB_PATH = config.DATA_DIR / "cost.db"

_inited = False


def _init_once(c: sqlite3.Connection) -> None:
    # Run the DDL/migration probes once per process, not on every
    # connection open — record() fires on EVERY Gemini call, so
    # re-running CREATE TABLE/INDEX + PRAGMA table_info on each one
    # grabs a brief write lock per call and contends with concurrent
    # writers (same class of issue kg.py's init() was fixed for).
    global _inited
    if _inited:
        return
    c.execute("""
        CREATE TABLE IF NOT EXISTS calls (
            ts TEXT NOT NULL,
            model TEXT NOT NULL,
            in_tokens INTEGER NOT NULL,
            out_tokens INTEGER NOT NULL,
            cost_krw REAL NOT NULL,
            purpose TEXT NOT NULL DEFAULT 'unknown',
            cached_tokens INTEGER NOT NULL DEFAULT 0
        )
    """)
    c.execute("CREATE INDEX IF NOT EXISTS idx_calls_ts ON calls(ts)")
    # Migrate older DBs that pre-date later columns.
    cols = {row[1] for row in c.execute("PRAGMA table_info(calls)")}
    if "purpose" not in cols:
        c.execute("ALTER TABLE calls ADD COLUMN purpose TEXT NOT NULL DEFAULT 'unknown'")
    if "cached_tokens" not in cols:
        c.execute("ALTER TABLE calls ADD COLUMN cached_tokens INTEGER NOT NULL DEFAULT 0")
    if "priced" not in cols:
        # 0 = the call happened but carried no usage_metadata, so its
        # token counts and cost are unknown rather than zero. Until
        # 2026-09-11 record_resp() returned early on that and wrote NO
        # row at all, which made the call itself invisible: diagnosing
        # an empty dashboard answer on 2026-09-08 I read "only one
        # purpose=query call" off this table and concluded there had
        # been no tool round trip, when in fact the final answer call
        # had come back without usage and was never recorded. The price
        # being unknowable is not a reason to lose the fact that it ran.
        # (Idea borrowed from oh-my-hermes, which shows unpriceable runs
        # as `unknown` instead of dropping them.)
        c.execute("ALTER TABLE calls ADD COLUMN priced INTEGER NOT NULL "
                  "DEFAULT 1")
    if "detail" not in cols:
        c.execute("ALTER TABLE calls ADD COLUMN detail TEXT NOT NULL "
                  "DEFAULT ''")
    _inited = True


@contextmanager
def _conn():
    # A plain sqlite3.Connection's own context manager only commits/
    # rolls back a transaction — it never closes the connection. Every
    # "with _conn() as c:" call site here was leaking an open connection
    # + WAL file handle on EVERY record() call (i.e. every single Gemini
    # API call), relying on GC to eventually reclaim it. Wrapped as a
    # real contextmanager (same pattern as kg.py's _conn) so the
    # connection is always closed on exit.
    c = sqlite3.connect(str(_DB_PATH), timeout=30)
    c.execute("PRAGMA journal_mode=WAL")
    _init_once(c)
    try:
        yield c
        c.commit()
    finally:
        c.close()


# 질문 1건(에이전트 실행 1회)에 든 비용을 모으는 자리 (2026-10-02, 대시보드
# 질문별 비용 표시). track_run() 블록 안에서 일어난 record() 는 — 같은
# 태스크든, 거기서 갈라진 태스크·to_thread 작업이든(컨텍스트가 복사되며 같은
# 리스트를 가리킨다) — 전부 여기에 더해진다. 동시에 도는 다른 질문·인제스트는
# 자기 컨텍스트에 이 값이 없으므로 섞이지 않는다. 아래 last_call() 은 "가장
# 최근 행"이라 동시 실행에서 남의 비용을 집을 수 있어 질문 단위 합산에 못 쓴다.
_RUN_COST: "contextvars.ContextVar[list[float] | None]" = contextvars.ContextVar(
    "cost_run_acc", default=None)
# 임베딩 등 to_thread 워커가 같은 리스트에 동시에 더할 수 있다.
_RUN_LOCK = threading.Lock()


@contextmanager
def track_run(start: float = 0.0):
    """이 블록 안의 모든 Gemini 호출 비용(₩)을 acc[0] 에 모은다. `start` 는
    Pro 확인 버튼으로 끊겼다 이어지는 실행이 앞부분 비용을 들고 오는 자리."""
    acc = [float(start or 0.0)]
    tok = _RUN_COST.set(acc)
    try:
        yield acc
    finally:
        _RUN_COST.reset(tok)


def run_cost_so_far() -> float | None:
    """현재 track_run() 블록의 누적 비용. 블록 밖이면 None."""
    acc = _RUN_COST.get()
    return acc[0] if acc is not None else None


# 같은 purpose 안의 세부 단계 (2026-12-05). 'ingest' 한 태그에 OCR·요약·
# 메타데이터·영상 전사가 모두 섞여서, Flash-Lite 인제스트 ₩2.3만/월이 어느
# 단계에서 나오는지 나눌 수 없었다. purpose 를 쪼개면 그 태그로 합산하는
# /cost·대시보드·예산이 전부 바뀌므로, 대신 별도 열(detail)에 적는다.
# to_thread 워커로도 컨텍스트가 복사되므로 호출 지점을 stage() 로 감싸면 된다.
_DETAIL: "contextvars.ContextVar[str]" = contextvars.ContextVar(
    "cost_detail", default="")


@contextmanager
def stage(name: str):
    """이 블록 안의 record() 행에 detail=name 을 남긴다."""
    tok = _DETAIL.set(name or "")
    try:
        yield
    finally:
        _DETAIL.reset(tok)


# 가격표에 없는 모델을 이미 경고한 적이 있는지 (모델당 1회만 운다).
# record() 는 Gemini 호출마다 돌기 때문에 무조건 경고하면 로그가 넘친다.
_UNPRICED_WARNED: set[str] = set()


def _price_krw(model: str, in_tokens: int, out_tokens: int,
               cached_tokens: int = 0, audio_tokens: int = 0) -> float:
    p = _PRICES_USD.get(model) or _PRICES_USD.get(_normalize(model))
    if not p:
        # 0.0 을 돌려주는 것 자체는 그대로 둔다 — 비용 추적이 사용자
        # 요청을 깨서는 안 된다(record 의 계약). 다만 **조용히** 0 이면
        # 안 된다: 모델 ID 만 바꾸는 마이그레이션에서 모든 호출이 ₩0 으로
        # 기록되고, 그 위에 얹힌 위키/KG 일일 예산(각 ₩2,000)과 /usage 가
        # 통째로 무력화되는데 에러가 아니라 아무도 모른다. Gemini 2.5 가
        # 2026-10-20 지원 중단 예고를 받았으므로(us-central1 종료
        # 2027-03-31) 이 경로는 가정이 아니라 예정된 일이다.
        # 모델을 바꿀 때는 _PRICES_USD 에 새 단가를 **같은 커밋에** 넣을 것.
        key = _normalize(model)
        if key not in _UNPRICED_WARNED:
            _UNPRICED_WARNED.add(key)
            log.warning(
                "cost: 가격표에 없는 모델 '%s' — 이 모델의 호출은 ₩0 으로 "
                "기록되어 예산 경보가 울리지 않는다. _PRICES_USD 에 단가를 "
                "추가할 것 (src/store/cost.py).", key)
        return 0.0
    # prompt_token_count already includes cached_tokens — split them so
    # the cached slice is billed at the discounted rate.
    cached = max(0, min(cached_tokens, in_tokens))
    fresh_in = in_tokens - cached
    usd = (fresh_in * p["in"]
           + cached * p["in"] * CACHED_INPUT_RATE
           + out_tokens * p["out"]) / 1_000_000
    if audio_tokens and p.get("audio_in"):
        audio = max(0, min(audio_tokens, fresh_in))
        usd += audio * (p["audio_in"] - p["in"]) / 1_000_000
    return usd * USD_TO_KRW


def _normalize(model: str) -> str:
    """Map versioned ids ('models/gemini-2.5-flash') to base ids."""
    if model.startswith("models/"):
        model = model[len("models/"):]
    return model


def record(model: str, in_tokens: int = 0, out_tokens: int = 0,
           purpose: str = "unknown", cached_tokens: int = 0,
           priced: bool = True, audio_tokens: int = 0,
           estimated: bool = False) -> float:
    """Persist one call. `purpose` is a free-form tag used for
    breakdowns ('ingest' vs 'query', etc.). `cached_tokens` is the
    cache-hit slice of `in_tokens` (billed at CACHED_INPUT_RATE).
    `estimated` marks a guessed cost (stored as priced=2, detail suffixed
    "timeout_est"). Returns the KRW cost it added so callers can log /
    surface it inline. Swallow all errors — billing tracking must never break a
    user request."""
    try:
        cost = _price_krw(_normalize(model), in_tokens, out_tokens,
                          cached_tokens, audio_tokens)
        detail = _DETAIL.get()
        if estimated:
            detail = f"{detail}:timeout_est" if detail else "timeout_est"
        # DB 기록보다 먼저 더한다 — 기록이 실패해도 돈은 이미 나갔다.
        acc = _RUN_COST.get()
        if acc is not None:
            with _RUN_LOCK:
                acc[0] += cost
        with _conn() as c:
            c.execute(
                "INSERT INTO calls(ts, model, in_tokens, out_tokens, cost_krw,"
                " purpose, cached_tokens, priced, detail) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (datetime.utcnow().isoformat(timespec="seconds"),
                 _normalize(model), int(in_tokens), int(out_tokens), cost,
                 purpose or "unknown", int(cached_tokens),
                 2 if estimated else (1 if priced else 0), detail),
            )
        return cost
    except Exception:
        log.exception("cost record failed")
        return 0.0


def _guess_tokens(text: str) -> int:
    """Rough token count without a tokenizer: ASCII ≈ 4 chars/token,
    everything else (Korean) ≈ 0.7 token/char. Plain chars/4 came out at
    half the billed count for our Korean text (see embed.py)."""
    ascii_n = sum(1 for ch in text if ch < "\x80")
    return int(ascii_n / 4 + (len(text) - ascii_n) * 0.7)


def record_timeout(model: str, prompt: str, max_tokens: int,
                   purpose: str = "unknown") -> float:
    """Book a request we gave up on. No usage_metadata ever arrives, so
    this is an UPPER-BOUND estimate: guessed input tokens plus the full
    output cap. Whether Google bills an abandoned request is not visible
    from here; over-counting is the safe side for the daily budgets.
    Marked priced=2 so it can always be told apart from real figures."""
    try:
        return record(model, _guess_tokens(prompt or ""), int(max_tokens or 0),
                      purpose, estimated=True)
    except Exception:
        log.exception("cost timeout estimate failed")
        return 0.0


def estimated_krw(days: int = 1) -> dict:
    """{"krw", "calls"} of timeout estimates over the last `days` KST days
    (today included). Already INSIDE the normal totals — shown separately
    so a guess is never read as a measured cost."""
    try:
        first = datetime.now(KST).date() - timedelta(days=days - 1)
        start = _kst_day_start_utc(first).isoformat(timespec="seconds")
        with _conn() as c:
            row = c.execute(
                "SELECT COALESCE(SUM(cost_krw),0), COUNT(*) FROM calls "
                "WHERE ts >= ? AND priced = 2", (start,)).fetchone()
        return {"krw": float(row[0] or 0.0), "calls": int(row[1] or 0)}
    except Exception:
        return {"krw": 0.0, "calls": 0}


def last_call(purpose: str) -> dict | None:
    """Most recent recorded call for a `purpose` tag — lets a caller
    surface the exact KRW cost of the call it just made (real token
    counts, not an estimate). Low-concurrency callers only.

    Priced rows only (priced=1; timeout estimates are 2). An unpriced row (no usage_metadata) carries zeros,
    and the one caller — notes/synth.py — treats any returned dict as
    the real figure and skips its own token estimate, so letting one
    through would stamp a note's cost as ₩0 instead of estimating it."""
    try:
        with _conn() as c:
            row = c.execute(
                "SELECT cost_krw, in_tokens, out_tokens FROM calls "
                "WHERE purpose=? AND COALESCE(priced, 1)=1 "
                "ORDER BY rowid DESC LIMIT 1",
                (purpose,)).fetchone()
        if not row:
            return None
        return {"cost_krw": float(row[0] or 0.0),
                "in_tokens": int(row[1] or 0),
                "out_tokens": int(row[2] or 0)}
    except Exception:
        return None


def record_resp(model: str, resp, purpose: str = "unknown") -> float:
    """Convenience wrapper — pull token counts off a Gemini response."""
    um = getattr(resp, "usage_metadata", None)
    if not um:
        # Record the call with priced=0 rather than returning silently.
        # The cost is unknown, but that it RAN is a fact, and dropping
        # the row hid a real Gemini call during the 2026-09-08 empty-
        # answer diagnosis — see the `priced` note in _init_once.
        log.warning("cost: %s call for '%s' had no usage_metadata — "
                    "recorded as unpriced", _normalize(model), purpose)
        record(model, 0, 0, purpose, 0, priced=False)
        return 0.0
    in_tok = getattr(um, "prompt_token_count", 0) or 0
    out_tok = getattr(um, "candidates_token_count", 0) or 0
    cached = getattr(um, "cached_content_token_count", 0) or 0
    # Gemini 2.5 thinking models bill reasoning tokens at the OUTPUT
    # rate, but report them in `thoughts_token_count` — a field NOT
    # included in candidates_token_count. Without folding it in, /usage
    # and the dashboard under-report every flash/pro answer + /deep call
    # (often by 30-60% of the visible output on reasoning-heavy turns).
    thoughts = getattr(um, "thoughts_token_count", 0) or 0
    out_tok += thoughts
    audio = 0
    try:
        for d in (getattr(um, "prompt_tokens_details", None) or []):
            if "AUDIO" in str(getattr(d, "modality", "")).upper():
                audio += int(getattr(d, "token_count", 0) or 0)
    except Exception:
        audio = 0
    return record(model, in_tok, out_tok, purpose, cached_tokens=cached,
                  audio_tokens=audio)


# Running sums per window start (today / this month), topped up from rows
# past the last rowid seen — exact for the same reason as _AT below
# (`calls` is append-only). The dashboard asked for today AND month-to-
# date on every 15s tick, two GROUP BYs over the whole month (~hundreds
# of thousands of rows) each time. Bounded: a new day/month start just
# adds a key, the oldest is dropped.
_SINCE_LOCK = threading.Lock()
_SINCE: dict = {}
_SINCE_MAX_KEYS = 6


def _since(start_iso: str) -> dict:
    with _SINCE_LOCK:
        with _conn() as c:
            hi = c.execute("SELECT MAX(rowid) FROM calls").fetchone()[0] or 0
            st = _SINCE.get(start_iso)
            if st is None or hi < st["rowid"]:
                st = {"rowid": 0, "model": {}, "purpose": {}}
                _SINCE[start_iso] = st
                while len(_SINCE) > _SINCE_MAX_KEYS:
                    _SINCE.pop(next(iter(_SINCE)))
            lo = st["rowid"]
            if hi > lo:
                for model, i, o, k, n, ca in c.execute(
                        "SELECT model, SUM(in_tokens), SUM(out_tokens), "
                        "SUM(cost_krw), COUNT(*), SUM(cached_tokens) "
                        "FROM calls WHERE rowid > ? AND rowid <= ? "
                        "AND ts >= ? GROUP BY model", (lo, hi, start_iso)):
                    m = st["model"].setdefault(
                        model, {"in": 0, "out": 0, "cost": 0.0, "calls": 0,
                                "cached": 0})
                    m["in"] += int(i or 0)
                    m["out"] += int(o or 0)
                    m["cost"] += float(k or 0.0)
                    m["calls"] += int(n or 0)
                    m["cached"] += int(ca or 0)
                for purpose, k, n in c.execute(
                        "SELECT purpose, SUM(cost_krw), COUNT(*) FROM calls "
                        "WHERE rowid > ? AND rowid <= ? AND ts >= ? "
                        "GROUP BY purpose", (lo, hi, start_iso)):
                    pp = st["purpose"].setdefault(
                        purpose or "unknown", {"cost": 0.0, "calls": 0})
                    pp["cost"] += float(k or 0.0)
                    pp["calls"] += int(n or 0)
                st["rowid"] = hi
        by_model = {k: dict(v) for k, v in st["model"].items()}
        by_purpose = {k: dict(v) for k, v in st["purpose"].items()}
    total = sum(v["cost"] for v in by_model.values())
    calls = sum(v["calls"] for v in by_model.values())
    total_in = sum(v["in"] for v in by_model.values())
    total_cached = sum(v["cached"] for v in by_model.values())
    return {"by_model": by_model, "by_purpose": by_purpose,
            "total_krw": total, "calls": calls,
            "total_in": total_in, "total_cached": total_cached}


def _kst_day_start_utc(d) -> datetime:
    """KST midnight on date `d` expressed in UTC, naive (matches the
    ts column which is UTC ISO without offset)."""
    kst_midnight = datetime.combine(d, time.min, tzinfo=KST)
    return kst_midnight.astimezone(timezone.utc).replace(tzinfo=None)


def today_krw() -> dict:
    """KST today (00:00 KST → now)."""
    today = datetime.now(KST).date()
    start = _kst_day_start_utc(today)
    return _since(start.isoformat(timespec="seconds"))


def unpriced_today() -> int:
    """How many of today's calls came back with no usage_metadata, so
    their cost is unknown rather than zero. Surfaced in /usage — a
    silent 0 would read as "that call was free" (2026-09-11)."""
    try:
        start = _kst_day_start_utc(datetime.now(KST).date())
        with _conn() as c:
            row = c.execute(
                "SELECT COUNT(*) FROM calls WHERE ts >= ? "
                "AND COALESCE(priced, 1)=0",
                (start.isoformat(timespec="seconds"),)).fetchone()
        return int(row[0] or 0)
    except Exception:
        return 0


def period_krw(days: int) -> dict:
    """Last `days` complete KST days plus today, e.g. days=7 → last
    7 KST days inclusive of today."""
    today = datetime.now(KST).date()
    start = _kst_day_start_utc(today - timedelta(days=days - 1))
    return _since(start.isoformat(timespec="seconds"))


def total_krw() -> dict:
    """All-time spend across the whole calls table (누적). Also returns
    the first-call date (KST) so the dashboard can show the span."""
    a = _all_time_refresh()   # running sums, see _AT
    row = (a["sum"], a["n"], a["min_ts"])
    first_day = ""
    if row[2]:
        try:
            dt = datetime.fromisoformat(str(row[2]).replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            first_day = dt.astimezone(KST).strftime("%Y.%m.%d")
        except Exception:
            first_day = str(row[2])[:10]
    return {"total_krw": float(row[0] or 0.0), "calls": int(row[1] or 0),
            "first_day": first_day}


def month_to_date_krw() -> dict:
    """Current calendar month in KST: 1st 00:00 KST → now."""
    today = datetime.now(KST).date()
    first = today.replace(day=1)
    start = _kst_day_start_utc(first)
    out = _since(start.isoformat(timespec="seconds"))
    out["year"] = today.year
    out["month"] = today.month
    out["day"] = today.day
    return out


def _since_purpose(start_iso: str, purpose: str) -> dict:
    with _conn() as c:
        row = c.execute(
            "SELECT COALESCE(SUM(cost_krw),0), COUNT(*) FROM calls "
            "WHERE ts >= ? AND purpose = ?", (start_iso, purpose)).fetchone()
    return {"krw": float(row[0] or 0.0), "calls": int(row[1] or 0)}


def purpose_today_month(purpose: str) -> dict:
    """Spend for ONE purpose tag — KST today + month-to-date — read from
    cost.db (append-only). Persistent: deleting whatever the call produced
    (e.g. a study note) never changes the spend, and a paid-but-failed
    call still counts. Use this for per-feature cost cards."""
    today = datetime.now(KST).date()
    t = _since_purpose(
        _kst_day_start_utc(today).isoformat(timespec="seconds"), purpose)
    m = _since_purpose(
        _kst_day_start_utc(today.replace(day=1)).isoformat(timespec="seconds"),
        purpose)
    # 누적(all-time) too — every per-feature cost card shows 오늘/이번달/
    # 누적 (dashboard-wide convention, 2026-07-05).
    _p = _all_time_refresh()["purpose"].get(purpose) or {}
    a = {"krw": float(_p.get("cost", 0.0)), "calls": int(_p.get("calls", 0))}
    return {
        "today_krw": t["krw"], "today_calls": t["calls"],
        "month_krw": m["krw"], "month_calls": m["calls"],
        "total_krw": a["krw"], "total_calls": a["calls"],
        "year": today.year, "month": today.month, "day": today.day,
    }


# All-time totals kept as running sums, topped up from rows past the last
# rowid seen. `calls` is append-only (no UPDATE/DELETE anywhere), so a
# delta is exact. The full GROUP BY over 1.04M rows took 3.75s and the
# dashboard ran it 3× per 15s tick (2026-12-08, live) — seconds of
# GIL-held sqlite fetch every tick. A rowid going backwards (DB replaced
# or restored) resets and re-reads everything.
_AT_LOCK = threading.Lock()
_AT: dict = {"rowid": 0, "model": {}, "purpose": {}, "sum": 0.0,
             "n": 0, "min_ts": None}
_AT_FROM = "2000-01-01T00:00:00"


def _all_time_refresh() -> dict:
    with _AT_LOCK:
        with _conn() as c:
            hi = c.execute("SELECT MAX(rowid) FROM calls").fetchone()[0] or 0
            if hi < _AT["rowid"]:
                _AT.update(rowid=0, model={}, purpose={}, sum=0.0, n=0,
                           min_ts=None)
            lo = _AT["rowid"]
            if hi > lo:
                rng = (lo, hi)
                for model, i, o, k, n, ca in c.execute(
                        "SELECT model, SUM(in_tokens), SUM(out_tokens), "
                        "SUM(cost_krw), COUNT(*), SUM(cached_tokens) "
                        "FROM calls WHERE rowid > ? AND rowid <= ? "
                        "AND ts >= ? GROUP BY model", (*rng, _AT_FROM)):
                    m = _AT["model"].setdefault(
                        model, {"in": 0, "out": 0, "cost": 0.0, "calls": 0,
                                "cached": 0})
                    m["in"] += int(i or 0)
                    m["out"] += int(o or 0)
                    m["cost"] += float(k or 0.0)
                    m["calls"] += int(n or 0)
                    m["cached"] += int(ca or 0)
                for purpose, k, n in c.execute(
                        "SELECT purpose, SUM(cost_krw), COUNT(*) FROM calls "
                        "WHERE rowid > ? AND rowid <= ? AND ts >= ? "
                        "GROUP BY purpose", (*rng, _AT_FROM)):
                    pp = _AT["purpose"].setdefault(
                        purpose or "unknown", {"cost": 0.0, "calls": 0})
                    pp["cost"] += float(k or 0.0)
                    pp["calls"] += int(n or 0)
                k, n, mn = c.execute(
                    "SELECT COALESCE(SUM(cost_krw),0), COUNT(*), MIN(ts) "
                    "FROM calls WHERE rowid > ? AND rowid <= ?",
                    rng).fetchone()
                _AT["sum"] += float(k or 0.0)
                _AT["n"] += int(n or 0)
                if mn and (_AT["min_ts"] is None or str(mn) < _AT["min_ts"]):
                    _AT["min_ts"] = str(mn)
                _AT["rowid"] = hi
        # Copies: callers may mutate what they get back.
        return {"model": {k: dict(v) for k, v in _AT["model"].items()},
                "purpose": {k: dict(v) for k, v in _AT["purpose"].items()},
                "sum": _AT["sum"], "n": _AT["n"], "min_ts": _AT["min_ts"]}


def all_time_krw() -> dict:
    """All-time cumulative cost breakdown (same shape as _since())."""
    a = _all_time_refresh()
    by_model = a["model"]
    return {"by_model": by_model, "by_purpose": a["purpose"],
            "total_krw": sum(m["cost"] for m in by_model.values()),
            "calls": sum(m["calls"] for m in by_model.values()),
            "total_in": sum(m["in"] for m in by_model.values()),
            "total_cached": sum(m["cached"] for m in by_model.values())}


def daily_breakdown(days: int = 7, purpose: str | None = None) -> list[dict]:
    """Per-day KRW totals for the last `days` KST days (newest first).

    Each row is a KST-local date with everything that fell within
    that 24-hour window. Empty days show ₩0 / 0 calls so gaps are
    visible rather than missing. When `purpose` is given, only calls
    tagged with that purpose are counted (e.g. 'wiki')."""
    today = datetime.now(KST).date()
    days_list = [today - timedelta(days=i) for i in range(days)]
    range_start = _kst_day_start_utc(days_list[-1]).isoformat(timespec="seconds")
    range_end = _kst_day_start_utc(
        days_list[0] + timedelta(days=1)).isoformat(timespec="seconds")
    # One GROUP BY over the whole range instead of one query per day —
    # `days` is caller-settable and each iteration used to open+leak its
    # own connection on top of the redundant scans.
    seen: dict[str, tuple[float, int]] = {}
    with _conn() as c:
        if purpose:
            rows = c.execute(
                "SELECT ts, cost_krw FROM calls "
                "WHERE ts >= ? AND ts < ? AND purpose = ?",
                (range_start, range_end, purpose),
            ).fetchall()
        else:
            rows = c.execute(
                "SELECT ts, cost_krw FROM calls WHERE ts >= ? AND ts < ?",
                (range_start, range_end),
            ).fetchall()
    for ts, cost in rows:
        try:
            dt = datetime.fromisoformat(str(ts))
        except Exception:
            continue
        d_key = dt.replace(tzinfo=timezone.utc).astimezone(KST).date().isoformat()
        prev_cost, prev_n = seen.get(d_key, (0.0, 0))
        seen[d_key] = (prev_cost + float(cost or 0.0), prev_n + 1)
    return [
        {"date": d.isoformat(),
         "cost": seen.get(d.isoformat(), (0.0, 0))[0],
         "calls": seen.get(d.isoformat(), (0.0, 0))[1]}
        for d in days_list
    ]
