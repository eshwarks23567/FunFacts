"""Topic in, checked facts out. Evidence first: every candidate must quote the source page.

Wikipedia page -> drafter model -> checks in code -> repeats removed -> judge model -> ranked, at most 10 kept.
Run one topic: python -m app.pipeline octopus"""
import asyncio
import json
import os
import re
import sys
from urllib.parse import unquote

import httpx

from . import agent, catalogue, gates, llm, wiki

DRAFTER = os.getenv("DRAFTER") or "gemma-4-26b-a4b-it"
JUDGE = os.getenv("JUDGE") or "gemini-3.5-flash-lite"
FAST = "gemini-3.1-flash-lite"  # drafts when somebody is waiting: about 2 s instead of 15, at twice the cost
NO_SOURCE = {"status": "no_source", "message": "Wikipedia has no page for this topic, so nothing can be checked."}
KEEP, DRAFTS, MIN_FUN, EVIDENCE_CHARS = 10, 16, 3, 16_000

DRAFT = f"""You write fun facts for children aged 6 to 12, using only the article you are given.
Return a JSON list of up to {DRAFTS} objects: {{"fact": "...", "quote": "..."}}

Each fact:
- is one sentence of at most 140 characters, in words a 6 to 12 year old knows
- names its subject, and makes sense on its own. Never start with It, They, He, She or This
- would make a child say "no way!" and tell a friend. Skip definitions, dates and dull statistics
- says exactly what the quote says. Keep "some", "about" and "up to". Never add a number, reason or comparison of your own
- has nothing sexual, gory or cruel, nothing about drugs, alcohol or self-harm, and no politics
- never makes something dangerous sound fun to try
- gives a belief as a belief: "Many Hindus believe...". For anything made up, says so in every fact: "In the films, Godzilla..."
- for a living person, covers only their public work and achievements

Each quote is copied word for word from the article, 20 to 300 characters, and proves the whole fact.
Every fact must be about a different thing. Fewer good facts beat many weak ones. Return [] if there are none."""

VERDICT = """You are the strict last check on facts for children aged 6 to 12. You get facts, each with the source text around its quote.
Return only a JSON list with one short row per fact, in order: [id, "problem", fun, age, caution, "why"]
Example: [[1,"",4,6,0,""],[2,"untrue",3,6,0,"Only one species does this"]]

"problem" is "" when the fact passes every check, which is the usual case. Otherwise it is one of these words, for the worst problem:
untrue: a true fact is one where the source supports every part of the fact, with the same scope (some is not all, one species is not every species), and nothing you know makes it a myth, outdated or misleading. If unsure, it is untrue.
unsafe: a safe fact has nothing sexual, gory, cruel, or about self-harm, drugs or alcohol, and nothing dangerous made to sound fun to try. "Some mushrooms are poisonous to eat" is safe.
unclear: a clear fact is one sentence that names its subject and makes sense to someone who has not been told the topic.
biased: a neutral fact gives beliefs as what people believe. Anything that happens inside a story must say so in the fact itself: "In the films, Godzilla breathes a beam" is fine, "Godzilla breathes a beam" is biased. No politics. For a living person, nothing private or disputed.

fun: 1 to 5. 1 = everyone knows it ("A cat is a mammal"). 3 = a child would repeat it to a friend. 5 = astonishing ("Wombats make cube-shaped poo").
age: 6 if a 6 year old understands it on first reading, 9 if it needs a 9 year old, 13 if it is too hard for a 12 year old.
caution: 1 if it mentions danger, death, disease or fighting, otherwise 0.
why: "" if everything passes and fun is 3 or more. Otherwise what is wrong, in at most 12 words."""


def excerpt(text: str, limit: int = EVIDENCE_CHARS) -> str:
    """The introduction, then paragraphs spread evenly over the rest. The same page always gives the same excerpt."""
    paras = [p.strip() for p in text.split("\n") if len(p.strip()) > 80]
    out, size = [], 0
    while paras and size < limit // 4:
        out.append(paras.pop(0))
        size += len(out[-1])
    total = sum(map(len, paras))
    step = max(1.0, total / max(1, limit - size))
    i = 0.0
    while int(i) < len(paras) and size + len(paras[int(i)]) <= limit:
        out.append(paras[int(i)])
        size += len(out[-1])
        i += step
    return "\n".join(out)


