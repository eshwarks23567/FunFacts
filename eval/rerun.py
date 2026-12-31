"""Does a rerun give a comparable result? Runs three topics twice from scratch and compares the kept facts. Run: python -m eval.rerun"""
import asyncio

import httpx

from app import catalogue, llm, pipeline
from eval import vectors  # noqa: F401
from eval.pages import load


async def main():
    pages, dot = load(), lambda a, b: sum(x * y for x, y in zip(a, b))
    async with httpx.AsyncClient() as http:
        async def one(topic):
            a, b = [[c["fact"] for c in (await pipeline.run(http, topic, pipeline.FALLBACK, page=pages[topic]))["candidates"] if c["kept"]] for _ in range(2)]
            va, vb = (await llm.embed(http, a))[0], (await llm.embed(http, b))[0]
            same = sum(any(dot(x, y) >= catalogue.SAME_FACT for y in va) for x in vb)
            print(f"{topic}: kept {len(a)} then {len(b)}; {same} of {len(b)} facts in the second run were also in the first, {len(set(a) & set(b))} word for word")
        await asyncio.gather(*[one(t) for t in ("octopus", "Mercury", "Ganesha")])


asyncio.run(main())
