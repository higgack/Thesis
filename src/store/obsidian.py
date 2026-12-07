import asyncio
import json
import logging
import os
import re
import subprocess
import time
from datetime import date
from pathlib import Path

from .. import config

log = logging.getLogger(__name__)

_VAULT: Path | None = (
    Path(config.OBSIDIAN_VAULT_PATH).resolve() if config.OBSIDIAN_VAULT_PATH else None
)
_REMOTE = config.OBSIDIAN_GIT_REMOTE
_GIT_LOCK = asyncio.Lock()
# Background sync task refs (prevent GC of fire-and-forget tasks).
_BG_SYNC_TASKS: set = set()
# Push circuit breaker: after a failed/hung push, skip pushes until this
# epoch so a broken/unreachable remote can't make every ingested note
# pay the push timeout. Commits still land locally; a later successful
# push ships the whole backlog at once.
_PUSH_DISABLED_UNTIL = 0.0
_PUSH_BACKOFF_SEC = 600

_FOLDERS = {
    "url": "Web",
    "pdf": "Papers",
    "youtube": "YouTube",
    "text": "Notes",
    "paper": "Papers",
}
# Characters Obsidian can't keep in a file name or that break a
# [[wikilink]] (help.obsidian.md/links; obsidianmd/obsidian-skills,
# obsidian-markdown). Only these are stripped — the old allow-list
# `[^\w가-힣\- ]` also dropped . , ( ) & ' etc., so the file name stopped
# matching the title and the wiki's `— 출처: [[제목]]` links (wiki.py)
# never resolved in Obsidian, which links by FILE NAME, not by title.
_UNSAFE = re.compile(r'[\\/:*?"<>|#^\[\]\x00-\x1f]+')
# Linux caps a file name at 255 BYTES. 80 Korean chars were 240 bytes,
# and "-<id6>.md.<pid>.tmp" pushed that past the cap (ENAMETOOLONG).
_NAME_MAX_BYTES = 180


def enabled() -> bool:
    return _VAULT is not None


def init() -> None:
    if not enabled():
        return
    _VAULT.mkdir(parents=True, exist_ok=True)
    if _REMOTE and not (_VAULT / ".git").exists():
        try:
            _git("clone", _REMOTE, str(_VAULT), cwd=None)
        except Exception:
            log.warning("git clone failed; initializing empty repo")
            _git("init", cwd=_VAULT)
            _git("remote", "add", "origin", _REMOTE)
    if (_VAULT / ".git").exists():
        _git("config", "user.name", "second-brain-bot")
        _git("config", "user.email", "bot@local")


