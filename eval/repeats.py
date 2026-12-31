"""Choose the repeat cut-off: reworded pairs must score above it, different facts below it. Run: python -m eval.repeats
Measure the backup that asks a model instead: python -m eval.repeats --model
"Different" means two facts one model drafted together, when it was told to make every fact about a different thing."""
import asyncio
import json
import random
import sys
from itertools import combinations
from pathlib import Path

import httpx

from app import llm, pipeline
from eval import vectors  # noqa: F401
from eval.drafters import rows


async def main():
    xs = json.loads((Path(__file__).parent / "judgeset.json").read_text(encoding="utf8"))
    async with httpx.AsyncClient() as http:
        runs = [r for r in rows() if r["drafter"] in ("gemma-4-26b-a4b-it",)]
        drafted = [(k, c["fact"]) for k, r in enumerate(runs) for c in r["candidates"]]
        texts = [x["fact"] for x in xs] + [x["reworded"] for x in xs] + [f for _, f in drafted]
        vecs = (await llm.embed(http, texts))[0]
    n, dot = len(xs), lambda a, b: sum(p * q for p, q in zip(a, b))
    same = sorted((dot(vecs[i], vecs[n + i]), xs[i]["fact"], xs[i]["reworded"]) for i in range(n))
    other = sorted(((dot(vecs[2 * n + i], vecs[2 * n + j]), a[1], b[1]) for (i, a), (j, b) in combinations(enumerate(drafted), 2) if a[0] == b[0]), reverse=True)
    print(f"{len(same)} reworded pairs, {len(other)} pairs drafted together as different facts")
    print("| Cut-off | Repeats caught | New facts wrongly refused |\n|---|---|---|")
    for c in [x / 100 for x in range(70, 97, 2)]:
        print(f"| {c:.2f} | {sum(s[0] >= c for s in same) / len(same):.0%} | {sum(o[0] >= c for o in other)} of {len(other)} |")
    print("Hardest repeats:", *[f"\n  {s:.3f} {a} / {b}" for s, a, b in same[:6]])
    print("Closest different facts:", *[f"\n  {s:.3f} {a} / {b}" for s, a, b in other[:12]])


async def by_model():
    """Stored: a topic's test facts. New: their reworded copies mixed with facts about other things, all shuffled so the order gives nothing away."""
    xs = json.loads((Path(__file__).parent / "judgeset.json").read_text(encoding="utf8"))
    async with httpx.AsyncClient() as http:
        async def one(r):
            mine, rnd = [x for x in xs if x["topic"] == r["topic"]], random.Random(5)
            known = {x["fact"] for x in mine}
            new = [(x["reworded"], x["fact"]) for x in mine] + [(c["fact"], None) for c in r["candidates"] if c["fact"] not in known]
            rnd.shuffle(new)
            found, used = await pipeline.find_repeats(http, pipeline.JUDGE, [f for f, _ in new], rnd.sample(sorted(known), len(known)))
            miss = [(f, of) for i, (f, of) in enumerate(new) if of and i not in found]
            also = [(f, found[i]) for i, (f, of) in enumerate(new) if not of and found.get(i) in known]  # another model had written the same fact
            wrong = [(f, found[i]) for i, (f, of) in enumerate(new) if not of and i in found and found[i] not in known]
            print(r["topic"], f"{used['seconds']} s, ${used['usd']:.6f}", *[f"\n    missed: {f} / {o}" for f, o in miss], *[f"\n    matches a stored fact: {f} / {o}" for f, o in also], *[f"\n    refused: {f} / {o}" for f, o in wrong], flush=True)
            return len(mine), len(miss), len(new) - len(mine), len(also), len(wrong)
        got = await asyncio.gather(*[one(r) for r in rows() if r["drafter"] == pipeline.DRAFTER])
    n, miss, fresh, also, wrong = map(sum, zip(*got))
    print(f"{n - miss} of {n} reworded repeats caught, {wrong} of {fresh} facts drafted together refused, {also} more matched a stored fact")


asyncio.run(by_model() if "--model" in sys.argv else main())
