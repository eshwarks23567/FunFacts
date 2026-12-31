"""Save the source pages once, so every model and rerun sees the same evidence. Run: python -m eval.pages"""
import asyncio
import json
from pathlib import Path

import httpx

from app import wiki

HERE = Path(__file__).parent
FILE = HERE / "pages.json"


def load() -> dict[str, dict]:
    return json.loads(FILE.read_text(encoding="utf8"))


async def main():
    pages = load() if FILE.exists() else {}
    async with httpx.AsyncClient(timeout=30) as http:
        for t in (HERE / "topics.txt").read_text(encoding="utf8").split("\n"):
            if t and t not in pages and (found := await wiki.lookup(http, t)):
                pages[t] = found[0]
    FILE.write_text(json.dumps(pages, ensure_ascii=False, indent=1), encoding="utf8")
    print({t: (p["title"], len(p["text"])) for t, p in pages.items()})


if __name__ == "__main__":
    asyncio.run(main())
