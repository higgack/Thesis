"""🔖 Link archive — links kept for their ORIGINAL, not for learning.

Owner request 2026-12-06: study links are already learned into notes/RAG,
but finding the original page again was hard, and some links (YouTube,
web pages) should be kept WITHOUT learning them at all. So:

  • `links` (data/bookmarks.db) — every link posted to the 🔖 링크 보관함
    channel. Saving costs ₩0: no LLM call anywhere on this path.
  • Each saved link gets two free copies, made in the background by
    `src/links/archive.py`: an archive.org snapshot (`archive_url`) and a
    text copy on the VM (`data/bookmarks/<id>.md`, or `.pdf` for a PDF).
  • `search_all()` merges these links with the http sources already in
    notes.db (학습노트) and meta.db (RAG documents) into ONE list, so the
    owner never has to remember where a link went. Those two DBs are
    opened READ-ONLY here — this module never writes to them.

Self-contained on purpose: sqlite3 + config only, because the 200MB
dashboard container imports it for the /links API. Do not import the
vector store, the notes package or anything that pulls Gemini in.

Every function here is synchronous sqlite — the bot must call them via
`asyncio.to_thread` (AGENTS.md: no sync sqlite on the event loop).
"""
from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from .. import config

log = logging.getLogger(__name__)

_KST = timezone(timedelta(hours=9))
_DB = config.DATA_DIR / "bookmarks.db"
SNAP_DIR = config.DATA_DIR / "bookmarks"
_BIND_FILE = config.DATA_DIR / "bookmarks_channel.json"
_META_DB = config.DATA_DIR / "meta.db"
# Raw copies kept by the learning pipelines (bot._prune_old_ingested_files
# deletes RAG ones after FILES_RETENTION_DAYS — owner chose to keep that,
# 2026-12-06: files that matter go to the 🔖 channel, which never prunes).
_LEARNED_FILES = config.DATA_DIR / "files"
_NOTES_DB = config.DATA_DIR / "notes.db"

# Categories are the OWNER's own (2026-12-06: "카테고리는 내가 새롭게
#만들 거야") — created/renamed/deleted on the dashboard, stored in the
# `cats` table. Nothing is preset. A link posted without a #tag naming one
# of them lands in UNCAT and gets filed later (no LLM classifier: ₩0).
UNCAT = "미분류"
_CAT_MAX = 30

# Background copy attempts per link (archive.org is often slow/limited).
MAX_ATTEMPTS = 3


def _now() -> str:
    return datetime.now(_KST).isoformat(timespec="seconds")


_SCHEMA = """
CREATE TABLE IF NOT EXISTS links (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  url TEXT NOT NULL,
  url_key TEXT NOT NULL UNIQUE,
  title TEXT DEFAULT '',
  kind TEXT DEFAULT 'web',
  tags TEXT DEFAULT '',
  memo TEXT DEFAULT '',
  important INTEGER DEFAULT 0,
  category TEXT DEFAULT '미분류',
  created TEXT NOT NULL,
  archive_url TEXT DEFAULT '',
  archive_state TEXT DEFAULT 'pending',
  snap_file TEXT DEFAULT '',
  snap_len INTEGER DEFAULT 0,
  snap_state TEXT DEFAULT 'pending',
  attempts INTEGER DEFAULT 0,
  chat_id TEXT DEFAULT '',
  msg_id INTEGER DEFAULT 0,
  reply_id INTEGER DEFAULT 0,
  file_name TEXT DEFAULT '',
  file_size INTEGER DEFAULT 0,
  tg_link TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_links_created ON links(created DESC);
CREATE TABLE IF NOT EXISTS settings (
  k TEXT PRIMARY KEY,
  v TEXT
);
CREATE TABLE IF NOT EXISTS cats (
  name TEXT PRIMARY KEY,
  ord INTEGER DEFAULT 0
);
"""
_READY = False


