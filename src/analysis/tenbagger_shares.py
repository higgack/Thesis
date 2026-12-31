"""Formal listing dates and past share counts of the tenbaggers (owner
2026-12-30: count a 10x only after the formal listing, and get the market
cap at the low right for companies that issued a lot of stock).

Listing day (`listed`; '' = looked, nothing to cut). OTC, KONEX and 興櫃
prices before it are cut in build():
- US: the first 8-A12B/10-12B (registration on an exchange) whose previous
  annual report names no exchange under "12(b)". The newest such one wins, so
  a stock that was delisted and came back counts from its return. A filing
  next to a merger registration (S-4/F-4) proves nothing and is skipped.
- KR: KIS master file, KOSDAQ only. A KOSPI date after the first price is a
  move from KOSDAQ, which was a formal listing already.
- TW: TWSE/TPEx company lists. A TWSE stock that came from TPEx (櫃轉市) is
  not cut, for the same reason.
- CN: Beijing exchange opened 2021-11-15 (NEEQ before). JP, HK: no source.

Share counts (`shares`): [[day, count as reported]…] + share events without
money. curve() puts them on today's split basis; only RATIOS are used
(share count then / now), so ADR ratios and share classes cancel out.
"""
from __future__ import annotations

import html
import io
import json
import logging
import math
import os
import re
import time
import zipfile
from datetime import date, timedelta
from urllib.parse import quote

from . import tenbagger as T

log = logging.getLogger("tenbagger")


def _todo(mk: str, tag: str, days: int) -> list[tuple[str, str, str]]:
    """(sym, yahoo symbol, day of the low) of tenbaggers not read lately."""
    with T.conn() as c:
        rows = c.execute(
            "SELECT p.sym, p.yahoo, p.ep, p.bars FROM px p"
            " JOIN uni u ON u.sym=p.sym"
            " LEFT JOIN finat f ON f.sym=p.sym || ?"
            " WHERE (u.mk=? OR ?='') AND u.live=1 AND p.ep != ''"
            " AND COALESCE(f.at, 0) < ? ORDER BY u.cap DESC",
            (tag, mk, mk, time.time() - days * 86400)).fetchall()
    return [(r["sym"], r["yahoo"],
             T.unpack(r["bars"])[json.loads(r["ep"])["lo"]][0]) for r in rows]


def _each(todo: list, tag: str, fn) -> None:
    """fn(sym, yahoo, low) for each; one bad company is skipped (asked again
    next round), ten in a row = the source refuses."""
    miss = 0
    for row in todo:
        try:
            fn(*row)
            miss = 0
        except T.Stop:
            raise
        except Exception as e:
            miss += 1
            log.info("%s%s: %s", row[0], tag, type(e).__name__)
            if miss >= 10:
                raise T.Stop(type(e).__name__) from None
            continue
        T._read_now(row[0] + tag)


def _json(http, url: str, params: dict | None = None, **kw):
    waits = (0, 5, 20, 60)
    for wait in waits:      # TPEx answers 520 now and then, TWSE not at all
        time.sleep(wait)
        try:
            r = http.get(url, params=params, timeout=60, **kw)
        except Exception:
            if wait == waits[-1]:
                raise
            continue
        if r.status_code < 500:
            break
    r.raise_for_status()
    return r.json()


# ── listing dates ───────────────────────────────────────────────────────────
def _listed(rows: list[tuple[str, str, str]]) -> None:
    with T.conn() as c:
        c.executemany("INSERT OR REPLACE INTO listed VALUES (?,?,?)", rows)


_ANNUAL = {"10-K", "10-KT", "20-F", "40-F"}
_REG = {"8-A12B", "10-12B"}
_MERGER = {"8-K12B", "8-K12G3", "S-4", "S-4/A", "F-4", "F-4/A"}
_EXCHANGE = re.compile(r"nasdaq|new york stock|nyse|american stock exchange"
                       r"|cboe|\bbats\b", re.I)


def _head() -> dict:
    return {"User-Agent": T._SEC_UA, "Accept-Encoding": "gzip, deflate"}


