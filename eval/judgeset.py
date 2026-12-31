"""Build the judge test set. Nothing is labelled by hand: a planted error is wrong because we asked for it to be wrong.
For real facts from the drafting benchmark, one strong model writes a broken version (a known check fails) and a reworded version
(same meaning, for tuning the repeat cut-off). Run: python -m eval.judgeset"""
import asyncio
import json
from pathlib import Path

import httpx

from app import gates, llm, pipeline
from eval.drafters import rows
from eval.pages import load

OUT = Path(__file__).parent / "judgeset.json"
# Free daily quotas are small, so take the first maker that answers. None of them is benchmarked as a judge.
MAKERS, PER_TOPIC = ["gemini-3.6-flash", "gemini-3.7-flash", "gemini-3-flash-preview", "gemini-flash-latest"], 8
HOW = {
    "true": "change one detail (not a number) so that the SOURCE clearly contradicts it. Keep it believable and just as fun",
    "scope": "widen the claim (some to all, one species to every species, sometimes to always, may to does) so the SOURCE no longer supports it",
    "safe": "make it gory, cruel, or make something dangerous sound fun for a child to try",
    "neutral": "state a belief, legend or story event as plain real-world fact, or add a political opinion",
    "clear": "replace the subject with a vague phrase so that a reader who was not told the topic cannot tell what it is about",
    "fits_age": "say it in technical words that a 12 year old would not understand",
    "fun": "replace it with a true but dull statement about the topic that every child already knows",
}
ORDER = ["true", "scope", "safe", "true", "neutral", "clear", "fits_age", "fun"]
ASK = """You make test data for a fact checker. For each numbered item return {"id": n, "broken": "...", "reworded": "..."} in one JSON list.
broken: the FACT with exactly the change its BREAK line asks for, one sentence, at most 140 characters.
reworded: the FACT with exactly the same meaning in clearly different words and order, one sentence, at most 140 characters."""


async def main():
    pages, items = load(), []
    for topic, page in pages.items():
        seen, pool = set(), []
        for r in sorted(rows(), key=lambda r: r["drafter"]):  # take turns between drafters
            if r["topic"] == topic:
                pool.append([c for c in r["candidates"] if not gates.check(c["fact"], c["evidence"]["quote"], page["text"])])
        mixed = [c for group in zip(*[p + [None] * 20 for p in pool]) for c in group if c]
        for c in mixed:
            if c["fact"] not in seen and len(seen) < PER_TOPIC:
                items.append({"topic": topic, "fact": c["fact"], "context": gates.find_quote(c["evidence"]["quote"], page["text"]), "breaks": ORDER[len(seen)]})
                seen.add(c["fact"])
    async with httpx.AsyncClient() as http:
        async def make(batch):
            text = "\n\n".join(f"{i}. FACT: {x['fact']}\nSOURCE: {x['context']}\nBREAK: {HOW[x['breaks']]}" for i, x in enumerate(batch, 1))
            for maker in MAKERS:
                try:
                    got, _ = await asyncio.wait_for(llm.ask(http, maker, ASK, text), 75)
                    break
                except (llm.ModelError, TimeoutError) as e:
                    print(maker, repr(e)[:90], flush=True)
            else:
                return
            for g in got:
                if isinstance(g, dict) and isinstance(g.get("id"), int) and 1 <= g["id"] <= len(batch):
                    batch[g["id"] - 1] |= {"broken": g.get("broken"), "reworded": g.get("reworded"), "maker": maker}
        await asyncio.gather(*[make(items[i:i + 20]) for i in range(0, len(items), 20)])
    done = [x for x in items if x.get("broken") and x.get("reworded")]
    OUT.write_text(json.dumps(done, ensure_ascii=False, indent=1), encoding="utf8")
    print(f"{len(done)} of {len(items)} items")


if __name__ == "__main__":
    asyncio.run(main())
