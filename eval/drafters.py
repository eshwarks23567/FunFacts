"""Benchmark drafting models: same pages, same judge. Safe to stop and rerun; finished work is kept.
Run: python -m eval.drafters [model ...]      Report only: python -m eval.drafters --report
Score saved drafts again after changing the checks or the judge: python -m eval.drafters --rejudge"""
import asyncio
import json
import statistics as st
import sys
from collections import Counter, defaultdict
from pathlib import Path

import httpx

from app import llm, pipeline
from eval import vectors  # noqa: F401
from eval.pages import load

OUT = Path(__file__).parent / "drafters.jsonl"
JUDGE = pipeline.JUDGE  # one judge for every drafter
MODELS = ["gemini-3.1-flash-lite", "gemini-3.5-flash-lite", "gemini-2.5-flash-lite", "gemini-3.5-flash", "gemini-3.8-flash",
          "gemma-4-26b-a4b-it", "gemma-4-31b-it"]


def rows() -> list[dict]:
    return [json.loads(l) for l in OUT.read_text(encoding="utf8").splitlines()] if OUT.exists() else []


async def main(models):
    pages, done = load(), {(r["drafter"], r["topic"]) for r in rows()}
    judge_gate = asyncio.Semaphore(4)

    async def one_model(http, model):
        gate, stop = asyncio.Semaphore(2), []

        async def one(topic):
            async with gate, judge_gate:
                if stop or (model, topic) in done:
                    return
                try:
                    r = pipeline.public(await pipeline.run(http, topic, drafter=model, judge=JUDGE, page=pages[topic]))
                except llm.ModelError as e:
                    stop.append(str(e))
                    print(f"{model} stopped at {topic}: {str(e)[:220]}", flush=True)
                    return
                with OUT.open("a", encoding="utf8") as f:
                    f.write(json.dumps(r, ensure_ascii=False) + "\n")
        await asyncio.gather(*[one(t) for t in pages])

    async with httpx.AsyncClient() as http:
        await asyncio.gather(*[one_model(http, m) for m in models])


async def rejudge():
    """The same drafts through today's checks and judge. Resumes after a stop, and swaps the file in only when complete."""
    new = OUT.with_suffix(".new")
    done = {(r["drafter"], r["topic"]) for r in map(json.loads, new.read_text(encoding="utf8").splitlines())} if new.exists() else set()
    pages, gate = load(), asyncio.Semaphore(2)

    async def one(http, r):
        async with gate:
            drafts = [{"fact": c["fact"], "quote": c["evidence"]["quote"]} for c in r["candidates"]]
            x = pipeline.public(await pipeline.run(http, r["topic"], drafter=r["drafter"], judge=JUDGE, page=pages[r["topic"]], drafted=(drafts, r["steps"]["draft"])))
            with new.open("a", encoding="utf8") as f:
                f.write(json.dumps(x, ensure_ascii=False) + "\n")
    async with httpx.AsyncClient() as http:
        got = await asyncio.gather(*[one(http, r) for r in rows() if (r["drafter"], r["topic"]) not in done], return_exceptions=True)
    if bad := [g for g in got if g]:
        print(len(bad), "not done, run again:", repr(bad[0])[:200])
    else:
        new.replace(OUT)


def report():
    by = defaultdict(list)
    for r in rows():
        by[r["drafter"]].append(r)
    checks = ["clear", "true", "new", "safe", "neutral", "fits_age", "fun", "limit"]
    print("| Drafter | Topics | Candidates | Kept | Kept % | Mean fun | $ per 1,000 kept | Draft seconds (median) | " + " | ".join(f"x {c}" for c in checks) + " |")
    print("|---" * (8 + len(checks)) + "|")
    for m, rs in sorted(by.items(), key=lambda x: -sum(c["kept"] for r in x[1] for c in r["candidates"]) / len(x[1])):
        cs = [c for r in rs for c in r["candidates"]]
        kept = [c for c in cs if c["kept"]]
        x = Counter(c["rejected_for"] for c in cs)
        print(f"| {m} | {len(rs)} | {len(cs)} | {len(kept)} | {len(kept) / max(1, len(cs)):.0%} | {st.mean([c['checks']['fun'] for c in kept] or [0]):.2f} | "
              f"{1000 * sum(r['usd'] for r in rs) / max(1, len(kept)):.3f} | {st.median(r['steps']['draft']['seconds'] for r in rs):.1f} | " + " | ".join(str(x[c]) for c in checks) + " |")


if __name__ == "__main__":
    args = sys.argv[1:]
    if args == ["--rejudge"]:
        asyncio.run(rejudge())
    elif args != ["--report"]:
        asyncio.run(main(args or MODELS))
    report()