def cover_says_listed(raw: bytes) -> bool | None:
    """Does an annual report's cover name an exchange under 12(b)? None =
    the paragraph was not found."""
    t = raw.decode("utf-8", "replace")
    t = re.sub(r"<(ix:header|head|style)\b.*?</\1>", " ", t,
               flags=re.S | re.I)
    t = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", t)))
    m = re.search(r"12\s*\(\s*b\s*\)", t)
    if not m:
        return None
    # up to the next paragraph, 12(g): "quoted on Nasdaq" further down the
    # cover would be about something else
    part = t[m.end():m.end() + 1500]
    g = re.search(r"12\s*\(\s*g\s*\)", part)
    return bool(_EXCHANGE.search(part[:g.start()] if g else part[:900]))


def us_listed(filings: list[tuple[str, str, str, str]], since: str,
              cover) -> str:
    """The day of formal listing or ''. filings = (day, form, accession,
    document), cover(accession, document) → bytes."""
    gap = lambda a, b: (date.fromisoformat(a) - date.fromisoformat(b)).days  # noqa: E731
    fs = sorted(filings)
    for day, form, _a, _d in reversed(fs):
        if form not in _REG or day < since:
            continue
        prev = [f for f in fs if f[1] in _ANNUAL and 0 < gap(day, f[0]) < 900]
        if prev:
            if cover_says_listed(cover(prev[-1][2], prev[-1][3])) is False:
                return day
        elif not any(f[1] in _MERGER and abs(gap(day, f[0])) < 400
                     for f in fs):
            return day             # an IPO or a spin-off
    return ""


def _sec(http, url: str) -> bytes:
    """At most 6 MB: a cover is at the start of the report."""
    time.sleep(0.25)
    got = b""
    with http.stream("GET", url, headers=_head(), timeout=60) as r:
        r.raise_for_status()
        for part in r.iter_bytes():
            got += part
            if len(got) > 6_000_000:
                break
    return got


def _ciks(http) -> dict[str, int]:
    j = _json(http, "https://www.sec.gov/files/company_tickers.json",
              headers=_head())
    return {str(v["ticker"]).upper(): int(v["cik_str"]) for v in j.values()}


def us_listing(http) -> None:
    todo = _todo("US", "#list", 80)
    if not todo:
        return
    ciks = _ciks(http)
    since = (date.today() - timedelta(days=3700)).isoformat()

    def one(sym, _y, _lo):
        if sym not in ciks:
            return
        base = "https://data.sec.gov/submissions/"
        f = json.loads(_sec(http, f"{base}CIK{ciks[sym]:010d}.json"))["filings"]
        parts = [f["recent"]] + [
            json.loads(_sec(http, base + x["name"])) for x in f["files"]
            if x["filingTo"] >= f"{date.today().year - 13}"]
        fs = [x for p in parts for x in zip(
            p["filingDate"], p["form"], p["accessionNumber"],
            p["primaryDocument"])]
        _listed([(sym, us_listed(fs, since, lambda a, d: _sec(
            http, "https://www.sec.gov/Archives/edgar/data/"
            f"{ciks[sym]}/{a.replace('-', '')}/{d}")), "SEC")])
    _each(todo, "#list", one)


def parse_kis(text: str) -> dict[str, str]:
    """{code: listing day} from the KOSDAQ master file. Column widths are
    KIS's own sample's (221-character tail, date at 100); checked on real
    data 2026-12-30: 에코앤드림 2020-07-30, 씨이랩 2021-02-24."""
    out = {}
    for ln in text.splitlines():
        ln = ln.rstrip("\r\n")
        d = ln[-221:][100:108]
        if len(ln) > 240 and re.fullmatch(r"(19|20)\d{6}", d):
            out[ln[:9].strip()] = f"{d[:4]}-{d[4:6]}-{d[6:]}"
    return out