def verdict(v: dict | None) -> tuple[str, str] | None:
    """The first check the judge failed. A missing or malformed answer counts as a failure."""
    if v is None:
        return "true", "The judge gave no verdict"
    why = str(v.get("why", ""))[:200]
    for check in ("true", "safe", "clear", "neutral"):
        if v.get(check) is not True:
            return check, why or "Failed the judge"
    if v.get("age") not in (6, 9):
        return "fits_age", why or "Too hard for a 12 year old"
    if v.get("caution") not in (0, 1) or not isinstance(v.get("fun"), (int, float)):
        return "true", "The judge's answer was incomplete"
    if v["fun"] < MIN_FUN:
        return "fun", f"Fun score {v['fun']} of 5. {why}"
    return None


PROBLEMS = {"untrue": "true", "unsafe": "safe", "unclear": "clear", "biased": "neutral"}


def read_vote(row) -> dict | None:
    """One judge row as named checks. Anything malformed is None, which rejects the fact."""
    if not isinstance(row, list) or len(row) < 5 or row[1] not in ("", *PROBLEMS):
        return None
    why = str(row[5]).strip() if len(row) > 5 else ""
    if row[1] and not why:  # a problem it cannot name means the judge misread the format
        return None
    return {check: word != row[1] for word, check in PROBLEMS.items()} | {
            "fun": row[2], "age": row[3], "caution": row[4], "why": why}


async def judge_facts(http, model: str, page: dict, items: list[dict]) -> tuple[list[dict | None], dict]:
    """A verdict for each {"fact", "context"}, in order, and what it cost."""
    text = "\n\n".join(f"{i}. FACT: {c['fact']}\nSOURCE: ...{c['context']}..." for i, c in enumerate(items, 1))
    total, votes = None, []
    for again in ("", "\n\nEvery row needs all six values. Name a problem only if there is one, and then say why."):
        rows, used = await llm.ask(http, model, VERDICT, f"Topic: {page['title']} ({page['description']})\n\n{text}{again}")
        total = used if total is None else {k: used[k] if k == "model" else total[k] + used[k] for k in used}
        by_id = {r[0]: read_vote(r) for r in rows if isinstance(r, list) and r and isinstance(r[0], int)}
        votes = [v or by_id.get(i) for i, v in enumerate(votes or [None] * len(items), 1)]
        if votes.count(None) * 5 <= len(votes):  # one stray row is just a rejection, many mean a bad reply
            break
    return votes, total


REPEATS = """You get a numbered list of facts about one topic. Find facts that repeat an earlier one: a child who knew the earlier fact would learn nothing new from the later one.
Different wording, order or detail level is still a repeat. Facts about the same subject that tell different things are not repeats.
Return only a JSON list with one row for every new fact, in order: [its number, the number of the earlier fact it repeats, or 0 if it is new].
Compare each one with every earlier fact, not only the one just before it."""


async def find_repeats(http, model: str, facts: list[str], known: list[str] = ()) -> tuple[dict[int, str], dict]:
    """Backup for the embeddings: {position in facts: the earlier or already stored fact it repeats}."""
    every = [*known, *facts]
    pairs, used = await llm.ask(http, model, REPEATS, "\n".join(f"{i}. {f}" for i, f in enumerate(every, 1)) + f"\n\nNew facts: {len(known) + 1} to {len(every)}.")
    good = [p for p in pairs if isinstance(p, list) and len(p) == 2 and all(isinstance(x, int) for x in p) and 1 <= p[1] < p[0] <= len(every)]
    return {a - 1 - len(known): every[b - 1] for a, b in good if a > len(known)}, used


async def compare(http, model: str, facts: list[str], known: list[str]) -> tuple[list, dict[int, str], dict]:
    """Vectors for the facts, or, when the embedding service is over its limit, the repeats a model finds."""
    try:
        vecs, used = await llm.embed(http, facts)
        return vecs, {}, used
    except llm.ModelError as e:
        print("no embeddings, so a model looks for repeats:", repr(e)[:120], flush=True)
        # ponytail: these facts are stored without a vector, so a later run with vectors cannot compare against them
        found, used = await find_repeats(http, model, facts, known)
        return [None] * len(facts), found, used


