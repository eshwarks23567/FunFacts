create extension if not exists vector;
create extension if not exists fuzzystrmatch;

-- The name, and the name with each single letter removed, as hashes. Two spellings one typo apart
-- always share a hash, so a misspelling is an index lookup and not a scan of similar names.
create or replace function typo_keys(s text) returns int[] language sql immutable parallel safe as $$
  select case when length(s) between 4 and 40 then
    (select array_agg(distinct hashtext(left(s, greatest(i - 1, 0)) || substr(s, i + 1))) from generate_series(0, length(s)) i)
  end
$$;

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
  typos int[] generated always as (typo_keys(alias)) stored,
  primary key (alias, topic_id)
);
create index if not exists aliases_typos on aliases using gin (typos);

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

-- One row per pipeline run. A rerun on an unchanged page returns the same facts, and the row count is the daily cap.
create table if not exists runs (
  id bigint generated always as identity primary key,
  qid text,
  revision bigint,
  models text not null,
  result jsonb,                          -- null while running, or if the run failed
  at timestamptz not null default now()
);
create index if not exists runs_page on runs (qid, revision) where result is not null;
create index if not exists runs_at on runs (at);

-- The fun fact of the day: one row per day, so everyone sees the same fact and none comes round again early.
create table if not exists daily (
  day date primary key default current_date,
  fact_id bigint not null references facts
);

-- Facts sent in by readers. After the checks an agent approves or refuses each one. 'waiting' means it was unsure, so an adult decides.
create table if not exists submissions (
  id bigint generated always as identity primary key,
  fact text not null,
  status text not null default 'checking' check (status in ('checking', 'refused', 'waiting', 'approved', 'declined')),
  result jsonb,
  at timestamptz not null default now()
);
create index if not exists submissions_at on submissions (at);

-- The whole fetch in one round trip: match the topic, pick the best unseen facts, record them as seen.
create or replace function fetch_facts(p_names text[], p_reader text, p_age int, p_caution int, p_n int, p_topic bigint)
returns json language plpgsql as $$
declare
  q text := p_names[1];
  name text;
  meanings bigint[];
  old bigint[];
  picked bigint[];
  topics_json json;
begin
  select a.alias into name from aliases a where a.alias = any (p_names)
    order by array_position(p_names, a.alias) limit 1;
  if name is null and length(q) between 4 and 40 then
    -- Short words allow a missing, extra or swapped letter, never a replaced one: "mouse" is not "moose".
    select a.alias into name from aliases a
      where a.typos && typo_keys(q)
        and (case when length(q) < 6 then length(a.alias) <> length(q) and levenshtein(a.alias, q) = 1
                  else levenshtein(a.alias, q) <= 2 end
             or exists (select from generate_series(1, length(q) - 1) i
                        where a.alias = overlay(q placing reverse(substr(q, i, 2)) from i for 2)))
      -- A swap counts as two edits, so put it level with one: same letters, same length.
      order by levenshtein(a.alias, q) - (length(a.alias) = length(q) and translate(a.alias, q, '') = ''
                                          and translate(q, a.alias, '') = '')::int, a.weight desc, a.alias limit 1;
  end if;
  if name is null then
    insert into wanted_topics (name) values (left(q, 80)) on conflict on constraint wanted_topics_pkey
      do update set asked = wanted_topics.asked + 1;
    return json_build_object('status', 'preparing', 'facts', '[]'::json,
      'message', 'No facts about this yet. We are looking for some.');
  end if;

  meanings := array(select a.topic_id from aliases a where a.alias = name order by a.weight desc, a.topic_id limit 10);
  if p_topic is not null then
    if p_topic <> all (meanings) then return json_build_object('status', 'unknown_meaning', 'facts', '[]'::json); end if;
    meanings := p_topic || array_remove(meanings, p_topic);
  end if;
  select json_agg(json_build_object('id', t.id, 'title', t.title, 'description', t.description) order by m.n) into topics_json
    from unnest(meanings) with ordinality m(id, n) join topics t on t.id = m.id;

  -- The lock stops two simultaneous requests from one reader getting the same fact.
  perform pg_advisory_xact_lock(hashtextextended(p_reader || ':' || meanings[1], 0));
  select s.fact_ids into old from seen s where s.reader_id = p_reader and s.topic_id = meanings[1];
  picked := array(select f.id from facts f
    where f.topic_id = meanings[1] and f.withdrawn_at is null and f.age_min <= p_age and f.caution <= p_caution
      and f.id <> all (coalesce(old, '{}'))
    order by f.score desc, f.id limit p_n);
  if cardinality(picked) > 0 then
    -- Do not wait for the disk on history writes, this transaction only. Nearly 3x the throughput here.
    -- A database crash can lose about the last half second of histories, so a repeat is possible then.
    perform set_config('synchronous_commit', 'off', true);
    insert into seen values (p_reader, meanings[1], picked)
      on conflict (reader_id, topic_id) do update set fact_ids = seen.fact_ids || excluded.fact_ids;
  end if;
  return json_build_object(
    'status', case when cardinality(picked) > 0 then 'ok'
                   when exists (select from facts f where f.topic_id = meanings[1]) then 'no_new_facts' else 'preparing' end,
    'message', case when cardinality(picked) = 0 then 'Nothing new here right now.' end,
    'matched', name, 'topic', topics_json -> 0,
    'other_meanings', (select coalesce(json_agg(e.value), '[]') from json_array_elements(topics_json) with ordinality e(value, n) where e.n > 1),
    'facts', (select coalesce(json_agg(json_build_object('id', f.id, 'text', f.text, 'score', f.score, 'age_min', f.age_min,
        'caution', f.caution) order by f.score desc, f.id), '[]') from facts f where f.id = any (picked)));
end $$;