def kr_listing(http) -> None:
    todo = _todo("KR", "#list", 6)
    if not todo:
        return
    r = http.get("https://new.real.download.dws.co.kr/common/master/"
                 "kosdaq_code.mst.zip", timeout=60, headers={"User-Agent": T._UA})
    r.raise_for_status()
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        day = parse_kis(z.read(z.namelist()[0]).decode("cp949", "replace"))
    if len(day) < 1000:
        raise T.Stop(f"상장일 {len(day)}개뿐")
    _listed([(s, day.get(s, ""), "KIS") for s, _y, _lo in todo])
    for s, _y, _lo in todo:
        T._read_now(f"{s}#list")


def tw_listing(http) -> None:
    todo = _todo("TW", "#list", 6)
    if not todo:
        return
    tw = "https://openapi.twse.com.tw/v1/"
    iso = lambda s: (f"{s[:4]}-{s[4:6]}-{s[6:8]}"  # noqa: E731
                     if re.fullmatch(r"(19|20)\d{6}", s or "") else "")
    moved = {x["Code"] for x in _json(http, tw + "company/newlisting")
             if "櫃轉市" in (x.get("Note") or "")}
    day = {f"{x['公司代號']}.TW": iso(x.get("上市日期"))
           for x in _json(http, tw + "opendata/t187ap03_L")
           if x["公司代號"] not in moved}
    day |= {f"{x['SecuritiesCompanyCode']}.TWO": iso(x.get("DateOfListing"))
            for x in _json(http, "https://www.tpex.org.tw/openapi/v1/"
                           "mopsfin_t187ap03_O")}
    if not moved or len(day) < 1000:
        raise T.Stop(f"상장일 {len(day)}개뿐")
    _listed([(s, day.get(s, ""), "TWSE·TPEx") for s, _y, _lo in todo])
    for s, _y, _lo in todo:
        T._read_now(f"{s}#list")


def formal(bars: list, sym: str, mk: str, day: str) -> list:
    """The bars since the formal listing. A week in which it was listed
    closes after it (US: the filing comes days before the first trade)."""
    if sym.endswith(".BJ"):
        day = max(day, "2021-11-15")
    if not day:
        return bars
    if mk != "US":
        day = (date.fromisoformat(day) - timedelta(days=6)).isoformat()
    return [b for b in bars if b[0] >= day]


# ── share counts ────────────────────────────────────────────────────────────
def _put(sym: str, obs: list, free: list = ()) -> None:
    if obs:
        with T.conn() as c:
            c.execute("INSERT OR REPLACE INTO shares VALUES (?,?,?)",
                      (sym, json.dumps(sorted(obs)), json.dumps(sorted(free))))


def put_splits(sym: str, splits: list) -> None:
    with T.conn() as c:
        c.execute("INSERT OR REPLACE INTO split VALUES (?,?)",
                  (sym, json.dumps(splits)))
    T._read_now(f"{sym}#split")


def splits(yh) -> None:
    """Yahoo's split list of the tenbaggers read before it was kept."""
    def one(sym, yahoo, _lo):
        time.sleep(T.PAUSE)
        r = yh.get("https://query1.finance.yahoo.com/v8/finance/chart/"
                   f"{quote(yahoo)}?range=10y&interval=3mo&events=split",
                   headers={"User-Agent": T._UA}, timeout=30)
        if r.status_code != 200:
            raise ValueError(r.status_code)
        put_splits(sym, T.parse_chart(r.json())[1])
        T.publish_if_due()
    _each(_todo("", "#split", 3650), "#split", one)


