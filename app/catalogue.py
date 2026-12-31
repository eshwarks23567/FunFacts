"""The catalogue: match a topic, serve unseen facts, refuse repeats, withdraw mistakes."""
import json
import re
import unicodedata
from pathlib import Path

import asyncpg

SCHEMA = (Path(__file__).parent / "schema.sql").read_text(encoding="utf8")
SAME_FACT = 0.88  # catches 96% of reworded repeats, refuses 2 of 644 different pairs (eval/repeats.py)


async def connect(url: str, **kw) -> asyncpg.Pool:
    # No statement cache: Neon's pooled endpoint runs PgBouncer in transaction mode.
    cache = 0 if "-pooler." in url else 100
    # No reset query between uses: nothing here sets session state, and it would double the round trips.
    async def keep(_): pass
    return await asyncpg.create_pool(url, statement_cache_size=cache, reset=keep, **kw)


def spellings(raw: str) -> list[str]:
    """Normalised forms to try, best first: 'The Volcanoes!' -> volcanoes, volcanoe, volcano."""
    s = unicodedata.normalize("NFKD", raw).casefold()
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"['\u2019]", "", s)
    s = " ".join(re.sub(r"[\W_]+", " ", s).split())
    s = re.sub(r"^(the|a|an) (?=.)", "", s)
    out = [s]
    if len(s) > 3 and s.endswith("s") and not s.endswith("ss"):
        out.append(s[:-1])
        if s.endswith("ies"):
            out.append(s[:-3] + "y")
        elif s.endswith("es"):
            out.append(s[:-2])
    return [x for x in out if x]


async def fetch(db, topic: str, reader: str, age: int, strict: bool, n: int, topic_id: int | None = None) -> str:
    """JSON text, built in Postgres. The work is in fetch_facts() in schema.sql."""
    return await db.fetchval("select fetch_facts($1, $2, $3, $4, $5, $6)",
                             spellings(topic) or [""], reader, age, 0 if strict else 1, n, topic_id)


async def save_topic(db, qid: str, title: str, description: str, aliases: dict[str, float]) -> int:
    async with db.acquire() as c, c.transaction():
        tid = await c.fetchval("""insert into topics (qid, title, description) values ($1, $2, $3)
            on conflict (qid) do update set title = excluded.title, description = excluded.description
            returning id""", qid, title, description)
        clean = {spellings(a)[0]: w for a, w in {title: 1.0, **aliases}.items() if spellings(a)}
        await c.executemany("""insert into aliases (alias, topic_id, weight) values ($1, $2, $3)
            on conflict (alias, topic_id) do update set weight = excluded.weight""",
            [(a, tid, w) for a, w in clean.items()])
        return tid


async def repeat_of(c, topic_id: int, text: str, embedding: list[float] | None) -> dict | None:
    """The stored fact this one repeats, if any."""
    # ponytail: compares within one topic (~50 rows, exact). A repeat filed under another topic gets in.
    # Withdrawn facts still count, so a wrong fact cannot come back.
    near = await c.fetchrow("""select id, text, 1 - (embedding <=> $2::text::halfvec) as similarity from facts
        where topic_id = $1 and embedding is not null
        order by embedding <=> $2::text::halfvec limit 1""", topic_id, _vec(embedding)) if embedding else await c.fetchrow(
        "select id, text, 1.0 as similarity from facts where topic_id = $1 and lower(text) = lower($2)", topic_id, text)
    return dict(near) if near and near["similarity"] >= SAME_FACT else None


def _vec(embedding: list[float] | None) -> str | None:
    return "[" + ",".join(map(str, embedding)) + "]" if embedding else None


async def add_fact(db, topic_id: int, text: str, embedding: list[float] | None, age_min: int, caution: int,
                   score: float, evidence: dict, checks: dict, cost_usd: float) -> dict:
    """Store a checked fact, or refuse it and name the stored fact it repeats."""
    async with db.acquire() as c, c.transaction():
        await c.execute("select pg_advisory_xact_lock($1)", topic_id)  # two writers cannot both add it
        if near := await repeat_of(c, topic_id, text, embedding):
            return {"added": False, "repeats": near}
        fid = await c.fetchval("""insert into facts (topic_id, text, age_min, caution, score, embedding)
            values ($1, $2, $3, $4, $5, $6::text::halfvec) returning id""", topic_id, text, age_min, caution, score, _vec(embedding))
        await c.execute("insert into fact_audit (fact_id, evidence, checks, cost_usd) values ($1, $2, $3, $4::text::numeric)",
                        fid, json.dumps(evidence), json.dumps(checks), f"{cost_usd:.9f}")
        return {"added": True, "id": fid}


async def withdraw(db, fact_id: int, reason: str, by: str) -> bool:
    async with db.acquire() as c, c.transaction():
        hit = await c.fetchval("update facts set withdrawn_at = now() where id = $1 and withdrawn_at is null returning id", fact_id)
        if hit:
            await c.execute("insert into withdrawals (fact_id, reason, withdrawn_by) values ($1, $2, $3)", fact_id, reason, by)
        return bool(hit)


async def audit(db, fact_id: int) -> dict | None:
    r = await db.fetchrow("""select f.id, f.text, t.title as topic, f.score, f.age_min, f.caution, a.evidence, a.checks,
            a.cost_usd::float8 as cost_usd, a.created_at, f.withdrawn_at, w.reason as withdrawn_reason, w.withdrawn_by
        from facts f join topics t on t.id = f.topic_id
        left join fact_audit a on a.fact_id = f.id left join withdrawals w on w.fact_id = f.id
        where f.id = $1""", fact_id)
    if not r:
        return None
    d = dict(r)
    for k in ("evidence", "checks"):
        d[k] = json.loads(d[k]) if d[k] else None
    return d


async def today(db) -> dict | None:
    """The fun fact of the day with its evidence. A withdrawn one is replaced at once."""
    live = "select d.fact_id from daily d join facts f on f.id = d.fact_id where d.day = current_date and f.withdrawn_at is null"
    if not (fid := await db.fetchval(live)):
        # ponytail: scans the facts once a day; sample them when there are millions
        await db.execute("""insert into daily (fact_id) select f.id from facts f where f.withdrawn_at is null and f.caution = 0 and f.age_min = 6
            order by exists (select 1 from daily d where d.fact_id = f.id), f.score < .75, random() limit 1
            on conflict (day) do update set fact_id = excluded.fact_id
            where (select f.withdrawn_at from facts f where f.id = daily.fact_id) is not null""")
        fid = await db.fetchval(live)
    return await audit(db, fid) if fid else None
