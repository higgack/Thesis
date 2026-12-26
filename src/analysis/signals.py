"""🧪 알파랩 — daily mention signals from the KG (₩0, no LLM).

Owner request 2026-12-14: the dashboard was a place to LOOK at what came
in; this turns the same data into numbers that can be analysed and tested
(the AlphaLab method — github.com/morganstanley/MSML, projects/alpha-lab —
applied to our corpus). The heavy experimenting happens on the owner's
`~/stock` side; this module only produces the input it reads:

    data/alpha/signals.db          the aggregate (stock may read it, ro)
    data/alpha/mentions_daily.csv  date · entity · docs · late_docs · edges
                                   · new_links · first_seen  (≥3 docs total)
    data/alpha/coverage.csv        per-day ingested vs KG-extracted docs
    data/alpha/checks.json         the point-in-time checks below

POINT-IN-TIME (the AlphaLab "Critic" rule — no peeking at the future):
  * A row's date is the KST day the KG recorded the edge (`edges.ts`, set
    at insert = when we KNEW it), never the article's publish date.
  * Edges whose doc arrived >LATE_DAYS before extraction (backfills,
    /kg_extract of old docs) are counted separately as `late_docs` and
    left out of the surge score: they say "we re-read something old",
    not "this is in the news".
  * Entities are keyed by kg._canon_key (format-only + the hand-curated
    alias list), the same key the boot merge sweep uses, so later merges
    don't split history. Stop-list entities are dropped at READ time, so
    adding a stop word applies to all history at once.
  * Days with nothing collected, or with KG extraction far below what was
    ingested (budget cap hit, bot down), are flagged: a quiet day there is
    MISSING data, not "no news".

Incremental by `edges.id` (AUTOINCREMENT; the boot sweeps UPDATE rows in
place and never re-insert, and `ts` is the insert time, so ids and dates
advance together). Work per run is capped and paced so the one-off
backfill of the whole graph never holds the GIL for long — see AGENTS.md
「씹힘」. Runs in a worker thread from the bot's scheduler.
"""
from __future__ import annotations

import csv
import json
import logging
import os
import re
import sqlite3
import time
from contextlib import contextmanager
from datetime import date as _date, datetime, timedelta, timezone

from .. import config
from ..store import kg as _kg

log = logging.getLogger(__name__)

KST = timezone(timedelta(hours=9))
DIR = config.DATA_DIR / "alpha"
DB = DIR / "signals.db"
_KG_DB = config.DATA_DIR / "kg.db"
_META_DB = config.DATA_DIR / "meta.db"

BATCH = 5000            # edges per transaction
RUN_CAP = 100_000       # edges per scheduler run (backfill paces itself)
BATCH_PAUSE_SEC = 0.2   # let the event loop breathe between batches
LATE_DAYS = 2           # doc ingested this long before extraction → late
EXPORT_MIN_DOCS = 3     # entities with fewer docs in total stay out of CSV
LOW_COVERAGE = 0.5      # KG docs / ingested docs below this → flagged day
SURGE_RECENT = 7        # days
SURGE_BASE = 28         # days before the recent window
SURGE_MIN_RECENT = 3    # docs in the recent window to qualify
SURGE_MIN_SCORE = 1.5   # below this it is not a surge, just busy

_SCHEMA = """
CREATE TABLE IF NOT EXISTS state(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS ent(
  key TEXT PRIMARY KEY, name TEXT NOT NULL, first_date TEXT NOT NULL,
  docs INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS daily(
  date TEXT NOT NULL, key TEXT NOT NULL,
  docs INTEGER NOT NULL DEFAULT 0, late_docs INTEGER NOT NULL DEFAULT 0,
  edges INTEGER NOT NULL DEFAULT 0, new_links INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY(date, key)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idx_daily_key ON daily(key, date);
CREATE TABLE IF NOT EXISTS open_ment(
  date TEXT, key TEXT, doc TEXT, PRIMARY KEY(date, key, doc)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS pairs(
  a TEXT, b TEXT, PRIMARY KEY(a, b)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS day_docs(
  date TEXT, doc TEXT, late INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY(date, doc)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS bf_done(
  doc TEXT PRIMARY KEY, n INTEGER NOT NULL, at TEXT NOT NULL) WITHOUT ROWID;
"""

# Tables rebuild() writes; bf_done and the backfill state stay in place.
_REBUILT = ("ent", "daily", "open_ment", "pairs", "day_docs")


@contextmanager
def _conn(path=None):
    DIR.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(path or DB, timeout=30)
    c.execute("PRAGMA journal_mode=WAL")
    try:
        c.executescript(_SCHEMA)
        yield c
        c.commit()
    finally:
        c.close()


@contextmanager
def _ro(path):
    c = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30)
    try:
        yield c
    finally:
        c.close()


@contextmanager
def _rconn():
    """Read-only view of signals.db for the renderers (never writes, so it
    never moves the file's mtime the render fingerprint is keyed on)."""
    with _ro(DB) as c:
        c.row_factory = sqlite3.Row
        yield c


