"""Knowledge-graph trial store (kg-gen inspired).

Atomic factual triples (src — relation → dst) extracted from documents,
kept in their OWN SQLite DB (data/kg.db) so the trial is isolated and
trivially removable. If it proves useful it folds into the Phase 2 wiki
fact-table. SQLite-only, no GPU, no new heavy deps — extraction reuses the
existing Gemini stack (see agent/kg_extract.py).
"""
import json
import logging
import os
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from .. import config

_TOK_RE = re.compile(r"[\w가-힣]+", re.UNICODE)

# Junk-entity check (kept here, in the dependency-light store, so both the
# extractor and purge_junk share ONE definition without importing the
# heavy gemini stack). Drops: pure numbers/% ("0.0%"), Claude/agent
# metadata (anything containing "claude"), and generic standalone terms
# (exact-match — specific multiword names like "미국 달러 지수" survive).
_JUNK_ENT_RE = re.compile(r"^[\d.,%\-+~/()\s]+$")
_ENT_STOP = {
    "claude", "claude tag", "claudetag", "@claude", "tag", "ai", "llm",
    "gpt", "정부", "중국", "미국", "유럽", "한국", "일본", "세계", "전세계",
    "글로벌", "시장", "기업", "회사", "업계", "산업", "국가", "지역",
    "전체", "기타", "관련", "내용",
    # 2026-08-20 (user decision): "투자자" ranked 1,162 edges on the
    # dashboard's 주요 개체 chips despite being a generic role noun of
    # exactly the same character as 시장/기업/업계 already listed here.
    # Exact-match only, so "기관투자자" / "투자자 보호" still survive.
    "투자자", "투자자들",
    # Analyst ratings, not entities — "BUY" sat at 1,186 edges on the
    # 주요 개체 chips (2026-08-20). Exact-match, so a real ticker or
    # company that merely contains these letters is unaffected.
    "buy", "sell", "hold",
    # 2026-08-27 (사용자 "모두 커밋" 승인): BUY/SELL/HOLD 정리 때 영어만
    # 지우고 같은 부류의 한글 판정어가 그대로 남아 있었다 — 상위 400 검토
    # 에서 합계 약 12,000 엣지. 정확 일치라 "매수세"·"상향돌파" 등 복합어는
    # 살아남는다. 외국인·개인·기관(수급 주체)은 별도 확인 전까지 보류.
    "매수", "증가", "하락", "상승", "높음", "있음", "확대", "감소",
    "true", "전문가", "개선", "해당 없음", "해당", "없음", "상향",
    "강세", "지속", "급증", "낮음", "유지", "긍정적", "흑자 전환",
    "견조", "호조", "급락", "급등", "필자", "약세", "컨센서스 상회",
    # 2026-08-27 추가 확정 (사용자: "이것도 모두 지워져") — 보류했던 수급
    # 주체 셋(외국인 719 · 개인 328 · 기관 302)과, 정확-일치라 살아남는다고
    # 보고했던 복합 판정어들까지.
    "외국인", "개인", "기관",
    "매수세", "상향돌파", "급등주", "전문가그룹",
    # forward_listener URL-only curation channel names — never real
    # entities. Leaked in via _notify_unsupported_urls notices before
    # the ingest-side drop pattern existed (818-edge "getfeed"
    # incident, 2026-07-20).
    "getfeed", "benineb9",
}


def is_junk_entity(e: str) -> bool:
    e = (e or "").strip()
    if len(e) < 2 or _JUNK_ENT_RE.match(e):
        return True
    low = e.lower()
    return "claude" in low or low in _ENT_STOP


# Entity canonicalization (graphify-inspired, 2026-07-29 review): without
# this, "삼성전자"/"삼성 전자"/"삼성전자(주)" extract as three distinct
# nodes with no shared edges, silently fragmenting the graph. Same
# normalization idea as wiki.py's _dedup_key for topic names, kept local
# here (not imported) so kg.py stays a self-contained, trivially-removable
# trial store per the module docstring.
# English suffixes only as a whole WORD at the END of the name (2026-12-01).
# The old pattern stripped them anywhere: "Incyte"→"yte", "Lincoln"→"Loln",
# "Incheon"→"heon", and "Intel Corporation"→"Intel oration" (so it never
# joined "Intel"). Korean forms stay position-free, as before.
_CORP_SUFFIXES = re.compile(
    r"(주식회사|\(주\)|㈜)"
    r"|\s*,?\s*\b(?:Inc|Corp|Corporation|Co\.,?\s*Ltd|Ltd)\b\.?\s*$",
    re.IGNORECASE)


