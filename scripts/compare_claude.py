"""One-off, READ-ONLY comparison: study notes and wiki pages written by
Gemini (what is already saved) vs Claude (written now, through the owner's
Claude SUBSCRIPTION — `claude -p`, no API key, no separate bill).

Why (2026-12-24): notes + wiki are ~₩16,000/month on Gemini Flash. The owner
has unused Pro quota and does not want a separately billed API key, but only
they can judge the quality.

- Gemini is NOT called again: its side is the saved note / page. The Claude
  side uses subscription quota; --notes / --wiki bound it.
- Never pass ANTHROPIC_API_KEY to the child: `claude -p` prefers it over the
  subscription login and would bill the Console account.
- Same prompt and same post-processing as production: notes go through the
  real synth.synthesize() with just the model call swapped; wiki uses
  _MERGE_SYSTEM / _build_merge_user / _parse_merge.
- Same INPUT, checked: a note's web page is fetched again and its hash is
  compared with notes.content_hash (covers the first 4,000 chars). Wiki
  uses pages created in one go and never appended to.
- data/ is mounted read-only and DATA_DIR points at a temp folder, so
  nothing the bot owns can be written. The Gemini key is a dummy.
- `claude` runs with no tools, no settings and an empty folder as cwd: the
  input is web text, so it must not be able to act on anything it says.
- The report hides which side is which until 「모델 공개」 is pressed.

Run on the VM:  bash ~/Thesis/scripts/compare_claude.sh
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlparse

MODELS = {"sonnet": ("claude-sonnet-5-6", "Claude Sonnet 5.6"),
          "haiku": ("claude-haiku-5-5", "Claude Haiku 5.5")}
CALL_TIMEOUT_SEC = 900


class Stop(Exception):
    """Fatal for the whole run (login rejected, quota used up)."""


class Claude:
    def __init__(self, model: str, effort: str, exe: str, token: str):
        self.model, self.label = MODELS[model]
        self.effort, self.exe = effort, exe
        self.home = tempfile.mkdtemp(prefix="claude_home_")
        self.cwd = tempfile.mkdtemp(prefix="claude_cwd_")
        # Built from scratch, not copied: nothing else may reach the child.
        self.env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": self.home, "LANG": "C.UTF-8",
            "CLAUDE_CODE_OAUTH_TOKEN": token,
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            "DISABLE_AUTOUPDATER": "1",
        }
        if os.environ.get("CMP_TEST_BASE_URL"):  # stub server, tests only
            self.env["ANTHROPIC_BASE_URL"] = os.environ["CMP_TEST_BASE_URL"]
        self.item = {}

    def begin(self) -> None:
        self.item = {"in": 0, "out": 0, "sec": 0.0, "note": ""}

    def call(self, system: str, user: str, max_tokens: int) -> str:
        sysfile = Path(self.home) / "system.txt"
        sysfile.write_text(system, encoding="utf-8")
        t0 = time.monotonic()
        try:
            r = subprocess.run(
                [self.exe, "-p", "--model", self.model, "--effort", self.effort,
                 "--system-prompt-file", str(sysfile), "--tools", "",
                 "--strict-mcp-config", "--setting-sources", "",
                 "--disable-slash-commands", "--no-session-persistence",
                 "--output-format", "json"],
                input=user, capture_output=True, encoding="utf-8",
                errors="replace", cwd=self.cwd, timeout=CALL_TIMEOUT_SEC,
                env={**self.env,
                     "CLAUDE_CODE_MAX_OUTPUT_TOKENS": str(max_tokens)})
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"{CALL_TIMEOUT_SEC // 60}분 안에 끝나지 않음") \
                from None
        except OSError as e:
            raise Stop(f"claude 실행 불가: {e}") from None
        try:
            d = json.loads(r.stdout)
        except ValueError:
            raise Stop("claude 가 결과를 주지 않음: "
                       + (r.stderr or r.stdout).strip()[:300]) from None
        text, status = str(d.get("result") or ""), d.get("api_error_status")
        if d.get("is_error"):
            if status in (401, 403, 429) or re.search(
                    r"limit|log ?in|authenticat|credit", text, re.I):
                raise Stop(f"구독 로그인 또는 한도 문제 ({status or '-'}): "
                           f"{text[:300]}")
            raise RuntimeError(text[:200] or str(d.get("subtype")))
        u, it = d.get("usage") or {}, self.item
        it["in"] += sum(int(u.get(k) or 0) for k in (
            "input_tokens", "cache_creation_input_tokens",
            "cache_read_input_tokens"))
        it["out"] += int(u.get("output_tokens") or 0)
        it["sec"] += time.monotonic() - t0
        if d.get("stop_reason") == "refusal":
            raise RuntimeError("Claude가 답변을 거절함 (안전 필터)")
        if d.get("stop_reason") == "max_tokens":
            it["note"] = "출력 한도에서 잘림"
        return text


def open_ro(path: Path) -> sqlite3.Connection:
    """mode=ro; immutable is the fallback for a WAL db on a :ro mount that
    has no -shm (it then misses only the not-yet-checkpointed rows)."""
    if not path.exists():
        sys.exit(f"파일이 없습니다: {path}")
    err = None
    for q in ("mode=ro", "mode=ro&immutable=1"):
        try:
            c = sqlite3.connect(f"file:{path}?{q}", uri=True, timeout=30)
            c.row_factory = sqlite3.Row
            c.execute("SELECT count(*) FROM sqlite_master").fetchone()
            return c
        except sqlite3.OperationalError as e:
            err = e
    sys.exit(f"{path} 를 읽을 수 없습니다: {err}")


# --- display clean-up: the same on both sides, so nothing but the writing
# itself gives the model away ---------------------------------------------

def clean_note(md: str) -> str:
    md = re.sub(r"\A---\n.*?\n---\n", "", md, flags=re.S)
    return re.sub(r"(?m)^> 출처: .*\n?", "", md, count=1).strip()


def clean_wiki(md: str) -> str:
    md = re.sub(r"\A---\n.*?\n---\n", "", md, flags=re.S)
    return re.sub(r"\[\[(.+?)\]\]",
                  lambda m: "[" + re.split(r"\\?\|", m[1], maxsplit=1)[-1]
                  .replace("[", "").replace("]", "") + "]", md).strip()


def with_questions(md: str, qs) -> str:
    rows = [f"{i}. **{q['question']}**  \n   {q['answer']}"
            for i, q in enumerate(qs, 1)]
    return md + ("\n\n---\n\n## 복습 질문\n\n" + "\n".join(rows)
                 if rows else "\n\n---\n\n(복습 질문 없음)")


# --- picking samples ------------------------------------------------------

# The bot itself writes with Claude since this day; later items are no
# Gemini sample.
GEMINI_UNTIL = "2026-12-24"


async def pick_notes(data: Path, want: int, ids: list[str], tries: int):
    from src.ingest import loaders
    from src.ingest.textnorm import strip_invisible
    from src.store.meta import compute_body_hash
    db = open_ro(data / "notes.db")
    rows = db.execute(
        "SELECT * FROM notes WHERE source_ref LIKE 'http%' "
        "ORDER BY created DESC").fetchall()
    if ids:
        rows = [r for r in rows if r["id"] in ids]
        want = len(rows)
    else:
        rows = [r for r in rows
                if r["created"] < GEMINI_UNTIL and r["content_hash"]
                and r["source_type"] in ("web", "blog")
                and (r["mode"] or "normal") == "normal"]
    out, spare, hosts = [], [], set()
    for r in rows[:len(rows) if ids else tries]:
        if len(out) >= want:
            break
        host = urlparse(r["source_ref"]).netloc
        if host in hosts and not ids:
            continue  # different sites, so one site's style can't decide it
        md = data / "notes" / Path(r["md_path"] or "").name
        if not md.is_file():
            continue
        try:
            title, body, _h, _l = await asyncio.wait_for(
                loaders.load_url(r["source_ref"], free_only=True), 90)
        except Exception as e:
            print(f"  - 건너뜀 (원문 못 받음 {type(e).__name__}): {r['title'][:40]}")
            continue
        body = strip_invisible(body or "")
        if len(body) < 800:
            print(f"  - 건너뜀 (원문이 비었거나 짧음): {r['title'][:40]}")
            continue
        same = compute_body_hash(body) == r["content_hash"]
        qs = [dict(q) for q in db.execute(
            "SELECT question,answer FROM questions WHERE note_id=?",
            (r["id"],))]
        c = {"kind": "노트", "title": r["title"], "url": r["source_ref"],
             "stype": r["source_type"], "body": body,
             "src_title": strip_invisible(title or ""),
             "mode": r["mode"] or "normal", "chars": len(body),
             "same": same, "g_krw": r["cost_krw"], "g_sec": r["gen_seconds"],
             "gemini": with_questions(
                 clean_note(md.read_text(encoding="utf-8")), qs)}
        if same or ids:
            out.append(c)
            hosts.add(host)
            print(f"  + {'원문 동일' if same else '원문 바뀜'}: {r['title'][:50]}")
        else:
            spare.append(c)
            print(f"  - 보류 (원문이 그때와 다름): {r['title'][:40]}")
    # Better a flagged sample than none.
    out += spare[:max(0, want - len(out))]
    db.close()
    return out


def pick_wiki(data: Path, want: int):
    from src.store import wiki
    d = wiki._wiki_dir()
    if d is None or not d.is_dir():
        print("  - 위키 폴더를 찾지 못해 위키는 건너뜁니다")
        return []
    idx = json.loads((data / "wiki_index.json").read_text(encoding="utf-8"))
    recs = [(t, r) for t, r in idx.items() if isinstance(r, dict)
            and r.get("created") and r.get("created") == r.get("updated")
            and r["created"] < GEMINI_UNTIL
            and 1 <= len(r.get("doc_ids") or []) <= 6]
    # Newest first, multi-document pages before single-document ones.
    recs.sort(key=lambda x: x[1]["created"], reverse=True)
    recs.sort(key=lambda x: len(x[1]["doc_ids"]) < 2)
    db, out, used = open_ro(data / "meta.db"), [], set()
    for topic, r in recs:
        if len(out) >= want:
            break
        ids = r["doc_ids"]
        p = d / (r.get("file") or f"{wiki._slug(topic)}.md")
        # One article often opens several topics; show it once.
        if used & set(ids) or not p.is_file():
            continue
        page = p.read_text(encoding="utf-8")
        if re.search(r"(?m)^## 📌 .*업데이트", page):
            continue
        got = {x["id"]: dict(x) for x in db.execute(
            "SELECT id,title,summary FROM documents WHERE id IN (%s)"
            % ",".join("?" * len(ids)), ids)}
        docs = [got[i] for i in ids if i in got and got[i]["summary"]]
        if len(docs) != len(ids):
            continue
        used |= set(ids)
        out.append({"kind": "위키", "title": topic, "topic": topic,
                    "docs": docs, "url": "", "same": True,
                    "chars": sum(len(x["summary"]) for x in docs),
                    "g_krw": None, "g_sec": None, "gemini": clean_wiki(page)})
        print(f"  + 자료 {len(docs)}건: {topic[:50]}")
    db.close()
    return out


# --- writing the Claude side ----------------------------------------------

async def write_note(c: dict, claude: Claude) -> str:
    from src.notes import synth
    stop: list[Stop] = []

    async def complete(_model, system, user, max_tokens=32768, **_kw):
        try:
            return await asyncio.to_thread(
                claude.call, system, user, max_tokens), False
        except Stop as e:  # synthesize() swallows exceptions
            stop.append(e)
            raise
        except Exception as e:
            claude.item["note"] = str(e)[:200] or type(e).__name__
            raise
    synth.claude_sub = SimpleNamespace(complete_ex=complete)
    synth._cost = SimpleNamespace(last_call=lambda _p: {"cost_krw": 0.0})
    n = await synth.synthesize(c["stype"], c["url"], c["body"],
                               c["src_title"] or None, mode=c["mode"])
    if stop:
        raise stop[0]
    if not n:
        raise RuntimeError(claude.item["note"] or "노트가 만들어지지 않음")
    return with_questions(clean_note(n["md"]), n["questions"])


async def write_wiki(c: dict, claude: Claude) -> str:
    from src import config
    from src.store import wiki
    raw = await asyncio.to_thread(
        claude.call, wiki._MERGE_SYSTEM,
        wiki._build_merge_user(c["topic"], "", c["docs"]),
        config.WIKI_MERGE_MAX_TOKENS)
    return clean_wiki(wiki._parse_merge(raw)[0])


# --- report ---------------------------------------------------------------

_CSS = """
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);line-height:1.65;
font-family:system-ui,-apple-system,'Apple SD Gothic Neo','Malgun Gothic',sans-serif}
main{max-width:1500px;margin:0 auto;padding:20px 14px 60px}
h1{font-size:22px;color:var(--heading)}h2{font-size:18px;color:var(--heading)}
section{border-top:1px solid var(--border);margin-top:28px;padding-top:6px}
.meta{color:var(--muted);font-size:13px}.warn{color:var(--danger)}
.pair{display:grid;grid-template-columns:1fr 1fr;gap:14px}
.card{background:var(--panel);border:1px solid var(--border);border-radius:8px;
padding:14px;min-width:0;overflow-wrap:anywhere}
.tag{font-weight:700;color:var(--accent)}.who{display:none;color:var(--muted)}
.open .who{display:inline}.md{font-size:14.5px}
.md pre{white-space:pre-wrap;background:var(--panel-alt);padding:10px;border-radius:6px}
.md table{border-collapse:collapse;display:block;overflow-x:auto}
.md td,.md th{border:1px solid var(--border);padding:4px 8px;text-align:left}
.md h1{font-size:19px}.md h2{font-size:17px}.md h3{font-size:15px}
.raw{white-space:pre-wrap}
button{font:inherit;padding:8px 14px;border-radius:6px;cursor:pointer;
border:1px solid var(--border-input);background:var(--panel);color:var(--text)}
@media(max-width:800px){.pair{grid-template-columns:1fr}}
"""

_JS = """
(function(){
  var TICK = String.fromCharCode(96);
  document.querySelectorAll('.reveal').forEach(function(b){
    b.onclick = function(){ b.closest('section').classList.toggle('open'); };
  });
  document.getElementById('all').onclick = function(){
    document.querySelectorAll('section').forEach(function(s){s.classList.add('open');});
  };
  // Offline / blocked CDN: the plain text below stays readable.
  if(!window.marked || !window.DOMPurify) return;
  document.querySelectorAll('.md').forEach(function(el){
    var fence = new RegExp('(' + TICK + TICK + TICK + '[\\\\s\\\\S]*?' + TICK + TICK
      + TICK + '|' + TICK + '[^' + TICK + ']*' + TICK + ')');
    var src = el.textContent.split(fence).map(function(p, i){
      return i % 2 ? p : p.replace(/~/g, '\\\\~');
    }).join('');
    el.innerHTML = window.DOMPurify.sanitize(window.marked.parse(src));
    el.classList.remove('raw');
  });
  if(!window.mermaid) return;
  window.mermaid.initialize({startOnLoad:false, securityLevel:'strict'});
  document.querySelectorAll('code.language-mermaid').forEach(function(c, i){
    window.mermaid.render('m' + i, c.textContent).then(function(r){
      var d = document.createElement('div');
      d.innerHTML = r.svg;
      c.closest('pre').replaceWith(d);
    }).catch(function(){});
  });
})();
"""


def render(items: list[dict], label: str, effort: str, seed: int) -> str:
    from html import escape as e
    from src.dashboard.widgets import DESIGN_TOKENS_CSS
    rng = random.Random(seed)
    parts = []
    for n, c in enumerate(items, 1):
        st = c["stat"]
        g = "Gemini 2.5 Flash"
        if c["g_krw"]:
            g += f" · ₩{c['g_krw']:.1f} · {c['g_sec'] or 0:.0f}초"
        h = (f"{label} · 구독 사용 · {st['sec']:.0f}초 · "
             f"입력 {st['in']:,} / 출력 {st['out']:,} 토큰")
        sides = [(g, c["gemini"], ""), (h, c["claude"], st["note"])]
        rng.shuffle(sides)
        cards = "".join(
            f'<div class="card"><p><span class="tag">{"AB"[i]}</span> '
            f'<span class="meta">{len(md):,}자</span> '
            f'<span class="who">— {e(who)}'
            + (f' <span class="warn">({e(note)})</span>' if note else "")
            + f'</span></p><div class="md raw">{e(md)}</div></div>'
            for i, (who, md, note) in enumerate(sides))
        src = (f'<a href="{e(c["url"], quote=True)}" rel="noopener noreferrer">'
               '원문 보기</a> · ' if c["url"] else "")
        warn = ("" if c["same"] else
                ' <span class="warn">⚠️ 원문이 그때와 달라져 참고용</span>')
        parts.append(
            f'<section><h2>{n}. [{c["kind"]}] {e(c["title"])}</h2>'
            f'<p class="meta">{src}입력 {c["chars"]:,}자{warn}</p>'
            '<p><button class="reveal">모델 공개 / 숨기기</button></p>'
            f'<div class="pair">{cards}</div></section>')
    cdn = "https://cdn.jsdelivr.net/npm/"
    libs = "".join(f'<script src="{cdn}{p}"></script>' for p in (
        "marked@12.0.0/marked.min.js", "dompurify@3.1.6/dist/purify.min.js",
        "mermaid@11/dist/mermaid.min.js"))
    return (
        '<!DOCTYPE html><html lang="ko"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        "<title>Gemini vs Claude 품질 비교</title>"
        f"<style>{DESIGN_TOKENS_CSS}{_CSS}</style></head><body><main>"
        "<h1>Gemini vs Claude 품질 비교</h1>"
        "<p>같은 원문·같은 지시문으로 쓴 글입니다. A/B 순서는 항목마다 섞여 "
        "있습니다. 먼저 읽고 고른 뒤 「모델 공개」를 누르세요.</p>"
        "<p class='meta'>볼 것: 숫자가 원문과 맞는지 · 빠진 핵심 · 원문에 없는 "
        "내용 · 읽기 편한지</p>"
        f"<p class='meta'>Claude는 구독 한도로 작성 · 생각 강도 {e(effort)}</p><p><button id='all'>전부 공개</button></p>"
        + "".join(parts) + f"</main>{libs}<script>{_JS}</script></body></html>")


async def run(a, token: str) -> int:
    data = Path(a.data)
    print("1/3 비교할 노트 고르는 중")
    items = await pick_notes(data, a.notes, a.note, a.tries) \
        if a.notes or a.note else []
    print("2/3 비교할 위키 페이지 고르는 중")
    items += pick_wiki(data, a.wiki) if a.wiki else []
    if not items:
        print("비교할 항목을 찾지 못했습니다. 구독 한도도 쓰지 않았습니다.")
        return 1
    print(f"3/3 Claude로 {len(items)}건 쓰는 중 (건당 1~3분 걸릴 수 있음)")
    claude, done = Claude(a.model, a.effort, a.claude, token), []
    for i, c in enumerate(items, 1):
        claude.begin()
        try:
            c["claude"] = await (write_note if c["kind"] == "노트"
                                 else write_wiki)(c, claude)
        except Stop as e:
            print(f"중단: {e}")
            break
        except Exception as e:
            print(f"  [{i}/{len(items)}] 실패: {str(e)[:200] or type(e).__name__}")
            continue
        c["stat"] = claude.item
        done.append(c)
        print(f"  [{i}/{len(items)}] {claude.item['sec']:.0f}초 "
              f"출력 {claude.item['out']:,}토큰  {c['title'][:40]}")
    print("Claude 토큰 합계: 입력 {:,} / 출력 {:,} (구독 한도에서 사용)".format(
        sum(c["stat"]["in"] for c in done), sum(c["stat"]["out"] for c in done)))
    if not done:
        print("결과 파일을 만들지 못했습니다.")
        return 1
    Path(a.out).write_text(
        render(done, claude.label, a.effort, random.randrange(1 << 30)),
        encoding="utf-8")
    print(f"완료: {len(done)}건 비교 파일 저장")
    return 0


def send(path: str) -> int:
    """Send the report to the owner's Telegram DM via the bot's own API
    server. Prints no exception text: it would contain the bot token."""
    import httpx

    def env(k):  # docker --env-file keeps the quotes compose strips
        return os.getenv(k, "").strip().strip("\"'")
    base = env("TELEGRAM_BASE_URL").rstrip("/") or "https://api.telegram.org/bot"
    try:
        r = httpx.post(
            f"{base}{env('TELEGRAM_BOT_TOKEN')}/sendDocument", timeout=120,
            data={"chat_id": env("TELEGRAM_OWNER_ID"),
                  "caption": "Gemini vs Claude 품질 비교"},
            files={"document": ("compare_claude.html",
                                Path(path).read_bytes(), "text/html")})
        ok = r.status_code == 200 and r.json().get("ok")
        why = f"HTTP {r.status_code}"
    except Exception as e:
        ok, why = False, type(e).__name__
    print("텔레그램으로 보냈습니다." if ok else f"텔레그램 전송 실패 ({why})")
    return 0 if ok else 1


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--data", default="/app/data")
    p.add_argument("--app", default="/app")
    p.add_argument("--out", default="/out/compare_claude.html")
    p.add_argument("--notes", type=int, default=3)
    p.add_argument("--wiki", type=int, default=3)
    p.add_argument("--note", action="append", default=[],
                   help="compare this note id (repeatable)")
    p.add_argument("--tries", type=int, default=30)
    p.add_argument("--effort", default="medium",
                   choices=["low", "medium", "high"])
    p.add_argument("--model", default="sonnet", choices=list(MODELS))
    p.add_argument("--claude", default="claude", help="path of the CLI")
    p.add_argument("--send", help="send this file to Telegram and exit")
    a = p.parse_args()
    if a.send:
        return send(a.send)
    token = os.environ.pop("CLAUDE_CODE_OAUTH_TOKEN", "").strip()
    if not token:
        sys.exit("CLAUDE_CODE_OAUTH_TOKEN 이 비어 있습니다.")
    # Before any src import: config creates folders under DATA_DIR and
    # requires these variables. The dummies also make sure no Gemini or
    # Telegram call can succeed from here.
    os.environ.update(DATA_DIR=tempfile.mkdtemp(prefix="cmp_"),
                      TELEGRAM_BOT_TOKEN="0:unused", TELEGRAM_OWNER_ID="0",
                      GEMINI_BACKEND="aistudio", GOOGLE_API_KEY="unused")
    sys.path.insert(0, a.app)
    return asyncio.run(run(a, token))


if __name__ == "__main__":
    sys.exit(main())
