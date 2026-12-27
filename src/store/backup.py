"""Daily off-disk backup of the small, irreplaceable thesis state → GCS.

The full VM disk is snapshotted WEEKLY (cost-optimised). But the KB's
unique curation — ★/메모/알람 marks, Q&A archive, notes, KG, wiki, cost
history — lives ONLY on that disk and is KB~MB-scale, so it's backed up
DAILY off-disk (to a GCS bucket) at near-zero cost. That closes the 7-day
snapshot loss window for the data that actually matters.

NOT included: data/chroma (vectors — large, rebuildable by re-embedding)
and data/files (re-fetchable). Those rely on the weekly snapshot.

MEMORY-CRITICAL: this runs inside the bot's cgroup (mem_limit 5500m) on
top of the bot's ~4.6G baseline — only ~0.9G headroom. So it must stay
RAM-frugal or it OOM-kills the bot:
  • sqlite → online .backup to a temp FILE on disk (page-by-page, RAM-flat)
    — NOT serialize()/raw-cp (serialize holds the whole db in RAM; raw cp
    mid-WAL-write can corrupt).
  • upload via httpx (already loaded), streamed from disk, + the
    metadata-server ADC token — NOT google-cloud-storage (its
    grpc/protobuf import alone is ~150MB+).
JSON/wiki files are atomically written elsewhere, so a plain copy is safe.

Inert until BACKUP_BUCKET is set (see docs/backup.md). Auths via the same
compute-SA ADC as Vertex (metadata server), no key file.
"""
from __future__ import annotations

import logging
import os
import shutil
import sqlite3
import tarfile
import tempfile
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import httpx

from .. import config

log = logging.getLogger(__name__)
_KST = timezone(timedelta(hours=9))

_META_TOKEN_URL = (
    "http://metadata.google.internal/computeMetadata/v1/instance/"
    "service-accounts/default/token"
)

# Small, unique, irreplaceable. Resolved against DATA_DIR.
_DB_FILES = [
    "marks.db",        # ★/메모/알람 (수기 큐레이션 — 최우선)
    "qna.db",          # Q&A 아카이브
    "notes.db",        # 학습노트
    "kg.db",           # 지식그래프
    "kg_ignored.db",   # KG 영구무시
    "cost.db",         # 비용 이력
    "meta.db",         # 문서 메타
    "pending.db",      # 보류 결정
    "bookmarks.db",    # 🔖 링크 보관함 (수기 큐레이션)
    # Alpha: bf_done = which pre-live docs the paid KG backfill already
    # read (~₩0.5/doc × 45k to redo) + the folded signal tables.
    "alpha/signals.db",
    # 🔟 텐배거: prices are refetchable, the Claude-written reasons are not.
    "tenbagger/tenbagger.db",
]
# Single non-JSON files under DATA_DIR. ir_events.csv holds first_seen —
# the day WE learned of each IR (point-in-time); a refetch can't restore it.
_EXTRA_FILES = ["alpha/ir_events.csv"]
_JSON_GLOB = "*.json"   # wiki_*, ignored_*, notify_acks, dart_cap, …
_DIR_TREES = ["wiki"]   # data/wiki/*.md
# 🔖 link archive text copies (data/bookmarks/<id>.md). Its PDF copies
# (up to 30MB each) and files stored by the short-lived download version
# (data/bookmarks/files/) stay out of the daily tar on purpose — a PDF
# link also has an archive.org copy, every stored file still sits in its
# Telegram post, and a few of them would dwarf the rest of the backup
# (owner's call 2026-12-06).
# data/notes/<id>.md = the study-note BODIES. notes.db holds only
# md_path, so until 2026-12-23 the daily backup kept every note's
# metadata and none of its text.
_TEXT_TREES = ["bookmarks", "notes"]


def _skip_big_copies(ti):
    n = ti.name.replace("\\", "/")
    if n.lower().endswith(".pdf") or n.startswith("bookmarks/files"):
        return None
    return ti