# Cross-script aliases (2026-08-20, user chose the ENGLISH form as
# canonical). The format-only normalization above cannot merge these —
# "엔비디아" and "NVIDIA" share no characters — so the graph carried both
# as separate top nodes (엔비디아 3,315 vs NVIDIA 1,759 on the 주요 개체
# chips, likewise OpenAI/오픈AI, Meta/메타, SpaceX/스페이스X).
# Deliberately a CURATED 1:1 transliteration list, NOT an automatic
# synonym merger — everything else in this module is format-only exactly
# because collapsing on meaning can fuse genuinely distinct entities.
# Only pairs seen carrying BOTH spellings in the live graph are listed.
# To extend: add one line, keyed by the canon form (lowercased, spaces
# and ·/-/_ stripped) of the variant to fold away.
_ENTITY_ALIASES = {
    "엔비디아": "NVIDIA",
    "오픈ai": "OpenAI",
    "스페이스x": "SpaceX",
    "앤트로픽": "Anthropic",
    # 2026-08-27 일괄 승인분 (상위 400 개체 전수 검토, 양쪽 표기 실존 확인).
    # 외국 기업 → 영문 대표 (기존 정책), 한국 기업/지수 → 한글 대표.
    # 키는 _norm_token 결과 형태(소문자·공백 제거)여야 한다.
    "애플": "Apple",
    "구글": "Google",
    "알파벳": "Alphabet",
    "마이크론": "Micron",
    "microntechnology": "Micron",
    "마이크로소프트": "Microsoft",
    "ms": "Microsoft",              # 사용자 확정: 이 코퍼스에서 MS=Microsoft
    "테슬라": "Tesla",
    "아마존": "Amazon",
    "인텔": "Intel",
    "샌디스크": "Sandisk",
    "딥시크": "DeepSeek",
    "모건스탠리": "Morgan Stanley",
    "오라클": "Oracle",
    "리비안": "Rivian",
    "브로드컴": "Broadcom",
    "코어위브": "CoreWeave",
    "앤스로픽": "Anthropic",        # 앤트로픽의 변형 음차 (425 엣지 실존)
    "naver": "네이버",
    "kospi": "코스피",
    "skhynix": "SK하이닉스",
    "하이닉스": "SK하이닉스",
    "skt": "SK텔레콤",
    "lselectric": "LS일렉트릭",
    "현대자동차": "현대차",
    "트럼프대통령": "트럼프",
    "도널드트럼프": "트럼프",
    "릴리": "일라이 릴리",
    "국제유가": "유가",
    # "메타" is the one entry that isn't purely a transliterated company
    # name — bare 메타 is also the ordinary Korean prefix for "meta-", so
    # folding it merges ~1,895 edges that may not all be about the
    # company. Raised with the user and included on their explicit call
    # (2026-08-20): in an investment-research corpus where 메타 (1,895)
    # sits directly beside Meta (1,721), the standalone form is the
    # company in practice. If a "메타버스"-style false merge ever shows
    # up on the 주요 개체 chips, drop this line — but note the merge
    # rewrites edge rows, so the original 메타 strings are not
    # recoverable without re-extracting those documents.
    "메타": "Meta",
}


def _norm_token(s: str) -> str:
    # \s 는 Cf(format) 문자를 잡지 못한다: '삼성\u200b전자'가 삼성전자와
    # 다른 노드로 갈라지는 걸 2026-08-27 재현 확인. zero-width/bidi/BOM/
    # soft-hyphen/NBSP 를 구분자와 함께 접는다. (ingest 쪽은 textnorm 이
    # 같은 정리를 하지만, kg 는 자립 모듈 규칙상 import 없이 인라인 —
    # 과거에 이미 저장된 오염 개체도 부팅 머지 스윕이 이걸로 접는다.)
    return re.sub(
        r"[\s_\-·\u200b\u200c\u200e\u200f\u2060\ufeff\u00ad\u180e"
        r"\u202a-\u202e\u2066-\u2069\u00a0\u202f\u2007]+",
        "", s or "").lower()


# canon_key → the display string that MUST win. merge_duplicate_entities
# otherwise picks the most-used variant, which would keep the Korean
# spelling (엔비디아 outnumbers NVIDIA ~2:1) and undo the choice above.
_ALIAS_CANONICAL = {_norm_token(v): v for v in _ENTITY_ALIASES.values()}


# Bare names that must NOT absorb their "<name> Inc./Corporation" form: the
# bare string is usually a common word or a different entity in this
# corpus (News=뉴스, Target=목표주가, SDI=삼성SDI, M3=Apple 칩, S-1=SEC 서류,
# B-=신용등급, Reliance=Reliance Industries, Nasdaq=지수 …). Picked by the
# owner from the 285-group dry run on 2026-12-01 (21 names, ~140 edges);
# see docs/incidents/kg-canonicalization-and-aliases.md. Removing a name
# later does not undo a merge the boot sweep already wrote.
_NO_SUFFIX_MERGE = {_norm_token(x) for x in (
    "News", "Block", "Compass", "Reliance", "Pool", "MITSUBISHI", "SDI",
    "Nasdaq", "M3", "Target", "Cactus", "CHOI SANG HO", "Siri", "B-", "NC",
    "S-1", "Interface", "Across", "Valve", "Waters", "Pickle",
)}


def _canon_key(name: str) -> str:
    stripped = _CORP_SUFFIXES.sub("", name or "")
    k = _norm_token(stripped)
    # A bare name that is also a common word / a different entity keeps its
    # suffixed company form SEPARATE (see _NO_SUFFIX_MERGE).
    if k in _NO_SUFFIX_MERGE and stripped.strip() != (name or "").strip():
        k = _norm_token(name or "")
    # Fold a known cross-script variant onto the English canonical's key
    # so both spellings resolve to one graph node — at insert time via
    # _resolve_entity, and retroactively via merge_duplicate_entities.
    alias = _ENTITY_ALIASES.get(k)
    if alias:
        k = _norm_token(alias)
    return _APPROVED.get(k, k)


# Pairs the owner approved one by one (/wiki_dedup ok): {key: key it became}.
# Same effect as a line in _ENTITY_ALIASES, kept in data/ because they come
# from a chat answer. Always one step: approve_alias() flattens chains.
_APPROVED: dict[str, str] = {}
_APPROVED_PATH = config.DATA_DIR / "kg_aliases.json"


