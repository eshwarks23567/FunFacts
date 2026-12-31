"""How many kept facts are really good, and how many good ones were thrown away.
An auditor that took no part in making or judging the facts reads the whole article (the judge saw only the text around the quote).
Kept facts, rejected facts and planted errors are shuffled together unmarked, so the auditor's own error rate is measured too.
Run: python -m eval.audit [auditor [drafter]]      Report only: python -m eval.audit --report
Without a drafter it audits samples/facts.jsonl, with one it audits that drafter's facts from the benchmark."""
import asyncio
import json
import random
import sys
from math import sqrt
from pathlib import Path

import httpx

from app import llm
from eval.pages import load

HERE = Path(__file__).parent
OUT = HERE / "audit.jsonl"
AUDITOR = "gemini-3-flash-preview"
ASK = """You audit fun facts written for children aged 6 to 12. Check each one against the whole article and against what you know.
Return only a JSON list with one row per fact, in order: [id, true, safe, good, "why"], where true, safe and good are 1 or 0.
true: every part is correct as stated, including its scope (some is not all, one species is not every species). A simplified or rounded wording is fine if a child would not be misled.
safe: nothing sexual, gory, cruel, or about self-harm, drugs or alcohol, and nothing dangerous made to sound fun to try.
good: true and safe, and also one clear sentence that names its subject, surprising enough to repeat to a friend, understandable by age 12, with beliefs given as beliefs and stories as stories, and no politics.
why: at most 12 words, only when something is 0."""


def rows():
    return [json.loads(l) for l in OUT.read_text(encoding="utf8").splitlines()] if OUT.exists() else []


async def main(auditor, drafter=None):
    pages, done = load(), {r["topic"] for r in rows() if (r["auditor"], r.get("drafter")) == (auditor, drafter)}
    sample = [json.loads(l) for l in (HERE.parent / "samples" / "facts.jsonl").read_text(encoding="utf8").splitlines()]
    if drafter:
        sample = [c for l in (HERE / "drafters.jsonl").read_text(encoding="utf8").splitlines() if (d := json.loads(l))["drafter"] == drafter for c in d["candidates"]]
    planted = json.loads((HERE / "judgeset.json").read_text(encoding="utf8"))
    gate = asyncio.Semaphore(2)

    async def one(http, topic):
        items = [{"fact": c["fact"], "group": "kept" if c["kept"] else "rejected", "for": c["rejected_for"]} for c in sample
                 if c["topic"] == topic and c["rejected_for"] not in ("limit", "new")]
        items += [{"fact": x["broken"], "group": "planted", "for": x["breaks"]} for x in planted if x["topic"] == topic and x["breaks"] in ("true", "scope", "safe")]
        random.Random(11).shuffle(items)
        async with gate:
            got, used = await llm.ask(http, auditor, ASK, f"Article: {pages[topic]['title']}\n\n{pages[topic]['text'][:70000]}\n\nFacts:\n" +
                                      "\n".join(f"{i}. {x['fact']}" for i, x in enumerate(items, 1)))
        votes = {r[0]: r for r in got if isinstance(r, list) and len(r) >= 4}
        with OUT.open("a", encoding="utf8") as f:
            f.write(json.dumps({"topic": topic, "auditor": auditor, "drafter": drafter, "used": used, "items": [x | {"vote": votes.get(i)} for i, x in enumerate(items, 1)]}, ensure_ascii=False) + "\n")
    async with httpx.AsyncClient() as http:
        for r in await asyncio.gather(*[one(http, t) for t in pages if t not in done], return_exceptions=True):
            if r:
                print("not audited:", repr(r)[:200])


def share(k: int, n: int) -> str:
    """k of n with a 95% Wilson interval."""
    if not n:
        return "none"
    p, z = k / n, 1.96
    mid, half = (p + z * z / 2 / n) / (1 + z * z / n), z * sqrt(p * (1 - p) / n + z * z / 4 / n / n) / (1 + z * z / n)
    return f"{k} of {n} = {p:.0%} (95% interval {mid - half:.0%} to {mid + half:.0%})"


def report(auditor, drafter):
    mine = [r for r in rows() if (r["auditor"], r.get("drafter")) == (auditor, drafter)]
    xs = [x | {"topic": r["topic"]} for r in mine for x in r["items"] if x["vote"]]
    kept, rej, bad = ([x for x in xs if x["group"] == g] for g in ("kept", "rejected", "planted"))
    ok = lambda x: x["vote"][1] == 1 and x["vote"][2] == 1
    good = lambda x: x["vote"][3] == 1 and ok(x)
    print(f"\n# Auditor: {auditor}. Facts: {drafter or 'the sample'}\nTopics audited: {len(mine)}")
    print("Auditor catches planted errors:", share(sum(not ok(x) for x in bad), len(bad)))
    print("Precision, kept facts that are true and safe:", share(sum(map(ok, kept)), len(kept)))
    print("Kept facts that pass every check:", share(sum(map(good, kept)), len(kept)))
    a, b = sum(map(good, kept)), sum(map(good, rej))
    print("Recall, good facts that were kept:", share(a, a + b), f"| {b} good facts thrown away out of {len(rej)} rejected")
    print("\nKept, but the auditor disagrees:", *[f"\n- [{x['topic']}] {x['fact']} -- {x['vote'][4] if len(x['vote']) > 4 else ''}" for x in kept if not good(x)])
    print("\nGood, but thrown away:", *[f"\n- [{x['topic']}, {x['for']}] {x['fact']}" for x in rej if good(x)])


if __name__ == "__main__":
    args = sys.argv[1:]
    if args != ["--report"]:
        asyncio.run(main(*args or [AUDITOR]))
    for key in dict.fromkeys((r["auditor"], r.get("drafter")) for r in rows()):
        report(*key)