@contextmanager
def _conn():
    """Commit AND close (a bare sqlite3.Connection context only commits).
    Creates the table on first use in each process — the dashboard
    container can query before the bot has ever run init()."""
    global _READY
    c = sqlite3.connect(str(_DB), timeout=30)
    c.row_factory = sqlite3.Row
    try:
        c.execute("PRAGMA journal_mode=WAL")
        if not _READY:
            c.executescript(_SCHEMA)
            cols = {r[1] for r in c.execute("PRAGMA table_info(links)")}
            if "category" not in cols:
                c.execute("ALTER TABLE links ADD COLUMN category TEXT "
                          "DEFAULT '미분류'")
            for col, ddl in (("file_name", "TEXT DEFAULT ''"),
                             ("file_size", "INTEGER DEFAULT 0"),
                             ("tg_link", "TEXT DEFAULT ''")):
                if col not in cols:
                    c.execute(f"ALTER TABLE links ADD COLUMN {col} {ddl}")
            # The first deploy (749d6a7) had preset note buckets; a link
            # filed into one of them keeps it as an owner category
            # rather than silently losing its filing.
            c.execute("INSERT OR IGNORE INTO cats (name, ord) "
                      "SELECT DISTINCT category, 0 FROM links "
                      "WHERE category NOT IN ('', ?) AND category IS NOT NULL",
                      (UNCAT,))
            _READY = True
        yield c
        c.commit()
    finally:
        c.close()


@contextmanager
def _ro(path: Path):
    """Read-only connection to another subsystem's DB (notes/meta)."""
    c = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30)
    c.row_factory = sqlite3.Row
    try:
        yield c
    finally:
        c.close()


def init() -> None:
    """Bot boot. Also pins the page's start time on the FIRST boot of the
    version that introduced it (owner, 2026-12-06: "지금부터 의미있게 쓸
    거라 그전 건 모두 없애줘"). Nothing is deleted — earlier links, notes
    and RAG documents are only left out of the Links page and /links.
    To show them again: UPDATE settings SET v='' WHERE k='since'."""
    SNAP_DIR.mkdir(parents=True, exist_ok=True)
    with _conn() as c:
        c.execute("INSERT OR IGNORE INTO settings (k, v) VALUES ('since', ?)",
                  (_now(),))


def since() -> str:
    """KST ISO start of the Links page, or '' for no cut-off."""
    with _conn() as c:
        r = c.execute("SELECT v FROM settings WHERE k='since'").fetchone()
    return (r[0] or "") if r else ""


def _kst(ts: str, naive_is_utc: bool) -> str:
    """Any stored timestamp → KST ISO (seconds). meta.db writes naive UTC
    (datetime.utcnow); notes/bookmarks write KST with an offset. Mixing
    them raw sorted RAG rows 9 hours off."""
    if not ts:
        return ""
    try:
        d = datetime.fromisoformat(ts.replace("Z", "+00:00").replace(" ", "T"))
    except ValueError:
        return ts
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc if naive_is_utc else _KST)
    return d.astimezone(_KST).isoformat(timespec="seconds")


# ------------------------------------------------------------ helpers ---

_TRACKING_PARAMS = re.compile(
    r"^(utm_\w+|fbclid|gclid|igshid|si|feature|ref|ref_src|s|t)$", re.I)
_YT_RE = re.compile(
    r"(?:youtube\.com/watch\?(?:.*&)?v=|youtu\.be/|youtube\.com/shorts/|"
    r"youtube\.com/embed/|youtube\.com/live/)([\w-]{11})")


def url_key(url: str) -> str:
    """Normalised identity for dedup across the three sources: scheme and
    'www.' dropped, tracking params / fragment / trailing slash removed,
    every YouTube form collapsed to its video id. Different URLs that
    open the same page should collide; that is the whole point."""
    u = (url or "").strip()
    m = _YT_RE.search(u)
    if m:
        return "youtube:" + m.group(1)
    try:
        p = urlparse(u)
    except ValueError:
        return u.lower()
    host = (p.netloc or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if host.startswith("m.") and host[2:] in ("blog.naver.com",):
        host = host[2:]
    q = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
         if not _TRACKING_PARAMS.match(k)]
    path = p.path.rstrip("/")
    return urlunparse(("", host, path, "", urlencode(q), "")).lstrip("/")