def _state(c, k: str, default: str = "") -> str:
    r = c.execute("SELECT v FROM state WHERE k=?", (k,)).fetchone()
    return r[0] if r else default


def _set_state(c, k: str, v) -> None:
    c.execute("INSERT INTO state(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE "
              "SET v=excluded.v", (k, str(v)))


def _kst_date(ts: str) -> str | None:
    """`edges.ts` is KST isoformat with offset (kg.add_edges). Anything
    shorter than a date is undated."""
    if not ts or len(ts) < 10:
        return None
    try:
        d = datetime.fromisoformat(ts)
    except ValueError:
        return None
    if d.tzinfo is not None:
        d = d.astimezone(KST)
    return d.date().isoformat()


def _utc_naive_to_kst(ts: str) -> datetime | None:
    """meta.db `ingested_at` is naive UTC (datetime.utcnow())."""
    try:
        d = datetime.fromisoformat(ts)
    except (TypeError, ValueError):
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.astimezone(KST)


def _ingested_map(doc_ids: list[str]) -> dict[str, datetime]:
    out: dict[str, datetime] = {}
    if not doc_ids or not _META_DB.exists():
        return out
    try:
        with _ro(_META_DB) as m:
            for i in range(0, len(doc_ids), 900):
                part = doc_ids[i:i + 900]
                q = ",".join("?" * len(part))
                for did, at in m.execute(
                        f"SELECT id, ingested_at FROM documents WHERE id IN ({q})",
                        part):
                    d = _utc_naive_to_kst(at)
                    if d:
                        out[did] = d
    except sqlite3.Error:
        log.warning("alpha: meta.db lookup failed (late flag skipped)",
                    exc_info=True)
    return out


def _display(key: str, name: str) -> str:
    return _kg._ALIAS_CANONICAL.get(key, name)


def live_start(*, store: bool = True) -> str:
    """KST day the KG started recording as documents arrived — the date of
    its first edge. Docs that arrived before it (2026-05-06~06-23, 45,575
    docs, VM 실측 2026-12-16) were extracted later by kg_backfill and are
    dated by ARRIVAL, not by extraction: the edge ts of a backfilled doc is
    the day we re-read it, which would pile months of news onto one day.
    Cached in state — backfill edges are inserted later, so MIN(ts) never
    moves back, but a fresh signals.db re-reads it once."""
    if DB.exists():
        with _rconn() as c:
            v = _state(c, "live_start")
        if v:
            return v
    if not _KG_DB.exists():
        return ""
    with _ro(_KG_DB) as k:
        ts = k.execute("SELECT MIN(ts) FROM edges").fetchone()[0] or ""
    d = _kst_date(ts) or ""
    if d and store:           # read paths (dashboard) never write signals.db
        with _conn() as c:
            _set_state(c, "live_start", d)
    return d


def _apply_batch(c, rows, *, live: str = "",
                 prelive: bool = False) -> tuple[int, int, int]:
    """rows = [(id, src, dst, doc_id, ts)]. Returns (max_id, undated,
    skipped). A doc that ARRIVED before `live` is dated by its arrival
    day (point-in-time: we had the text that day) and is never late. With
    prelive=False such edges are skipped and counted — they wait for
    rebuild(), which folds them in arrival order so first_date and
    new_links come out right (folding them in id order would credit a
    May pair to the December day it was re-read)."""
    docs = sorted({r[3] for r in rows if r[3]})
    ing = _ingested_map(docs)
    undated = skipped = 0
    max_date = ""
    for eid, src, dst, doc_id, ts in rows:
        at = ing.get(doc_id or "")
        if live and at is not None and at.date().isoformat() < live:
            if not prelive:
                skipped += 1
                continue
            day, doc, late = at.date().isoformat(), doc_id, 0
        else:
            day = _kst_date(ts or "")
            if not day:
                undated += 1
                continue
            doc = doc_id or f"edge:{eid}"
            late = 0
            if at is not None:
                try:
                    if datetime.fromisoformat(ts).astimezone(KST) - at > \
                            timedelta(days=LATE_DAYS):
                        late = 1
                except ValueError:
                    pass
        max_date = max(max_date, day)
        c.execute("INSERT OR IGNORE INTO day_docs(date,doc,late) VALUES(?,?,?)",
                  (day, doc, late))
        _fold_names(c, day, doc, late, src, dst)
    if max_date:
        # Dedup memory only needs the open day(s): ts advances with id. One
        # doc's edges are one add_edges transaction (contiguous ids), so only
        # the batch's LAST doc can continue into the next batch — keep it.
        keep = (_date.fromisoformat(max_date) - timedelta(days=1)).isoformat()
        last = rows[-1][3] or f"edge:{rows[-1][0]}"
        c.execute("DELETE FROM open_ment WHERE date < ? AND doc != ?",
                  (keep, last))
    return max(r[0] for r in rows), undated, skipped


