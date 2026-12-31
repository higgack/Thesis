"""🔟 텐배거 — listed stocks that rose 10x inside the last 10 years
(US · KR · JP · TW · CN · HK).

Owner 2026-12-27: company, sector, industry, how long it took, what drove
it and what the price did afterwards, on its own dashboard page.

Runs as its OWN process (`python -m src.analysis.tenbagger`, started by
tenbagger_job.py): ~20,000 price series would otherwise compete with the bot
for the GIL. Slow on purpose (one Yahoo call a second; the Stock bots share
this IP) and resumable: every symbol is saved as it arrives. No LLM here.

Sources: TradingView scanner (list, sector/industry, same taxonomy for all
markets; same request the Stock repo uses) · Yahoo weekly bars + splits ·
Naver charts (second look, not TW; the addresses pykrx and Stock use) ·
SEC XBRL frames (US yearly revenue/profit) · OpenDART fnlttMultiAcnt (KR) ·
EDINET annual reports (JP, needs EDINET_API_KEY) · FinMind (TW) · Eastmoney
(CN, HK). Yahoo yearly figures (~4 years) only fill what those lack. Request
shapes come from the Stock repo (EDINET, FinMind) and AkShare (Eastmoney).

Definitions (shown on the page — change both together):
- weekly closes, split-adjusted, no dividends. Low = the lowest close so
  far; achieved = first weekly close >= 10x that low. A close at or below
  the low ends the episode. One row per company: its highest episode.
- splits: Yahoo's prices are already adjusted. A split Yahoo lists but did
  not apply is applied here (fix_splits). A move that looks like a split
  nobody lists (close to 1/n or n, turnover unchanged) is never corrected:
  the stock is flagged, or left out when its 10x depends on it.
- a stock near 10x or with a suspicious step gets a second look at Naver's
  prices (KR: 수정주가, always believed; US/JP/CN/HK: where the two step
  apart, the calmer one is believed) or, in TW, the official split, par
  value and capital reduction lists.
- left out: a rise that contains a weekly jump normal trading can't make.
- only stocks listed TODAY are in the list, so delisted ones are missing
  and every "afterwards" number is on the optimistic side.
"""
from __future__ import annotations

import csv
import io
import json
import logging
import math
import os
import re
import sqlite3
import statistics
import sys
import threading
import time
import zipfile
import zlib
from bisect import bisect_right
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache

from .. import config

log = logging.getLogger("tenbagger")

DIR = config.DATA_DIR / "tenbagger"
DB = DIR / "tenbagger.db"
REPORT = DIR / "report.json"
KST = timezone(timedelta(hours=9))
X = 10.0
PAUSE = float(os.getenv("TENBAGGER_PAUSE_SEC", "1.0"))
PUBLISH_SEC = 300      # the page fills up while a round is running
_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")
# SEC wants a contact in the UA; a generic one, never the owner's address.
_SEC_UA = "ResearchBot contact@example.com"
# market → TradingView market, name, flag, currency, index, and:
#   week  a weekly close ratio normal trading can't reach (KR ±30% a day =
#         x3.71, CN ±20% = x2.5, TW ±10% = x1.6, each with some room for
#         resumed trading; US/JP/HK have no tight daily limit)
#   thin  turnover per week around the low below which it's 저유동성
#   rev   smaller base revenue → the growth ratio is noise
# Order = fetch order and column order (US and KR first).
MARKETS = {
    "US": dict(tv="america", name="미국", flag="🇺🇸", cur="USD",
               index="^GSPC", week=6.0, thin=1e6, rev=1e6),
    "KR": dict(tv="korea", name="한국", flag="🇰🇷", cur="KRW",
               index="^KS11", week=3.75, thin=1e9, rev=1e9),
    "JP": dict(tv="japan", name="일본", flag="🇯🇵", cur="JPY",
               index="^N225", week=6.0, thin=1.5e8, rev=1.5e8),
    "TW": dict(tv="taiwan", name="대만", flag="🇹🇼", cur="TWD",
               index="^TWII", week=2.5, thin=3e7, rev=3e7),
    "CN": dict(tv="china", name="중국", flag="🇨🇳", cur="CNY",
               index="000001.SS", week=3.75, thin=7e6, rev=7e6),
    "HK": dict(tv="hongkong", name="홍콩", flag="🇭🇰", cur="HKD",
               index="^HSI", week=6.0, thin=8e6, rev=8e6),
}
_LISTED = ",".join(MARKETS)     # state value once these lists were read
_FIN_VER = "3"     # bump when a source of yearly figures is added: the next
#                    start then redoes the figures only, not the prices
_PX_VER = "2"      # bump when analyze() changes: prices are read again, new
#                    stocks first, because only tenbaggers' bars are stored


class Stop(Exception):
    """The source refuses for now; the next hourly start resumes."""


@contextmanager
def conn():
    DIR.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB, timeout=30)
    c.row_factory = sqlite3.Row
    try:
        c.execute("PRAGMA journal_mode=WAL")
        c.executescript(
            "CREATE TABLE IF NOT EXISTS uni (sym TEXT PRIMARY KEY, mk TEXT,"
            " name TEXT, sector TEXT, industry TEXT, cap REAL, close REAL,"
            " fund_cur TEXT, rev_ttm REAL, ni_ttm REAL, live INTEGER);"
            "CREATE TABLE IF NOT EXISTS px (sym TEXT PRIMARY KEY, at REAL,"
            " status TEXT, yahoo TEXT, best REAL, cur REAL, ep TEXT,"
            " bars BLOB);"
            "CREATE TABLE IF NOT EXISTS fin (sym TEXT, year INTEGER,"
            " rev REAL, ni REAL, PRIMARY KEY (sym, year));"
            "CREATE TABLE IF NOT EXISTS story (sym TEXT PRIMARY KEY,"
            " key TEXT, cat TEXT, text TEXT, model TEXT, tries INTEGER,"
            " themes TEXT);"
            # EDINET has no search by company: every day's filing list is
            # read once and its annual reports are remembered here.
            "CREATE TABLE IF NOT EXISTS eday (day TEXT PRIMARY KEY);"
            "CREATE TABLE IF NOT EXISTS edoc (doc TEXT PRIMARY KEY,"
            " sym TEXT, fy_end TEXT, read INTEGER DEFAULT 0);"
            # when a company's figures were last read (FinMind, Eastmoney)
            "CREATE TABLE IF NOT EXISTS finat (sym TEXT PRIMARY KEY, at REAL);"
            # KR: capital filings (감자·합병·증자) of the tenbaggers
            "CREATE TABLE IF NOT EXISTS act (sym TEXT, day TEXT, what TEXT,"
            " PRIMARY KEY (sym, day, what));"
            # tenbagger_shares.py: formal listing day, counts, split list
            "CREATE TABLE IF NOT EXISTS listed (sym TEXT PRIMARY KEY,"
            " day TEXT, src TEXT);"
            "CREATE TABLE IF NOT EXISTS shares (sym TEXT PRIMARY KEY,"
            " obs TEXT, free TEXT);"
            "CREATE TABLE IF NOT EXISTS split (sym TEXT PRIMARY KEY, js TEXT);"
            "CREATE TABLE IF NOT EXISTS state (k TEXT PRIMARY KEY, v TEXT);")
        yield c
        c.commit()
    finally:
        c.close()


def get_state() -> dict:
    if not DB.exists():
        return {}
    with conn() as c:
        return {r["k"]: r["v"] for r in c.execute("SELECT k, v FROM state")}


def set_state(**kv) -> None:
    with conn() as c:
        c.executemany("INSERT OR REPLACE INTO state VALUES (?,?)",
                      [(k, str(v)) for k, v in kv.items()])


# ── the list ────────────────────────────────────────────────────────────────
_CORE = ["name", "description", "sector", "industry", "close",
         "market_cap_basic"]
_OPT = ["sector.tr", "industry.tr", "fundamental_currency_code",
        "total_revenue_ttm", "net_income_ttm"]


def _query(mk: str, cols: list[str], start: int) -> dict:
    """Same body as Stock's bot/tv_scanner.py: primary listing, common stock
    or DR."""
    def both(*e):
        return {"operation": {"operator": "and",
                              "operands": [{"expression": x} for x in e]}}
    filt = [{"left": "is_primary", "operation": "equal", "right": True}]
    if mk == "US":
        filt.append({"left": "exchange", "operation": "in_range",
                     "right": ["NYSE", "NASDAQ", "AMEX"]})
    return {
        "markets": [MARKETS[mk]["tv"]],
        "symbols": {"query": {"types": []}, "tickers": []},
        "options": {"lang": "ko"}, "columns": cols, "filter": filt,
        "filter2": {"operator": "and", "operands": [{"operation": {
            "operator": "or", "operands": [
                both({"left": "type", "operation": "equal", "right": "stock"},
                     {"left": "typespecs", "operation": "has",
                      "right": ["common"]}),
                both({"left": "type", "operation": "equal", "right": "dr"}),
            ]}}]},
        "sort": {"sortBy": "market_cap_basic", "sortOrder": "desc"},
        "range": [start, start + 2000], "ignore_unknown_fields": False}


def fetch_list(mk: str, http) -> list[dict]:
    url = f"https://scanner.tradingview.com/{MARKETS[mk]['tv']}/scan"
    cols, rows, seen, start, total = _CORE + _OPT, [], set(), 0, None
    for _ in range(12):
        r = http.post(url, json=_query(mk, cols, start), timeout=30, headers={
            "User-Agent": _UA, "Origin": "https://www.tradingview.com",
            "Referer": "https://www.tradingview.com/"})
        if r.status_code == 400 and len(cols) > len(_CORE):
            bad = [c for c in _OPT if c in cols and c in r.text]
            cols = [c for c in cols if c not in (bad or _OPT)]
            log.warning("list %s: source refuses %s", mk, bad or "optional")
            continue
        r.raise_for_status()
        j = r.json()
        data = j.get("data") or []
        total = j.get("totalCount") or total
        for it in data:
            d = dict(zip(cols, it.get("d") or []))
            if it.get("s") and it["s"] not in seen and d.get("name"):
                seen.add(it["s"])
                d["_ex"] = it["s"].split(":")[0]
                rows.append(d)
        start += len(data)
        if not data or (total and start >= total):
            break
        time.sleep(1)
    if not rows or (total and len(rows) < 0.98 * total):
        raise Stop(f"{mk} list incomplete: {len(rows)}/{total}")
    return rows