_KIND_RULES = (
    ("youtube", ("youtube.com", "youtu.be")),
    ("notion", ("notion.site", "notion.so")),
    ("evernote", ("evernote.com",)),
    ("blog", ("blog.naver.com", "tistory.com", "brunch.co.kr", "velog.io",
              "medium.com", "blogspot.com", "substack.com", "post.naver.com")),
    ("x", ("x.com", "twitter.com")),
    ("paper", ("arxiv.org", "doi.org", "sciencedirect.com", "ieee.org",
               "nature.com", "springer.com", "dbpia.co.kr", "riss.kr")),
)
KIND_LABELS = {
    "youtube": "▶ 유튜브", "notion": "N 노션", "evernote": "E 에버노트",
    "blog": "✎ 블로그", "x": "𝕏 X", "paper": "📄 논문", "pdf": "PDF",
    "web": "🌐 웹", "file": "📎 파일", "image": "🖼 이미지",
}
_IMG_EXT = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".bmp"}


def file_kind(name: str) -> str:
    ext = Path(name or "").suffix.lower()
    if ext == ".pdf":
        return "pdf"
    return "image" if ext in _IMG_EXT else "file"


def learned_file(name: str) -> Path | None:
    """data/files/<name> when that raw copy still exists (basename only —
    a stored name can never point outside the directory)."""
    base = Path(name or "").name
    if not base or base in (".", ".."):
        return None
    p = _LEARNED_FILES / base
    return p if p.is_file() else None


def kind_of(url: str) -> str:
    try:
        p = urlparse(url)
    except ValueError:
        return "web"
    host = (p.netloc or "").lower()
    for kind, hosts in _KIND_RULES:
        if any(host == h or host.endswith("." + h) for h in hosts):
            return kind
    if p.path.lower().endswith(".pdf"):
        return "pdf"
    return "web"


_URL_RE = re.compile(r"https?://[^\s<>\"'`]+", re.I)
_TAG_RE = re.compile(r"(?<![\w/])#([\w가-힣\-\.&]+)", re.U)


def parse_post(text: str, entity_urls: list[str] | None = None,
               ) -> tuple[list[str], list[str], str]:
    """(urls, tags, memo) from one channel post.

    Tags are the #words; memo is whatever text is left once URLs and
    tags are removed. `entity_urls` carries Telegram text_link targets
    (a link hidden behind anchor text never appears in the raw text)."""
    text = text or ""
    urls: list[str] = []
    for u in list(entity_urls or []) + _URL_RE.findall(text):
        u = u.rstrip(").,;]>»”’'\"")
        if u.lower().startswith(("http://", "https://")) and u not in urls:
            urls.append(u)
    tags: list[str] = []
    for t in _TAG_RE.findall(_URL_RE.sub(" ", text)):
        t = t.strip(".-")
        if t and t not in tags:
            tags.append(t)
    memo = _URL_RE.sub(" ", text)
    memo = _TAG_RE.sub(" ", memo)
    memo = re.sub(r"[ \t]+", " ", memo)
    memo = "\n".join(ln.strip() for ln in memo.splitlines() if ln.strip())
    return urls, tags, memo[:2000]


def _merge_tags(old: str, new: list[str]) -> str:
    cur = [t for t in (old or "").split() if t]
    for t in new:
        if t not in cur:
            cur.append(t)
    return " ".join(cur)


# --------------------------------------------------------------- CRUD ---

def add(url: str, *, tags: list[str] | None = None, memo: str = "",
        title: str = "", chat_id: str = "", msg_id: int = 0,
        tg_link: str = "") -> tuple[dict, bool]:
    """Insert, or merge tags/memo into the existing row for the same page.
    Returns (row, created)."""
    key = url_key(url)
    with _conn() as c:
        row = c.execute("SELECT * FROM links WHERE url_key=?", (key,)).fetchone()
        if row:
            new_tags = _merge_tags(row["tags"], tags or [])
            new_memo = row["memo"] or ""
            if memo and memo not in new_memo:
                new_memo = (new_memo + "\n" + memo).strip()
            c.execute("UPDATE links SET tags=?, memo=? WHERE id=?",
                      (new_tags, new_memo, row["id"]))
            out = dict(row)
            out.update(tags=new_tags, memo=new_memo)
            return out, False
        # A #tag that names one of the owner's categories files it there.
        own = {r[0] for r in c.execute("SELECT name FROM cats")}
        cat = next((t for t in (tags or []) if t in own), UNCAT)
        cur = c.execute(
            "INSERT INTO links (url, url_key, title, kind, tags, memo, "
            "category, created, chat_id, msg_id, tg_link) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (url, key, title[:300], kind_of(url), _merge_tags("", tags or []),
             memo, cat, _now(), str(chat_id or ""), int(msg_id or 0),
             tg_link))
        row = c.execute("SELECT * FROM links WHERE id=?",
                        (cur.lastrowid,)).fetchone()
        return dict(row), True


