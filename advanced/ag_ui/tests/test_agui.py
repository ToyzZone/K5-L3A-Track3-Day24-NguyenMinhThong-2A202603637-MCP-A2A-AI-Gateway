"""AG-UI backend tests, no network: the real solve_case runs on a fake MCP gateway.

Events are checked as the browser sees them: encoded by EventEncoder, then parsed back.
"""

from __future__ import annotations

import asyncio
import json
import secrets
from collections import defaultdict
from contextlib import nullcontext
from typing import Any

import pytest
from ag_ui.core import RunAgentInput
from ag_ui.encoder import EventEncoder
from server import CONTRACTS, Agent, ObservingTrace

from student_agent.trace import TraceWriter

ORDER_ID = "ord_test_1"
CASE = {
    "case_id": "AGUI_TEST_001",
    "channel": "email",
    "received_at": "2018-03-01T10:00:00Z",
    "referenced_order_ids": [ORDER_ID],
    "customer_message": f"I canceled order {ORDER_ID} but I was still charged.",
}
EVIDENCE = {  # tool -> (domain, data), same shape as the mock server: a canceled, paid order
    "get_order": (
        "order",
        {
            "order_id": ORDER_ID,
            "order_status": "canceled",
            "order_estimated_delivery_date": "2018-03-16 00:00:00",
        },
    ),
    "get_order_items": (
        "item",
        {
            "order_id": ORDER_ID,
            "found": True,
            "items": [
                {
                    "item_id": f"{ORDER_ID}#1",
                    "seller_id": "seller_1",
                    "price": 53.33,
                    "freight_value": 16.13,
                }
            ],
        },
    ),
    "get_refunds": ("refund", {"order_id": ORDER_ID, "found": True, "refunds": []}),
    "get_payments": (
        "payment",
        {
            "order_id": ORDER_ID,
            "found": True,
            "payments": [
                {"payment_reference": "pay_test_1", "payment_value": 69.46, "status": "captured"}
            ],
        },
    ),
    "get_policy": (
        "policy",
        {
            "refund_line_entity": "order_id",
            "canceled_or_unavailable_after_payment": "Refund the full amount.",
        },
    ),
}
REQUIRED = {"case_received", "task_assigned", "handoff", "verification_completed", "case_finalized"}
ENCODER = EventEncoder()


class FakeSource:
    """Canned evidence for CASE. Tools in ``fail_once`` answer one 503 first."""

    def __init__(self, fail_once: tuple[str, ...] = ()) -> None:
        self.fail_once = set(fail_once)
        self.attempts: list[str] = []

    async def call(self, tool_name: str, *, case_id: str, **args: str) -> dict[str, Any]:
        self.attempts.append(tool_name)
        if tool_name in self.fail_once:
            self.fail_once.discard(tool_name)
            raise RuntimeError(f"MCP tool {tool_name} failed: 503 service unavailable, try again")
        domain, data = EVIDENCE[tool_name]
        return {
            "schema_version": "day24-mcp-evidence-v1",
            "evidence_ref": "ev_" + secrets.token_urlsafe(18),
            "result_hash": "sha256:" + "0" * 64,
            "domain": domain,
            "data": data,
        }


def make_agent(tmp_path, source: FakeSource | None = None, **kwargs: Any) -> Agent:
    source = source or FakeSource()
    return Agent(
        cases={CASE["case_id"]: CASE},
        gateway_factory=lambda: nullcontext(source),
        trace_path=tmp_path / "agui-trace.jsonl",
        **kwargs,
    )


def run(
    agent: Agent, *, thread: str = "t1", case_id: str | None = None, question: str | None = None
) -> list[dict[str, Any]]:
    inp = RunAgentInput(
        thread_id=thread,
        run_id=f"run_{secrets.token_hex(4)}",
        state={},
        tools=[],
        context=[],
        messages=[{"id": "m1", "role": "user", "content": question}] if question else [],
        forwarded_props={"case_id": case_id} if case_id else None,
    )

    async def collect() -> list[dict[str, Any]]:
        return [json.loads(ENCODER.encode(e).removeprefix("data: ")) async for e in agent.run(inp)]

    return asyncio.run(collect())


