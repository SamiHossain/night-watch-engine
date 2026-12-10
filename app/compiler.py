"""Turn the desk's spoken English into exact rules with an LLM.

The LLM only translates. It never makes a decision. Its output is validated,
cached by rule text, and then executed by app/rules.py.
"""
import asyncio
import json
import logging
import os
import re

import httpx

from .features import KNOWN
from .prompt import SYSTEM_PROMPT

log = logging.getLogger("compiler")
OPS = {"eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any", "is_missing"}
DECISIONS = {"APPROVE", "HOLD", "DECLINE"}
REASONS = {"ACCOUNT_TAKEOVER", "MULE_ACTIVITY", "SOCIAL_ENGINEERING_SCAM",
           "CARD_TESTING", "DORMANT_REACTIVATION", "NONE"}
BUDGET_SECONDS = 6.5
HEDGE_SECONDS = 3.0
_cache: dict[str, dict] = {}


class CompileError(Exception):
    pass


def providers():
    found = []
    if os.getenv("GEMINI_API_KEY"):
        found.append(("https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
                      os.environ["GEMINI_API_KEY"], os.getenv("GEMINI_MODEL", "gemini-3.8-flash")))
    if os.getenv("GROQ_API_KEY"):
        found.append(("https://api.groq.com/openai/v1/chat/completions",
                      os.environ["GROQ_API_KEY"], os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")))
    return found


def check_condition(c, depth=0):
    if not isinstance(c, dict) or depth > 12:
        raise CompileError("bad condition")
    for key in ("all", "any"):
        if key in c:
            if not isinstance(c[key], list):
                raise CompileError("bad group")
            for child in c[key]:
                check_condition(child, depth + 1)
            return
    if "not" in c:
        check_condition(c["not"], depth + 1)
    elif not (isinstance(c.get("fact"), str) and c.get("op") in OPS):
        raise CompileError("bad leaf")
    elif not (c["fact"] in KNOWN or c["fact"].startswith(("event.", "unknown"))):
        raise CompileError(f"invented keyword {c['fact']}")


def check_rule(r) -> dict:
    try:
        check_condition(r["when"])
        then = r["then"]
        if then["decision"] not in DECISIONS or then["reason"] not in REASONS:
            raise CompileError("bad outcome")
        return {"when": r["when"], "stop": bool(r["stop"]),
                "then": {"decision": then["decision"], "reason": then["reason"],
                         "freeze": bool(then.get("freeze", False))}}
    except (KeyError, TypeError) as exc:
        raise CompileError(f"bad rule shape: {exc}")


async def _ask(client, provider, texts):
    url, key, model = provider
    response = await client.post(url, headers={"Authorization": f"Bearer {key}"}, json={
        "model": model,
        "temperature": 0,
        "reasoning_effort": "low",
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps({"texts": texts}, ensure_ascii=False)},
        ],
    })
    response.raise_for_status()
    content = response.json()["choices"][0]["message"]["content"]
    content = re.sub(r"^```(?:json)?|```$", "", content.strip()).strip()
    rules = json.loads(content)["rules"]
    if len(rules) != len(texts):
        raise CompileError("wrong number of rules")
    return [check_rule(r) for r in rules]


async def _hedged(texts):
    """Ask the first provider; if slow or failing, also ask the next. First valid answer wins."""
    queue = providers()
    if not queue:
        raise CompileError("no LLM API key configured")
    if len(queue) == 1:
        queue = queue * 2  # one retry on the same provider
    async with httpx.AsyncClient(timeout=BUDGET_SECONDS) as client:
        running = set()
        try:
            while queue or running:
                if queue:
                    running.add(asyncio.create_task(_ask(client, queue.pop(0), texts)))
                done, running = await asyncio.wait(
                    running, timeout=HEDGE_SECONDS if queue else None,
                    return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    if task.exception() is None:
                        return task.result()
                    log.warning("LLM attempt failed: %r", task.exception())
        finally:
            for task in running:
                task.cancel()
    raise CompileError("all LLM attempts failed")


async def compile_ruleset(ruleset: dict) -> dict:
    texts = list(dict.fromkeys(r["text"] for r in ruleset["rules"] if r["enabled"]))
    missing = [t for t in texts if t not in _cache]
    if missing:
        try:
            compiled = await asyncio.wait_for(_hedged(missing), BUDGET_SECONDS)
        except asyncio.TimeoutError:
            raise CompileError("compile timed out")
        _cache.update(zip(missing, compiled))
        for text, rule in zip(missing, compiled):
            log.info("COMPILED %s => %s", text, json.dumps(rule, ensure_ascii=False))
    return {"default": ruleset["default"],
            "rules": [{**_cache[r["text"]], "id": r["id"], "priority": r["priority"], "enabled": True}
                      for r in ruleset["rules"] if r["enabled"]]}