def symbol(mk: str, ticker: str, exchange: str) -> str:
    """Our key. US and KR stay bare (KR's board is found by trying both);
    the others carry Yahoo's suffix, because 000660 is also a Shenzhen code."""
    t = ticker.strip().upper()
    if mk == "US":
        return t.replace(".", "-").replace("/", "-")
    if mk == "KR":
        return t
    if mk == "JP":
        return f"{t}.T"
    if mk == "HK":
        return f"{t.zfill(4)}.HK"
    if mk == "TW":
        return f"{t}.TW" if exchange == "TWSE" else f"{t}.TWO"
    return t + {"SSE": ".SS", "SZSE": ".SZ"}.get(exchange, ".BJ")


def update_list(http) -> tuple[int, list[str]]:
    """(stocks, markets whose list failed). A failed market keeps last
    week's list; all of them failing stops the round."""
    n, bad = 0, []
    for mk in MARKETS:
        rows = None
        for wait in (0, 60):
            time.sleep(wait)
            try:
                rows = fetch_list(mk, http)
                break
            except Exception as e:
                log.warning("list %s failed: %s", mk, type(e).__name__)
        if not rows:
            bad.append(mk)
            continue
        out = [(symbol(mk, str(d["name"]), d["_ex"]), mk,
                (d.get("description") or d["name"]).strip(),
                d.get("sector.tr") or d.get("sector") or "기타",
                d.get("industry.tr") or d.get("industry") or "기타",
                d.get("market_cap_basic"), d.get("close"),
                d.get("fundamental_currency_code") or "",
                d.get("total_revenue_ttm"), d.get("net_income_ttm"))
               for d in rows]
        with conn() as c:
            c.execute("UPDATE uni SET live=0 WHERE mk=?", (mk,))
            c.executemany("INSERT OR REPLACE INTO uni VALUES"
                          " (?,?,?,?,?,?,?,?,?,?,1)", out)
        n += len(out)
    if not n:
        raise Stop("no market list could be read")
    return n, bad


# ── prices ──────────────────────────────────────────────────────────────────
def parse_chart(j: dict) -> tuple[list, list]:
    """([[iso date, close, volume]…], [[iso date, ratio]…]) — ratio < 1 is a
    reverse split."""
    r = ((j.get("chart") or {}).get("result") or [None])[0] or {}
    off = (r.get("meta") or {}).get("gmtoffset") or 0
    q = ((r.get("indicators") or {}).get("quote") or [{}])[0]
    day = lambda t: datetime.fromtimestamp(t + off, timezone.utc).date().isoformat()  # noqa: E731
    vol = q.get("volume") or []
    bars = [[day(t), c, (vol[i] if i < len(vol) else 0) or 0]
            for i, (t, c) in enumerate(zip(r.get("timestamp") or [],
                                           q.get("close") or []))
            if c and c > 0]
    splits = []
    for s in ((r.get("events") or {}).get("splits") or {}).values():
        n, d = s.get("numerator") or 0, s.get("denominator") or 0
        if n > 0 and d > 0:
            splits.append([day(s["date"]), n / d])
    return bars, sorted(splits)


def _get_chart(http, yahoo: str):
    """Parsed chart, or None when Yahoo doesn't know the symbol."""
    from urllib.parse import quote
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(yahoo)}"
           "?range=10y&interval=1wk&events=split")
    for wait in (0, 60, 300):
        if wait:
            log.info("yahoo busy, waiting %ds", wait)
            time.sleep(wait)
        time.sleep(PAUSE)
        try:
            r = http.get(url, headers={"User-Agent": _UA}, timeout=30)
        except Exception as e:
            log.info("yahoo %s: %s", yahoo, type(e).__name__)
            continue
        if r.status_code == 200:
            return parse_chart(r.json())
        if r.status_code in (400, 404, 422):
            return None
    raise Stop("yahoo keeps refusing")


def _despike(bars: list) -> list:
    """Drop a single bar more than 3x off both neighbours (a bad tick)."""
    out = []
    for i, b in enumerate(bars):
        if 0 < i < len(bars) - 1:
            a, z = bars[i - 1][1], bars[i + 1][1]
            if b[1] > 3 * max(a, z) or b[1] < min(a, z) / 3:
                continue
        out.append(b)
    return out


def fix_splits(bars: list, splits: list) -> tuple[list, int]:
    """Apply the listed splits whose step is still in the prices. (bars,
    how many). Unadjusted = that week's move is close to 1/ratio; the slack
    grows with the ratio, since a week also holds normal trading."""
    out, n = [list(b) for b in bars], 0
    for d, r in splits:
        size = abs(math.log(r))
        if size < math.log(1.4):       # too close to a normal week to tell
            continue
        w = bisect_right([b[0] for b in out], d) - 1
        # the week of the split, or the next one (time zones, late trading)
        near = [i for i in (w, w + 1) if 0 < i < len(out)]
        i = min(near, default=None, key=lambda i: abs(
            math.log(out[i][1] / out[i - 1][1] * r)))
        if i is None or abs(math.log(out[i][1] / out[i - 1][1] * r)) > .35 * size:
            continue
        for b in out[:i]:
            b[1] /= r
            b[2] *= r
        n += 1
    return out, n


def _odd_steps(bars: list) -> list[tuple[int, float]]:
    """[(index, factor)…]: weekly moves that look like a split or merger
    nobody lists: close to 1/n or n while turnover did not grow. A crash or a
    real doubling comes with a burst of trading; a split does not."""
    out = []
    for i in range(1, len(bars)):
        m = bars[i][1] / bars[i - 1][1]
        if .56 < m < 1.8:
            continue
        big = max(m, 1 / m)
        n = min((2, 3, 4, 5, 6, 7, 8, 10, 15, 20, 25, 30, 40, 50, 100),
                key=lambda n: abs(math.log(big / n)))
        if abs(math.log(big / n)) > .11:
            continue
        before = [b[1] * b[2] for b in bars[max(0, i - 8):i] if b[2]]
        if before and bars[i][1] * bars[i][2] > 2 * statistics.median(before):
            continue
        out.append((i, float(n) if m > 1 else 1 / n))
    return out


def _episode(bars: list) -> tuple[float, float, dict | None]:
    """(best multiple, multiple now, highest 10x episode). Also given stored
    bars, which have no volume."""
    lo, best, eps, ep = 0, 1.0, [], None
    for i, c in enumerate(b[1] for b in bars):
        if c <= bars[lo][1]:
            lo, ep = i, None
            continue
        m = c / bars[lo][1]
        best = max(best, m)
        if m >= X and ep is None:
            ep = {"lo": lo, "ach": i, "pk": i}
            eps.append(ep)
        if ep and c > bars[ep["pk"]][1]:
            ep["pk"] = i
    cur = bars[-1][1] / bars[lo][1]
    if not eps:
        return best, cur, None
    e = max(eps, key=lambda e: bars[e["pk"]][1] / bars[e["lo"]][1])
    return best, cur, {**e, "n": len(eps)}


def _spac(bars: list, splits: list, mk: str) -> bool:
    """Began as a blank-cheque company: half a year flat at the issue price
    ($10, 2,000원) in the prices of that time. An estimate."""
    band = {"US": (9.4, 10.9), "KR": (1900, 2300)}.get(mk)
    if not band or len(bars) < 26:
        return False
    raw = []
    for d, c, _v in bars[:26]:
        for day, r in splits:
            if day > d:
                c *= r
        raw.append(c)
    return (band[0] <= statistics.median(raw) <= band[1]
            and max(raw) <= 1.1 * min(raw))


def analyze(bars: list, splits: list, mk: str, sure: str = "9") -> tuple[
        str, float, float, dict | None, list]:
    """(status, best multiple, multiple now, episode or None, the bars the
    episode's indexes refer to). status: ok · short (<26 weeks) · jump ·
    split / merge (10x only without / only with an unlisted split step).
    ep["fl"] = cautions: rs reverse split in the window · fix split applied
    here · odd suspicious step left as it is · spac. From the day `sure` on
    the steps were confirmed by adjusted prices from a second source."""
    spac = _spac(bars, splits, mk)
    bars, fixed = fix_splits(_despike(bars), splits)
    if len(bars) < 26:
        return "short", 0.0, 0.0, None, bars
    best, cur, e = _episode(bars)
    odd = [x for x in _odd_steps(bars) if bars[x[0]][0] < sure]
    if odd:
        alt = [list(b) for b in bars]
        for i, f in odd:
            for b in alt[:i]:
                b[1] *= f
        best2, cur2, e2 = _episode(alt)
        if e2 and not e:
            return "split", best2, cur2, None, bars
        if e and not e2:
            return "merge", best, cur, None, bars
    if not e:
        return "ok", best, cur, None, bars
    up = [bars[i][1] / bars[i - 1][1] for i in range(e["lo"] + 1, e["pk"] + 1)]
    if max(up[:e["ach"] - e["lo"]]) > MARKETS[mk]["week"]:
        return "jump", best, cur, None, bars
    near = [b[1] * b[2] for b in bars[max(0, e["lo"] - 4):e["lo"] + 5]]
    # the unconfirmed steps, for careful(): the stored bars have no volume
    steps = [[bars[i][0], f] for i, f in odd] + [
        [bars[i][0], m] for i, m in enumerate(up, e["lo"] + 1)
        if m > MARKETS[mk]["week"] and i not in {i for i, _f in odd}]
    fl = [k for k, on in (
        ("rs", any(r < 1 and d >= bars[0][0] for d, r in splits)),
        ("fix", fixed),
        ("odd", any(i > e["lo"] for i, _f in odd)
         or max(up) > MARKETS[mk]["week"]),
        ("spac", spac)) if on]
    return "ok", best, cur, {
        **e, "fl": fl, "st": steps,
        "thin": statistics.median(near) < MARKETS[mk]["thin"]}, bars


