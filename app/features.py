"""Facts and features from the keyword table (Rule Language §2).

Most features are one line in a table: (kind, event types, key, window, ...).
"""
from datetime import date, datetime

from .validation import MONEY_OUT


def get(event: dict, path: str):
    for part in path.split("."):
        if not isinstance(event, dict):
            return None
        event = event.get(part)
    return event


def _typed(v):
    """JSON-strict identity: 1, "1" and true are all different."""
    return (type(v).__name__, str(v))


def _time(event):
    return datetime.fromisoformat(event["ts"])


def _minutes(later, earlier) -> int:
    return int((_time(later) - _time(earlier)).total_seconds() // 60)


def _failed(e):
    return e.get("success") is False


def _succeeded(e):
    return e.get("success") is True


def _new_payee(e):
    return get(e, "counterparty.first_seen") is None


def _any(_):
    return True


TR, CASH, CARD, LOGIN = ("TRANSFER",), ("MFS_CASHOUT",), ("CARD_TXN",), ("LOGIN",)
ACC, CUS, CRD, DEV, PAYEE = "account_id", "customer.id", "card_id", "device_id", "counterparty.account_id"

# name: (kind, types, key, window_minutes, current_counts, field, filter)
WINDOWED = {
    "f.agents_90m": ("distinct", CASH, ACC, 90, True, "agent_id", _any),
    "f.bills_20m": ("count", ("BILL_PAY",), ACC, 20, False, None, _any),
    "f.card_30m": ("count", CARD, CRD, 30, False, None, _any),
    "f.card_cnt_5m": ("count", CARD, CRD, 5, False, None, _any),
    "f.card_count_10m": ("count", CARD, CRD, 10, False, None, _any),
    "f.card_max_120m": ("max", CARD, CRD, 120, True, "amount", _any),
    "f.card_max_30m": ("max", CARD, CRD, 30, False, "amount", _any),
    "f.card_txn_15m": ("count", CARD, CRD, 15, False, None, _any),
    "f.cash_count_60m": ("count", CASH, CUS, 60, False, None, _any),
    "f.cash_max_45m": ("max", CASH, ACC, 45, False, "amount", _any),
    "f.cashouts_10m": ("count", CASH, ACC, 10, False, None, _any),
    "f.cp_senders_30m": ("distinct", TR, PAYEE, 30, True, "account_id", _any),
    "f.cust_amt_60m": ("sum", TR + LOGIN, CUS, 60, False, "amount", _any),
    "f.dev_big_60m": ("count", TR + CASH, DEV, 60, False, None, lambda e: (e.get("amount") or 0) >= 10000),
    "f.dev_fail_30m": ("count", LOGIN, DEV, 30, False, None, _failed),
    "f.dev_people_60m": ("distinct", LOGIN + TR, DEV, 60, False, "customer.id", _any),
    "f.devices_60m": ("distinct", LOGIN, CUS, 60, False, "device_id", _any),
    "f.failed_25m": ("count", LOGIN, CUS, 25, False, None, _failed),
    "f.out_cnt_60m": ("count", MONEY_OUT, ACC, 60, False, None, _any),
    "f.out_new_sum_90m": ("sum", TR, ACC, 90, False, "amount", _new_payee),
    "f.out_sum_30m_inc": ("sum", MONEY_OUT, ACC, 30, True, "amount", _any),
    "f.payers_60m": ("distinct", TR, PAYEE, 60, False, "account_id", _any),
    "f.senders_15m": ("distinct", TR, PAYEE, 15, True, "account_id", _any),
    "f.senders_to_cp_60m": ("distinct", TR, PAYEE, 60, True, "account_id", _any),
    "f.small_card_10m": ("count", CARD, CRD, 10, False, None, lambda e: e.get("amount") is not None and e["amount"] <= 100),
    "f.tr_max_60m": ("max", TR, ACC, 60, False, "amount", _any),
}
for n in (20, 30, 45, 60):
    WINDOWED[f"f.failed_logins_{n}m"] = ("count", LOGIN, CUS, n, False, None, _failed)
for n in (10, 15, 20, 25, 30):
    WINDOWED[f"f.out_count_{n}m"] = ("count", MONEY_OUT, ACC, n, False, None, _any)
for n in (15, 30, 60, 90):
    WINDOWED[f"f.out_sum_{n}m"] = ("sum", MONEY_OUT, ACC, n, False, "amount", _any)

# Value taken from the latest earlier event: name: (types, key, field)
LATEST = {
    "f.last_memo": (TR, ACC, "memo"),
    "f.last_out_memo": (TR + CASH, ACC, "memo"),
    "f.last_reset_method": (("PASSWORD_RESET",), CUS, "method"),
    "f.new_device": (("DEVICE_CHANGE",), CUS, "new_device_id"),
}
# Minutes since the latest earlier event: name: (types, key, filter)
SINCE = {
    "f.mins_since_device_change": (("DEVICE_CHANGE",), CUS, _any),
    "f.mins_since_fail": (LOGIN, CUS, _failed),
    "f.mins_since_login": (LOGIN, CUS, _succeeded),
    "f.mins_since_out": (MONEY_OUT, ACC, _any),
    "f.mins_since_reset": (("PASSWORD_RESET",), CUS, _any),
    "f.mins_since_sim_swap": (("SIM_SWAP",), CUS, _any),
}
BUILTINS = {
    "account.balance", "txn.hour", "txn.geo_is_home", "txn.amount_pct_of_monthly_avg",
    "counterparty.is_new", "counterparty.first_seen_days", "counterparty.confirmed_fraud",
    "counterparty.mins_since_beneficiary_add",
}
KNOWN = BUILTINS | set(WINDOWED) | set(LATEST) | set(SINCE)


def _matching(history, types, path, value):
    wanted = _typed(value)
    for past in history:
        if past["type"] in types:
            other = get(past, path)
            if other is not None and _typed(other) == wanted:
                yield past


def _windowed(name, event, history):
    kind, types, key, window, current_counts, field, keep = WINDOWED[name]
    value = get(event, key)
    if value is None:
        return None
    candidates = history + [event] if current_counts else history
    rows = [e for e in _matching(candidates, types, key, value)
            if 0 <= (_time(event) - _time(e)).total_seconds() <= window * 60 and keep(e)]
    if kind == "count":
        return len(rows)
    values = [v for v in (get(e, field) for e in rows) if v is not None]
    if kind == "distinct":
        return len({_typed(v) for v in values})
    if kind == "sum":
        return sum(values)
    return max(values) if values else None


def _builtin(name, event, state):
    money_out, transfer = event["type"] in MONEY_OUT, event["type"] == "TRANSFER"
    if name.startswith("txn.") or name == "account.balance":
        if not money_out:
            return None
        if name == "account.balance":
            return state.balances[event["account_id"]]
        if name == "txn.hour":
            return _time(event).hour
        if name == "txn.geo_is_home":
            return None if event.get("geo") is None else event["geo"] == event["customer"]["home_geo"]
        return event["amount"] * 100 // max(1, event["customer"]["avg_monthly_out"])
    if not transfer:
        return None
    payee = event["counterparty"]
    if name == "counterparty.is_new":
        return payee["first_seen"] is None
    if name == "counterparty.first_seen_days":
        if payee["first_seen"] is None:
            return None
        return (_time(event).date() - date.fromisoformat(payee["first_seen"])).days
    if name == "counterparty.confirmed_fraud":
        return payee["account_id"] in state.fraud_payees
    adds = [e for e in _matching(state.history, ("BENEFICIARY_ADD",), CUS, event["customer"]["id"])
            if e["beneficiary"]["account_id"] == payee["account_id"]]
    return _minutes(event, adds[-1]) if adds else None


def fact(name: str, event: dict, state):
    """Value of one fact for this event, or None when it is missing."""
    if name.startswith("event."):
        return get(event, name[6:])
    if name in BUILTINS:
        return _builtin(name, event, state)
    if name in WINDOWED:
        return _windowed(name, event, state.history)
    spec = LATEST.get(name) or SINCE.get(name)
    if not spec:
        return None
    types, key, last = spec
    value = get(event, key)
    if value is None:
        return None
    rows = list(_matching(state.history, types, key, value))
    if name in SINCE:
        rows = [e for e in rows if last(e)]
        return _minutes(event, rows[-1]) if rows else None
    return get(rows[-1], last) if rows else None
