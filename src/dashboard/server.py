"""Static dashboard server with a one-tap delete endpoint.

Replaces the bare `python3 -m http.server` invocation. Same static
file serving, plus a single authenticated route:

    DELETE /<DASHBOARD_TOKEN>/q-<id>     → drop one Q&A row

Pure-stdlib so the container can be a thin alpine/slim image. The
60s scheduler in bot regenerates HTML, but the JS in the dashboard
also yanks the card client-side immediately so deletion feels
instant. Token comes via env (loaded by docker compose env_file).

Optional HTTP Basic Auth via DASHBOARD_USER / DASHBOARD_PASSWORD env.
When both are set, every request — static files and DELETE — must
carry a matching Authorization: Basic header before reaching the
token-path stage.
"""
from __future__ import annotations

import base64
import gzip
import hmac
import json
import logging
import os
import re
import sqlite3
import sys
import threading
from datetime import datetime, timedelta, timezone
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("dashboard.server")

_TOKEN = os.getenv("DASHBOARD_TOKEN", "").strip()
_PORT = int(os.getenv("DASHBOARD_PORT", "8082"))
_DATA_DIR = Path(os.getenv("DATA_DIR", "/app/data")).resolve()
_DOC_ROOT = _DATA_DIR / "dashboard"
_QNA_DB = _DATA_DIR / "qna.db"
_NOTES_DB = _DATA_DIR / "notes.db"


def _notes_conn(timeout: int = 30) -> sqlite3.Connection:
    """Shared notes DB connector for dashboard write/read handlers."""
    return sqlite3.connect(str(_NOTES_DB), timeout=timeout)


def _qna_conn(timeout: int = 30) -> sqlite3.Connection:
    """Shared Q&A DB connector for dashboard write/read handlers."""
    return sqlite3.connect(str(_QNA_DB), timeout=timeout)


def _ensure_column(conn: sqlite3.Connection, table: str,
                   column: str, ddl_suffix: str) -> None:
    """Add a missing sqlite column on demand for legacy/fresh DB files."""
    cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl_suffix}")

_BASIC_USER = os.getenv("DASHBOARD_USER", "").strip()
_BASIC_PASS = os.getenv("DASHBOARD_PASSWORD", "").strip()
_BASIC_ENABLED = bool(_BASIC_USER and _BASIC_PASS)
_EXPECTED_AUTH = (
    "Basic " + base64.b64encode(f"{_BASIC_USER}:{_BASIC_PASS}".encode()).decode()
    if _BASIC_ENABLED else None
)

def _eq(a: str, b: str) -> bool:
    """Timing-safe string compare for auth values."""
    try:
        return hmac.compare_digest(a, b)
    except TypeError:
        return a == b


_DELETE_RE = re.compile(r"^/([A-Za-z0-9_\-]+)/q-(\d+)/?$")
# Q&A 중요 표시 토글: POST /<token>/q-<id>/important {important:bool}
_QNA_IMPORTANT_RE = re.compile(r"^/([A-Za-z0-9_\-]+)/q-(\d+)/important/?$")
# 공용 중요 표시(위키 페이지·KG 개체): POST /<token>/mark {kind,id,important}
_MARK_RE = re.compile(r"^/([A-Za-z0-9_\-]+)/mark/?$")
_MARK_KINDS = ("wiki", "kg_edge")
# 개인 메모(노트·Q&A·위키·KG 관계): POST /<token>/memo {kind,id,text}
_MEMO_RE = re.compile(r"^/([A-Za-z0-9_\-]+)/memo/?$")
_MEMO_KINDS = ("note", "qna", "wiki", "kg_edge")
# 알람(매일 HH:MM KST 텔레그램): POST /<token>/alarm {kind,id,hhmm}
_ALARM_RE = re.compile(r"^/([A-Za-z0-9_\-]+)/alarm/?$")
_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# Study-note delete: id is a (url-encoded) slug, so capture the rest.
_NOTE_DELETE_RE = re.compile(r"^/([A-Za-z0-9_\-]+)/notes/(.+?)/?$")
# Study-note 종류별 manual override: POST /<token>/notes/<id>/category
_NOTE_CAT_RE = re.compile(r"^/([A-Za-z0-9_\-]+)/notes/(.+)/category/?$")
# Every category is the owner's hand pick since 2026-12-06 (no auto
# classifier); new notes start in 미분류.
_NOTE_CATS = ("미분류", "종목", "IR", "산업", "전략", "투자론", "스터디", "반도체",
             "AI", "코인", "공부", "대학원", "부동산", "그외")
# Study-note 중요 표시 토글: POST /<token>/notes/<id>/important {important:bool}
_NOTE_IMPORTANT_RE = re.compile(r"^/([A-Za-z0-9_\-]+)/notes/(.+)/important/?$")
# Study-note 읽음 표시 토글: POST /<token>/notes/<id>/read {read:bool}
_NOTE_READ_RE = re.compile(r"^/([A-Za-z0-9_\-]+)/notes/(.+)/read/?$")
# Study-note 제목 바꾸기: POST /<token>/notes/<id>/title {title:str}
_NOTE_TITLE_RE = re.compile(r"^/([A-Za-z0-9_\-]+)/notes/(.+)/title/?$")
_NOTE_TITLE_MAX = 200
_ASK_RE = re.compile(r"^/([A-Za-z0-9_\-]+)/ask/?$")
_ASK_GET_RE = re.compile(r"^/([A-Za-z0-9_\-]+)/ask/(\d+)/?$")
# GET /<token>/kg/entity?e=<name> → all edges for an entity (full degree set,
# not just the top-3000-by-confidence the static KG page loads).
_KG_ENTITY_RE = re.compile(r"^/([A-Za-z0-9_\-]+)/kg/entity/?$")
# GET /<token>/kg/more?offset=N&limit=M&order=date|conf → next batch past
# the static page's initial cap ('더 보기' pagination, browse-everything).
_KG_MORE_RE = re.compile(r"^/([A-Za-z0-9_\-]+)/kg/more/?$")
_KG_MORE_MAX_LIMIT = 5000
# 🔖 Links page (src/dashboard/links_render.py): merged list API, the VM
# copy of one saved link, and edit/delete of a saved link.
_LINKS_API_RE = re.compile(r"^/([A-Za-z0-9_\-]+)/links/api/?$")
_LINKS_SNAP_RE = re.compile(r"^/([A-Za-z0-9_\-]+)/links/snap/(\d+)/?$")
_LINKS_EDIT_RE = re.compile(r"^/([A-Za-z0-9_\-]+)/links/(\d+)/(edit|delete)/?$")
_LINKS_CATS_RE = re.compile(r"^/([A-Za-z0-9_\-]+)/links/cats/?$")
_LINKS_LEARNED_RE = re.compile(r"^/([A-Za-z0-9_\-]+)/links/learned/?$")


def _kg_filter_params(y: str, m: str, d: str,
                      minc: str) -> tuple[str | None, float | None]:
    """Validate the KG filter query params into (date_prefix, min_conf).

    Strict shape validation; a month/day without its parent level is
    ignored (the UI disables those selects, but the URL is
    user-editable). Values reach SQL only as bound parameters."""
    y = y if re.fullmatch(r"\d{4}", y or "") else ""
    m = m if (y and re.fullmatch(r"\d{2}", m or "")) else ""
    d = d if (m and re.fullmatch(r"\d{2}", d or "")) else ""
    date_prefix = f"{y}-{m}-{d}" if d else f"{y}-{m}" if m else (y or None)
    min_conf: float | None = None
    try:
        if minc:
            min_conf = max(0.0, min(1.0, float(minc)))
    except (TypeError, ValueError):
        min_conf = None
    return date_prefix, min_conf