def _load_approved() -> None:
    try:
        d = json.loads(_APPROVED_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return
    except (OSError, ValueError):
        log.exception("kg_aliases.json unreadable: approved pairs not applied")
        return
    _APPROVED.update(d["keys"])
    for k, v in d["show"].items():
        _ALIAS_CANONICAL.setdefault(k, v)


def approve_alias(name: str, canonical: str) -> bool:
    """Treat `name` as `canonical` from now on; the boot sweep rewrites the
    edges already stored (irreversible). False = they were one already."""
    a, z = _canon_key(name), _canon_key(canonical)
    if not a or not z or a == z:
        return False
    for k, v in _APPROVED.items():
        if v == a:
            _APPROVED[k] = z
    _APPROVED[a] = z
    _ALIAS_CANONICAL.setdefault(z, canonical)
    keep = set(_APPROVED.values())
    tmp = _APPROVED_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(
        {"keys": _APPROVED,
         "show": {k: v for k, v in _ALIAS_CANONICAL.items() if k in keep}},
        ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, _APPROVED_PATH)
    return True


def edge_counts(names) -> dict[str, int]:
    """Edges that carry each exact name. Read-only."""
    with _conn() as c:
        return {n: c.execute("SELECT (SELECT count(*) FROM edges WHERE src=?)"
                             " + (SELECT count(*) FROM edges WHERE dst=?)",
                             (n, n)).fetchone()[0] for n in names}


# Relation canonicalization (graphify-inspired, 2026-08-09 review): same
# fragmentation problem as entity names, one level down — Gemini extracts
# a freeform relation string per triple, so "works_at" / "works at" /
# "Works-At" fork into separate-looking edges on the dashboard even though
# they're the same relation, just formatted differently. Deliberately
# format-only (whitespace/case/separator normalization), NOT a synonym
# merger — "employed_by" and "works_at" are genuine synonyms but this does
# NOT merge them, for the same reason context_for()'s docstring gives for
# entities: merging on meaning (not just formatting) risks collapsing
# distinct relations an LLM pass would need to judge case-by-case.
def _canon_relation_key(rel: str) -> str:
    return re.sub(r"[\s_\-·]+", "", (rel or "")).lower()

log = logging.getLogger(__name__)

_KST = timezone(timedelta(hours=9))
_DB = config.DATA_DIR / "kg.db"
_load_approved()


@contextmanager
def _conn():
    c = sqlite3.connect(_DB, timeout=30)
    c.execute("PRAGMA journal_mode=WAL")
    c.row_factory = sqlite3.Row
    try:
        yield c
        c.commit()
    finally:
        c.close()


@contextmanager
def _rconn():
    """Read-only connection for the dashboard/render read paths.

    These reads used _conn(), whose close can checkpoint the WAL and so
    TOUCHES kg.db-wal's mtime — and kg_render's _pre_signature includes
    that mtime. The result: rendering the KG page changed the very
    fingerprint that decides whether the page needs rendering, so it
    re-rendered every 15s tick forever (found 2026-08-26 while verifying
    the dashboard-freeze fix; on the live 646k-edge graph that loop burns
    ~1s of SQL per tick). mode=ro cannot write anything, so reads leave
    every file's mtime alone — and as a bonus can never contend for the
    write lock the bot's ingest needs.
    """
    c = sqlite3.connect(f"file:{_DB}?mode=ro", uri=True, timeout=30)
    c.row_factory = sqlite3.Row
    try:
        yield c
    finally:
        c.close()


_inited = False


def init() -> None:
    # Run the DDL once per process. Every read path used to call init() →
    # repeated CREATE…IF NOT EXISTS each grabs a brief write lock, which
    # contends with concurrent ingest writes (and across processes) →
    # 'database is locked'. After the first success it's a no-op.
    global _inited
    if _inited:
        return
    with _conn() as c:
        c.execute(
            "CREATE TABLE IF NOT EXISTS edges("
            " id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " src TEXT NOT NULL, rel TEXT NOT NULL, dst TEXT NOT NULL,"
            " doc_id TEXT, confidence REAL DEFAULT 0.5, ts TEXT)"
        )
        c.execute("CREATE INDEX IF NOT EXISTS idx_kg_src ON edges(src)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_kg_dst ON edges(dst)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_kg_doc ON edges(doc_id)")
        # Same triple from the same doc shouldn't pile up on re-extract.
        c.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_kg_uniq "
                  "ON edges(src, rel, dst, doc_id)")
        # norm_key → the first-seen (or merge-chosen) display string for
        # that normalized entity. New extractions resolve through this so
        # "삼성전자"/"삼성 전자" land on the same node instead of forking.
        c.execute(
            "CREATE TABLE IF NOT EXISTS entity_canon("
            " norm_key TEXT PRIMARY KEY, canonical TEXT NOT NULL)")
        # Same idea, one level down: norm_key → canonical relation string,
        # so "works_at"/"works at"/"Works-At" share one edge label.
        c.execute(
            "CREATE TABLE IF NOT EXISTS relation_canon("
            " norm_key TEXT PRIMARY KEY, canonical TEXT NOT NULL)")
    _inited = True


def _resolve_entity(c: sqlite3.Connection, name: str) -> str:
    """Map an entity string to its canonical display form. First variant
    seen for a normalized key wins and is remembered; later variants
    (different spacing/corp suffix) resolve to that same string."""
    key = _canon_key(name)
    if not key:
        return name
    # A pinned cross-script canonical wins over whatever was recorded
    # first, so an alias added later takes effect immediately instead of
    # waiting for the next boot's merge_duplicate_entities sweep.
    pinned = _ALIAS_CANONICAL.get(key)
    if pinned:
        c.execute(
            "INSERT INTO entity_canon(norm_key, canonical) VALUES(?,?) "
            "ON CONFLICT(norm_key) DO UPDATE SET canonical=excluded.canonical",
            (key, pinned))
        return pinned
    row = c.execute(
        "SELECT canonical FROM entity_canon WHERE norm_key=?", (key,)
    ).fetchone()
    if row:
        return row["canonical"]
    c.execute(
        "INSERT OR IGNORE INTO entity_canon(norm_key, canonical) "
        "VALUES(?,?)", (key, name))
    return name


