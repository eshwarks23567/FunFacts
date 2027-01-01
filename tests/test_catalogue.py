"""Run: python -m tests.test_catalogue  (needs `docker compose up -d db`; uses its own scratch database)."""
import asyncio
import json

import asyncpg

from app import agent, catalogue as c, llm, pipeline

BASE = "postgresql://postgres:local@127.0.0.1:5433/"


def vec(i, j=None, mix=0.0):
    v = [0.0] * 256
    v[i] = 1.0
    if j is not None:
        v[j] = mix
    return v


async def main():
    admin = await asyncpg.connect(BASE + "facts")
    await admin.execute("drop database if exists facts_test")
    await admin.execute("create database facts_test")
    await admin.close()
    db = await c.connect(BASE + "facts_test")
    await db.execute(c.SCHEMA)

    async def add(tid, text, v, age=6, caution=0, score=0.5):
        return await c.add_fact(db, tid, text, v, age, caution, score, {"quote": text}, {"true": True}, 0.0001)

    async def ask(topic, reader="r", age=12, strict=False, n=10, **kw):
        return json.loads(await c.fetch(db, topic, reader, age, strict, n, **kw))

    cattle = await c.save_topic(db, "Q830", "Cattle", "farm animal", {"cow": 1, "bull": .5})
    octo = await c.save_topic(db, "Q40152", "Octopus", "sea animal", {})
    volcano = await c.save_topic(db, "Q8072", "Volcano", "", {})
    planet = await c.save_topic(db, "Q308", "Mercury (planet)", "planet", {"mercury": 1})
    metal = await c.save_topic(db, "Q925", "Mercury (element)", "metal", {"mercury": .5})

    # Topic matching
    for text, want in [("cow", cattle), ("Cows", cattle), ("the octopus!", octo), ("octopuses", octo), ("octpus", octo),
                       ("ocotpus", octo), ("octopuss", octo), ("volcanoes", volcano), ("cattel", cattle), ("bulll", cattle), ("Mercury", planet)]:
        assert (await ask(text))["topic"]["id"] == want, text
    for text in ["cot", "bill", "zebra", "", "!!!", "' or 1=1 --", "x" * 120]:
        assert (await ask(text))["status"] == "preparing", text
    await db.execute("truncate seen, wanted_topics")

    # Repeats refused, also when two writers race
    first = await add(octo, "Octopuses have three hearts.", vec(0), score=.9)
    again = await add(octo, "An octopus has 3 hearts.", vec(0, 1, .1))
    assert not again["added"] and again["repeats"]["id"] == first["id"]
    race = await asyncio.gather(*[add(octo, "Octopus blood is blue.", vec(2), score=.8) for _ in range(5)])
    assert sum(r["added"] for r in race) == 1

    # Without a vector a fact is still stored once, and later facts with vectors are not compared with it
    assert (await add(volcano, "Lava glows.", None))["added"] and not (await add(volcano, "lava glows.", None))["added"]
    assert (await add(volcano, "Ash is rock.", vec(9)))["added"]

    # Filters and order
    await add(octo, "Hard fact.", vec(3), age=9, score=.95)
    await add(octo, "Scary fact.", vec(4), caution=1, score=.7)
    assert [f["text"] for f in (await ask("octopus", "young", age=6, strict=True))["facts"]] == \
        ["Octopuses have three hearts.", "Octopus blood is blue."]
    assert [f["text"].split()[0] for f in (await ask("octopus", "old"))["facts"]] == ["Hard", "Octopuses", "Octopus", "Scary"]
    assert (await ask("octopus", "old"))["status"] == "no_new_facts"

    # Never the same fact twice, even with simultaneous requests
    got = await asyncio.gather(*[ask("octopus", "racer", n=1) for _ in range(8)])
    ids = [f["id"] for r in got for f in r["facts"]]
    assert len(ids) == len(set(ids)) == 4, ids

    # Withdrawal: gone from the next fetch, reason kept, cannot return
    assert await c.withdraw(db, first["id"], "turned out wrong", "test")
    assert not await c.withdraw(db, first["id"], "again", "test")
    assert first["id"] not in [f["id"] for f in (await ask("octopus", "new"))["facts"]]
    a = await c.audit(db, first["id"])
    assert a["withdrawn_reason"] == "turned out wrong" and a["evidence"]["quote"] and a["cost_usd"] == 0.0001
    assert not (await add(octo, "Octopuses have three hearts.", vec(0)))["added"]

    # Ambiguity and unknown topics
    r = await ask("mercury")
    assert r["topic"]["id"] == planet and r["other_meanings"][0]["id"] == metal
    r = await ask("mercury", topic_id=metal)
    assert r["topic"]["id"] == metal and r["status"] == "preparing"  # known, but no facts yet
    assert (await ask("mercury", topic_id=octo))["status"] == "unknown_meaning"
    assert (await ask("zebra"))["status"] == (await ask("Zebra"))["status"] == "preparing"
    assert await db.fetchval("select asked from wanted_topics where name = 'zebra'") == 2

    # Two servers asked for one new page: one run, both get its result. A failed run frees the page at once.
    page = {"qid": "Q1", "title": "Quokka", "description": "", "views": 1, "aliases": [], "revision": 5}
    calls, looked, broken = [], [], False

    async def lookup(http, topic):
        looked.append(topic)
        return [dict(page)]

    async def run(http, topic, *a, **kw):
        calls.append(topic)
        await asyncio.sleep(.3)
        if broken:
            raise llm.ModelError("down")
        return {"topic": topic, "candidates": [], "steps": {}, "usd": 0.0}

    real_run, ask_topic = pipeline.run, ask
    pipeline.wiki.lookup, pipeline.run, pipeline.POLL = lookup, run, .05
    both = await asyncio.gather(*[pipeline.generate(db, None, "quokka", 9) for _ in range(2)])
    assert len(calls) == 1 and sorted(r.get("reused", False) for r in both) == [False, True]
    page["revision"], broken = 6, True
    assert (await pipeline.generate(db, None, "Quokkas", 9))["reused"] and len(looked) == 2  # under a day old: Wikipedia is not asked
    await db.execute("update runs set at = at - interval '2 days'")
    both = await asyncio.gather(*[pipeline.generate(db, None, "quokka", 9) for _ in range(2)], return_exceptions=True)
    assert all(isinstance(r, llm.ModelError) for r in both) and len(calls) == 3  # one run and its fallback
    broken = False
    assert (await pipeline.generate(db, None, "quokka", 9))["topic"] == "quokka" and len(calls) == 4

    # Fact of the day: gentle, the same all day, replaced when pulled, and not repeated the next day
    a, b = await c.today(db), await c.today(db)
    assert a["id"] == b["id"] and a["age_min"] == 6 and a["caution"] == 0
    await c.withdraw(db, a["id"], "wrong after all", "test")
    b = await c.today(db)
    assert b["id"] != a["id"]
    await db.execute("update daily set day = day - 1")
    assert (await c.today(db))["id"] not in (a["id"], b["id"])

    # A reader's fact: refused without real proof. The agent publishes or refuses it, and an adult decides when the agent is unsure or fails
    line = "Quokkas can climb small trees to reach their favourite leaves"
    page |= {"url": "u", "text": line + ", which few people know. " * 3}
    pipeline.run = real_run

    fun = 4

    async def ask(http, model, system, user):
        return [[1, "", fun, 6, 0, ""]], {"model": model, "calls": 1, "usd": .001, "seconds": 0, "input_tokens": 0, "output_tokens": 0}

    async def embed(http, texts):
        return [vec(7) for _ in texts], {"usd": 0, "seconds": 0, "input_tokens": 0, "output_tokens": 0}
    ruling = "ask_adult"

    async def verify(*_):
        if ruling == "crash":
            raise llm.ModelError("down")
        return {"verdict": ruling, "reason": "Because.", "steps": [], "model": "m", "usd": .001}
    llm.ask, llm.embed, agent.verify = ask, embed, verify
    link, send = "https://en.wikipedia.org/wiki/Quokka", lambda fact, link, quote, cap=9: pipeline.submit(db, None, fact, link, quote, cap)
    for bad in ("https://example.com/wiki/Quokka", "http://169.254.169.254/en.wikipedia.org/wiki/x", "https://en.wikipedia.org.evil.com/wiki/Quokka"):
        try:
            await send("Quokkas can climb trees.", bad, line)
            raise AssertionError(bad)
        except pipeline.BadSource:
            pass
    assert (await send("Quokkas can fly.", link, "Quokkas can fly over the tall mountains"))["rejected_for"] == "true"
    ruling = "refuse"
    s = await send("Quokkas can climb trees.", link, line)
    assert s["status"] == "refused" and s["reason"] == "Because." and await pipeline.waiting(db) == []
    ruling = "crash"
    s = await send("Quokkas can climb trees.", link, line)
    assert s["status"] == "waiting" and await pipeline.decide(db, s["id"], False)
    fun = 2  # dull: the reader still hears whether it is true, and it is never published
    ruling = "approve"
    s = await send("Quokkas can climb trees.", link, line)
    assert (s["status"], s["rejected_for"], s["checks"]["fun"], s["evidence"]["agent"]["verdict"]) == ("refused", "fun", 2, "approve")
    ruling = "refuse"
    assert (await send("Quokkas can climb trees.", link, line))["rejected_for"] == "true"
    assert await pipeline.waiting(db) == [] and (await ask_topic("quokka"))["facts"] == []
    fun = 4
    ruling = "ask_adult"
    s = await send("Quokkas can climb trees", link, line)  # the missing full stop is added, as the stored text below shows
    assert s["status"] == "waiting" and "_vec" not in s and [w["id"] for w in await pipeline.waiting(db)] == [s["id"]]
    assert (await ask_topic("quokka"))["facts"] == []
    done = await pipeline.decide(db, s["id"], True)
    assert done["status"] == "approved" and [f["text"] for f in (await ask_topic("quokka"))["facts"]] == ["Quokkas can climb trees."]
    assert (await c.audit(db, done["fact_id"]))["evidence"]["models"]["drafter"] == "a reader"
    assert await pipeline.decide(db, s["id"], True) is None and await pipeline.waiting(db) == []
    assert (await send("Quokkas climb trees.", link, line))["rejected_for"] == "new"
    ruling = "approve"
    async def embed(http, texts):
        return [vec(8) for _ in texts], {"usd": 0, "seconds": 0, "input_tokens": 0, "output_tokens": 0}
    llm.embed = embed
    assert (await send("Quokkas eat leaves from trees.", link, line))["status"] == "approved"
    assert [f["text"] for f in (await ask_topic("quokka", "other"))["facts"]] == ["Quokkas can climb trees.", "Quokkas eat leaves from trees."]
    try:
        await send("Quokkas can climb trees.", link, line, 3)
        raise AssertionError("over the cap")
    except pipeline.OverLimit:
        pass
    await db.close()
    print("catalogue: all checks passed")


asyncio.run(main())