def get(link_id: int) -> dict | None:
    with _conn() as c:
        row = c.execute("SELECT * FROM links WHERE id=?", (link_id,)).fetchone()
        return dict(row) if row else None


def set_fields(link_id: int, **fields) -> None:
    allowed = {"title", "tags", "memo", "important", "category", "archive_url",
               "tg_link",
               "archive_state", "snap_file", "snap_len", "snap_state",
               "attempts", "reply_id", "kind"}
    cols = [k for k in fields if k in allowed]
    if not cols:
        return
    with _conn() as c:
        c.execute(
            f"UPDATE links SET {', '.join(k + '=?' for k in cols)} WHERE id=?",
            [fields[k] for k in cols] + [link_id])


def edit(link_id: int, *, memo: str | None = None, tags: str | None = None,
         important: bool | None = None, title: str | None = None,
         category: str | None = None) -> bool:
    """Dashboard edits. Tags arrive as free text ("#SEA 동남아")."""
    fields: dict = {}
    if title is not None and title.strip():
        fields["title"] = title.strip()[:300]
    if category is not None:
        if category != UNCAT and category not in categories():
            return False
        fields["category"] = category
    if memo is not None:
        fields["memo"] = memo.strip()[:2000]
    if tags is not None:
        fields["tags"] = _merge_tags(
            "", [t.lstrip("#") for t in tags.replace(",", " ").split()
                 if t.lstrip("#")])
    if important is not None:
        fields["important"] = 1 if important else 0
    if not fields or not get(link_id):
        return False
    set_fields(link_id, **fields)
    return True


def delete(link_id: int) -> bool:
    row = get(link_id)
    if not row:
        return False
    with _conn() as c:
        c.execute("DELETE FROM links WHERE id=?", (link_id,))
    f = snap_path(row)
    if f:
        try:
            f.unlink(missing_ok=True)
        except OSError:
            log.warning("bookmark snapshot unlink failed: %s", f)
    return True


def snap_path(row: dict) -> Path | None:
    """Absolute path of a link's text/PDF copy, or None. The stored name
    is re-validated so a tampered DB value can't point outside SNAP_DIR."""
    name = (row or {}).get("snap_file") or ""
    if not re.fullmatch(r"\d+\.(md|pdf)|files/\d+(\.[A-Za-z0-9]{1,10})?",
                        name):
        return None
    return SNAP_DIR / name


def add_file(file_uid: str, file_name: str, *, size: int = 0,
             memo: str = "", chat_id: str = "", msg_id: int = 0,
             tg_link: str = "") -> tuple[dict, bool]:
    """A file posted to the 🔖 channel. Identity is Telegram's
    file_unique_id, so the same file posted twice is one row. The caller
    writes the copy itself (set_fields snap_file=files/<id>.<ext>);
    archive.org does not apply to a file (archive_state='none')."""
    key = "tgfile:" + file_uid
    name = Path(file_name or "").name or file_uid
    with _conn() as c:
        row = c.execute("SELECT * FROM links WHERE url_key=?", (key,)).fetchone()
        if row:
            new_memo = row["memo"] or ""
            if memo and memo not in new_memo:
                new_memo = (new_memo + "\n" + memo).strip()
                c.execute("UPDATE links SET memo=? WHERE id=?",
                          (new_memo, row["id"]))
            out = dict(row)
            out["memo"] = new_memo
            return out, False
        cur = c.execute(
            "INSERT INTO links (url, url_key, title, kind, memo, category, "
            "created, chat_id, msg_id, archive_state, file_name, file_size, "
            "tg_link) VALUES (?,?,?,?,?,?,?,?,?,'none',?,?,?)",
            (tg_link or key, key, name[:300], file_kind(name), memo, UNCAT,
             _now(), str(chat_id or ""), int(msg_id or 0), name,
             int(size or 0), tg_link))
        row = c.execute("SELECT * FROM links WHERE id=?",
                        (cur.lastrowid,)).fetchone()
        return dict(row), True


