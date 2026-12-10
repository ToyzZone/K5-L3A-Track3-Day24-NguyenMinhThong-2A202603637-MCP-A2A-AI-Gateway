"""AG-UI backend (bonus exercise 2): stream one ``solve_case`` run to the browser.

    POST /agent   RunAgentInput -> SSE of AG-UI events
                  forwardedProps.case_id set -> investigate that case
                  otherwise                  -> answer the last user message from the
                                                output already stored for this threadId
    GET  /        the two-pane UI (index.html)
    GET  /cases   case ids for the case picker

``solve_case`` is not modified. Its gateway and trace writer are wrapped by observers that
turn every call / trace event into AG-UI events on a queue; the SSE response reads the queue:

    ObservingGateway        one logical MCP call -> TOOL_CALL_START/ARGS/END/RESULT
      ResilientGateway      retries, cache (unchanged)
        AttemptWatcher      every failed attempt -> STATE_DELTA add /failed_attempts/-
          raw MCP gateway
    ObservingTrace          trace event -> STATE_DELTA add /timeline/- (+ STEP_* for agents)

Run: python advanced/ag_ui/server.py --port 8020   (MCP_ENDPOINT in the environment wins over .env)
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import aclosing
from pathlib import Path
from typing import Any

import uvicorn
from ag_ui.core import (
    BaseEvent,
    RunAgentInput,
    RunErrorEvent,
    RunFinishedEvent,
    RunStartedEvent,
    StateDeltaEvent,
    StateSnapshotEvent,
    StepFinishedEvent,
    StepStartedEvent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
    ToolCallArgsEvent,
    ToolCallEndEvent,
    ToolCallResultEvent,
    ToolCallStartEvent,
)
from ag_ui.encoder import EventEncoder
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from student_agent.cases import load_case_set
from student_agent.cli import _leaves
from student_agent.config import Settings
from student_agent.contracts import Contracts
from student_agent.mcp_gateway import connect_gateway
from student_agent.resilience import ResilientGateway, idempotency_key
from student_agent.trace import TraceWriter
from student_agent.workflow import solve_case

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
DEMO_TRACE = ROOT / "traces" / "agui-trace.jsonl"  # never traces/trace.jsonl: that one is graded
CONTRACTS = Contracts(ROOT / "contracts" / "schemas")
DONE = object()  # end-of-run marker on the queue

Put = Callable[[Any], None]


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def patch(op: str, path: str, value: Any) -> StateDeltaEvent:
    return StateDeltaEvent(delta=[{"op": op, "path": path, "value": value}])


# --- observers: solve_case sees the same interface, the UI sees every step -------------------


class AttemptWatcher:
    """Below ResilientGateway: sees each real attempt, so a retried call shows in the UI."""

    def __init__(self, inner: Any, put: Put, call_ids: dict[str, str]) -> None:
        self._inner, self._put, self._call_ids = inner, put, call_ids

    async def call(self, tool_name: str, *, case_id: str, **args: str) -> dict[str, Any]:
        try:
            return await self._inner.call(tool_name, case_id=case_id, **args)
        except Exception as exc:
            call_id = self._call_ids.get(idempotency_key(case_id, tool_name, args))
            self._put(
                patch(
                    "add",
                    "/failed_attempts/-",
                    {"toolCallId": call_id, "tool": tool_name, "error": str(exc)[:200]},
                )
            )
            raise


class ObservingGateway:
    """Above ResilientGateway: one logical call -> TOOL_CALL_START/ARGS/END/RESULT."""

    def __init__(self, inner: ResilientGateway, put: Put, call_ids: dict[str, str]) -> None:
        self._inner, self._put, self._call_ids = inner, put, call_ids

    async def call(self, tool_name: str, *, case_id: str, **args: str) -> dict[str, Any]:
        call_id = new_id("tc")
        self._call_ids[idempotency_key(case_id, tool_name, args)] = call_id  # for AttemptWatcher
        self._put(ToolCallStartEvent(tool_call_id=call_id, tool_call_name=tool_name))
        self._put(
            ToolCallArgsEvent(tool_call_id=call_id, delta=json.dumps({"case_id": case_id, **args}))
        )
        self._put(ToolCallEndEvent(tool_call_id=call_id))
        try:
            evidence = await self._inner.call(tool_name, case_id=case_id, **args)
        except Exception as exc:
            self._result(call_id, {"error": str(exc)[:200]})  # every toolCallId gets a RESULT
            raise
        # Summary only: the full record stays on the server (privacy, payload size).
        self._result(
            call_id,
            {
                "evidence_ref": evidence["evidence_ref"],
                "domain": evidence["domain"],
                "found": evidence["data"].get("found", True),
            },
        )
        return evidence

    def _result(self, call_id: str, summary: dict[str, Any]) -> None:
        self._put(
            ToolCallResultEvent(
                message_id=new_id("msg"), tool_call_id=call_id, content=json.dumps(summary)
            )
        )


class ObservingTrace:
    """Writes the demo trace as usual, then mirrors each event to the UI."""

    def __init__(self, inner: TraceWriter, put: Put) -> None:
        self._inner, self._put = inner, put
        self.open_steps: list[str] = []

    def emit(self, **fields: Any) -> dict[str, Any]:
        event = self._inner.emit(**fields)
        kind = event["event_type"]
        if kind == "task_assigned":
            self.open_steps.append(event["target"])
            self._put(StepStartedEvent(step_name=event["target"]))
        elif kind == "handoff" and event["actor"] in self.open_steps:
            # shipment-agent can hand off twice for one assignment: the first one closes the step
            self.open_steps.remove(event["actor"])
            self._put(StepFinishedEvent(step_name=event["actor"]))
        self._put(patch("add", "/timeline/-", event))
        return event

    def close_steps(self) -> None:
        while self.open_steps:
            self._put(StepFinishedEvent(step_name=self.open_steps.pop()))


# --- chat: rules only, every sentence is read from the stored output --------------------------


def parties(o: dict[str, Any]) -> str:
    found = [
        p["party_type"] + (f" ({p['party_id']})" if p["party_id"] else "")
        for p in o["root_cause_analysis"]["responsible_parties"]
    ]
    return ", ".join(found) or "chưa xác định"


def summary(o: dict[str, Any]) -> str:
    a, money = o["assessment"], o["financial_resolution"]
    return (
        f"Case {o['case_id']}: {a['primary_issue']} / {a['case_status']} "
        f"(độ tin cậy {a['confidence']}). Đề xuất hoàn "
        f"{money['recommended_refund_brl']:.2f} {money['currency']}. "
        f"Bên chịu trách nhiệm: {parties(o)}. Dựa trên {len(o['evidence_refs'])} bằng chứng. "
        "Bạn có thể hỏi: hoàn bao nhiêu? ai chịu trách nhiệm? bằng chứng nào?"
    )


def answer(question: str, o: dict[str, Any]) -> str:
    # ponytail: keyword rules, answers in Vietnamese; an LLM via llm_gateway.py could rephrase.
    q = question.lower()
    money = o["financial_resolution"]
    if re.search(r"hoàn|refund|bao nhiêu|how much|tiền|money|amount", q):
        lines = "; ".join(
            f"{line['reason_code']}: {line['amount_brl']:.2f} BRL" for line in money["refund_lines"]
        )
        return f"Đề xuất hoàn {money['recommended_refund_brl']:.2f} {money['currency']}" + (
            f" ({lines})." if lines else ", không có dòng hoàn tiền nào."
        )
    if re.search(r"trách nhiệm|\bai\b|who|responsib|blame|fault", q):
        return f"Bên chịu trách nhiệm: {parties(o)}."
    if re.search(r"bằng chứng|chứng cứ|evidence|nguồn|source|proof", q):
        refs = o["evidence_refs"]
        if not refs:
            return "Output không trích dẫn bằng chứng nào."
        return f"{len(refs)} bằng chứng được trích dẫn: {', '.join(refs)}."
    if re.search(r"nguyên nhân|vì sao|tại sao|why|cause|reason", q):
        causes = [c["cause_code"] for c in o["root_cause_analysis"]["ranked_causes"]]
        return f"Nguyên nhân (theo thứ tự): {', '.join(causes)}."
    if re.search(r"làm gì|hành động|xử lý|action|next|do now", q):
        return f"Hành động đề xuất: {', '.join(o['resolution_actions'])}."
    return "Mình chỉ trả lời từ kết quả điều tra đã có. " + summary(o)


def say(put: Put, text: str) -> None:
    message_id = new_id("msg")
    put(TextMessageStartEvent(message_id=message_id, role="assistant"))
    for chunk in re.findall(r"\S+\s*", text):  # word by word, like a streamed LLM answer
        put(TextMessageContentEvent(message_id=message_id, delta=chunk))
    put(TextMessageEndEvent(message_id=message_id))


# --- the agent -----------------------------------------------------------------------------


def mcp_from_env() -> Any:
    """Real Evidence Gateway. The API key stays on the server, it is never streamed."""
    settings = Settings.load(ROOT)
    return connect_gateway(settings.mcp_endpoint, settings.team_api_key, CONTRACTS)


class Agent:
    """``solver``, ``gateway_factory`` and ``cases`` are injectable so tests need no network."""

    def __init__(
        self,
        *,
        cases: dict[str, dict[str, Any]] | None = None,
        solver: Callable[..., Any] = solve_case,
        gateway_factory: Callable[[], Any] = mcp_from_env,
        trace_path: Path = DEMO_TRACE,
    ) -> None:
        self._cases = cases
        self.solver = solver
        self.gateway_factory = gateway_factory
        self.trace_path = trace_path
        # ponytail: in memory, lost on restart; a DB keyed by threadId if it must survive.
        self.outputs: dict[str, dict[str, Any]] = {}

    @property
    def cases(self) -> dict[str, dict[str, Any]]:
        if self._cases is None:
            self._cases = load_case_set(ROOT).cases
        return self._cases

    async def run(self, inp: RunAgentInput) -> AsyncIterator[BaseEvent]:
        """All events of one run, in order. The work runs in a task, so the stream never hangs."""
        queue: asyncio.Queue[Any] = asyncio.Queue()
        task = asyncio.create_task(self._work(inp, queue.put_nowait))
        try:
            while (event := await queue.get()) is not DONE:
                yield event
        finally:
            task.cancel()  # stream closed early (tab closed): stop the investigation too

    async def _work(self, inp: RunAgentInput, put: Put) -> None:
        put(RunStartedEvent(thread_id=inp.thread_id, run_id=inp.run_id))
        try:
            props = inp.forwarded_props if isinstance(inp.forwarded_props, dict) else {}
            if props.get("case_id"):
                await self._investigate(inp.thread_id, str(props["case_id"]), put)
            else:
                self._chat(inp, put)
            put(RunFinishedEvent(thread_id=inp.thread_id, run_id=inp.run_id))
        except Exception as exc:  # NotImplementedError, GatewayError, bad case_id, ...
            put(RunErrorEvent(message="; ".join(f"{type(e).__name__}: {e}" for e in _leaves(exc))))
        finally:
            put(DONE)  # nothing is sent after RUN_FINISHED / RUN_ERROR

    async def _investigate(self, thread_id: str, case_id: str, put: Put) -> None:
        case = self.cases.get(case_id)
        if case is None:
            raise ValueError(f"unknown case_id {case_id!r}")
        put(
            StateSnapshotEvent(
                snapshot={
                    "case_id": case_id,
                    "status": "running",
                    "timeline": [],
                    "failed_attempts": [],
                    "output": None,
                }
            )
        )
        trace = ObservingTrace(TraceWriter(self.trace_path, CONTRACTS), put)
        call_ids: dict[str, str] = {}
        async with self.gateway_factory() as raw:  # opened and closed inside this task
            gateway = ObservingGateway(
                ResilientGateway(AttemptWatcher(raw, put, call_ids)), put, call_ids
            )
            trace.emit(case_id=case_id, event_type="case_received", actor="coordinator")
            output = await self.solver(case, gateway, trace)
        CONTRACTS.validate_output(output, f"output of {case_id}")
        trace.close_steps()
        put(patch("replace", "/output", output))
        trace.emit(case_id=case_id, event_type="case_finalized", actor="coordinator")
        put(patch("replace", "/status", "done"))
        self.outputs[thread_id] = output
        say(put, summary(output))

    def _chat(self, inp: RunAgentInput, put: Put) -> None:
        question = next(
            (
                m.content
                for m in reversed(inp.messages)
                if m.role == "user" and isinstance(m.content, str)
            ),
            "",
        )
        output = self.outputs.get(inp.thread_id)
        if output is None:
            say(put, "Thread này chưa có kết quả điều tra. Hãy chạy một case trước.")
        else:
            say(put, answer(question, output))


# --- HTTP ------------------------------------------------------------------------------------


def create_app(agent: Agent | None = None) -> Starlette:
    agent = agent or Agent()
    encoder = EventEncoder()

    async def run_agent(request: Request) -> Response:
        try:
            inp = RunAgentInput.model_validate(await request.json())
        except ValueError as exc:  # bad JSON or not a RunAgentInput (pydantic ValidationError)
            return JSONResponse({"error": str(exc)[:500]}, status_code=400)

        async def stream() -> AsyncIterator[str]:
            async with aclosing(agent.run(inp)) as events:
                async for event in events:
                    if await request.is_disconnected():
                        return  # aclosing -> run()'s finally cancels the solver task
                    yield encoder.encode(event)

        return StreamingResponse(stream(), media_type=encoder.get_content_type())

    async def index(_: Request) -> Response:
        return FileResponse(HERE / "index.html")

    async def case_ids(_: Request) -> Response:
        return JSONResponse(list(agent.cases))

    return Starlette(
        routes=[
            Route("/", index),
            Route("/cases", case_ids),
            Route("/agent", run_agent, methods=["POST"]),
        ]
    )


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description="AG-UI backend for solve_case")
    cli.add_argument("--host", default="127.0.0.1")
    cli.add_argument("--port", type=int, default=8020)
    args = cli.parse_args()
    uvicorn.run(create_app(), host=args.host, port=args.port)
