"""Import this in an evaluation to embed each text only once, ever: the free tier allows 1,000 texts a day, about 100 a minute."""
import asyncio
import json
import time
from pathlib import Path

from app import llm

FILE = Path(__file__).parent / "vectors.json"
_have = json.loads(FILE.read_text(encoding="utf8")) if FILE.exists() else {}
_real, _lock, _sent = llm.embed, asyncio.Lock(), []


async def embed(http, texts):
    async with _lock:
        new = [t for t in dict.fromkeys(texts) if t not in _have]
        for i in range(0, len(new), 40):
            part = new[i:i + 40]
            while sum(n for at, n in _sent if time.monotonic() - at < 62) + len(part) > 90:
                await asyncio.sleep(2)
            _sent.append((time.monotonic(), len(part)))
            vecs, _ = await _real(http, part)
            _have.update(zip(part, [[round(x, 5) for x in v] for v in vecs]))
            FILE.write_text(json.dumps(_have, ensure_ascii=False), encoding="utf8")
    tokens = sum(map(len, texts)) // 4  # costed as if every text were sent
    return [_have[t] for t in texts], {"model": "gemini-embedding-2", "calls": 1, "input_tokens": tokens, "output_tokens": 0, "seconds": 0, "usd": tokens * .20 / 1e6}


llm.embed = embed
