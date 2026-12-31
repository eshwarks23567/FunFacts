"""One way to call every model. Names with a slash go to OpenRouter, the rest to Google's Gemini API."""
import asyncio
import json
import math
import os
import re
import time

import httpx

# US dollars per million tokens (input, output): published paid prices from openrouter.ai/api/v1/models, 31 Dec 2026.
# The runs use free tiers, so cost = measured tokens x these prices. It is not a bill.
PRICES = {
    "gemini-3.1-flash-lite": (.25, 1.5), "gemini-3.5-flash-lite": (.30, 2.5), "gemini-2.5-flash-lite": (.10, .40),
    "gemini-3.5-flash": (1.5, 9.0), "gemini-3.7-flash": (.75, 3.75), "gemini-3.8-flash": (.825, 4.125),
    "z-ai/glm-5.3:free": (0.0774, 1.554),  # priced as the paid version
    "nvidia/nemotron-3-ultra-550b-a55b:free": (0.3, 1.2),  # priced as the paid version
    "gemma-4-26b-a4b-it": (.033, .121), "gemma-4-31b-it": (.059, .098),
}
GEMINI = "https://generativelanguage.googleapis.com/v1beta/openai/"
OPENROUTER = "https://openrouter.ai/api/v1/"


class ModelError(RuntimeError):
    pass


def _where(model: str) -> tuple[str, str]:
    base, key = (OPENROUTER, "OPENROUTER_API_KEY") if "/" in model else (GEMINI, "GEMINI_API_KEY")
    if not os.getenv(key):
        raise ModelError(f"{key} is not set")
    return base, os.environ[key].strip()


async def _post(http: httpx.AsyncClient, model: str, path: str, body: dict) -> dict:
    base, key = _where(model)
    last = ""
    tries = 1 if path == "embeddings" else 4  # embeddings have a backup, so nobody waits for them
    for attempt in range(tries):
        wait = 3 * 2 ** attempt
        try:
            r = await http.post(base + path, json=body, headers={"Authorization": f"Bearer {key}"}, timeout=120)
        except httpx.TransportError as e:
            last = type(e).__name__
        else:
            if r.status_code == 200 and "error" not in (d := r.json()):
                return d
            last = f"{r.status_code} {r.text[:200]}"
            if told := re.search(r'"retryDelay": "(\d+)|retry in (\d+)', r.text):
                wait = min(int(told[1] or told[2]) + 1, 65)
            if r.status_code not in (200, 429, 500, 502, 503, 504) or "per day" in r.text.lower() or "PerDay" in r.text:  # a daily limit will not clear by waiting
                break
        if attempt < tries - 1:
            await asyncio.sleep(wait)
    raise ModelError(f"{model}: {last}")


def read_json(text: str):
    text = re.sub(r"^.*</(?:thought|think)>", "", text, flags=re.S)
    at = min((i for i in (text.find("["), text.find("{")) if i >= 0), default=-1)
    if at < 0:
        raise ValueError("no JSON in the reply")
    return json.JSONDecoder().raw_decode(text[at:])[0]


async def ask(http, model: str, system: str, user: str) -> tuple[list, dict]:
    """A JSON list from the model, and what it used. Asks once more if the JSON does not parse."""
    used = {"model": model, "calls": 0, "input_tokens": 0, "output_tokens": 0, "seconds": 0.0, "usd": 0.0}
    for _ in range(2):
        t = time.monotonic()
        d = await _post(http, model, "chat/completions", {"model": model, "temperature": 0, "max_tokens": 16000,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]})
        u = d.get("usage") or {}
        inp = u.get("prompt_tokens", 0)
        out = max(u.get("completion_tokens", 0), u.get("total_tokens", 0) - inp)  # Gemini hides thinking tokens in the total
        price = PRICES.get(model, (0, 0))
        used["calls"] += 1
        used["input_tokens"] += inp
        used["output_tokens"] += out
        used["seconds"] = round(used["seconds"] + time.monotonic() - t, 2)
        used["usd"] += (inp * price[0] + out * price[1]) / 1e6
        try:
            got = read_json(d["choices"][0]["message"].get("content") or "")
            if isinstance(got, dict):
                got = next((v for v in got.values() if isinstance(v, list)), [got])
            return got, used
        except (ValueError, KeyError, IndexError):
            continue
    raise ModelError(f"{model}: reply was not valid JSON twice")


async def embed(http, texts: list[str]) -> tuple[list[list[float]], dict]:
    model = "gemini-embedding-2"
    t = time.monotonic()
    d = await _post(http, model, "embeddings", {"model": model, "input": texts, "dimensions": 256})
    vecs = [x["embedding"] for x in d["data"]]
    vecs = [[x / (math.hypot(*v) or 1) for x in v] for v in vecs]
    tokens = sum(len(x) for x in texts) // 4  # ponytail: the API returns no token count here, 4 characters a token is close
    return vecs, {"model": model, "calls": 1, "input_tokens": tokens, "output_tokens": 0,
                  "seconds": round(time.monotonic() - t, 2), "usd": tokens * .20 / 1e6}