def _fold_names(c, day: str, doc: str, late: int, src, dst) -> None:
    keys = []
    for name in (src, dst):
        name = (name or "").strip()
        if not name or _kg.is_junk_entity(name):
            keys.append(None)
            continue
        key = _kg._canon_key(name)
        if not key:
            keys.append(None)
            continue
        keys.append(key)
        c.execute("INSERT OR IGNORE INTO ent(key,name,first_date) "
                  "VALUES(?,?,?)", (key, _display(key, name), day))
        c.execute("INSERT INTO daily(date,key,edges) VALUES(?,?,1) "
                  "ON CONFLICT(date,key) DO UPDATE SET edges=edges+1",
                  (day, key))
        cur = c.execute("INSERT OR IGNORE INTO open_ment(date,key,doc) "
                        "VALUES(?,?,?)", (day, key, doc))
        if cur.rowcount == 1:
            c.execute("UPDATE daily SET docs=docs+1, late_docs=late_docs+? "
                      "WHERE date=? AND key=?", (late, day, key))
            c.execute("UPDATE ent SET docs=docs+1 WHERE key=?", (key,))
    a, b = keys
    if a and b and a != b:
        lo, hi = (a, b) if a < b else (b, a)
        cur = c.execute("INSERT OR IGNORE INTO pairs(a,b) VALUES(?,?)",
                        (lo, hi))
        if cur.rowcount == 1:
            c.execute("UPDATE daily SET new_links=new_links+1 "
                      "WHERE date=? AND key IN (?,?)", (day, a, b))


def update(run_cap: int = RUN_CAP) -> dict:
    """Fold new KG edges into the daily table. Blocking — call via
    asyncio.to_thread. Returns {'added', 'last_id', 'max_id', 'caught_up'}.
    Edges of docs that arrived before live_start() are skipped here and
    folded by rebuild() once kg_backfill has extracted them all."""
    if not _KG_DB.exists():
        return {"added": 0, "last_id": 0, "max_id": 0, "caught_up": True}
    added = 0
    live = live_start()
    with _ro(_KG_DB) as k:
        max_id = k.execute("SELECT COALESCE(MAX(id),0) FROM edges").fetchone()[0]
    with _conn() as c:
        last = int(_state(c, "last_edge_id", "0") or 0)
    while added < run_cap and last < max_id:
        with _ro(_KG_DB) as k:
            rows = k.execute(
                "SELECT id, src, dst, doc_id, ts FROM edges WHERE id > ? "
                "ORDER BY id LIMIT ?", (last, BATCH)).fetchall()
        if not rows:
            break
        with _conn() as c:
            new_last, undated, skipped = _apply_batch(c, rows, live=live)
            _set_state(c, "last_edge_id", new_last)
            for k_, v in (("undated", undated), ("prelive_waiting", skipped)):
                if v:
                    _set_state(c, k_, int(_state(c, k_, "0") or 0) + v)
            _set_state(c, "updated_at",
                       datetime.now(KST).isoformat(timespec="seconds"))
        last = new_last
        added += len(rows)
        time.sleep(BATCH_PAUSE_SEC)
    caught_up = last >= max_id
    with _conn() as c:
        _set_state(c, "max_seen_id", max_id)
    if added:
        log.info("alpha: +%d edges (last id %d / %d)%s", added, last, max_id,
                 "" if caught_up else " — backfill continues next run")
    return {"added": added, "last_id": last, "max_id": max_id,
            "caught_up": caught_up}


def _prelive_docs(live: str) -> list[str]:
    """Doc ids that arrived before `live` (KST day), oldest first."""
    if not live or not _META_DB.exists():
        return []
    utc = (datetime.fromisoformat(live).replace(tzinfo=KST)
           .astimezone(timezone.utc).replace(tzinfo=None).isoformat())
    with _ro(_META_DB) as m:
        return [r[0] for r in m.execute(
            "SELECT id FROM documents WHERE ingested_at < ? "
            "ORDER BY ingested_at, id", (utc,))]


