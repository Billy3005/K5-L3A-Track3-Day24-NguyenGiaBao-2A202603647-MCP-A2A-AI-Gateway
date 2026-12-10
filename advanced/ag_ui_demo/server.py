from __future__ import annotations

import asyncio
import json
from collections import OrderedDict
from contextlib import suppress
from pathlib import Path
from typing import Any
from uuid import uuid4

from ag_ui import core as ag
from ag_ui.encoder import EventEncoder
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, StreamingResponse
from starlette.routing import Route

from student_agent.cases import CASE_ID_PATTERN, load_case_set
from student_agent.config import Settings
from student_agent.contracts import Contracts
from student_agent.mcp_gateway import connect_gateway
from student_agent.resilience import GatewayError, ResilientGateway, ToolOutcome, idempotency_key
from student_agent.trace import TraceWriter
from student_agent.workflow import solve_case

ROOT = Path(__file__).resolve().parents[2]
TRACE_FIELDS = ("actor", "target", "event_type", "decision_code", "occurred_at", "tool_name")


class StreamTrace:
    def __init__(self, trace: TraceWriter, publish):
        self.trace = trace
        self.publish = publish
        self.steps: dict[str, str] = {}
        self.sequence = 0

    def emit(self, **fields: Any) -> dict:
        event = self.trace.emit(**fields)
        event_type = event["event_type"]
        if event_type == "task_assigned":
            actor = event["target"]
            self.sequence += 1
            name = f"{actor}/{event['decision_code']}/{self.sequence}"
            self.steps[actor] = name
            self.publish(ag.StepStartedEvent(stepName=name))
        self.publish(
            ag.StateDeltaEvent(
                delta=[
                    {
                        "op": "add",
                        "path": "/timeline/-",
                        "value": {key: event[key] for key in TRACE_FIELDS if key in event},
                    },
                ]
            )
        )
        if event_type in {"handoff", "verification_completed"}:
            name = self.steps.pop(event["actor"], None)
            if name:
                self.publish(ag.StepFinishedEvent(stepName=name))
        return event

    def close(self) -> None:
        for name in self.steps.values():
            self.publish(ag.StepFinishedEvent(stepName=name))
        self.steps.clear()


class ObservingGateway:
    def __init__(self, inner: ResilientGateway, publish):
        self.inner = inner
        self.publish = publish

    async def call(self, tool_name: str, *, case_id: str, **arguments: str) -> dict:
        call_id = uuid4().hex
        self.publish(ag.ToolCallStartEvent(toolCallId=call_id, toolCallName=tool_name))
        safe_args = {"case_id": case_id}
        if "topic" in arguments:
            safe_args["topic"] = arguments["topic"]
        self.publish(ag.ToolCallArgsEvent(toolCallId=call_id, delta=json.dumps(safe_args)))
        retries_before = self.inner.stats.retries
        result = {"status": "error"}
        try:
            envelope = await self.inner.call(tool_name, case_id=case_id, **arguments)
            result = {
                "evidence_ref": envelope["evidence_ref"],
                "domain": envelope["domain"],
                "found": envelope["data"].get("found", True),
            }
            return envelope
        finally:
            result["retries"] = self.inner.stats.retries - retries_before
            self.publish(ag.ToolCallEndEvent(toolCallId=call_id))
            self.publish(
                ag.ToolCallResultEvent(
                    toolCallId=call_id,
                    messageId=uuid4().hex,
                    content=json.dumps(result),
                    role="tool",
                )
            )
            if result["retries"]:
                self.publish(
                    ag.StateDeltaEvent(
                        delta=[
                            {
                                "op": "replace",
                                "path": "/retries",
                                "value": self.inner.stats.retries,
                            },
                            {
                                "op": "add",
                                "path": "/timeline/-",
                                "value": {
                                    "event_type": "tool_retry",
                                    "actor": "gateway",
                                    "tool_name": tool_name,
                                    "decision_code": f"Thử lại {result['retries']} lần",
                                },
                            },
                        ]
                    )
                )

    async def try_call(self, tool_name: str, *, case_id: str, **arguments: str) -> ToolOutcome:
        key = idempotency_key(case_id, tool_name, arguments)
        try:
            envelope = await self.call(tool_name, case_id=case_id, **arguments)
        except GatewayError as exc:
            return ToolOutcome(False, None, exc.kind, str(exc), key)
        return ToolOutcome(True, envelope, None, None, key)


def answer(output: dict, question: str) -> str:
    money = output["financial_resolution"]["recommended_refund_brl"]
    parties = output["root_cause_analysis"]["responsible_parties"]
    who = ", ".join(p["party_type"] for p in parties) or "chưa gán bên chịu trách nhiệm"
    references = ", ".join(output["evidence_refs"]) or "chưa có ref trong output"
    question = question.casefold()
    if "bằng chứng" in question or "evidence" in question:
        return f"Evidence của {output['case_id']}: {references}."
    if "trách nhiệm" in question or "responsib" in question:
        return f"Bên chịu trách nhiệm theo output: {who}."
    if "hoàn" in question or "refund" in question:
        return f"Khoản hoàn đề xuất là {money:.2f} BRL."
    if question:
        return "Hãy hỏi số tiền hoàn, bên chịu trách nhiệm hoặc evidence của case này."
    assessment = output["assessment"]
    return (
        f"{output['case_id']} · {assessment['primary_issue']} · "
        f"Hoàn {money:.2f} BRL · {who} · Tin cậy {assessment['confidence']:.0%}."
    )


def publish_message(publish, text: str) -> None:
    message = uuid4().hex
    publish(ag.TextMessageStartEvent(messageId=message, role="assistant"))
    publish(ag.TextMessageContentEvent(messageId=message, delta=text))
    publish(ag.TextMessageEndEvent(messageId=message))


