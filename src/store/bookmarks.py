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
  reply_chat TEXT DEFAULT '',
  file_name TEXT DEFAULT '',
  file_size INTEGER DEFAULT 0,
  tg_link TEXT DEFAULT '',
  body TEXT DEFAULT ''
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
            for col, ddl in (("reply_chat", "TEXT DEFAULT ''"),
                             ("file_name", "TEXT DEFAULT ''"),
                             ("file_size", "INTEGER DEFAULT 0"),
                             ("tg_link", "TEXT DEFAULT ''"),
                             ("body", "TEXT DEFAULT ''")):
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
    r"^(utm_\w+|fbclid|gclid|igshid|si|feature|ref|ref_src)$", re.I)
# X/Twitter share params. Stripping s/t on EVERY host merged different
# pages — forum `viewtopic.php?t=123` vs `?t=456`, search `/?s=a` vs `?s=b`
# — into one url_key, so the second link was never saved.
_X_SHARE_PARAMS = re.compile(r"^(s|t)$", re.I)
_X_HOSTS = ("x.com", "twitter.com", "mobile.twitter.com", "mobile.x.com")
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
    is_x = host in _X_HOSTS
    q = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
         if not _TRACKING_PARAMS.match(k)
         and not (is_x and _X_SHARE_PARAMS.match(k))]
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
    "text": "✍ 글",
}
_IMG_EXT = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".bmp"}


# Titles a page returns before its JavaScript runs (or from a bot wall)
# — the site's generic shell, not the page. A Notion page served without
# JS is "Notion | Where teams and agents work together" for EVERY page
# (seen 2026-12-06); the text copy then finds the real one.
_GENERIC_TITLE_RE = re.compile(
    r"^\s*(notion|evernote|youtube|x|twitter|instagram|facebook|linkedin|"
    r"medium|substack|naver blog|네이버 블로그)\s*([|·:\-–—].*)?$"
    r"|^\s*(just a moment|attention required|access denied|loading|"
    r"please wait|redirecting|로그인|sign in)\b",
    re.I)


