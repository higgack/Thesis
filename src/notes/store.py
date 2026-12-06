"""Note vault + SQLite metadata for the study-notes subsystem.

- Markdown notes live in `data/notes/<slug>.md` (atomic write).
- Metadata + SRS state + recall questions + review log live in
  `data/notes.db` (SQLite, WAL + timeout=30 per CLAUDE.md hardening).

Kept fully separate from the wiki vault/index so the two subsystems
never interfere.
"""
from __future__ import annotations

import logging
import os
import re
import sqlite3
import unicodedata
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from .. import config
from . import srs

log = logging.getLogger(__name__)

_KST = timezone(timedelta(hours=9))

_VAULT = config.DATA_DIR / "notes"
_VAULT.mkdir(parents=True, exist_ok=True)
_DB_PATH = config.DATA_DIR / "notes.db"


def _now() -> str:
    return datetime.now(_KST).isoformat(timespec="seconds")


def _today() -> date:
    return datetime.now(_KST).date()


# ---------------------------------------------------------------- db ---

@contextmanager
def _conn():
    # A plain sqlite3.Connection's own context manager only commits/rolls
    # back a transaction — it never closes the connection. Every "with
    # _conn() as c:" call site (15 in this file) was leaking an open
    # connection + WAL file handle, relying on GC to eventually reclaim
    # it. Wrap it as a real contextmanager (same pattern as kg.py's
    # _conn) so the connection is always closed on exit.
    c = sqlite3.connect(str(_DB_PATH), timeout=30)
    c.execute("PRAGMA journal_mode=WAL")
    c.row_factory = sqlite3.Row
    try:
        yield c
        c.commit()
    finally:
        c.close()


def init_db() -> None:
    with _conn() as c:
        c.executescript(
            """
            CREATE TABLE IF NOT EXISTS notes (
              id TEXT PRIMARY KEY,
              title TEXT NOT NULL,
              source_type TEXT,
              source_ref TEXT,
              md_path TEXT,
              created TEXT,
              updated TEXT,
              cost_krw REAL DEFAULT 0,
              gen_seconds REAL DEFAULT 0,
              category TEXT DEFAULT '',
              category_locked INTEGER DEFAULT 0,
              important INTEGER DEFAULT 0,
              is_read INTEGER DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS note_srs (
              note_id TEXT PRIMARY KEY,
              ease REAL DEFAULT 2.5,
              interval_days INTEGER DEFAULT 0,
              reps INTEGER DEFAULT 0,
              lapses INTEGER DEFAULT 0,
              last_reviewed TEXT,
              next_due TEXT,
              FOREIGN KEY (note_id) REFERENCES notes(id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS questions (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              note_id TEXT,
              question TEXT,
              answer TEXT,
              q_type TEXT,
              FOREIGN KEY (note_id) REFERENCES notes(id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS reviews (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              note_id TEXT,
              reviewed_at TEXT,
              grade INTEGER,
              FOREIGN KEY (note_id) REFERENCES notes(id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_srs_due ON note_srs(next_due);
            CREATE INDEX IF NOT EXISTS idx_q_note ON questions(note_id);
            """
        )
        # Migrate older DBs that predate the cost/time columns.
        cols = {row[1] for row in c.execute("PRAGMA table_info(notes)")}
        if "cost_krw" not in cols:
            c.execute("ALTER TABLE notes ADD COLUMN cost_krw REAL DEFAULT 0")
        if "gen_seconds" not in cols:
            c.execute("ALTER TABLE notes ADD COLUMN gen_seconds REAL DEFAULT 0")
        if "category" not in cols:
            c.execute("ALTER TABLE notes ADD COLUMN category TEXT DEFAULT ''")
        if "category_locked" not in cols:
            c.execute("ALTER TABLE notes ADD COLUMN category_locked "
                      "INTEGER DEFAULT 0")
        if "important" not in cols:
            c.execute("ALTER TABLE notes ADD COLUMN important INTEGER DEFAULT 0")
        if "is_read" not in cols:
            # 읽음(체크) 표시 — 중요(★)와 독립. 대시보드 카드가
            # ★만=주황, ✓만=초록, 둘 다=파랑으로 색을 바꾼다 (2026-09-02).
            # 컬럼명이 `read`가 아닌 이유: 다른 SQL 엔진에서 예약어라
            # 이 파일을 옮겨 쓸 때 조용히 깨질 자리를 만들지 않으려고.
            c.execute("ALTER TABLE notes ADD COLUMN is_read INTEGER DEFAULT 0")
        if "mode" not in cols:
            # 노트 합성 방식: 'normal' | 'book' (책 모드, 2026-08-27).
            # 대시보드의 📚 Book 필터가 이 컬럼으로 거른다.
            c.execute("ALTER TABLE notes ADD COLUMN mode TEXT DEFAULT 'normal'")
        if "content_hash" not in cols:
            # Content-level dedup (2026-08-09): source_ref-based dedup
            # (note_id_by_source) only catches an exact URL/filename
            # repeat — it misses the same article reposted under a
            # tracking-param URL variant, or the same file re-uploaded
            # under a different filename, both of which paid for a full
            # LLM synth twice (reproduced against a scratch DB before
            # this fix: two notes, same content, URLs differing only by
            # utm params — note_id_by_source returned None for the
            # second one). content_hash is meta.compute_body_hash() of
            # the raw extracted text, checked in channel.ingest_text()
            # BEFORE calling synth so a hit skips the LLM call entirely,
            # not just the duplicate note file.
            c.execute("ALTER TABLE notes ADD COLUMN content_hash TEXT")
            c.execute("CREATE INDEX IF NOT EXISTS idx_notes_content_hash "
                      "ON notes(content_hash)")