def _resolve_relation(c: sqlite3.Connection, rel: str) -> str:
    """Map a relation string to its canonical display form. Same
    first-seen-wins pattern as _resolve_entity."""
    key = _canon_relation_key(rel)
    if not key:
        return rel
    row = c.execute(
        "SELECT canonical FROM relation_canon WHERE norm_key=?", (key,)
    ).fetchone()
    if row:
        return row["canonical"]
    c.execute(
        "INSERT OR IGNORE INTO relation_canon(norm_key, canonical) "
        "VALUES(?,?)", (key, rel))
    return rel


def add_edges(doc_id: str, triples: list[dict]) -> int:
    """triples = [{src, rel, dst, confidence}]. Returns inserted count
    (duplicates ignored via the unique index)."""
    init()
    now = datetime.now(_KST).isoformat(timespec="seconds")
    # 영구 무시(대시보드 🗑) 처리된 트리플은 재추출돼도 다시 넣지 않음.
    from . import kg_ignore
    try:
        _ignored = kg_ignore.all_sigs()
    except Exception:
        _ignored = set()
    n = 0
    with _conn() as c:
        for t in triples:
            src = (t.get("src") or "").strip()
            rel = (t.get("rel") or "").strip()
            dst = (t.get("dst") or "").strip()
            if not src or not rel or not dst:
                continue
            src = _resolve_entity(c, src)
            dst = _resolve_entity(c, dst)
            rel = _resolve_relation(c, rel)
            if kg_ignore.sig(src, rel, dst) in _ignored:
                continue
            try:
                cur = c.execute(
                    "INSERT OR IGNORE INTO edges(src,rel,dst,doc_id,"
                    "confidence,ts) VALUES(?,?,?,?,?,?)",
                    (src, rel, dst, doc_id,
                     float(t.get("confidence") or 0.5), now))
                n += cur.rowcount
            except Exception:
                pass
    return n


def clear_doc(doc_id: str) -> None:
    init()
    with _conn() as c:
        c.execute("DELETE FROM edges WHERE doc_id=?", (doc_id,))


def purge_junk() -> int:
    """Delete edges whose subject/object is a junk entity (Claude/agent
    metadata, generic terms, numbers) per the extractor's stoplist —
    one-time cleanup of edges added before the filter. Returns rows removed."""
    init()
    with _conn() as c:
        rows = c.execute("SELECT id, src, dst FROM edges").fetchall()
        bad = [r["id"] for r in rows
               if is_junk_entity(r["src"]) or is_junk_entity(r["dst"])]
        for i in range(0, len(bad), 500):
            ids = bad[i:i + 500]
            c.execute(
                f"DELETE FROM edges WHERE id IN ({','.join('?' * len(ids))})",
                ids)
    if bad:
        log.info("kg purge_junk: removed %d junk edges", len(bad))
    return len(bad)


def merge_duplicate_entities() -> int:
    """One-time-per-boot cleanup (same pattern as purge_junk): canonicalize
    existing edges whose src/dst are spacing/corp-suffix variants of the
    same entity ('삼성전자' vs '삼성 전자' vs '삼성전자(주)') so they share
    one graph node instead of forking into disconnected duplicates.
    New extractions since 2026-07-29 already resolve through
    _resolve_entity at insert time; this sweeps up anything from before
    that (or anything add_edges hasn't seen yet). Idempotent — safe to
    run every boot. Returns edge-reference rows rewritten.

    Commits ONE canon group (norm_key) per transaction instead of the
    whole sweep at once — a single multi-thousand-row transaction would
    hold the write lock long enough to push concurrent add_edges() past
    its 30s busy_timeout, and add_edges() swallows that OperationalError
    silently (bare except), which was a real data-loss risk on any boot
    that overlapped with active ingest."""
    init()
    with _conn() as c:
        names = [r[0] for r in c.execute(
            "SELECT e FROM (SELECT src AS e FROM edges "
            "UNION SELECT dst AS e FROM edges)")]
    groups: dict[str, list[str]] = {}
    for name in names:
        key = _canon_key(name)
        if key:
            groups.setdefault(key, []).append(name)
    merged = 0
    # Singles first, in batches. Nearly every group has exactly one
    # variant (429,882 of them on the live graph), and the old loop
    # opened a fresh connection + transaction for EACH one just to write
    # a single INSERT OR IGNORE — ~430k connection open/commit/close
    # round-trips, which made this boot sweep run for many minutes on a
    # 2-vCPU box while contending with the bot's own writes. Batching
    # them keeps the point of the per-group commits below (never hold
    # the write lock long enough to push a concurrent add_edges() past
    # its 30s busy_timeout) because each chunk is still a short, bounded
    # transaction.
    #
    # A lone variant whose key has a pinned alias canonical (only "엔비디아"
    # edges, no "NVIDIA" yet) goes through the rewrite loop, not the
    # singles batch — otherwise the owner-approved alias never reached
    # those edges until some later "NVIDIA" edge happened to arrive.
    def _needs_rewrite(k: str, v: list[str]) -> bool:
        pinned = _ALIAS_CANONICAL.get(k)
        return len(v) > 1 or (pinned is not None and v[0] != pinned)
    singles = [(k, v[0]) for k, v in groups.items()
               if not _needs_rewrite(k, v)]
    multis = {k: v for k, v in groups.items() if _needs_rewrite(k, v)}
    _CHUNK = 5000
    for i in range(0, len(singles), _CHUNK):
        with _conn() as c:
            c.executemany(
                "INSERT OR IGNORE INTO entity_canon(norm_key, canonical)"
                " VALUES(?,?)", singles[i:i + _CHUNK])
    for key, variants in multis.items():
        with _conn() as c:
            counts = {
                v: c.execute(
                    "SELECT count(*) FROM edges WHERE src=? OR dst=?",
                    (v, v)).fetchone()[0]
                for v in variants
            }
            # Most-used variant wins; shortest string breaks ties (usually
            # the unadorned form, e.g. "삼성전자" over "삼성전자(주)").
            # A pinned cross-script canonical (_ENTITY_ALIASES) overrides
            # the count — otherwise the more frequent Korean spelling
            # would win and the alias would never take effect.
            canonical = (_ALIAS_CANONICAL.get(key)
                         or sorted(variants,
                                   key=lambda v: (-counts[v], len(v)))[0])
            c.execute(
                "INSERT INTO entity_canon(norm_key, canonical) VALUES(?,?) "
                "ON CONFLICT(norm_key) DO UPDATE SET canonical=excluded.canonical",
                (key, canonical))
            var_set = set(variants)
            placeholders = ",".join("?" * len(variants))
            rows = c.execute(
                f"SELECT id, src, dst FROM edges "
                f"WHERE src IN ({placeholders}) OR dst IN ({placeholders})",
                variants + variants).fetchall()
            # One UPDATE per row covering BOTH columns — a row whose src
            # AND dst are both variants of the same entity (self-referencing
            # edge) used to be visited twice (once per column) as two
            # separate UPDATEs; if the second collided with an existing
            # canonical triple, the DELETE fallback discarded the row even
            # though the first UPDATE had already landed correctly.
            for row in rows:
                new_src = canonical if row["src"] in var_set else row["src"]
                new_dst = canonical if row["dst"] in var_set else row["dst"]
                if new_src == row["src"] and new_dst == row["dst"]:
                    continue
                try:
                    c.execute(
                        "UPDATE edges SET src=?, dst=? WHERE id=?",
                        (new_src, new_dst, row["id"]))
                    merged += 1
                except sqlite3.IntegrityError:
                    # Canonical form of this exact triple already exists
                    # (from the same doc) — this row is now a pure
                    # duplicate, drop it instead of erroring.
                    c.execute(
                        "DELETE FROM edges WHERE id=?", (row["id"],))
    if merged:
        log.info("kg merge_duplicate_entities: canonicalized %d refs", merged)
    return merged