def is_generic_title(title: str) -> bool:
    t = (title or "").strip()
    return not t or bool(_GENERIC_TITLE_RE.search(t))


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
    lines = []
    for ln in memo.splitlines():
        rest = re.sub(r"[ \t]+", " ", _TAG_RE.sub(" ", ln)).strip()
        # A tag line's one-character leftover ("#디케이 님" → "님", the
        # Naver blog quote-share header) is not a memo.
        if len(rest) <= 1 and rest != ln.strip():
            continue
        lines.append(rest)
    memo = "\n".join(ln for ln in lines if ln)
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
        tg_link: str = "", created: str = "") -> tuple[dict, bool]:
    """Insert, or merge tags/memo into the existing row for the same page.
    `created` = when the owner posted it (KST ISO); defaults to now.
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
             memo, cat, created or _now(), str(chat_id or ""),
             int(msg_id or 0),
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
               "attempts", "reply_id", "reply_chat", "kind"}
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
             tg_link: str = "", created: str = "") -> tuple[dict, bool]:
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
             created or _now(), str(chat_id or ""), int(msg_id or 0), name,
             int(size or 0), tg_link))
        row = c.execute("SELECT * FROM links WHERE id=?",
                        (cur.lastrowid,)).fetchone()
        return dict(row), True


def is_text(row: dict) -> bool:
    """A text-only post (no link, no file) kept as itself."""
    return (row.get("url_key") or "").startswith("tgtext:")


def _text_title(text: str) -> str:
    """First non-empty line, minus markdown/bullet lead-ins — the owner
    writes the title on top (2026-12-14: 「27년 투자를 대하는 나의 태도」)."""
    for ln in (text or "").splitlines():
        t = re.sub(r"^[\s#>*\-•·]+", "", ln).strip().strip("*_").strip()
        if t:
            return t[:120]
    return "글"


def add_text(text: str, *, tags: list[str] | None = None, chat_id: str = "",
             msg_id: int = 0, tg_link: str = "",
             created: str = "") -> tuple[dict, bool]:
    """A post with no link and no file (owner request 2026-12-14): the
    text itself is the original. Title = its first line; full text in
    `body` (searchable) and in SNAP_DIR/<id>.md (the 📄 page). Identity
    = a hash of the text, so posting the same text twice is one row.
    No archive.org, no copy job (archive_state='none', snap_state='ok')."""
    import hashlib
    body = (text or "").strip()
    norm = re.sub(r"\s+", " ", body)
    key = "tgtext:" + hashlib.sha1(norm.encode("utf-8")).hexdigest()[:20]
    with _conn() as c:
        row = c.execute("SELECT * FROM links WHERE url_key=?", (key,)).fetchone()
        if row:
            return dict(row), False
        own = {r[0] for r in c.execute("SELECT name FROM cats")}
        cat = next((t for t in (tags or []) if t in own), UNCAT)
        cur = c.execute(
            "INSERT INTO links (url, url_key, title, kind, tags, category, "
            "created, chat_id, msg_id, archive_state, snap_state, tg_link, "
            "body) VALUES (?,?,?,?,?,?,?,?,?,'none','pending',?,?)",
            (tg_link or key, key, _text_title(body), "text",
             _merge_tags("", tags or []), cat, created or _now(),
             str(chat_id or ""), int(msg_id or 0), tg_link, body))
        lid = cur.lastrowid
    # The .md copy is what /links/snap/<id> renders; written outside the
    # transaction. A failed write leaves snap_state 'pending' — the text is
    # still in `body`, so nothing is lost.
    try:
        SNAP_DIR.mkdir(parents=True, exist_ok=True)
        tmp = SNAP_DIR / f"{lid}.md.tmp"
        tmp.write_text(body + "\n", encoding="utf-8")
        os.replace(tmp, SNAP_DIR / f"{lid}.md")
        set_fields(lid, snap_file=f"{lid}.md", snap_len=len(body),
                   snap_state="ok")
    except OSError:
        log.exception("bookmark text copy write failed for #%s", lid)
    return get(lid) or {}, True


def needs_work(limit: int = 20) -> list[dict]:
    """Links whose archive.org copy or text copy is still missing, oldest
    first, under the attempt cap."""
    with _conn() as c:
        rows = c.execute(
            "SELECT * FROM links WHERE attempts < ? "
            "AND url_key NOT LIKE 'tgfile:%' "
            "AND url_key NOT LIKE 'tgtext:%' AND "
            "(archive_state IN ('pending','fail') OR "
            " snap_state IN ('pending','fail')) "
            "ORDER BY id LIMIT ?", (MAX_ATTEMPTS, limit)).fetchall()
        return [dict(r) for r in rows]


def by_reply(reply_chat: str, reply_id: int) -> list[dict]:
    """Links listed in one bot message (one post can carry several URLs).
    reply_chat is where that message lives: the owner's DM since
    2026-12-06; '' on older rows, whose reply sat in the channel itself
    (chat_id)."""
    with _conn() as c:
        return [dict(r) for r in c.execute(
            "SELECT * FROM links WHERE reply_id=? AND "
            "(reply_chat=? OR (reply_chat='' AND chat_id=?)) ORDER BY id",
            (int(reply_id), str(reply_chat), str(reply_chat)))]


def recent(limit: int = 15) -> list[dict]:
    cut = since()
    with _conn() as c:
        return [dict(r) for r in c.execute(
            "SELECT * FROM links WHERE created >= ? "
            "ORDER BY created DESC, msg_id DESC, id DESC LIMIT ?",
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


# The learned side (notes + RAG) is only used to LINK a saved item to its
# note / RAG copy — never listed on its own (owner, 2026-12-06: "링크채널에만
# 올리면 링크채널에만, 같이 올리면 연결"). Only the saved items' own keys are
# looked up ("wanted"). The first version built a map of EVERY learned
# source: on the live meta.db (193,813 documents) that read the whole
# table, summaries included, and the 200 MB dashboard container was killed
# mid-build, so the Links page sat on "불러오는 중…" (2026-12-06). Now the
# RAG side streams (rowid, source) from idx_docs_source alone — no summary
# pages — and runs url_key only on rows whose host a saved item uses.
_LEARNED_CACHE: dict = {"sig": None, "map": {}}


def _learned_key(ref: str) -> str:
    """Dedup key for a notes source_ref / RAG source: an http URL's
    url_key, or "file:<name>" for an uploaded file (RAG: tg-doc:<uid>:<name>)."""
    ref = (ref or "").strip()
    if ref.startswith(("http://", "https://")):
        return url_key(ref)
    if ref.startswith("tg-doc:"):
        ref = ref.split(":", 2)[-1]
    elif ":" in ref or "." not in ref:
        return ""                    # text / photo / voice refs, no file
    return "file:" + Path(ref).name.lower()


def _quick_host(src: str) -> str:
    """Cheap prefilter host for an http source, folded the way url_key
    folds it (www. / m.blog.naver.com). Only decides whether url_key is
    worth running; the final match is always url_key equality."""
    h = src.split("://", 1)[-1].split("/", 1)[0]
    h = h.split("?", 1)[0].split("#", 1)[0].lower()
    if h.startswith("www."):
        h = h[4:]
    if h == "m.blog.naver.com":
        h = h[2:]
    return h


def _learned_map(wanted: set[str]) -> dict:
    """key → {"note_id", "doc_id", "file"} for the keys in `wanted` only;
    the newest match wins."""
    wanted = {k for k in wanted if k}
    if not wanted:
        return {}
    sig = [frozenset(wanted)]
    try:
        if _NOTES_DB.exists():
            with _ro(_NOTES_DB) as c:
                sig.append(tuple(c.execute(
                    "SELECT COUNT(*), MAX(updated) FROM notes").fetchone()))
        if _META_DB.exists():
            with _ro(_META_DB) as c:
                sig.append(tuple(c.execute(
                    "SELECT COUNT(*), MAX(ingested_at) FROM documents"
                ).fetchone()))
    except sqlite3.Error:
        log.exception("bookmarks: learned signature failed")
        return _LEARNED_CACHE["map"]
    if sig == _LEARNED_CACHE["sig"]:
        return _LEARNED_CACHE["map"]
    hosts = {k.split("/", 1)[0].split("?", 1)[0] for k in wanted
             if not k.startswith(("file:", "youtube:"))}
    want_yt = any(k.startswith("youtube:") for k in wanted)
    m: dict = {}
    try:
        if _META_DB.exists():
            hits: dict[int, tuple[str, str]] = {}    # rowid → (key, source)
            with _ro(_META_DB) as c:
                # Two source ranges = two covering scans of idx_docs_source
                # (rowid + source live in the index). LIKE 'http%' could not
                # use it (case-insensitive) and read every table page.
                for lo, hi in (("http", "httq"), ("tg-doc:", "tg-doc;")):
                    for rid, src in c.execute(
                            "SELECT rowid, source FROM documents "
                            "WHERE source >= ? AND source < ?", (lo, hi)):
                        if lo == "http":
                            if not (_quick_host(src) in hosts
                                    or (want_yt and "youtu" in src)):
                                continue
                        k = _learned_key(src)
                        if k in wanted:
                            hits[rid] = (k, src)
                ids = list(hits)
                rows = []
                for i in range(0, len(ids), 500):
                    part = ids[i:i + 500]
                    rows += c.execute(
                        "SELECT rowid, id, ingested_at FROM documents "
                        "WHERE rowid IN (%s)" % ",".join("?" * len(part)),
                        part).fetchall()
            for rid, doc_id, _ts in sorted(rows, key=lambda r: (r[2] or "", r[0])):
                k, src = hits[rid]
                e = m.setdefault(k, {})
                e["doc_id"] = doc_id
                if k.startswith("file:"):
                    e["file"] = src.split(":", 2)[-1]
        if _NOTES_DB.exists():
            with _ro(_NOTES_DB) as c:
                for r in c.execute("SELECT id, source_ref FROM notes "
                                   "ORDER BY updated"):
                    k = _learned_key(r["source_ref"])
                    if k in wanted:
                        e = m.setdefault(k, {})
                        e["note_id"] = r["id"]
                        if k.startswith("file:"):
                            e["file"] = r["source_ref"]
    except sqlite3.Error:
        log.exception("bookmarks: learned map failed")
        return _LEARNED_CACHE["map"]
    _LEARNED_CACHE.update(sig=sig, map=m)
    return m


def _row_learned_key(r: dict) -> str:
    """The key a saved 🔖 row is looked up under in _learned_map."""
    if (r["url_key"] or "").startswith("tgfile:"):
        return "file:" + Path(r["file_name"] or "").name.lower()
    return r["url_key"]


def search_all(q: str = "", *, src: str = "all", kind: str = "",
               category: str = "", important_only: bool = False,
               offset: int = 0, limit: int = 100) -> dict:
    """The Links page / /links list: 🔖 saved items ONLY, each linked to
    its 학습노트 / RAG copy when the same page or file was also sent there
    (srcs gains "note"/"rag"). src="note"/"rag" narrows to saved items
    that ARE also in notes / RAG.

    Returns {"items", "total", "has_more", "counts": {bm, note, rag},
    "cats"} — counts.note/rag = saved items also in notes / RAG."""
    toks, ok = _matcher(q)
    offset = max(0, int(offset))
    limit = max(1, min(500, int(limit)))
    try:
        cut = since()
    except sqlite3.Error:
        cut = ""
    w, a = _like_clause(["title", "url", "tags", "memo", "file_name", "body"],
                        toks)
    if cut:
        w += " AND created >= ?"
        a.append(cut)
    if important_only:
        w += " AND important=1"
    if category:
        w += " AND category=?"
        a.append(category)
    try:
        with _conn() as c:
            rows = [dict(r) for r in c.execute(
                f"SELECT * FROM links WHERE 1=1{w} "
                # Post order: created is the post time (Telegram's own
                # date), msg_id breaks same-second ties.
                "ORDER BY created DESC, msg_id DESC, id DESC", a)]
    except sqlite3.Error:
        log.exception("bookmarks: links query failed")
        rows = []
    learned = _learned_map({_row_learned_key(r) for r in rows})
    items, counts = [], {"bm": 0, "note": 0, "rag": 0}
    for r in rows:
        if toks and not ok(" ".join((r["title"] or "", r["url"] or "",
                                     r["tags"] or "", r["memo"] or "",
                                     r["file_name"] or "",
                                     r["body"] or ""))):
            continue
        is_file = r["url_key"].startswith("tgfile:")
        text_row = is_text(r)
        kind_ = r["kind"] or kind_of(r["url"])
        if kind and kind_ != kind:
            continue
        hit = learned.get(_row_learned_key(r), {})
        srcs = ["bm"] + (["note"] if hit.get("note_id") else []) \
            + (["rag"] if hit.get("doc_id") else [])
        counts["bm"] += 1
        counts["note"] += "note" in srcs
        counts["rag"] += "rag" in srcs
        if src in ("note", "rag") and src not in srcs:
            continue
        copy = snap_path(r)
        has_copy = bool(copy and copy.exists())
        if text_row:
            opener = f"snap/{r['id']}" if has_copy else ""
        elif is_file:
            opener = f"snap/{r['id']}" if has_copy else ""
            if not opener and hit.get("file") and learned_file(hit["file"]):
                from urllib.parse import quote
                opener = f"learned?name={quote(Path(hit['file']).name)}"
        else:
            opener = r["url"]
        if text_row:
            rest = (r["body"] or "").split("\n", 1)
            sub = re.sub(r"\s+", " ", rest[1] if len(rest) > 1 else "")
            sub = sub.strip()[:160]
        else:
            sub = r["file_name"] if is_file else r["url"]
        items.append({
            "url": "" if (is_file or text_row) else r["url"],
            "title": r["title"] or (r["file_name"] if is_file else r["url"]),
            "kind": kind_, "sub": sub,
            "open": opener, "tg": r["tg_link"] or "",
            "date": _kst(r["created"] or "", False),
            "note_id": hit.get("note_id", ""), "doc_id": hit.get("doc_id", ""),
            "category": r["category"] or UNCAT, "srcs": srcs,
            "bm": {k: r[k] for k in (
                "id", "tags", "memo", "important", "archive_url",
                "archive_state", "snap_state", "snap_len", "snap_file",
                "file_size")} | {"snap": has_copy, "is_file": is_file,
                                 "is_text": text_row},
        })
    total = len(items)
    page = items[offset:offset + limit]
    try:
        cats = category_counts()
    except sqlite3.Error:
        cats = []
    return {"items": page, "total": total,
            "has_more": offset + len(page) < total, "counts": counts,
            "cats": cats}