def _access_token() -> str | None:
    """Short-lived OAuth token for the VM's compute SA (cloud-platform
    scope → GCS write). Same ADC path Vertex uses; needs the container's
    metadata.google.internal extra_host."""
    try:
        r = httpx.get(_META_TOKEN_URL,
                      headers={"Metadata-Flavor": "Google"}, timeout=10)
        r.raise_for_status()
        return r.json().get("access_token")
    except Exception:
        log.warning("metadata token fetch failed", exc_info=True)
        return None


def _sqlite_snapshot(src_path, dst_path) -> bool:
    """Consistent snapshot via 'VACUUM INTO' — RAM-flat AND starvation-free.

    The online .backup() API RESTARTS from scratch whenever a writer touches
    the source mid-copy. On a hot db the bot writes constantly (cost.db every
    LLM call, kg.db each ingest) it therefore restarts forever and HANGS.
    VACUUM INTO instead reads ONE consistent WAL snapshot into a new file —
    no restart, no hang — and writes straight to disk (RAM-flat). Verified to
    work on a read-only connection while a writer is open."""
    try:
        if os.path.exists(dst_path):
            os.unlink(dst_path)
    except OSError:
        pass
    try:
        con = sqlite3.connect(f"file:{src_path}?mode=ro", uri=True, timeout=30)
    except Exception:
        return False
    try:
        con.execute("PRAGMA busy_timeout=15000")  # fail-fast vs hang on a lock
        # VACUUM INTO's target is an expression literal (no bind param in
        # some sqlite builds); dst_path is a controlled temp path, escape
        # quotes for hygiene.
        con.execute("VACUUM INTO '%s'" % str(dst_path).replace("'", "''"))
        return True
    except Exception:
        log.warning("sqlite snapshot failed: %s",
                    getattr(src_path, "name", src_path), exc_info=True)
        return False
    finally:
        con.close()


def _table_copy(src_path, dst_path, table: str) -> bool:
    """Copy ONE table into a fresh small db via TWO independent connections
    (NOT ATTACH — ATTACH on a same-process live WAL db can lock; two plain
    connections + WAL readers don't, verified). Used for meta.db, which is
    multi-GB (FTS5 index + rebuildable ocr/embed/summary caches) — we keep
    only the irreplaceable `documents` metadata. RAM-frugal: streams rows."""
    try:
        if os.path.exists(dst_path):
            os.unlink(dst_path)
    except OSError:
        pass
    src = dst = None
    try:
        src = sqlite3.connect(str(src_path), timeout=30)
        src.execute("PRAGMA busy_timeout=15000")
        row = src.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
            (table,)).fetchone()
        if not row or not row[0]:
            return False
        dst = sqlite3.connect(dst_path)
        dst.execute(row[0])  # exact CREATE TABLE schema
        sel = src.execute(f"SELECT * FROM {table}")
        ins = "INSERT INTO %s VALUES(%s)" % (
            table, ",".join("?" * len(sel.description)))
        while True:
            batch = sel.fetchmany(1000)
            if not batch:
                break
            dst.executemany(ins, batch)
        dst.commit()
        return True
    except Exception:
        log.warning("table copy failed: %s.%s",
                    getattr(src_path, "name", src_path), table, exc_info=True)
        return False
    finally:
        if src is not None:
            src.close()
        if dst is not None:
            dst.close()


