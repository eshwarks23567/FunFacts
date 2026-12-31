create extension if not exists vector;
create extension if not exists pg_trgm;
create extension if not exists fuzzystrmatch;

create table if not exists topics (
  id bigint generated always as identity primary key,
  qid text unique,                       -- Wikidata id: one per real-world thing
  title text not null,
  description text not null default ''   -- tells two Mercurys apart
);

-- Every way people write a topic. One alias may point at several topics.
create table if not exists aliases (
  alias text not null,
  topic_id bigint not null references topics on delete cascade,
  weight real not null default 1,        -- how likely this meaning is
  primary key (alias, topic_id)
);
create index if not exists aliases_trgm on aliases using gin (alias gin_trgm_ops);

-- Hot table: only what a fetch needs. Evidence lives in fact_audit.
create table if not exists facts (
  id bigint generated always as identity primary key,
  topic_id bigint not null references topics,
  text text not null check (char_length(text) <= 140),
  age_min smallint not null check (age_min between 6 and 12),
  caution smallint not null check (caution in (0, 1)),  -- 0 gentle, 1 mentions danger or death
  score real not null,
  embedding halfvec(256),
  withdrawn_at timestamptz
);
create index if not exists facts_ranked on facts (topic_id, score desc, id) where withdrawn_at is null;

create table if not exists fact_audit (
  fact_id bigint primary key references facts,
  evidence jsonb not null,
  checks jsonb not null,
  cost_usd numeric(12, 9) not null,
  created_at timestamptz not null default now()
);

create table if not exists withdrawals (
  fact_id bigint primary key references facts,
  reason text not null,
  withdrawn_by text not null,
  at timestamptz not null default now()
);

-- One row per reader and topic, not per fact shown: about 50x fewer rows.
create table if not exists seen (
  reader_id text not null,
  topic_id bigint not null,
  fact_ids bigint[] not null,
  primary key (reader_id, topic_id)
);

create table if not exists wanted_topics (
  name text primary key,
  asked int not null default 1,
  status text not null default 'queued',
  first_asked timestamptz not null default now()
);

-- Pick the best unseen facts and record them as seen, in one round trip.
-- The lock stops two simultaneous requests from one reader getting the same fact.
create or replace function fetch_facts(p_reader text, p_topic bigint, p_age int, p_caution int, p_n int)
returns table (id bigint, text text, score real, age_min smallint, caution smallint)
language plpgsql as $$
#variable_conflict use_column
declare
  old bigint[];
  picked bigint[];
begin
  perform pg_advisory_xact_lock(hashtextextended(p_reader || ':' || p_topic, 0));
  select s.fact_ids into old from seen s where s.reader_id = p_reader and s.topic_id = p_topic;
  select array_agg(x.id) into picked from (
    select f.id from facts f
    where f.topic_id = p_topic and f.withdrawn_at is null
      and f.age_min <= p_age and f.caution <= p_caution
      and f.id <> all (coalesce(old, '{}'))
    order by f.score desc, f.id limit p_n) x;
  if picked is null then return; end if;
  insert into seen values (p_reader, p_topic, picked)
    on conflict (reader_id, topic_id) do update set fact_ids = seen.fact_ids || excluded.fact_ids;
  return query select f.id, f.text, f.score, f.age_min, f.caution
    from facts f where f.id = any (picked) order by f.score desc, f.id;
end $$;
