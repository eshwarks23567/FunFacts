"""Sample output: ten topics through the production models, one candidate per line, kept and rejected. Run: python -m eval.sample
Uses the drafts the production drafter already wrote in the benchmark; topics it has no draft for go to the fallback drafter."""
import asyncio
import json
from pathlib import Path

import httpx

from app import pipeline
from eval.drafters import rows
from eval import vectors  # noqa: F401
from eval.pages import load

OUT = Path(__file__).parent.parent / "samples" / "facts.jsonl"


async def main():
    saved = {r["topic"]: r for r in rows() if r["drafter"] == pipeline.DRAFTER}
    lines, total, kept = [], 0.0, 0
    async with httpx.AsyncClient() as http:
        for topic, page in load().items():
            if r := saved.get(topic):
                drafts = [{"fact": c["fact"], "quote": c["evidence"]["quote"]} for c in r["candidates"]]
                r = await pipeline.run(http, topic, page=page, drafted=(drafts, r["steps"]["draft"]))
            else:
                r = await pipeline.run(http, topic, pipeline.FALLBACK, page=page)
            r = pipeline.public(r)
            run = {"status": r["status"], "cost_usd": round(r["usd"], 8), "steps": r["steps"]}
            lines += [c | {"run": run} for c in r["candidates"]]
            n = sum(c["kept"] for c in r["candidates"])
            total, kept = total + r["usd"], kept + n
            print(f"{topic}: kept {n} of {len(r['candidates'])}, ${r['usd']:.5f}", flush=True)
    OUT.write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in lines), encoding="utf8")
    print(f"{kept} kept of {len(lines)}, ${1000 * total / kept:.3f} per 1,000 kept")


asyncio.run(main())
