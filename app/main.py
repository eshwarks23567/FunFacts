import hmac
import json
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

import httpx
from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from . import catalogue, llm, pipeline


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.db = await catalogue.connect(os.environ["DATABASE_URL"], min_size=1, max_size=int(os.getenv("DB_POOL", "10")))
    app.state.http = httpx.AsyncClient(timeout=30)
    yield
    await app.state.http.aclose()
    await app.state.db.close()


app = FastAPI(title="Fun facts", lifespan=lifespan)


class Timing:
    """Plain ASGI, because the @app.middleware wrapper costs more than the fetch itself."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        t = time.perf_counter()

        async def timed(message):
            if message["type"] == "http.response.start":
                message["headers"] = [*message["headers"], *([(b"cache-control", b"no-store")] if scope["path"].startswith("/api") else []),  # a withdrawn fact must not live on in a cache
                                      (b"server-timing", b"app;dur=%.2f" % ((time.perf_counter() - t) * 1000))]
            await send(message)
        await self.app(scope, receive, timed)


app.add_middleware(Timing)


_filling: set[str] = set()
_filled: set[str] = set()


async def fill_gap(state, topic: str):
    """Run the pipeline for a topic a reader asked for and we lacked. The daily cap still applies."""
    name = (catalogue.spellings(topic) or [""])[0]
    # ponytail: one at a time per process; a queue worker reading wanted_topics if demand outgrows it
    if not name or name in _filled or _filling:
        return
    if await state.db.fetchval("select status from wanted_topics where name = $1", name) == "no_source":
        return
    _filling.add(name)
    try:
        await pipeline.generate(state.db, state.http, topic, int(os.getenv("DAILY_RUNS", "100")))
        _filled.add(name)
    except Exception as e:  # the reader already has an answer, so log it and leave the topic queued
        print("could not fill", repr(name), repr(e)[:300], flush=True)
    finally:
        _filling.discard(name)


@app.get("/api/facts")
async def get_facts(request: Request, later: BackgroundTasks, topic: str = Query(min_length=1, max_length=120),
                    reader: str = Query(min_length=1, max_length=64), age: Literal["6-8", "9-12"] = "6-8",
                    safety: Literal["strict", "standard"] = "strict", n: int = Query(5, ge=1, le=10),
                    topic_id: int | None = Query(None, ge=1, lt=2**63)):
    # age_min is the youngest age a fact suits: 6-8 gets facts for 6 year olds, 9-12 gets those and harder ones.
    body = await catalogue.fetch(request.app.state.db, topic.replace("\0", ""), reader.replace("\0", ""),
                                 6 if age == "6-8" else 9, safety == "strict", n, topic_id)
    if '"preparing"' in body[:40] and os.getenv("FILL_GAPS", "1") == "1":
        known = json.loads(body).get("topic")  # a meaning we know but have no facts for, such as Mercury the element
        later.add_task(fill_gap, request.app.state, known["title"] if known else topic.replace("\0", ""))  # runs after the reader has the answer
    return Response(body, media_type="application/json")


@app.get("/api/facts/{fact_id}/audit")
async def get_audit(request: Request, fact_id: int):
    if not 0 < fact_id < 2**63 or not (found := await catalogue.audit(request.app.state.db, fact_id)):
        raise HTTPException(404, "No such fact")
    return found


class Topic(BaseModel):
    topic: str = Field(min_length=1, max_length=120)


@app.post("/api/generate")
async def post_generate(request: Request, body: Topic):
    try:
        return await pipeline.generate(request.app.state.db, request.app.state.http, body.topic.replace("\0", ""), int(os.getenv("DAILY_RUNS", "100")))
    except pipeline.OverLimit:
        raise HTTPException(429, "The free daily limit for new topics is used up. Stored topics still work.")
    except (llm.ModelError, httpx.HTTPError, RuntimeError) as e:
        print("generate failed:", repr(e)[:500], flush=True)
        raise HTTPException(503, "A model or Wikipedia is busy. Please try again in a minute.")


@app.get("/", include_in_schema=False)
async def home():
    return FileResponse(Path(__file__).parent / "index.html", headers={"cache-control": "public, max-age=0, s-maxage=31536000"})  # Vercel's edge keeps it until the next deployment


@app.get("/fonts/andika-{weight}.woff2", include_in_schema=False)
async def font(weight: Literal["400", "700"]):  # Andika by SIL, Open Font License. Served here so no font service sees our readers
    return FileResponse(Path(__file__).parent / "fonts" / f"andika-{weight}.woff2", media_type="font/woff2",
                        headers={"cache-control": "public, max-age=31536000, immutable"})


def admin(x_admin_token: str = Header("")):
    token = os.getenv("ADMIN_TOKEN", "")
    if not token or not hmac.compare_digest(token.encode(), x_admin_token.encode()):
        raise HTTPException(401, "Admin token needed")


@app.get("/api/today")
async def get_today(request: Request):
    if not (found := await catalogue.today(request.app.state.db)):
        raise HTTPException(404, "No facts yet")
    return found


class Submission(BaseModel):
    fact: str = Field(min_length=10, max_length=200)
    source: str = Field(min_length=10, max_length=400)
    quote: str = Field(min_length=20, max_length=800)


@app.post("/api/submissions")
async def post_submission(request: Request, body: Submission):
    try:
        return await pipeline.submit(request.app.state.db, request.app.state.http, *(x.replace("\0", "").strip() for x in (body.fact, body.source, body.quote)),
                                     int(os.getenv("DAILY_SUBMISSIONS", "50")))
    except pipeline.BadSource as e:
        raise HTTPException(422, str(e))
    except pipeline.OverLimit:
        raise HTTPException(429, "We have checked as many facts as we can today. Please come back tomorrow.")
    except (llm.ModelError, httpx.HTTPError, RuntimeError) as e:
        print("submission failed:", repr(e)[:500], flush=True)
        raise HTTPException(503, "A model or Wikipedia is busy. Please try again in a minute.")


@app.get("/api/submissions", dependencies=[Depends(admin)])
async def get_submissions(request: Request):
    return await pipeline.waiting(request.app.state.db)


class Decision(BaseModel):
    approve: bool


@app.post("/api/submissions/{sid}", dependencies=[Depends(admin)])
async def post_decision(request: Request, sid: int, body: Decision):
    if not 0 < sid < 2**63 or not (done := await pipeline.decide(request.app.state.db, sid, body.approve)):
        raise HTTPException(404, "Nothing is waiting with that id")
    return done


class Withdrawal(BaseModel):
    reason: str = Field(min_length=5, max_length=500)
    by: str = Field(min_length=1, max_length=80)


@app.post("/api/facts/{fact_id}/withdraw", dependencies=[Depends(admin)])
async def post_withdraw(request: Request, fact_id: int, body: Withdrawal):
    if not 0 < fact_id < 2**63 or not await catalogue.withdraw(request.app.state.db, fact_id, body.reason, body.by):
        raise HTTPException(404, "No live fact with that id")
    return {"withdrawn": fact_id}
