"""Wiki topics that are one company under two names (인텔 · INTC).

Letter comparison (wiki.find_duplicates) can't see a ticker, a Korean and an
English name as one, so a model reads the whole topic list once and proposes
pairs (owner 2026-12-30). It only PROPOSES: a merge can't be undone, so
nothing changes until the owner answers `/wiki_dedup ok <numbers>`. An
approved pair is merged in the wiki (Universe draws the wiki's topics) and
becomes one entity in the KG. "no" is remembered and not proposed again.
"""
from __future__ import annotations

import asyncio
import hashlib
import html
import json
import logging
import re
import sqlite3

from .. import config
from ..llm import claude_sub, gemini
from ..store import kg, wiki

log = logging.getLogger(__name__)

PATH = config.DATA_DIR / "wiki_dupes.json"
PURPOSE = "wiki_dupes"

_SYSTEM = """너는 투자 리서치 위키의 토픽 이름을 정리한다. 토픽 이름 목록을 받고, 실제로 같은 회사·기관·인물을 가리키는데 이름만 다른 것을 모두 찾는다.

같은 것으로 본다
- 티커와 회사 이름 (INTC = 인텔)
- 한글 이름과 영어 이름 (메타 = Meta), 약칭과 정식 이름 (BofA = Bank of America)
- 띄어쓰기, 대소문자, Inc. 같은 꼬리만 다른 이름

같은 것으로 보지 않는다
- 모회사와 자회사·사업부·제품 (구글 / Google Cloud / 유튜브, 삼성전자 / 삼성전자 DS)
- 지주사와 사업회사 (알파벳 / 구글, SK / SK하이닉스)
- 이름이 비슷한 다른 회사, 상위 개념과 하위 개념
- 확실하지 않은 것

출력은 한 묶음에 한 줄, 목록에 있는 이름을 글자 그대로 " = "로 잇는다. 다른 말은 쓰지 않는다. 없으면 「없음」만 쓴다.
예시
인텔 = INTC
BofA = Bank of America"""


def _load() -> dict:
    try:
        return json.loads(PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"pairs": [], "no": []}


def _docs(rec) -> int:
    return len((rec or {}).get("doc_ids") or [])


def _tickers(names: list[str]) -> list[str]:
    """「INTC: Intel Corporation」 for topics that are listed tickers. The
    list comes from the 🔟 collector; without it the model has to know."""
    codes = [n for n in names if re.fullmatch(r"[A-Z][A-Z.\-]{0,5}|\d{4,6}", n)]
    db = config.DATA_DIR / "tenbagger" / "tenbagger.db"
    if not codes or not db.exists():
        return codes
    c = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=10)
    try:
        got = {n: c.execute("SELECT name FROM uni WHERE sym=? AND mk IN"
                            " ('US','KR')", (n.replace(".", "-"),)).fetchone()
               for n in codes}
    except sqlite3.Error:
        return codes
    finally:
        c.close()
    return [f"{n}: {r[0]}" if r else n for n, r in got.items()]


def parse(text: str, idx: dict) -> list[tuple[str, str]]:
    """[(keep, absorb)…]; the topic with more documents is kept. Names not
    in the index are dropped, a topic is absorbed at most once."""
    out, used = [], set()
    for line in (text or "").splitlines():
        names = list(dict.fromkeys(
            x for x in (y.strip() for y in line.split(" = "))
            if x in idx and x not in used))
        if len(names) < 2:
            continue
        used.update(names)
        names.sort(key=lambda n: -_docs(idx[n]))
        out += [(names[0], n) for n in names[1:]]
    return out


def _collect(text: str, idx: dict) -> dict:
    no = {tuple(sorted(p)) for p in _load()["no"]}
    pairs = [p for p in parse(text, idx) if tuple(sorted(p)) not in no]
    n = kg.edge_counts({x for p in pairs for x in p})
    d = {"pairs": [{"keep": k, "absorb": a, "dk": _docs(idx[k]),
                    "da": _docs(idx[a]), "ek": n[k], "ea": n[a], "done": 0}
                   for k, a in sorted(pairs, key=lambda p: -(
                       _docs(idx[p[0]]) + _docs(idx[p[1]])))],
         "no": [list(p) for p in sorted(no)]}
    wiki._atomic_write_json(PATH, d)
    return d


async def find() -> dict | None:
    """Read the whole topic list once. None = no model answered."""
    idx = await asyncio.to_thread(wiki._load_json, wiki._INDEX_PATH, {})
    if len(idx) < 2:
        return None
    names = sorted(idx)
    codes = await asyncio.to_thread(_tickers, names)
    user = ("티커나 종목코드로 보이는 토픽 (회사 이름을 아는 것은 함께 적음)\n"
            + "\n".join(codes) + "\n\n전체 토픽\n" + "\n".join(names))
    ok = lambda t: "없음" in t or bool(parse(t, idx))     # noqa: E731
    got = await claude_sub.try_claude(_SYSTEM, user, max_tokens=12000,
                                      purpose=PURPOSE, ok=ok)
    if not got:
        try:
            text = await gemini.complete(config.ANSWER_MODEL, _SYSTEM, user,
                                         max_tokens=12000, purpose=PURPOSE,
                                         timeout=280)
        except Exception as e:
            log.warning("wiki dupes: gemini failed (%s)", type(e).__name__)
            return None
        if not ok(text):
            return None
        got = (text, config.ANSWER_MODEL)
    return await asyncio.to_thread(_collect, got[0], idx)


