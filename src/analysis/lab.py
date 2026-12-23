"""🧪 Alpha Lab results — read the owner's ~/stock AlphaLab campaign that
runs on OUR mention signals, so its results show on OUR dashboard only
(owner 2026-12-15: stock already has its own AlphaLab dashboard for other
work; this campaign's results belong here).

The campaign's workspace is a host folder outside this repo
(`~/alpha_mentions`), bind-mounted READ-ONLY into the bot at
`/app/alpha_lab` (docker-compose.yml). Outside the repo on purpose:
AlphaLab runs an autonomous agent with a shell, and it must not work next
to our databases. Read-only so nothing here can disturb a running
campaign.

What it reads (AlphaLab's own layout, MSML projects/alpha-lab):
  experiments.db            the kanban (status, hypothesis, results_json)
  adapter/manifest.json     metric.primary_metric / extract_key / direction
  playbook.md               the strategist's accumulated lessons
  output/04_milestone_NNN.md  milestone reports

experiments.db is WAL; a WAL database can't be opened on a read-only
mount (SQLite needs to write the -shm file), so the db + -wal are copied
to data/alpha/lab_snapshot/ when they change and the copy is read. A copy
taken mid-write can fail to open — then the last good result is kept.
₩0, no LLM. Missing folder/db = "not connected", never an error.

Event campaigns (①~⑨, owner 2026-12-17; ⑧ 2026-12-20; ⑨ 2026-12-23): the same runner also writes one
workspace per event family under `~/alpha_campaigns/<name>/`, mounted
read-only at `/app/alpha_campaigns`. Same layout, same WAL snapshot
dance — each into its own snapshot dir. Rows are `<bundle>__h<1|5|20>`;
the verdict key is `significant` (|t_vs_base|≥3 · dates≥30 · both halves
same sign — decided by the runner, not here). A missing campaign folder
means "not run yet", never an error.

Reading notes for the mentions campaign (why the page looks the way it
does): the runner re-runs every experiment daily in one fixed order, so
finished_at order is list order — a best-so-far curve over it is not an
improvement curve and is not computed. `analyzed` is what the runner
writes when an experiment produced no result (= "판정 불가"), and
`flagged` rows (sample < 30) are not candidates for "best".
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .. import config

log = logging.getLogger(__name__)

LAB_DIR = Path(os.getenv("ALPHA_LAB_DIR", "/app/alpha_lab"))
CAMPAIGNS_DIR = Path(os.getenv("ALPHA_CAMPAIGNS_DIR", "/app/alpha_campaigns"))
# Fixed order = the ①~⑨ numbering the owner uses (⑧ ir_events 2026-12-20,
# ⑨ foreign_flow 2026-12-23 — Stock alpha_events v8).
CAMPAIGNS = ("dart_events", "research_targets", "kg_propagation",
             "inst_persistence", "mention_contrarian", "export_yoy",
             "mention_market", "ir_events", "foreign_flow")
_SNAP = config.DATA_DIR / "alpha" / "lab_snapshot"
_CSNAP = config.DATA_DIR / "alpha" / "campaign_snapshots"
_KST = timezone(timedelta(hours=9))

_CACHE: dict = {"sig": None, "data": None}
_CCACHE: dict = {}  # campaign name -> (sig, data)
_LOCK = threading.Lock()  # render thread and /alpha share one snapshot dir


def _dir_sig(base: Path) -> tuple:
    out = []
    for name in ("experiments.db", "experiments.db-wal", "playbook.md",
                 "adapter/manifest.json"):
        try:
            s = (base / name).stat()
            out.append((name, s.st_mtime_ns, s.st_size))
        except OSError:
            out.append((name, None, None))
    try:
        ms = sorted((base / "output").glob("04_milestone_*.md"))
        out.append(("ms", ms[-1].name if ms else "", ms[-1].stat().st_mtime_ns
                    if ms else 0))
    except OSError:
        out.append(("ms", "", 0))
    return tuple(out)


def _sig() -> tuple:
    return _dir_sig(LAB_DIR)


def signature() -> str:
    """Cheap fingerprint for the dashboard render gate (stat() only)."""
    return repr((_sig(), tuple((n, _dir_sig(CAMPAIGNS_DIR / n))
                               for n in CAMPAIGNS)))


def _metric() -> dict:
    m = {"key": "sharpe", "name": "Sharpe", "maximize": True}
    try:
        man = json.loads((LAB_DIR / "adapter" / "manifest.json")
                         .read_text(encoding="utf-8"))
        met = man.get("metric") or {}
        m["key"] = met.get("extract_key") or met.get("primary_metric") or m["key"]
        m["name"] = met.get("display_name") or m["key"]
        m["maximize"] = (met.get("direction") or "maximize") != "minimize"
    except (OSError, ValueError):
        pass
    return m


def _snapshot_rows(base: Path, snap: Path) -> list[dict]:
    """Copy a WAL experiments.db (+ -wal) out of a read-only mount and read
    every row. Raises OSError/sqlite3.Error on a mid-write copy."""
    snap.mkdir(parents=True, exist_ok=True)
    for name in ("experiments.db", "experiments.db-wal"):
        src, dst = base / name, snap / name
        if src.exists():
            shutil.copy2(src, dst)
        elif dst.exists():
            dst.unlink()
    shm = snap / "experiments.db-shm"
    if shm.exists():
        shm.unlink()
    c = sqlite3.connect(snap / "experiments.db", timeout=5)
    c.row_factory = sqlite3.Row
    try:
        rows = [dict(r) for r in c.execute(
            "SELECT id, name, hypothesis, description, status, results_json,"
            " error, created_at, finished_at, updated_at FROM experiments")]
    finally:
        c.close()
    for r in rows:
        res = {}
        if r.get("results_json"):
            try:
                res = json.loads(r["results_json"])
            except (ValueError, TypeError):
                res = {}
        r["res"] = res if isinstance(res, dict) else {}
    return rows


def _verdict(res: dict) -> str:
    if res.get("flagged") is True:
        return "FLAGGED(표본<30)"
    sc = res.get("split_consistent")
    if sc is True:
        return "기간 일관"
    if sc is False:
        return "기간 불일치"
    return "—"


def _read_db(metric: dict) -> dict:
    rows = _snapshot_rows(LAB_DIR, _SNAP)
    counts: dict[str, int] = {}
    scored, flagged_n = [], 0
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
        val = None
        try:
            v = r["res"].get(metric["key"])
            val = float(v) if v is not None else None
        except (ValueError, TypeError):
            val = None
        r["metric"] = val
        r["eff_n"] = r["res"].get("eff_n")
        r["verdict"] = _verdict(r["res"])
        if val is None or val != val:  # drop missing / NaN
            continue
        if r["res"].get("flagged") is True:
            flagged_n += 1  # sample < 30 — never a "best" candidate
            continue
        scored.append(r)
    sign = 1 if metric["maximize"] else -1
    board = sorted(scored, key=lambda r: -sign * r["metric"])[:10]
    # Only rows that need a look: no result (analyzed) or failed — the
    # rest are re-run daily and their timestamps carry no news.
    attention = sorted((r for r in rows if r["status"] in ("analyzed", "failed")),
                       key=lambda r: -(r.get("updated_at") or 0))[:8]
    cancelled = counts.get("cancelled", 0)
    return {"counts": counts, "total": len(rows) - cancelled,
            "cancelled": cancelled, "board": board,
            "best": board[0]["metric"] if board else None,
            "flagged_scored": flagged_n, "attention": attention}


def _first_sentence(text: str) -> str:
    t = " ".join((text or "").split())
    m = re.search(r"(.+?[.!?。])(\s|$)", t)
    return (m.group(1) if m else t)[:160]


def _latest_milestone(base: Path) -> tuple[str, str]:
    try:
        ms = sorted((base / "output").glob("04_milestone_*.md"))
        if not ms:
            return "", ""
        return ms[-1].name, ms[-1].read_text(encoding="utf-8",
                                               errors="replace")[:8000]
    except OSError:
        return "", ""


def _campaign(name: str) -> dict:
    base = CAMPAIGNS_DIR / name
    sig = _dir_sig(base)
    hit = _CCACHE.get(name)
    if hit and hit[0] == sig:
        return hit[1]
    d: dict = {"name": name, "title": name}
    if not base.is_dir() or not (base / "experiments.db").exists():
        d["ran"] = False
        _CCACHE[name] = (sig, d)
        return d
    d["ran"] = True
    try:
        man = json.loads((base / "adapter" / "manifest.json")
                         .read_text(encoding="utf-8"))
        title = _first_sentence(man.get("domain_description") or "")
        if title:
            d["title"] = title
    except (OSError, ValueError, AttributeError):
        pass
    try:
        rows = _snapshot_rows(base, _CSNAP / name)
    except (OSError, sqlite3.Error):
        log.warning("alpha campaign %s: snapshot unreadable (mid-write?) — "
                    "keeping last result", name, exc_info=True)
        if hit:
            return hit[1]
        rows = []
        d["read_error"] = True
    out = []
    for r in rows:
        res = r["res"]
        out.append({"name": str(r["name"] or ""), "status": r["status"], "res": res,
                    "significant": res.get("significant") is True,
                    "flagged": res.get("flagged") is True,
                    "reason": str(res.get("reason") or res.get("status")
                                  or r.get("error") or r["status"] or "")})
    out.sort(key=lambda x: x["name"])
    sig_rows = sorted((x for x in out if x["significant"]),
                      key=lambda x: -abs(_num(x["res"].get("t_vs_base")) or 0))
    d.update(rows=out, sig_rows=sig_rows, total=len(out),
             flagged_n=sum(1 for x in out if x["flagged"]))
    d["milestone_name"], d["milestone"] = _latest_milestone(base)
    _CCACHE[name] = (sig, d)
    return d


def _num(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f else None


def campaigns() -> list[dict]:
    """One dict per ①~⑨ campaign, in fixed order. Never raises per
    campaign — a broken one is reported, the rest still show."""
    with _LOCK:
        out = []
        for n in CAMPAIGNS:
            try:
                out.append(_campaign(n))
            except Exception:
                log.exception("alpha campaign %s failed", n)
                out.append({"name": n, "title": n, "ran": True,
                            "read_error": True, "rows": [], "sig_rows": [],
                            "total": 0, "flagged_n": 0})
        return out


def _ts(v) -> str:
    try:
        return datetime.fromtimestamp(float(v), _KST).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError, OSError):
        return ""


def summary() -> dict:
    """{'connected': bool, 'reason', 'metric', 'counts', 'total' (cancelled
    excluded), 'cancelled', 'board', 'best', 'flagged_scored', 'attention',
    'playbook', 'milestone', 'milestone_name'}."""
    with _LOCK:
        return _summary()


def _summary() -> dict:
    sig = _sig()
    if _CACHE["sig"] == sig and _CACHE["data"] is not None:
        return _CACHE["data"]
    if not LAB_DIR.is_dir():
        data = {"connected": False, "reason": "폴더 미연결"}
    elif not (LAB_DIR / "experiments.db").exists():
        data = {"connected": False, "reason": "폴더는 연결됨 · 아직 실험 전"}
    else:
        metric = _metric()
        try:
            db = _read_db(metric)
        except (OSError, sqlite3.Error):
            log.warning("alpha lab: experiments.db snapshot unreadable "
                        "(mid-write?) — keeping last result", exc_info=True)
            if _CACHE["data"] is not None:
                return _CACHE["data"]
            db = {"counts": {}, "total": 0, "cancelled": 0, "board": [],
                  "best": None, "flagged_scored": 0, "attention": []}
        for r in db["board"] + db["attention"]:
            r["finished"] = _ts(r.get("finished_at") or r.get("updated_at"))
        data = {"connected": True, "metric": metric, **db}
        try:
            data["playbook"] = (LAB_DIR / "playbook.md").read_text(
                encoding="utf-8", errors="replace")[:6000]
        except OSError:
            data["playbook"] = ""
        data["milestone_name"], data["milestone"] = _latest_milestone(LAB_DIR)
    _CACHE.update(sig=sig, data=data)
    return data
