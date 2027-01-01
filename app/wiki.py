"""Topic text -> the Wikipedia pages it could mean, with everyday names and the text used as evidence."""
import asyncio
import difflib
import os
import re
import time

import httpx

from .catalogue import spellings

API = "https://en.wikipedia.org/w/api.php"
# Wikimedia's robot policy: contact details in the User-Agent, one request at a time, under 5 a second,
# and a 5 second pause after any request that took over a second. https://w.wiki/4wJS
# ponytail: paced per process, so one worker only. Bulk generation should read the dumps instead.
_turn = asyncio.Lock()
_next = 0.0
NOT_PROSE = re.compile(r"\n==+ *(See also|References|Notes|Further reading|External links|Bibliography|Citations|Sources)\b.*", re.S)


async def _raw(http: httpx.AsyncClient, **params) -> dict:
    global _next
    contact = os.getenv("WIKI_CONTACT") or "https://github.com/eshwarks23567/FunFacts"
    async with _turn:
        for _ in range(3):
            await asyncio.sleep(max(0, _next - time.monotonic()))
            t = time.monotonic()
            r = await http.get(API, params={"format": "json", "formatversion": 2, "action": "query", **params},
                               headers={"User-Agent": f"fun-facts-bot/0.1 ({contact}) httpx/{httpx.__version__}"})
            took = time.monotonic() - t
            _next = time.monotonic() + (5 if took > 1 else .25)
            if r.status_code != 429:
                r.raise_for_status()
                return r.json()
            _next = time.monotonic() + min(float(r.headers.get("retry-after", 5)), 60)
    raise RuntimeError("Wikipedia is busy")


async def _get(http, **params) -> dict:
    return (await _raw(http, **params)).get("query", {})


def _views(p: dict) -> int:
    return sum(v or 0 for v in p.get("pageviews", {}).values())


async def _page(http, title: str) -> dict | None:
    q = await _get(http, titles=title, redirects=1, prop="extracts|pageprops|description|redirects|info|pageviews|revisions", rvprop="timestamp",
                   explaintext=1, rdlimit="max", rdnamespace=0, pvipdays=30)
    p = (q.get("pages") or [{"missing": True}])[0]
    if p.get("missing") or p.get("invalid"):
        return None
    props = p.get("pageprops", {})
    return {"qid": props.get("wikibase_item"), "title": p["title"], "description": p.get("description", ""),
            "url": f"https://en.wikipedia.org/w/index.php?oldid={p['lastrevid']}", "revision": p["lastrevid"], "edited": (p.get("revisions") or [{}])[0].get("timestamp"),
            "text": NOT_PROSE.sub("", p.get("extract", "")).strip(), "views": _views(p),
            "aliases": [r["title"] for r in p.get("redirects", [])], "ambiguous": "disambiguation" in props}


async def _meanings(http, title: str, typed: str, limit: int) -> list[str]:
    """The most-read pages on a disambiguation page that really carry the name."""
    async def every(**params) -> dict[str, int]:
        pages, more = {}, {}
        for _ in range(6):  # Wikipedia answers in batches, and counts only about 10 pages' views in each
            d = await _raw(http, **params, **more)
            for p in d.get("query", {}).get("pages", []):
                pages[p["title"]] = max(pages.get(p["title"], 0), _views(p))
            more = d.get("continue")
            if not more:
                break
        return pages
    # "Avengers" leads to a page called "Avenger", so what was typed counts as the name too
    names = {*spellings(re.sub(r" \(disambiguation\)$", "", title))[:1], *spellings(typed)[:1]}
    links = await every(generator="links", titles=title, gplnamespace=0, gpllimit="max", redirects=1)
    named = [t for t in links if names & {*spellings(re.sub(r" \(.*\)$", "", t))[:1]} and "disambiguation" not in t]
    # ponytail: one request holds 50 titles, so a name with more meanings than that loses the rest
    views = await every(titles="|".join(named[:50]), prop="pageviews", pvipdays=30) if named else {}
    return sorted(views, key=lambda t: -views[t])[:limit]


async def lookup(http: httpx.AsyncClient, topic: str, limit: int = 3) -> list[dict]:
    """Every likely meaning, most-read first. Empty when Wikipedia has no page for it."""
    topic = re.sub(r"[#<>\[\]|{}_\x00-\x1f]+", " ", topic).strip()[:120]
    if not topic:
        return []
    page = None
    for name in dict.fromkeys([topic, *spellings(topic)]):
        if page := await _page(http, name):
            break
    if not page:
        q = await _get(http, list="search", srsearch=topic, srlimit=5, srinfo="suggestion", srprop="")
        names = [q.get("searchinfo", {}).get("suggestion", "")] + [h["title"] for h in q.get("search", [])]
        want = spellings(topic)[:1]
        # Search always finds something. Only accept a title that is a plausible misspelling of the topic.
        close = [n for n in names if want and difflib.SequenceMatcher(None, want[0], (spellings(n) or [""])[0]).ratio() >= .85]
        page = await _page(http, close[0]) if close else None
    if not page:
        return []
    if not page["ambiguous"]:
        return [page] if page["qid"] else []
    found = [await _page(http, t) for t in await _meanings(http, page["title"], topic, limit)]
    return sorted([p for p in found if p and p["qid"] and not p["ambiguous"]], key=lambda p: -p["views"])


async def _demo():
    async with httpx.AsyncClient(timeout=20) as http:
        topics = ["octopus", "cow", "volcanoes", "the moon", "Mercury", "godzilla", "octpus", "asdkfjhqwe", "", "Sachin Tendulkar", "Avengers"]
        got = {t: await lookup(http, t) for t in topics}
    for t, ps in got.items():
        print(repr(t), [(p["title"], p["description"][:40], len(p["text"]), len(p["aliases"])) for p in ps])
    assert got["cow"][0]["title"] == "Cattle" and got["the moon"][0]["title"] == "Moon"
    assert got["octpus"][0]["title"] == "Octopus" and got["volcanoes"][0]["title"] == "Volcano"
    assert len(got["Mercury"]) > 1 and any("planet" in p["title"] for p in got["Mercury"])
    assert got["Avengers"][0]["title"] == "The Avengers (2012 film)"
    assert got["asdkfjhqwe"] == [] == got[""]
    print("wiki: all checks passed")


if __name__ == "__main__":
    asyncio.run(_demo())
