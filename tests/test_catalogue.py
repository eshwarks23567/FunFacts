"""Run: python -m tests.test_catalogue  (needs `docker compose up -d db`; uses its own scratch database)."""
import asyncio
import json

import asyncpg

from app import catalogue as c, llm, pipeline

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
    await db.close()
    print("catalogue: all checks passed")


asyncio.run(main())