# Delete one KG relation (dashboard 🗑): POST /<token>/kg/<edge_id>/delete
_KG_DELETE_RE = re.compile(r"^/([A-Za-z0-9_\-]+)/kg/(\d+)/delete/?$")
# Delete one wiki topic (dashboard 🗑, mirrors /wiki_delete): POST
# /<token>/wiki/<topic>/delete — topic is url-encoded, decoded below.
_WIKI_DELETE_RE = re.compile(r"^/([A-Za-z0-9_\-]+)/wiki/(.+)/delete/?$")
# Live-update signal: GET /<token>/version → per-section content counts so
# an open page auto-refreshes ONLY when something new actually arrived.
_VERSION_RE = re.compile(r"^/([A-Za-z0-9_\-]+)/version/?$")
# 🧪 Alpha Lab exports (data/alpha/, written by src/analysis/signals.py).
# A fixed name list, never a path from the URL.
_ALPHA_EXPORT_RE = re.compile(
    r"^/([A-Za-z0-9_\-]+)/alpha/export/"
    r"(mentions_daily\.csv|coverage\.csv|checks\.json|ir_events\.csv)$")
# Browser-extension one-click ingest: POST /<token>/ingest {url,target}
# (target = rag|note). Status poll: GET /<token>/ingest/<id>.
_INGEST_RE = re.compile(r"^/([A-Za-z0-9_\-]+)/ingest/?$")
_INGEST_STATUS_RE = re.compile(r"^/([A-Za-z0-9_\-]+)/ingest/(\d+)/?$")
# KIND IR PDF upload from the owner's PC (src/ir/inbox.py explains why the
# PC fetches). POST /<token>/ir/upload, raw PDF body, X-IR-* headers.
_IR_UPLOAD_RE = re.compile(r"^/([A-Za-z0-9_\-]+)/ir/upload/?$")
# The IR materials LIST rows (company + date) for Alpha ⑧ — src/ir/events.py.
# POST /<token>/ir/list, JSON array [{seq, isur, company, date}].
_IR_LIST_RE = re.compile(r"^/([A-Za-z0-9_\-]+)/ir/list/?$")
# The PC script itself, so the PC's launcher always runs the repo's latest
# copy (a fix ships with a normal deploy, nothing to redo on the PC).
_IR_SCRIPT_RE = re.compile(r"^/([A-Za-z0-9_\-]+)/ir/kind_ir_fetch\.ps1$")
_IR_SCRIPT = Path(__file__).resolve().parent.parent / "ir" / "kind_ir_fetch.ps1"

# Each natural-language ask is a real Gemini spend, so reject floods
# before they ever reach the bot. Single-owner dashboard → generous.
_ASK_FLOOD_WINDOW_SEC = 60
_ASK_FLOOD_MAX = 20
_ASK_MAX_LEN = 4000

# Extension ingest is cheaper per call than a paid ask but still costs
# (synth/embed). Generous single-owner cap so a digest paste doesn't 429.
_INGEST_FLOOD_WINDOW_SEC = 300
_INGEST_FLOOD_MAX = 60
_INGEST_MAX_URL = 2000



# Compressed copies of served .html/.js, keyed on path and reused while
# the file's mtime+size are unchanged (2026-12-23). The 13MB wiki index
# and the Universe page were re-gzipped on every request (~0.3s of CPU
# each on 2 vCPU shared with the bot); between 15s regenerate ticks most
# requests hit an unchanged file. Bounded: oldest entries go past ~50MB.
_GZ_CACHE: "dict[str, tuple[int, int, bytes]]" = {}
_GZ_CACHE_MAX = 50 * 1024 * 1024
_GZ_LOCK = threading.Lock()