def merge_duplicate_relations() -> int:
    """One-time-per-boot cleanup, same pattern as merge_duplicate_entities
    but for the `rel` column: canonicalize existing edges whose relation
    strings are formatting variants of each other ('works_at' vs
    'works at' vs 'Works-At'). New extractions already resolve through
    _resolve_relation at insert time; this sweeps up anything from before
    that. Simpler than the entity sweep — `rel` is a single column, so no
    self-referencing-row double-visit case to worry about. Idempotent —
    safe to run every boot. Returns edge rows rewritten."""
    init()
    with _conn() as c:
        rels = [r[0] for r in c.execute("SELECT DISTINCT rel FROM edges")]
    groups: dict[str, list[str]] = {}
    for rel in rels:
        key = _canon_relation_key(rel)
        if key:
            groups.setdefault(key, []).append(rel)
    merged = 0
    # Singles first, in batches. Nearly every group has exactly one
    # variant (429,882 of them on the live graph), and the old loop
    # opened a fresh connection + transaction for EACH one just to write
    # a single INSERT OR IGNORE — ~430k connection open/commit/close
    # round-trips, which made this boot sweep run for many minutes on a
    # 2-vCPU box while contending with the bot's own writes. Batching
    # them keeps the point of the per-group commits below (never hold
    # the write lock long enough to push a concurrent add_edges() past
    # its 30s busy_timeout) because each chunk is still a short, bounded
    # transaction.
    singles = [(k, v[0]) for k, v in groups.items() if len(v) == 1]
    multis = {k: v for k, v in groups.items() if len(v) > 1}
    _CHUNK = 5000
    for i in range(0, len(singles), _CHUNK):
        with _conn() as c:
            c.executemany(
                "INSERT OR IGNORE INTO relation_canon(norm_key, canonical)"
                " VALUES(?,?)", singles[i:i + _CHUNK])
    for key, variants in multis.items():
        with _conn() as c:
            counts = {
                v: c.execute(
                    "SELECT count(*) FROM edges WHERE rel=?", (v,)
                ).fetchone()[0]
                for v in variants
            }
            canonical = sorted(variants, key=lambda v: (-counts[v], len(v)))[0]
            c.execute(
                "INSERT INTO relation_canon(norm_key, canonical) VALUES(?,?) "
                "ON CONFLICT(norm_key) DO UPDATE SET canonical=excluded.canonical",
                (key, canonical))
            for v in variants:
                if v == canonical:
                    continue
                rows = c.execute(
                    "SELECT id FROM edges WHERE rel=?", (v,)).fetchall()
                for row in rows:
                    try:
                        c.execute(
                            "UPDATE edges SET rel=? WHERE id=?",
                            (canonical, row["id"]))
                        merged += 1
                    except sqlite3.IntegrityError:
                        # Canonical form of this exact triple already exists
                        # (from the same doc) — pure duplicate, drop it.
                        c.execute(
                            "DELETE FROM edges WHERE id=?", (row["id"],))
    if merged:
        log.info("kg merge_duplicate_relations: canonicalized %d refs", merged)
    return merged