async def stream_events(
    run: ag.RunAgentInput,
    *,
    case: dict | None,
    open_gateway,
    trace: TraceWriter,
    history: OrderedDict[str, dict],
    solver=solve_case,
):
    queue: asyncio.Queue = asyncio.Queue()
    publish = queue.put_nowait
    trace_adapter = StreamTrace(trace, publish)
    ids = {"threadId": run.thread_id, "runId": run.run_id}

    async def execute():
        publish(ag.RunStartedEvent(**ids))
        try:
            if case is None:
                if run.thread_id not in history:
                    raise ValueError("Chọn hồ sơ và điều tra trước khi hỏi tiếp.")
                user_messages = [m for m in run.messages if m.role == "user"]
                if not user_messages or not isinstance(user_messages[-1].content, str):
                    raise ValueError("Cần một câu hỏi dạng văn bản.")
                question = user_messages[-1].content.strip()
                if not 1 <= len(question) <= 500:
                    raise ValueError("Câu hỏi cần dài từ 1 đến 500 ký tự.")
                publish_message(publish, answer(history[run.thread_id], question))
            else:
                publish(
                    ag.StateSnapshotEvent(
                        snapshot={
                            "status": "running",
                            "timeline": [],
                            "output": None,
                            "retries": 0,
                        }
                    )
                )
                case_id = case["case_id"]
                trace_adapter.emit(case_id=case_id, event_type="case_received", actor="coordinator")
                async with open_gateway() as raw:
                    gateway = ObservingGateway(ResilientGateway(raw), publish)
                    output = await solver(case, gateway, trace_adapter)
                trace.contracts.validate_output(output, f"AG-UI/{case_id}")
                if output["case_id"] != case_id:
                    raise ValueError("Output mang case ID khác.")
                trace_adapter.emit(
                    case_id=case_id, event_type="case_finalized", actor="coordinator"
                )
                history[run.thread_id] = output
                history.move_to_end(run.thread_id)
                if len(history) > 100:
                    history.popitem(last=False)
                publish(
                    ag.StateDeltaEvent(
                        delta=[
                            {"op": "replace", "path": "/output", "value": output},
                            {"op": "replace", "path": "/status", "value": "done"},
                        ]
                    )
                )
                publish_message(publish, answer(output, ""))
            trace_adapter.close()
            publish(ag.RunFinishedEvent(**ids))
        except Exception as exc:
            trace_adapter.close()
            if isinstance(exc, GatewayError):
                message = f"Gateway không trả evidence cho {exc.tool_name}."
            elif isinstance(exc, NotImplementedError):
                message = "Workflow chưa triển khai."
            elif case is None and isinstance(exc, ValueError):
                message = str(exc)
            else:
                message = "Điều tra không hoàn tất. Kiểm tra gateway và trace demo."
            publish(ag.RunErrorEvent(message=message, code="RUN_FAILED"))
        finally:
            publish(None)

    task = asyncio.create_task(execute())
    try:
        while (event := await queue.get()) is not None:
            yield event
    finally:
        if not task.done():
            task.cancel()
        with suppress(asyncio.CancelledError):
            await task


def create_app(root: Path = ROOT) -> Starlette:
    history: OrderedDict[str, dict] = OrderedDict()
    active_threads: set[str] = set()

    async def homepage(_: Request) -> HTMLResponse:
        return HTMLResponse(Path(__file__).with_name("index.html").read_text(encoding="utf-8"))

    async def list_cases(_: Request) -> JSONResponse:
        return JSONResponse({"case_ids": load_case_set(root).case_ids})

    async def run_endpoint(request: Request):
        if request.headers.get("content-type", "").split(";")[0] != "application/json":
            return JSONResponse({"error": "Cần gửi RunAgentInput dạng JSON."}, status_code=415)
        try:
            run = ag.RunAgentInput.model_validate(await request.json())
            state = run.state if isinstance(run.state, dict) else {}
            case_id = state.get("case_id")
            case = None
            if case_id is not None:
                if not isinstance(case_id, str) or not CASE_ID_PATTERN.fullmatch(case_id):
                    raise ValueError("Case ID không hợp lệ.")
                case = load_case_set(root).cases.get(case_id)
                if case is None:
                    raise ValueError("Không tìm thấy case.")
            if not 1 <= len(run.thread_id) <= 80 or not 1 <= len(run.run_id) <= 80:
                raise ValueError("Thread ID hoặc run ID không hợp lệ.")
            if run.thread_id in active_threads:
                return JSONResponse({"error": "Thread đang có một lượt chạy."}, status_code=409)
        except (ValueError, TypeError):
            return JSONResponse(
                {"error": "RunAgentInput hoặc case ID không hợp lệ."}, status_code=400
            )

        contracts = Contracts(root / "contracts" / "schemas")
        trace = TraceWriter(root / "traces" / "agui-trace.jsonl", contracts)
        encoder = EventEncoder()

        def open_gateway():
            cfg = Settings.load(root)
            return connect_gateway(cfg.mcp_endpoint, cfg.team_api_key, contracts)

        async def sse():
            try:
                async for event in stream_events(
                    run,
                    case=case,
                    open_gateway=open_gateway,
                    trace=trace,
                    history=history,
                ):
                    yield encoder.encode(event)
            finally:
                active_threads.discard(run.thread_id)

        active_threads.add(run.thread_id)
        return StreamingResponse(
            sse(), media_type="text/event-stream", headers={"Cache-Control": "no-store"}
        )

    return Starlette(
        routes=[
            Route("/", homepage),
            Route("/cases", list_cases),
            Route("/run", run_endpoint, methods=["POST"]),
        ]
    )


app = create_app()