def rebuild() -> dict:
    """Re-fold the whole graph in DATE order: docs that arrived before
    live_start() first (by arrival), then the live edges by id. Built in
    a side file so the dashboard never reads a half-built table, then
    copied into signals.db in ONE transaction. Blocking, paced."""
    live = live_start()
    side = DIR / "signals.rebuild.db"
    for suf in ("", "-wal", "-shm"):
        try:
            os.remove(f"{side}{suf}")
        except FileNotFoundError:
            pass
    with _ro(_KG_DB) as k:
        max_id = k.execute("SELECT COALESCE(MAX(id),0) FROM edges").fetchone()[0]
    pre = _prelive_docs(live)
    n_pre = n_live = undated = 0
    for i in range(0, len(pre), 400):
        part = pre[i:i + 400]
        rank = {d: j for j, d in enumerate(part)}
        q = ",".join("?" * len(part))
        with _ro(_KG_DB) as k:
            rows = k.execute(
                "SELECT id, src, dst, doc_id, ts FROM edges WHERE id <= ? "
                f"AND doc_id IN ({q})", (max_id, *part)).fetchall()
        if not rows:
            continue
        rows.sort(key=lambda r: (rank[r[3]], r[0]))
        with _conn(side) as c:
            _apply_batch(c, rows, live=live, prelive=True)
        n_pre += len(rows)
        time.sleep(BATCH_PAUSE_SEC)
    last = 0
    while last < max_id:
        with _ro(_KG_DB) as k:
            rows = k.execute(
                "SELECT id, src, dst, doc_id, ts FROM edges WHERE id > ? "
                "AND id <= ? ORDER BY id LIMIT ?",
                (last, max_id, BATCH)).fetchall()
        if not rows:
            break
        with _conn(side) as c:
            last, u, sk = _apply_batch(c, rows, live=live)
        undated += u
        n_live += len(rows) - sk
        time.sleep(BATCH_PAUSE_SEC)
    with _conn() as c:
        c.execute("ATTACH DATABASE ? AS r", (str(side),))
        for t in _REBUILT:
            c.execute(f"DELETE FROM {t}")
            c.execute(f"INSERT INTO {t} SELECT * FROM r.{t}")
        _set_state(c, "last_edge_id", max_id)
        _set_state(c, "undated", undated)
        _set_state(c, "prelive_waiting", 0)
        n_done = c.execute("SELECT COUNT(*) FROM bf_done").fetchone()[0]
        _set_state(c, "bf_rebuilt_n", n_done)
        _set_state(c, "bf_rebuilt_at",
                   datetime.now(KST).isoformat(timespec="seconds"))
        c.commit()
        c.execute("DETACH DATABASE r")
    for suf in ("", "-wal", "-shm"):
        try:
            os.remove(f"{side}{suf}")
        except FileNotFoundError:
            pass
    log.info("alpha: rebuilt — %d pre-live + %d live edges (to id %d)",
             n_pre, n_live, max_id)
    return {"rebuilt": True, "prelive_edges": n_pre, "live_edges": n_live}


def extractor_status() -> tuple[str, str] | None:
    """The KG moved from Gemini to Claude (2026-12-26, agent/kg_batch):
    edges per doc before vs after. A model that lists more or fewer facts
    moves every mention count without any news behind it."""
    from ..agent import kg_batch
    st = kg_batch.engine_stats()
    new, old = st.get("claude"), st.get("before")
    if not new or not old or not old["docs"]:
        return None
    a = old["edges"] / old["docs"]
    head = f"{new['since']}부터 Claude가 추출 · 문서당 관계 수 이전 {a:.1f}개"
    if new["docs"] < 200:
        return "info", head + f" (Claude 표본 {new['docs']}건, 200건부터 비교)"
    b = new["edges"] / new["docs"]
    pct = (b / a - 1) * 100 if a else 0
    return ("warn" if abs(pct) > 25 else "info",
            head + f" → 이후 {b:.1f}개({pct:+.0f}%). 차이가 크면 전환일 "
            "전후의 급증·급감은 뉴스가 아니라 모델 차이일 수 있음")


def backfill_status() -> tuple[str, str]:
    """(status, detail) for the checks list — the dashboard and /alpha
    show where the past-doc backfill stands without anyone asking."""
    live = live_start(store=False)
    st = {}
    if DB.exists():
        with _rconn() as c:
            st = {r["k"]: r["v"] for r in c.execute("SELECT k, v FROM state")}
            done = c.execute("SELECT COUNT(*) FROM bf_done").fetchone()[0]
    else:
        done = 0
    if st.get("bf_rebuilt_at"):
        return ("info", f"{live} 이전 문서 {done:,}건을 나중에 추출해 도착일로 "
                f"반영({st['bf_rebuilt_at'][:10]}) · 엔티티 이름은 추출 당시 "
                "표기 기준")
    if not done and not st.get("bf_pending"):
        return ("info", f"KG 시작({live or '?'}) 이전 문서는 아직 집계 전")
    pend = int(st.get("bf_pending") or 0)
    why = st.get("bf_note", "")
    return ("info", f"{live} 이전 문서 추출 중 — 완료 {done:,} · 남음 {pend:,}"
            + (f" · {why}" if why else "")
            + " · 끝나면 한 번에 도착일 기준으로 반영(그 전엔 화면 그대로)")


def rebuild_due() -> bool:
    """kg_backfill finished (nothing left to extract) and its docs are not
    yet folded in."""
    if not DB.exists():
        return False
    with _rconn() as c:
        if _state(c, "bf_complete") != "1":
            return False
        n = c.execute("SELECT COUNT(*) FROM bf_done").fetchone()[0]
        return n > 0 and str(n) != _state(c, "bf_rebuilt_n")


# ── read side ───────────────────────────────────────────────────────────

def _today() -> str:
    return datetime.now(KST).date().isoformat()


