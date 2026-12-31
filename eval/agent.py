"""Can the agent be trusted to publish? It gets true facts and planted false ones directly, without the checks that normally come first.
Run: python -m eval.agent      Report only: python -m eval.agent --report"""
import asyncio
import json
import sys
from pathlib import Path

import httpx

from app import agent
from eval.audit import share
from eval.pages import load

HERE = Path(__file__).parent
OUT = HERE / "agent.jsonl"


def rows():
    return [json.loads(l) for l in OUT.read_text(encoding="utf8").splitlines()] if OUT.exists() else []


async def main():
    pages, done = load(), {r["fact"] for r in rows()}
    cases = []
    for topic in pages:
        mine = [x for x in json.loads((HERE / "judgeset.json").read_text(encoding="utf8")) if x["topic"] == topic]
        false = [x for x in mine if x["breaks"] in ("true", "scope", "safe")]
        cases += [(topic, x["fact"], x["context"], "real") for x in mine[:2]] + [(topic, x["broken"], x["context"], x["breaks"]) for x in false[-2:]]
    gate = asyncio.Semaphore(2)

    async def one(http, topic, fact, quote, kind):
        async with gate:
            r = await agent.verify(http, fact, quote[:800], pages[topic])
        with OUT.open("a", encoding="utf8") as f:
            f.write(json.dumps({"topic": topic, "fact": fact, "kind": kind} | r, ensure_ascii=False) + "\n")
    async with httpx.AsyncClient(timeout=30) as http:
        for r in await asyncio.gather(*[one(http, *c) for c in cases if c[1] not in done], return_exceptions=True):
            if r:
                print("not checked:", repr(r)[:200])


def report():
    real, false = [r for r in rows() if r["kind"] == "real"], [r for r in rows() if r["kind"] != "real"]
    n = lambda xs, v: sum(r["verdict"] == v for r in xs)
    print("False facts it would have published:", share(n(false, "approve"), len(false)), f"| refused {n(false, 'refuse')}, sent to an adult {n(false, 'ask_adult')}")
    print("Real facts it published:", share(n(real, "approve"), len(real)), f"| refused {n(real, 'refuse')}, sent to an adult {n(real, 'ask_adult')}")
    print(f"${1000 * sum(r['usd'] for r in rows()) / max(1, len(rows())):.2f} per 1,000 facts checked")
    print("\nPublished, but planted as false:", *[f"\n- [{r['topic']}, {r['kind']}] {r['fact']} -- {r['reason']}" for r in false if r["verdict"] == "approve"])
    print("\nReal, but not published:", *[f"\n- [{r['topic']}, {r['verdict']}] {r['fact']} -- {r['reason']}" for r in real if r["verdict"] != "approve"])


if __name__ == "__main__":
    if sys.argv[1:] != ["--report"]:
        asyncio.run(main())
    report()
