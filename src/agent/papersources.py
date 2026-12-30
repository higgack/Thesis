"""Extra paper sources for /search_papers (owner 2026-12-30: "더 최대한
학술자료들을 가져올 수 있는 곳"). Same row shape as papersearch.py.

  • Europe PMC — biomedical + materials journals, preprints; has abstracts
  • DOAJ       — open-access journals (metadata CC0, 2 req/s)
  • HAL        — French national archive; holds CEA-Leti's bonding papers
  • OpenAIRE   — repositories + theses (CC BY, 60 req/h without a key)
  • J-STAGE    — Japanese societies (no abstract; show the source name)
  • CORE       — 400M+ repository records, only with CORE_API_KEY

Most of these works are in OpenAlex too (measured 2026-12-30); what they
add is a different ranking, so papers past OpenAlex's first page, and
abstracts OpenAlex lacks. OSTI was tried and dropped: its search is a loose
OR and returned photocatalysis papers for "copper hybrid bonding".
"""
import html
import os
import re
import xml.etree.ElementTree as ET
from urllib.parse import quote

import httpx

# DOAJ answers 403 to a name containing "Bot"
_UA = {"User-Agent": "SecondBrain/1.0", "Accept": "application/json"}


def _clean(t) -> str:
    t = html.unescape(re.sub(r"<[^>]+>", " ", html.unescape(str(t or ""))))
    return re.sub(r"\s+", " ", t).strip()


def _terms(q: str) -> list[str]:
    # AND/OR/NOT are operators on these backends
    words = re.sub(r"[^\w ]", " ", q or "").split()
    return [w for w in words if w.upper() not in ("AND", "OR", "NOT")][:6]


def relevant(row: dict, query: str) -> bool:
    """These backends match loosely (full text, any field). Keep a row only
    if 2/3 of the query words are in its title/abstract; endings are cut so
    bond/bonding and pad/pads agree. J-STAGE rows have a title only."""
    text = f"{row['title']} {row['abstract']}".lower()
    ws = [w.lower() for w in _terms(query) if len(w) > 2 or not w.isascii()]
    # word start for Latin ("work" must not match "network"); Korean is glued
    hit = sum(bool(re.search((r"\b" if w.isascii() else "")
                             + re.escape(w[:max(4, len(w) - 3)]), text))
              for w in ws)
    return bool(ws) and hit * 3 >= len(ws) * 2


def _row(source, title, year, venue, authors, abstract, doi, url, pdf="",
         citations=None) -> dict:
    doi = re.sub(r"^https?://(dx\.)?doi\.org/", "", str(doi or "").strip())
    authors = [_clean(a) for a in authors if a]
    y = str(year or "")[:4]
    return {
        "title": _clean(title), "year": int(y) if y.isdigit() else None,
        "venue": _clean(venue), "authors": authors[:3],
        "authors_total": len(authors), "abstract": _clean(abstract),
        "citations": citations, "doi": doi, "pdf": pdf or "",
        "url": f"https://doi.org/{doi}" if doi else (url or ""),
        "source": source,
    }


async def _get(url: str, params: dict | None = None,
               headers: dict | None = None) -> httpx.Response:
    async with httpx.AsyncClient(timeout=12, follow_redirects=True,
                                 headers={**_UA, **(headers or {})}) as c:
        r = await c.get(url, params=params)
        r.raise_for_status()
        return r


async def _europepmc(q: str, limit: int) -> list[dict]:
    r = await _get("https://www.ebi.ac.uk/europepmc/webservices/rest/search", {
        "query": f"TITLE_ABS:({' AND '.join(_terms(q))})", "format": "json",
        "pageSize": limit, "resultType": "core"})
    out = []
    for p in (r.json().get("resultList") or {}).get("result") or []:
        j = ((p.get("journalInfo") or {}).get("journal") or {}).get("title")
        cites = p.get("citedByCount")
        out.append(_row(
            "Europe PMC", p.get("title"), p.get("pubYear"),
            j or ("프리프린트" if p.get("source") == "PPR" else ""),
            (p.get("authorString") or "").rstrip(".").split(", "),
            p.get("abstractText"), p.get("doi"),
            f"https://europepmc.org/article/{p.get('source')}/{p.get('id')}",
            citations=int(cites) if str(cites or "").isdigit() else None))
    return out


async def _doaj(q: str, limit: int) -> list[dict]:
    r = await _get("https://doaj.org/api/search/articles/"
                   + quote(" AND ".join(_terms(q)), safe=""),
                   {"pageSize": limit})
    out = []
    for p in r.json().get("results") or []:
        b = p.get("bibjson") or {}
        doi = next((i.get("id") for i in b.get("identifier") or []
                    if (i.get("type") or "").lower() == "doi"), "")
        out.append(_row(
            "DOAJ", b.get("title"), b.get("year"),
            (b.get("journal") or {}).get("title"),
            [a.get("name") for a in b.get("author") or []],
            b.get("abstract"), doi, f"https://doaj.org/article/{p.get('id')}"))
    return out


