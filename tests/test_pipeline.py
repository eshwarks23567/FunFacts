"""Run: python -m tests.test_pipeline  (no network, no key: the models are faked)."""
import asyncio

from app import llm, pipeline

PAGE = {"qid": "Q1", "title": "Octopus", "description": "sea animal", "url": "u", "revision": 1, "views": 1, "aliases": [], "ambiguous": False,
        "text": "Octopuses have three hearts and blue blood in their bodies. " * 3 + "\nThe octopus can squeeze through very small gaps in rocks. " * 2}
Q = "Octopuses have three hearts and blue blood"
GOOD = {"true": True, "safe": True, "clear": True, "neutral": True, "fun": 4, "age": 6, "caution": 0, "why": ""}


def drafts(n):
    return [{"fact": f"An octopus fact{'!' if i % 2 else '.'}"[:-1] + " " + "abcdefghijklmnopqrst"[i] * 3 + ".", "quote": Q} for i in range(n)]


async def run(facts, votes, vectors=None):
    async def ask(http, model, system, user):
        bad = lambda v: next((w for w, n in pipeline.PROBLEMS.items() if v[n] is not True), "")
        rows = [[v["id"], bad(v), v["fun"], v["age"], v["caution"], v["why"] or bad(v)] for v in votes]
        return (facts if system == pipeline.DRAFT else rows), {"model": model, "calls": 1, "usd": .001, "seconds": 0, "input_tokens": 0, "output_tokens": 0}

    async def embed(http, texts):
        return vectors or [[float(i == j) for j in range(len(texts))] for i in range(len(texts))], {"usd": 0, "seconds": 0, "input_tokens": 0, "output_tokens": 0}
    llm.ask, llm.embed = ask, embed
    return await pipeline.run(None, "octopus", page=PAGE)


def reasons(r):
    return [c["rejected_for"] for c in r["candidates"]]


async def main():
    # Every failing or missing verdict rejects the fact
    bad = [{"true": False}, {"safe": False}, {"clear": False}, {"neutral": False}, {"fun": 2}, {"age": 13}, {"true": "yes"}, {"caution": None}]
    r = await run(drafts(10), [GOOD | {"id": 1}] + [GOOD | b | {"id": i} for i, b in enumerate(bad, 2)])  # id 10 has no verdict
    assert reasons(r) == [None, "true", "safe", "clear", "neutral", "fun", "fits_age", "true", "true", "true"], reasons(r)
    assert r["candidates"][0]["cost_usd"] == .002 and r["usd"] == .002  # one kept fact carries the whole run

    # Never more than 10, best first, and the cost shares add up
    r = await run(drafts(14), [GOOD | {"id": i, "fun": 5 if i == 9 else 4} for i in range(1, 15)])
    kept = [c for c in r["candidates"] if c["kept"]]
    assert len(kept) == 10 and kept[0]["checks"]["fun"] == 5 and [c["rank"] for c in kept] == list(range(1, 11))
    assert reasons(r).count("limit") == 4 and abs(sum(c["cost_usd"] for c in kept) - r["usd"]) < 1e-6

    # A repeat inside the batch, no drafts, and drafts that all fail the free checks
    assert reasons(await run(drafts(2), [GOOD | {"id": 1}], [[1., 0.], [1., 0.]])) == [None, "new"]
    assert (await run([], []))["candidates"] == []
    r = await run([{"fact": "They have three.", "quote": Q}, {"fact": None}], [])
    assert reasons(r) == ["clear", "clear"] and "judge" not in r["steps"]

    # Embeddings over their limit: a model finds repeats, of an earlier fact or a stored one. Nonsense pairs are ignored
    async def ask(http, model, system, user):
        used = {"model": model, "calls": 1, "usd": .001, "seconds": 0, "input_tokens": 0, "output_tokens": 0}
        if system == pipeline.REPEATS:
            return [[2, 1], [4, 3], [3, 9], "x", [1, 1]], used  # 1 is the stored fact, 2 to 4 are the new ones
        return (drafts(3) if system == pipeline.DRAFT else [[i, "", 4, 6, 0, ""] for i in (1, 2, 3)]), used

    async def no_embed(http, texts):
        raise llm.ModelError("429 per day")
    llm.ask, llm.embed = ask, no_embed
    r = await pipeline.run(None, "octopus", page=PAGE, known=["Stored fact."])
    assert reasons(r) == [None, "new", "new"] and r["candidates"][1]["reason"] == "Too close to: Stored fact.", r["candidates"]
    assert r["candidates"][0]["_vec"] is None and r["usd"] == .003

    # Malformed judge rows are never a pass
    for row in (None, {}, [], [1], [1, None, 4, 6, 0], [1, "yes", 4, 6, 0, ""], [1, "", 4, 6], [1, "untrue", 4, 6, 0, ""]):
        assert pipeline.read_vote(row) is None, row
    assert pipeline.verdict(pipeline.read_vote([1, "", 4, 6, 0, ""])) is None and pipeline.verdict(pipeline.read_vote([1, "unsafe", 4, 6, 0, "x"])) == ("safe", "x")
    assert pipeline.verdict(pipeline.read_vote([1, "", "4", 6, 0, ""]))[0] == "true"

    # A judge that misreads the format is asked again, and both calls are charged
    replies = [[[1, "untrue", 4, 6, 0, ""], [2, "untrue", 4, 6, 0, ""]], [[1, "", 4, 6, 0, ""], [2, "unsafe", 4, 6, 0, "Gory"]]]

    async def twice(*_):
        return replies.pop(0), {"model": "m", "calls": 1, "usd": .001}
    llm.ask = twice
    votes, used = await pipeline.judge_facts(None, "m", PAGE, [{"fact": "a", "context": ""}, {"fact": "b", "context": ""}])
    assert [pipeline.verdict(v) for v in votes] == [None, ("safe", "Gory")] and used == {"model": "m", "calls": 2, "usd": .002}

    # The excerpt is stable and within its limit
    text = "\n".join(f"Paragraph {i} " + "x" * 200 for i in range(500))
    assert pipeline.excerpt(text) == pipeline.excerpt(text) and 12_000 < len(pipeline.excerpt(text)) <= 17_000
    assert llm.read_json('<thought>[1]</thought>```json\n[{"a": 1}]\n```') == [{"a": 1}]
    print("pipeline: all checks passed")


asyncio.run(main())
