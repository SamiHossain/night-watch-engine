"""Request validation. An invalid event changes no state."""
import json
import re
from datetime import date, datetime

MONEY_OUT = ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY")
MONEY_IN = ("SALARY_CREDIT", "REMITTANCE_IN")


class ApiError(Exception):
    def __init__(self, code: str, status: int = 400):
        self.code, self.status = code, status


def _bad():
    raise ApiError("INVALID_FIELD")


def string(v):
    if not isinstance(v, str):
        _bad()


def boolean(v):
    if not isinstance(v, bool):
        _bad()


def integer(minimum):
    def check(v):
        if type(v) is not int or v < minimum:
            _bad()
    return check


def enum(*values):
    def check(v):
        if not isinstance(v, str) or v not in values:
            _bad()
    return check


def timestamp(v):
    if not isinstance(v, str) or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+06:00", v):
        _bad()
    try:
        datetime.fromisoformat(v)
    except ValueError:
        _bad()


def date_or_null(v):
    if v is None:
        return
    if not isinstance(v, str) or not re.fullmatch(r"\d{4}-\d\d-\d\d", v):
        _bad()
    try:
        date.fromisoformat(v)
    except ValueError:
        _bad()


class Nullable:
    """The key must exist, but null is a legal value."""
    def __init__(self, check):
        self.check = check


def obj(schema):
    def check(v):
        if not isinstance(v, dict):
            _bad()
        for key, rule in schema.items():
            if isinstance(rule, Nullable):
                if key not in v:
                    raise ApiError("MISSING_FIELD")
                rule.check(v[key])
            elif v.get(key) is None:
                raise ApiError("MISSING_FIELD")
            else:
                rule(v[key])
    return check


def array(item):
    def check(v):
        if not isinstance(v, list):
            _bad()
        for x in v:
            item(x)
    return check


CUSTOMER = obj({
    "id": string,
    "segment": enum("STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"),
    "age_band": enum("18-25", "26-35", "36-45", "46-59", "60+"),
    "account_age_days": integer(0),
    "last_active_days": integer(0),
    "avg_monthly_out": integer(0),
    "home_geo": string,
})
PAYEE = {"account_id": string, "bank": string, "name": string}
RULESET = obj({"version": string, "default": obj({"decision": string, "reason": string}),
               "rules": array(obj({"id": string, "priority": integer(-10**18),
                                   "enabled": boolean, "text": string}))})
CONFIG = obj({
    "night_start": timestamp, "night_end": timestamp,
    "hold_capacity_per_hour": integer(0), "gap_timeout_ms": integer(0),
    "accounts": array(obj({"account_id": string, "customer_id": string, "balance": integer(0)})),
    "rules": RULESET,
})

C = {"customer": CUSTOMER}
MONEY = {**C, "account_id": string, "amount": integer(1)}
FIELDS = {
    "SESSION_START": {"config": CONFIG},
    "SESSION_END": {},
    "RULES_UPDATE": {"rules": RULESET},
    "ANALYST_VERDICT": {"ref_seq": integer(1), "verdict": enum("FRAUD", "LEGIT")},
    "LOGIN": {**C, "device_id": string, "geo": string, "success": boolean},
    "SIM_SWAP": C,
    "DEVICE_CHANGE": {**C, "old_device_id": string, "new_device_id": string},
    "PASSWORD_RESET": {**C, "device_id": string, "method": string},
    "BENEFICIARY_ADD": {**C, "beneficiary": obj(PAYEE)},
    "TRANSFER": {**MONEY, "rail": enum("NPSB", "BEFTN", "RTGS", "INTERNAL"), "device_id": string,
                 "geo": string, "counterparty": obj({**PAYEE, "first_seen": Nullable(date_or_null)})},
    "MFS_CASHOUT": {**MONEY, "agent_id": string, "geo": string},
    "CARD_TXN": {**MONEY, "card_id": string, "entry_mode": enum("ONLINE", "POS"),
                 "merchant": obj({"id": string, "category": string, "country": string})},
    "BILL_PAY": {**MONEY, "biller_category": string},
    "SALARY_CREDIT": {**MONEY, "source": string},
    "REMITTANCE_IN": {**MONEY, "source_country": string},
}
ENVELOPE = obj({"session_id": string, "seq": integer(1), "type": string,
                "ts": timestamp, "received_at": timestamp})


def _reject_constant(_):
    raise ValueError("NaN and Infinity are not JSON")


def parse(raw: bytes) -> dict:
    try:
        body = json.loads(raw, parse_constant=_reject_constant)
    except (ValueError, RecursionError):
        raise ApiError("MALFORMED_JSON")
    if not isinstance(body, dict):
        raise ApiError("MALFORMED_JSON")
    ENVELOPE(body)
    if body["type"] not in FIELDS:
        raise ApiError("UNKNOWN_TYPE")
    obj(FIELDS[body["type"]])(body)
    if body.get("memo") is not None:
        string(body["memo"])
    if body["type"] == "SESSION_START" and body["seq"] != 1:
        _bad()
    return body
