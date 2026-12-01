"""Permanent Q&A archive.

Every successful agent reply is appended here so the user can browse
past analyses long after the rolling chat memory has expired. Schema
is intentionally narrow — one row per turn, JSON for the structured
bits — so the dashboard can read it with raw SQL."""
from __future__ import annotations

import json
import logging
import sqlite3
from contextlib import contextmanager
from datetime import datetime

from .. import config

log = logging.getLogger(__name__)

_DB_PATH = config.DATA_DIR / "qna.db"

_inited = False


def _init_once(c: sqlite3.Connection) -> None:
    # DDL/migration once per process, not on every connection open —
    # record() fires on every successful Q&A turn.
    global _inited
    if _inited:
        return
    c.execute("""
        CREATE TABLE IF NOT EXISTS qna (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            chat_id INTEGER NOT NULL,
            question TEXT NOT NULL,
            answer TEXT NOT NULL,
            sources TEXT NOT NULL DEFAULT '[]',
            tools TEXT NOT NULL DEFAULT '[]',
            model TEXT,
            warning TEXT,
            important INTEGER DEFAULT 0
        )
    """)
    c.execute("CREATE INDEX IF NOT EXISTS idx_qna_ts ON qna(ts)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_qna_chat ON qna(chat_id)")
    # Migrate older DBs that predate the important flag.
    cols = {r[1] for r in c.execute("PRAGMA table_info(qna)")}
    if "important" not in cols:
        c.execute("ALTER TABLE qna ADD COLUMN important INTEGER DEFAULT 0")
    if "cost_krw" not in cols:
        # 질문 1건에 쓴 Gemini 비용 합계(₩) — agent.run 의 cost.track_run()
        # 이 모은 값 (2026-10-02). 이전 행은 NULL: 그때 비용은 질문별로 묶여
        # 기록되지 않았고, cost.db 의 시간대로 역산하면 동시에 돈 인제스트가
        # 섞여 틀린 숫자가 된다 — 모르는 건 0 이 아니라 '없음'으로 둔다.
        c.execute("ALTER TABLE qna ADD COLUMN cost_krw REAL")
    _inited = True


@contextmanager
def _conn():
    # See cost.py's _conn for why this must be a real contextmanager: a
    # plain sqlite3.Connection's own context manager only commits, never
    # closes — every "with _conn() as c:" call here was leaking a
    # connection on every Q&A turn (record()) and every dashboard poll
    # (recent()).
    c = sqlite3.connect(str(_DB_PATH), timeout=30)
    c.execute("PRAGMA journal_mode=WAL")
    _init_once(c)
    try:
        yield c
        c.commit()
    finally:
        c.close()


def record(chat_id: int, question: str, answer: str,
           sources: list[str] | None = None,
           tools: list[str] | None = None,
           model: str | None = None,
           warning: str | None = None,
           cost_krw: float | None = None) -> None:
    """Persist one Q&A turn. Errors are swallowed — archiving must
    never block a user reply."""
    try:
        with _conn() as c:
            c.execute(
                "INSERT INTO qna(ts, chat_id, question, answer, "
                "sources, tools, model, warning, cost_krw) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    datetime.utcnow().isoformat(timespec="seconds"),
                    int(chat_id),
                    question or "",
                    answer or "",
                    json.dumps(sources or [], ensure_ascii=False),
                    json.dumps(tools or [], ensure_ascii=False),
                    model,
                    warning,
                    None if cost_krw is None else float(cost_krw),
                ),
            )
    except Exception:
        log.exception("qna record failed")


def _row_to_dict(row: tuple) -> dict:
    cols = ("id", "ts", "question", "answer", "sources",
            "tools", "model", "warning", "important", "cost_krw")
    d = dict(zip(cols, row))
    try:
        d["sources"] = json.loads(d["sources"] or "[]")
    except Exception:
        d["sources"] = []
    try:
        d["tools"] = json.loads(d["tools"] or "[]")
    except Exception:
        d["tools"] = []
    return d


def _like_pattern(text: str) -> str:
    """Substring LIKE pattern with the user's own %, _ and \\ taken
    literally (pair with ESCAPE '\\'). Unescaped, "/forget_qna_search _"
    became "%_%" — matching every row, i.e. wiping the whole archive."""
    t = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{t}%"