def check_ordering(events: list[dict[str, Any]]) -> None:
    """The ordering rules of docs/advanced/02-ag-ui.md."""
    types = [e["type"] for e in events]
    assert types[0] == "RUN_STARTED"
    ends = [t for t in types if t in ("RUN_FINISHED", "RUN_ERROR")]
    assert len(ends) == 1 and types[-1] == ends[0], "exactly one terminal event, sent last"

    by_message, by_call = defaultdict(list), defaultdict(list)
    for e in events:
        if e["type"].startswith("TEXT_MESSAGE_"):
            by_message[e["messageId"]].append(e["type"])
        if e["type"].startswith("TOOL_CALL_"):
            by_call[e["toolCallId"]].append(e["type"])
    for seq in by_message.values():
        assert seq[0] == "TEXT_MESSAGE_START" and seq[-1] == "TEXT_MESSAGE_END"
        assert len(seq) >= 3 and set(seq[1:-1]) == {"TEXT_MESSAGE_CONTENT"}
    for seq in by_call.values():
        assert seq == ["TOOL_CALL_START", "TOOL_CALL_ARGS", "TOOL_CALL_END", "TOOL_CALL_RESULT"]

    open_steps: list[str] = []
    for e in events:
        if e["type"] == "STEP_STARTED":
            open_steps.append(e["stepName"])
        elif e["type"] == "STEP_FINISHED":
            assert e["stepName"] in open_steps, f"STEP_FINISHED without start: {e['stepName']}"
            open_steps.remove(e["stepName"])
    if ends[0] == "RUN_FINISHED":
        assert not open_steps, f"steps never finished: {open_steps}"


def replay_state(events: list[dict[str, Any]]) -> dict[str, Any]:
    """STATE_SNAPSHOT, then every STATE_DELTA in order (JSON Patch add/replace)."""
    state: dict[str, Any] = {}
    for e in events:
        if e["type"] == "STATE_SNAPSHOT":
            state = e["snapshot"]
        elif e["type"] == "STATE_DELTA":
            for op in e["delta"]:
                *parents, last = op["path"].split("/")[1:]
                target = state
                for key in parents:
                    target = target[key]
                if op["op"] == "add" and last == "-":
                    target.append(op["value"])
                elif op["op"] in ("add", "replace"):
                    target[last] = op["value"]
                else:
                    raise AssertionError(f"unexpected op {op['op']}")
    return state


def test_investigation_follows_ordering_rules(tmp_path) -> None:
    events = run(make_agent(tmp_path), case_id=CASE["case_id"])
    check_ordering(events)
    types = [e["type"] for e in events]
    assert types[-1] == "RUN_FINISHED"
    assert types[1] == "STATE_SNAPSHOT"
    assert {"TOOL_CALL_START", "STEP_STARTED", "STEP_FINISHED", "TEXT_MESSAGE_START"} <= set(types)
    for e in events:  # results are summaries, never the evidence data itself
        if e["type"] == "TOOL_CALL_RESULT":
            assert set(json.loads(e["content"])) == {"evidence_ref", "domain", "found"}
    assert (tmp_path / "agui-trace.jsonl").is_file()


def test_state_replay_gives_done_output_and_full_timeline(tmp_path) -> None:
    state = replay_state(run(make_agent(tmp_path), case_id=CASE["case_id"]))
    assert state["status"] == "done"
    assert state["output"]["case_id"] == CASE["case_id"]
    assert state["output"]["financial_resolution"]["recommended_refund_brl"] == 69.46
    assert {event["event_type"] for event in state["timeline"]} >= REQUIRED
    assert state["failed_attempts"] == []


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("hoàn bao nhiêu?", "69.46"),
        ("How much will be refunded?", "69.46"),
        ("ai chịu trách nhiệm?", "platform"),
        ("who is responsible?", "platform"),
    ],
)
def test_follow_up_question_is_answered_from_output(tmp_path, question, expected) -> None:
    agent = make_agent(tmp_path)
    run(agent, thread="t1", case_id=CASE["case_id"])
    events = run(agent, thread="t1", question=question)
    check_ordering(events)
    reply = "".join(e["delta"] for e in events if e["type"] == "TEXT_MESSAGE_CONTENT")
    assert expected in reply
    assert "STATE_SNAPSHOT" not in [e["type"] for e in events]  # chat does not re-run the case