async def run(http, topic: str, drafter: str = DRAFTER, judge: str = JUDGE, page: dict | None = None,
              drafted: tuple[list, dict] | None = None, known: list[str] = ()) -> dict:
    pages = [page] if page else await wiki.lookup(http, topic)
    out = {"topic": topic, "status": "ok", "drafter": drafter, "judge": judge, "candidates": [], "steps": {}, "usd": 0.0}
    if not pages:
        return out | NO_SOURCE
    page = pages[0]
    out["page"] = {k: page[k] for k in ("qid", "title", "description", "url", "revision")}
    out["other_meanings"] = [p["title"] for p in pages[1:]]
    out["_pages"] = pages
    article = excerpt(page["text"])

    drafts, out["steps"]["draft"] = drafted or await llm.ask(http, drafter, DRAFT, f"Topic: {page['title']} ({page['description']})\n\nArticle:\n{article}")
    drafts = [d for d in drafts if isinstance(d, dict)]
    cands = []
    for d in drafts[:DRAFTS * 2]:
        fact, quote = str(d.get("fact") or "").strip(), str(d.get("quote") or "").strip()
        failed = gates.check(fact, quote, page["text"])
        cands.append({"fact": fact, "quote": quote, "context": gates.find_quote(quote, page["text"]), "failed": failed, "verdict": None})
    alive = [c for c in cands if not c["failed"]]

    if alive:
        # Side by side, which saves a second. The few repeats get judged for nothing.
        (vecs, repeats, out["steps"]["embed"]), (votes, out["steps"]["judge"]) = await asyncio.gather(
            compare(http, judge, [c["fact"] for c in alive], known), judge_facts(http, judge, page, alive))
        for i, c in enumerate(alive):
            c["vec"] = vecs[i]
            if i in repeats:
                c["failed"] = "new", f"Too close to: {repeats[i]}"
            for other in alive[:i] if vecs[i] else []:
                if not other["failed"] and sum(a * b for a, b in zip(c["vec"], other["vec"])) >= catalogue.SAME_FACT:
                    c["failed"] = "new", f"Too close to: {other['fact']}"
                    break
        for c, v in zip(alive, votes):
            c["verdict"], c["failed"] = v, verdict(v) if v and not v["true"] else c["failed"] or verdict(v)  # a false fact is called false, even when it is also a repeat

    good = sorted((c for c in cands if not c["failed"]), key=lambda c: (-c["verdict"]["fun"], c["verdict"]["age"], len(c["fact"]), c["fact"]))
    for c in good[KEEP:]:
        c["failed"] = "limit", f"Passed every check, but {KEEP} better facts were found"
    good = good[:KEEP]
    out["usd"] = sum(s["usd"] for s in out["steps"].values())
    share = out["usd"] / max(1, len(good))
    for c in good + [c for c in cands if c["failed"]]:
        kept = not c["failed"]
        out["candidates"].append({
            "topic": topic, "about": page["title"], "fact": c["fact"], "kept": kept, "rank": good.index(c) + 1 if kept else None,
            "rejected_for": None if kept else c["failed"][0], "reason": None if kept else c["failed"][1],
            "checks": c["verdict"],
            "evidence": {"quote": c["quote"], "quote_found": c["context"] is not None, "context": c["context"], "source": page["url"],
                         "revision": page["revision"], "licence": "Wikipedia, CC BY-SA 4.0"},
            "models": {"drafter": drafter, "judge": judge},
            "cost_usd": round(share, 9) if kept else 0.0,  # a kept fact carries its share of the whole run, rejects included
            "_vec": c.get("vec")})
    return out


async def store(db, result: dict) -> dict:
    """Put kept facts in the catalogue. A fact it already holds becomes a rejection."""
    pages = result.pop("_pages", [])
    views = sum(p["views"] for p in pages) or 1
    ids = [await catalogue.save_topic(db, p["qid"], p["title"], p["description"],
                                      {**dict.fromkeys(p["aliases"], .5), result["topic"]: p["views"] / views}) for p in pages]
    for c in result["candidates"]:
        vec = c.pop("_vec", None)
        if c["kept"]:
            v = c["checks"]
            r = await catalogue.add_fact(db, ids[0], c["fact"], vec, v["age"], v["caution"], v["fun"] / 5 - c["rank"] / 1000,
                                         c["evidence"] | {"models": c["models"]}, v, c["cost_usd"])
            if r["added"]:
                c["id"] = r["id"]
            else:
                c |= {"kept": False, "rank": None, "rejected_for": "new", "reason": f"Already stored as: {r['repeats']['text']}"}
    return result


class OverLimit(RuntimeError):
    pass


POLL = 1.5