def recent(limit: int = 100, offset: int = 0,
           search: str | None = None) -> list[dict]:
    """Newest first. `search` does case-insensitive substring match
    over both question and answer."""
    with _conn() as c:
        if search:
            like = _like_pattern(search)
            cur = c.execute(
                "SELECT id, ts, question, answer, sources, tools, "
                "model, warning, important, cost_krw FROM qna "
                "WHERE question LIKE ? ESCAPE '\\' OR answer LIKE ? ESCAPE '\\' "
                "ORDER BY ts DESC LIMIT ? OFFSET ?",
                (like, like, int(limit), int(offset)),
            )
        else:
            cur = c.execute(
                "SELECT id, ts, question, answer, sources, tools, "
                "model, warning, important, cost_krw FROM qna "
                "ORDER BY ts DESC LIMIT ? OFFSET ?",
                (int(limit), int(offset)),
            )
        return [_row_to_dict(r) for r in cur.fetchall()]


def get(qna_id: int) -> dict | None:
    with _conn() as c:
        cur = c.execute(
            "SELECT id, ts, question, answer, sources, tools, "
            "model, warning, important, cost_krw FROM qna WHERE id = ?",
            (int(qna_id),),
        )
        row = cur.fetchone()
        return _row_to_dict(row) if row else None


def count() -> int:
    with _conn() as c:
        cur = c.execute("SELECT COUNT(*) FROM qna")
        return int(cur.fetchone()[0])


def distinct_days() -> int:
    """Number of distinct KST calendar days that carry at least one Q&A.

    `ts` is stored as naive UTC (see record()), so shift by +9h before
    taking the date — same conversion the dashboard's _kst_day() does in
    Python. The dashboard used to derive this from recent(limit=2000) by
    counting the days present in that page, which silently under-reports
    once the archive passes 2000 rows; this counts the whole table."""
    with _conn() as c:
        cur = c.execute(
            "SELECT COUNT(DISTINCT date(ts, '+9 hours')) FROM qna")
        return int(cur.fetchone()[0] or 0)


def delete(qna_id: int) -> int:
    """Drop one Q&A row by primary key. Returns rows affected."""
    try:
        with _conn() as c:
            cur = c.execute("DELETE FROM qna WHERE id = ?", (int(qna_id),))
            return cur.rowcount
    except Exception:
        log.exception("qna delete failed")
        return 0


def set_important(qna_id: int, important: bool) -> int:
    """Toggle a Q&A row's 중요(important) flag — dashboard ✓ curation.
    Returns rows affected."""
    try:
        with _conn() as c:
            cur = c.execute("UPDATE qna SET important=? WHERE id=?",
                            (1 if important else 0, int(qna_id)))
            return cur.rowcount
    except Exception:
        log.exception("qna set_important failed")
        return 0


def purge_expired() -> int:
    """Drop junk rows left by Pro-confirmation timeouts — empty question,
    model='expired'. They aren't real Q&As, clutter the dashboard, and
    used to reappear on refresh (deleted from the DB but re-rendered from
    a stale static page). Idempotent — safe to call on every startup."""
    try:
        with _conn() as c:
            cur = c.execute("DELETE FROM qna WHERE model = 'expired'")
            return cur.rowcount
    except Exception:
        log.exception("qna purge_expired failed")
        return 0


def delete_search(keyword: str) -> int:
    """Bulk-drop rows whose question or answer contains `keyword`
    (case-insensitive substring). Returns rows affected."""
    if not keyword:
        return 0
    like = _like_pattern(keyword)
    try:
        with _conn() as c:
            cur = c.execute(
                "DELETE FROM qna WHERE question LIKE ? ESCAPE '\\' "
                "OR answer LIKE ? ESCAPE '\\'",
                (like, like),
            )
            return cur.rowcount
    except Exception:
        log.exception("qna delete_search failed")
        return 0


def date_buckets(limit_days: int = 60) -> list[dict]:
    """Return [{date, count}] newest first — drives the calendar
    sidebar on the dashboard."""
    with _conn() as c:
        cur = c.execute(
            "SELECT substr(ts, 1, 10) AS d, COUNT(*) "
            "FROM qna GROUP BY d ORDER BY d DESC LIMIT ?",
            (int(limit_days),),
        )
        return [{"date": r[0], "count": int(r[1])} for r in cur.fetchall()]