def pack(bars: list) -> bytes:
    return zlib.compress(json.dumps([[d, round(c, 4)] for d, c, *_ in bars],
                                    separators=(",", ":")).encode())


def unpack(b: bytes) -> list:
    return json.loads(zlib.decompress(b))


def _same_stock(bars: list, close) -> bool:
    """Yahoo's last price vs the list's price: a wrong symbol mapping (or a
    stale series) shows up here."""
    if not bars:
        return False
    if date.fromisoformat(bars[-1][0]) < date.today() - timedelta(days=45):
        return False
    return not close or 1 / 1.6 < bars[-1][1] / close < 1.6


def fetch_one(http, sym: str, mk: str, close, known: str | None):
    """(status, yahoo symbol, bars, splits)."""
    names = [f"{sym}.KS", f"{sym}.KQ"] if mk == "KR" else [sym]
    if known in names:
        names.sort(key=lambda n: n != known)
    status = "none"
    for n in names:
        got = _get_chart(http, n)
        if got is None or not got[0]:
            continue
        if _same_stock(got[0], close):
            return "ok", n, got[0], got[1]
        status = "mismatch"
    return status, "", [], []


# ── second look ─────────────────────────────────────────────────────────────
_miss = {"KR": 0, "US": 0, "JP": 0, "CN": 0, "HK": 0}
_STEP = math.log(1.2)


def _weekly(days: list) -> list:
    """[(date, close, volume)…] → last close and summed volume per week,
    dated by its Monday like Yahoo's."""
    out: dict[str, list] = {}
    for d, c, v in sorted(days):
        k = (d - timedelta(days=d.weekday())).isoformat()
        out[k] = [k, c, v + (out[k][2] if k in out else 0)]
    return [out[k] for k in sorted(out)]


def parse_naver(xml: str) -> list:
    """KR: <item data="yyyymmdd|open|high|low|close|volume"/>."""
    got = []
    for x in re.findall(r'<item data="([^"]+)"', xml):
        v = x.split("|")
        try:
            d, c = datetime.strptime(v[0], "%Y%m%d").date(), float(v[4])
            if c > 0:
                got.append((d, c, float(v[5] or 0)))
        except (ValueError, IndexError):
            continue
    return _weekly(got)


def parse_naver_world(j) -> list:
    """The foreign chart: rows of localDate, closePrice, volume (the list may
    sit under a key; same reading as Stock's chart_data.py)."""
    rows = j if isinstance(j, list) else next(
        (v for v in (j or {}).values() if isinstance(v, list)), [])
    got = []
    for x in rows:
        try:
            d = datetime.strptime(
                str(x["localDate"]).replace("-", "")[:8], "%Y%m%d").date()
            c = float(str(x["closePrice"]).replace(",", ""))
            v = float(str(x.get("accumulatedTradingVolume") or 0).replace(",", ""))
        except (KeyError, TypeError, ValueError):
            continue
        if c > 0:
            got.append((d, c, v))
    return _weekly(got)


def naver_bars(http, sym: str, mk: str, start: str, close) -> list:
    """Weekly closes since `start`, [] when there is no usable series. 15
    stocks in a row without one = blocked: that market isn't asked again
    in this run."""
    if _miss.get(mk, 99) >= 15:
        return []
    kr, got = mk == "KR", []
    # Reuters codes; a US stock's ending depends on its exchange.
    for code in ([f"{sym}.O", sym, f"{sym}.N", f"{sym}.K", f"{sym}.A"]
                 if mk == "US" else [sym]):
        time.sleep(PAUSE / 2)
        try:
            r = http.get(
                "https://fchart.stock.naver.com/sise.nhn" if kr else
                f"https://api.stock.naver.com/chart/foreign/item/{code}/day",
                timeout=30, headers={"User-Agent": _UA,
                                     "Referer": "https://m.stock.naver.com/"},
                params={"symbol": code, "timeframe": "week", "count": "540",
                        "requestType": "0"} if kr else {
                    "startDateTime": start.replace("-", "") + "0000",
                    "endDateTime": f"{date.today():%Y%m%d}0000"})
            if r.status_code == 200:
                got = (parse_naver(r.text) if kr
                       else parse_naver_world(r.json()))
        except Exception as e:
            log.info("naver %s: %s", code, type(e).__name__)
        got = [b for b in got if b[0] >= start]
        if _same_stock(got, close):
            _miss[mk] = 0
            return got
    _miss[mk] += 1
    if _miss[mk] == 15:
        log.warning("naver has nothing for %s: no second look in this run", mk)
    return []


def reconcile(bars: list, other: list, trust: bool) -> tuple[list, int]:
    """Take out the steps the other source does not have. A step = the ratio
    of the two series moves to a new level and stays there (4-week medians, so
    a week counted differently is none). Where they part, the source with the
    bigger move that week missed the adjustment; `trust` = the other is known
    to be adjusted and always right. (bars, steps taken out)."""
    out, theirs = [list(b) for b in bars], {b[0]: b[1] for b in other}
    at = [i for i, b in enumerate(out) if b[0] in theirs]
    lr = [math.log(out[i][1] / theirs[out[i][0]]) for i in at]
    n = 0
    for k in range(1, len(at)):
        step = (statistics.median(lr[k:k + 4])
                - statistics.median(lr[max(0, k - 4):k]))
        if abs(step) < _STEP or abs(lr[k] - lr[k - 1]) < .7 * abs(step):
            continue
        d0, d1 = out[at[k - 1]][0], out[at[k]][0]
        ours = abs(math.log(bars[at[k]][1] / bars[at[k - 1]][1]))
        if not trust and ours <= abs(math.log(theirs[d1] / theirs[d0])):
            continue
        for b in out[:at[k]]:
            b[1] *= math.exp(step)
            b[2] /= math.exp(step)
        n += 1
    return out, n


def second_look(first: tuple, splits: list, other: list, mk: str) -> tuple:
    """analyze()'s result again, with the other source's word on each step."""
    status, best, _cur, ep, bars = first
    if not other:
        return first
    fixed, n = reconcile(bars, other, mk == "KR")
    # Only KR's second source is known to be adjusted, so only there does
    # its agreement clear a suspicious step.
    got = analyze(fixed, splits, mk, other[0][0] if mk == "KR" else "9")
    if n and best >= X and got[0] == "ok" and not got[3] and status != "split":
        return ("src", best, _cur, None, bars)     # 10x only before the repair
    if got[3]:
        had = (ep or {}).get("fl", [])
        got[3]["fl"] = [k for k in ("rs", "fix", "odd", "spac") if k in
                        got[3]["fl"] or (k in ("fix", "spac") and k in had)
                        ] + ["nv"] * bool(n)
    return got


def _finmind(http, dataset: str, sym: str = "") -> list:
    try:
        r = http.get("https://api.finmindtrade.com/api/v4/data", timeout=60,
                     params={"dataset": dataset, "start_date":
                             f"{date.today().year - 11}-01-01"}
                     | ({"data_id": sym.split(".")[0]} if sym else {}))
        return (r.json().get("data") or []) if r.status_code == 200 else []
    except Exception as e:
        log.info("finmind %s: %s", dataset, type(e).__name__)
        return []


_tw_lists: dict[str, list] | None = None


def tw_events(rows: list, before: str, after: str) -> dict[str, list]:
    """{stock number: [[date, ratio]…]} from an exchange list: the last price
    before the halt and the reference price after it."""
    out: dict[str, list] = {}
    for x in rows:
        a, z = _num(x.get(before)), _num(x.get(after))
        if a and z and a > 0 and z > 0 and x.get("date"):
            out.setdefault(str(x.get("stock_id")), []).append(
                [str(x["date"])[:10], a / z])
    return out


def tw_splits(http, sym: str, known: list, odd: bool) -> list:
    """Yahoo's splits + the official lists: splits and par value changes for
    the whole market in two calls, capital reductions (one call per stock)
    only for a suspicious one."""
    global _tw_lists
    if _tw_lists is None:
        _tw_lists = {}
        for ds, a, z in (("TaiwanStockSplitPrice", "before_price", "after_price"),
                         ("TaiwanStockParValueChange", "before_close",
                          "after_ref_close")):
            for k, v in tw_events(_finmind(http, ds), a, z).items():
                _tw_lists.setdefault(k, []).extend(v)
        log.info("TW split lists: %d stocks", len(_tw_lists))
    code = sym.split(".")[0]
    more = list(_tw_lists.get(code, ()))
    if odd:
        _finmind_wait()
        more += tw_events(
            _finmind(http, "TaiwanStockCapitalReductionReferencePrice", sym),
            "ClosingPriceonTheLastTradingDay",
            "PostReductionReferencePrice").get(code, [])
    out = [list(x) for x in known]
    for d, r in sorted(more):
        # the same event under two dates or in two lists counts once
        if not any(abs((date.fromisoformat(d) - date.fromisoformat(e)).days) < 45
                   and (r > 1) == (q > 1) for e, q in out):
            out.append([d, r])
    return sorted(out)