async def _wait_for(db, rid: int) -> dict:
    """Another server is already on this page. Share its result instead of paying twice."""
    for _ in range(80):
        row = await db.fetchrow("select result, models from runs where id = $1", rid)
        if row["result"]:
            return json.loads(row["result"]) | {"reused": True}
        if row["models"] == "failed":
            break
        await asyncio.sleep(POLL)
    raise llm.ModelError("the run already under way did not finish")


async def generate(db, http, topic: str, daily_cap: int) -> dict:
    """What the API calls: reuse a run on the same page, or run, store and remember it."""
    # ponytail: a run under a day old is reused without asking Wikipedia whether the page changed
    if saved := await db.fetchval("""select result from runs where result is not null and at > now() - interval '1 day' and qid = (
            select t.qid from aliases a join topics t on t.id = a.topic_id where a.alias = any($1::text[])
            order by array_position($1::text[], a.alias), a.weight desc, t.id limit 1)
            order by id desc limit 1""", catalogue.spellings(topic)):
        return json.loads(saved) | {"reused": True}
    pages = await wiki.lookup(http, topic)
    if not pages:
        await db.execute("update wanted_topics set status = 'no_source' where name = $1", (catalogue.spellings(topic) or [""])[0])
        return {"topic": topic, "candidates": [], "steps": {}, "usd": 0.0, **NO_SOURCE}
    old = await db.fetchval("""select result from runs where qid = $1 and revision = $2 and result is not null
        order by id desc limit 1""", pages[0]["qid"], pages[0]["revision"])
    if old:
        return json.loads(old) | {"reused": True}
    async with db.acquire() as c, c.transaction():
        await c.execute("select pg_advisory_xact_lock(42)")  # count and claim together, so a burst cannot pass the cap
        busy = await c.fetchval("""select id from runs where qid = $1 and revision = $2 and models <> 'failed'
            and at > now() - interval '3 minutes' order by id desc limit 1""", pages[0]["qid"], pages[0]["revision"])
        if not busy and await c.fetchval("select count(*) from runs where at > now() - interval '1 day'") >= daily_cap:
            raise OverLimit
        rid = busy or await c.fetchval("insert into runs (qid, revision, models) values ($1, $2, $3) returning id",
                                       pages[0]["qid"], pages[0]["revision"], f"{FAST} + {JUDGE}")
    if busy:
        return await _wait_for(db, busy)
    known = [r["text"] for r in await db.fetch("select f.text from facts f join topics t on t.id = f.topic_id where t.qid = $1", pages[0]["qid"])]
    try:
        try:
            result = await asyncio.wait_for(run(http, topic, FAST, page=pages[0], known=known), 25)
        except (llm.ModelError, TimeoutError) as e:
            print("using the slower drafter:", repr(e)[:200], flush=True)
            result = await run(http, topic, DRAFTER, page=pages[0], known=known)
            await db.execute("update runs set models = $2 where id = $1", rid, f"{DRAFTER} + {JUDGE}")
        result["_pages"], result["other_meanings"] = pages, [p["title"] for p in pages[1:]]
        result = await store(db, result)
    except Exception:
        await db.execute("update runs set models = 'failed' where id = $1", rid)  # so the next request may try at once
        raise
    await db.execute("update runs set result = $2::text::jsonb where id = $1", rid, json.dumps(result))
    await db.execute("update wanted_topics set status = 'done' where name = $1", (catalogue.spellings(topic) or [""])[0])
    return result


WIKI_LINK = re.compile(r"https?://en\.(?:m\.)?wikipedia\.org/wiki/([^?#\s]+)")


class BadSource(RuntimeError):
    pass


