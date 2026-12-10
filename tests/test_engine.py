"""Offline tests: the LLM is replaced by the official compiled rules of night P-03."""
import copy

from fastapi.testclient import TestClient

from app import compiler
from app.main import app
from tests.replay import replay


def leaf(fact, op, value):
    return {"fact": fact, "op": op, "value": value}


ATO_02 = {"when": {"all": [
    leaf("f.mins_since_sim_swap", "lte", 60), leaf("counterparty.is_new", "eq", True),
    {"any": [leaf("event.amount", "gte", 50000), leaf("f.out_count_10m", "gte", 1)]}]},
    "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True}, "stop": True}
ATO_03 = {"when": {"all": [
    leaf("f.failed_logins_45m", "gte", 2), leaf("f.mins_since_sim_swap", "lte", 60)]},
    "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False}, "stop": False}


async def fake_llm(texts):
    return [copy.deepcopy(ATO_03 if "log in" in t else ATO_02) for t in texts]


def test_practice_night(monkeypatch):
    monkeypatch.setattr(compiler, "_hedged", fake_llm)
    with TestClient(app) as client:
        assert replay(client) == 0


def test_errors():
    with TestClient(app) as client:
        assert client.post("/decide", content=b"{oops").json() == {"error": "MALFORMED_JSON"}
        assert client.post("/decide", json={"seq": 1}).json() == {"error": "MISSING_FIELD"}
        event = {"session_id": "nope", "seq": 2, "type": "SESSION_END",
                 "ts": "2026-12-10T23:00:00+06:00", "received_at": "2026-12-10T23:00:00+06:00"}
        assert client.post("/decide", json=event).json() == {"error": "UNKNOWN_SESSION"}
        assert client.post("/decide", json={**event, "type": "X"}).json() == {"error": "UNKNOWN_TYPE"}