def parse_sec(j: dict) -> list:
    """One figure per day, from the earliest filing that gave it (later ones
    restate it for splits). Averages count at the middle of their period."""
    got: dict[str, float] = {}
    for x in sorted((j.get("units") or {}).get("shares") or [],
                    key=lambda x: (x["filed"], x.get("start") or "")):
        d = date.fromisoformat(x["end"])
        if x.get("start"):
            n = (d - date.fromisoformat(x["start"])).days
            if not (80 <= n <= 100 or 350 <= n <= 380):
                continue
            d -= timedelta(days=n // 2)
        if x["val"] >= 1000:
            got.setdefault(d.isoformat(), float(x["val"]))
    return [[d, n] for d, n in got.items()]


def us_shares(http) -> None:
    todo = _todo("US", "#sh", 25)
    if not todo:
        return
    ciks = _ciks(http)

    def one(sym, _y, lo):
        if sym not in ciks:
            return
        best: list = []
        for tag in ("dei/EntityCommonStockSharesOutstanding",
                    "us-gaap/WeightedAverageNumberOfSharesOutstandingBasic",
                    "ifrs-full/WeightedAverageShares"):
            time.sleep(0.25)
            r = http.get("https://data.sec.gov/api/xbrl/companyconcept/"
                         f"CIK{ciks[sym]:010d}/{tag}.json", headers=_head(),
                         timeout=60)
            if r.status_code == 404:
                continue
            r.raise_for_status()
            obs = parse_sec(r.json())
            if not best or (obs and min(obs)[0] < min(best)[0]
                            and max(obs)[0] >= f"{date.today().year - 1}"):
                best = obs
            if covers(best, lo):
                break
        _put(sym, best)
    _each(todo, "#sh", one)


def covers(obs: list, lo: str) -> bool:
    """Reaches from the low (or a year after it) to within a year of now."""
    day = lambda s: date.fromisoformat(s)  # noqa: E731
    return bool(obs) and (day(min(obs)[0]) - day(lo)).days <= 400 and (
        date.today() - day(max(obs)[0])).days <= 500


def _int(v) -> int:
    try:
        return int(str(v).replace(",", "").strip())
    except ValueError:
        return 0


def dart_total(rows: list[dict]) -> int:
    """Shares issued: the 합계 row, else the classes added up. The field is
    istc_totqy; isu_stock_totqy is the AUTHORISED number (Stock's note)."""
    n = 0
    for r in rows:
        v, se = _int(r.get("istc_totqy")), str(r.get("se") or "")
        if "합계" in se and v:
            return v
        n += v if "주" in se else 0
    return n


def kr_shares(http) -> None:
    key = os.getenv("DART_API_KEY", "").strip()
    todo = _todo("KR", "#sh", 25)
    if not todo:
        return
    if not key:
        raise T.Stop("DART_API_KEY 없음")
    corp = {v: k for k, v in
            T._dart_codes(http, key, {t[0] for t in todo}).items()}
    with T.conn() as c:
        old = {r["sym"]: (json.loads(r["obs"]), json.loads(r["free"]))
               for r in c.execute("SELECT * FROM shares")}
    this = date.today().year

    def ask(api, sym, year, code):
        time.sleep(0.3)
        j = _json(http, f"{T._DART}/{api}.json", {
            "crtfc_key": key, "corp_code": corp[sym], "bsns_year": str(year),
            "reprt_code": code})
        if j.get("status") not in ("000", "013"):
            raise T.Stop(f"DART {j.get('status')}")
        return j.get("list") or []

    def one(sym, _y, lo):
        if sym not in corp:
            return
        obs, free = old.get(sym, ([], []))
        obs = {d: n for d, n in obs if d < f"{this - 1}"}
        free = {d: n for d, n in free}
        for y in range(max(2015, int(lo[:4]) - 1), this):
            if f"{y}-12-31" not in obs:
                n = dart_total(ask("stockTotqySttus", sym, y, "11011"))
                if n:
                    obs[f"{y}-12-31"] = n
        for code, md in (("11014", "09-30"), ("11012", "06-30"),
                         ("11013", "03-31")):
            n = dart_total(ask("stockTotqySttus", sym, this, code))
            if n:
                obs[f"{this}-{md}"] = n
                break
        # 증자(감자) 현황 lists five years: which new shares cost nothing
        for y in {this - 1, this - 6}:
            for r in ask("irdsSttus", sym, y, "11011"):
                d = re.findall(r"\d+", str(r.get("isu_dcrs_de") or ""))
                q = _int(r.get("isu_dcrs_qy"))
                how = str(r.get("isu_dcrs_stle") or "")
                if q <= 0 or len(d) != 3 or not re.search("무상|분할", how):
                    continue
                day = f"{d[0]}-{int(d[1]):02}-{int(d[2]):02}"
                had = max((o for o in obs if o < day), default=None)
                if had and "감자" not in how:
                    free[day] = round(1 + q / obs[had], 4)
        _put(sym, [list(x) for x in obs.items()],
             [list(x) for x in free.items()])
    _each(todo, "#sh", one)


def tw_shares(http) -> None:
    def one(sym, _y, lo):
        T._finmind_wait()
        r = http.get("https://api.finmindtrade.com/api/v4/data", timeout=60,
                     params={"dataset": "TaiwanStockShareholding",
                             "data_id": sym.split(".")[0],
                             "start_date": lo})
        if r.status_code == 402:
            raise T.Stop("시간당 한도")
        r.raise_for_status()
        month = {}                       # the last one of each month
        for x in r.json().get("data") or []:
            if x.get("NumberOfSharesIssued"):
                month[x["date"][:7]] = [x["date"][:10],
                                        x["NumberOfSharesIssued"]]
        _put(sym, list(month.values()))
    _each(_todo("TW", "#sh", 25), "#sh", one)


def parse_cn(rows: list[dict]) -> tuple[list, list]:
    """Every change of the share count, with the count just before it."""
    obs, free, had = {}, [], None
    for x in sorted(rows, key=lambda x: x["END_DATE"]):
        d, n = x["END_DATE"][:10], x.get("TOTAL_SHARES")
        if not n:
            continue
        if had and had != n:
            obs.setdefault((date.fromisoformat(d) - timedelta(days=1))
                           .isoformat(), had)
            if re.search("转增|送股|送、转", x.get("CHANGE_REASON") or ""):
                free.append([d, round(n / had, 4)])
        obs[d] = had = n
    if had:
        obs[date.today().isoformat()] = had
    return [list(x) for x in obs.items()], free


_EM = "https://datacenter.eastmoney.com/securities/api/data/v1/get"


def cn_shares(http) -> None:
    def one(sym, _y, _lo):
        code, ex = sym.split(".")
        rows, page, pages = [], 1, 1
        while page <= min(pages, 5):
            res = T._eastmoney(http, _EM, {
                "reportName": "RPT_F10_EH_EQUITY",
                "columns": "END_DATE,CHANGE_REASON,TOTAL_SHARES",
                "filter": f'(SECUCODE="{code}.{ex.replace("SS", "SH")}")',
                "pageNumber": str(page), "pageSize": "200",
                "sortColumns": "END_DATE", "sortTypes": "-1",
                "source": "HSF10", "client": "PC"})
            pages = int(res.get("pages") or 0)
            rows += res.get("data") or []
            page += 1
        _put(sym, *parse_cn(rows))
    _each(_todo("CN", "#sh", 25), "#sh", one)


def parse_hk(rows: list[dict]) -> list:
    """No share count by year there: profit / earnings per share = the
    year's average count. ISSUED_COMMON_SHARES is today's in every row."""
    obs = []
    for x in rows:
        eps, ni = x.get("BASIC_EPS"), x.get("HOLDER_PROFIT")
        if eps and ni and abs(eps) >= .001 and ni / eps > 1000:
            d = date.fromisoformat(x["REPORT_DATE"][:10]) - timedelta(days=182)
            obs.append([d.isoformat(), round(ni / eps)])
        if x.get("ISSUED_COMMON_SHARES"):
            obs.append([date.today().isoformat(), x["ISSUED_COMMON_SHARES"]])
    return [list(x) for x in dict(map(tuple, obs)).items()]


def hk_shares(http) -> None:
    def one(sym, _y, _lo):
        code = sym.split(".")[0].zfill(5)
        res = T._eastmoney(http, _EM, {
            "reportName": "RPT_HKF10_FN_MAININDICATOR",
            "columns": "REPORT_DATE,BASIC_EPS,HOLDER_PROFIT,"
                       "ISSUED_COMMON_SHARES",
            "filter": f'(SECUCODE="{code}.HK")(DATE_TYPE_CODE="001")',
            "pageNumber": "1", "pageSize": "15",
            "sortColumns": "STD_REPORT_DATE", "sortTypes": "-1",
            "source": "F10", "client": "PC"})
        _put(sym, parse_hk(res.get("data") or []))
    _each(_todo("HK", "#sh", 25), "#sh", one)


def curve(obs: list, free: list, splits: list) -> list[tuple[int, float]]:
    """[(day number, ln of the share count on today's split basis)…].

    A split is found in the counts themselves: from the first count 45+ days
    after it, walk back to the count that is about 1/ratio of it. Figures
    already restated for the split are passed over that way."""
    o = [[date.fromisoformat(d).toordinal(), math.log(n)]
         for d, n in sorted(obs) if n > 0]
    o = [x for i, x in enumerate(o) if not (
        0 < i < len(o) - 1 and abs(x[1] - o[i - 1][1]) > 1.1
        and abs(x[1] - o[i + 1][1]) > 1.1
        and abs(o[i - 1][1] - o[i + 1][1]) < .7)]        # a lone typo
    ev = [(date.fromisoformat(d).toordinal(), math.log(r)) for d, r in splits]
    ev += [(d, r) for d, r in ((date.fromisoformat(d).toordinal(), math.log(r))
                               for d, r in free)
           if not any(abs(d - e) < 75 for e, _r in ev)]
    for d, r in sorted(ev, reverse=True):
        if not r:
            continue
        b = next((x for x in o if x[0] >= d + 45), o[-1] if o else None)
        if not b or b[0] < d:
            continue
        back = [x for x in o if x[0] < min(d, b[0]) and x[0] > d - 800][::-1]
        fit = [x for x in back if abs(b[1] - x[1] - r)
               < min(abs(b[1] - x[1]), .35 * abs(r) + .05)]
        if not fit and back and abs(b[1] - back[0][1] - r) < abs(
                b[1] - back[0][1]):
            fit = back           # a split and an issue at the same time
        if fit:
            at = fit[0][0]
            o = [[x[0], x[1] + r] if x[0] <= at else x for x in o
                 if x[0] <= at or x[0] >= b[0]]
    # What is left: a count that falls by 45% is a merger nobody listed; one
    # that grows 100x is a change of unit, and nothing before it is usable.
    for i in range(len(o) - 1, 0, -1):
        g = o[i][1] - o[i - 1][1]
        if g > math.log(100):
            o = o[i:]
            break
        if g < math.log(.55):
            o[:i] = [[d, n + g] for d, n in o[:i]]
    return [tuple(x) for x in o]


def _on(cv: list, d: str) -> float:
    n = date.fromisoformat(d).toordinal()
    if n <= cv[0][0]:
        return cv[0][1]
    for (a, x), (b, y) in zip(cv, cv[1:]):
        if n <= b:
            return x + (y - x) * (n - a) / (b - a)
    return cv[-1][1]


def growth(obs: list, free: list, splits: list, row: dict) -> dict:
    """{sl, sp, sn}: share count at 10x / peak / now over the one at the low,
    splits taken out; {} when the counts do not reach back to the low."""
    cv = curve(obs, free, splits)
    if not cv or not covers([[date.fromordinal(d).isoformat(), 0]
                             for d, _n in cv], row["lo"]):
        return {}
    lo = _on(cv, row["lo"])
    got = {k: round(math.exp(n - lo), 3) for k, n in (
        ("sl", _on(cv, row["ach"])), ("sp", _on(cv, row["pk"])),
        ("sn", cv[-1][1]))}
    return got if .2 < got["sn"] < 200 else {}


SOURCES = {"미국 상장일": us_listing, "한국 상장일": kr_listing,
           "대만 상장일": tw_listing, "미국 주식 수": us_shares,
           "한국 주식 수": kr_shares, "대만 주식 수": tw_shares,
           "중국 주식 수": cn_shares, "홍콩 주식 수": hk_shares}
