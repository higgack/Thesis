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
SEC XBRL frames (US yearly revenue/profit) · OpenDART fnlttMultiAcnt (KR) ·
Yahoo yearly figures (the rest; only the last ~4 years, so old rises there
have no driver).

Definitions (shown on the page — change both together):
- weekly closes, split-adjusted, no dividends. Low = the lowest close so
  far; achieved = first weekly close >= 10x that low. A close at or below
  the low ends the episode. One row per company: its highest episode.
- a stock with a reverse split in the window is left out; so is one whose
  rise contains a weekly jump normal trading can't make (bad data, or an
  unadjusted corporate action).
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
import sqlite3
import statistics
import sys
import time
import zipfile
import zlib
from bisect import bisect_right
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
PUBLISH_EVERY = 1000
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


def analyze(bars: list, splits: list, mk: str) -> tuple[str, float, float, dict | None]:
    """(status, best multiple, multiple now, episode or None). status:
    ok · short (<26 weeks) · reverse · jump."""
    bars = _despike(bars)
    if len(bars) < 26:
        return "short", 0.0, 0.0, None
    lo, best, eps, ep = 0, 1.0, [], None
    for i, (_d, c, _v) in enumerate(bars):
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
    if any(r < 1 and d >= bars[0][0] for d, r in splits):
        return "reverse", best, cur, None
    if not eps:
        return "ok", best, cur, None
    e = max(eps, key=lambda e: bars[e["pk"]][1] / bars[e["lo"]][1])
    jump = max(bars[i][1] / bars[i - 1][1]
               for i in range(e["lo"] + 1, e["ach"] + 1))
    if jump > MARKETS[mk]["week"]:
        return "jump", best, cur, None
    near = [b[1] * b[2] for b in bars[max(0, e["lo"] - 4):e["lo"] + 5]]
    return "ok", best, cur, {**e, "n": len(eps),
                             "thin": statistics.median(near) < MARKETS[mk]["thin"]}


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


def update_prices(http, since: float) -> None:
    for ix in (m["index"] for m in MARKETS.values()):
        got = _get_chart(http, ix)
        if got and got[0]:
            with conn() as c:
                c.execute("INSERT OR REPLACE INTO px VALUES (?,?,?,?,0,0,'',?)",
                          (ix, time.time(), "index", ix, pack(got[0])))
    with conn() as c:
        todo = c.execute(
            "SELECT u.sym, u.mk, u.close, p.yahoo FROM uni u"
            " LEFT JOIN px p ON p.sym=u.sym"
            " WHERE u.live=1 AND (p.at IS NULL OR p.at < ?)"
            # US and KR first; within each group the biggest of every market
            # in turn (caps are in local currency, so no direct compare).
            " ORDER BY u.mk NOT IN ('US','KR'), ROW_NUMBER() OVER"
            " (PARTITION BY u.mk ORDER BY u.cap IS NULL, u.cap DESC), u.mk",
            (since,)).fetchall()
    log.info("prices: %d to fetch", len(todo))
    for i, r in enumerate(todo, 1):
        status, yahoo, bars, splits = fetch_one(
            http, r["sym"], r["mk"], r["close"], r["yahoo"])
        best = cur = 0.0
        ep, blob = None, None
        if status == "ok":
            status, best, cur, ep = analyze(bars, splits, r["mk"])
            if ep:
                blob = pack(_despike(bars))
        with conn() as c:
            c.execute("INSERT OR REPLACE INTO px VALUES (?,?,?,?,?,?,?,?)",
                      (r["sym"], time.time(), status, yahoo, best, cur,
                       json.dumps(ep) if ep else "", blob))
        if i % PUBLISH_EVERY == 0:
            publish()
            log.info("prices: %d/%d", i, len(todo))


# ── yearly revenue / profit ─────────────────────────────────────────────────
_REV_TAGS = ("Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax",
             "RevenueFromContractWithCustomerIncludingAssessedTax",
             "SalesRevenueNet", "RevenuesNetOfInterestExpense")