def text(d: dict | None = None) -> str:
    d = d or _load()
    e = lambda s: html.escape(s, quote=False)     # noqa: E731
    left = [(i, p) for i, p in enumerate(d["pairs"], 1) if not p["done"]]
    if not left:
        return "🔗 같은 회사로 보이는 토픽 없음"
    lines = [f"🔗 <b>이름만 다른 같은 토픽 후보 {len(left)}쌍</b>",
             "왼쪽으로 합쳐져. (문서 수 · 지식그래프 관계 수)", ""]
    lines += [f"{i}. <b>{e(p['keep'])}</b> ({p['dk']}·{p['ek']:,}) ← "
              f"{e(p['absorb'])} ({p['da']}·{p['ea']:,})" for i, p in left]
    lines += ["", "합칠 번호: <code>/wiki_dedup ok 1 3-5</code> · 전부: "
              "<code>/wiki_dedup ok all</code>",
              "반대쪽 이름으로: 번호 뒤에 r (<code>ok 2r</code>)",
              "다른 회사면: <code>/wiki_dedup no 4</code> (다시 안 물어봄)",
              "⚠️ 합친 것은 되돌릴 수 없어."]
    return "\n".join(lines)


def numbers(args: list[str], total: int) -> list[tuple[int, bool]] | None:
    """「1 3-5 8r」 → [(1, False)…]; the flag = keep the other name. None =
    not understood (then nothing at all is done)."""
    if args == ["all"]:
        return [(i, False) for i in range(1, total + 1)]
    out: dict[int, bool] = {}
    for a in " ".join(args).replace(",", " ").split():
        m = re.fullmatch(r"(\d+)(?:-(\d+))?(r?)", a.lower())
        if not m:
            return None
        lo, hi = int(m[1]), int(m[2] or m[1])
        if not 1 <= lo <= hi <= total:
            return None
        out.update({i: bool(m[3]) for i in range(lo, hi + 1)})
    return list(out.items()) or None


def approve(picks: list[tuple[int, bool]]) -> dict:
    """Merge the picked pairs. Call under the wiki batch lock."""
    d, res = _load(), {"ok": [], "bad": []}
    for i, flip in picks:
        p = d["pairs"][i - 1]
        if p["done"]:
            continue
        # an earlier pick may have merged either side into another topic
        al = wiki._load_aliases()
        keep, gone = (al.get(x, x) for x in (p["keep"], p["absorb"]))
        if flip:
            keep, gone = gone, keep
        if keep != gone:
            r = wiki.merge_topics(keep, gone)
            if r.get("error"):
                res["bad"].append(f"{i}. {r['error']}")
                continue
            kg.approve_alias(gone, keep)
            res["ok"].append(f"{gone} → {keep}")
        p["done"] = 1
        wiki._atomic_write_json(PATH, d)
    return res


# The 86 pairs sent on 2026-12-30. The owner read that list and said to merge
# them all without a command, except 42 (GS is also Korea's GS holding).
_APPROVED = "888c6f74f9d431c099e2632519dcd763a98884c4"


def merge_approved() -> None:
    """One-off at boot, before the KG sweep and before the bot takes work (no
    wiki batch can run yet). Merges only if the stored list is still the one
    the owner read; `auto` in the file = done, `auto_told` = reported."""
    d = _load()
    if "auto" in d or not d["pairs"]:
        return
    seen = "".join("".join(f"{p['keep']}|{p['absorb']};".split())
                   for p in d["pairs"]).lower()
    same = hashlib.sha1(seen.encode()).hexdigest() == _APPROVED
    res = {"ok": [], "bad": []}
    if same:
        res = approve([(i, False) for i in range(1, len(d["pairs"]) + 1)
                       if i != 42])
        reject([(42, False)])
    d = _load()
    d["auto"] = {"same": same, "ok": sum(p["done"] for p in d["pairs"]) - 1
                 if same else 0, "bad": res["bad"]}
    wiki._atomic_write_json(PATH, d)
    log.info("wiki dupes: approved list merged: %s", d["auto"])


def auto_report() -> str:
    """What merge_approved() did, once; "" = nothing to say."""
    d = _load()
    if "auto" not in d or d.get("auto_told"):
        return ""
    d["auto_told"] = 1
    wiki._atomic_write_json(PATH, d)
    a = d["auto"]
    if not a["same"]:
        return ("⚠️ 토픽 후보 목록이 승인한 것과 달라서 아무것도 안 합쳤어. "
                "/wiki_dedup list")
    return "\n".join(
        [f"✅ 같은 회사 토픽 {a['ok']}쌍 합침 (골드만삭스·GS는 따로 둠)",
         "흡수된 문서 내용은 매시 정각 배치부터 차례로 들어가."]
        + [f"⚠️ {x}" for x in a["bad"]])


def reject(picks: list[tuple[int, bool]]) -> int:
    d = _load()
    for i, _flip in picks:
        p = d["pairs"][i - 1]
        if not p["done"]:
            p["done"] = 1
            d["no"].append(sorted((p["keep"], p["absorb"])))
    wiki._atomic_write_json(PATH, d)
    return len(picks)