async def _hal(q: str, limit: int) -> list[dict]:
    r = await _get("https://api.archives-ouvertes.fr/search/", {
        "q": " AND ".join(_terms(q)), "rows": limit, "wt": "json",
        "fl": "title_s,en_title_s,abstract_s,en_abstract_s,doiId_s,uri_s,"
              "producedDateY_i,authFullName_s,journalTitle_s,"
              "conferenceTitle_s,fileMain_s"})

    def one(p: dict, *keys: str) -> str:
        v = next((p[k] for k in keys if p.get(k)), "")
        return v[0] if isinstance(v, list) else v
    return [_row(
        "HAL", one(p, "en_title_s", "title_s"), p.get("producedDateY_i"),
        one(p, "journalTitle_s", "conferenceTitle_s"),
        p.get("authFullName_s") or [], one(p, "en_abstract_s", "abstract_s"),
        p.get("doiId_s"), p.get("uri_s"), p.get("fileMain_s"))
        for p in (r.json().get("response") or {}).get("docs") or []]


async def _openaire(q: str, limit: int) -> list[dict]:
    r = await _get("https://api.openaire.eu/graph/v2/researchProducts", {
        "search": " AND ".join(_terms(q)), "pageSize": limit,
        "type": "publication"})
    out = []
    for p in r.json().get("results") or []:
        doi = next((i.get("value") for i in p.get("pids") or []
                    if i.get("scheme") == "doi"), "") or ""
        if doi.startswith("10.5281/zenodo"):
            continue  # anyone can self-post there; searches fill with junk
        url = next((u for i in p.get("instances") or []
                    for u in i.get("urls") or []), "")
        out.append(_row(
            "OpenAIRE", p.get("mainTitle"), p.get("publicationDate"),
            (p.get("container") or {}).get("name") or p.get("publisher"),
            [a.get("fullName") for a in p.get("authors") or []],
            max(p.get("descriptions") or [""], key=len), doi, url))
    return out


async def _jstage(q: str, limit: int) -> list[dict]:
    r = await _get("https://api.jstage.jst.go.jp/searchapi/do", {
        "service": 3, "text": " ".join(_terms(q)), "count": limit},
        {"Accept": "*/*"})
    ns = {"a": "http://www.w3.org/2005/Atom",
          "p": "http://prismstandard.org/namespaces/basic/2.0/"}

    def one(e, tag: str) -> str:
        return (e.findtext(f"a:{tag}/a:en", "", ns).strip()
                or e.findtext(f"a:{tag}/a:ja", "", ns).strip())
    out = []
    for e in ET.fromstring(r.content).findall("a:entry", ns):
        names = (e.findall("a:author/a:en/a:name", ns)
                 or e.findall("a:author/a:ja/a:name", ns))
        out.append(_row(
            "J-STAGE", one(e, "article_title"), e.findtext("a:pubyear", "", ns),
            one(e, "material_title"), [n.text for n in names], "",
            e.findtext("p:doi", "", ns), one(e, "article_link")))
    return out


async def _core(q: str, limit: int) -> list[dict]:
    key = os.getenv("CORE_API_KEY", "").strip()
    r = await _get("https://api.core.ac.uk/v3/search/works/", {
        "q": " AND ".join(_terms(q)), "limit": limit},
        {"Authorization": f"Bearer {key}"})
    return [_row(
        "CORE", p.get("title"), p.get("yearPublished"), p.get("publisher"),
        [a.get("name") for a in p.get("authors") or []], p.get("abstract"),
        p.get("doi"), f"https://core.ac.uk/works/{p.get('id')}",
        p.get("downloadUrl"))
        for p in r.json().get("results") or []]


SOURCES = {"europepmc": _europepmc, "doaj": _doaj, "hal": _hal,
           "openaire": _openaire, "jstage": _jstage}


def active() -> dict:
    """Backends to run now; CORE answers 429 to keyless callers."""
    if os.getenv("CORE_API_KEY", "").strip():
        return {**SOURCES, "core": _core}
    return dict(SOURCES)


async def search_one(fn, query: str, limit: int) -> list[dict]:
    if not _terms(query):
        return []
    rows = await fn(query, min(limit, 20))
    rows = [r for r in rows if r["title"] and relevant(r, query)]
    # query words in the title first: DOAJ put a paper that merely mentions
    # "hybrid" and "bonding" in its abstract above hybrid-bonding papers
    return sorted(rows, key=lambda r: not relevant({**r, "abstract": ""}, query))
