"""One Session per night: ordering, idempotency, ledger and the decision pipeline.

Runs on a single asyncio event loop. All state changes happen inside one worker
task per session, so two requests can never spend the same money.
"""
import asyncio
import logging

from . import rules
from .compiler import CompileError, compile_ruleset
from .validation import MONEY_IN, MONEY_OUT, ApiError

log = logging.getLogger("engine")


def ack():
    return 200, {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}


class Pending:
    def __init__(self, event, compile_task):
        loop = asyncio.get_running_loop()
        self.event, self.compile_task = event, compile_task
        self.arrived = loop.time()
        self.result = loop.create_future()


class Session:
    def __init__(self, config):
        self.gap = config["gap_timeout_ms"] / 1000
        self.capacity = config["hold_capacity_per_hour"]
        self.balances = {a["account_id"]: a["balance"] for a in config["accounts"]}
        self.ruleset = {"default": config["rules"]["default"], "rules": []}
        self.frozen, self.fraud_payees = set(), set()
        self.holds_used, self.open_holds = {}, {}
        self.history, self.by_seq = [], {}
        self.done, self.pending = {}, {}      # seq -> (event, response) / Pending
        self.next_seq = 1
        self.wake = asyncio.Event()
        self.worker = asyncio.create_task(self._run())

    async def submit(self, event):
        seq = event["seq"]
        if seq in self.done:
            first, response = self.done[seq]
            if first != event:
                raise ApiError("PAYLOAD_MISMATCH", 409)
            return response
        if seq in self.pending:
            if self.pending[seq].event != event:
                raise ApiError("PAYLOAD_MISMATCH", 409)
            return await asyncio.shield(self.pending[seq].result)
        if seq < self.next_seq:
            raise ApiError("STALE_SEQ", 409)
        item = self.pending[seq] = Pending(event, self._start_compile(event))
        self.wake.set()
        return await asyncio.shield(item.result)

    def _start_compile(self, event):
        """Compile on arrival, so translation overlaps with any wait for earlier events."""
        if event["type"] == "SESSION_START":
            return asyncio.create_task(compile_ruleset(event["config"]["rules"]))
        if event["type"] == "RULES_UPDATE":
            return asyncio.create_task(compile_ruleset(event["rules"]))
        return None

    async def _run(self):
        loop = asyncio.get_running_loop()
        while True:
            self.wake.clear()
            item = self.pending.get(self.next_seq)
            if item:
                try:
                    response = await self._process(item)
                except Exception:
                    log.exception("failed on seq %s", self.next_seq)
                    response = (500, {"error": "INTERNAL"})
                self.done[self.next_seq] = (item.event, response)
                del self.pending[self.next_seq]
                self.next_seq += 1
                item.result.set_result(response)
                continue
            timeout = None
            if self.pending:
                oldest = min(p.arrived for p in self.pending.values())
                timeout = max(0, oldest + self.gap - loop.time())
            try:
                await asyncio.wait_for(self.wake.wait(), timeout)
            except asyncio.TimeoutError:
                if self.next_seq not in self.pending:
                    self.next_seq = min(self.pending)  # give up the lost events

    async def _process(self, item):
        event = item.event
        kind = event["type"]
        if item.compile_task:
            try:
                self.ruleset = await item.compile_task
                response = ack()
            except CompileError as exc:
                log.error("compile failed: %s", exc)
                response = 422, {"error": "COMPILATION_FAILED"}
        elif kind in MONEY_IN or kind in MONEY_OUT:
            response = 200, self._money(event)
        else:
            if kind == "ANALYST_VERDICT":
                self._verdict(event)
            response = ack()
        self.history.append(event)
        self.by_seq[event["seq"]] = event
        return response

    def _money(self, event):
        account, amount = event["account_id"], event["amount"]
        internal = event["type"] == "TRANSFER" and event["rail"] == "INTERNAL"
        receiver = event["counterparty"]["account_id"] if internal else None
        matched, freeze, facts, actions = [], False, {}, []

        if event["type"] in MONEY_IN:
            self.balances[account] += amount
            return self._body("APPROVE", ["NONE"], [], [], account, {}, "Incoming money credited.")
        if account in self.frozen:
            decision, reasons = "DECLINE", ["ACCOUNT_FROZEN"]
        elif self.balances[account] < amount:
            decision, reasons = "DECLINE", ["INSUFFICIENT_FUNDS"]
        else:
            decision, reasons, matched, freeze, facts = rules.evaluate(self.ruleset, event, self)
            hour = event["ts"][:13]
            if decision == "HOLD":
                if self.holds_used.get(hour, 0) >= self.capacity:
                    decision, reasons = "APPROVE", ["HOLD_CAPACITY_EXCEEDED"]
                else:
                    self.holds_used[hour] = self.holds_used.get(hour, 0) + 1
                    self.open_holds[event["seq"]] = (account, amount, receiver)
            if decision == "DECLINE" and freeze:
                self.frozen.add(account)
                actions = [{"type": "FREEZE", "account_id": account}]
            if decision != "DECLINE":
                self.balances[account] -= amount
                if decision == "APPROVE" and receiver:
                    self.balances[receiver] += amount

        why = (f"{decision} ({', '.join(reasons)}); matched rules: {', '.join(matched) or 'none'}; "
               f"facts: {', '.join(f'{k}={v}' for k, v in facts.items()) or 'not evaluated'}.")
        return self._body(decision, reasons, matched, actions, account, facts, why)

    def _body(self, decision, reasons, matched, actions, account, facts, why):
        return {"decision": decision, "reason_codes": reasons, "matched_rules": matched,
                "actions": actions, "balance_after": self.balances[account],
                "facts": facts, "explanation": why}

    def _verdict(self, event):
        ref = self.by_seq.get(event["ref_seq"])
        if not ref:
            return
        if event["verdict"] == "FRAUD" and ref["type"] == "TRANSFER":
            self.fraud_payees.add(ref["counterparty"]["account_id"])
        held = self.open_holds.pop(event["ref_seq"], None)
        if held:
            account, amount, receiver = held
            if event["verdict"] == "FRAUD":
                self.balances[account] += amount
            elif receiver:
                self.balances[receiver] += amount


sessions: dict[str, Session] = {}


async def handle(event: dict):
    session = sessions.get(event["session_id"])
    if session is None:
        if event["type"] != "SESSION_START":
            raise ApiError("UNKNOWN_SESSION")
        session = sessions[event["session_id"]] = Session(event["config"])
    if event["type"] in MONEY_IN or event["type"] in MONEY_OUT:
        if event["account_id"] not in session.balances:
            raise ApiError("UNKNOWN_ACCOUNT")
        if (event["type"] == "TRANSFER" and event["rail"] == "INTERNAL"
                and event["counterparty"]["account_id"] not in session.balances):
            raise ApiError("UNKNOWN_ACCOUNT")
    return await session.submit(event)