def look(web, sym: str, mk: str, close, bars: list, splits: list) -> tuple:
    """analyze(), and the second look where it can change the answer."""
    got = analyze(bars, splits, mk)
    if got[0] == "short":
        return got
    odd = got[0] != "ok" or "odd" in (got[3] or {}).get("fl", ())
    if mk == "TW":
        more = tw_splits(web, sym, splits, odd)
        return analyze(bars, more, mk) if more != splits else got
    if odd or got[3] or got[1] >= 5 or (mk == "KR" and (
            splits or any(z[1] < .62 * a[1] for a, z in zip(bars, bars[1:])))):
        return second_look(got, splits, naver_bars(
            web, sym, mk, bars[0][0], close), mk)
    return got


_last_pub = 0.0


def publish_if_due(first: float = PUBLISH_SEC) -> None:
    """Every 5 minutes, or less often when building takes long (≤ ~5% of
    this process's time)."""
    global _last_pub
    if time.time() - _last_pub < first:
        return
    t0 = time.time()
    publish()
    _last_pub = time.time() + 20 * (time.time() - t0)


def update_index(http) -> None:
    for ix in (m["index"] for m in MARKETS.values()):
        got = _get_chart(http, ix)
        if got and got[0]:
            with conn() as c:
                c.execute("INSERT OR REPLACE INTO px VALUES (?,?,?,?,0,0,'',?)",
                          (ix, time.time(), "index", ix, pack(got[0])))


def update_prices(http, web, since: float, markets) -> None:
    """Every stock of `markets` not read since `since`."""
    from . import tenbagger_shares as shares
    with conn() as c:
        todo = c.execute(
            "SELECT u.sym, u.mk, u.close, p.yahoo FROM uni u"
            " LEFT JOIN px p ON p.sym=u.sym"
            " WHERE u.live=1 AND (p.at IS NULL OR p.at < ?)"
            f" AND u.mk IN ({','.join('?' * len(markets))})"
            # The biggest of every market in turn (caps are in local
            # currency, so no direct compare).
            " ORDER BY ROW_NUMBER() OVER"
            " (PARTITION BY u.mk ORDER BY u.cap IS NULL, u.cap DESC), u.mk",
            (since, *markets)).fetchall()
    log.info("prices: %d to fetch", len(todo))
    for i, r in enumerate(todo, 1):
        status, yahoo, bars, splits = fetch_one(
            http, r["sym"], r["mk"], r["close"], r["yahoo"])
        best = cur = 0.0
        ep, blob = None, None
        if status == "ok":
            status, best, cur, ep, bars = look(
                web, r["sym"], r["mk"], r["close"], bars, splits)
            if ep:
                blob = pack(bars)
        with conn() as c:
            c.execute("INSERT OR REPLACE INTO px VALUES (?,?,?,?,?,?,?,?)",
                      (r["sym"], time.time(), status, yahoo, best, cur,
                       json.dumps(ep) if ep else "", blob))
        if ep:
            shares.put_splits(r["sym"], splits)
        publish_if_due()
        if i % 1000 == 0:
            log.info("prices: %d/%d", i, len(todo))


# ── yearly revenue / profit ─────────────────────────────────────────────────
_REV_TAGS = ("Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax",
             "RevenueFromContractWithCustomerIncludingAssessedTax",
             "SalesRevenueNet", "RevenuesNetOfInterestExpense")
_NI_TAGS = ("NetIncomeLoss", "ProfitLoss")


def _put_fin(rows: dict, fill: bool = False) -> None:
    """{(sym, year): [rev, ni]} — a None never erases a stored value.
    `fill` = only where nothing is stored yet."""
    a, b = ("", "excluded.") if fill else ("excluded.", "")
    with conn() as c:
        c.executemany(
            "INSERT INTO fin VALUES (?,?,?,?) ON CONFLICT(sym, year) DO UPDATE"
            f" SET rev=COALESCE({a}rev, {b}rev), ni=COALESCE({a}ni, {b}ni)",
            [(s, y, v[0], v[1]) for (s, y), v in rows.items()])


def update_us_fin(http) -> None:
    head = {"User-Agent": _SEC_UA, "Accept-Encoding": "gzip, deflate"}
    r = http.get("https://www.sec.gov/files/company_tickers.json",
                 headers=head, timeout=60)
    r.raise_for_status()
    with conn() as c:
        ours = {x["sym"] for x in c.execute(
            "SELECT sym FROM uni WHERE mk='US' AND live=1")}
    by_cik: dict[int, list[str]] = {}
    for v in r.json().values():
        t = str(v["ticker"]).upper()
        if t in ours:
            by_cik.setdefault(int(v["cik_str"]), []).append(t)
    st, this = get_state(), date.today().year
    for y in range(this - 11, this):
        # Old years don't change; the last two are re-read every week.
        # A company listed since then is in the frame only if we keep rows
        # for it, so a grown list re-reads everything.
        mark = f"sec_{y}"
        if y < this - 2 and int(st.get(mark) or 0) >= len(by_cik):
            continue
        rows: dict = {}
        ok = 0
        for slot, tags in ((0, _REV_TAGS), (1, _NI_TAGS)):
            for tag in tags:
                time.sleep(0.4)
                f = http.get("https://data.sec.gov/api/xbrl/frames/us-gaap/"
                             f"{tag}/USD/CY{y}.json", headers=head, timeout=90)
                if f.status_code == 404:
                    continue
                f.raise_for_status()
                ok += 1
                for x in f.json().get("data") or []:
                    for s in by_cik.get(int(x["cik"]), ()):
                        v = rows.setdefault((s, y), [None, None])
                        if v[slot] is None or (slot == 0 and x["val"] > v[0]):
                            v[slot] = float(x["val"])
        _put_fin(rows)
        if ok:
            set_state(**{mark: len(by_cik)})


def _won(s) -> float | None:
    try:
        return float(str(s).replace(",", "").strip())
    except ValueError:
        return None


def parse_dart(rows: list[dict], year: int) -> dict:
    """{(stock code, year): [rev, ni]}; consolidated statements win over
    separate ones, a report's own year over a later report's comparison."""
    got: dict = {}
    for r in rows:
        nm = str(r.get("account_nm") or "").replace(" ", "")
        slot = (0 if nm in ("매출액", "수익(매출액)", "영업수익")
                else 1 if nm.startswith("당기순이익") else None)
        code = (r.get("stock_code") or "").strip()
        if slot is None or not code:
            continue
        cfs = r.get("fs_div") == "CFS"
        for back, k in enumerate(("thstrm_amount", "frmtrm_amount",
                                  "bfefrmtrm_amount")):
            v = _won(r.get(k))
            if v is None:
                continue
            cell = got.setdefault((code, year - back), [None, None])
            if cell[slot] is None or (cfs and not cell[slot][1]):
                cell[slot] = (v, cfs)
    return {k: [x and x[0] for x in v] for k, v in got.items()}


_DART = "https://opendart.fss.or.kr/api"


def _dart_codes(http, key: str, ours: set) -> dict[str, str]:
    """{DART's company number: stock code}."""
    import xml.etree.ElementTree as ET
    r = http.get(f"{_DART}/corpCode.xml", params={"crtfc_key": key}, timeout=60)
    r.raise_for_status()
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        root = ET.fromstring(z.read("CORPCODE.xml"))
    return {x.findtext("corp_code").strip(): x.findtext("stock_code").strip()
            for x in root.findall("list")
            if (x.findtext("stock_code") or "").strip() in ours}


_ACTS = ("감자", "회사합병", "유무상증자", "무상증자", "유상증자")


def update_kr_acts(http) -> None:
    """Capital filings of the KR tenbaggers (주요사항보고서), so a reader sees
    a merger or capital cut that fell inside the rise."""
    key = os.getenv("DART_API_KEY", "").strip()
    with conn() as c:
        ours = {r["sym"] for r in c.execute(
            "SELECT p.sym FROM px p JOIN uni u ON u.sym=p.sym"
            " LEFT JOIN finat f ON f.sym=p.sym || '#act'"
            " WHERE u.mk='KR' AND u.live=1 AND p.ep != ''"
            " AND COALESCE(f.at, 0) < ?", (time.time() - 25 * 86400,))}
    if not key or not ours:
        return
    since = (date.today() - timedelta(days=3700)).strftime("%Y%m%d")
    for corp, sym in _dart_codes(http, key, ours).items():
        rows, page = [], 1
        while page <= 5:
            time.sleep(0.5)
            r = http.get(f"{_DART}/list.json", timeout=60, params={
                "crtfc_key": key, "corp_code": corp, "bgn_de": since,
                "end_de": date.today().strftime("%Y%m%d"), "pblntf_ty": "B",
                "page_no": str(page), "page_count": "100"})
            r.raise_for_status()
            j = r.json()
            if j.get("status") == "013":        # nothing filed
                break
            if j.get("status") != "000":
                raise Stop(f"DART {j.get('status')}")
            rows += j.get("list") or []
            if page >= int(j.get("total_page") or 1):
                break
            page += 1
        got = set()
        for x in rows:
            t, d = str(x.get("report_nm") or ""), str(x.get("rcept_dt") or "")
            what = next((w for w in _ACTS if f"{w}결정" in t), None)
            # [기재정정] repeats the filing it corrects
            if what and len(d) == 8 and not t.startswith("["):
                got.add((sym, f"{d[:4]}-{d[4:6]}-{d[6:]}", what))
        with conn() as c:
            c.execute("DELETE FROM act WHERE sym=?", (sym,))
            c.executemany("INSERT OR IGNORE INTO act VALUES (?,?,?)", got)
        _read_now(f"{sym}#act")