def needs_work(limit: int = 20) -> list[dict]:
    """Links whose archive.org copy or text copy is still missing, oldest
    first, under the attempt cap."""
    with _conn() as c:
        rows = c.execute(
            "SELECT * FROM links WHERE attempts < ? "
            "AND url_key NOT LIKE 'tgfile:%' AND "
            "(archive_state IN ('pending','fail') OR "
            " snap_state IN ('pending','fail')) "
            "ORDER BY id LIMIT ?", (MAX_ATTEMPTS, limit)).fetchall()
        return [dict(r) for r in rows]


def by_reply(chat_id: str, reply_id: int) -> list[dict]:
    """Links listed in one bot reply (one post can carry several URLs)."""
    with _conn() as c:
        return [dict(r) for r in c.execute(
            "SELECT * FROM links WHERE chat_id=? AND reply_id=? ORDER BY id",
            (str(chat_id), int(reply_id)))]


def recent(limit: int = 15) -> list[dict]:
    cut = since()
    with _conn() as c:
        return [dict(r) for r in c.execute(
            "SELECT * FROM links WHERE created >= ? ORDER BY id DESC LIMIT ?",
            (cut, limit))]


def stats() -> dict:
    cut = since()
    with _conn() as c:
        n = c.execute("SELECT COUNT(*) FROM links WHERE created >= ?",
                      (cut,)).fetchone()[0]
        a = c.execute("SELECT COUNT(*) FROM links WHERE archive_state='ok' "
                      "AND created >= ?", (cut,)).fetchone()[0]
        s = c.execute("SELECT COUNT(*) FROM links WHERE snap_state='ok' "
                      "AND created >= ?", (cut,)).fetchone()[0]
    return {"links": n, "archived": a, "snapped": s}


# --------------------------------------------------------- categories ---

def categories() -> list[str]:
    with _conn() as c:
        return [r[0] for r in c.execute(
            "SELECT name FROM cats ORDER BY ord, rowid")]


def category_counts() -> list[dict]:
    """[{name, count}] for 미분류 + every owner category, in display order."""
    with _conn() as c:
        n = dict(c.execute(
            "SELECT category, COUNT(*) FROM links WHERE created >= "
            "COALESCE((SELECT v FROM settings WHERE k='since'), '') "
            "GROUP BY category").fetchall())
        names = [r[0] for r in c.execute(
            "SELECT name FROM cats ORDER BY ord, rowid")]
    return ([{"name": UNCAT, "count": n.get(UNCAT, 0) + n.get("", 0)
              + n.get(None, 0)}]
            + [{"name": x, "count": n.get(x, 0)} for x in names])


def _clean_cat(name: str) -> str:
    name = re.sub(r"\s+", " ", (name or "").strip().lstrip("#"))[:20]
    return "" if name == UNCAT else name


def add_category(name: str) -> str | None:
    """Returns an error message, or None on success."""
    name = _clean_cat(name)
    if not name:
        return "이름이 비었거나 '미분류'야"
    with _conn() as c:
        if c.execute("SELECT 1 FROM cats WHERE name=?", (name,)).fetchone():
            return "이미 있는 카테고리야"
        if c.execute("SELECT COUNT(*) FROM cats").fetchone()[0] >= _CAT_MAX:
            return f"카테고리는 {_CAT_MAX}개까지"
        top = c.execute("SELECT COALESCE(MAX(ord),0) FROM cats").fetchone()[0]
        c.execute("INSERT INTO cats (name, ord) VALUES (?,?)", (name, top + 1))
    return None


