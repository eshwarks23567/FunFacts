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
    """Each topic's drafted facts, then the reworded copies of its test facts, which the model should pair with the right originals."""
    xs = json.loads((Path(__file__).parent / "judgeset.json").read_text(encoding="utf8"))
    caught = total = refused = fresh = 0
    async with httpx.AsyncClient() as http:
        async def one(r):
            mine = [x for x in xs if x["topic"] == r["topic"]]
            facts = [c["fact"] for c in r["candidates"] if c["fact"] not in {x["fact"] for x in mine}]
            known = [x["fact"] for x in random.Random(5).sample(mine, len(mine))]  # shuffled, or the order gives the pairs away
            a, _ = await pipeline.find_repeats(http, pipeline.JUDGE, [x["reworded"] for x in mine], known)
            b, used = await pipeline.find_repeats(http, pipeline.JUDGE, facts)
            a = {i: t for i, t in a.items() if t == mine[i]["fact"]}
            print(r["topic"], f"{len(a)}/{len(mine)} caught, {len(b)} of {len(facts)} different facts refused, {used['seconds']} s, ${used['usd']:.6f}", *[f"\n    {facts[i]} / {t}" for i, t in b.items()], flush=True)
            return len(a), len(mine), len(b), len(facts)
        got = await asyncio.gather(*[one(r) for r in rows() if r["drafter"] == pipeline.DRAFTER], return_exceptions=True)
    print(*[repr(g)[:200] for g in got if isinstance(g, Exception)], sep="\n")
    caught, total, refused, fresh = map(sum, zip(*[g for g in got if not isinstance(g, Exception)]))
    print(f"{caught} of {total} reworded repeats caught, {refused} of {fresh} different facts refused")


asyncio.run(by_model() if "--model" in sys.argv else main())
