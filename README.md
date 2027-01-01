# Verified fun facts

Live: https://funfacts-alpha.vercel.app

Takes a topic and returns short facts for readers aged 6 to 12, each with the evidence behind it, and serves them from a catalogue.

The [design note](docs/design-note.pdf) covers the design, trade-offs, benchmark, evaluation, running cost and known failures. [samples/facts.jsonl](samples/facts.jsonl) has ten topics of output, one candidate per line, kept and rejected. [docs/demo.mp4](docs/demo.mp4) shows it running, in about 2 minutes.

| Measured | Result |
|---|---|
| Kept facts that are true and safe | 99%, 84 of 85 (95% interval 94 to 100%), checked by a model from another maker |
| Good facts that were kept | 79%, 84 of 106 (71 to 86%) |
| Cost per 1,000 kept facts | $0.17 at published prices (the runs used free tiers) |
| False facts from readers the agent would publish | 0 of 20 planted ones (95% interval 0 to 16%). It published all 20 real ones |
| A new topic, start to finish | 5.5 to 7.4 seconds on the live site (four topics) |
| Fetch latency | Median 3 ms at 500 and 1,000 a second. The 50 ms target at 2,000 a second is **not met** on one laptop |

## Run it

Needs Docker, and Python 3.12 for the tests.

```
docker compose up -d db
docker compose exec -T db psql -U postgres -d facts < app/schema.sql
docker compose up -d api
```

Set `GEMINI_API_KEY` first (a free key from aistudio.google.com works). Then open http://127.0.0.1:8200. If you run your own copy, set `WIKI_CONTACT` to your website or email: Wikipedia requires contact details from automated clients.

| Request | What it does |
|---|---|
| `POST /api/generate` with `{"topic": "octopus"}` | Runs the pipeline: kept facts, rejects with reasons, evidence and cost |
| `GET /api/facts?topic=cow&reader=r1&age=6-8&safety=strict&n=5` | Best facts this reader has not seen |
| `GET /api/today` | The fun fact of the day, with its evidence |
| `POST /api/submissions` with `fact`, `source`, `quote` | Checks a reader's own fact against the Wikipedia page they name, then an agent publishes it, refuses it, or leaves it to an adult. Says whether it is true first, then gives a fun score out of 5; a true fact scoring under 3 is not published |
| `GET /api/submissions`, `POST /api/submissions/{id}` with `{"approve": true}` | The facts the agent was unsure about, and an adult's answer. Both need the `X-Admin-Token` header |
| `GET /api/facts/{id}/audit` | Evidence, check results, cost, and withdrawal reason |
| `POST /api/facts/{id}/withdraw` | Pulls a fact. Needs the `X-Admin-Token` header |

## Test it

```
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt     # .venv/bin/python on Mac and Linux
.venv/Scripts/python -m tests.test_gates
.venv/Scripts/python -m tests.test_pipeline
.venv/Scripts/python -m tests.test_catalogue
.venv/Scripts/python -m tests.test_agent
```

## Load test

`loadtest/seed.py` fills a separate database with 1M topics, 10M facts and 5M reader histories (about 12 minutes).

```
.venv/Scripts/python -m loadtest.seed
docker compose -f docker-compose.yml -f docker-compose.load.yml up -d api
docker run --rm -i --network adiiva_default -e URL=http://api:8000 grafana/k6 run - < loadtest/mix.js
```

**Results so far.** Target: 99th percentile under 50 ms at 2,000 a second. **Not met yet.** Times are measured in the API.

| Rate | Length | Median | 95th | 99th | Notes |
|---|---|---|---|---|---|
| 500/s | 12 s | 2.9 ms | 6.4 ms | 18.6 ms | Warm cache, 2 GB database memory |
| 500/s | 40 s | 3.0 ms | 9.4 ms | 58.3 ms | Straight after a database restart |
| 1,000/s | 15 s | 3.3 ms | 17.7 ms | 35.6 ms | |
| 1,000/s | 45 s | 3.2 ms | 29.3 ms | 103.3 ms | |
| 2,000/s | 15 s | 394 ms | 1,659 ms | 2,691 ms | Saturated: about 1,550/s served |

The API, Postgres and the load generator all shared one laptop (Core i5-12450H, 12 threads, 7.6 GB for Docker). A fetch costs about 1.6 ms of CPU in the API and 2.4 ms in Postgres. The first version managed 256/s. What helped: one database round trip per fetch, a typo index, and not waiting for the disk on reader-history writes. A database crash can therefore lose about the last half second of histories.

About 2% of misspelt synthetic names match a different, equally close name.

## Benchmark and evaluation

Each script says how it works at the top. Results are saved in `eval/`, so `--report` prints them without calling a model.

| Command | What it measures |
|---|---|
| `python -m eval.drafters --report` | Drafting models |
| `python -m eval.judges --report` | Judge models, on planted errors |
| `python -m eval.audit --report` | Precision and recall |
| `python -m eval.repeats` | The repeat cut-off. Add `--model` for the backup check |
| `python -m eval.agent --report` | How often the agent publishes real facts and planted false ones |
| `python -m eval.rerun` | How alike two runs are |
| `python -m eval.sample` | Writes the sample output |

## Built with

Python, FastAPI, asyncpg, Postgres 17 with pgvector, k6, Docker, Wikipedia, Google Gemini and Gemma models, NVIDIA Nemotron through OpenRouter, Vercel, Neon. The typeface is Andika by SIL (Open Font License). The page motion follows ideas from React Bits, rewritten in plain CSS and script. Claude Code (Claude Opus 5.6) was used to write the code and tests.