_NI_TAGS = ("NetIncomeLoss", "ProfitLoss")


def _put_fin(rows: dict) -> None:
    """{(sym, year): [rev, ni]} — a None never erases a stored value."""
    with conn() as c:
        c.executemany(
            "INSERT INTO fin VALUES (?,?,?,?) ON CONFLICT(sym, year) DO UPDATE"
            " SET rev=COALESCE(excluded.rev, rev), ni=COALESCE(excluded.ni, ni)",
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


def update_kr_fin(http) -> None:
    key = os.getenv("DART_API_KEY", "").strip()
    if not key:
        log.warning("DART_API_KEY missing: no KR financials")
        return
    base = "https://opendart.fss.or.kr/api"
    with conn() as c:
        ours = {r["sym"] for r in c.execute(
            "SELECT p.sym FROM px p JOIN uni u ON u.sym=p.sym"
            " WHERE u.mk='KR' AND p.ep != ''")}
    if not ours:
        return
    import xml.etree.ElementTree as ET
    r = http.get(f"{base}/corpCode.xml", params={"crtfc_key": key}, timeout=60)
    r.raise_for_status()
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        root = ET.fromstring(z.read("CORPCODE.xml"))
    codes = [x.findtext("corp_code").strip() for x in root.findall("list")
             if (x.findtext("stock_code") or "").strip() in ours]
    this = date.today().year
    merged: dict = {}
    for y in range(this - 1, max(2015, this - 11) - 1, -1):
        rows = []
        for i in range(0, len(codes), 100):
            time.sleep(0.5)
            r = http.get(f"{base}/fnlttMultiAcnt.json", timeout=60, params={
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


def parse_yearly(j: dict, cur: str) -> dict[int, list]:
    """Yahoo's yearly series → {year: [rev, ni]}. The year is the one most of
    the fiscal year falls in (a year ending March 2024 = 2023)."""
    out: dict[int, list] = {}
    for r in (j.get("timeseries") or {}).get("result") or []:
        for slot, k in enumerate(("annualTotalRevenue", "annualNetIncome")):
            for x in r.get(k) or []:
                v = ((x or {}).get("reportedValue") or {}).get("raw")
                if v is None or x.get("currencyCode") != cur:
                    continue
                y = (date.fromisoformat(x["asOfDate"])
                     - timedelta(days=183)).year
                out.setdefault(y, [None, None])[slot] = float(v)
    return out


def update_asia_fin(http) -> None:
    """JP/TW/CN/HK tenbaggers only, and only those without last year yet."""
    this = date.today().year
    with conn() as c:
        todo = c.execute(
            "SELECT p.sym, p.yahoo, u.mk FROM px p JOIN uni u ON u.sym=p.sym"
            " WHERE u.mk NOT IN ('US','KR') AND u.live=1 AND p.ep != ''"
            " AND NOT EXISTS (SELECT 1 FROM fin f WHERE f.sym=p.sym"
            " AND f.year >= ?)", (this - 1,)).fetchall()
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
            got = parse_yearly(f.json(), MARKETS[r["mk"]]["cur"])
            miss = 0
        except Exception as e:
            miss += 1
            if miss >= 10:           # refused, not a few odd symbols
                raise Stop(f"yearly figures: {e}") from None
            continue
        _put_fin({(r["sym"], y): v for y, v in got.items()})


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


# ── the page's data ─────────────────────────────────────────────────────────
_FWD = (("m3", 13), ("m6", 26), ("m12", 52), ("m24", 104))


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


def build() -> dict:
    from ..store.kg import _canon_key
    said = _mentions()
    with conn() as c:
        st = {r["k"]: r["v"] for r in c.execute("SELECT k, v FROM state")}
        uni = {r["sym"]: r for r in c.execute("SELECT * FROM uni WHERE live=1")}
        px = c.execute("SELECT * FROM px").fetchall()
        story = {r["sym"]: r for r in c.execute("SELECT * FROM story")}
        fin: dict[str, dict] = {}
        for r in c.execute("SELECT f.* FROM fin f JOIN px p ON p.sym=f.sym"
                           " WHERE p.ep != ''"):
            fin.setdefault(r["sym"], {})[r["year"]] = (r["rev"], r["ni"])
    index = {mk: next((unpack(r["bars"]) for r in px if r["sym"] == ix), [])
             for mk, ix in ((m, v["index"]) for m, v in MARKETS.items())}
    rows, near, out_rows, base = [], [], [], {}
    count = {mk: {"list": sum(u["mk"] == mk for u in uni.values()),
                  "seen": 0, "ok": 0, "short": 0, "reverse": 0, "jump": 0,
                  "none": 0, "mismatch": 0} for mk in MARKETS}
    for p in px:
        u = uni.get(p["sym"])
        if not u:
            continue
        mk = u["mk"]
        count[mk]["seen"] += 1
        count[mk][p["status"]] += 1
        brief = {"s": p["sym"], "mk": mk, "nm": u["name"], "ind": u["industry"],
                 "x": round(p["best"] or 0, 1), "now": round(p["cur"] or 0, 1)}
        if p["status"] in ("reverse", "jump") and (p["best"] or 0) >= X:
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
        row = episode_row(bars, ep, index[mk])
        lo_d, ach_d = (date.fromisoformat(row[k]) for k in ("lo", "ach"))
        ttm = ((u["rev_ttm"], u["ni_ttm"])
               if u["fund_cur"] == MARKETS[mk]["cur"] and u["rev_ttm"] else None)
        row |= driver(mk, fin.get(p["sym"], {}), lo_d, ach_d, row["ax"], ttm)
        cap = u["cap"]
        row |= {"s": p["sym"], "y": p["yahoo"], "mk": mk, "nm": u["name"],
                "sec": u["sector"], "ind": u["industry"], "cap": cap,
                "cap0": cap / row["now"] if cap and row["now"] else None,
                "thin": int(ep["thin"]), "n": ep["n"],
                "kb": said.get(_canon_key(u["name"]), 0)}
        s = story.get(p["sym"])
        if s and s["text"] and s["key"] == ep_key(row):
            row |= {"cat": s["cat"], "why": s["text"],
                    "ai": "Gemini" if "gemini" in (s["model"] or "") else "클로드",
                    "th": [x for x in (s["themes"] or "").split(",") if x]}
        rows.append(row)
    rows.sort(key=lambda r: -r["x"])
    near.sort(key=lambda r: -r["now"])
    out_rows.sort(key=lambda r: -r["x"])
    return {"at": datetime.now(KST).strftime("%Y-%m-%d %H:%M"),
            "done": st.get("done_at", ""), "err": st.get("err", ""),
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


def due() -> bool:
    """A round is owed: never finished, none since last Sunday, or a market
    was added since."""
    st = get_state()
    return (float(st.get("done") or 0) < last_sunday().timestamp()
            or st.get("listed") != _LISTED)


def run() -> None:
    from curl_cffi import requests as cffi
    import httpx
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
    errs = []
    yh = cffi.Session(impersonate="chrome")
    with httpx.Client(follow_redirects=True) as web:
        # Also re-read when a market was added mid-round: what is already
        # fetched stays fetched.
        if st.get("listed") != _LISTED:
            n, bad = update_list(web)
            log.info("list: %d stocks", n)
            set_state(listed=_LISTED, bad=",".join(bad))
        update_prices(yh, since)
        publish()
        for name, fn, http in (
                ("SEC", update_us_fin, web), ("DART", update_kr_fin, web),
                ("일본·대만·중국·홍콩", update_asia_fin, yh)):
            try:
                fn(http)
            except Exception as e:
                # type only: an httpx message can carry the URL and its key
                log.warning("%s financials failed: %s", name, type(e).__name__)
                errs.append(f"{name} 실적 {type(e).__name__}")
    errs += [f"{MARKETS[mk]['name']} 종목 목록"
             for mk in (get_state().get("bad") or "").split(",") if mk in MARKETS]
    set_state(done=time.time(), err=" · ".join(errs),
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