def rename_category(old: str, new: str) -> str | None:
    new = _clean_cat(new)
    if not new:
        return "새 이름이 비었거나 '미분류'야"
    with _conn() as c:
        if not c.execute("SELECT 1 FROM cats WHERE name=?", (old,)).fetchone():
            return "없는 카테고리야"
        if c.execute("SELECT 1 FROM cats WHERE name=?", (new,)).fetchone():
            return "그 이름은 이미 있어"
        c.execute("UPDATE cats SET name=? WHERE name=?", (new, old))
        c.execute("UPDATE links SET category=? WHERE category=?", (new, old))
    return None


def delete_category(name: str) -> str | None:
    """Drop a category; its links move to 미분류 (links are never deleted)."""
    with _conn() as c:
        if not c.execute("SELECT 1 FROM cats WHERE name=?", (name,)).fetchone():
            return "없는 카테고리야"
        c.execute("DELETE FROM cats WHERE name=?", (name,))
        c.execute("UPDATE links SET category=? WHERE category=?",
                  (UNCAT, name))
    return None


# ------------------------------------------------------ channel binding ---

def bound_channel() -> str | None:
    """The 🔖 channel id. `.env LINKS_CHANNEL_ID` wins; otherwise the id
    saved by the owner-confirmed /links_bind flow."""
    env = (os.getenv("LINKS_CHANNEL_ID", "") or "").strip()
    if env:
        return env
    for p in (_BIND_FILE, _BIND_FILE.with_suffix(".json.bak")):
        try:
            cid = str(json.loads(p.read_text(encoding="utf-8")).get("chat_id")
                      or "").strip()
            if cid:
                return cid
        except (OSError, ValueError, AttributeError):
            continue
    return None


def bind_channel(chat_id: str, title: str = "") -> None:
    """Atomic write (tmp → fsync → rename) + .bak of the previous value."""
    payload = json.dumps({"chat_id": str(chat_id), "title": title,
                          "bound_at": _now()}, ensure_ascii=False)
    if _BIND_FILE.exists():
        try:
            _BIND_FILE.with_suffix(".json.bak").write_text(
                _BIND_FILE.read_text(encoding="utf-8"), encoding="utf-8")
        except OSError:
            pass
    tmp = _BIND_FILE.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(payload)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, _BIND_FILE)


# ----------------------------------------------------- merged search ---

def _matcher(q: str):
    """Every whitespace token must match. ASCII tokens match at a word
    START only, so "SEA" finds "Sea Limited" / "Sea-Limited-SE" but not
    "research"; Korean tokens match anywhere (no word boundaries there)."""
    toks = [t.lstrip("#").lower() for t in (q or "").split() if t.lstrip("#")]
    pats = []
    for t in toks:
        if re.fullmatch(r"[a-z0-9.&\-]+", t):
            pats.append(re.compile(r"(?<![a-z0-9])" + re.escape(t)))
        else:
            pats.append(re.compile(re.escape(t)))

    def ok(hay: str) -> bool:
        h = (hay or "").lower()
        return all(p.search(h) for p in pats)
    return toks, ok


def _like_clause(cols: list[str], toks: list[str]) -> tuple[str, list]:
    """SQL prefilter: each token LIKE-matches at least one column. The
    Python matcher then applies the word-start rule exactly."""
    if not toks:
        return "", []
    parts, args = [], []
    for t in toks:
        parts.append("(" + " OR ".join(f"{c} LIKE ?" for c in cols) + ")")
        args.extend([f"%{t}%"] * len(cols))
    return " AND " + " AND ".join(parts), args


def _learned_item(ref: str, item: dict) -> tuple[str, dict]:
    """(dedup key, item) for a notes/RAG source: an http URL, or a bare
    file name whose raw copy may still sit in data/files (RAG copies are
    pruned after FILES_RETENTION_DAYS — then there is nothing to open)."""
    if ref.startswith(("http://", "https://")):
        item.update(url=ref, sub=ref, open=ref, kind=kind_of(ref))
        return url_key(ref), item
    from urllib.parse import quote
    has = learned_file(ref) is not None
    item.update(url="", sub=ref, kind=file_kind(ref),
                open=f"learned?name={quote(Path(ref).name)}" if has else "")
    return "file:" + Path(ref).name.lower(), item


