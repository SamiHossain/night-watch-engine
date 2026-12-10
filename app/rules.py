"""Evaluating compiled rules. Pure functions: no I/O, no LLM."""
import unicodedata

from . import features

SEVERITY = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}


def _int(v):
    return type(v) is int


def _same(a, b):
    return type(a) is type(b) and a == b


def _fold(s):
    return unicodedata.normalize("NFC", s).lower()


def compare(actual, op, value) -> bool:
    if op == "is_missing":
        return actual is None
    if actual is None:
        return False
    if op in ("eq", "neq"):
        if type(actual) is not type(value):
            return False
        return (actual == value) == (op == "eq")
    if op in ("gt", "gte", "lt", "lte"):
        if not (_int(actual) and _int(value)):
            return False
        return {"gt": actual > value, "gte": actual >= value,
                "lt": actual < value, "lte": actual <= value}[op]
    if not isinstance(value, list):
        return False
    if op in ("in", "not_in"):
        return any(_same(actual, x) for x in value) == (op == "in")
    if op == "contains_any":
        return isinstance(actual, str) and any(
            isinstance(x, str) and _fold(x) in _fold(actual) for x in value)
    return False


def holds(condition, facts) -> bool:
    if "all" in condition:
        return all(holds(c, facts) for c in condition["all"])
    if "any" in condition:
        return any(holds(c, facts) for c in condition["any"])
    if "not" in condition:
        return not holds(condition["not"], facts)
    return compare(facts.get(condition["fact"]), condition["op"], condition.get("value"))


def names_in(condition):
    for key in ("all", "any"):
        if key in condition:
            for child in condition[key]:
                yield from names_in(child)
            return
    if "not" in condition:
        yield from names_in(condition["not"])
    else:
        yield condition["fact"]


def evaluate(ruleset, event, state):
    """Return (decision, reasons, matched_ids, freeze, facts_to_echo)."""
    live = sorted((r for r in ruleset["rules"] if r["enabled"]),
                  key=lambda r: (r["priority"], r["id"]))
    names = [n for r in live for n in names_in(r["when"])]
    values = {n: features.fact(n, event, state) for n in dict.fromkeys(names)}
    matched = []
    for rule in live:
        if holds(rule["when"], values):
            matched.append(rule)
            if rule["stop"]:
                break
    echo = {n: v for n, v in values.items() if n in features.KNOWN}
    if not matched:
        default = ruleset["default"]
        return default["decision"], [default["reason"]], [], False, echo

    # Assumption: the strictest matched decision wins; its rules give the reasons.
    decision = max((r["then"]["decision"] for r in matched), key=SEVERITY.__getitem__)
    reasons = list(dict.fromkeys(
        r["then"]["reason"] for r in matched
        if r["then"]["decision"] == decision and r["then"]["reason"] != "NONE")) or ["NONE"]
    freeze = decision == "DECLINE" and any(
        r["then"]["decision"] == "DECLINE" and r["then"].get("freeze") for r in matched)
    return decision, reasons, [r["id"] for r in matched], freeze, echo
