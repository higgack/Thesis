import hashlib
import json
import logging
import random
import re
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta
from .. import config

log = logging.getLogger(__name__)


_TITLE_NORMALIZE_RE = re.compile(r"[\s\-_.,;:()\[\]/\\!?'\"`~@#%^&*+=<>{}|]+")
_TITLE_NOISE_RE = re.compile(
    r"\b(pdf|html|aspx|docx|pptx|hwp|ko|kr|en|net|com|naver|daum|tistory)\b",
    re.IGNORECASE,
)


def _normalize_title(t: str) -> str:
    if not t:
        return ""
    t = t.lower()
    t = _TITLE_NOISE_RE.sub("", t)
    t = _TITLE_NORMALIZE_RE.sub(" ", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t

_DB_PATH = config.DATA_DIR / "meta.db"

# Base schema: only columns + indexes that exist on every shipped
# version. Newer columns (metadata, file_hash) and their indexes are
# applied via ALTER TABLE in init() after the table is created, so
# executescript can't reference a column that's missing on a legacy
# DB and crash the whole bot startup.
_SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    type TEXT NOT NULL,
    title TEXT,
    summary TEXT,
    obsidian_path TEXT,
    ingested_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_docs_ingested ON documents(ingested_at DESC);
CREATE INDEX IF NOT EXISTS idx_docs_source ON documents(source);
CREATE TABLE IF NOT EXISTS ocr_cache (
    img_hash TEXT PRIMARY KEY,
    text TEXT NOT NULL,
    ts TEXT NOT NULL
);
"""


def init():
    with _conn() as c:
        c.executescript(_SCHEMA)
        try:
            c.execute("SELECT metadata FROM documents LIMIT 1")
        except sqlite3.OperationalError:
            c.execute("ALTER TABLE documents ADD COLUMN metadata TEXT")
        try:
            c.execute("SELECT file_hash FROM documents LIMIT 1")
        except sqlite3.OperationalError:
            c.execute("ALTER TABLE documents ADD COLUMN file_hash TEXT")
        c.execute(
            "CREATE INDEX IF NOT EXISTS idx_docs_file_hash "
            "ON documents(file_hash)"
        )
        try:
            c.execute("SELECT body_hash FROM documents LIMIT 1")
        except sqlite3.OperationalError:
            c.execute("ALTER TABLE documents ADD COLUMN body_hash TEXT")
        c.execute(
            "CREATE INDEX IF NOT EXISTS idx_docs_body_hash "
            "ON documents(body_hash)"
        )
        # body_signature: hash of the leading ~300 chars of the body.
        # Lets find_by_normalized_title distinguish docs that share a
        # title but lead with different opening paragraphs (e.g. 같은
        # 회사·같은 분기 실적발표 글이 '장전 실적'과 '장후 실적' 두 버전으로
        # 들어올 때). body_hash already differs but title-norm dedup
        # used to fire regardless; now it cross-checks signatures.
        try:
            c.execute("SELECT body_signature FROM documents LIMIT 1")
        except sqlite3.OperationalError:
            c.execute("ALTER TABLE documents ADD COLUMN body_signature TEXT")
        # title_norm: _normalize_title(title), stored + indexed so
        # find_by_normalized_title() can do an indexed lookup instead of
        # pulling up to 5000 rows and comparing in Python on every
        # ingest (2026-08-09 — normalisation is a Python regex function,
        # not something SQLite can filter by directly, so it has to be
        # precomputed at write time). Kept in sync by upsert_doc() and
        # update_title(); a NULL row here means it predates this column
        # and gets backfilled once below.
        try:
            c.execute("SELECT title_norm FROM documents LIMIT 1")
        except sqlite3.OperationalError:
            c.execute("ALTER TABLE documents ADD COLUMN title_norm TEXT")
        c.execute(
            "CREATE INDEX IF NOT EXISTS idx_docs_title_norm "
            "ON documents(title_norm)"
        )
        stale = c.execute(
            "SELECT id, title FROM documents WHERE title_norm IS NULL"
        ).fetchall()
        if stale:
            c.executemany(
                "UPDATE documents SET title_norm=? WHERE id=?",
                [(_normalize_title(r["title"] or ""), r["id"]) for r in stale],
            )
            log.info("meta: backfilled title_norm for %d doc(s)", len(stale))
        # Chunk-level embedding cache ([B] cost cut, 2026-05): maps a
        # SHA1 of normalised chunk text to the Chroma id of the first
        # chunk that carried it. When a future doc produces the same
        # chunk (recurring disclaimer / template / signature block),
        # vector.add_chunks pulls the existing embedding out of Chroma
        # instead of paying Gemini to recompute. Cross-doc only —
        # within-doc duplicates still re-embed once (rare anyway).
        c.execute(
            "CREATE TABLE IF NOT EXISTS chunk_embed_cache("
            " chunk_hash TEXT PRIMARY KEY,"
            " chroma_id TEXT NOT NULL,"
            " ts TEXT NOT NULL)"
        )
        # Summary cache (cost cut, 2026-05): maps a hash of the summarize
        # inputs (doc_type + skip_meta + hint + title + body) to the
        # produced (summary, metadata). A retry of a doc that failed at
        # the embedding stage — or a later re-ingest of byte-identical
        # content — reuses the summary instead of paying the Lite model
        # to regenerate it. Same content → same output, so quality is
        # unchanged. Bounded by a 30-day TTL pruned on write.
        c.execute(
            "CREATE TABLE IF NOT EXISTS summary_cache("
            " cache_key TEXT PRIMARY KEY,"
            " summary TEXT NOT NULL,"
            " metadata_json TEXT NOT NULL,"
            " ts TEXT NOT NULL)"
        )
        # Index the TTL column so the periodic prune below is an index range
        # scan, not a full-table scan holding the write lock.
        c.execute("CREATE INDEX IF NOT EXISTS idx_summary_cache_ts "
                  "ON summary_cache(ts)")
        # Chunk keyword index (FTS5) — keyword retrieval that scales past
        # what an in-memory rank_bm25 index could handle (that path pegged
        # RAM/CPU rebuilding the whole corpus above ~50k chunks and was
        # removed 2026-08-09, fully superseded by this). FTS5 is
        # persistent + incremental, so keyword search stays on at full
        # corpus scale for far less RAM. trigram tokenizer gives
        # Korean/CJK substring matching plain BM25 lacked. If FTS5
        # or the tokenizer is unavailable in this SQLite build, we log and
        # skip — retrieval degrades to dense-only (current behavior), never
        # crashes. Tokenizer is env-tunable (FTS_TOKENIZER) for disk-tight
        # setups (trigram index is ~3× unicode61).
        import os as _os
        _tok = (_os.getenv("FTS_TOKENIZER", "trigram") or "trigram").strip()
        try:
            c.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS chunk_fts USING fts5("
                " cid UNINDEXED, doc_id UNINDEXED, text,"
                f" tokenize='{_tok}')"
            )
        except sqlite3.OperationalError as e:
            log.warning("FTS5 unavailable (%s) — keyword search dense-only", e)
        # cid/doc_id 는 위에서 UNINDEXED 로 선언돼 있다. FTS5 는 UNINDEXED
        # 열에 어떤 인덱스도 만들지 않으므로 `WHERE cid=?` 는 전체 스캔이다.
        # fts_upsert 가 청크마다 그 DELETE 를 돌리면서, 문서 하나를 넣을
        # 때마다 67만 행짜리 테이블을 청크 수만큼 훑었다 — 그것도 전역
        # _W_LOCK 을 쥔 채로. 2026-09-17 스톨 덤프의 `_wconn` 90회가 그
        # 줄이고, 2026-08 "3일간 CPU 100%, _wconn 경합" 도 같은 원인이다.
        #
        # 그래서 cid → FTS rowid 매핑을 일반 테이블로 따로 둔다. rowid 는
        # FTS5 의 진짜 키라 `DELETE ... WHERE rowid=?` 는 즉시 찾는다.
        # 스크래치 DB 20만 행 측정: 건당 60.4ms → 2.0ms (31배), 문서 단위
        # 삭제 72ms → 3ms. 운영은 67만 행이라 격차가 더 크다.
        try:
            c.execute(
                "CREATE TABLE IF NOT EXISTS chunk_fts_map("
                " cid TEXT PRIMARY KEY,"
                " rid INTEGER NOT NULL,"
                " doc_id TEXT)"
            )
            c.execute("CREATE INDEX IF NOT EXISTS ix_fts_map_doc "
                      "ON chunk_fts_map(doc_id)")
            # 기존 행 백필 — 한 번의 순차 스캔. 부분적으로 끝난 상태
            # (중간에 죽은 경우)도 다시 채우도록 개수로 판단한다.
            #
            # 판단은 개수가 아니라 "가장 최근 rowid" 로 한다. FTS5 의
            # COUNT(*) 는 색인 전체를 디스크에서 읽는다 — 운영 105만 행에서
            # 171초(2026-12-07 측정). 그게 부팅마다 두 번(여기와
            # fts_backfill) 돌면서 디스크를 독차지했고, 그사이 대시보드의
            # Chroma count 가 GIL 을 쥔 채 느려져 봇이 20~60초씩 멈췄다
            # (12-06·07 스톨 덤프 9건 중 8건). 모든 쓰기 경로가 매핑도 같이
            # 쓰므로, 매핑이 FTS 의 최신 행까지 따라와 있으면 백필이 끝난
            # 것이다. rowid 역순 LIMIT 1 은 행 하나만 읽는다.
            r = c.execute("SELECT rowid FROM chunk_fts "
                          "ORDER BY rowid DESC LIMIT 1").fetchone()
            top_fts = r[0] if r else 0
            top_map = c.execute("SELECT COALESCE(MAX(rid), 0) "
                                "FROM chunk_fts_map").fetchone()[0]
            if top_fts > top_map:
                log.info("chunk_fts_map 백필 시작 — FTS rowid %d > 매핑 %d "
                         "(한 번만 돈다)", top_fts, top_map)
                c.execute(
                    "INSERT OR REPLACE INTO chunk_fts_map(cid, rid, doc_id) "
                    "SELECT cid, rowid, doc_id FROM chunk_fts")
                log.info("chunk_fts_map 백필 완료")
        except sqlite3.OperationalError as e:
            # FTS5 가 아예 없는 환경. 매핑도 의미가 없으니 조용히 넘어간다.
            log.warning("chunk_fts_map 준비 실패 (%s)", e)


@contextmanager
def _conn():
    conn = sqlite3.connect(_DB_PATH, timeout=30)
    conn.execute("PRAGMA journal_mode=WAL")
    # meta.db is the hottest + largest store (3+ GB: documents + FTS5). Under
    # bulk ingest, FTS5 segment merges hold the write lock, and with the
    # default synchronous=FULL every COMMIT fsyncs — on the GCP persistent
    # disk that fsync latency stacks up, stretching lock-hold past the 30 s
    # busy_timeout and starving small writers (summary_cache_remember was
    # failing ~9×/hr with "database is locked"). NORMAL is WAL-safe (fsync
    # only at checkpoint, not per commit) — a power loss can drop the last
    # few committed txns but never corrupts, which is fine for a cache/meta
    # store that's also backed up daily. Cuts commit latency → shorter locks.
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


# All meta.db WRITERS live in the bot process (the dashboard only reads),
# so serialising them through one in-process lock removes writer-vs-writer
# starvation entirely: instead of N threads (4-wide link ingest fanning out
# fts_upsert while /dedupe deletes docs) racing sqlite's 30s busy timeout —
# where whoever loses the race FAILS with "database is locked" — they queue.
# A wait replaces an error. Callers already run in asyncio.to_thread
# workers, so blocking here never touches the event loop. Readers stay
# lock-free (WAL readers don't block and aren't blocked).
_W_LOCK = threading.Lock()


@contextmanager
def _wconn():
    with _W_LOCK:
        with _conn() as conn:
            yield conn


# ----------------------------------------------------------- FTS5 ------
# Keyword half of hybrid retrieval. Every function swallows
# sqlite3.OperationalError so a SQLite build without FTS5 (or a tokenizer
# mismatch) degrades to dense-only retrieval instead of crashing ingest
# or search. cid is the Chroma chunk id ("<doc_id>:<idx>").

_FTS_TOKEN_RE = re.compile(r"[\w가-힣]+", re.UNICODE)


def _fts_query(text: str) -> str:
    """Build an FTS5 MATCH expression from a natural-language query:
    quote each token (so FTS5 never parses an operator out of user text)
    and OR them for recall. Tokens shorter than 2 chars are dropped."""
    toks = [t for t in _FTS_TOKEN_RE.findall(text or "") if len(t) >= 2][:20]
    if not toks:
        return ""
    return " OR ".join('"' + t.replace('"', "") + '"' for t in toks)


def _fts_drop_by_cid(c, cids: list[str]) -> None:
    """chunk_fts_map 으로 rowid 를 찾아 지운다. 매핑에 없는 cid 는 인덱스에
    도 없다는 뜻이라 아무 일도 하지 않는다 — 예전 코드가 그 경우에도 전체
    스캔을 한 번 돌던 자리다(신규 ingest 는 거의 전부 이 경우다)."""
    if not cids:
        return
    BATCH = 500
    for i in range(0, len(cids), BATCH):
        part = cids[i:i + BATCH]
        ph = ",".join("?" * len(part))
        rids = [r[0] for r in c.execute(
            f"SELECT rid FROM chunk_fts_map WHERE cid IN ({ph})", part)]
        if rids:
            rph = ",".join("?" * len(rids))
            c.execute(f"DELETE FROM chunk_fts WHERE rowid IN ({rph})", rids)
            c.execute(f"DELETE FROM chunk_fts_map WHERE cid IN ({ph})", part)


def _fts_insert_rows(c, rows: list[tuple[str, str | None, str]]) -> None:
    """INSERT + 매핑 기록. executemany 가 아니라 루프인 이유는 행마다
    lastrowid 가 필요해서다 (FTS5 가상 테이블도 lastrowid 를 채운다 —
    sqlite 3.45.1 에서 확인). INSERT 자체가 비용의 대부분이라 루프
    오버헤드는 무시할 수준이다."""
    # Last occurrence wins per cid: the map keeps one rid per cid, so a
    # duplicate cid in one batch left an earlier FTS row the map could
    # never point at — undeletable forever.
    rows = list({r[0]: r for r in rows}.values())
    mapping = []
    for cid, doc_id, text in rows:
        cur = c.execute(
            "INSERT INTO chunk_fts(cid, doc_id, text) VALUES(?,?,?)",
            (cid, doc_id, text))
        mapping.append((cid, cur.lastrowid, doc_id))
    c.executemany(
        "INSERT OR REPLACE INTO chunk_fts_map(cid, rid, doc_id) "
        "VALUES(?,?,?)", mapping)


def fts_upsert(rows: list[tuple[str, str | None, str]]) -> None:
    """Incremental upsert on ingest. rows = [(cid, doc_id, text)]."""
    if not rows:
        return
    with _wconn() as c:
        try:
            _fts_drop_by_cid(c, [r[0] for r in rows])
            _fts_insert_rows(c, rows)
        except sqlite3.OperationalError:
            pass


def fts_insert(rows: list[tuple[str, str | None, str]]) -> None:
    """Plain insert (no delete) — used by the streaming backfill which
    already cleared the table."""
    if not rows:
        return
    with _wconn() as c:
        try:
            _fts_insert_rows(c, rows)
        except sqlite3.OperationalError:
            pass


def fts_clear() -> None:
    with _wconn() as c:
        try:
            c.execute("DELETE FROM chunk_fts")
            c.execute("DELETE FROM chunk_fts_map")
        except sqlite3.OperationalError:
            pass


def fts_delete_doc(doc_id: str) -> None:
    with _wconn() as c:
        try:
            rids = [r[0] for r in c.execute(
                "SELECT rid FROM chunk_fts_map WHERE doc_id=?", (doc_id,))]
            if rids:
                ph = ",".join("?" * len(rids))
                c.execute(f"DELETE FROM chunk_fts WHERE rowid IN ({ph})", rids)
                c.execute("DELETE FROM chunk_fts_map WHERE doc_id=?", (doc_id,))
        except sqlite3.OperationalError:
            pass


def fts_delete_docs(doc_ids: list[str]) -> None:
    """Batch form of fts_delete_doc — one DELETE...IN(...) per chunk of
    ids instead of one DELETE per doc. chunk_fts's doc_id column is
    UNINDEXED (FTS5 gives unindexed columns no secondary index), so each
    per-doc DELETE was a full scan of the whole keyword table; a batch of
    N docs did N full scans. Chunked to a safe SQLite placeholder count.

    2026-09-17: 배치로 묶어도 스캔은 스캔이라, 이제 chunk_fts_map 에서
    rowid 를 찾아 지운다. 이 docstring 이 UNINDEXED 문제를 정확히 적어두고도
    같은 병을 앓던 fts_upsert 는 안 고쳤던 것이 이번 사고의 뿌리다."""
    if not doc_ids:
        return
    BATCH = 500
    with _wconn() as c:
        try:
            for i in range(0, len(doc_ids), BATCH):
                chunk = doc_ids[i:i + BATCH]
                ph = ",".join("?" * len(chunk))
                rids = [r[0] for r in c.execute(
                    f"SELECT rid FROM chunk_fts_map WHERE doc_id IN ({ph})",
                    chunk)]
                if not rids:
                    continue
                # rowid 목록이 500개 배치의 청크 수만큼 커질 수 있어
                # placeholder 한도에 맞춰 다시 쪼갠다.
                for j in range(0, len(rids), BATCH):
                    part = rids[j:j + BATCH]
                    rph = ",".join("?" * len(part))
                    c.execute(
                        f"DELETE FROM chunk_fts WHERE rowid IN ({rph})", part)
                c.execute(
                    f"DELETE FROM chunk_fts_map WHERE doc_id IN ({ph})", chunk)
        except sqlite3.OperationalError:
            pass


def fts_count() -> int:
    """Row count, or -1 when FTS5 is unavailable (signals 'skip keyword').

    Counts chunk_fts_map (one row per indexed cid, PRIMARY KEY b-tree), not
    chunk_fts: an FTS5 COUNT(*) reads the whole index — 171s on the live
    1.05M rows (2026-12-07), at every boot, starving the bot. See init()."""
    with _conn() as c:
        try:
            return c.execute(
                "SELECT count(*) FROM chunk_fts_map").fetchone()[0]
        except sqlite3.OperationalError:
            return -1


def fts_existing_cids(cids: list[str]) -> set:
    """Subset of `cids` already present in the FTS index. Lets the streaming
    backfill skip re-indexing rows it already has, so an interrupted run
    resumes instead of wiping + rebuilding the whole corpus each restart."""
    if not cids:
        return set()
    with _conn() as c:
        try:
            # 매핑 테이블에 묻는다 — cid 가 PRIMARY KEY 라 즉시 찾는다.
            # chunk_fts 에 직접 묻던 예전 코드는 UNINDEXED 열이라 배치마다
            # 전체 스캔이었고, 백필이 이걸 청크마다 불렀다.
            out: set = set()
            BATCH = 500
            for i in range(0, len(cids), BATCH):
                part = cids[i:i + BATCH]
                qs = ",".join("?" * len(part))
                out.update(r[0] for r in c.execute(
                    f"SELECT cid FROM chunk_fts_map WHERE cid IN ({qs})",
                    part))
            return out
        except sqlite3.OperationalError:
            return set()


# Two-character words (삼성 · 실적 · 매출 · AI · LG) never matched: the
# trigram tokenizer indexes 3-character pieces, so a 2-character MATCH
# finds nothing (2026-12-24). Instead of a second index, a 2-char token is
# expanded to the indexed trigrams that contain it, read from fts5vocab:
#   Hangul  → every trigram starting with it (삼성전 · 삼성의 · "삼성 ")
#             plus " 삼성" (word start). Particles attach AFTER a Korean
#             word, so "starts with" catches 삼성은/삼성의/삼성전자.
#   others  → glued to a following Hangul syllable (LG에너지), or as a
#             whole word between separators (" ai ", "(ai,"): a prefix would
#             turn AI into "aim"/"air", a suffix into "thai".
# Missed: the word glued to a preceding character at the very end of a
# chunk. The vocab table is TEMP (per connection), so no write lock and
# no schema change; the term range is pushed into the index scan.
_FTS_SHORT_MAX_TERMS = 120
_HANGUL_RE = re.compile(r"[가-힣]")
_FTS_WORD_PRE = (" ", "(", "/", "\n", "[")
_FTS_WORD_POST = (" ", ",", ".", ")", "/", "-", "'", "\n", "]", ":")


def _fts_short_terms(c, tok: str) -> list[str]:
    t = tok.lower()
    out: list[str] = []
    if _HANGUL_RE.search(t):
        hi = t[:-1] + chr(ord(t[-1]) + 1)
        out += [r[0] for r in c.execute(
            "SELECT term FROM temp.fts_vocab WHERE term >= ? AND term < ? "
            "ORDER BY doc DESC LIMIT ?", (t, hi, _FTS_SHORT_MAX_TERMS))]
        out += [r[0] for r in c.execute(
            "SELECT term FROM temp.fts_vocab WHERE term = ?", (" " + t,))]
        return out
    # Latin/digits (AI · LG · SK · 5G): glued to a following Korean
    # syllable (LG에너지 · AI반도체) is a vocab range; otherwise only as a
    # whole word — 4-character phrases, which FTS5 matches as an exact
    # substring (" ai " never matches " aim" or "certain").
    out += [r[0] for r in c.execute(
        "SELECT term FROM temp.fts_vocab WHERE term >= ? AND term <= ? "
        "ORDER BY doc DESC LIMIT ?", (t + "가", t + "힣", _FTS_SHORT_MAX_TERMS))]
    # t itself too: with FTS_TOKENIZER=unicode61 the word is a term.
    out += [r[0] for r in c.execute(
        "SELECT term FROM temp.fts_vocab WHERE term = ?", (t,))]
    out += [f"{pre}{t}{post}" for pre in _FTS_WORD_PRE for post in _FTS_WORD_POST]
    return out


def _fts_query_expanded(c, text: str) -> str:
    toks = [t for t in _FTS_TOKEN_RE.findall(text or "") if len(t) >= 2][:20]
    parts: list[str] = []
    short = [t for t in toks if len(t) == 2]
    if short:
        try:
            c.execute("CREATE VIRTUAL TABLE IF NOT EXISTS temp.fts_vocab "
                      "USING fts5vocab(main, chunk_fts, 'row')")
            for t in short:
                parts += _fts_short_terms(c, t)
        except sqlite3.OperationalError:
            log.warning("fts short-word expansion unavailable", exc_info=True)
    parts += [t for t in toks if len(t) > 2]
    seen: set[str] = set()
    uniq = [p for p in parts if not (p in seen or seen.add(p))]
    return " OR ".join('"' + p.replace('"', '""') + '"' for p in uniq)


def fts_search(query: str, k: int = 50) -> list[dict]:
    """Keyword hits ranked by FTS5 bm25(). Returns
    [{id, doc_id, text, score}] with score flipped so higher = better
    (bm25() returns more-negative = better). Empty on no match / no FTS5."""
    if not _fts_query(query):
        return []
    with _conn() as c:
        q = _fts_query_expanded(c, query)
        if not q:
            return []
        try:
            rows = c.execute(
                "SELECT cid, doc_id, text, bm25(chunk_fts) AS s "
                "FROM chunk_fts WHERE chunk_fts MATCH ? "
                "ORDER BY s LIMIT ?", (q, k)).fetchall()
        except sqlite3.OperationalError:
            return []
    return [{"id": r["cid"], "doc_id": r["doc_id"], "text": r["text"],
             "score": -float(r["s"])} for r in rows]


def upsert_doc(doc_id: str, source: str, doc_type: str, title: str,
               summary: str, obsidian_path: str | None,
               metadata: dict | None = None,
               file_hash: str | None = None,
               body_hash: str | None = None,
               body_signature: str | None = None) -> None:
    import json as _json
    metadata_json = _json.dumps(metadata, ensure_ascii=False) if metadata else None
    title_norm = _normalize_title(title or "")
    with _wconn() as c:
        c.execute(
            """INSERT INTO documents(id, source, type, title, summary,
                                     obsidian_path, ingested_at, metadata,
                                     file_hash, body_hash, body_signature,
                                     title_norm)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET
                 title=excluded.title, summary=excluded.summary,
                 obsidian_path=excluded.obsidian_path,
                 metadata=excluded.metadata,
                 file_hash=excluded.file_hash,
                 body_hash=excluded.body_hash,
                 body_signature=excluded.body_signature,
                 title_norm=excluded.title_norm""",
            (doc_id, source, doc_type, title, summary, obsidian_path,
             datetime.utcnow().isoformat(), metadata_json, file_hash,
             body_hash, body_signature, title_norm),
        )


def ocr_cache_get(img_hash: str) -> str | None:
    """Look up a previously OCR'd page image. Same image bytes from
    different docs (recurring disclaimer / cover pages across broker
    reports) share the cached Gemini Vision output — saves the call
    cost on every repeat hit."""
    if not img_hash:
        return None
    with _conn() as c:
        row = c.execute(
            "SELECT text FROM ocr_cache WHERE img_hash=?", (img_hash,),
        ).fetchone()
        return row["text"] if row else None


def ocr_cache_put(img_hash: str, text: str) -> None:
    """Store a Vision OCR result keyed on the image bytes hash. Idempotent
    via INSERT OR REPLACE so repeat ingests don't duplicate rows."""
    if not img_hash or not text:
        return
    with _wconn() as c:
        c.execute(
            "INSERT OR REPLACE INTO ocr_cache(img_hash, text, ts) "
            "VALUES(?, ?, ?)",
            (img_hash, text, datetime.utcnow().isoformat()),
        )


def chunk_embed_lookup(hashes: list[str]) -> dict[str, str]:
    """Bulk lookup chunk_hash → chroma_id for already-embedded chunks.
    Used by vector.add_chunks to skip Gemini embedding calls on
    chunks whose text has been seen in any earlier doc."""
    if not hashes:
        return {}
    with _conn() as c:
        placeholders = ",".join("?" * len(hashes))
        rows = c.execute(
            f"SELECT chunk_hash, chroma_id FROM chunk_embed_cache "
            f"WHERE chunk_hash IN ({placeholders})",
            hashes,
        ).fetchall()
    return {r["chunk_hash"]: r["chroma_id"] for r in rows}


def chunk_embed_remember(mapping: list[tuple[str, str]]) -> None:
    """Persist (chunk_hash, chroma_id) pairs after their initial
    embedding. INSERT OR REPLACE: a hash reaches here only when its
    cached id gave no vector (that chunk was /forget-ed or rolled back),
    and IGNORE kept that dead id — so the same text was re-embedded and
    re-paid on every later ingest. Two concurrent ingests of one chunk
    both write a live id, so replacing is harmless."""
    if not mapping:
        return
    ts = datetime.utcnow().isoformat()
    with _wconn() as c:
        c.executemany(
            "INSERT OR REPLACE INTO chunk_embed_cache(chunk_hash, chroma_id, ts) "
            "VALUES(?, ?, ?)",
            [(h, cid, ts) for h, cid in mapping],
        )


_SUMMARY_CACHE_TTL_DAYS = 30


def summary_cache_get(cache_key: str) -> dict | None:
    """Return {'summary': str, 'metadata': dict} for a previously
    computed summarize result, or None on miss / corrupt row. Used to
    skip the Lite summary call on retries and identical re-ingests."""
    if not cache_key:
        return None
    try:
        with _conn() as c:
            row = c.execute(
                "SELECT summary, metadata_json FROM summary_cache "
                "WHERE cache_key=?",
                (cache_key,),
            ).fetchone()
        if not row:
            return None
        try:
            metadata = json.loads(row["metadata_json"]) or {}
        except Exception:
            metadata = {}
        return {"summary": row["summary"] or "", "metadata": metadata}
    except Exception:
        log.exception("summary_cache_get failed")
        return None


def summary_cache_remember(cache_key: str, summary: str,
                           metadata: dict | None) -> None:
    """Persist a summarize result keyed by its input hash. Prunes rows
    older than the TTL on each write so the table stays bounded.
    Swallows all errors — the cache is an optimisation, never a
    correctness dependency."""
    if not cache_key or not summary:
        return
    try:
        ts = datetime.utcnow()
        with _wconn() as c:
            c.execute(
                "INSERT OR REPLACE INTO summary_cache"
                "(cache_key, summary, metadata_json, ts) VALUES(?, ?, ?, ?)",
                (cache_key, summary,
                 json.dumps(metadata or {}, ensure_ascii=False),
                 ts.isoformat()),
            )
            # Prune only occasionally (~5% of writes), not on every write:
            # a TTL DELETE on each remember adds write work to the exact
            # table under contention during bulk ingest, lengthening the
            # lock hold. Probabilistic pruning keeps the table bounded at a
            # fraction of the cost. (random is fine here — bot runtime, not
            # a resume-safe workflow script.)
            if random.random() < 0.05:
                cutoff = (ts - timedelta(days=_SUMMARY_CACHE_TTL_DAYS)).isoformat()
                c.execute("DELETE FROM summary_cache WHERE ts < ?", (cutoff,))
    except Exception:
        log.exception("summary_cache_remember failed")


def find_by_file_hash(file_hash: str) -> dict | None:
    """Lookup any doc whose file_hash matches. Bytes-identical files
    (same PDF re-uploaded under a slightly different filename, or
    learned via /upload vs orphan recovery) collide here regardless
    of source label."""
    if not file_hash:
        return None
    with _conn() as c:
        row = c.execute(
            "SELECT * FROM documents WHERE file_hash=? LIMIT 1",
            (file_hash,),
        ).fetchone()
        return dict(row) if row else None


def find_by_normalized_title(title: str,
                              body_signature: str | None = None) -> dict | None:
    """Title-similarity dedup — last-resort guard for cases that slip
    past file_hash + body_hash. Useful when the same article is
    reposted with light edits or arrives in multiple containers
    (PDF + tg-msg text excerpt + URL). Normalisation strips boilerplate
    prefixes / dates / punctuation; we require ≥6 normalised chars to
    avoid false-positives on generic stubs.

    `body_signature` (optional) lets the caller distinguish docs with
    identical titles but different opening paragraphs — e.g. the same
    earnings event covered as both pre- and post-market commentary
    from the same channel. When both the new doc and the candidate row
    carry signatures, mismatched signatures skip the row. Rows ingested
    before the body_signature column existed have NULL there and fall
    back to title-only matching (conservative — caller can /forget and
    re-forward to re-index under the new logic)."""
    norm = _normalize_title(title or "")
    if len(norm) < 6:
        return None
    # Indexed lookup on the precomputed title_norm column (idx_docs_title_norm)
    # instead of pulling up to 5000 rows and normalising each in Python —
    # that scan reran on every ingest that fell through file_hash/body_hash
    # dedup, and grew linearly with corpus size (2026-08-09 fix).
    with _conn() as c:
        rows = c.execute(
            "SELECT id, title, source, body_signature FROM documents "
            "WHERE title_norm=? ORDER BY ingested_at DESC",
            (norm,),
        ).fetchall()
    for row in rows:
        row_sig = row["body_signature"]
        # Skip when the new doc has a signature and the row's doesn't
        # match (either differs or is NULL because the row predates
        # the body_signature column). body_hash already differed by
        # the time we got here, so a missing reference signature
        # means we have no positive evidence these are the same doc
        # — default to allowing the new ingest. Legacy data gets
        # slightly more duplicates rather than false-positive dedup.
        if body_signature and body_signature != row_sig:
            continue
        return dict(row)
    return None


def obsidian_path_for_title(title: str) -> str | None:
    """Vault path of the newest doc whose title is EXACTLY `title`
    (after strip). Uses the indexed title_norm column to narrow, then
    compares the raw title, so a normalisation collision never returns
    another document. For obsidian.fix_wikilinks (wiki source links)."""
    t = (title or "").strip()
    norm = _normalize_title(t)
    if not norm:
        return None
    with _conn() as c:
        rows = c.execute(
            "SELECT title, obsidian_path FROM documents "
            "WHERE title_norm=? AND obsidian_path IS NOT NULL "
            "AND obsidian_path != '' ORDER BY ingested_at DESC LIMIT 50",
            (norm,),
        ).fetchall()
    for row in rows:
        if (row["title"] or "").strip() == t:
            return row["obsidian_path"]
    return None


def find_by_body_hash(body_hash: str) -> dict | None:
    """Cross-format content-level dedup. PDF and PPTX exports of the
    same source material have different file_hash but the extracted
    bodies normalise to the same hash, so this is the only catch-all
    for 'this is the same article reformatted'."""
    if not body_hash:
        return None
    with _conn() as c:
        row = c.execute(
            "SELECT * FROM documents WHERE body_hash=? LIMIT 1",
            (body_hash,),
        ).fetchone()
        return dict(row) if row else None


def compute_body_hash(body: str) -> str:
    """Normalised hash of the first 4000 characters of an extracted
    document body. Whitespace collapsed and lowercased so trivial
    formatting differences (PPT line breaks vs PDF paragraph breaks)
    don't escape dedup. Returns '' if the body is empty / too short
    to be meaningful."""
    if not body:
        return ""
    norm = " ".join(body.lower().split())[:4000]
    if len(norm) < 200:
        # Too short to be a confident match — short tg-msg bodies use
        # text_hash dedup instead.
        return ""
    return hashlib.sha1(norm.encode("utf-8")).hexdigest()[:16]


def compute_body_signature(body: str) -> str:
    """Short prefix hash for tie-breaking title-norm dedup. Hashes the
    first 300 chars of the normalised body — small enough that two
    different opening paragraphs reliably yield different signatures,
    large enough that one-character typos or date corrections still
    collide (i.e. correctly dedup as 'same article, light edits').
    Returns '' if the body is too short to be meaningful."""
    if not body:
        return ""
    norm = " ".join(body.lower().split())[:300]
    if len(norm) < 100:
        return ""
    return hashlib.sha1(norm.encode("utf-8")).hexdigest()[:16]


def get_doc(doc_id: str) -> dict | None:
    with _conn() as c:
        row = c.execute("SELECT * FROM documents WHERE id=?", (doc_id,)).fetchone()
        return dict(row) if row else None


def get_docs_batch(doc_ids: list[str]) -> dict[str, dict]:
    """Fetch multiple docs in one query. Returns {doc_id: row_dict}."""
    if not doc_ids:
        return {}
    with _conn() as c:
        placeholders = ",".join("?" * len(doc_ids))
        rows = c.execute(
            f"SELECT * FROM documents WHERE id IN ({placeholders})",
            doc_ids,
        ).fetchall()
        return {dict(r)["id"]: dict(r) for r in rows}


def find_by_source(source: str) -> dict | None:
    with _conn() as c:
        row = c.execute("SELECT * FROM documents WHERE source=?", (source,)).fetchone()
        return dict(row) if row else None


def find_text_by_hash(hash8: str) -> dict | None:
    """Content-hash lookup for text docs. Source labels follow the
    `<prefix>:<hash8>` shape (e.g. `tg-msg:3418:35747abd`), but the
    forward-listener re-forwarding the same upstream message produces
    a fresh msg_id every time — so two forwards of identical text get
    two source labels that differ only in the middle segment and slip
    past find_by_source(). Searching by the trailing hash catches that
    case cheaply and short-circuits the summary + embed work."""
    if not hash8:
        return None
    with _conn() as c:
        row = c.execute(
            "SELECT * FROM documents "
            "WHERE type='text' AND source LIKE ? "
            "ORDER BY ingested_at ASC LIMIT 1",
            (f"%:{hash8}",),
        ).fetchone()
        return dict(row) if row else None


def find_by_filename(filename: str) -> dict | None:
    """Filename-level lookup. Matches both `tg-doc:<uniq>:<filename>`
    (live Telegram doc) and `local:<filename>` (orphan recovery) so
    files learned under one source label still dedupe when seen via
    the other path. Used by the retry queue / load filter to avoid
    cycling already-ingested files."""
    if not filename:
        return None
    with _conn() as c:
        # Exact tail match, not LIKE on the filename: "_" / "%" in a name
        # are LIKE wildcards (and LIKE is ASCII case-insensitive), so
        # "report_1.pdf" matched an already-learned "reportX1.pdf" and the
        # new file was skipped as already ingested.
        row = c.execute(
            "SELECT * FROM documents "
            "WHERE (source LIKE 'tg-doc:%' "
            "       AND substr(source, -(length(?1) + 1)) = ':' || ?1) "
            "   OR source = ?2 LIMIT 1",
            (filename, f"local:{filename}"),
        ).fetchone()
        return dict(row) if row else None


def find_youtube_docs() -> list[dict]:
    """All documents whose source is a YouTube URL. Caller (the
    /youtube_restub_rescan command) then per-doc inspects chunks for
    the loader's stub marker to identify failed-fetch placeholders
    left behind while yt-dlp was broken. SQL-only filter — chunk
    inspection lives in the vector store, not here."""
    with _conn() as c:
        rows = c.execute(
            "SELECT id, source, title FROM documents "
            "WHERE source LIKE 'http%youtube.com%' "
            "   OR source LIKE 'http%youtu.be%'"
        ).fetchall()
        return [dict(r) for r in rows]


def ingested_filename_set() -> set[str]:
    """Return every filename already represented in `documents`,
    derived from `tg-doc:<uniq>:<filename>` and `local:<filename>`
    sources.

    Built in ONE table scan so the retry-queue load filter can dedupe
    N candidates against a Python set instead of issuing N separate
    find_by_filename() LIKE-scan queries at startup (each opening its
    own connection). Same matching semantics as find_by_filename."""
    names: set[str] = set()
    with _conn() as c:
        rows = c.execute(
            "SELECT source FROM documents "
            "WHERE source LIKE 'tg-doc:%' OR source LIKE 'local:%'"
        ).fetchall()
    for r in rows:
        src = r["source"] or ""
        if src.startswith("local:"):
            names.add(src[len("local:"):])
        elif src.startswith("tg-doc:"):
            # tg-doc:<uniq>:<filename> — filename may itself contain ':'
            parts = src.split(":", 2)
            if len(parts) == 3 and parts[2]:
                names.add(parts[2])
    return names


_FORWARD_DIGEST_RE = re.compile(
    # Auto-aggregator emojis followed by a year — captures the daily
    # rollup pattern these forwarded summaries use. User-written notes
    # don't start with this combo.
    r"^\s*[📋📰📊📈]\s*\d{4}년|"
    # Plain '한국 목표가 ... 상승여력' / '한국 신고가' style stock
    # screener forwards (no emoji prefix).
    r"\d{4}년\s*\d{1,2}월\s*\d{1,2}일.*"
    r"(요약|한국\s*목표가|한국\s*신고가|상승여력|신저가|급등주|급락주)|"
    r"채널\s*요약|"
    r"Substack\s*요약|"
    # Bare-timestamp 'cards' that the forwarder sometimes drops.
    r"^\s*📅",
    re.IGNORECASE,
)


def find_forwarded_digests() -> list[dict]:
    """Return every doc that looks like an auto-forwarded channel
    digest: source comes from a Telegram message text ingest
    (`tg-msg:%`) AND the title matches the bracket/emoji digest
    pattern. User-written long pastes use the same source prefix but
    don't match the title shape, so this leaves them alone."""
    try:
        with _conn() as c:
            rows = c.execute(
                "SELECT id, source, type, title, summary, ingested_at "
                "FROM documents WHERE source LIKE 'tg-msg:%'"
            ).fetchall()
    except Exception:
        log.exception("find_forwarded_digests failed")
        return []
    out: list[dict] = []
    for row in rows:
        d = dict(row)
        title = (d.get("title") or "").strip()
        if title and _FORWARD_DIGEST_RE.search(title):
            out.append(d)
    return out


def recent(limit: int = 10) -> list[dict]:
    with _conn() as c:
        rows = c.execute(
            "SELECT id, source, type, title, ingested_at FROM documents "
            "ORDER BY ingested_at DESC LIMIT ?", (limit,),
        ).fetchall()
        return [dict(r) for r in rows]


def docs_since(cutoff_iso: str | None = None,
               limit: int = 100000) -> list[dict]:
    """Docs for the LLM-Wiki backfill: id, type, title, summary, source,
    metadata (parsed to dict), ingested_at — newest first. `cutoff_iso`
    (UTC ISO, matching the stored ingested_at) limits to recent docs;
    None = the whole corpus."""
    import json as _json
    with _conn() as c:
        if cutoff_iso:
            rows = c.execute(
                "SELECT id, type, title, summary, source, metadata, "
                "ingested_at FROM documents WHERE ingested_at >= ? "
                "ORDER BY ingested_at DESC LIMIT ?", (cutoff_iso, limit),
            ).fetchall()
        else:
            rows = c.execute(
                "SELECT id, type, title, summary, source, metadata, "
                "ingested_at FROM documents ORDER BY ingested_at DESC "
                "LIMIT ?", (limit,),
            ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        md = d.get("metadata")
        if md:
            try:
                d["metadata"] = _json.loads(md)
            except Exception:
                d["metadata"] = None
        out.append(d)
    return out


def last_ingested_at() -> str | None:
    """ISO timestamp of the most recently ingested doc, or None if empty.
    Used by import_channel --resume to pick up where a previous run left
    off after a hang/restart."""
    with _conn() as c:
        row = c.execute(
            "SELECT MAX(ingested_at) AS last FROM documents"
        ).fetchone()
        return row["last"] if row and row["last"] else None


def search_title(substring: str, limit: int = 20) -> list[dict]:
    """Case-insensitive title substring search. Returns full doc rows so
    callers don't need a follow-up get_doc per result. Includes metadata
    JSON when present."""
    with _conn() as c:
        rows = c.execute(
            "SELECT id, source, type, title, summary, obsidian_path, "
            "       ingested_at, metadata "
            "FROM documents "
            "WHERE title LIKE ? COLLATE NOCASE "
            "ORDER BY ingested_at DESC LIMIT ?",
            (f"%{substring}%", limit),
        ).fetchall()
        return [dict(r) for r in rows]


def documents_signature() -> tuple[int, str]:
    """(row count, newest ingested_at) — a cheap stand-in for "did the
    documents table change?".

    Exists so the dashboard can skip rebuilding its title→URL map on a
    tick where nothing was ingested; that rebuild is a full-table scan
    that holds the GIL and showed up inside a 40s event-loop stall
    (2026-09-16). Count alone is not enough — a re-ingest can replace a
    row's URL without changing the count — so the newest timestamp rides
    along. Both come off indexed aggregates.
    """
    with _conn() as c:
        row = c.execute(
            "SELECT COUNT(*) AS n, COALESCE(MAX(ingested_at), '') AS t "
            "FROM documents"
        ).fetchone()
    return (int(row["n"]), str(row["t"]))


def title_url_map() -> dict[str, str]:
    """One-shot {title: source_url} for every doc whose source is an
    http(s) URL. Built in a SINGLE scan so the dashboard can resolve a
    Q&A's source links by dict lookup instead of issuing one
    search_title() LIKE query per source per card on every 60-second
    regenerate — that per-source LIKE fan-out was pegging a worker
    thread at ~100% CPU around the clock (127 Q&As × N sources ×
    full-table LIKE, every minute). Newest doc wins on duplicate
    titles (ORDER BY ingested_at)."""
    out: dict[str, str] = {}
    with _conn() as c:
        rows = c.execute(
            "SELECT title, source FROM documents "
            "WHERE source LIKE 'http%' "
            "ORDER BY ingested_at ASC"
        ).fetchall()
    for r in rows:
        title = (r["title"] or "").strip()
        src = r["source"] or ""
        if title and src.startswith(("http://", "https://")):
            out[title] = src  # later (newer) row overwrites → newest wins
    return out


def title_date_map() -> dict[str, dict]:
    """One-shot {title: {"date": str, "kind": "원본"|"학습"}} for every doc.
    Prefers report_date (원본); falls back to ingested_at (학습, KST)."""
    import json as _json
    from datetime import timedelta
    _KST = timedelta(hours=9)
    out: dict[str, dict] = {}
    with _conn() as c:
        rows = c.execute(
            "SELECT title, ingested_at, metadata FROM documents "
            "ORDER BY ingested_at ASC"
        ).fetchall()
    for r in rows:
        title = (r["title"] or "").strip()
        if not title:
            continue
        date_str = ""
        kind = "학습"
        meta_raw = r["metadata"]
        if meta_raw:
            try:
                md = _json.loads(meta_raw) if isinstance(meta_raw, str) else meta_raw
                rd = (md.get("report_date") or "").strip()
                if rd:
                    date_str = rd
                    kind = "원본"
            except Exception:
                pass
        if not date_str:
            raw_ts = r["ingested_at"] or ""
            try:
                utc_dt = datetime.fromisoformat(raw_ts)
                date_str = (utc_dt + _KST).strftime("%Y-%m-%d")
            except Exception:
                date_str = raw_ts[:10]
        out[title] = {"date": date_str, "kind": kind}
    return out


def search_broad(substring: str, limit: int = 30) -> list[dict]:
    """Wider net than search_title — also looks in summary and metadata
    JSON (which holds company name + tags + report_date).

    Multi-token AND matching when the query contains whitespace: each
    space-separated token must appear somewhere in title / summary /
    metadata. This lets '미래 반도체' (with space) find the company
    '미래반도체' (no space) — both '미래' and '반도체' are substrings
    of the compound — and lets '데이터센터 전력' find docs that
    mention both terms anywhere. Title hits across more tokens rank
    higher; ties break by ingested_at DESC."""
    substring = (substring or "").strip()
    if not substring:
        return []
    tokens = substring.split()

    with _conn() as c:
        if len(tokens) == 1:
            # Single-token substring match. Sort purely by recency —
            # title-vs-body relevance ranking was confusing in practice
            # (오래된 글이 위로 오면서 최신 매칭이 묻혔다).
            pat = f"%{substring}%"
            rows = c.execute(
                "SELECT id, source, type, title, summary, obsidian_path, "
                "       ingested_at, metadata "
                "FROM documents "
                "WHERE title    LIKE ? COLLATE NOCASE "
                "   OR summary  LIKE ? COLLATE NOCASE "
                "   OR metadata LIKE ? COLLATE NOCASE "
                "ORDER BY ingested_at DESC "
                "LIMIT ?",
                (pat, pat, pat, limit),
            ).fetchall()
            return [dict(r) for r in rows]

        # Multi-token AND: every token must hit somewhere. Sort by
        # recency only (title-hit ranking removed for consistency
        # with the single-token branch).
        where_parts: list[str] = []
        where_vals: list[str] = []
        for tok in tokens:
            pat = f"%{tok}%"
            where_parts.append(
                "(title LIKE ? COLLATE NOCASE "
                "OR summary LIKE ? COLLATE NOCASE "
                "OR metadata LIKE ? COLLATE NOCASE)"
            )
            where_vals.extend([pat, pat, pat])
        where_sql = " AND ".join(where_parts)
        rows = c.execute(
            f"SELECT id, source, type, title, summary, obsidian_path, "
            f"       ingested_at, metadata "
            f"FROM documents WHERE {where_sql} "
            f"ORDER BY ingested_at DESC LIMIT ?",
            (*where_vals, limit),
        ).fetchall()
        return [dict(r) for r in rows]


def find_duplicates() -> list[list[dict]]:
    """Group docs whose normalized titles AND body_signatures both
    match. Two docs sharing a title but with different signatures
    (e.g. same company's separate DART disclosures) are treated as
    legitimately distinct and won't surface in /dedupe. Legacy rows
    with NULL body_signature bucket only with other NULL rows of
    the same title — keeps pre-fix duplicates discoverable without
    grouping them into signature-bearing rows on weak evidence."""
    with _conn() as c:
        rows = c.execute(
            "SELECT id, source, type, title, summary, ingested_at, "
            "       body_signature "
            "FROM documents"
        ).fetchall()
    groups: dict[tuple[str, str], list[dict]] = {}
    for r in rows:
        d = dict(r)
        key_title = _normalize_title(d.get("title") or "")
        if len(key_title) < 4:
            continue
        key = (key_title, d.get("body_signature") or "")
        groups.setdefault(key, []).append(d)
    return [g for g in groups.values() if len(g) >= 2]


def find_noise(min_summary_chars: int = 200) -> list[dict]:
    """Return text-type docs likely to be noise: short summaries, often
    accidental hashtags / questions saved by mistake."""
    with _conn() as c:
        rows = c.execute(
            "SELECT id, source, type, title, summary FROM documents "
            "WHERE type = 'text' "
            "AND length(coalesce(summary, '')) < ? "
            "ORDER BY ingested_at DESC",
            (min_summary_chars,),
        ).fetchall()
        return [dict(r) for r in rows]


def count() -> int:
    with _conn() as c:
        return c.execute("SELECT COUNT(*) FROM documents").fetchone()[0]


def usage_stats() -> dict:
    """Aggregate stats for the /usage command: totals, ingest velocity,
    type breakdown, latest doc."""
    # Cutoffs computed in Python with the SAME 'T'-separated isoformat
    # the rows are stored in (datetime.utcnow().isoformat()). SQLite's
    # datetime('now','-1 day') yields a SPACE separator, and since
    # 'T' > ' ' lexicographically, every row sharing the cutoff's
    # calendar date passed regardless of time — each window overcounted
    # by up to a full day.
    from datetime import datetime as _dt, timedelta as _td
    _now = _dt.utcnow()
    cut_24h = (_now - _td(days=1)).isoformat()
    cut_7d = (_now - _td(days=7)).isoformat()
    cut_30d = (_now - _td(days=30)).isoformat()
    with _conn() as c:
        total = c.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
        last_24h = c.execute(
            "SELECT COUNT(*) FROM documents WHERE ingested_at >= ?",
            (cut_24h,),
        ).fetchone()[0]
        last_7d = c.execute(
            "SELECT COUNT(*) FROM documents WHERE ingested_at >= ?",
            (cut_7d,),
        ).fetchone()[0]
        last_30d = c.execute(
            "SELECT COUNT(*) FROM documents WHERE ingested_at >= ?",
            (cut_30d,),
        ).fetchone()[0]
        type_rows = c.execute(
            "SELECT type, COUNT(*) c FROM documents "
            "GROUP BY type ORDER BY c DESC"
        ).fetchall()
        latest = c.execute(
            "SELECT title, ingested_at FROM documents "
            "ORDER BY ingested_at DESC LIMIT 1"
        ).fetchone()
    return {
        "total": total,
        "last_24h": last_24h,
        "last_7d": last_7d,
        "last_30d": last_30d,
        "types": [(r["type"], r["c"]) for r in type_rows],
        "latest_title": latest["title"] if latest else "(none)",
        "latest_at": latest["ingested_at"] if latest else "",
    }


def delete(doc_id: str) -> bool:
    with _wconn() as c:
        cur = c.execute("DELETE FROM documents WHERE id=?", (doc_id,))
        return cur.rowcount > 0


def delete_many(doc_ids: list[str]) -> int:
    """Bulk delete in ONE transaction/lock hold. /dedupe·/cleanup used to
    call delete() per doc — N lock acquisitions + N commits racing the
    ingest writers N times. One executemany is faster and can't be starved
    mid-batch. Returns rows deleted."""
    if not doc_ids:
        return 0
    with _wconn() as c:
        cur = c.executemany("DELETE FROM documents WHERE id=?",
                            [(i,) for i in doc_ids])
        return cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0


def update_title(doc_id: str, new_title: str) -> bool:
    """Rewrite a doc's title in place (chunks/summary/embeddings keep
    their doc_id, so search is unaffected). Used by the placeholder-
    title repair command to swap app-default titles ('PowerPoint
    프레젠테이션') for the source filename without re-ingesting."""
    if not doc_id or not new_title:
        return False
    with _wconn() as c:
        cur = c.execute(
            "UPDATE documents SET title=?, title_norm=? WHERE id=?",
            (new_title, _normalize_title(new_title), doc_id))
        return cur.rowcount > 0


def find_by_title_exact(title: str, limit: int = 1000) -> list[dict]:
    """All docs whose title exactly equals `title` (case-insensitive).
    Used to enumerate placeholder-title docs ('PowerPoint 프레젠테이션')
    for bulk repair."""
    with _conn() as c:
        rows = c.execute(
            "SELECT id, source, type, title FROM documents "
            "WHERE title = ? COLLATE NOCASE LIMIT ?",
            (title, limit),
        ).fetchall()
        return [dict(r) for r in rows]