def _gz_cached(fs_path: str) -> bytes:
    st = os.stat(fs_path)
    with _GZ_LOCK:
        hit = _GZ_CACHE.get(fs_path)
        if hit and hit[0] == st.st_mtime_ns and hit[1] == st.st_size:
            return hit[2]
    with open(fs_path, "rb") as f:
        raw = f.read()
    body = gzip.compress(raw, 6)
    if len(raw) != st.st_size:      # rewritten mid-read: don't cache
        return body
    with _GZ_LOCK:
        _GZ_CACHE.pop(fs_path, None)
        _GZ_CACHE[fs_path] = (st.st_mtime_ns, st.st_size, body)
        total = sum(len(v[2]) for v in _GZ_CACHE.values())
        while total > _GZ_CACHE_MAX and len(_GZ_CACHE) > 1:
            k = next(iter(_GZ_CACHE))
            total -= len(_GZ_CACHE.pop(k)[2])
    return body


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(_DOC_ROOT), **kwargs)

    def log_message(self, fmt, *args):
        log.info("%s - %s", self.address_string(), fmt % args)

    def _check_basic_auth(self) -> bool:
        """Returns True if request passes Basic Auth (or auth disabled).
        Sends 401 response and returns False otherwise."""
        if not _BASIC_ENABLED:
            return True
        provided = self.headers.get("Authorization", "")
        if _EXPECTED_AUTH is not None and _eq(provided, _EXPECTED_AUTH):
            return True
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="Second Brain"')
        self.send_header("content-type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"auth required")
        return False

    def end_headers(self):
        # Static dashboard pages are regenerated in place every ~30s, so the
        # browser must never show a stale copy: a just-deleted note or a
        # just-changed 종류 badge looked like it "came back" on refresh.
        #
        # no-cache was supposed to handle that (revalidate, then 304 when
        # unchanged) but did not in practice — a category edit that was
        # confirmed correct in BOTH notes.db and the served index.html still
        # rendered with the old badge for the user (2026-08-28). Whatever the
        # browser was doing with the conditional request, the cheap 304 is
        # not worth another hour of "the server is right but the screen is
        # wrong", which has now cost us twice in one day (mermaid repair,
        # then this). no-store settles it: HTML is always refetched.
        #
        # Cost is small and bounded: these are same-LAN-ish fetches of files
        # that genuinely change every few seconds, and only documents get
        # this — there are no static assets served from here (CSS/JS are
        # inlined, libraries come from a CDN with its own caching). The one
        # exception is the wiki's _nav.js, which changes with the topic
        # list and must not go stale either; it is gzipped (~30KB).
        self.send_header("Cache-Control", "no-store, must-revalidate")
        self.send_header("Pragma", "no-cache")
        self.send_header("Expires", "0")
        super().end_headers()

    def send_head(self):
        # SimpleHTTPRequestHandler answers If-Modified-Since with a 304 of
        # its own, before any of our headers matter — so a browser holding
        # a cached page still got "unchanged" whenever the file's mtime
        # happened to match, which is exactly the stale-badge symptom.
        # Drop the conditional header so every document request is a full
        # 200. Verified: with it left in place a repeat request returned
        # 304 even under no-store.
        for _h in ("If-Modified-Since", "If-None-Match"):
            try:
                del self.headers[_h]
            except Exception:
                pass
        return super().send_head()

    def _send_json(self, obj, code: int = 200, cors: bool = False):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("content-type", "application/json; charset=utf-8")
        if cors:
            self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        # CORS preflight (browsers send no credentials here, so it must
        # bypass basic auth). The actual ingest request is token-gated.
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "POST, GET, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "content-type")
        self.send_header("Access-Control-Max-Age", "86400")
        self.send_header("content-length", "0")
        self.end_headers()

    def do_GET(self):
        from urllib.parse import urlparse, parse_qs
        parsed = urlparse(self.path)
        # Extension ingest-status poll is token-gated (no basic auth), so
        # the extension only needs the token — handle before the gate.
        mis = _INGEST_STATUS_RE.match(parsed.path)
        if mis:
            self._handle_ingest_status(mis.group(1), int(mis.group(2)))
            return
        if parsed.path == "/relay/ntis":
            self._handle_ntis_relay(parse_qs(parsed.query))
            return
        mip = _IR_SCRIPT_RE.match(parsed.path)
        if mip:
            # Token-only like the upload it pairs with (the PC has no
            # basic-auth credentials).
            if not _TOKEN or not _eq(mip.group(1), _TOKEN):
                self.send_error(403, "forbidden")
                return
            try:
                body = _IR_SCRIPT.read_bytes()
            except OSError:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("content-type", "text/plain; charset=utf-8")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if not self._check_basic_auth():
            return
        mke = _KG_ENTITY_RE.match(parsed.path)
        if mke:
            ename = (parse_qs(parsed.query).get("e") or [""])[0]
            self._handle_kg_entity(mke.group(1), ename)
            return
        mkm = _KG_MORE_RE.match(parsed.path)
        if mkm:
            qs = parse_qs(parsed.query)
            self._handle_kg_more(
                mkm.group(1),
                offset=(qs.get("offset") or ["0"])[0],
                limit=(qs.get("limit") or ["1500"])[0],
                order=(qs.get("order") or ["date"])[0],
                y=(qs.get("y") or [""])[0],
                m=(qs.get("m") or [""])[0],
                d=(qs.get("d") or [""])[0],
                minc=(qs.get("minc") or [""])[0],
            )
            return
        mae = _ALPHA_EXPORT_RE.match(parsed.path)
        if mae:
            self._handle_alpha_export(mae.group(1), mae.group(2))
            return
        mla = _LINKS_API_RE.match(parsed.path)
        if mla:
            self._handle_links_api(mla.group(1), parse_qs(parsed.query))
            return
        mls = _LINKS_SNAP_RE.match(parsed.path)
        if mls:
            raw = (parse_qs(parsed.query).get("raw") or [""])[0] == "1"
            self._handle_links_snap(mls.group(1), int(mls.group(2)), raw=raw)
            return
        mll = _LINKS_LEARNED_RE.match(parsed.path)
        if mll:
            self._handle_links_learned(
                mll.group(1), (parse_qs(parsed.query).get("name") or [""])[0])
            return
        m = _ASK_GET_RE.match(self.path)
        if m:
            self._handle_ask_get(m.group(1), int(m.group(2)))
            return
        mv = _VERSION_RE.match(parsed.path)
        if mv:
            self._handle_version(mv.group(1))
            return
        if self._try_gzip_html(parsed.path):
            return
        super().do_GET()

    def _handle_alpha_export(self, token: str, name: str):
        """Download one of the Alpha Lab export files (CSV/JSON)."""
        if not _TOKEN or not _eq(token, _TOKEN):
            self.send_error(403, "forbidden")
            return
        path = _DATA_DIR / "alpha" / name
        try:
            raw = path.read_bytes()
        except OSError:
            # reason phrase goes into the latin-1 status line —
            # Korean there raised UnicodeEncodeError and dropped the
            # connection; the Korean text belongs in the body (explain).
            self.send_error(404, "not generated yet",
                            "아직 생성 전 (과거 데이터 적재 중)")
            return
        ctype = ("text/csv; charset=utf-8" if name.endswith(".csv")
                 else "application/json; charset=utf-8")
        use_gz = "gzip" in (self.headers.get("Accept-Encoding") or "")
        body = gzip.compress(raw, 6) if use_gz else raw
        self.send_response(200)
        self.send_header("content-type", ctype)
        self.send_header("Content-Disposition",
                         f'attachment; filename="{name}"')
        if use_gz:
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Vary", "Accept-Encoding")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _try_gzip_html(self, url_path: str) -> bool:
        """Serve .html gzipped when the client accepts it. The pages are
        text-heavy (the universe view embeds a few-hundred-KB JSON payload)
        and plain SimpleHTTPRequestHandler sends them uncompressed — over
        the Korea↔us-central1 RTT that raw transfer IS the perceived page
        slowness. gzip cuts them 5-10×. Only exact .html/.js files or
        directories WITH the trailing slash (index.html) are handled;
        everything else — including the slashless-dir 301 redirect —
        falls back to the stock handler. Any error → False (stock path)."""
        try:
            if "gzip" not in (self.headers.get("Accept-Encoding") or ""):
                return False
            if url_path.endswith("/"):
                fs_path = os.path.join(self.translate_path(url_path),
                                       "index.html")
            elif url_path.endswith((".html", ".js")):
                # .js = the wiki's shared sidebar (_nav.js, ~250KB of
                # topic links, 2026-12-08), which used to sit inline in
                # every gzipped page.
                fs_path = self.translate_path(url_path)
            else:
                return False
            if not os.path.isfile(fs_path):
                return False
            body = _gz_cached(fs_path)
            self.send_response(200)
            self.send_header("content-type",
                             "text/javascript; charset=utf-8"
                             if fs_path.endswith(".js")
                             else "text/html; charset=utf-8")
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Vary", "Accept-Encoding")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return True
        except Exception:
            log.exception("gzip html serve failed; falling back")
            return False

    def _handle_kg_entity(self, token: str, ename: str):
        """Return every edge touching `ename` (full graph), enriched with
        ★/memo/alarm state + source doc title/url, so the KG page can show
        all of a chip's relations on click."""
        if not _TOKEN or not _eq(token, _TOKEN):
            self.send_error(403, "forbidden")
            return
        ename = (ename or "").strip()
        if not ename:
            self._send_json({"edges": [], "count": 0})
            return
        try:
            from ..store import kg as _kg, meta as _meta, marks as _marks
            edges = _kg.edges_for_entity(ename, 1200)
            doc_ids = list({e.get("doc_id") for e in edges if e.get("doc_id")})
            docs = _meta.get_docs_batch(doc_ids) if doc_ids else {}
            imp = _marks.marked("kg_edge")
            memos = _marks.memos("kg_edge")
            alarms = _marks.alarm_map("kg_edge")
            out = []
            for e in edges:
                eid = str(e.get("id") or "")
                d = docs.get(e.get("doc_id") or "") or {}
                al = alarms.get(eid, {})
                out.append({
                    "id": eid, "src": e["src"], "rel": e["rel"], "dst": e["dst"],
                    "c": round(e.get("confidence") or 0, 2),
                    "important": 1 if eid in imp else 0,
                    "memo": (memos.get(eid) or "").strip(),
                    "src_title": (d.get("title") or "").strip(),
                    "src_url": (d.get("source") or "").strip(),
                    "ahhmm": al.get("hhmm", "") or "",
                    "adate": al.get("date", "") or "",
                    "ts": e.get("ts") or "",  # 학습된 날짜(추출 시각)
                })
            self._send_json({"edges": out, "count": len(out)})
        except Exception as e:
            log.exception("kg entity lookup failed")
            self.send_error(500, f"lookup failed: {e}")

    def _handle_kg_more(self, token: str, offset: str, limit: str, order: str,
                        y: str = "", m: str = "", d: str = "",
                        minc: str = ""):
        """'더 보기' pagination past the static page's initial cap — same
        enrichment shape as _handle_kg_entity so the client reuses
        renderEdge() to append rows without a second render path.

        y/m/d/minc (2026-08-20): server-side 날짜/신뢰도 filter. The KG
        page's selects used to filter only the DOM rows already loaded —
        at 646k edges that meant ~130 '더 보기' clicks to reach an old
        date. With a filter present this returns matching rows from the
        WHOLE graph (paginated the same way) and `total` becomes the
        filtered count so the '더 보기 (n/total)' label stays truthful."""
        if not _TOKEN or not _eq(token, _TOKEN):
            self.send_error(403, "forbidden")
            return
        try:
            off = max(0, int(offset))
        except (TypeError, ValueError):
            off = 0
        try:
            lim = max(1, min(_KG_MORE_MAX_LIMIT, int(limit)))
        except (TypeError, ValueError):
            lim = 1500
        order = order if order in ("date", "conf") else "date"
        date_prefix, min_conf = _kg_filter_params(y, m, d, minc)
        try:
            from ..store import kg as _kg, meta as _meta, marks as _marks
            edges = _kg.all_edges(limit=lim, order=order, offset=off,
                                  date_prefix=date_prefix, min_conf=min_conf)
            # count_edges, not stats(): stats() also computes the 420ms
            # distinct-entity UNION this handler never used.
            total = _kg.count_edges(date_prefix, min_conf)
            doc_ids = list({e.get("doc_id") for e in edges if e.get("doc_id")})
            docs = _meta.get_docs_batch(doc_ids) if doc_ids else {}
            imp = _marks.marked("kg_edge")
            memos = _marks.memos("kg_edge")
            alarms = _marks.alarm_map("kg_edge")
            out = []
            for e in edges:
                eid = str(e.get("id") or "")
                d = docs.get(e.get("doc_id") or "") or {}
                al = alarms.get(eid, {})
                out.append({
                    "id": eid, "src": e["src"], "rel": e["rel"], "dst": e["dst"],
                    "c": round(e.get("confidence") or 0, 2),
                    "important": 1 if eid in imp else 0,
                    "memo": (memos.get(eid) or "").strip(),
                    "src_title": (d.get("title") or "").strip(),
                    "src_url": (d.get("source") or "").strip(),
                    "ahhmm": al.get("hhmm", "") or "",
                    "adate": al.get("date", "") or "",
                    "ts": e.get("ts") or "",
                })
            self._send_json({
                "edges": out, "next_offset": off + len(out),
                "total": total, "has_more": (off + len(out)) < total,
            })
        except Exception as e:
            log.exception("kg more lookup failed")
            self.send_error(500, f"lookup failed: {e}")

    def _handle_links_api(self, token: str, qs: dict):
        """Merged 🔖/📝/🧠 link list (bookmarks.search_all) — read-only
        over notes.db/meta.db, so safe in this 200MB container."""
        if not _TOKEN or not _eq(token, _TOKEN):
            self.send_error(403, "forbidden")
            return

        def _q(k, d=""):
            return (qs.get(k) or [d])[0]
        src = _q("src", "all")
        if src not in ("all", "bm", "note", "rag", "imp"):
            src = "all"
        try:
            off = int(_q("offset", "0"))
            lim = int(_q("limit", "100"))
        except ValueError:
            off, lim = 0, 100
        try:
            from ..store import bookmarks
            res = bookmarks.search_all(
                _q("q")[:200], src="bm" if src == "imp" else src,
                kind=_q("kind")[:20], category=_q("cat")[:20],
                important_only=(src == "imp"),
                offset=off, limit=lim)
        except Exception as e:
            log.exception("links api failed")
            self._send_json({"error": str(e)[:200]}, 500)
            return
        self._send_json(res)

    def _handle_links_snap(self, token: str, link_id: int, raw: bool = False):
        """Serve the VM copy of one saved link: text as UTF-8 plain text,
        a PDF inline. The file name comes from the DB and is re-validated
        by bookmarks.snap_path (digits + .md/.pdf only)."""
        if not _TOKEN or not _eq(token, _TOKEN):
            self.send_error(403, "forbidden")
            return
        try:
            from ..store import bookmarks
            row = bookmarks.get(link_id)
            path = bookmarks.snap_path(row) if row else None
            if not path or not path.is_file():
                self.send_error(404, "no copy")
                return
        except Exception as e:
            log.exception("links snap failed")
            self.send_error(500, f"read failed: {e}")
            return
        name = (row.get("file_name") or "") or path.name
        if path.suffix == ".md" and not row.get("file_name"):
            if raw:
                self._send_file(path, name, "text/plain; charset=utf-8")
                return
            # Readable page (2026-12-06); ?raw=1 keeps the plain text.
            try:
                from .links_render import snap_page
                body = snap_page(row, path.read_text(encoding="utf-8",
                                                     errors="replace"),
                                 token).encode("utf-8")
            except Exception:
                log.exception("links snap page render failed — plain text")
                self._send_file(path, name, "text/plain; charset=utf-8")
                return
            self.send_response(200)
            self.send_header("content-type", "text/html; charset=utf-8")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self._send_file(path, name)

    def _handle_links_learned(self, token: str, name: str):
        """Raw copy of a file a learning pipeline received (data/files).
        Name → basename only (bookmarks.learned_file)."""
        if not _TOKEN or not _eq(token, _TOKEN):
            self.send_error(403, "forbidden")
            return
        try:
            from ..store import bookmarks
            path = bookmarks.learned_file(unquote(name))
        except Exception as e:
            log.exception("links learned failed")
            self.send_error(500, f"lookup failed: {e}")
            return
        if not path:
            # ASCII only: the reason phrase goes into the HTTP status line
            # (latin-1) — a Korean one raised and dropped the connection.
            self.send_error(404, "original file no longer kept")
            return
        self._send_file(path, path.name)

    def _send_file(self, path: Path, name: str, ctype: str | None = None):
        """Stream a file: PDFs / images / text open in the browser, the
        rest download under their original (UTF-8) name."""
        import mimetypes
        from urllib.parse import quote as _q
        ctype = ctype or mimetypes.guess_type(name)[0] \
            or "application/octet-stream"
        inline = ctype.startswith(("image/", "text/")) or ctype == "application/pdf"
        if ctype.startswith("text/") and "charset" not in ctype:
            ctype += "; charset=utf-8"
        try:
            size = path.stat().st_size
            self.send_response(200)
            self.send_header("content-type", ctype)
            self.send_header(
                "content-disposition",
                f"{'inline' if inline else 'attachment'}; "
                f"filename*=UTF-8''{_q(name)}")
            self.send_header("content-length", str(size))
            self.end_headers()
            with open(path, "rb") as f:
                while True:
                    chunk = f.read(1 << 20)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            log.exception("file send failed: %s", path)

    def _handle_links_cats(self, token: str):
        """POST /<token>/links/cats {action: add|rename|delete, name, new}
        — the owner's own link categories. Deleting one moves its links
        to 미분류; no link is ever deleted here."""
        if not _TOKEN or not _eq(token, _TOKEN):
            self.send_error(403, "forbidden")
            return
        try:
            length = int(self.headers.get("content-length") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > 2000:
            self._send_json({"error": "빈/과대 요청"}, 400)
            return
        try:
            data = json.loads(self.rfile.read(length).decode("utf-8"))
            action = str(data.get("action") or "")
            name = str(data.get("name") or "")
            new = str(data.get("new") or "")
        except Exception:
            self._send_json({"error": "잘못된 요청"}, 400)
            return
        try:
            from ..store import bookmarks
            if action == "add":
                err = bookmarks.add_category(name)
            elif action == "rename":
                err = bookmarks.rename_category(name, new)
            elif action == "delete":
                err = bookmarks.delete_category(name)
            else:
                err = "알 수 없는 동작"
            log.info("links cats %s %s → %s", action, name[:20], err or "ok")
        except Exception as e:
            log.exception("links cats failed")
            self._send_json({"error": str(e)[:200]}, 500)
            return
        if err:
            self._send_json({"error": err}, 400)
            return
        self._send_json({"ok": True, "cats": bookmarks.category_counts()})

    def _handle_links_edit(self, token: str, link_id: int, action: str):
        """POST /<token>/links/<id>/edit {tags?, memo?, important?} or
        /delete — only ever touches bookmarks.db, never notes/RAG."""
        if not _TOKEN or not _eq(token, _TOKEN):
            self.send_error(403, "forbidden")
            return
        data = {}
        try:
            length = int(self.headers.get("content-length") or 0)
        except ValueError:
            length = 0
        if length > 20000:
            self._send_json({"error": "과대 요청"}, 400)
            return
        if length > 0:
            try:
                data = json.loads(self.rfile.read(length).decode("utf-8"))
            except Exception:
                self._send_json({"error": "잘못된 요청"}, 400)
                return
        try:
            from ..store import bookmarks
            if action == "delete":
                ok = bookmarks.delete(link_id)
            else:
                imp = data.get("important")

                def _s(k):
                    v = data.get(k)
                    return v if isinstance(v, str) else None
                ok = bookmarks.edit(
                    link_id, title=_s("title"), category=_s("category"),
                    memo=data.get("memo") if isinstance(data.get("memo"), str) else None,
                    tags=data.get("tags") if isinstance(data.get("tags"), str) else None,
                    important=None if imp is None else bool(imp))
            log.info("links %s #%d → %s", action, link_id, ok)
        except Exception as e:
            log.exception("links edit failed")
            self._send_json({"error": str(e)[:200]}, 500)
            return
        if not ok:
            self._send_json({"error": "없는 링크"}, 404)
            return
        self._send_json({"ok": True})

    def _handle_ingest_post(self, token: str):
        """Park a one-click ingest from the browser extension. Token-gated
        (the path token is the secret) + CORS-enabled so an HTTPS YouTube
        page's background worker can POST cross-origin. Flood-capped
        because each ingest is real Gemini spend. Returns {id} for polling."""
        if not _TOKEN or not _eq(token, _TOKEN):
            self._send_json({"error": "forbidden"}, 403, cors=True)
            return
        try:
            length = int(self.headers.get("content-length") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > 10_000:
            self._send_json({"error": "빈 요청"}, 400, cors=True)
            return
        try:
            data = json.loads(self.rfile.read(length).decode("utf-8"))
            url = (data.get("url") or "").strip()
            target = (data.get("target") or "rag").strip().lower()
        except Exception:
            self._send_json({"error": "잘못된 요청"}, 400, cors=True)
            return
        if not url.startswith(("http://", "https://")):
            self._send_json({"error": "URL이 아님"}, 400, cors=True)
            return
        if len(url) > _INGEST_MAX_URL:
            self._send_json({"error": "URL이 너무 깁니다"}, 400, cors=True)
            return
        if target not in ("rag", "note"):
            target = "rag"
        try:
            from ..store import dash_ingest
            # 같은 (URL,종류)가 이미 대기/처리 중이면 큐에 또 넣지 않음
            # (실수로 여러 번 눌러 같은 영상이 쌓이는 것 방지).
            if dash_ingest.has_active(url, target):
                self._send_json(
                    {"duplicate": True, "detail": "이미 학습 큐에 있어요"},
                    cors=True)
                return
            if dash_ingest.recent_count(_INGEST_FLOOD_WINDOW_SEC) >= _INGEST_FLOOD_MAX:
                self._send_json(
                    {"error": "요청이 너무 많아요. 잠시 후 다시."}, 429, cors=True)
                return
            rid = dash_ingest.enqueue(url, target)
        except Exception as e:
            log.exception("ingest enqueue failed")
            self._send_json({"error": f"큐 오류: {e}"}, 500, cors=True)
            return
        self._send_json({"id": rid, "target": target}, cors=True)

    def _handle_ntis_relay(self, qs: dict):
        """GET /relay/ntis?q=&n= with X-Relay-Key = NTIS_API_KEY.

        NTIS answers registered IPs only (2027-01-01) and 연구나침반 runs on
        Cloud Run, which has no fixed one, so its project search leaves from
        here. One fixed address, one search: not a general proxy."""
        from urllib.parse import urlencode
        from urllib.request import Request, urlopen
        key = os.getenv("NTIS_API_KEY", "").strip()
        given = (self.headers.get("X-Relay-Key") or "").strip()
        if not key or not _eq(given, key):
            self.send_error(403, "forbidden")
            return
        q = (qs.get("q") or [""])[0].strip()[:200]
        n = (qs.get("n") or ["20"])[0]
        n = min(max(int(n), 1), 50) if re.fullmatch(r"[0-9]{1,3}", n) else 20
        if not q:
            self.send_error(400, "q is empty")
            return
        url = "https://www.ntis.go.kr/rndopen/openApi/public_project?" + urlencode({
            "apprvKey": key, "userId": "", "collection": "project", "SRWR": q,
            "searchFd": "", "addQuery": "", "searchRnkn": "",
            "startPosition": 1, "displayCnt": n})
        try:
            with urlopen(Request(url, headers={"User-Agent": "Mozilla/5.0"}),
                         timeout=20) as r:
                body = r.read(5_000_000)
        except Exception as e:      # the URL holds the key: log the type only
            log.warning("ntis relay failed: %s", type(e).__name__)
            self.send_error(502, "ntis did not answer")
            return
        self.send_response(200)
        self.send_header("content-type", "application/xml; charset=utf-8")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _handle_ir_upload(self, token: str):
        """Park one KIND IR PDF sent by the owner's PC script. Token-gated
        like the extension ingest (the script carries only the token).
        Nothing is learned here — the bot's 18:00 job does that — so this
        costs ₩0 and a duplicate id is refused before any spend. Header
        values are percent-encoded UTF-8 (HTTP headers are latin-1)."""
        if not _TOKEN or not _eq(token, _TOKEN):
            self._send_json({"error": "forbidden"}, 403)
            return
        from ..ir import inbox
        try:
            length = int(self.headers.get("content-length") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > inbox.MAX_BYTES:
            self._send_json({"error": f"크기 오류 ({length} bytes)"}, 400)
            return
        item_id = (self.headers.get("X-IR-Id") or "").strip()
        if not inbox.valid_id(item_id):
            self._send_json({"error": "X-IR-Id 형식 오류"}, 400)
            return

        def _h(name: str, cap: int) -> str:
            return unquote(self.headers.get(name) or "").strip()[:cap]

        meta = {
            "company": _h("X-IR-Company", 100),
            "date": _h("X-IR-Date", 20),
            "title": _h("X-IR-Title", 200),
            "file": _h("X-IR-File", 200),
            "uploaded": datetime.now(timezone(timedelta(hours=9))).isoformat(
                timespec="seconds"),
        }
        if inbox.known(_DATA_DIR, item_id):
            # Drain the body so the client sees a clean response.
            left = length
            while left > 0:
                chunk = self.rfile.read(min(65536, left))
                if not chunk:
                    break
                left -= len(chunk)
            self._send_json({"duplicate": True})
            return
        part = inbox.part_path(_DATA_DIR, item_id)
        try:
            left = length
            first = b""
            with open(part, "wb") as f:
                while left > 0:
                    chunk = self.rfile.read(min(65536, left))
                    if not chunk:
                        break
                    if not first:
                        first = chunk[:5]
                    f.write(chunk)
                    left -= len(chunk)
                f.flush()
                os.fsync(f.fileno())
            if left > 0:
                part.unlink(missing_ok=True)
                self._send_json({"error": "업로드가 중간에 끊김"}, 400)
                return
            if not first.startswith(b"%PDF"):
                part.unlink(missing_ok=True)
                self._send_json({"error": "PDF가 아님"}, 400)
                return
            st = inbox.park(_DATA_DIR, item_id, part, meta)
        except Exception as e:
            log.exception("ir upload failed")
            try:
                part.unlink(missing_ok=True)
            except Exception:
                pass
            self._send_json({"error": f"저장 실패: {e}"}, 500)
            return
        log.info("ir upload %s (%s) %s", item_id, meta["company"], st)
        self._send_json({"ok": st == "ok", "duplicate": st == "duplicate"})

    def _handle_ir_list(self, token: str):
        """Merge KIND IR list rows from the owner's PC into
        data/alpha/ir_events.csv (Alpha ⑧). Token-gated like the PDF
        upload; ₩0; a re-sent row is a no-op (keyed by KIND's ir_seq)."""
        if not _TOKEN or not _eq(token, _TOKEN):
            self._send_json({"error": "forbidden"}, 403)
            return
        from ..ir import events
        try:
            length = int(self.headers.get("content-length") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > events.MAX_BODY:
            self._send_json({"error": f"크기 오류 ({length} bytes)"}, 400)
            return
        try:
            rows = json.loads(self.rfile.read(length).decode("utf-8-sig"))
        except (ValueError, UnicodeDecodeError):
            self._send_json({"error": "JSON 아님"}, 400)
            return
        if isinstance(rows, dict):
            rows = [rows]
        if not isinstance(rows, list):
            self._send_json({"error": "배열이 아님"}, 400)
            return
        try:
            added, rejected, total = events.merge(_DATA_DIR, rows)
        except Exception as e:
            log.exception("ir list merge failed")
            self._send_json({"error": f"저장 실패: {e}"}, 500)
            return
        if added or rejected:
            log.info("ir list: +%d (rejected %d, total %d)", added, rejected, total)
        self._send_json({"ok": True, "added": added, "rejected": rejected,
                         "total": total})

    def _handle_ingest_status(self, token: str, rid: int):
        """Poll one parked ingest's status/result (token-gated, CORS)."""
        if not _TOKEN or not _eq(token, _TOKEN):
            self._send_json({"error": "forbidden"}, 403, cors=True)
            return
        try:
            from ..store import dash_ingest
            row = dash_ingest.get(rid)
        except Exception as e:
            log.exception("ingest status failed")
            self._send_json({"status": "error", "error": str(e)}, cors=True)
            return
        if not row:
            self._send_json({"status": "error", "error": "찾을 수 없음"}, cors=True)
            return
        self._send_json({
            "status": row["status"], "target": row["target"],
            "result": row["result"], "error": row["error"],
        }, cors=True)

    def _handle_version(self, token: str):
        """Per-section content signature for the page's live-update poll.
        Each value changes only when that section's content actually changes
        (add/delete), so an open page reloads ONLY on real new content — not
        on a blind timer. Cheap: COUNT(*) per table + wiki index mtime."""
        if not _TOKEN or not _eq(token, _TOKEN):
            self.send_error(403, "forbidden")
            return

        def _count(db, table):
            try:
                with sqlite3.connect(str(db), timeout=5) as c:
                    return int(c.execute(
                        f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            except Exception:
                return -1

        out = {
            "qna": _count(_QNA_DB, "qna"),
            "notes": _count(_NOTES_DB, "notes"),
            "kg": _count(_DATA_DIR / "kg.db", "edges"),
        }
        try:
            wi = _DATA_DIR / "wiki_index.json"
            out["wiki"] = int(wi.stat().st_mtime) if wi.exists() else 0
        except Exception:
            out["wiki"] = 0
        # Universe = the page file's own mtime. It is rebuilt at most hourly,
        # so a wiki/KG/notes composite announced 새 내용 every minute for a
        # page that had not changed yet. The file is rewritten only when its
        # content moved.
        try:
            out["universe"] = (_DOC_ROOT / token / "universe"
                               / "index.html").stat().st_mtime_ns // 1_000_000
        except OSError:
            out["universe"] = 0
        self._send_json(out)

    def _delete_kg_edge(self, token: str, edge_id: int):
        """Delete one KG relation (dashboard 🗑) + clean up its ★/메모/알람
        marks. Token-gated like the other write routes. sqlite-only, safe
        in the 200MB dashboard container (no chroma)."""
        if not _TOKEN or not _eq(token, _TOKEN):
            self.send_error(403, "forbidden")
            return
        try:
            from ..store import kg, marks, kg_ignore
            tri = kg.delete_edge(edge_id)
            if tri:
                # 영구 무시: 같은 (src,rel,dst)는 문서 재추출돼도 다시 안 들어감.
                try:
                    kg_ignore.add(tri.get("src"), tri.get("rel"), tri.get("dst"))
                except Exception:
                    log.warning("kg_ignore add failed", exc_info=True)
                eid = str(edge_id)
                try:
                    marks.set_mark("kg_edge", eid, False)
                    marks.set_memo("kg_edge", eid, "")
                    marks.clear_alarm("kg_edge", eid)
                except Exception:
                    log.warning("kg edge mark cleanup failed: %s", eid,
                                exc_info=True)
            self._send_ok(1 if tri else 0)
        except Exception as e:
            log.exception("kg edge delete failed")
            self.send_error(500, f"delete failed: {e}")

    def _delete_wiki_topic(self, token: str, topic: str):
        """Delete one wiki topic (dashboard 🗑) — index entry, .md file,
        queue entries, and marks it permanently deleted so it can't revive
        on re-ingest. Mirrors bot.py's /wiki_delete; local file/JSON only,
        safe in the 200MB dashboard container (no Gemini call)."""
        if not _TOKEN or not _eq(token, _TOKEN):
            self.send_error(403, "forbidden")
            return
        topic = (topic or "").strip()
        if not topic:
            self._send_json({"error": "빈 토픽"}, 400)
            return
        try:
            from ..store import wiki
            res = wiki.delete_topic(topic)
            if res.get("error"):
                self._send_json({"error": res["error"]}, 404)
                return
            self._send_ok(1)
        except Exception as e:
            log.exception("wiki topic delete failed")
            self.send_error(500, f"delete failed: {e}")

    def do_HEAD(self):
        if not self._check_basic_auth():
            return
        super().do_HEAD()

    def do_POST(self):
        # Extension ingest is token-gated (the path token is the secret),
        # so it bypasses basic auth — the extension carries only the token.
        ming = _INGEST_RE.match(self.path)
        if ming:
            self._handle_ingest_post(ming.group(1))
            return
        mir = _IR_UPLOAD_RE.match(self.path)
        if mir:
            self._handle_ir_upload(mir.group(1))
            return
        mil = _IR_LIST_RE.match(self.path)
        if mil:
            self._handle_ir_list(mil.group(1))
            return
        if not self._check_basic_auth():
            return
        mc = _NOTE_CAT_RE.match(self.path)
        if mc:
            self._set_note_category(mc.group(1), unquote(mc.group(2)))
            return
        mi = _NOTE_IMPORTANT_RE.match(self.path)
        if mi:
            self._set_note_important(mi.group(1), unquote(mi.group(2)))
            return
        mr = _NOTE_READ_RE.match(self.path)
        if mr:
            self._set_note_read(mr.group(1), unquote(mr.group(2)))
            return
        mt = _NOTE_TITLE_RE.match(self.path)
        if mt:
            self._set_note_title(mt.group(1), unquote(mt.group(2)))
            return
        mq = _QNA_IMPORTANT_RE.match(self.path)
        if mq:
            self._set_qna_important(mq.group(1), int(mq.group(2)))
            return
        mkd = _KG_DELETE_RE.match(self.path)
        if mkd:
            self._delete_kg_edge(mkd.group(1), int(mkd.group(2)))
            return
        mwd = _WIKI_DELETE_RE.match(self.path)
        if mwd:
            self._delete_wiki_topic(mwd.group(1), unquote(mwd.group(2)))
            return
        mlc = _LINKS_CATS_RE.match(self.path)
        if mlc:
            self._handle_links_cats(mlc.group(1))
            return
        mle = _LINKS_EDIT_RE.match(self.path)
        if mle:
            self._handle_links_edit(mle.group(1), int(mle.group(2)),
                                    mle.group(3))
            return
        mk = _MARK_RE.match(self.path)
        if mk:
            self._set_mark(mk.group(1))
            return
        mm = _MEMO_RE.match(self.path)
        if mm:
            self._set_memo(mm.group(1))
            return
        ma = _ALARM_RE.match(self.path)
        if ma:
            self._set_alarm(ma.group(1))
            return
        m = _ASK_RE.match(self.path)
        if m:
            self._handle_ask_post(m.group(1))
            return
        self.send_error(404)

    def _set_note_category(self, token: str, nid: str):
        """Manual 종류별 override from the dashboard badge. Sets category +
        category_locked=1 so the bot's version-gated auto-reclassify won't
        overwrite the user's choice. Runs in the 200MB container → sqlite
        only (mirrors _delete_note)."""
        if not _TOKEN or not _eq(token, _TOKEN):
            self.send_error(403, "forbidden")
            return
        try:
            length = int(self.headers.get("content-length") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > 1000:
            self._send_json({"error": "빈 요청"}, 400)
            return
        try:
            data = json.loads(self.rfile.read(length).decode("utf-8"))
            cat = (data.get("cat") or "").strip()
        except Exception:
            self._send_json({"error": "잘못된 요청"}, 400)
            return
        if cat not in _NOTE_CATS:
            self._send_json({"error": "허용되지 않은 종류"}, 400)
            return
        try:
            with _notes_conn() as c:
                # Defensive: the column normally exists (bot init_db adds
                # it), but ensure it so a fresh DB can't 500 the click.
                _ensure_column(c, "notes", "category_locked",
                               "INTEGER DEFAULT 0")
                n = c.execute(
                    "UPDATE notes SET category=?, category_locked=1 "
                    "WHERE id=?", (cat, nid)).rowcount
            if not n:
                self.send_error(404)
                return
            log.info("note %s category → %s (locked)", nid, cat)
        except Exception as e:
            log.exception("note category set failed")
            self.send_error(500, f"set failed: {e}")
            return
        self._send_json({"ok": True, "category": cat})

    def _set_note_important(self, token: str, nid: str):
        """Toggle a note's 중요(important) flag from the dashboard ✓ button.
        sqlite-only (mirrors _set_note_category), persisted so it survives
        the static re-render."""
        if not _TOKEN or not _eq(token, _TOKEN):
            self.send_error(403, "forbidden")
            return
        try:
            length = int(self.headers.get("content-length") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > 1000:
            self._send_json({"error": "빈 요청"}, 400)
            return
        try:
            data = json.loads(self.rfile.read(length).decode("utf-8"))
            important = 1 if data.get("important") else 0
        except Exception:
            self._send_json({"error": "잘못된 요청"}, 400)
            return
        try:
            with _notes_conn() as c:
                _ensure_column(c, "notes", "important",
                               "INTEGER DEFAULT 0")
                n = c.execute("UPDATE notes SET important=? WHERE id=?",
                              (important, nid)).rowcount
            if not n:
                self.send_error(404)
                return
            log.info("note %s important → %d", nid, important)
        except Exception as e:
            log.exception("note important set failed")
            self.send_error(500, f"set failed: {e}")
            return
        self._send_json({"ok": True, "important": bool(important)})

    def _set_note_read(self, token: str, nid: str):
        """Toggle a note's 읽음(read) flag. Same shape as
        _set_note_important — sqlite-only, persisted so it survives the
        static re-render."""
        if not _TOKEN or not _eq(token, _TOKEN):
            self.send_error(403, "forbidden")
            return
        try:
            length = int(self.headers.get("content-length") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > 1000:
            self._send_json({"error": "빈 요청"}, 400)
            return
        try:
            data = json.loads(self.rfile.read(length).decode("utf-8"))
            is_read = 1 if data.get("read") else 0
        except Exception:
            self._send_json({"error": "잘못된 요청"}, 400)
            return
        try:
            with _notes_conn() as c:
                _ensure_column(c, "notes", "is_read", "INTEGER DEFAULT 0")
                n = c.execute("UPDATE notes SET is_read=? WHERE id=?",
                              (is_read, nid)).rowcount
            if not n:
                self.send_error(404)
                return
            log.info("note %s read → %d", nid, is_read)
        except Exception as e:
            log.exception("note read set failed")
            self.send_error(500, f"set failed: {e}")
            return
        self._send_json({"ok": True, "read": bool(is_read)})

    def _set_note_title(self, token: str, nid: str):
        """Rename a note from the dashboard ✏ button (2026-12-08, like the
        🔖 Links page). Sets title_locked=1 so a re-learn keeps it. Only the
        notes row changes — the note id (slug), .md file and memos stay.
        sqlite-only (mirrors _set_note_important)."""
        if not _TOKEN or not _eq(token, _TOKEN):
            self.send_error(403, "forbidden")
            return
        try:
            length = int(self.headers.get("content-length") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > 4000:
            self._send_json({"error": "빈 요청"}, 400)
            return
        try:
            data = json.loads(self.rfile.read(length).decode("utf-8"))
            title = " ".join(str(data.get("title") or "").split())
        except Exception:
            self._send_json({"error": "잘못된 요청"}, 400)
            return
        if not title or len(title) > _NOTE_TITLE_MAX:
            self._send_json({"error": f"제목은 1~{_NOTE_TITLE_MAX}자"}, 400)
            return
        try:
            with _notes_conn() as c:
                _ensure_column(c, "notes", "title_locked",
                               "INTEGER DEFAULT 0")
                n = c.execute(
                    "UPDATE notes SET title=?, title_locked=1 WHERE id=?",
                    (title, nid)).rowcount
                row = c.execute("SELECT md_path FROM notes WHERE id=?",
                                (nid,)).fetchone() if n else None
            if not n:
                self.send_error(404)
                return
            log.info("note %s title → %r (locked)", nid, title)
        except Exception as e:
            log.exception("note title set failed")
            self.send_error(500, f"set failed: {e}")
            return
        # The body's first `# ` line too (owner 2026-12-08). Best-effort:
        # the DB title is already saved, so a file error only logs.
        # Same logic as notes.store.retitle_md.
        md_ok = False
        try:
            p = Path(row[0]) if row and row[0] else None
            if p and p.exists():
                head, sep, rest = p.read_text(encoding="utf-8").partition("\n")
                if head.startswith("# "):
                    tmp = p.with_name(f"{p.name}.{os.getpid()}.tmp")
                    tmp.write_text(f"# {title}{sep}{rest}", encoding="utf-8")
                    os.replace(tmp, p)
                    md_ok = True
        except Exception:
            log.exception("note %s: body heading rewrite failed", nid)
        self._send_json({"ok": True, "title": title, "md": md_ok})

    def _set_mark(self, token: str):
        """Generic 중요 표시 토글 for wiki pages / KG edges via the shared
        marks store. Body: {kind, id, important}."""
        if not _TOKEN or not _eq(token, _TOKEN):
            self.send_error(403, "forbidden")
            return
        try:
            length = int(self.headers.get("content-length") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > 2000:
            self._send_json({"error": "빈 요청"}, 400)
            return
        try:
            data = json.loads(self.rfile.read(length).decode("utf-8"))
            kind = (data.get("kind") or "").strip()
            item_id = (data.get("id") or "").strip()
            important = bool(data.get("important"))
        except Exception:
            self._send_json({"error": "잘못된 요청"}, 400)
            return
        if kind not in _MARK_KINDS or not item_id:
            self._send_json({"error": "허용되지 않은 대상"}, 400)
            return
        try:
            from ..store import marks
            marks.set_mark(kind, item_id, important)
            log.info("mark %s/%s → %s", kind, item_id[:60], important)
        except Exception as e:
            log.exception("mark set failed")
            self.send_error(500, f"set failed: {e}")
            return
        self._send_json({"ok": True, "important": important})

    def _set_memo(self, token: str):
        """Personal memo upsert for notes/Q&A/wiki/KG-entity via the shared
        marks store. Body: {kind, id, text}. Empty text deletes."""
        if not _TOKEN or not _eq(token, _TOKEN):
            self.send_error(403, "forbidden")
            return
        try:
            length = int(self.headers.get("content-length") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > 20000:
            self._send_json({"error": "빈/과대 요청"}, 400)
            return
        try:
            data = json.loads(self.rfile.read(length).decode("utf-8"))
            kind = (data.get("kind") or "").strip()
            item_id = (data.get("id") or "").strip()
            text = data.get("text") or ""
        except Exception:
            self._send_json({"error": "잘못된 요청"}, 400)
            return
        if kind not in _MEMO_KINDS or not item_id:
            self._send_json({"error": "허용되지 않은 대상"}, 400)
            return
        try:
            from ..store import marks
            marks.set_memo(kind, item_id, text)
            log.info("memo %s/%s (%d자)", kind, item_id[:60], len(text.strip()))
        except Exception as e:
            log.exception("memo set failed")
            self.send_error(500, f"set failed: {e}")
            return
        self._send_json({"ok": True, "len": len(text.strip())})

    def _set_alarm(self, token: str):
        """Set/clear a daily KST Telegram alarm for an item. Body:
        {kind, id, hhmm}. Empty hhmm clears it."""
        if not _TOKEN or not _eq(token, _TOKEN):
            self.send_error(403, "forbidden")
            return
        try:
            length = int(self.headers.get("content-length") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > 2000:
            self._send_json({"error": "빈 요청"}, 400)
            return
        try:
            data = json.loads(self.rfile.read(length).decode("utf-8"))
            kind = (data.get("kind") or "").strip()
            item_id = (data.get("id") or "").strip()
            hhmm = (data.get("hhmm") or "").strip()
            sdate = (data.get("date") or "").strip()
        except Exception:
            self._send_json({"error": "잘못된 요청"}, 400)
            return
        if kind not in _MEMO_KINDS or not item_id:
            self._send_json({"error": "허용되지 않은 대상"}, 400)
            return
        if hhmm and not _HHMM_RE.match(hhmm):
            self._send_json({"error": "시간 형식(HH:MM) 오류"}, 400)
            return
        if sdate and not _DATE_RE.match(sdate):
            self._send_json({"error": "날짜 형식(YYYY-MM-DD) 오류"}, 400)
            return
        try:
            from ..store import marks
            marks.set_alarm(kind, item_id, hhmm, sdate)
            log.info("alarm %s/%s → %s%s", kind, item_id[:60],
                     hhmm or "(해제)", f" @{sdate}" if sdate else "")
        except Exception as e:
            log.exception("alarm set failed")
            self.send_error(500, f"set failed: {e}")
            return
        self._send_json({"ok": True, "hhmm": hhmm, "date": sdate})

    def _set_qna_important(self, token: str, qid: int):
        """Toggle a Q&A row's 중요 flag from the dashboard ★ button.
        sqlite-only (mirrors _set_note_important)."""
        if not _TOKEN or not _eq(token, _TOKEN):
            self.send_error(403, "forbidden")
            return
        try:
            length = int(self.headers.get("content-length") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > 1000:
            self._send_json({"error": "빈 요청"}, 400)
            return
        try:
            data = json.loads(self.rfile.read(length).decode("utf-8"))
            important = 1 if data.get("important") else 0
        except Exception:
            self._send_json({"error": "잘못된 요청"}, 400)
            return
        try:
            with _qna_conn() as c:
                _ensure_column(c, "qna", "important",
                               "INTEGER DEFAULT 0")
                n = c.execute("UPDATE qna SET important=? WHERE id=?",
                              (important, qid)).rowcount
            if not n:
                self.send_error(404)
                return
            log.info("qna #%d important → %d", qid, important)
        except Exception as e:
            log.exception("qna important set failed")
            self.send_error(500, f"set failed: {e}")
            return
        self._send_json({"ok": True, "important": bool(important)})

    def _handle_ask_post(self, token: str):
        """Park a dashboard search-box query for the bot to run. Returns
        {id} for the browser to poll. Token-gated like the delete route;
        flood-capped because each Q&A costs real money."""
        if not _TOKEN or not _eq(token, _TOKEN):
            self.send_error(403, "forbidden")
            return
        try:
            length = int(self.headers.get("content-length") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > 100_000:
            self._send_json({"error": "빈 요청"}, 400)
            return
        try:
            data = json.loads(self.rfile.read(length).decode("utf-8"))
            q = (data.get("q") or "").strip()
        except Exception:
            self._send_json({"error": "잘못된 요청"}, 400)
            return
        if not q:
            self._send_json({"error": "빈 질문"}, 400)
            return
        if len(q) > _ASK_MAX_LEN:
            self._send_json({"error": f"질문이 너무 깁니다 (최대 {_ASK_MAX_LEN}자)"}, 400)
            return
        try:
            from ..store import dash_queries
            if dash_queries.recent_count(_ASK_FLOOD_WINDOW_SEC) >= _ASK_FLOOD_MAX:
                self._send_json(
                    {"error": "요청이 너무 많아요. 잠시 후 다시 시도해주세요."}, 429)
                return
            qid = dash_queries.enqueue(q)
        except Exception as e:
            log.exception("ask enqueue failed")
            self._send_json({"error": f"큐 오류: {e}"}, 500)
            return
        self._send_json({"id": qid})

    def _handle_ask_get(self, token: str, qid: int):
        """Poll one parked query's status/answer."""
        if not _TOKEN or not _eq(token, _TOKEN):
            self.send_error(403, "forbidden")
            return
        try:
            from ..store import dash_queries
            row = dash_queries.get(qid)
        except Exception as e:
            log.exception("ask get failed")
            self._send_json({"status": "error", "error": str(e)})
            return
        if not row:
            self._send_json({"status": "error", "error": "찾을 수 없는 요청"})
            return
        self._send_json({
            "status": row["status"],
            "kind": row["kind"],
            "answer": row["answer"],
            "sources": row["sources"],
            "error": row["error"],
            # >0 → the Pro gate fired and this answer came from Flash.
            # The panel renders the upgrade button from it.
            "pro_count": row.get("pro_count", 0),
            "query": row["query"],
        })

    def _send_ok(self, n: int):
        body = json.dumps({"ok": True, "deleted": n}).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json; charset=utf-8")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _delete_note(self, token: str, nid: str):
        """Delete one study note: rows (notes/srs/questions/reviews —
        FK cascade is off in SQLite so do it explicitly) + vault .md +
        dashboard page. Runs in the 200MB container → sqlite only."""
        if not _TOKEN or not _eq(token, _TOKEN):
            self.send_error(403, "forbidden")
            return
        if not nid or nid == "index.html":
            self.send_error(404)
            return
        try:
            with _notes_conn() as c:
                row = c.execute(
                    "SELECT md_path FROM notes WHERE id=?", (nid,)).fetchone()
                md_path = row[0] if row else None
                c.execute("DELETE FROM questions WHERE note_id=?", (nid,))
                c.execute("DELETE FROM reviews WHERE note_id=?", (nid,))
                c.execute("DELETE FROM note_srs WHERE note_id=?", (nid,))
                n = c.execute("DELETE FROM notes WHERE id=?", (nid,)).rowcount
            log.info("deleted note %s (rows=%d)", nid, n)
            for p in (md_path and Path(md_path),
                      Path(_DOC_ROOT) / token / "notes" / f"note-{nid}.html"):
                if p:
                    try:
                        p.unlink(missing_ok=True)
                    except OSError:
                        log.warning("note unlink failed: %s", p)
        except Exception as e:
            log.exception("note delete failed")
            self.send_error(500, f"delete failed: {e}")
            return
        self._send_ok(n)

    def do_DELETE(self):
        if not self._check_basic_auth():
            return
        m = _DELETE_RE.match(self.path)
        if not m:
            mn = _NOTE_DELETE_RE.match(self.path)
            if mn:
                self._delete_note(mn.group(1), unquote(mn.group(2)))
                return
            self.send_error(404)
            return
        token, qid = m.group(1), int(m.group(2))
        if not _TOKEN or not _eq(token, _TOKEN):
            self.send_error(403, "forbidden")
            return
        try:
            with _qna_conn() as c:
                cur = c.execute("DELETE FROM qna WHERE id = ?", (qid,))
                n = cur.rowcount
            log.info("deleted qna #%d (rows=%d)", qid, n)
            # Drop the now-orphaned detail page; the dashboard JS already
            # removed the card client-side and the bot's 60s tick rebuilds
            # index.html. The previous full regenerate() here pulled the
            # chroma/vector import chain into this 200MB-capped container
            # (OOM risk) and hung the request thread for the whole render.
            try:
                (Path(_DOC_ROOT) / token / f"q-{qid}.html").unlink(missing_ok=True)
            except OSError:
                log.warning("detail page unlink failed for q-%d", qid)
        except Exception as e:
            log.exception("delete failed")
            self.send_error(500, f"delete failed: {e}")
            return
        body = json.dumps({"ok": True, "deleted": n}).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json; charset=utf-8")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main() -> None:
    if not _TOKEN:
        sys.exit("DASHBOARD_TOKEN must be set in .env")
    if not _DOC_ROOT.exists():
        _DOC_ROOT.mkdir(parents=True, exist_ok=True)
    # Until the bot's first regenerate writes the public index, a bare
    # directory would be auto-listed by SimpleHTTPRequestHandler and
    # reveal the <token>/ directory name. Park a placeholder.
    pub = _DOC_ROOT / "index.html"
    if not pub.exists():
        try:
            pub.write_text("<!doctype html><title>second brain</title>",
                           encoding="utf-8")
        except OSError:
            pass
    httpd = ThreadingHTTPServer(("0.0.0.0", _PORT), Handler)
    log.info("dashboard server on :%d, root=%s, basic_auth=%s",
             _PORT, _DOC_ROOT, "on" if _BASIC_ENABLED else "off")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        log.info("shutting down")


if __name__ == "__main__":
    main()
