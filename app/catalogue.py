"""The catalogue: match a topic, serve unseen facts, refuse repeats, withdraw mistakes."""
import json
import re
import unicodedata
from pathlib import Path

import asyncpg

SCHEMA = (Path(__file__).parent / "schema.sql").read_text(encoding="utf8")
SAME_FACT = 0.90  # ponytail: provisional cosine cut-off, tune on real paraphrase pairs


async def connect(url: str, **kw) -> asyncpg.Pool:
    # No statement cache: Neon's pooled endpoint runs PgBouncer in transaction mode.
    cache = 0 if "-pooler." in url else 100
    return await asyncpg.create_pool(url, statement_cache_size=cache, **kw)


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


async def resolve(db, raw: str) -> list[dict]:
    """Every topic the text could mean, likeliest first. Fuzzy only when nothing matches exactly."""
    names = spellings(raw)
    if not names:
        return []
    rows = await db.fetch(
        """select t.id, t.title, t.description, a.alias from aliases a join topics t on t.id = a.topic_id
           where a.alias = any($1::text[])
           order by array_position($1::text[], a.alias), a.weight desc, t.id limit 10""", names)
    if rows:
        best = rows[0]["alias"]
        return [dict(r) for r in rows if r["alias"] == best]
    q = names[0]
    if not 4 <= len(q) <= 80:
        return []
    row = await db.fetchrow(
        """select t.id, t.title, t.description, a.alias from aliases a join topics t on t.id = a.topic_id
           where a.alias % $1 and levenshtein_less_equal(a.alias, $1, $2) <= $2 and length(a.alias) <= 90
           order by levenshtein(a.alias, $1), a.weight desc, t.id limit 1""", q, 1 if len(q) < 6 else 2)
    return [dict(row)] if row else []


async def fetch(db, topic: str, reader: str, age: int, strict: bool, n: int, topic_id: int | None = None) -> dict:
    found = await resolve(db, topic)
    if topic_id is not None:
        found.sort(key=lambda t: t["id"] != topic_id)
        if not found or found[0]["id"] != topic_id:
            return {"status": "unknown_meaning", "facts": []}
    if not found:
        name = spellings(topic)
        if name and len(name[0]) <= 80:
            await db.execute("""insert into wanted_topics (name) values ($1)
                on conflict (name) do update set asked = wanted_topics.asked + 1""", name[0])
        return {"status": "preparing", "facts": [], "message": "No facts about this yet. We are looking for some."}
    top = found[0]
    rows = await db.fetch("select * from fetch_facts($1, $2, $3, $4, $5)", reader, top["id"], age, 0 if strict else 1, n)
    return {
        "status": "ok" if rows else "no_new_facts",
        "topic": {k: top[k] for k in ("id", "title", "description")},
        "other_meanings": [{k: t[k] for k in ("id", "title", "description")} for t in found[1:]],
        "facts": [dict(r) for r in rows],
    }


async def save_topic(db, qid: str, title: str, description: str, aliases: dict[str, float]) -> int:
    async with db.acquire() as c, c.transaction():
        tid = await c.fetchval("""insert into topics (qid, title, description) values ($1, $2, $3)
            on conflict (qid) do update set title = excluded.title, description = excluded.description
            returning id""", qid, title, description)
        clean = {spellings(a)[0]: w for a, w in {title: 1.0, **aliases}.items() if spellings(a)}
        await c.executemany("""insert into aliases values ($1, $2, $3)
            on conflict (alias, topic_id) do update set weight = excluded.weight""",
            [(a, tid, w) for a, w in clean.items()])
        return tid


async def add_fact(db, topic_id: int, text: str, embedding: list[float], age_min: int, caution: int,
                   score: float, evidence: dict, checks: dict, cost_usd: float) -> dict:
    """Store a checked fact, or refuse it and name the stored fact it repeats."""
    vec = "[" + ",".join(map(str, embedding)) + "]"
    async with db.acquire() as c, c.transaction():
        await c.execute("select pg_advisory_xact_lock($1)", topic_id)  # two writers cannot both add it
        # ponytail: compares within one topic (~50 rows, exact). A repeat filed under another topic gets in.
        # Withdrawn facts still count, so a wrong fact cannot come back.
        near = await c.fetchrow("""select id, text, 1 - (embedding <=> $2::text::halfvec) as similarity from facts
            where topic_id = $1 and embedding is not null
            order by embedding <=> $2::text::halfvec limit 1""", topic_id, vec)
        if near and near["similarity"] >= SAME_FACT:
            return {"added": False, "repeats": dict(near)}
        fid = await c.fetchval("""insert into facts (topic_id, text, age_min, caution, score, embedding)
            values ($1, $2, $3, $4, $5, $6::text::halfvec) returning id""", topic_id, text, age_min, caution, score, vec)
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
