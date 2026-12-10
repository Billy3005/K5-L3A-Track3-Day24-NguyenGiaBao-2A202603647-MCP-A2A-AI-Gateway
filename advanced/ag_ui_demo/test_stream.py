from __future__ import annotations

import asyncio
import json
from collections import OrderedDict, defaultdict
from contextlib import asynccontextmanager
from pathlib import Path

from advanced.ag_ui_demo.server import stream_events
from advanced.test_support import CASE, CONTRACTS, DELIVERY_CASE, mock_evidence_server
from ag_ui.core import RunAgentInput
from ag_ui.encoder import EventEncoder
from mcp import Client

from student_agent.contracts import Contracts
from student_agent.mcp_gateway import EvidenceGateway
from student_agent.trace import TraceWriter


def test_investigation_retry_patch_and_followup(tmp_path: Path) -> None:
    async def scenario():
        contracts = Contracts(CONTRACTS)
        trace = TraceWriter(tmp_path / "demo-trace.jsonl", contracts)
        history = OrderedDict()

        @asynccontextmanager
        async def open_gateway():
            async with Client(mock_evidence_server(tmp_path, fault_rate=0.05)) as client:
                yield EvidenceGateway(client.session, contracts)

        async def collect(run, case):
            return [
                json.loads(EventEncoder().encode(event).removeprefix("data: "))
                async for event in stream_events(
                    run,
                    case=case,
                    open_gateway=open_gateway,
                    trace=trace,
                    history=history,
                )
            ]

        run = RunAgentInput(threadId="thread", runId="first", messages=[])
        events = await collect(run, CASE)
        assert events[0]["type"] == "RUN_STARTED"
        assert events[-1]["type"] == "RUN_FINISHED"
        assert not any(event["type"] == "RUN_ERROR" for event in events)
        calls, messages, steps = defaultdict(list), defaultdict(list), defaultdict(list)
        state = None
        for event in events:
            kind = event["type"]
            if kind.startswith("TOOL_CALL_"):
                calls[event["toolCallId"]].append(kind)
                if kind == "TOOL_CALL_RESULT":
                    payload = json.loads(event["content"])
                    assert set(payload) == {"evidence_ref", "domain", "found", "retries"}
                if kind == "TOOL_CALL_ARGS":
                    assert set(json.loads(event["delta"])) <= {"case_id", "topic"}
            if kind.startswith("TEXT_MESSAGE_"):
                messages[event["messageId"]].append(kind)
            if kind.startswith("STEP_"):
                steps[event["stepName"]].append(kind)
            if kind == "STATE_SNAPSHOT":
                state = event["snapshot"]
            if kind == "STATE_DELTA":
                assert state is not None
                for patch in event["delta"]:
                    if patch["op"] == "add":
                        assert patch["path"] == "/timeline/-"
                        state["timeline"].append(patch["value"])
                    else:
                        assert patch["op"] == "replace"
                        state[patch["path"].removeprefix("/")] = patch["value"]

        assert calls and all(
            kinds
            == [
                "TOOL_CALL_START",
                "TOOL_CALL_ARGS",
                "TOOL_CALL_END",
                "TOOL_CALL_RESULT",
            ]
            for kinds in calls.values()
        )
        assert messages and all(
            kinds
            == [
                "TEXT_MESSAGE_START",
                "TEXT_MESSAGE_CONTENT",
                "TEXT_MESSAGE_END",
            ]
            for kinds in messages.values()
        )
        assert steps and all(kinds == ["STEP_STARTED", "STEP_FINISHED"] for kinds in steps.values())
        assert state["status"] == "done"
        assert state["retries"] >= 1
        assert state["output"]["case_id"] == "CASE_DEMO"
        assert {
            "case_received",
            "task_assigned",
            "handoff",
            "verification_completed",
            "case_finalized",
            "tool_retry",
        } <= {row["event_type"] for row in state["timeline"]}

        followup = RunAgentInput(
            threadId="thread",
            runId="second",
            messages=[
                {"id": "ask", "role": "user", "content": "Hoàn bao nhiêu?"},
            ],
        )
        reply = await collect(followup, None)
        assert [event["type"] for event in reply] == [
            "RUN_STARTED",
            "TEXT_MESSAGE_START",
            "TEXT_MESSAGE_CONTENT",
            "TEXT_MESSAGE_END",
            "RUN_FINISHED",
        ]
        assert "31.85 BRL" in reply[2]["delta"]

    asyncio.run(scenario())


def test_solver_error_closes_the_stream(tmp_path: Path) -> None:
    async def scenario():
        trace = TraceWriter(tmp_path / "demo-trace.jsonl", Contracts(CONTRACTS))

        @asynccontextmanager
        async def open_gateway():
            yield None

        async def broken(*args):
            raise NotImplementedError("internal details")

        run = RunAgentInput(threadId="thread", runId="error", messages=[])
        events = [
            event
            async for event in stream_events(
                run,
                case=CASE,
                open_gateway=open_gateway,
                trace=trace,
                history=OrderedDict(),
                solver=broken,
            )
        ]
        assert events[0].type == "RUN_STARTED"
        assert events[-1].type == "RUN_ERROR"
        assert "internal details" not in events[-1].message
        assert not any(event.type == "RUN_FINISHED" for event in events)

    asyncio.run(scenario())


def test_stream_does_not_drop_a_late_delivery_claim_when_customer_reports_nonreceipt(
    tmp_path: Path,
) -> None:
    async def scenario():
        contracts = Contracts(CONTRACTS)
        trace = TraceWriter(tmp_path / "demo-trace.jsonl", contracts)
        history = OrderedDict()

        @asynccontextmanager
        async def open_gateway():
            async with Client(mock_evidence_server(tmp_path)) as client:
                yield EvidenceGateway(client.session, contracts)

        claims = [
            ("I never received the order.", "unsupported_claim", 0),
            ("The order is late and I never received it.", "late_delivery_logistics", 8.5),
        ]
        for run_id, (message, issue, refund) in enumerate(claims):
            run = RunAgentInput(threadId="delivery", runId=str(run_id), messages=[])
            events = [
                event
                async for event in stream_events(
                    run,
                    case={**DELIVERY_CASE, "customer_message": message},
                    open_gateway=open_gateway,
                    trace=trace,
                    history=history,
                )
            ]
            assert events[-1].type == "RUN_FINISHED"
            assert any(event.type == "STATE_DELTA" for event in events)
            output = history["delivery"]
            assert output["assessment"]["primary_issue"] == issue
            assert output["financial_resolution"]["recommended_refund_brl"] == refund

    asyncio.run(scenario())
