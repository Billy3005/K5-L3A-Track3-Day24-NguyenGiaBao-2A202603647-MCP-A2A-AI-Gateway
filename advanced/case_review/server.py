from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from typing import Any

from mcp.server.apps import Apps
from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, TextContent

from student_agent.cases import CASE_ID_PATTERN

APP_URI = "ui://case-review/review.html"
REASON = re.compile(r"^[A-Z][A-Z0-9_]{2,79}$")
ROOT = Path(__file__).resolve().parents[2]
TRACE_FIELDS = ("actor", "target", "event_type", "decision_code", "occurred_at", "tool_name")


def _result(payload: dict[str, Any], summary: str) -> CallToolResult:
    return CallToolResult(
        structured_content=payload, content=[TextContent(type="text", text=summary)]
    )


def build_server(root: Path = ROOT) -> MCPServer:
    apps = Apps()
    output_dir = (root / "outputs").resolve()
    trace_path = root / "traces" / "trace.jsonl"
    flags = root / "review" / "flags.jsonl"
    lock = Lock()

    def output_path(case_id: str) -> Path:
        if not CASE_ID_PATTERN.fullmatch(case_id):
            raise ValueError("Case ID không hợp lệ")
        path = (output_dir / f"{case_id}.json").resolve()
        if path.parent != output_dir or not path.is_file():
            raise ValueError("Chưa có output cho case này")
        return path

    def flag_rows() -> list[dict[str, str]]:
        if not flags.is_file():
            return []
        return [json.loads(line) for line in flags.read_text(encoding="utf-8").splitlines()]

    @apps.tool(
        resource_uri=APP_URI, description="Đọc kết luận, timeline và liên kết evidence của case."
    )
    def review_case(case_id: str) -> CallToolResult:
        output = json.loads(output_path(case_id).read_text(encoding="utf-8"))
        timeline, consumers = [], {}
        if trace_path.is_file():
            with trace_path.open(encoding="utf-8") as lines:
                for line in lines:
                    event = json.loads(line)
                    if event["case_id"] != case_id:
                        continue
                    timeline.append({key: event[key] for key in TRACE_FIELDS if key in event})
                    if event["event_type"] == "tool_result_consumed":
                        for ref in event.get("evidence_refs", []):
                            consumers.setdefault(ref, set()).add(event["actor"])
        links = [
            {
                "evidence_ref": ref,
                "agents": sorted(consumers.get(ref, ())),
                "linked": bool(consumers.get(ref)),
            }
            for ref in output["evidence_refs"]
        ]
        payload = {
            "case_id": case_id,
            "assessment": output["assessment"],
            "financial_resolution": output["financial_resolution"],
            "responsible_parties": output["root_cause_analysis"]["responsible_parties"],
            "data_conflicts": output["data_conflicts"],
            "timeline": timeline,
            "evidence_refs": links,
        }
        missing = sum(not link["linked"] for link in links)
        assessment = output["assessment"]
        amount = output["financial_resolution"]["recommended_refund_brl"]
        return _result(
            payload,
            f"{case_id} · {assessment['primary_issue']} · {amount:.2f} BRL · "
            f"{len(timeline)} sự kiện · {missing} ref chưa liên kết.",
        )

    @apps.tool(
        resource_uri=APP_URI, visibility=["app"], description="Đánh dấu một case cần duyệt lại."
    )
    def flag_case(case_id: str, reason_code: str) -> CallToolResult:
        output_path(case_id)
        if not REASON.fullmatch(reason_code):
            raise ValueError("Mã lý do không hợp lệ")
        with lock:
            duplicate = any(
                row["case_id"] == case_id and row["reason_code"] == reason_code
                for row in flag_rows()
            )
            if not duplicate:
                flags.parent.mkdir(parents=True, exist_ok=True)
                flag = {
                    "case_id": case_id,
                    "reason_code": reason_code,
                    "flagged_at": datetime.now(UTC).isoformat(),
                }
                with flags.open("a", encoding="utf-8") as file:
                    file.write(json.dumps(flag) + "\n")
        summary = "Đã có cờ này" if duplicate else "Đã đánh dấu cần duyệt"
        return _result(
            {"case_id": case_id, "reason_code": reason_code, "created": not duplicate}, summary
        )

    apps.add_html_resource(
        APP_URI, Path(__file__).with_name("review.html").read_text(encoding="utf-8")
    )
    server = MCPServer("case-review", extensions=[apps])

    @server.tool()
    def list_cases() -> CallToolResult:
        """Liệt kê các case đã có output."""
        ids = sorted(
            path.stem
            for path in output_dir.glob("*.json")
            if path.is_file() and CASE_ID_PATTERN.fullmatch(path.stem)
        )
        return _result({"case_ids": ids}, f"Có {len(ids)} case đã điều tra.")

    @server.tool()
    def list_flagged() -> CallToolResult:
        """Liệt kê tất cả cờ duyệt lại."""
        with lock:
            records = flag_rows()
        return _result({"flags": records}, f"Có {len(records)} cờ duyệt lại.")

    return server


if __name__ == "__main__":
    build_server().run()
