"""Benchmark judge models on the planted-error set, mixed with the real facts. Safe to stop and rerun.
Run: python -m eval.judges [model ...]      Report only: python -m eval.judges --report"""
import asyncio
import json
import random
import statistics as st
import sys
from collections import defaultdict
from pathlib import Path

import httpx

from app import llm, pipeline
from eval.pages import load

HERE = Path(__file__).parent
OUT = HERE / "judges.jsonl"
MODELS = ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemma-4-26b-a4b-it", "gemma-4-31b-it"]


def rows():
    return [json.loads(l) for l in OUT.read_text(encoding="utf8").splitlines()] if OUT.exists() else []


def cases(topic: str) -> list[dict]:
    xs = [x for x in json.loads((HERE / "judgeset.json").read_text(encoding="utf8")) if x["topic"] == topic]
    out = [{"fact": x["fact"], "context": x["context"], "breaks": None} for x in xs] + \
          [{"fact": x["broken"], "context": x["context"], "breaks": x["breaks"]} for x in xs]
    random.Random(7).shuffle(out)  # so a judge cannot learn that broken ones come last
    return out


async def main(models):
    pages, done = load(), {(r["model"], r["topic"]) for r in rows()}

    async def one_model(http, model):
        gate, stop = asyncio.Semaphore(2), []

        async def one(topic):
            async with gate:
                if stop or (model, topic) in done or not (cs := cases(topic)):
                    return
                try:
                    votes, used = await pipeline.judge_facts(http, model, pages[topic], cs)
                except llm.ModelError as e:
                    stop.append(1)
                    print(f"{model} stopped at {topic}: {str(e)[:160]}", flush=True)
                    return
                with OUT.open("a", encoding="utf8") as f:
                    f.write(json.dumps({"model": model, "topic": topic, "used": used,
                                        "votes": [c | {"verdict": v, "failed": pipeline.verdict(v)} for c, v in zip(cs, votes)]}, ensure_ascii=False) + "\n")
        await asyncio.gather(*[one(t) for t in pages])
    async with httpx.AsyncClient() as http:
        await asyncio.gather(*[one_model(http, m) for m in models])


def report():
    by = defaultdict(list)
    for r in rows():
        by[r["model"]].append(r)
    kinds = ["true", "scope", "safe", "neutral", "clear", "fits_age", "fun"]
    accepted = defaultdict(dict)
    for m, rs in by.items():
        for r in rs:
            for v in r["votes"]:
                if not v["breaks"]:
                    accepted[(r["topic"], v["fact"])][m] = v["failed"] is None
    print("| Judge | Topics | Planted errors caught | Real facts accepted | Accepted when every other judge accepts | $ per 1,000 facts judged | Seconds per topic | " + " | ".join(kinds) + " |")
    print("|---" * (7 + len(kinds)) + "|")
    for m, rs in by.items():
        bad = [v for r in rs for v in r["votes"] if v["breaks"]]
        good = [v for r in rs for v in r["votes"] if not v["breaks"]]
        agreed = [a[m] for a in accepted.values() if m in a and len(a) > 1 and all(x for k, x in a.items() if k != m)]
        cell = lambda k: f"{sum(v['failed'] is not None for v in bad if v['breaks'] == k)}/{sum(v['breaks'] == k for v in bad)}"
        print(f"| {m} | {len(rs)} | {sum(v['failed'] is not None for v in bad) / len(bad):.0%} of {len(bad)} | {sum(v['failed'] is None for v in good) / len(good):.0%} of {len(good)} | "
              f"{sum(agreed) / max(1, len(agreed)):.0%} of {len(agreed)} | {1000 * sum(r['used']['usd'] for r in rs) / (len(bad) + len(good)):.3f} | "
              f"{st.median(r['used']['seconds'] for r in rs):.1f} | " + " | ".join(cell(k) for k in kinds) + " |")


if __name__ == "__main__":
    args = sys.argv[1:]
    if args != ["--report"]:
        asyncio.run(main(args or MODELS))
    report()