def update_kr_fin(http) -> None:
    key = os.getenv("DART_API_KEY", "").strip()
    if not key:
        log.warning("DART_API_KEY missing: no KR financials")
        return
    with conn() as c:
        ours = {r["sym"] for r in c.execute(
            "SELECT p.sym FROM px p JOIN uni u ON u.sym=p.sym"
            " WHERE u.mk='KR' AND p.ep != ''")}
    if not ours:
        return
    codes = list(_dart_codes(http, key, ours))
    this = date.today().year
    merged: dict = {}
    for y in range(this - 1, max(2015, this - 11) - 1, -1):
        rows = []
        for i in range(0, len(codes), 100):
            time.sleep(0.5)
            r = http.get(f"{_DART}/fnlttMultiAcnt.json", timeout=60, params={
                "crtfc_key": key, "corp_code": ",".join(codes[i:i + 100]),
                "bsns_year": str(y), "reprt_code": "11011"})
            r.raise_for_status()
            j = r.json()
            if j.get("status") == "013":        # nothing filed
                continue
            if j.get("status") != "000":
                raise Stop(f"DART {j.get('status')}")
            rows += j.get("list") or []
        # newest report first, so an older report's own year overwrites the
        # comparison column of the newer one.
        for k, v in parse_dart(rows, y).items():
            cell = merged.setdefault(k, [None, None])
            for s in (0, 1):
                if v[s] is not None and (k[1] == y or cell[s] is None):
                    cell[s] = v[s]
    _put_fin(merged)


def _fy(end: str) -> int:
    """The year most of a fiscal year falls in (ending March 2024 = 2023)."""
    return (date.fromisoformat(end[:10]) - timedelta(days=183)).year


def _targets(mk: str, stale_days: int = 80) -> list[tuple[str, str]]:
    """(sym, currency it reports in) of a market's tenbaggers whose figures
    were not read in the last `stale_days`."""
    with conn() as c:
        return [(r["sym"], r["fund_cur"] or MARKETS[mk]["cur"])
                for r in c.execute(
                    "SELECT u.sym, u.fund_cur FROM px p JOIN uni u"
                    " ON u.sym=p.sym LEFT JOIN finat f ON f.sym=p.sym"
                    " WHERE u.mk=? AND u.live=1 AND p.ep != ''"
                    " AND COALESCE(f.at, 0) < ?",
                    (mk, time.time() - stale_days * 86400))]


def _read_now(sym: str) -> None:
    with conn() as c:
        c.execute("INSERT OR REPLACE INTO finat VALUES (?,?)",
                  (sym, time.time()))


# Taiwan: FinMind. Free without a key at ~300 calls an hour per IP, and the
# Stock bots use the same IP, so this takes about half of it.
_FINMIND_PAUSE = 24.0
_FINMIND_TURN = threading.Lock()


def _finmind_wait() -> None:
    """One call every 24s over ALL jobs that ask FinMind side by side."""
    with _FINMIND_TURN:
        time.sleep(_FINMIND_PAUSE)


def parse_finmind(rows: list[dict]) -> dict[int, list]:
    """Single quarters → years. A year needs all four quarters. Profit = the
    parent's share when given (all four), else the whole after-tax profit."""
    q: dict[int, dict] = {}
    for r in rows:
        slot = {"Revenue": 0, "EquityAttributableToOwnersOfParent": 1,
                "IncomeAfterTaxes": 2}.get(r.get("type"))
        if slot is None or not isinstance(r.get("value"), (int, float)):
            continue
        d = str(r["date"])
        q.setdefault(int(d[:4]), {}).setdefault(slot, {})[d[5:7]] = r["value"]
    out = {}
    for y, s in q.items():
        v = [float(sum(s[k].values())) if len(s.get(k) or {}) == 4 else None
             for k in (0, 1, 2)]
        if v != [None, None, None]:
            out[y] = [v[0], v[2] if v[1] is None else v[1]]
    return out


def update_tw_fin(http) -> None:
    for sym, _cur in _targets("TW"):
        _finmind_wait()
        r = http.get("https://api.finmindtrade.com/api/v4/data", timeout=60,
                     params={"dataset": "TaiwanStockFinancialStatements",
                             "data_id": sym.split(".")[0],
                             "start_date": f"{date.today().year - 11}-01-01"})
        if r.status_code == 402:
            raise Stop("시간당 한도")     # the rest: next round, or Yahoo
        r.raise_for_status()
        _put_fin({(sym, y): v for y, v
                  in parse_finmind(r.json().get("data") or []).items()})
        _read_now(sym)


# China and Hong Kong: Eastmoney, as AkShare asks it (stock_yjbb_em,
# stock_financial_hk_analysis_indicator_em).
def _num(v) -> float | None:
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None


def _eastmoney(http, host: str, params: dict) -> dict:
    time.sleep(0.8)
    r = http.get(host, params=params, timeout=60,
                 headers={"User-Agent": _UA,
                          "Referer": "https://data.eastmoney.com/"})
    r.raise_for_status()
    return r.json().get("result") or {}


def update_cn_fin(http) -> None:
    """Every A-share's year in one report, ~10 pages a year."""
    with conn() as c:
        ours = {r["sym"].split(".")[0]: r["sym"] for r in c.execute(
            "SELECT sym FROM uni WHERE mk='CN' AND live=1")}
    if not ours:
        return
    st, this = get_state(), date.today().year
    for y in range(this - 11, this):
        age = time.time() - float(st.get(f"em_{y}") or 0)
        if age < (6 if y >= this - 2 else 90) * 86400:
            continue
        rows, page, pages = {}, 1, 1
        while page <= min(pages, 60):
            res = _eastmoney(
                http, "https://datacenter-web.eastmoney.com/api/data/v1/get",
                {"sortColumns": "UPDATE_DATE,SECURITY_CODE",
                 "sortTypes": "-1,-1", "pageSize": "500",
                 "pageNumber": str(page), "reportName": "RPT_LICO_FN_CPD",
                 "columns": "ALL", "filter": f"(REPORTDATE='{y}-12-31')"})
            pages = int(res.get("pages") or 0)
            for x in res.get("data") or []:
                sym = ours.get(str(x.get("SECURITY_CODE")))
                if sym:       # newest update first: the first row stays
                    rows.setdefault((sym, y),
                                    [_num(x.get("TOTAL_OPERATE_INCOME")),
                                     _num(x.get("PARENT_NETPROFIT"))])
            page += 1
        _put_fin(rows)
        if rows:
            set_state(**{f"em_{y}": time.time()})


def update_hk_fin(http) -> None:
    miss = 0
    for sym, _cur in _targets("HK"):
        code = sym.split(".")[0].zfill(5)
        res = _eastmoney(
            http, "https://datacenter.eastmoney.com/securities/api/data/v1/get",
            {"reportName": "RPT_HKF10_FN_MAININDICATOR",
             "columns": "HKF10_FN_MAININDICATOR", "quoteColumns": "",
             "pageNumber": "1", "pageSize": "12", "sortTypes": "-1",
             "sortColumns": "STD_REPORT_DATE", "source": "F10",
             "client": "PC",
             "filter": f'(SECUCODE="{code}.HK")(DATE_TYPE_CODE="001")'})
        rows = {}
        for x in res.get("data") or []:
            end = str(x.get("REPORT_DATE") or x.get("STD_REPORT_DATE") or "")
            if len(end) >= 10:
                rows.setdefault((sym, _fy(end)),
                                [_num(x.get("OPERATE_INCOME")),
                                 _num(x.get("HOLDER_PROFIT"))])
        miss = 0 if rows else miss + 1
        if miss >= 15:
            raise Stop("연속 15곳 자료 없음")
        if rows:
            _put_fin(rows)
            _read_now(sym)


# Japan: EDINET. An annual report (type 120) carries five years, so this
# year's report plus the one five years older cover ten.
_EDINET = "https://api.edinet-fsa.go.jp/api/v2"
# Element names from Stock's bot/edinet_xbrl.py (first = preferred). Don't
# guess more: ordinary income was once taken for revenue there.
_JP_TAGS = (
    ("RevenueIFRS", "RevenuesIFRS", "NetSales"),
    ("ProfitLossAttributableToOwnersOfParentIFRS",
     "ProfitLossAttributableToOwnersOfParent", "NetIncomeLoss"))


def parse_edinet_csv(raw: bytes, fy_end: str) -> dict[int, list]:
    """The 5-year summary of one report (UTF-16, tab separated, quoted).
    Consolidated and stand-alone figures are never mixed."""
    text = raw.decode("utf-16")
    want = {f"jpcrp_cor:{t}SummaryOfBusinessResults": (slot, i)
            for slot, tags in enumerate(_JP_TAGS) for i, t in enumerate(tags)}
    rows = [r for r in csv.DictReader(io.StringIO(text), delimiter="\t")
            if r.get("要素ID") in want]
    solo = lambda r: (r.get("連結・個別") == "個別"  # noqa: E731
                      or "NonConsolidated" in (r.get("コンテキストID") or ""))
    use_solo = all(solo(r) for r in rows)
    best: dict = {}
    for r in rows:
        head = (r.get("コンテキストID") or "").split("_")[0]
        back = (0 if head == "CurrentYearDuration" else
                int(head[5]) if head[:5] == "Prior" and head[5:6].isdigit()
                and head[6:] == "YearDuration" else None)
        v = _won((r.get("値") or "").replace("△", "-").replace("▲", "-"))
        if back is None or v is None or solo(r) != use_solo:
            continue
        slot, rank = want[r["要素ID"]]
        k = (_fy(fy_end) - back, slot)
        if k not in best or rank < best[k][0]:
            best[k] = (rank, v)
    out: dict[int, list] = {}
    for (y, slot), (_r, v) in best.items():
        out.setdefault(y, [None, None])[slot] = v
    return out


def parse_edinet_shares(raw: bytes, fy_end: str) -> list:
    """[[day, shares issued]…] from the same five-year summary (always the
    filing company's own figure, as it was on that day)."""
    out = []
    for r in csv.DictReader(io.StringIO(raw.decode("utf-16")), delimiter="\t"):
        if ("発行済株式総数" not in (r.get("項目名") or "")
                or "SummaryOfBusinessResults" not in (r.get("要素ID") or "")):
            continue
        m = re.match(r"(CurrentYear|Prior(\d)Year)Instant",
                     r.get("コンテキストID") or "")
        n = _won(r.get("値") or "")
        if m and n:
            out.append([f"{int(fy_end[:4]) - int(m[2] or 0)}{fy_end[4:]}"
                        .replace("-02-29", "-02-28"), n])
    return out