def _build_archive(out_path: str, workdir: str) -> int:
    """Write the tar.gz of small KB state to out_path. Returns its size.
    DB images go through a disk temp file first (RAM-flat)."""
    d = config.DATA_DIR
    with tarfile.open(out_path, mode="w:gz") as tar:
        for name in _DB_FILES:
            p = d / name
            if not p.exists():
                continue
            tmp_db = os.path.join(workdir, name.replace("/", "__"))
            # meta.db is multi-GB (FTS5 + rebuildable caches) → keep only the
            # irreplaceable `documents` metadata; everything else uses a full
            # consistent snapshot.
            if name == "meta.db":
                ok = _table_copy(p, tmp_db, "documents")
            else:
                ok = _sqlite_snapshot(p, tmp_db)
            if ok:
                try:
                    tar.add(tmp_db, arcname=f"db/{name}")
                finally:
                    try:
                        os.unlink(tmp_db)
                    except OSError:
                        pass
        for rel in _EXTRA_FILES:
            p = d / rel
            if p.is_file():
                try:
                    tar.add(p, arcname=f"files/{rel}")
                except OSError:
                    log.warning("backup add file failed: %s", rel)
        for p in sorted(d.glob(_JSON_GLOB)):
            if p.is_file():
                try:
                    tar.add(p, arcname=f"json/{p.name}")
                except OSError:
                    log.warning("backup add json failed: %s", p.name)
        for tree in _DIR_TREES:
            t = d / tree
            if t.is_dir():
                try:
                    tar.add(t, arcname=tree)
                except OSError:
                    log.warning("backup add tree failed: %s", tree)
        for tree in _TEXT_TREES:
            t = d / tree
            if t.is_dir():
                try:
                    tar.add(t, arcname=tree, filter=_skip_big_copies)
                except OSError:
                    log.warning("backup add tree failed: %s", tree)
    return os.path.getsize(out_path)


def _upload(path: str, bucket: str, object_name: str, token: str,
            content_type: str = "application/gzip") -> tuple[bool, str]:
    """Simple media upload to GCS via the JSON API + bearer token. Streams
    the file (httpx reads an open file 64KB at a time and sets
    Content-Length from fstat) — the archive was 254MB on 2026-10-28
    (kg.db alone 506MB raw), so reading it whole would spike the bot's
    cgroup by that much."""
    url = (f"https://storage.googleapis.com/upload/storage/v1/b/{bucket}/o"
           f"?uploadType=media&name={quote(object_name, safe='')}")
    try:
        with open(path, "rb") as f:
            r = httpx.post(url, content=f, timeout=180, headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": content_type,
            })
        if r.status_code in (200, 201):
            return True, ""
        return False, f"HTTP {r.status_code}: {r.text[:160]}"
    except Exception as e:
        return False, str(e)[:160]


def run_backup() -> dict:
    """Build + upload today's backup. Returns {status, detail}.
    status ∈ {ok, skip, error}. Never raises."""
    bucket = (config.BACKUP_BUCKET or "").strip()
    if not bucket:
        return {"status": "skip", "detail": "BACKUP_BUCKET 미설정"}
    workdir = tempfile.mkdtemp(prefix="bk_")
    tar_path = os.path.join(workdir, "backup.tar.gz")
    try:
        try:
            size = _build_archive(tar_path, workdir)
        except Exception as e:
            log.exception("backup build failed")
            return {"status": "error", "detail": f"빌드 실패: {str(e)[:160]}"}
        name = "thesis/" + datetime.now(_KST).strftime("%Y-%m-%d") + ".tar.gz"
        # Token fetched only now, not before the build: the metadata server
        # hands out its cached token, which may have only minutes left, and
        # the VACUUM INTO build can outlast that → 401 Invalid Credentials.
        # One retry with a fresh token covers expiry at the boundary.
        ok, err = False, "ADC 토큰 획득 실패(metadata)"
        for _ in range(2):
            token = _access_token()
            if not token:
                ok, err = False, "ADC 토큰 획득 실패(metadata)"
                break
            ok, err = _upload(tar_path, bucket, name, token)
            if ok or not err.startswith("HTTP 401"):
                break
        if not ok:
            log.warning("backup upload failed: %s", err)
            return {"status": "error", "detail": f"업로드 실패: {err}"}
        return {"status": "ok",
                "detail": f"gs://{bucket}/{name} ({size // 1024}KB)"}
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