# Alpha-only noise (2026-12-15, user: "실제 주식과 관계가 없거나 알아보기 어려운
# 종류의 키워드는 앞으로 제외"). The KG keeps these nodes — only the Alpha
# surfaces (언급 급증 · 처음 등장 · mentions_daily.csv · Telegram Top 10) drop
# them, by SHAPE, not by a name list: a list never catches next week's date.
_NOISE_RES = (
    ("날짜", re.compile(
        r"^(\d{4}\s*년\s*)?(\d{1,2}\s*월\s*)?(\d{1,2}\s*일)?$"
        r"|^\d{4}[-./]\d{1,2}([-./]\d{1,2})?$"
        r"|^(\d{4}\s*년?\s*)?[1-4]\s*분기$|^[1-4]Q\s*\d{2,4}$"
        # 2026-12-18 (user: "2029년 상반기 같은건 왜 아직 나와"): half-years,
        # year-start/end, H1/FY labels, and a date + 이후/까지-type tail.
        r"|^(\d{4}\s*년?\s*)?(상|하)\s*반기$"
        r"|^\d{4}\s*년\s*(초|말|중반?|연초|연말)$"
        r"|^(?:[12]H|H[12])\s*'?\d{2,4}$|^\d{2,4}\s*[12]H$|^FY\s*'?\d{2,4}$"
        r"|^\d{4}\s*년(\s*\d{1,2}\s*월)?(\s*\d{1,2}\s*일)?\s*(이후|이전|까지|부터|중)$",
        re.I)),
    # Needs a currency sign, a currency word or a Korean magnitude — so a
    # company like "3M" is not an amount.
    # 2026-12-18 (user: "35억 달러 이상 같은건 왜 아직 나와"): an amount
    # with a size qualifier (약·최대 … 이상·규모·가량) is still an amount.
    ("금액", re.compile(
        r"^(?:약|최대|최소|총|무려)?\s*"
        r"(?:[$₩€¥]\s*\d[\d.,]*\s*(?:k|m|b|bn|million|billion|trillion|조|억|만)?"
        r"|\d[\d.,]*\s*(?:조|억|만|천)?\s*(?:달러|원|엔|위안|유로|usd|krw|dollars?)"
        r"|\d[\d.,]*\s*(?:조|억|만|천))"
        r"\s*(?:이상|이하|미만|초과|이내|규모|수준|가량|정도|안팎|내외|대)?\s*$", re.I)),
    # 2026-12-16: an amount written with Korean numerals ("수천억 엔",
    # "수십조 원") carries no digit. Needs a magnitude AND a currency word,
    # or two magnitudes, so a lone word like "수천" is not dropped. Two
    # characters ending in 원 are places/names (수원), not amounts — VM 실측.
    ("금액", re.compile(
        r"^(?!.원$)(?:(?:수|몇)(?:십|백|천)?\s*(?:조|억|만)\s*(?:원|달러|엔|위안|유로|불)?"
        r"|(?:수|몇|십|백|천)(?:십|백|천)?\s*(?:조|억|만)?\s*(?:원|달러|엔|위안|유로|불))$")),
    # Chart jargon ("b 눌림"): a technical-analysis term, alone or after a
    # one-letter label. A company name never has that shape.
    ("기술용어", re.compile(
        r"^(?:[A-Za-z]\s*)?(?:눌림목?|돌파|반등|이평선?|지지선?|저항선?|"
        r"골든\s*크로스|데드\s*크로스|역배열|정배열|박스권|매물대|갭\s*상승|갭\s*하락)$",
        re.I)),
    ("보고서", re.compile(r"보고서.*\d|\d.*보고서")),
    ("분류명", re.compile(r"/")),
)


def noise_reason(name: str) -> str | None:
    """Why an Alpha surface drops this name, or None. Pure digits and the
    KG stop list stay with _kg.is_junk_entity."""
    n = (name or "").strip()
    if not n:
        return None
    for why, rx in _NOISE_RES:
        if rx.search(n) if why in ("보고서", "분류명") else rx.match(n):
            return why
    return None


def _junk(name: str) -> bool:
    return _kg.is_junk_entity(name) or noise_reason(name) is not None


# Cross-script duplicates (2026-12-15, user: "Nscale, 엔스케일처럼 한글과
# 영문으로 똑같은건 둘중에 더 높은 순위 하나만"). The KG's curated alias list
# (kg._ENTITY_ALIASES) only knows pairs someone added; new names like
# Nscale/엔스케일 arrive as two keys. Display-only merge, three conditions:
# one name has Hangul and the other none, the consonant skeletons match
# (엔스케일 → NSKL = Nscale), and the 35-day daily series move together.
_L0 = "KKNTTLMPPSS JJJKTPH"            # 19 initial consonants
_T0 = " KKKNNNTLLLLLLLLMPPTTNTTKTPH"   # 28 finals (index 0 = none)
_LAT = (("ch", "J"), ("sh", "S"), ("ph", "P"), ("th", "T"), ("ck", "K"))
_LAT1 = {**dict.fromkeys("bpfv", "P"), **dict.fromkeys("ckqg", "K"),
         **dict.fromkeys("dt", "T"), **dict.fromkeys("lr", "L"),
         **dict.fromkeys("sz", "S"), "x": "KS", "m": "M", "n": "N",
         "j": "J", "h": "H"}


def _has_hangul(s: str) -> bool:
    return any("\uac00" <= ch <= "\ud7a3" for ch in s)


