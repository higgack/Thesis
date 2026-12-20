"""IR PDF inbox shared by the dashboard (writer) and the bot (reader).

Why an inbox at all: KIND (kind.krx.co.kr) answers 403 to every cloud IP
we tried — this session, the us-central1 VM and an asia-northeast3 test VM
(2026-12-20) — but 200 to the owner's home PC. So the owner's PC fetches
the PDFs (scripts/kind_ir_fetch.ps1) and POSTs each one to the dashboard
(`/<token>/ir/upload`), which parks it here. The bot's daily 18:00 KST job
(`ir_inbox_daily`) turns each parked PDF into a study note (category IR)
and a RAG document.

Layout under data/ir_inbox/:
  pending/<id>.pdf + <id>.json   waiting for the 18:00 job
  done/<id>.json                 processed (PDF moved to data/files/)
  failed/<id>.pdf + <id>.json    gave up after MAX_ATTEMPTS

<id> is KIND's own id for the item (the PC script sends it), so the same
IR material uploaded twice is refused here, before any LLM spend.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

MAX_BYTES = 60 * 1024 * 1024
MAX_ATTEMPTS = 3
_ID_RE = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")


def root(data_dir: Path) -> Path:
    return Path(data_dir) / "ir_inbox"


def _dirs(data_dir: Path) -> tuple[Path, Path, Path]:
    r = root(data_dir)
    return r / "pending", r / "done", r / "failed"


def valid_id(item_id: str) -> bool:
    return bool(_ID_RE.match(item_id or ""))


def _atomic_write(path: Path, data: bytes) -> None:
    tmp = path.with_name(path.name + ".part")
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def known(data_dir: Path, item_id: str) -> bool:
    pend, done, failed = _dirs(data_dir)
    return ((pend / f"{item_id}.json").exists()
            or (done / f"{item_id}.json").exists()
            or (failed / f"{item_id}.json").exists())


def part_path(data_dir: Path, item_id: str) -> Path:
    """Where the dashboard streams an upload before park(). Streamed, not
    held in memory: the dashboard container is capped at 200 MB."""
    pend, _done, _failed = _dirs(data_dir)
    pend.mkdir(parents=True, exist_ok=True)
    return pend / f"{item_id}.pdf.part"


def park(data_dir: Path, item_id: str, part: Path, meta: dict) -> str:
    """Promote a fully streamed upload. Returns 'ok' or 'duplicate'. The
    PDF lands before its .json, and the reader only looks at .json files,
    so a half-written upload is never picked up."""
    pend, _done, _failed = _dirs(data_dir)
    if known(data_dir, item_id):
        Path(part).unlink(missing_ok=True)
        return "duplicate"
    os.replace(part, pend / f"{item_id}.pdf")
    m = dict(meta)
    m["id"] = item_id
    m.setdefault("attempts", 0)
    _atomic_write(pend / f"{item_id}.json",
                  json.dumps(m, ensure_ascii=False).encode("utf-8"))
    return "ok"


def pending(data_dir: Path) -> list[dict]:
    """Parked items, oldest upload first. A corrupt .json is skipped (it
    stays on disk for a human to look at) rather than stopping the run."""
    pend, _done, _failed = _dirs(data_dir)
    if not pend.exists():
        return []
    out = []
    for j in sorted(pend.glob("*.json"), key=lambda p: p.stat().st_mtime):
        try:
            m = json.loads(j.read_text(encoding="utf-8"))
        except Exception:
            continue
        pdf = pend / f"{j.stem}.pdf"
        if not pdf.exists():
            continue
        m["id"] = j.stem
        m["_pdf"] = str(pdf)
        out.append(m)
    return out


def _meta_bytes(meta: dict) -> bytes:
    clean = {k: v for k, v in meta.items() if not k.startswith("_")}
    return json.dumps(clean, ensure_ascii=False).encode("utf-8")


def mark_done(data_dir: Path, meta: dict) -> None:
    pend, done, _failed = _dirs(data_dir)
    done.mkdir(parents=True, exist_ok=True)
    _atomic_write(done / f"{meta['id']}.json", _meta_bytes(meta))
    (pend / f"{meta['id']}.json").unlink(missing_ok=True)
    (pend / f"{meta['id']}.pdf").unlink(missing_ok=True)


def mark_attempt(data_dir: Path, meta: dict, error: str) -> bool:
    """Count a failed attempt. Returns True when the item was moved to
    failed/ (attempts exhausted), False when it stays pending for the
    next daily run."""
    pend, _done, failed = _dirs(data_dir)
    meta["attempts"] = int(meta.get("attempts") or 0) + 1
    meta["last_error"] = (error or "")[:300]
    if meta["attempts"] < MAX_ATTEMPTS:
        _atomic_write(pend / f"{meta['id']}.json", _meta_bytes(meta))
        return False
    failed.mkdir(parents=True, exist_ok=True)
    src = pend / f"{meta['id']}.pdf"
    if src.exists():
        os.replace(src, failed / f"{meta['id']}.pdf")
    _atomic_write(failed / f"{meta['id']}.json", _meta_bytes(meta))
    (pend / f"{meta['id']}.json").unlink(missing_ok=True)
    return True