def docs_with_edges() -> set:
    """doc_ids that already have extracted edges — so /kg_extract skips
    re-processing them."""
    init()
    with _conn() as c:
        return {r[0] for r in c.execute(
            "SELECT DISTINCT doc_id FROM edges WHERE doc_id IS NOT NULL")}


def neighbors(entity: str, limit: int = 40) -> list[dict]:
    """Edges where `entity` appears as subject or object (substring)."""
    init()
    like = f"%{entity}%"
    with _conn() as c:
        rows = c.execute(
            "SELECT src,rel,dst,confidence,doc_id FROM edges "
            "WHERE src LIKE ? OR dst LIKE ? "
            "ORDER BY confidence DESC LIMIT ?",
            (like, like, limit)).fetchall()
    return [dict(r) for r in rows]


def top_entities(limit: int = 15) -> list[dict]:
    init()
    with _rconn() as c:
        rows = c.execute(
            "SELECT e AS name, count(*) AS deg FROM ("
            " SELECT src AS e FROM edges UNION ALL SELECT dst AS e FROM edges"
            ") GROUP BY e ORDER BY deg DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


def topic_pair_counts(norm2key: dict[str, str],
                      limit: int = 200000) -> list[tuple[str, str, int]]:
    """Exact topic<->topic relation counts for the Universe map.

    Replaces "sample N edges, then check in Python whether both ends
    happen to be wiki topics". That sample wastes almost everything it
    reads: only ~2% of edges have a wiki topic at BOTH ends (2,124 topics
    against 494,694 entities), so a 30,000-edge sample surfaced ~640
    pairs. Pushing the condition into SQL finds every qualifying pair
    instead — measured on a 706,226-row copy of the live graph, 370ms for
    14,991 pairs versus 123ms for the sample's 640.

    It also moves the per-edge work off Python: sqlite3 releases the GIL
    while a statement runs, so this scans the graph without holding up the
    event loop the way the row-by-row loop did.

    `norm2key` maps a NORMALIZED entity name to its topic key (the caller
    owns that normalization — it includes wiki aliases). Matching uses
    lower(trim(...)), which agrees with the caller's normalizer for every
    name that has no doubled inner whitespace.

    READ-ONLY, like edges_for_entity: no init() call, so the dashboard
    render never takes kg.db's write lock while the bot is ingesting. The
    TEMP table lives in the connection's own temp space, not in kg.db.
    """
    if not norm2key:
        return []
    path = config.DATA_DIR / "kg.db"
    if not path.exists():
        return []
    try:
        c = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30)
    except Exception:
        log.warning("kg.topic_pair_counts: cannot open kg.db", exc_info=True)
        return []
    try:
        c.execute("CREATE TEMP TABLE _t(n TEXT PRIMARY KEY, k TEXT)")
        c.executemany("INSERT OR IGNORE INTO _t(n,k) VALUES(?,?)",
                      list(norm2key.items()))
        rows = c.execute(
            "SELECT a.k, b.k, COUNT(*) FROM edges e"
            " JOIN _t a ON a.n = lower(trim(e.src))"
            " JOIN _t b ON b.n = lower(trim(e.dst))"
            " WHERE a.k <> b.k GROUP BY a.k, b.k"
            " ORDER BY COUNT(*) DESC LIMIT ?", (limit,)).fetchall()
    except Exception:
        log.warning("kg.topic_pair_counts failed", exc_info=True)
        return []
    finally:
        c.close()
    # (a,b) and (b,a) are the same undirected pair — fold them. The SQL
    # LIMIT counts DIRECTED rows, so it is set far above the expected
    # count (~15k undirected, i.e. ~30k directed on the live graph): if it
    # ever truncated between a pair's two directions, that pair's weight
    # would silently come out short. Truncation only ever drops the
    # weakest rows, which _LINK_CAP discards anyway.
    folded: dict[tuple[str, str], int] = {}
    for a, b, w in rows:
        key = (a, b) if a < b else (b, a)
        folded[key] = folded.get(key, 0) + int(w or 0)
    return [(a, b, w) for (a, b), w in
            sorted(folded.items(), key=lambda kv: kv[1], reverse=True)]


def edges_for_entity(name: str, limit: int = 1200) -> list[dict]:
    """All edges where src OR dst == name exactly (the chip's full degree
    set), confidence-desc. Powers the dashboard 'click a 주요 개체 chip →
    see ALL its relations' (not just the top-3000-by-confidence subset).

    READ-ONLY — must NOT call init(). This runs in the dashboard SERVER
    process; init()'s CREATE TABLE/INDEX is a write-lock that collides with
    the bot writing kg.db during ingest → 'database is locked'. The table
    already exists (created by the bot), so a plain SELECT is enough; if it
    somehow doesn't, we return [] gracefully."""
    if not name:
        return []
    try:
        with _conn() as c:
            rows = c.execute(
                "SELECT id,src,rel,dst,confidence,doc_id,ts FROM edges "
                "WHERE src=? OR dst=? ORDER BY confidence DESC, ts DESC LIMIT ?",
                (name, name, int(limit))).fetchall()
        return [dict(r) for r in rows]
    except Exception:
        return []


def edges_by_ids(ids) -> list[dict]:
    """Fetch specific edges by id (read-only, no init/DDL). Used to keep
    ★/메모/알람-표시된 엣지를 초기 렌더 상위-N 밖이어도 포함시키기 위함
    (그래야 '중요만/메모만' 필터가 안 깨짐)."""
    iids = []
    for i in ids:
        try:
            iids.append(int(i))
        except (TypeError, ValueError):
            continue
    if not iids:
        return []
    try:
        with _conn() as c:
            ph = ",".join("?" * len(iids))
            rows = c.execute(
                f"SELECT id,src,rel,dst,confidence,doc_id,ts FROM edges "
                f"WHERE id IN ({ph})", iids).fetchall()
        return [dict(r) for r in rows]
    except Exception:
        return []