def _add_shares(sym: str, obs: list) -> None:
    with conn() as c:
        old = c.execute("SELECT obs FROM shares WHERE sym=?", (sym,)).fetchone()
        got = dict(json.loads(old["obs"]) if old else []) | dict(obs)
        c.execute("INSERT OR REPLACE INTO shares VALUES (?,?,'[]')",
                  (sym, json.dumps(sorted(map(list, got.items())))))


def update_jp_fin(http) -> None:
    key = os.getenv("EDINET_API_KEY", "").strip()
    with conn() as c:
        ours = {r["sym"].split(".")[0]: r["sym"] for r in c.execute(
            "SELECT p.sym FROM px p JOIN uni u ON u.sym=p.sym"
            " WHERE u.mk='JP' AND u.live=1 AND p.ep != ''")}
        seen = {r["day"] for r in c.execute("SELECT day FROM eday")}
    if not ours:
        return
    if not key:
        raise Stop("EDINET_API_KEY 없음")
    today = date.today()
    days = [today - timedelta(days=b + n) for b in (0, 5 * 365 + 1)
            for n in range(1, 400)]
    miss = 0
    for d in days:
        if d.weekday() > 4 or d.isoformat() in seen:
            continue
        time.sleep(0.6)
        try:
            r = http.get(f"{_EDINET}/documents.json", timeout=60, params={
                "date": d.isoformat(), "type": "2", "Subscription-Key": key})
            r.raise_for_status()
            j = r.json()
            n = int(j["metadata"]["resultset"]["count"])
            docs = j.get("results") or []
            if len(docs) < n:
                raise ValueError("cut short")
            miss = 0
        except Exception as e:
            miss += 1
            if miss >= 5:
                raise Stop(f"filing list {type(e).__name__}") from None
            continue            # not marked as read: asked again next time
        with conn() as c:
            c.executemany(
                "INSERT OR IGNORE INTO edoc (doc, sym, fy_end)"
                " VALUES (?,?,?)",
                [(x["docID"], f"{str(x['secCode'])[:4]}.T", x["periodEnd"])
                 for x in docs if x.get("docTypeCode") == "120"
                 and x.get("secCode") and x.get("periodEnd")])
            c.execute("INSERT OR REPLACE INTO eday VALUES (?)",
                      (d.isoformat(),))
    if not get_state().get("jp_shares"):     # reports read before counts were
        with conn() as c:
            c.execute("UPDATE edoc SET read=0")
        set_state(jp_shares=1)
    with conn() as c:
        todo = [r for r in c.execute(
            "SELECT doc, sym, fy_end FROM edoc WHERE read=0 ORDER BY fy_end")
            if r["sym"].split(".")[0] in ours]
    miss = 0
    for r in todo:              # oldest first: a newer report's figure wins
        time.sleep(0.6)
        try:
            f = http.get(f"{_EDINET}/documents/{r['doc']}", timeout=90,
                         params={"type": "5", "Subscription-Key": key})
            f.raise_for_status()
            got: dict[int, list] = {}
            sh: list = []
            with zipfile.ZipFile(io.BytesIO(f.content)) as z:
                for n in z.namelist():
                    if n.lower().endswith(".csv") and "jpcrp" in n:
                        raw = z.read(n)
                        got |= parse_edinet_csv(raw, r["fy_end"])
                        sh += parse_edinet_shares(raw, r["fy_end"])
            miss = 0
        except Exception as e:
            miss += 1
            if miss >= 10:
                raise Stop(f"reports {type(e).__name__}") from None
            continue
        _put_fin({(r["sym"], y): v for y, v in got.items()})
        if sh:
            _add_shares(r["sym"], sh)
        with conn() as c:
            c.execute("UPDATE edoc SET read=1 WHERE doc=?", (r["doc"],))


def parse_yearly(j: dict, cur: str) -> dict[int, list]:
    """Yahoo's yearly series → {year: [rev, ni]}."""
    out: dict[int, list] = {}
    for r in (j.get("timeseries") or {}).get("result") or []:
        for slot, k in enumerate(("annualTotalRevenue", "annualNetIncome")):
            for x in r.get(k) or []:
                v = ((x or {}).get("reportedValue") or {}).get("raw")
                if v is None or x.get("currencyCode") != cur:
                    continue
                out.setdefault(_fy(x["asOfDate"]), [None, None])[slot] = float(v)
    return out


def update_yahoo_fin(http) -> None:
    """The gaps the official sources left (no key, quota, unknown company):
    JP/TW/CN/HK tenbaggers without last year's figures."""
    this = date.today().year
    with conn() as c:
        todo = c.execute(
            "SELECT p.sym, p.yahoo, u.mk, u.fund_cur FROM px p"
            " JOIN uni u ON u.sym=p.sym"
            " WHERE u.mk NOT IN ('US','KR') AND u.live=1 AND p.ep != ''"
            " AND NOT EXISTS (SELECT 1 FROM fin f WHERE f.sym=p.sym"
            " AND f.year >= ? AND f.rev IS NOT NULL)", (this - 1,)).fetchall()
    from urllib.parse import quote
    miss = 0
    for r in todo:
        time.sleep(PAUSE)
        try:
            f = http.get(
                "https://query2.finance.yahoo.com/ws/fundamentals-timeseries"
                f"/v1/finance/timeseries/{quote(r['yahoo'])}"
                "?type=annualTotalRevenue,annualNetIncome&period1=1420070400"
                f"&period2={int(time.time())}",
                headers={"User-Agent": _UA}, timeout=30)
            if f.status_code != 200:
                raise Stop(f"HTTP {f.status_code}")
            got = parse_yearly(f.json(),
                               r["fund_cur"] or MARKETS[r["mk"]]["cur"])
            miss = 0
        except Exception as e:
            miss += 1
            if miss >= 10:           # refused, not a few odd symbols
                raise Stop(f"yearly figures: {type(e).__name__}") from None
            continue
        _put_fin({(r["sym"], y): v for y, v in got.items()}, fill=True)


# ── what drove it, in numbers ───────────────────────────────────────────────
D_PROFIT, D_TURN, D_REV, D_RERATE, D_NONE = (
    "이익 성장", "흑자 전환", "매출 성장", "기대·재평가", "실적 자료 없음")


def driver(mk: str, fin: dict, lo: date, ach: date, mult: float,
           ttm: tuple | None) -> dict:
    """Compare the last full year before the low with the year it was
    achieved. Shares of the rise are in logs: ln(growth) / ln(multiple)."""
    b = next((y for y in (lo.year - 1, lo.year) if y in fin), None)
    e, end = None, None
    if ach.year in fin:
        e, end = f"{ach.year}", fin[ach.year]
    elif ttm and (date.today() - ach).days < 400:
        e, end = "최근 12개월", ttm
    elif ach.year - 1 in fin:
        e, end = f"{ach.year - 1}", fin[ach.year - 1]
    if b is None or end is None or e == str(b):
        return {"d": D_NONE}
    (r0, n0), (r1, n1) = fin[b], end
    lm = math.log(mult)
    rx = r1 / r0 if r0 and r1 and r0 >= MARKETS[mk]["rev"] and r1 > 0 else None
    nx = n1 / n0 if n0 and n1 and n0 > 0 and n1 > 0 else None
    out = {"by": str(b), "ey": e, "r0": r0, "r1": r1, "n0": n0, "n1": n1,
           "rx": rx and round(rx, 2), "nx": nx and round(nx, 2)}
    if rx is None and nx is None and not (n0 is not None and n1 is not None):
        return {**out, "d": D_NONE}
    if nx and math.log(nx) / lm >= 0.5:
        d = D_PROFIT
    elif n0 is not None and n1 is not None and n0 <= 0 < n1:
        d = D_TURN
    elif rx and math.log(rx) / lm >= 0.5:
        d = D_REV
    else:
        d = D_RERATE
    return {**out, "d": d}


def at_peak(fin: dict, pk: date, ttm: tuple | None) -> dict:
    """Revenue and profit of the year the price peaked (owner 2026-12-30).
    Same order as the 10x year: that year, the last 12 months while the year
    has no report yet, else the year before."""
    if pk.year in fin:
        y, v = f"{pk.year}", fin[pk.year]
    elif ttm and (date.today() - pk).days < 400:
        y, v = "최근 12개월", ttm
    elif pk.year - 1 in fin:
        y, v = f"{pk.year - 1}", fin[pk.year - 1]
    else:
        return {}
    return {"py": y, "r2": v[0], "n2": v[1]}


def as_of_now(fin: dict, ttm: tuple | None) -> dict:
    """Revenue and profit today (owner 2026-12-31): the last 12 months, else
    the newest yearly report while it is at most two years old."""
    y = max((y for y, v in fin.items() if v[0] is not None
             or v[1] is not None), default=0)
    if ttm:
        return {"cy": "최근 12개월", "r3": ttm[0], "n3": ttm[1]}
    if y >= date.today().year - 2:
        return {"cy": f"{y}", "r3": fin[y][0], "n3": fin[y][1]}
    return {}


# TradingView's own Korean names that read oddly (owner 2026-12-30: "의약품:
# 주요가 무슨 뜻이야?"). Major = makers of their own branded drugs.
_IND_KO = {"의약품: 주요": "제약(신약·오리지널)", "의약품: 기타": "제약(기타)",
           "의약품: 제네릭": "제약(복제약)", "의약품: 일반": "제약(복제약)"}


# ── the page's data ─────────────────────────────────────────────────────────
_REP_VER = 7       # bump when build() adds a field: the bot then republishes
_FWD = (("m1", 4), ("m3", 13), ("m6", 26), ("m12", 52), ("m24", 104))


def _at(days: list[str], px: list, d: str):
    i = bisect_right(days, d) - 1
    return px[i][1] if i >= 0 else None