# ------------------------------------------------------------- vault ---

def _slugify(title: str) -> str:
    s = unicodedata.normalize("NFKC", title).strip()
    # Keep word chars (incl. Hangul/CJK via \w + UNICODE) and dashes.
    s = re.sub(r"[^\w\s-]", "", s, flags=re.UNICODE)
    s = re.sub(r"\s+", "-", s).strip("-")
    return (s or "note")[:60]


def _unique_id(title: str) -> str:
    base = _slugify(title)
    cand = base
    n = 1
    with _conn() as c:
        while c.execute("SELECT 1 FROM notes WHERE id=?", (cand,)).fetchone():
            n += 1
            cand = f"{base}-{n}"
    return cand


def _atomic_write_text(path: Path, text: str) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


# ------------------------------------------------------------- write ---

def save_note(note: dict) -> str:
    """Persist a synthesised note. `note` keys:
        title, source_type, source_ref, md (markdown body),
        questions: [{question, answer, q_type}],
        content_hash (optional — see note_id_by_content_hash)
    Writes the .md file, inserts the notes row, seeds SRS state
    (due tomorrow so it enters the next review queue), and stores the
    recall questions. Returns the note id.
    """
    init_db()
    note_id = _unique_id(note.get("title") or "note")
    md_path = _VAULT / f"{note_id}.md"
    _atomic_write_text(md_path, note.get("md") or "")

    now = _now()
    st = srs.initial_state()
    next_due = (_today() + timedelta(days=1)).isoformat()

    with _conn() as c:
        c.execute(
            "INSERT INTO notes(id,title,source_type,source_ref,md_path,"
            "created,updated,cost_krw,gen_seconds,category,content_hash,mode) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (note_id, note.get("title") or note_id, note.get("source_type"),
             note.get("source_ref"), str(md_path), now, now,
             float(note.get("cost_krw") or 0.0),
             float(note.get("gen_seconds") or 0.0),
             note.get("category") or "그외",
             note.get("content_hash") or None,
             note.get("mode") or "normal"),
        )
        c.execute(
            "INSERT INTO note_srs(note_id,ease,interval_days,reps,lapses,"
            "last_reviewed,next_due) VALUES(?,?,?,?,?,?,?)",
            (note_id, st["ease"], st["interval_days"], st["reps"],
             st["lapses"], None, next_due),
        )
        for q in note.get("questions") or []:
            c.execute(
                "INSERT INTO questions(note_id,question,answer,q_type) "
                "VALUES(?,?,?,?)",
                (note_id, q.get("question", ""), q.get("answer", ""),
                 q.get("q_type", "recall")),
            )
    log.info("note saved: %s (%s)", note_id, note.get("source_type"))
    return note_id