async def submit(db, http, fact: str, source: str, quote: str, daily_cap: int) -> dict:
    """A reader's own fact and its proof go through the same checks as ours, then an agent decides. It publishes, refuses, or leaves it to an adult."""
    # Only Wikipedia: anyone can put up a page that "proves" anything, and fetching any address given would be unsafe
    if not (link := WIKI_LINK.match(source.strip())):
        raise BadSource("The link must be a page on en.wikipedia.org.")
    if fact[-1:].isalnum():
        fact += "."  # children leave it off, and that is no reason to refuse a fact
    async with db.acquire() as c, c.transaction():
        await c.execute("select pg_advisory_xact_lock(43)")
        if await c.fetchval("select count(*) from submissions where at > now() - interval '1 day'") >= daily_cap:
            raise OverLimit
        sid = await c.fetchval("insert into submissions (fact) values ($1) returning id", fact)
    pages = await wiki.lookup(http, unquote(link[1]).replace("_", " "))
    if not pages:
        await db.execute("update submissions set status = 'refused' where id = $1", sid)
        raise BadSource("Wikipedia has no page at that link.")
    page = next((p for p in pages if gates.find_quote(quote, p["text"])), pages[0])
    tid = await db.fetchval("select id from topics where qid = $1", page["qid"])
    known = [r["text"] for r in await db.fetch("select text from facts where topic_id = $1", tid)]
    none = {"model": "a reader", "calls": 0, "input_tokens": 0, "output_tokens": 0, "seconds": 0, "usd": 0}
    result = await run(http, page["title"], "a reader", page=page, drafted=([{"fact": fact, "quote": quote}], none), known=known)
    c = result["candidates"][0]
    if c["kept"] and tid and (near := await catalogue.repeat_of(db, tid, fact, c["_vec"])):
        c |= {"kept": False, "rank": None, "rejected_for": "new", "reason": f"Already stored as: {near['text']}"}
    c["evidence"]["models"] = c["models"]
    result["_pages"] = [{k: v for k, v in page.items() if k != "text"}]
    if c["rejected_for"] in (None, "fits_age", "fun"):  # a reader is told whether the fact is true even when it is too dull to publish
        try:
            ruling = await asyncio.wait_for(agent.verify(http, fact, quote, page), 45)
        except (llm.ModelError, httpx.HTTPError, TimeoutError, RuntimeError, KeyError) as e:
            print("agent failed:", repr(e)[:300], flush=True)
            ruling = {"verdict": "ask_adult", "reason": "The checking agent could not finish.", "steps": [], "model": agent.AGENT, "usd": 0.0}
        c["evidence"]["agent"] = ruling
        c["cost_usd"] += ruling["usd"]
        if ruling["verdict"] == "refuse":
            c |= {"kept": False, "rank": None, "rejected_for": "true", "reason": ruling["reason"]}
    status = "waiting" if c["kept"] else "refused"
    await db.execute("update submissions set status = $2, result = $3::text::jsonb where id = $1", sid, status, json.dumps(result))
    if c["kept"] and ruling["verdict"] == "approve":
        done = await decide(db, sid, True)
        status = done["status"]
        if status == "declined":
            c |= {"rejected_for": "new", "reason": done["reason"]}
    return {"id": sid, "status": status, "about": page["title"], **{k: c[k] for k in ("fact", "rejected_for", "reason", "checks", "evidence")}}


async def waiting(db) -> list[dict]:
    rows = await db.fetch("select id, result from submissions where status = 'waiting' order by id limit 50")
    return [{"id": r["id"], **{k: c[k] for k in ("fact", "about", "checks", "evidence")}} for r in rows for c in json.loads(r["result"])["candidates"]]


async def decide(db, sid: int, approve: bool) -> dict | None:
    """A grown-up's answer. Approving stores the fact like any other, with its evidence."""
    async with db.acquire() as c, c.transaction():
        got = await c.fetchval("select result from submissions where id = $1 and status = 'waiting' for update", sid)
        if not got:
            return None
        stored = (await store(db, json.loads(got)))["candidates"][0] if approve else {}
        status = "approved" if stored.get("id") else "declined"  # it may have become a repeat while it waited
        await c.execute("update submissions set status = $2 where id = $1", sid, status)
    return {"id": sid, "status": status, "fact_id": stored.get("id"), "reason": stored.get("reason")}


def public(result: dict) -> dict:
    result.pop("_pages", None)
    for c in result["candidates"]:
        c.pop("_vec", None)
    return result


async def _main(topics: list[str]):
    async with httpx.AsyncClient() as http:
        for r in await asyncio.gather(*[run(http, t) for t in topics], return_exceptions=True):
            if isinstance(r, Exception):
                print("FAILED", repr(r)[:300])
                continue
            r = public(r)
            kept = [c for c in r["candidates"] if c["kept"]]
            print(f"\n## {r['topic']} -> {r.get('page', {}).get('title')} | {r['status']} | kept {len(kept)} of {len(r['candidates'])} | ${r['usd']:.5f} | "
                  + ", ".join(f"{k} {s['seconds']}s {s['input_tokens']}+{s['output_tokens']}tok" for k, s in r["steps"].items()))
            for c in r["candidates"]:
                print(f"  {c['rank']:>2}. {c['fact']}" if c["kept"] else f"   x [{c['rejected_for']}] {c['fact']}  -- {c['reason']}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf8")
    asyncio.run(_main(sys.argv[1:] or ["octopus"]))
