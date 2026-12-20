"""KIND IR자료실 목록 → `data/alpha/ir_events.csv` (Alpha ⑧, 2026-12-20).

The owner's PC already reads the IR materials list every run (see
`kind_ir_fetch.ps1`); it now also POSTs the rows it saw — plus, once, the
list going back to 2018 — to the dashboard `/<token>/ir/list`. Each row is
one IR posting (company + date), which is the event the Stock repo's
`bot/alpha_events.py` campaign ⑧ `ir_events` measures: the price path
after a company held an IR. Stock reads this file from the host path
`~/Thesis/data/alpha/` like `mentions_daily.csv`.

₩0, no LLM. The CSV is the store (≤ ~20k rows, rewritten atomically on
each POST under one lock); `ir_seq` (KIND's own posting id) is the key, so
a re-sent row is a no-op.

`code` is derived: KIND's company id (`companysummary_open('27865')`) is
the 5-character issuer code, i.e. the 6-character listing code without its
last character, which is 0 for common shares (HLB바이오스텝 278650 ↔ 27865,
엑셈 205100 ↔ 20510). A preferred-share-only listing would be wrong; Stock
drops any code Yahoo has no bars for.
"""
from __future__ import annotations

import csv
import io
import os
import re
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

FIELDS = ("ir_seq", "isur_cd", "code", "company", "date", "first_seen")
MAX_BODY = 4 * 1024 * 1024
_SEQ_RE = re.compile(r"^\d{1,12}$")
_ISUR_RE = re.compile(r"^[0-9A-Z]{5,6}$")
_DATE_RE = re.compile(r"^(19|20)\d{2}-\d{2}-\d{2}$")
_LOCK = threading.Lock()
_KST = timezone(timedelta(hours=9))


def path(data_dir: Path) -> Path:
    return Path(data_dir) / "alpha" / "ir_events.csv"


def code_of(isur: str) -> str:
    return isur if len(isur) == 6 else isur + "0"


def clean(row) -> dict | None:
    """One posted row → stored row, or None if any field is malformed."""
    if not isinstance(row, dict):
        return None
    seq = str(row.get("seq") or "").strip()
    isur = str(row.get("isur") or "").strip().upper()
    date = str(row.get("date") or "").strip()
    company = " ".join(str(row.get("company") or "").split())[:100]
    if not (_SEQ_RE.match(seq) and _ISUR_RE.match(isur) and _DATE_RE.match(date)):
        return None
    return {"ir_seq": seq, "isur_cd": isur, "code": code_of(isur),
            "company": company, "date": date}


def load(data_dir: Path) -> dict[str, dict]:
    p = path(data_dir)
    if not p.exists():
        return {}
    out = {}
    with open(p, encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            if r.get("ir_seq"):
                out[r["ir_seq"]] = {k: r.get(k) or "" for k in FIELDS}
    return out


def merge(data_dir: Path, rows: list) -> tuple[int, int, int]:
    """Add new rows. Returns (added, rejected, total). Existing rows are
    never changed — the first sighting's `first_seen` is the record of
    when we knew it."""
    today = datetime.now(_KST).date().isoformat()
    good = [c for c in (clean(r) for r in rows) if c]
    rejected = len(rows) - len(good)
    with _LOCK:
        cur = load(data_dir)
        added = 0
        for g in good:
            if g["ir_seq"] not in cur:
                cur[g["ir_seq"]] = {**g, "first_seen": today}
                added += 1
        if added:
            buf = io.StringIO()
            w = csv.DictWriter(buf, fieldnames=FIELDS, lineterminator="\n")
            w.writeheader()
            for r in sorted(cur.values(), key=lambda r: (r["date"], int(r["ir_seq"]))):
                w.writerow(r)
            p = path(data_dir)
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(".csv.tmp")
            with open(tmp, "w", encoding="utf-8", newline="") as f:
                f.write(buf.getvalue())
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, p)
        return added, rejected, len(cur)
