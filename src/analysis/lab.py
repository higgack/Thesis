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
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .. import config

log = logging.getLogger(__name__)

LAB_DIR = Path(os.getenv("ALPHA_LAB_DIR", "/app/alpha_lab"))
_SNAP = config.DATA_DIR / "alpha" / "lab_snapshot"
_KST = timezone(timedelta(hours=9))

_CACHE: dict = {"sig": None, "data": None}
_LOCK = threading.Lock()  # render thread and /alpha share one snapshot dir


def _sig() -> tuple:
    out = []
    for name in ("experiments.db", "experiments.db-wal", "playbook.md",
                 "adapter/manifest.json"):
        try:
            s = (LAB_DIR / name).stat()
            out.append((name, s.st_mtime_ns, s.st_size))
        except OSError:
            out.append((name, None, None))
    try:
        ms = sorted((LAB_DIR / "output").glob("04_milestone_*.md"))
        out.append(("ms", ms[-1].name if ms else "", ms[-1].stat().st_mtime_ns
                    if ms else 0))
    except OSError:
        out.append(("ms", "", 0))
    return tuple(out)


def signature() -> str:
    """Cheap fingerprint for the dashboard render gate (stat() only)."""
    return repr(_sig())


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


def _read_db(metric: dict) -> dict:
    _SNAP.mkdir(parents=True, exist_ok=True)
    for name in ("experiments.db", "experiments.db-wal"):
        src, dst = LAB_DIR / name, _SNAP / name
        if src.exists():
            shutil.copy2(src, dst)
        elif dst.exists():
            dst.unlink()
    shm = _SNAP / "experiments.db-shm"
    if shm.exists():
        shm.unlink()
    c = sqlite3.connect(_SNAP / "experiments.db", timeout=5)
    c.row_factory = sqlite3.Row
    try:
        rows = [dict(r) for r in c.execute(
            "SELECT id, name, hypothesis, description, status, results_json,"
            " error, created_at, finished_at, updated_at FROM experiments")]
    finally:
        c.close()
    counts: dict[str, int] = {}
    scored = []
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
        val = None
        if r.get("results_json"):
            try:
                v = json.loads(r["results_json"]).get(metric["key"])
                val = float(v) if v is not None else None
            except (ValueError, TypeError, AttributeError):
                val = None
        r["metric"] = val
        if val is not None and val == val:  # drop NaN
            scored.append(r)
    sign = 1 if metric["maximize"] else -1
    board = sorted(scored, key=lambda r: -sign * r["metric"])[:10]
    # Best-so-far curve in completion order: did the campaign still improve?
    done = sorted(scored, key=lambda r: r.get("finished_at") or r.get("updated_at") or 0)
    curve, best = [], None
    for r in done:
        if best is None or sign * r["metric"] > sign * best:
            best = r["metric"]
        curve.append(best)
    recent = sorted(rows, key=lambda r: -(r.get("updated_at") or 0))[:8]
    return {"counts": counts, "total": len(rows), "board": board,
            "curve": curve, "recent": recent}


def _ts(v) -> str:
    try:
        return datetime.fromtimestamp(float(v), _KST).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError, OSError):
        return ""


def summary() -> dict:
    """{'connected': bool, 'reason', 'metric', 'counts', 'total', 'board',
    'curve', 'recent', 'playbook', 'milestone', 'milestone_name'}."""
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
            db = {"counts": {}, "total": 0, "board": [], "curve": [],
                  "recent": []}
        for r in db["board"] + db["recent"]:
            r["finished"] = _ts(r.get("finished_at") or r.get("updated_at"))
        data = {"connected": True, "metric": metric, **db}
        try:
            data["playbook"] = (LAB_DIR / "playbook.md").read_text(
                encoding="utf-8", errors="replace")[:6000]
        except OSError:
            data["playbook"] = ""
        try:
            ms = sorted((LAB_DIR / "output").glob("04_milestone_*.md"))
            data["milestone_name"] = ms[-1].name if ms else ""
            data["milestone"] = (ms[-1].read_text(encoding="utf-8",
                                                  errors="replace")[:8000]
                                 if ms else "")
        except OSError:
            data["milestone_name"], data["milestone"] = "", ""
    _CACHE.update(sig=sig, data=data)
    return data