def resync_note(note_id: str, *, title: str, md: str, questions: list[dict],
                cost_krw: float = 0.0, gen_seconds: float = 0.0) -> bool:
    """Overwrite an existing note's content IN PLACE (same id) — used to
    re-learn notes that were synthesised wrongly (the title/body bug).
    Keeps the note id, SRS state, category, and 중요(important) flag so
    dashboard memos/alarms keyed by id and review progress survive.
    Returns False if the note id is unknown, or if the new content would
    LOSE information — see the loss guard below."""
    init_db()
    with _conn() as c:
        row = c.execute("SELECT md_path FROM notes WHERE id=?",
                        (note_id,)).fetchone()
        if row is None:
            return False
        # Loss guard — same principle as the wiki's LLM-rewrite guard: a
        # resync OVERWRITES a note that is already good, so a bad
        # generation must not be allowed to land. Both refusals are
        # non-destructive; the caller reports failure and the old note
        # stays exactly as it was. Added 2026-09-06 after a resync of the
        # DCF note came back as a single 149,644-char looped line: the
        # body shrank 2,902→1,558 chars AND the DELETE below wiped the
        # note's 5 SRS questions, because the truncated output never
        # reached the ===QUESTIONS=== marker. Recovering those questions
        # needed the daily GCS backup.
        md_path = Path(row["md_path"])
        try:
            old_md = md_path.read_text(encoding="utf-8")
        except OSError:
            old_md = ""
        old_q = c.execute("SELECT COUNT(*) FROM questions WHERE note_id=?",
                          (note_id,)).fetchone()[0]
        if old_md.strip() and len(md or "") < len(old_md) * 0.5:
            log.warning("note resync REFUSED (%s): %d chars would replace "
                        "%d — under half", note_id, len(md or ""), len(old_md))
            return False
        if old_q and not questions:
            log.warning("note resync REFUSED (%s): new synthesis has no "
                        "questions but the note has %d", note_id, old_q)
            return False
        _atomic_write_text(md_path, md or "")
        now = _now()
        c.execute("UPDATE notes SET title=?, updated=?, cost_krw=?, "
                  "gen_seconds=? WHERE id=?",
                  (title or note_id, now, float(cost_krw or 0.0),
                   float(gen_seconds or 0.0), note_id))
        c.execute("DELETE FROM questions WHERE note_id=?", (note_id,))
        for q in questions or []:
            c.execute("INSERT INTO questions(note_id,question,answer,q_type) "
                      "VALUES(?,?,?,?)",
                      (note_id, q.get("question", ""), q.get("answer", ""),
                       q.get("q_type", "recall")))
    log.info("note resynced in place: %s", note_id)
    return True


def record_review(note_id: str, grade: int) -> dict | None:
    """Apply a self-grade: advance SRS state, set timestamps, log the
    review. Returns the new SRS row (or None if the note is unknown)."""
    init_db()
    with _conn() as c:
        row = c.execute(
            "SELECT ease,interval_days,reps,lapses FROM note_srs "
            "WHERE note_id=?", (note_id,)).fetchone()
        if row is None:
            return None
        new = srs.schedule(dict(row), int(grade))
        now = _now()
        next_due = (_today() + timedelta(days=new["interval_days"])).isoformat()
        c.execute(
            "UPDATE note_srs SET ease=?,interval_days=?,reps=?,lapses=?,"
            "last_reviewed=?,next_due=? WHERE note_id=?",
            (new["ease"], new["interval_days"], new["reps"], new["lapses"],
             now, next_due, note_id),
        )
        c.execute("UPDATE notes SET updated=? WHERE id=?", (now, note_id))
        c.execute(
            "INSERT INTO reviews(note_id,reviewed_at,grade) VALUES(?,?,?)",
            (note_id, now, int(grade)),
        )
        new["next_due"] = next_due
        new["last_reviewed"] = now
        return new


# -------------------------------------------------------------- read ---

def get_note(note_id: str) -> dict | None:
    init_db()
    with _conn() as c:
        n = c.execute("SELECT * FROM notes WHERE id=?", (note_id,)).fetchone()
        if n is None:
            return None
        srs_row = c.execute(
            "SELECT * FROM note_srs WHERE note_id=?", (note_id,)).fetchone()
        qs = c.execute(
            "SELECT question,answer,q_type FROM questions WHERE note_id=?",
            (note_id,)).fetchall()
    md = ""
    try:
        md = Path(n["md_path"]).read_text(encoding="utf-8")
    except Exception:
        log.warning("note md missing: %s", n["md_path"])
    out = dict(n)
    out["md"] = md
    out["srs"] = dict(srs_row) if srs_row else None
    out["questions"] = [dict(q) for q in qs]
    return out


def note_id_by_source(source_ref: str) -> str | None:
    """Most recent note id for a given source_ref (URL/filename), or None.
    Used for RAG-style dedup: re-sending the same source skips re-learning."""
    if not source_ref:
        return None
    init_db()
    with _conn() as c:
        r = c.execute(
            "SELECT id FROM notes WHERE source_ref=? "
            "ORDER BY updated DESC LIMIT 1", (source_ref,)).fetchone()
    return r["id"] if r else None


def note_id_by_content_hash(content_hash: str) -> str | None:
    """Most recent note id whose content_hash matches, or None. Content-
    level dedup fallback for when source_ref differs (URL tracking-param
    variant, re-uploaded file under a different name) but the underlying
    text is the same article — see the content_hash column comment in
    init_db() for the reproduced failure case this covers."""
    if not content_hash:
        return None
    init_db()
    with _conn() as c:
        r = c.execute(
            "SELECT id FROM notes WHERE content_hash=? "
            "ORDER BY updated DESC LIMIT 1", (content_hash,)).fetchone()
    return r["id"] if r else None