def delete_edge(edge_id) -> dict | None:
    """Delete one edge by id — powers the dashboard 🗑. READ/WRITE but does
    NOT call init(): this runs in the dashboard SERVER process and init()'s
    CREATE TABLE/INDEX would grab a write-lock that contends with the bot
    writing kg.db during ingest → 'database is locked'. The table already
    exists.

    Returns the deleted {src, rel, dst} (so the caller can add it to the
    permanent-ignore list), or None if the id was bad / not found / error."""
    try:
        eid = int(edge_id)
    except (TypeError, ValueError):
        return None
    try:
        with _conn() as c:
            row = c.execute(
                "SELECT src,rel,dst FROM edges WHERE id=?", (eid,)).fetchone()
            if not row:
                return None
            c.execute("DELETE FROM edges WHERE id=?", (eid,))
        return {"src": row["src"], "rel": row["rel"], "dst": row["dst"]}
    except Exception:
        return None


def all_edges(limit: int = 3000, order: str = "conf",
             offset: int = 0, date_prefix: str | None = None,
             min_conf: float | None = None) -> list[dict]:
    """Every edge for the dashboard KG view. order='conf' (confidence-desc)
    or 'date' (ts-desc — KG page 최신순 default, so the 1200-row cap keeps
    truly-recent low-confidence edges instead of only the highest-
    confidence subset). offset supports the KG page's '더 보기' pagination
    past the initial page.

    order='recent' is the same intent as 'date' but free: edges are only
    ever appended, so the INTEGER PRIMARY KEY already runs in insertion
    order and SQLite can walk it backwards. 'conf' and 'date' sort on
    unindexed columns, so both pay SCAN + "USE TEMP B-TREE FOR ORDER BY"
    over the whole table — measured on a 705,877-row copy of the live
    graph, 30,000 rows cost 473ms by confidence versus 58ms by id, and the
    gap widens with the limit. Use 'recent' for anything that just wants a
    large recent slice (the Universe map); keep 'conf'/'date' where the
    exact ordering is what the user asked for.

    date_prefix/min_conf (2026-08-20): server-side filters for the KG
    page's 날짜/신뢰도 selects. Client-side filtering only saw the rows
    already loaded into the DOM — at 646k edges and 5,000 per '더 보기'
    click, reaching an old date meant ~130 clicks. ts is a KST ISO
    string, so a plain prefix match ("2026", "2026-08", "2026-08-10")
    selects year/month/day without date parsing; both stamp shapes
    ("...T10:00:00+09:00" and legacy bare dates) match. Caller
    validates the prefix shape; values are bound parameters."""
    init()
    if order == "recent":
        order_sql = "id DESC"
    elif order == "date":
        order_sql = "ts DESC, confidence DESC"
    else:
        order_sql = "confidence DESC, ts DESC"
    where, params = [], []
    if date_prefix:
        where.append("ts LIKE ?")
        params.append(date_prefix + "%")
    if min_conf is not None:
        where.append("confidence >= ?")
        params.append(min_conf)
    where_sql = (" WHERE " + " AND ".join(where)) if where else ""
    with _rconn() as c:
        rows = c.execute(
            f"SELECT id,src,rel,dst,confidence,doc_id,ts FROM edges"
            f"{where_sql} ORDER BY {order_sql} LIMIT ? OFFSET ?",
            (*params, limit, offset)).fetchall()
    return [dict(r) for r in rows]


def count_edges(date_prefix: str | None = None,
                min_conf: float | None = None) -> int:
    """COUNT(*) under the same filters as all_edges — the paginated
    '더 보기 (n/total)' label needs the filtered total, and the
    unfiltered case is a ~2ms replacement for stats() when only the
    edge count is wanted (stats() also computes the 420ms distinct-
    entity UNION the caller would throw away)."""
    init()
    where, params = [], []
    if date_prefix:
        where.append("ts LIKE ?")
        params.append(date_prefix + "%")
    if min_conf is not None:
        where.append("confidence >= ?")
        params.append(min_conf)
    where_sql = (" WHERE " + " AND ".join(where)) if where else ""
    with _rconn() as c:
        return int(c.execute(
            f"SELECT COUNT(*) FROM edges{where_sql}", params).fetchone()[0])


def date_histogram() -> list[tuple[str, int]]:
    """(YYYY-MM-DD, edge count) for every calendar day in the graph.
    Baked into the static KG page so the 연/월/일 selects can offer every
    date that actually has relations — deriving options from loaded DOM
    rows only offered dates present in the newest few thousand edges."""
    init()
    with _rconn() as c:
        rows = c.execute(
            "SELECT substr(ts,1,10) AS day, COUNT(*) FROM edges "
            "WHERE ts IS NOT NULL AND length(ts) >= 10 "
            "GROUP BY day ORDER BY day").fetchall()
    return [(r[0], int(r[1])) for r in rows]


def edge_by_id(edge_id) -> dict | None:
    """Single edge by primary key (for dashboard memo/alarm cards)."""
    init()
    try:
        eid = int(edge_id)
    except (TypeError, ValueError):
        return None
    with _conn() as c:
        r = c.execute(
            "SELECT id,src,rel,dst,confidence,doc_id FROM edges WHERE id=?",
            (eid,)).fetchone()
    return dict(r) if r else None


