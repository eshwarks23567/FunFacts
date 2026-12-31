"""Run: python -m tests.test_agent  (no network, no key: the model and Wikipedia are faked)."""
import asyncio
import json
from datetime import datetime, timezone

from app import agent, llm, wiki

PAGE = {"title": "Sloth", "edited": "2020-01-01T00:00:00Z", "text": "Sloths are slow animals that live in trees in the rainforest of South America.\n"
        "Sloths are almost helpless on the ground but are able to swim across wide rivers when they need to."}


def call(name, **args):
    return {"role": "assistant", "tool_calls": [{"id": "1", "function": {"name": name, "arguments": json.dumps(args)}}]}


async def run(replies, page=PAGE):
    offered, replies = [], list(replies)

    async def post(http, model, path, body):
        offered.append([t["function"]["name"] for t in body["tools"]])
        return {"choices": [{"message": replies.pop(0) if len(replies) > 1 else replies[0]}], "usage": {"prompt_tokens": 1000, "total_tokens": 1100}}

    async def get(http, **_):
        return {"search": [{"title": "Snail", "snippet": "a <b>slow</b> animal"}]}
    llm._post, wiki._get = post, get
    return await agent.verify(None, "Sloths can swim.", "able to swim", page), offered


async def main():
    read, search = call("read", title="sloth", about="swimming"), call("search", query="sloths swimming")
    yes, no = call("decide", verdict="approve", reason="It is so."), call("decide", verdict="refuse", reason="It is not.")
    r, offered = await run([read, search, yes])
    assert r["verdict"] == "approve" and [s["did"] for s in r["steps"]] == ["read", "search"] and r["usd"] > 0
    assert ["decide" in o for o in offered] == [False, False, True]  # it cannot decide before looking
    assert (await run([read, search, no]))[0]["verdict"] == "refuse"

    # Everything unexpected goes to an adult
    assert (await run([yes]))[0]["verdict"] == "ask_adult"  # tries to approve without looking, over and over
    assert (await run([search, yes]))[0]["verdict"] == "ask_adult"  # never read the source
    assert (await run([{"role": "assistant", "content": "approve"}]))[0]["verdict"] == "ask_adult"  # no tool used
    assert (await run([read, search, call("decide", verdict="publish it", reason="")]))[0]["verdict"] == "ask_adult"
    assert (await run([call("delete_everything"), read, search, no]))[0]["verdict"] == "refuse"
    fresh = PAGE | {"edited": datetime.now(timezone.utc).isoformat()}
    r, offered = await run([read, search, yes], fresh)
    assert r["verdict"] == "ask_adult" and offered == []  # somebody may have edited the page to fit the claim

    assert "swim" in agent.passages(PAGE["text"], "can sloths swim across rivers") and agent.passages("", "x") == "The page has no text."
    print("agent: all checks passed")


asyncio.run(main())