def list_notes() -> list[dict]:
    init_db()
    with _conn() as c:
        rows = c.execute(
            "SELECT n.id,n.title,n.source_type,n.source_ref,n.updated,"
            "n.category,COALESCE(n.important,0) AS important,"
            "COALESCE(n.is_read,0) AS is_read,"
            "COALESCE(n.mode,'normal') AS mode,"
            "s.last_reviewed,s.next_due,s.reps "
            "FROM notes n LEFT JOIN note_srs s ON s.note_id=n.id "
            "ORDER BY n.updated DESC").fetchall()
    return [dict(r) for r in rows]


def set_category(note_id: str, category: str, locked: bool = False) -> None:
    """Set a note's 종류별 category (주식/공부/그외). `locked=True` marks it
    a manual override so the version-gated auto-reclassify won't overwrite
    it (LLM classification is fallible; the user's choice wins)."""
    init_db()
    with _conn() as c:
        if locked:
            c.execute("UPDATE notes SET category=?, category_locked=1 "
                      "WHERE id=?", (category, note_id))
        else:
            c.execute("UPDATE notes SET category=? WHERE id=?",
                      (category, note_id))


def set_important(note_id: str, important: bool) -> None:
    """Toggle a note's 중요(important) flag — user curation from the
    dashboard ✓ button. Persisted so it survives static re-render."""
    init_db()
    with _conn() as c:
        c.execute("UPDATE notes SET important=? WHERE id=?",
                  (1 if important else 0, note_id))


def set_read(note_id: str, is_read: bool) -> None:
    """Toggle a note's 읽음(read) flag. Same shape as set_important —
    user curation from the dashboard, persisted so a static re-render
    doesn't lose it."""
    init_db()
    with _conn() as c:
        c.execute("UPDATE notes SET is_read=? WHERE id=?",
                  (1 if is_read else 0, note_id))


def notes_missing_category() -> list[dict]:
    """Notes with no category yet — fed to the one-time LLM backfill."""
    init_db()
    with _conn() as c:
        rows = c.execute(
            "SELECT id,title,md_path FROM notes "
            "WHERE category IS NULL OR category=''").fetchall()
    return [dict(r) for r in rows]


def notes_for_reclass() -> list[dict]:
    """Notes eligible for a full LLM re-classification (classifier prompt
    improved). Excludes manual overrides (category_locked=1) so the user's
    hand-set categories survive a version bump."""
    init_db()
    with _conn() as c:
        rows = c.execute(
            "SELECT id,title,md_path FROM notes "
            "WHERE COALESCE(category_locked,0)=0").fetchall()
    return [dict(r) for r in rows]


def owner_category_examples(limit: int = 40) -> list[tuple[str, str]]:
    """(title, category) of notes whose category the OWNER set by hand
    (category_locked=1), newest first — fed to the classifier as examples
    so it follows the owner's own sorting (2026-12-06)."""
    init_db()
    with _conn() as c:
        rows = c.execute(
            "SELECT title, category FROM notes "
            "WHERE COALESCE(category_locked,0)=1 AND COALESCE(category,'')<>'' "
            "ORDER BY updated DESC LIMIT ?", (limit,)).fetchall()
    return [(r[0] or "", r[1]) for r in rows if r[0]]


def due_notes(on: date | None = None) -> list[dict]:
    """Notes whose next_due <= today — the review queue."""
    init_db()
    cutoff = (on or _today()).isoformat()
    with _conn() as c:
        rows = c.execute(
            "SELECT n.rowid AS rowid,n.id,n.title,n.source_type,"
            "s.next_due,s.reps,s.lapses "
            "FROM notes n JOIN note_srs s ON s.note_id=n.id "
            "WHERE s.next_due<=? ORDER BY s.next_due ASC",
            (cutoff,)).fetchall()
    return [dict(r) for r in rows]


def id_for_rowid(rowid: int) -> str | None:
    """Resolve a note's stable slug id from its integer rowid — used to
    keep Telegram callback_data short (slug ids can be long/multibyte)."""
    init_db()
    with _conn() as c:
        row = c.execute("SELECT id FROM notes WHERE rowid=?",
                        (int(rowid),)).fetchone()
    return row["id"] if row else None


def stats() -> dict:
    init_db()
    with _conn() as c:
        total = c.execute("SELECT COUNT(*) FROM notes").fetchone()[0]
        due = len(due_notes())
        reviews = c.execute("SELECT COUNT(*) FROM reviews").fetchone()[0]
    return {"notes": total, "due_today": due, "total_reviews": reviews}