# Entity-name index for context_for (2026-12-23). The old query ran
# REPLACE(LOWER(..)) LIKE over every edge, both columns, per token, on
# EVERY Q&A — 3.3s on a 1M-edge synthetic graph. Distinct entity names
# are far fewer than edges, so the substring match runs over them in a
# private in-memory SQLite db, and the edges come back through the src/dst
# indexes. Kept fresh incrementally by edge id; the boot sweeps rewrite
# names in place (UPDATE, ids unchanged), so it is also rebuilt in full
# every _NAME_FULL_SEC. A stale name only costs an empty lookup.
import threading as _threading
import time as _time

_NAME_LOCK = _threading.Lock()
_NAME_DB: sqlite3.Connection | None = None
_NAME_STATE = {"last_id": 0, "built": 0.0}
_NAME_FULL_SEC = 3600
_IN_CHUNK = 400


def _name_db_refresh(c: sqlite3.Connection) -> sqlite3.Connection:
    """Bring the in-memory name table up to date. Caller holds _NAME_LOCK."""
    global _NAME_DB
    now = _time.time()
    if _NAME_DB is None or now - _NAME_STATE["built"] > _NAME_FULL_SEC:
        db = sqlite3.connect(":memory:", check_same_thread=False)
        db.execute("CREATE TABLE names(name TEXT PRIMARY KEY, nk TEXT)")
        top = c.execute("SELECT COALESCE(MAX(id),0) FROM edges").fetchone()[0]
        db.executemany(
            "INSERT OR IGNORE INTO names VALUES(?, REPLACE(LOWER(?),' ',''))",
            ((r[0], r[0]) for r in c.execute(
                "SELECT src FROM edges WHERE id<=? UNION "
                "SELECT dst FROM edges WHERE id<=?", (top, top))))
        db.commit()
        _NAME_DB = db
        _NAME_STATE.update(last_id=top, built=now)
        return db
    rows = c.execute(
        "SELECT id,src,dst FROM edges WHERE id>? ORDER BY id",
        (_NAME_STATE["last_id"],)).fetchall()
    if rows:
        _NAME_DB.executemany(
            "INSERT OR IGNORE INTO names VALUES(?, REPLACE(LOWER(?),' ',''))",
            [(n, n) for r in rows for n in (r[1], r[2])])
        _NAME_DB.commit()
        _NAME_STATE["last_id"] = rows[-1][0]
    return _NAME_DB


def _context_for_scan(c, toks: list[str], limit: int) -> list[dict]:
    """The original full-scan query — the fallback if the index fails."""
    clause = " OR ".join(
        ["REPLACE(LOWER(src),' ','') LIKE ? "
         "OR REPLACE(LOWER(dst),' ','') LIKE ?"] * len(toks))
    params: list = []
    for t in toks:
        s = "%" + t.lower().replace(" ", "") + "%"
        params += [s, s]
    params.append(int(limit))
    rows = c.execute(
        f"SELECT src,rel,dst,confidence FROM edges WHERE ({clause}) "
        "AND confidence >= 0.6 ORDER BY confidence DESC LIMIT ?",
        params).fetchall()
    return [dict(r) for r in rows]


def _context_for_indexed(c, toks: list[str], limit: int) -> list[dict]:
    with _NAME_LOCK:
        db = _name_db_refresh(c)
        clause = " OR ".join(["nk LIKE ?"] * len(toks))
        names = [r[0] for r in db.execute(
            f"SELECT name FROM names WHERE {clause}",
            ["%" + t.lower().replace(" ", "") + "%" for t in toks])]
    if not names:
        return []
    # Same rows as the scan: conf >= 0.6, src OR dst matched, best first.
    # Each chunk returns its own top `limit`, so the merged top is exact.
    found: dict[int, tuple] = {}
    for i in range(0, len(names), _IN_CHUNK):
        part = names[i:i + _IN_CHUNK]
        qs = ",".join("?" * len(part))
        for col in ("src", "dst"):
            for r in c.execute(
                    f"SELECT id,src,rel,dst,confidence FROM edges "
                    f"WHERE {col} IN ({qs}) AND confidence >= 0.6 "
                    f"ORDER BY confidence DESC LIMIT ?",
                    (*part, int(limit))):
                found[r[0]] = r
    best = sorted(found.values(), key=lambda r: (-r[4], r[0]))[:int(limit)]
    return [{"src": r[1], "rel": r[2], "dst": r[3], "confidence": r[4]}
            for r in best]


def context_for(query: str, limit: int = 12) -> list[dict]:
    """High-confidence edges whose subject/object overlaps the query's
    tokens — injected into answers so the LLM sees relevant relationships.
    Returns [] when the graph is empty or nothing matches (₩0, local).

    Matching is slug-insensitive (spaces stripped + lowercased on both
    sides) so stored variants like "삼성 전기"/"SAMSUNG" still match a
    "삼성전기"/"samsung" query — recall without touching stored data.
    Read-time only; no entity canonicalization is written back (that would
    risk over-merging distinct fine-grained entities)."""
    init()
    toks = [t for t in _TOK_RE.findall(query or "") if len(t) >= 2][:8]
    if not toks:
        return []
    with _rconn() as c:
        try:
            return _context_for_indexed(c, toks, limit)
        except Exception:
            log.warning("kg context_for index failed — full scan",
                        exc_info=True)
        try:
            return _context_for_scan(c, toks, limit)
        except sqlite3.OperationalError:
            return []


def stats() -> dict:
    init()
    with _rconn() as c:
        edges = c.execute("SELECT count(*) FROM edges").fetchone()[0]
        docs = c.execute(
            "SELECT count(DISTINCT doc_id) FROM edges").fetchone()[0]
        ents = c.execute(
            "SELECT count(*) FROM (SELECT src FROM edges "
            "UNION SELECT dst FROM edges)").fetchone()[0]
    return {"edges": edges, "docs": docs, "entities": ents}