def _sig(x: float) -> float:
    return float(f"{x:.3g}")


def episode_row(bars: list, ep: dict, index: list) -> dict:
    lo, ach, pk = ep["lo"], ep["ach"], ep["pk"]
    p0, pa, now = bars[lo][1], bars[ach][1], bars[-1][1]
    d = [date.fromisoformat(b[0]) for b in bars]
    out = {"lo": bars[lo][0], "ach": bars[ach][0], "pk": bars[pk][0],
           "mo": round((d[ach] - d[lo]).days / 30.44, 1),
           "x": round(bars[pk][1] / p0, 1), "now": round(now / p0, 2),
           "off": round(now / bars[pk][1] - 1, 3), "ax": pa / p0,
           "since": round(now / pa - 1, 3)}
    days = [b[0] for b in index]
    for k, w in _FWD:
        t = d[ach] + timedelta(weeks=w)
        if t > d[-1]:
            out[k] = None
            continue
        p = _at([b[0] for b in bars], bars, t.isoformat())
        out[k] = round(p / pa - 1, 3)
        if k == "m12" and index:
            a, z = (_at(days, index, bars[ach][0]),
                    _at(days, index, t.isoformat()))
            out["ex"] = round(out[k] - (z / a - 1), 3) if a and z else None
    # the deepest fall to sit through between the low and 10x, and how many
    # weeks it then closed at 10x or more (up to now)
    top = dip = 0.0
    for b in bars[lo:ach + 1]:
        top = max(top, b[1])
        dip = min(dip, b[1] / top - 1)
    out["dip"] = round(dip, 3)
    out["hold"] = sum(b[1] >= X * p0 for b in bars[ach:])
    # 반짝: under 4 weeks at 10x in all, once 3 months have passed
    out["blip"] = int(out["hold"] < 4 and len(bars) - ach > 13)
    year = [b[1] for b in bars[ach:ach + 53]]
    top, dd = 0.0, 0.0
    for c in year:
        top = max(top, c)
        dd = min(dd, c / top - 1)
    out["dd"] = round(dd, 3) if len(year) >= 53 else None
    # the line: half a year before the low until now, ≤ 80 points, always
    # with the low, the 10x week and the peak in it.
    s = max(0, lo - 26)
    step = max(1, (len(bars) - s) // 70)
    keep = sorted({*range(s, len(bars), step), lo, ach, pk, len(bars) - 1})
    out["ln"] = [_sig(bars[i][1] / p0) for i in keep]
    out["lt"] = [(d[i] - d[s]).days for i in keep]
    out["l0"] = bars[s][0]
    return out


@lru_cache(maxsize=1)      # one process = one round; the CSV is large
def _mentions() -> dict[str, int]:
    """Documents of ours that named the company in the last 90 days."""
    p = config.DATA_DIR / "alpha" / "mentions_daily.csv"
    out: dict[str, int] = {}
    try:
        from ..store.kg import _canon_key
        since = (date.today() - timedelta(days=90)).isoformat()
        by_name: dict[str, int] = {}
        with open(p, encoding="utf-8", newline="") as f:
            for r in csv.DictReader(f):
                if r["date"] >= since:
                    by_name[r["entity"]] = (by_name.get(r["entity"], 0)
                                            + int(r["docs"] or 0))
        for name, n in by_name.items():
            k = _canon_key(name)
            out[k] = out.get(k, 0) + n
    except (OSError, KeyError, ValueError) as e:
        log.info("mentions unavailable: %s", e)
    return out


def ep_key(row) -> str:
    return f"{row['lo'][:7]}>{row['ach'][:7]}"


# why a 10x stock is left out ("reverse" = read before _PX_VER 2)
_OUT = ("reverse", "jump", "split", "merge", "src")


def buyable(bars: list) -> list:
    """A new CN listing without its opening run of daily price limits: the
    orders of those weeks were not filled (Konfoong: 16 limit days in a row
    in 2017), so its low there is one nobody could buy at. Such a run is a
    week of +40% or more straight from the first bar on."""
    i = 0
    while i + 1 < len(bars) and bars[i + 1][1] >= 1.4 * bars[i][1]:
        i += 1
    return bars[i:]


def careful(bars: list, ep: dict) -> tuple[list, dict]:
    """With an unconfirmed split-like step left in the prices ("odd"), the
    multiple without those steps when that is the smaller one (Duke Robotics:
    294x, of which 25x was a reverse split no source had listed)."""
    st = ep.get("st")
    if st is None:
        # read before the steps were kept: found again without turnover, so
        # only the big ones (3x and up) until the next weekly read
        st = [[bars[i][0], f] for i, f in _odd_steps(
            [[*b[:2], 0] for b in bars]) if not 1 / 3 < f < 3]
    alt = [list(b) for b in bars]
    for d, f in st:
        if d <= bars[0][0]:
            continue
        for b in alt:
            if b[0] < d:
                b[1] *= f
    e = _episode(alt)[2]
    if e and (alt[e["pk"]][1] / alt[e["lo"]][1]
              < bars[ep["pk"]][1] / bars[ep["lo"]][1]):
        return alt, {**ep, **e}
    return bars, ep


def plain_name(name: str) -> str:
    """The register writes 「효성중공업보통주」; readers and our notes do not."""
    return re.sub(r"\s*보통주$", "", name or "") or name


def build() -> dict:
    from ..store.kg import _canon_key
    from . import tenbagger_shares as shares
    said = _mentions()
    with conn() as c:
        st = {r["k"]: r["v"] for r in c.execute("SELECT k, v FROM state")}
        uni = {r["sym"]: {**r, "name": plain_name(r["name"]),
                          "industry": _IND_KO.get(r["industry"],
                                                  r["industry"])}
               for r in c.execute("SELECT * FROM uni WHERE live=1")}
        px = c.execute("SELECT * FROM px").fetchall()
        story = {r["sym"]: r for r in c.execute("SELECT * FROM story")}
        fin: dict[str, dict] = {}
        for r in c.execute("SELECT f.* FROM fin f JOIN px p ON p.sym=f.sym"
                           " WHERE p.ep != ''"):
            fin.setdefault(r["sym"], {})[r["year"]] = (r["rev"], r["ni"])
        seen = {r["sym"] for r in c.execute(
            "SELECT sym FROM finat WHERE sym LIKE '%#list'")}
        acts: dict[str, list] = {}
        for r in c.execute("SELECT * FROM act ORDER BY day"):
            acts.setdefault(r["sym"], []).append((r["day"], r["what"]))
        since = {r["sym"]: r["day"] for r in c.execute("SELECT * FROM listed")}
        cut_at = {r["sym"]: json.loads(r["js"])
                  for r in c.execute("SELECT * FROM split")}
        held = {r["sym"]: (json.loads(r["obs"]), json.loads(r["free"]))
                for r in c.execute("SELECT * FROM shares")}
    index = {mk: next((unpack(r["bars"]) for r in px if r["sym"] == ix), [])
             for mk, ix in ((m, v["index"]) for m, v in MARKETS.items())}
    rows, near, out_rows, base = [], [], [], {}
    count = {mk: {"list": sum(u["mk"] == mk for u in uni.values()),
                  "seen": 0, "ok": 0, "short": 0, "reverse": 0, "jump": 0,
                  "split": 0, "merge": 0, "src": 0,
                  "none": 0, "mismatch": 0} for mk in MARKETS}
    for p in px:
        u = uni.get(p["sym"])
        if not u:
            continue
        mk = u["mk"]
        count[mk]["seen"] += 1
        count[mk][p["status"]] += 1
        # rounded down: 9.97x under 「아직 10배가 된 적 없는」 must not read 10
        brief = {"s": p["sym"], "y": p["yahoo"], "mk": mk, "nm": u["name"],
                 "ind": u["industry"],
                 "x": math.floor((p["best"] or 0) * 10) / 10,
                 "now": math.floor((p["cur"] or 0) * 10) / 10}
        if p["status"] in _OUT and (p["best"] or 0) >= X:
            out_rows.append({**brief, "why": p["status"]})
        if p["status"] != "ok":
            continue
        b = base.setdefault(f"{mk}|{u['sector']}|{u['industry']}", 0)
        base[f"{mk}|{u['sector']}|{u['industry']}"] = b + 1
        if not p["ep"]:
            if (p["cur"] or 0) >= 6:
                near.append(brief)
            continue
        ep, bars = json.loads(p["ep"]), unpack(p["bars"])
        first = index[mk][0][0] if index[mk] else bars[0][0]
        cut, why = shares.formal(bars, p["sym"], mk,
                                 since.get(p["sym"], "")), "pre"
        if mk == "CN" and cut and (date.fromisoformat(cut[0][0])
                                   - date.fromisoformat(first)).days > 30:
            left = buyable(cut)
            if len(left) < len(cut) and _episode(cut)[2]:
                why = "ipo"
            cut = left
        if len(cut) < len(bars):
            best, now, e = _episode(cut) if cut else (0.0, 0.0, None)
            if not e:
                out_rows.append({**brief, "why": why})
                if now >= 6:
                    near.append({**brief, "x": math.floor(best * 10) / 10,
                                 "now": math.floor(now * 10) / 10})
                continue
            bars, ep = cut, {**ep, **e}
        if "odd" in (ep.get("fl") or ()):
            bars, ep = careful(bars, ep)
        row = episode_row(bars, ep, index[mk])
        lo_d, ach_d = (date.fromisoformat(row[k]) for k in ("lo", "ach"))
        # A company reporting in another currency (HK names in CNY, US-listed
        # ADRs) has yearly figures only where the source keeps that currency.
        cur = u["fund_cur"] or MARKETS[mk]["cur"]
        ttm = ((u["rev_ttm"], u["ni_ttm"]) if u["rev_ttm"] and u["fund_cur"]
               and (mk == "HK" or cur == MARKETS[mk]["cur"]) else None)
        if mk == "HK" and cur != "HKD":
            row["fc"] = cur
        row |= driver(mk, fin.get(p["sym"], {}), lo_d, ach_d, row["ax"], ttm)
        row |= at_peak(fin.get(p["sym"], {}), date.fromisoformat(row["pk"]),
                       ttm)
        row |= as_of_now(fin.get(p["sym"], {}), ttm)
        cap = u["cap"]
        row |= {"s": p["sym"], "y": p["yahoo"], "mk": mk, "nm": u["name"],
                "sec": u["sector"], "ind": u["industry"], "cap": cap,
                "thin": int(ep["thin"]), "n": ep["n"], "fl": ep.get("fl") or [],
                "acts": [f"{day[:7]} {what}" for day, what in
                         acts.get(p["sym"], ())
                         if row["lo"] <= day <= row["pk"]],
                "kb": said.get(_canon_key(u["name"]), 0)}
        if since.get(p["sym"]):
            row["li"] = since[p["sym"]]
        # Today's cap / today's multiple = the cap at the low only if no
        # share was issued since; the counts put that right.
        if p["sym"] in held and p["sym"] in cut_at:
            row |= shares.growth(*held[p["sym"]], cut_at[p["sym"]], row)
        row["cap0"] = (cap / row["now"] / row.get("sn", 1)
                       if cap and row["now"] else None)
        s = story.get(p["sym"])
        if s and s["text"] and s["key"] == ep_key(row):
            row |= {"cat": s["cat"], "why": s["text"],
                    "ai": "Gemini" if "gemini" in (s["model"] or "") else "클로드",
                    "th": [x for x in (s["themes"] or "").split(",") if x]}
        rows.append(row)
    rows.sort(key=lambda r: -r["x"])
    near.sort(key=lambda r: -r["now"])
    out_rows.sort(key=lambda r: -r["x"])
    mark = float(st.get(f"px_since_{_PX_VER}") or 0)
    redo = sum(p["sym"] in uni and p["at"] < mark for p in px)
    dated = [r for r in rows if r["mk"] in ("US", "KR", "TW")]
    cov = {"n": len(rows), "sh": sum("sn" in r for r in rows),
           "lin": len(dated),
           "li": sum(f"{r['s']}#list" in seen for r in dated)}
    return {"v": _REP_VER, "redo": redo, "cov": cov, "at": datetime.now(KST).strftime("%Y-%m-%d %H:%M"),
            "done": st.get("done_at", ""), "err": st.get("err", ""),
            "again": owes_again(st),
            "count": count, "base": base, "rows": rows,
            "near": [r for mk in MARKETS
                     for r in [x for x in near if x["mk"] == mk][:60]],
            "out": out_rows}


def publish() -> dict:
    rep = build()
    tmp = REPORT.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(rep, ensure_ascii=False, separators=(",", ":")),
                   encoding="utf-8")
    os.replace(tmp, REPORT)
    return rep