def _git(*args: str, cwd: Path | None = None,
         timeout: int = 60) -> subprocess.CompletedProcess:
    where = cwd if cwd is not None else _VAULT
    return subprocess.run(
        ["git", *args],
        cwd=str(where) if where else None,
        check=True,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def _slug(s: str) -> str:
    s = _UNSAFE.sub(" ", s)
    s = re.sub(r"\s+", " ", s).lstrip(". ").rstrip()  # no hidden file
    b = s.encode("utf-8")[:_NAME_MAX_BYTES]
    s = b.decode("utf-8", "ignore").strip()
    return s or "untitled"


# ── Wiki source links → real file names (2026-12-07) ─────────────────
# Obsidian resolves [[X]] by FILE NAME. Wiki pages cite sources as
# [[<doc title>]], but a note's file name is _slug(title) — and before
# ab579df _old_slug(title), which blanked . , ( ) & etc. Live count that
# day: 10,942 of 16,014 wiki links resolved to no file, 9,095 of them to
# a note that exists under a different name. fix_wikilinks() rewrites
# such a link to Obsidian's alias form [[<file name>|<title>]], so the
# page still reads the same. Links it can't place are left untouched.
_LINK_FOLDERS = ("Web", "Papers", "YouTube", "Notes", "Misc", "Wiki")
_WIKILINK_RE = re.compile(r"(?<!!)\[\[([^\[\]\n]+?)\]\]")
_OLD_SAFE = re.compile(r"[^\w가-힣\- ]+")


def _old_slug(s: str) -> str:
    """File-name rule before ab579df, kept byte-for-byte so existing
    notes can still be found by title."""
    s = _OLD_SAFE.sub(" ", s).strip()
    s = re.sub(r"\s+", " ", s)
    return s[:80] or "untitled"


def _stem_exists(stem: str) -> bool:
    if not stem or "/" in stem or "\\" in stem or stem.startswith("."):
        return False
    # A [[...]] text past the 255-byte file-name limit can't be a file, and
    # is_file() raises ENAMETOOLONG on it instead of returning False — that
    # failed the whole page (TSMC.md, 사우디 아람코.md on 2026-12-07).
    if len(stem.encode("utf-8")) + 3 > 255:
        return False
    base = _VAULT / "SecondBrain"
    try:
        return any((base / f / f"{stem}.md").is_file() for f in _LINK_FOLDERS)
    except OSError:
        return False


def _meta_note_path(title: str) -> str | None:
    try:
        from . import meta
        return meta.obsidian_path_for_title(title)
    except Exception:
        log.debug("meta title lookup failed", exc_info=True)
        return None


def _resolve_stem(title: str, lookup) -> str | None:
    rel = lookup(title) if lookup else None
    if rel:
        p = _VAULT / rel
        if p.is_file() and p.resolve().is_relative_to(_VAULT):
            return p.stem
    for cand in (_slug(title), _old_slug(title)):
        if cand != title and _stem_exists(cand):
            return cand
    return None


def fix_wikilinks(text: str, lookup=None) -> tuple[str, int]:
    """Rewrite [[title]] links that resolve to no vault file into
    [[file name|title]]. Idempotent: links that already carry a "|",
    resolve as written, or are heading/[[자료 N]] refs are kept. Inside a
    table row the pipe is written "\\|" (Obsidian's escape there).
    Sync file stats + sqlite reads — call via asyncio.to_thread unless
    the text is a handful of links."""
    if not enabled() or not text or "[[" not in text:
        return text, 0
    if lookup is None:
        lookup = _meta_note_path
    exists: dict[str, bool] = {}
    stems: dict[str, str | None] = {}
    n = 0

    def _ex(stem: str) -> bool:
        if stem not in exists:
            exists[stem] = _stem_exists(stem)
        return exists[stem]

    out = []
    for line in text.split("\n"):
        # Inside a table row a bare "|" would split the cell.
        sep = "\\|" if line.lstrip().startswith("|") else "|"

        def _rep(m: re.Match) -> str:
            nonlocal n
            t = m.group(1).strip()
            if not t or "|" in t or re.match(r"자료\s*\d", t):
                return m.group(0)
            if _ex(t) or ("#" in t and _ex(t.split("#", 1)[0].strip())):
                return m.group(0)
            if t not in stems:
                stems[t] = _resolve_stem(t, lookup)
            s = stems[t]
            if not s or s == t:
                return m.group(0)
            n += 1
            return "[[" + s + sep + t + "]]"

        out.append(_WIKILINK_RE.sub(_rep, line) if "[[" in line else line)
    return "\n".join(out), n


def _frontmatter(doc_id: str, title: str, source: str,
                 doc_type: str, tags: list[str]) -> str:
    # JSON strings are valid YAML double-quoted scalars, so a title or
    # source with ": ", " #", a backslash or a newline can't break the
    # properties block (it used to: `source: tg-doc:1:Q3: 실적.pdf`).
    yaml_tags = "\n".join(f"  - {t}" for t in tags)
    return (
        "---\n"
        f"id: {doc_id}\n"
        f"title: {json.dumps(title, ensure_ascii=False)}\n"
        f"source: {json.dumps(source, ensure_ascii=False)}\n"
        f"type: {doc_type}\n"
        f"ingested: {date.today().isoformat()}\n"
        f"tags:\n{yaml_tags}\n"
        "---\n\n"
    )


def _write_note_sync(*, doc_type: str, title: str, source: str,
                     summary: str, body: str, doc_id: str,
                     tags: list[str] | None) -> str:
    """Synchronous file write — ONLY call via asyncio.to_thread, never
    directly on the event loop. mkdir/write_text/os.replace are normally
    microseconds, but under disk contention (concurrent backlog drain,
    heavy sqlite writes elsewhere) they can stall long enough to freeze
    the loop itself — which blocks even asyncio.wait_for's own
    cancellation timer from firing (same 'unguarded sync work on the
    loop' bug class as pipeline.py's meta.py/wiki.enqueue fixes; this
    call site caused a 30min+ '저장'-stage stuck-ingest alert, 2026-08-01)."""
    folder = _VAULT / "SecondBrain" / _FOLDERS.get(doc_type, "Misc")
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{_slug(title)}.md"
    if path.exists():
        path = folder / f"{_slug(title)}-{doc_id[:6]}.md"

    fm = _frontmatter(doc_id, title, source, doc_type, tags or ["second-brain"])
    md = (
        f"{fm}# {title}\n\n"
        f"## Summary\n\n{summary}\n\n"
        f"## Source\n\n{source}\n\n"
        f"## Original\n\n{body}\n"
    )
    # tmp+replace so a SIGKILL mid-write can't leave a truncated note.
    tmp = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    tmp.write_text(md, encoding="utf-8")
    os.replace(tmp, path)
    return path.relative_to(_VAULT).as_posix()


async def write_note(*, doc_type: str, title: str, source: str,
                     summary: str, body: str, doc_id: str,
                     tags: list[str] | None = None) -> str | None:
    if not enabled():
        return None
    rel = await asyncio.to_thread(
        _write_note_sync, doc_type=doc_type, title=title, source=source,
        summary=summary, body=body, doc_id=doc_id, tags=tags)

    # Fire-and-forget: the .md is already on disk (the note is saved);
    # commit/push runs in the background so a slow/hung remote can NEVER
    # block ingest. (A blocking await here serialized ingests behind a
    # 60s-hanging `git push` → small items waited 15min and timed out.)
    if _REMOTE:
        t = asyncio.create_task(_commit_push_bg(rel, title))
        _BG_SYNC_TASKS.add(t)
        t.add_done_callback(_BG_SYNC_TASKS.discard)
    return rel


async def _commit_push_bg(relpath: str, title: str) -> None:
    try:
        async with _GIT_LOCK:
            await asyncio.to_thread(_commit_push, relpath, title)
    except Exception:
        log.exception("obsidian background sync failed")


def _commit_push(relpath: str, title: str) -> None:
    if not (_VAULT / ".git").exists():
        return
    try:
        _git("add", relpath)
        _git("commit", "-m", f"add: {title[:60]}")
    except subprocess.CalledProcessError as e:
        log.debug("nothing to commit or commit failed: %s", e.stderr)
        return
    except subprocess.TimeoutExpired:
        log.warning("git commit timed out")
        return
    global _PUSH_DISABLED_UNTIL
    if time.time() < _PUSH_DISABLED_UNTIL:
        return  # push circuit-broken; commit stays local, syncs later
    try:
        # Shorter timeout than other git ops: a push is the only one that
        # talks to the network, so it's the one that hangs.
        _git("push", "origin", "HEAD", timeout=20)
    except Exception as e:
        # Catch BOTH CalledProcessError AND TimeoutExpired (the hang) —
        # the old code only caught the former, so a timed-out push raised
        # all the way up and the next note tried again immediately.
        _PUSH_DISABLED_UNTIL = time.time() + _PUSH_BACKOFF_SEC
        log.warning("git push failed (%s); pausing pushes %ds",
                    str(e)[:120], _PUSH_BACKOFF_SEC)


async def commit_subtree(subdir: str, message: str) -> None:
    """Commit (and push, if a remote is configured) everything under
    <vault>/<subdir> in ONE commit with a custom message. Used by the LLM
    Wiki nightly batch to version its pages — git gives the wiki free
    version history + a one-command rollback. Reuses the same git lock and
    push circuit-breaker as note writes, so a hung/unreachable remote can
    never block the batch (the commit lands locally; a later push ships
    the backlog)."""
    if not enabled() or not (_VAULT / ".git").exists():
        return
    async with _GIT_LOCK:
        await asyncio.to_thread(_commit_subtree_sync, subdir, message)


def _commit_subtree_sync(subdir: str, message: str) -> None:
    try:
        _git("add", subdir)
        _git("commit", "-m", message)
    except subprocess.CalledProcessError as e:
        # Most common path: nothing changed under the subtree → no commit.
        log.debug("wiki subtree: nothing to commit (%s)", e.stderr)
        return
    except subprocess.TimeoutExpired:
        log.warning("wiki subtree commit timed out")
        return
    global _PUSH_DISABLED_UNTIL
    if not _REMOTE or time.time() < _PUSH_DISABLED_UNTIL:
        return  # no remote, or push circuit-broken — commit stays local
    try:
        _git("push", "origin", "HEAD", timeout=20)
    except Exception as e:
        _PUSH_DISABLED_UNTIL = time.time() + _PUSH_BACKOFF_SEC
        log.warning("wiki subtree push failed (%s); pausing pushes %ds",
                    str(e)[:120], _PUSH_BACKOFF_SEC)