def search_all(q: str = "", *, src: str = "all", kind: str = "",
               category: str = "", important_only: bool = False,
               offset: int = 0,
               limit: int = 100) -> dict:
    """One list over 🔖 links + 학습노트 + RAG, deduped by url_key.

    Returns {"items": [...], "total": N, "has_more": bool,
    "counts": {"bm": a, "note": b, "rag": c}}. With no query, `total`
    sums the three sources and can over-count pages present in several
    of them (the UI labels it 약)."""
    toks, ok = _matcher(q)
    offset = max(0, int(offset))
    limit = max(1, min(500, int(limit)))
    # Without a query each source only needs its newest offset+limit rows
    # (merged by date afterwards); with one, filtering happens in Python
    # so pull a generous candidate set.
    cap = 3000 if (toks or kind) else offset + limit + 50
    want = {"bm", "note", "rag"} if src in ("", "all") else {src}
    if category:
        # Categories belong to 🔖 links only — notes have their own
        # buckets and RAG documents none.
        want &= {"bm"}
    merged: dict[str, dict] = {}
    counts = {"bm": 0, "note": 0, "rag": 0}
    try:
        cut = since()
    except sqlite3.Error:
        cut = ""

    def _put(key: str, item: dict, which: str) -> None:
        cur = merged.get(key)
        if cur is None:
            item["srcs"] = [which]
            merged[key] = item
            return
        if which not in cur["srcs"]:
            cur["srcs"].append(which)
        for f in ("note_id", "doc_id", "category", "bm", "open", "tg"):
            if item.get(f) and not cur.get(f):
                cur[f] = item[f]
        # A saved link's own title wins; an empty one is filled from
        # whichever source knows the page.
        if (which == "bm" and item["title"]) or not cur["title"]:
            cur["title"] = item["title"] or cur["title"]
        cur["date"] = max(cur["date"], item["date"])

    # 🔖 saved links
    if "bm" in want:
        try:
            with _conn() as c:
                w, a = _like_clause(["title", "url", "tags", "memo"], toks)
                extra, ea = "", []
                if cut:
                    extra += " AND created >= ?"
                    ea.append(cut)
                if important_only:
                    extra += " AND important=1"
                if category:
                    extra += " AND category=?"
                    ea.append(category)
                w += extra
                a += ea
                if not toks:
                    counts["bm"] = c.execute(
                        "SELECT COUNT(*) FROM links WHERE 1=1" + extra, ea
                    ).fetchone()[0]
                rows = c.execute(
                    f"SELECT * FROM links WHERE 1=1{w} "
                    f"ORDER BY created DESC LIMIT ?", a + [cap]).fetchall()
            for r in rows:
                r = dict(r)
                if toks and not ok(" ".join((r["title"], r["url"], r["tags"],
                                             r["memo"]))):
                    continue
                is_file = r["url_key"].startswith("tgfile:")
                has_copy = bool(snap_path(r) and snap_path(r).exists())
                _put(r["url_key"], {
                    "url": "" if is_file else r["url"],
                    "title": r["title"] or "",
                    "kind": r["kind"] or kind_of(r["url"]),
                    "sub": r["file_name"] if is_file else r["url"],
                    "open": (f"snap/{r['id']}" if has_copy else "")
                    if is_file else r["url"],
                    "tg": r["tg_link"] or "",
                    "date": _kst(r["created"] or "", False),
                    "note_id": "", "doc_id": "",
                    "category": r["category"] or UNCAT,
                    "bm": {k: r[k] for k in (
                        "id", "tags", "memo", "important", "archive_url",
                        "archive_state", "snap_state", "snap_len",
                        "snap_file", "file_size")}
                    | {"snap": has_copy, "is_file": is_file},
                }, "bm")
        except sqlite3.Error:
            log.exception("bookmarks: links query failed")

    # 📝 study notes (read-only) — skipped when the user asked for ★ only
    if "note" in want and not important_only and _NOTES_DB.exists():
        try:
            with _ro(_NOTES_DB) as c:
                w, a = _like_clause(["title", "source_ref", "category"], toks)
                # http sources, plus uploaded files (source_ref = the bare
                # file name; text/photo/voice refs carry a "kind:" prefix).
                base = ("FROM notes WHERE (source_ref LIKE 'http://%' OR "
                        "source_ref LIKE 'https://%' OR (source_ref NOT LIKE "
                        "'%:%' AND source_ref LIKE '%_._%'))")
                ba: list = []
                if cut:
                    base += " AND created >= ?"
                    ba.append(cut)
                a = ba + a
                if not toks:
                    counts["note"] = c.execute(
                        "SELECT COUNT(*) " + base, ba).fetchone()[0]
                rows = c.execute(
                    f"SELECT id, title, source_ref, category, updated "
                    f"{base}{w} ORDER BY updated DESC LIMIT ?",
                    a + [cap]).fetchall()
            for r in rows:
                if toks and not ok(" ".join((r["title"] or "",
                                             r["source_ref"] or "",
                                             r["category"] or ""))):
                    continue
                ref = (r["source_ref"] or "").strip()
                item = {"title": r["title"] or ref,
                        "date": _kst(r["updated"] or "", False),
                        "note_id": r["id"],
                        "doc_id": "", "category": "", "bm": None, "tg": ""}
                _put(*_learned_item(ref, item), "note")
        except sqlite3.Error:
            log.exception("bookmarks: notes query failed")

    # 🧠 RAG documents (read-only)
    if "rag" in want and not important_only and _META_DB.exists():
        try:
            with _ro(_META_DB) as c:
                w, a = _like_clause(["title", "source"], toks)
                # http sources, plus files sent to the bot (source =
                # "tg-doc:<file_unique_id>:<file name>").
                base = ("FROM documents WHERE (source LIKE 'http://%' OR "
                        "source LIKE 'https://%' OR source LIKE 'tg-doc:%')")
                ba = []
                if cut:
                    # meta.db stores naive UTC — compare in its own format.
                    base += " AND ingested_at >= ?"
                    ba.append(datetime.fromisoformat(cut).astimezone(
                        timezone.utc).replace(tzinfo=None).isoformat())
                a = ba + a
                if not toks:
                    counts["rag"] = c.execute(
                        "SELECT COUNT(*) " + base, ba).fetchone()[0]
                rows = c.execute(
                    f"SELECT id, title, source, ingested_at "
                    f"{base}{w} ORDER BY ingested_at DESC LIMIT ?",
                    a + [cap]).fetchall()
            for r in rows:
                if toks and not ok(" ".join((r["title"] or "",
                                             r["source"] or ""))):
                    continue
                src_ = (r["source"] or "").strip()
                if src_.startswith("tg-doc:"):
                    src_ = src_.split(":", 2)[-1]
                item = {"title": r["title"] or src_,
                        "date": _kst(r["ingested_at"] or "", True),
                        "note_id": "",
                        "doc_id": r["id"], "category": "", "bm": None,
                        "tg": ""}
                _put(*_learned_item(src_, item), "rag")
        except sqlite3.Error:
            log.exception("bookmarks: meta query failed")

    items = list(merged.values())
    for i in items:
        i["title"] = i["title"] or i["sub"] or i["url"]
    if kind:
        items = [i for i in items if i["kind"] == kind]
    # All dates were normalised to KST ISO above, so they sort as strings.
    items.sort(key=lambda i: i["date"] or "", reverse=True)
    if toks or kind:
        total = len(items)
        counts = {"bm": 0, "note": 0, "rag": 0}
        for i in items:
            for s in i["srcs"]:
                counts[s] += 1
    else:
        total = sum(counts.values())
    page = items[offset:offset + limit]
    # `total` can over-count (no query → per-source sums, duplicates
    # included), so "more" is decided from what was actually fetched:
    # leftover merged rows, or a source holding more rows than its cap.
    has_more = (len(items) > offset + len(page)
                or (not (toks or kind) and any(n > cap for n in
                                               counts.values())))
    try:
        cats = category_counts()
    except sqlite3.Error:
        cats = []
    return {"items": page, "total": total, "has_more": has_more,
            "counts": counts, "cats": cats}