def test_evidence_question_cites_refs_of_that_output(tmp_path) -> None:
    agent = make_agent(tmp_path)
    output = replay_state(run(agent, thread="t1", case_id=CASE["case_id"]))["output"]
    events = run(agent, thread="t1", question="bằng chứng nào?")
    reply = "".join(e["delta"] for e in events if e["type"] == "TEXT_MESSAGE_CONTENT")
    assert output["evidence_refs"] and all(ref in reply for ref in output["evidence_refs"])
    other = run(agent, thread="t2", question="hoàn bao nhiêu?")  # another thread: no output
    assert "chưa có kết quả" in "".join(
        e["delta"] for e in other if e["type"] == "TEXT_MESSAGE_CONTENT"
    )


def test_solver_error_ends_with_run_error(tmp_path) -> None:
    async def unfinished(case, gateway, trace):
        raise NotImplementedError("solve_case is not implemented")

    events = run(make_agent(tmp_path, solver=unfinished), case_id=CASE["case_id"])
    check_ordering(events)
    assert events[-1]["type"] == "RUN_ERROR"
    assert "NotImplementedError" in events[-1]["message"]


def test_unknown_case_ends_with_run_error(tmp_path) -> None:
    events = run(make_agent(tmp_path), case_id="NO_SUCH_CASE")
    check_ordering(events)
    assert events[-1]["type"] == "RUN_ERROR" and "NO_SUCH_CASE" in events[-1]["message"]


def test_retried_tool_call_is_visible_and_run_finishes(tmp_path) -> None:
    source = FakeSource(fail_once=("get_payments",))
    events = run(make_agent(tmp_path, source), case_id=CASE["case_id"])
    check_ordering(events)
    assert events[-1]["type"] == "RUN_FINISHED"
    assert source.attempts.count("get_payments") == 2  # ResilientGateway retried once
    state = replay_state(events)
    assert state["status"] == "done"
    [failed] = state["failed_attempts"]
    assert failed["tool"] == "get_payments" and "503" in failed["error"]
    payments_call = next(
        e["toolCallId"]
        for e in events
        if e["type"] == "TOOL_CALL_START" and e["toolCallName"] == "get_payments"
    )
    assert failed["toolCallId"] == payments_call  # the UI can put the retry on that call


def test_closing_the_stream_cancels_the_solver(tmp_path) -> None:
    cancelled: list[bool] = []

    async def slow(case, gateway, trace):
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            cancelled.append(True)
            raise

    agent = make_agent(tmp_path, solver=slow)
    inp = RunAgentInput(
        thread_id="t1", run_id="r1", messages=[], forwarded_props={"case_id": CASE["case_id"]}
    )

    async def scenario() -> None:
        events = agent.run(inp)
        async for event in events:
            if event.type == "STATE_SNAPSHOT":
                break
        await asyncio.sleep(0.01)  # the solver is now waiting
        await events.aclose()  # what the server does when the tab is closed
        await asyncio.sleep(0.01)

    asyncio.run(scenario())
    assert cancelled == [True]


def test_second_handoff_of_one_assignment_keeps_steps_matched(tmp_path) -> None:
    """delivery(): shipment-agent hands off twice (SOURCE_CONFLICT_DETECTED, DELIVERED_LATE)."""
    sent: list[Any] = []
    trace = ObservingTrace(TraceWriter(tmp_path / "agui-trace.jsonl", CONTRACTS), sent.append)
    case_id = CASE["case_id"]
    trace.emit(
        case_id=case_id,
        event_type="task_assigned",
        actor="coordinator",
        target="shipment-agent",
        decision_code="CHECK_SHIPMENT",
    )
    for code in ("SOURCE_CONFLICT_DETECTED", "DELIVERED_LATE"):
        trace.emit(
            case_id=case_id,
            event_type="handoff",
            actor="shipment-agent",
            target="coordinator",
            decision_code=code,
        )
    types = [event.type for event in sent]
    assert types.count("STEP_STARTED") == 1 and types.count("STEP_FINISHED") == 1
    assert types.count("STATE_DELTA") == 3  # every trace event still reaches the timeline
