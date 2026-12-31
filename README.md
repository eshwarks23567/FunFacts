# Verified fun facts

Takes a topic and returns short facts for readers aged 6 to 12, each with the evidence behind it, and serves them from a catalogue.

**Status:** the catalogue (Part 2) and the model-free fact checks work and are tested. The model steps of the pipeline (Part 1) and the benchmark (Part 3) are not built yet.

## Run it

Needs Docker, and Python 3.12 for the tests.

```
docker compose up -d db api
docker compose exec -T db psql -U postgres -d facts < app/schema.sql
```

Then open http://127.0.0.1:8200/docs.

| Request | What it does |
|---|---|
| `GET /api/facts?topic=cow&reader=r1&age=6-8&safety=strict&n=5` | Best facts this reader has not seen |
| `GET /api/facts/{id}/audit` | Evidence, check results, cost, and withdrawal reason |
| `POST /api/facts/{id}/withdraw` | Pulls a fact. Needs the `X-Admin-Token` header |

## Test it

```
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt     # .venv/bin/python on Mac and Linux
.venv/Scripts/python -m tests.test_gates
.venv/Scripts/python -m tests.test_catalogue
```

## Load test

`loadtest/seed.py` fills a separate database with 1M topics, 10M facts and 5M reader histories (about 8 minutes).

```
.venv/Scripts/python -m loadtest.seed
docker compose -f docker-compose.yml -f docker-compose.load.yml up -d api
docker run --rm -i --network adiiva_default -e URL=http://api:8000 grafana/k6 run - < loadtest/mix.js
```

## Built with

Python, FastAPI, asyncpg, Postgres 17 with pgvector and pg_trgm, k6, Docker, Wikipedia. Claude Code (Claude Opus 5.6) was used to write the code and tests.