def _skeleton(name: str) -> str:
    out = []
    low = (name or "").lower()
    for a, b in _LAT:
        low = low.replace(a, b)
    for ch in low:
        if "\uac00" <= ch <= "\ud7a3":
            code = ord(ch) - 0xAC00
            out.append(_L0[code // 588].strip())
            out.append(_T0[code % 28].strip())
        elif ch.isdigit() or ch in "JSPTK":
            out.append(ch)
        else:
            out.append(_LAT1.get(ch, ""))
    sk = "".join(out)
    return re.sub(r"(.)\1+", r"\1", sk)


def _corr(a: list[int], b: list[int]) -> float:
    n = min(len(a), len(b))
    if n < 3:
        return 0.0
    a, b = a[-n:], b[-n:]
    ma, mb = sum(a) / n, sum(b) / n
    va = sum((x - ma) ** 2 for x in a)
    vb = sum((y - mb) ** 2 for y in b)
    if not va or not vb:
        return 0.0
    return sum((x - ma) * (y - mb) for x, y in zip(a, b)) / (va * vb) ** 0.5


def same_across_scripts(n1: str, n2: str, s1: list[int], s2: list[int]) -> bool:
    if _has_hangul(n1) == _has_hangul(n2):
        return False
    k1, k2 = _skeleton(n1), _skeleton(n2)
    if min(len(k1), len(k2)) < 3:
        return False
    from difflib import SequenceMatcher
    return (SequenceMatcher(None, k1, k2).ratio() >= 0.8
            and _corr(s1, s2) >= 0.5)


def _dedupe_scripts(rows: list[dict], today: str,
                    dropped: list | None) -> list[dict]:
    """Keep the higher-ranked of each cross-script pair (rows are ranked)."""
    ser = series([r["key"] for r in rows], 35, today)
    kept: list[dict] = []
    for r in rows:
        twin = next((k for k in kept if same_across_scripts(
            k["name"], r["name"], ser.get(k["key"], []),
            ser.get(r["key"], []))), None)
        if twin is None:
            kept.append(r)
        elif dropped is not None:
            dropped.append((r["name"], f"한/영 중복 → {twin['name']}"))
    return kept


def _drop_noise(rows, dropped: list | None) -> list:
    out = []
    for r in rows:
        if _kg.is_junk_entity(r["name"]):
            continue
        why = noise_reason(r["name"])
        if why:
            if dropped is not None:
                dropped.append((r["name"], why))
            continue
        out.append(r)
    return out


def surges(limit: int = 20, today: str | None = None,
           dropped: list | None = None) -> list[dict]:
    """언급 급증: docs in the last SURGE_RECENT days (late docs excluded)
    against the SURGE_BASE days before. score = recent / (base·r/b + 1).
    `dropped` (optional) collects (name, reason) for what was filtered out."""
    if not DB.exists():
        return []
    today = today or _today()
    t = _date.fromisoformat(today)
    d_recent = (t - timedelta(days=SURGE_RECENT - 1)).isoformat()
    d_base = (t - timedelta(days=SURGE_RECENT + SURGE_BASE - 1)).isoformat()
    scale = SURGE_RECENT / SURGE_BASE
    with _rconn() as c:
        rows = c.execute(
            "SELECT d.key, e.name, e.first_date,"
            " SUM(CASE WHEN d.date >= ? THEN d.docs - d.late_docs ELSE 0 END) r,"
            " SUM(CASE WHEN d.date <  ? THEN d.docs - d.late_docs ELSE 0 END) b,"
            " SUM(CASE WHEN d.date >= ? THEN d.new_links ELSE 0 END) nl"
            " FROM daily d JOIN ent e ON e.key = d.key"
            " WHERE d.date >= ? AND d.date <= ?"
            " GROUP BY d.key HAVING r >= ?",
            (d_recent, d_recent, d_recent, d_base, today,
             SURGE_MIN_RECENT)).fetchall()
    out = []
    for r in _drop_noise(rows, dropped):
        score = r["r"] / (r["b"] * scale + 1)
        if score < SURGE_MIN_SCORE:
            continue
        out.append({"key": r["key"], "name": r["name"], "recent": r["r"],
                    "base": r["b"], "new_links": r["nl"],
                    "first_date": r["first_date"], "score": round(score, 2)})
    out.sort(key=lambda x: (-x["score"], -x["recent"]))
    return _dedupe_scripts(out[:limit * 2], today, dropped)[:limit]


def newcomers(limit: int = 20, days: int = 7,
              today: str | None = None, dropped: list | None = None) -> list[dict]:
    """처음 등장: entities first seen in the last `days`, most-cited first."""
    if not DB.exists():
        return []
    today = today or _today()
    since = (_date.fromisoformat(today) - timedelta(days=days - 1)).isoformat()
    with _rconn() as c:
        rows = c.execute(
            "SELECT key, name, first_date, docs FROM ent WHERE first_date >= ?"
            " AND docs >= 2 ORDER BY docs DESC, first_date DESC LIMIT ?",
            (since, limit * 3)).fetchall()
    out = [dict(r) for r in _drop_noise(rows, dropped)]
    return _dedupe_scripts(out[:limit * 2], today, dropped)[:limit]


def series(keys: list[str], days: int = 35,
           today: str | None = None) -> dict[str, list[int]]:
    """key → docs per day for the last `days` days (oldest first)."""
    if not keys or not DB.exists():
        return {}
    today = today or _today()
    t = _date.fromisoformat(today)
    dates = [(t - timedelta(days=i)).isoformat() for i in range(days - 1, -1, -1)]
    idx = {d: i for i, d in enumerate(dates)}
    out = {k: [0] * days for k in keys}
    q = ",".join("?" * len(keys))
    with _rconn() as c:
        for r in c.execute(
                f"SELECT key, date, docs FROM daily WHERE key IN ({q})"
                " AND date >= ?", (*keys, dates[0])):
            i = idx.get(r["date"])
            if i is not None:
                out[r["key"]][i] = r["docs"]
    return out


def history_days(today: str | None = None, minimum: int = 90) -> int:
    """Days from the KG's first day (day_docs) through today, at least
    `minimum`. export() writes coverage.csv over this whole span: the stock
    side treats a date missing from coverage.csv as MISSING, so a 90-day
    file silently threw away every older day of mentions_daily.csv
    (which is written over the whole history) — 2026-12-15."""
    t = _date.fromisoformat(today or _today())
    first = ""
    if DB.exists():
        with _rconn() as c:
            first = c.execute("SELECT MIN(date) FROM day_docs").fetchone()[0] or ""
    if not first:
        return minimum
    return max(minimum, (t - _date.fromisoformat(first)).days + 1)


def coverage(days: int = 90, today: str | None = None) -> list[dict]:
    """Per KST day: docs ingested (meta.db) vs docs the KG extracted
    from. A day with KG/ingested below LOW_COVERAGE is truncated, one
    with no docs at all is a collection gap — both are MISSING data."""
    today = today or _today()
    t = _date.fromisoformat(today)
    start = (t - timedelta(days=days - 1)).isoformat()
    ingested: dict[str, int] = {}
    if _META_DB.exists():
        # ingested_at is naive UTC: KST day D starts at UTC D-1 15:00.
        utc_from = (datetime.fromisoformat(start).replace(tzinfo=KST)
                    .astimezone(timezone.utc).replace(tzinfo=None).isoformat())
        try:
            with _ro(_META_DB) as m:
                for (at,) in m.execute(
                        "SELECT ingested_at FROM documents WHERE ingested_at >= ?",
                        (utc_from,)):
                    d = _utc_naive_to_kst(at)
                    if d:
                        k = d.date().isoformat()
                        ingested[k] = ingested.get(k, 0) + 1
        except sqlite3.Error:
            log.warning("alpha: coverage read of meta.db failed", exc_info=True)
    kgd: dict[str, tuple[int, int]] = {}
    live = live_start(store=False)
    first = ""
    if DB.exists():
        with _rconn() as c:
            first = c.execute("SELECT MIN(date) FROM day_docs").fetchone()[0] or ""
            for r in c.execute("SELECT date, COUNT(*) n, SUM(late) l FROM day_docs"
                               " WHERE date >= ? GROUP BY date", (start,)):
                kgd[r["date"]] = (r["n"], r["l"] or 0)
    out = []
    for i in range(days):
        d = (t - timedelta(days=days - 1 - i)).isoformat()
        n_in = ingested.get(d, 0)
        n_kg, n_late = kgd.get(d, (0, 0))
        fresh = n_kg - n_late
        if not first or d < first:
            flag = "before"   # the KG had not started yet — not a gap
        elif n_in == 0 and n_kg == 0:
            flag = "gap"
        elif n_in >= 5 and fresh < n_in * LOW_COVERAGE:
            flag = "low"
        else:
            flag = ""
        out.append({"date": d, "ingested": n_in, "kg_docs": n_kg,
                    "late_docs": n_late, "flag": flag,
                    # arrival = dated by when the doc came in, extracted
                    # months later by kg_backfill (see live_start)
                    "basis": "arrival" if live and d < live and n_kg else ""})
    return out


def checks(today: str | None = None, cov: list[dict] | None = None) -> list[dict]:
    """The Critic checklist, evaluated on the data. status ∈ ok|warn|info."""
    today = today or _today()
    cov = cov if cov is not None else coverage(90, today)
    out: list[dict] = []

    def add(name, status, detail):
        out.append({"name": name, "status": status, "detail": detail})

    if not DB.exists():
        add("데이터", "warn", "아직 집계 전 — 첫 실행을 기다리는 중")
        return out
    with _rconn() as c:
        st = {r["k"]: r["v"] for r in c.execute("SELECT k, v FROM state")}
        fut = c.execute("SELECT COUNT(*) FROM daily WHERE date > ?",
                        (today,)).fetchone()[0]
        first = c.execute("SELECT MIN(date) FROM daily").fetchone()[0]
        late = c.execute("SELECT COUNT(*), COALESCE(SUM(late),0) FROM day_docs"
                         " WHERE date >= ?", (cov[0]["date"] if cov else today,)
                         ).fetchone()
    last_id = int(st.get("last_edge_id", "0") or 0)
    max_id = int(st.get("max_seen_id", "0") or 0)
    if max_id and last_id < max_id:
        add("적재 진행", "warn",
            f"과거 데이터 적재 중 {last_id:,}/{max_id:,} 엣지 "
            f"({last_id * 100 // max_id}%) — 끝나기 전 숫자는 부분값")
    else:
        add("적재 진행", "ok", f"최신까지 반영 ({max_id:,} 엣지, 시작일 {first or '–'})")
    add("미래 날짜", "ok" if fut == 0 else "warn",
        "오늘 이후 날짜 행 0건" if fut == 0 else f"오늘 이후 날짜 행 {fut}건 — 확인 필요")
    add("날짜 기준", "info",
        "KG에 기록된 시각(KST) = 내가 알게 된 날. 기사 발행일 아님 → "
        "t일 숫자는 다음 거래일(t+1) 시가부터만 사용")
    n_doc, n_late = late
    pct = (n_late * 100 / n_doc) if n_doc else 0
    add("늦게 읽은 문서", "info" if pct < 20 else "warn",
        f"최근 90일 {n_late:,}/{n_doc:,}건({pct:.0f}%) — 수집 {LATE_DAYS}일 뒤 추출된 "
        "문서는 급증 점수에서 제외")
    gaps = [r["date"] for r in cov if r["flag"] == "gap"]
    lows = [r["date"] for r in cov if r["flag"] == "low"]
    add("수집 공백일", "ok" if not gaps else "warn",
        "최근 90일 없음" if not gaps else
        f"{len(gaps)}일 ({', '.join(gaps[-5:])}{' …' if len(gaps) > 5 else ''})"
        " — 0이 아니라 '결측'으로 다룰 것")
    add("추출 부족일", "ok" if not lows else "warn",
        "최근 90일 없음" if not lows else
        f"{len(lows)}일 ({', '.join(lows[-5:])}{' …' if len(lows) > 5 else ''})"
        f" — KG가 수집량의 {int(LOW_COVERAGE * 100)}% 미만(예산 소진·정지)")
    und = int(st.get("undated", "0") or 0)
    add("날짜 없는 엣지", "ok" if und == 0 else "info",
        "없음" if und == 0 else f"{und:,}건 — 집계에서 제외")
    add("과거 문서 백필", *backfill_status())
    if eng := extractor_status():
        add("추출 모델", *eng)
    add("이름 정리 소급", "info",
        "형식·별칭 정리는 KG 병합과 같은 키로 집계(과거까지 일관) · "
        "불용어는 읽을 때 걸러서 새 불용어가 전 기간에 바로 적용")
    return out


def export() -> dict:
    """Write the CSV/JSON files the stock side reads. Blocking."""
    DIR.mkdir(parents=True, exist_ok=True)
    today = _today()
    cov = coverage(history_days(today), today)   # whole history → CSV
    chk = checks(today, cov[-90:])               # checks speak of 최근 90일
    n = 0
    if DB.exists():
        tmp = DIR / f"mentions_daily.csv.{os.getpid()}.tmp"
        with _rconn() as c, open(tmp, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["date", "entity", "docs", "late_docs", "edges",
                        "new_links", "first_seen"])
            for r in c.execute(
                    "SELECT d.date, e.name, d.docs, d.late_docs, d.edges,"
                    " d.new_links, e.first_date FROM daily d"
                    " JOIN ent e ON e.key = d.key WHERE e.docs >= ?"
                    " ORDER BY d.date, e.name", (EXPORT_MIN_DOCS,)):
                if _junk(r["name"]):
                    continue
                w.writerow(list(r))
                n += 1
        os.replace(tmp, DIR / "mentions_daily.csv")
    tmp = DIR / f"coverage.csv.{os.getpid()}.tmp"
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["date", "ingested", "kg_docs", "late_docs", "flag",
                    "basis"])
        for r in cov:
            w.writerow([r["date"], r["ingested"], r["kg_docs"],
                        r["late_docs"], r["flag"], r["basis"]])
    os.replace(tmp, DIR / "coverage.csv")
    tmp = DIR / f"checks.json.{os.getpid()}.tmp"
    tmp.write_text(json.dumps({"generated_at": datetime.now(KST).isoformat(
        timespec="seconds"), "checks": chk}, ensure_ascii=False, indent=1),
        encoding="utf-8")
    os.replace(tmp, DIR / "checks.json")
    return {"rows": n, "date": today}


def run_once() -> dict:
    """Scheduler entry: update, then export once the backfill is done (a
    half-loaded CSV would read as 'quiet past')."""
    global _EXPORTED_AT
    res = update()
    if res["caught_up"] and rebuild_due():
        res.update(rebuild())
        _EXPORTED_AT = 0.0          # the past changed — export now
    # At most hourly: the CSV is the whole history, rewritten each time.
    due = (time.monotonic() - _EXPORTED_AT >= 3600 or not _EXPORTED_AT
           or not (DIR / "mentions_daily.csv").exists())
    if res["caught_up"] and due:
        res.update(export())
        _EXPORTED_AT = time.monotonic()
    return res


_EXPORTED_AT = 0.0