def last_sunday(now: datetime | None = None) -> datetime:
    """Latest Sunday 10:00 KST: every market has closed the week."""
    now = now or datetime.now(KST)
    d = (now - timedelta(days=(now.weekday() + 1) % 7)).replace(
        hour=10, minute=0, second=0, microsecond=0)
    return d if d <= now else d - timedelta(days=7)


_AGAIN = 3           # extra tries a week for the sources that failed


def owes_again(st: dict) -> bool:
    """A figures source failed and has tries left. A stock list is read with
    the prices only, so it waits for Sunday."""
    return (any(x and not x.endswith("종목 목록")
                for x in (st.get("err") or "").split(" · "))
            and int(st.get("tries") or 0) < _AGAIN)


def due() -> bool:
    """A round is owed: never finished, none since last Sunday, a market was
    added since, or a source failed three hours ago (that run asks only for
    what is missing)."""
    st = get_state()
    done = float(st.get("done") or 0)
    return (done < last_sunday().timestamp()
            or (done < time.time() - 3 * 3600 and owes_again(st))
            or st.get("listed") != _LISTED or st.get("finver") != _FIN_VER
            or st.get("pxver") != _PX_VER)


def _round_prices(yh, web, figs) -> None:
    """Prices, with the figures that can already be read started on the way,
    so US and KR rows are complete hours before the round ends."""
    st = get_state()
    # A round keeps its start time until it finishes, so a restart goes on
    # from the first symbol not read since then.
    since = float(st.get("round") or 0)
    # `done` > `round` = the previous round is over. A round older than a
    # week is started afresh: its first prices are stale by now.
    if since <= float(st.get("done") or 0) or since < time.time() - 7 * 86400:
        since = time.time()
        set_state(round=since, listed=0)
        st = get_state()
    # Also re-read when a market was added mid-round: what is already
    # fetched stays fetched.
    if st.get("listed") != _LISTED:
        n, bad = update_list(web)
        log.info("list: %d stocks", n)
        set_state(listed=_LISTED, bad=",".join(bad))
    figs.start("SEC", "중국 동방재부")      # need only the list
    # Prices read under older rules are read again, after the new ones.
    mark = f"px_since_{_PX_VER}"
    if not st.get(mark):
        set_state(**{mark: time.time()})
    again = max(since, float(get_state()[mark]))
    with conn() as c:
        redo = c.execute("SELECT 1 FROM px WHERE status != 'index' AND at >= ?"
                         " AND at < ? LIMIT 1", (since, again)).fetchone()
    update_index(yh)
    early, late = ("US", "KR"), tuple(m for m in MARKETS if m not in ("US", "KR"))
    update_prices(yh, web, since, early)
    figs.start("DART", "DART 공시")
    update_prices(yh, web, since, late)
    if redo:
        update_prices(yh, web, again, tuple(MARKETS))
        figs.again("DART", "DART 공시")      # new tenbaggers among them


def _more(name: str, http) -> None:
    from . import tenbagger_shares as shares
    shares.SOURCES[name](http)


class _Figures:
    """Each source once per run, side by side: different hosts, all waiting
    on their own pace."""
    ALL = {"SEC": update_us_fin, "DART": update_kr_fin,
           "DART 공시": update_kr_acts,
           "일본 EDINET": update_jp_fin, "대만 FinMind": update_tw_fin,
           "중국 동방재부": update_cn_fin, "홍콩 동방재부": update_hk_fin,
           **{k: (lambda http, k=k: _more(k, http)) for k in (
               "미국 상장일", "한국 상장일", "대만 상장일", "미국 주식 수",
               "한국 주식 수", "대만 주식 수", "중국 주식 수", "홍콩 주식 수")}}

    def __init__(self, ex, web):
        self.ex, self.web, self.run = ex, web, {}

    def start(self, *names) -> None:
        for n in names or self.ALL:
            if n not in self.run:
                self.run[n] = self.ex.submit(_figures, n, self.ALL[n],
                                             self.web)

    def again(self, *names) -> None:
        for n in names:
            wait([self.run.pop(n)])
        self.start(*names)

    def finish(self) -> list[str]:
        self.start()
        publish()
        while wait(self.run.values(), timeout=30).not_done:
            publish_if_due()
        return [f.result() for f in self.run.values()]


def _figures(name: str, fn, http) -> str:
    """'' or what went wrong, for the page."""
    t0 = time.time()
    try:
        fn(http)
        log.info("%s figures done in %.0fs", name, time.time() - t0)
        return ""
    except Stop as e:            # our own words, no URL in them
        log.warning("%s figures stopped: %s", name, e)
        return f"{name}({e})"
    except Exception as e:
        # type only: an httpx message can carry the URL and its key
        log.warning("%s figures failed: %s", name, type(e).__name__)
        return f"{name} {type(e).__name__}"


def run() -> None:
    from curl_cffi import requests as cffi
    import httpx
    st = get_state()
    yh = cffi.Session(impersonate="chrome")
    with (httpx.Client(follow_redirects=True) as web,
          ThreadPoolExecutor(16) as ex):
        figs = _Figures(ex, web)
        # Prices already read this week (only a figures source is new)?
        whole = (float(st.get("done") or 0) < last_sunday().timestamp()
                 or st.get("listed") != _LISTED
                 or st.get("pxver") != _PX_VER)
        if whole:
            _round_prices(yh, web, figs)
        # Only sources that failed are owed: ask nothing of the others.
        miss = ("" if whole or st.get("finver") != _FIN_VER
                or "중단" in (st.get("err") or "") else st.get("err") or "")
        if miss:
            figs.ALL = {k: f for k, f in figs.ALL.items() if k in miss}
        figs.start()
        from . import tenbagger_shares as shares
        errs = [_figures("야후 분할 목록", shares.splits, yh)]
        errs += figs.finish()
        if not miss or "야후 보충" in miss:
            errs.append(_figures("야후 보충", update_yahoo_fin, yh))
    errs += [f"{MARKETS[mk]['name']} 종목 목록"
             for mk in (get_state().get("bad") or "").split(",") if mk in MARKETS]
    set_state(done=time.time(), finver=_FIN_VER, pxver=_PX_VER,
              err=" · ".join(filter(None, errs)),
              tries=0 if whole else int(st.get("tries") or 0) + 1,
              done_at=datetime.now(KST).strftime("%Y-%m-%d %H:%M"))
    rep = publish()
    log.info("done: %d tenbaggers, %s", len(rep["rows"]), rep["count"])


def main() -> int:
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(name)s %(message)s")
    # httpx logs full URLs at INFO — the DART key is in the query string.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        os.nice(15)
    except OSError:
        pass
    if sys.argv[1:] == ["publish"]:      # after a story bundle
        publish()
        return 0
    try:
        run()
    except Stop as e:
        log.warning("paused: %s (next start resumes)", e)
        set_state(err=f"일시 중단: {e}")
        publish()
        return 3
    except Exception as e:
        log.warning("failed: %s", type(e).__name__)
        set_state(err=f"중단: {type(e).__name__}")
        publish()
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
