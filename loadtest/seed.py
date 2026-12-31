"""Fill a separate database, facts_load, with synthetic data. Run: python -m loadtest.seed
1M topics, 10M facts (50 each on the first 200k topics), 5M reader histories."""
import asyncio
import time

import asyncpg

from app.catalogue import SCHEMA

BASE = "postgresql://postgres:local@127.0.0.1:5433/"
TOPICS, WITH_FACTS, READERS = 1_000_000, 200_000, 5_000_000
# Made-up two-word names from a scrambled index. mix.js builds the same names.
SYL = ["ba,ko,lin,mar,tes,vu,zor,phi,gre,sna", "do,ri,pel,ta,mu,sho,ken,bri,lo,wax", "n,rk,st,l,m,sh,p,th,ck,d",
       "ca,fo,hun,je,pli,qua,ro,sti,wen,yo", "bi,do,fa,gu,lem,na,pu,rin,so,ve", "t,x,ng,b,r,lt,mp,sk,g,nd"]
NAME = "||".join((" ' ' ||" if p == 3 else "") + f"(array['{s.replace(',', chr(39) + ',' + chr(39))}'])[1 + (j / {10 ** p}) % 10]"
                 for p, s in enumerate(SYL))


async def run(*sqls):
    c = await asyncpg.connect(BASE + "facts_load", timeout=30)
    await c.execute("set synchronous_commit = off; set maintenance_work_mem = '384MB'")
    for s in sqls:
        await c.execute(s, timeout=1200)
    await c.close()


async def main():
    t = time.time()
    c = await asyncpg.connect(BASE + "facts")
    await c.execute("drop database if exists facts_load with (force)")
    await c.execute("create database facts_load")
    await c.close()
    await run(SCHEMA, "drop index facts_ranked, aliases_typos",
              "alter table facts drop constraint facts_topic_id_fkey", "alter table aliases drop constraint aliases_topic_id_fkey")
    step = WITH_FACTS // 4
    names = f"from (select i, (i::bigint * 7919 + 13) % {TOPICS} as j from generate_series(1, {TOPICS}) i) s"
    await asyncio.gather(
        run(f"insert into topics (id, qid, title) overriding system value select i, 'L' || i, {NAME} {names}"),
        run(f"insert into aliases (alias, topic_id, weight) select {NAME}, i, 1 {names}"),
        *[run(f"""insert into facts (id, topic_id, text, age_min, caution, score) overriding system value
                  select (t - 1) * 50 + k, t, 'Synthetic fact ' || k || ' of topic ' || t || ', padded to the length of a real fact.',
                         case when k % 3 = 0 then 9 else 6 end, (k % 5 = 0)::int, 1 - k / 100.0
                  from generate_series({a * step + 1}, {(a + 1) * step}) t, generate_series(1, 50) k""") for a in range(4)],
        # Reader i has already had the top facts of topic i % 200k + 1.
        *[run(f"""insert into seen select 'r' || i, i % {WITH_FACTS} + 1,
                  array(select (i % {WITH_FACTS})::bigint * 50 + g from generate_series(1, 5) g)
                  from generate_series({a * READERS // 2 + 1}, {(a + 1) * READERS // 2}) i""") for a in range(2)])
    print(f"rows in {time.time() - t:.0f}s", flush=True)
    await asyncio.gather(
        run("create index facts_ranked on facts (topic_id, score desc, id) where withdrawn_at is null", "vacuum analyze facts"),
        run("create index aliases_typos on aliases using gin (typos)", "vacuum analyze aliases"),
        run("vacuum analyze topics"), run("vacuum analyze seen"))
    await run("checkpoint")
    c = await asyncpg.connect(BASE + "facts_load")
    print(dict(await c.fetchrow("""select (select count(*) from topics) topics, (select count(*) from facts) facts,
        (select count(*) from seen) readers, pg_size_pretty(pg_database_size(current_database())) size,
        pg_size_pretty(pg_total_relation_size('facts')) facts_size, pg_size_pretty(pg_total_relation_size('aliases')) aliases_size,
        pg_size_pretty(pg_total_relation_size('seen')) seen_size""")))
    await c.close()
    print(f"done in {time.time() - t:.0f}s")


asyncio.run(main())
