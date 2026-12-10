from __future__ import annotations

import asyncio
import json
from pathlib import Path

from advanced.case_review.server import APP_URI, build_server
from advanced.test_support import CASE, CONTRACTS, mock_evidence_server
from mcp import Client
from mcp.server.apps import APP_MIME_TYPE

from student_agent.contracts import Contracts
from student_agent.mcp_gateway import EvidenceGateway
from student_agent.resilience import ResilientGateway
from student_agent.trace import TraceWriter
from student_agent.workflow import solve_case


def test_mcp_apps_review_and_idempotent_flag(tmp_path: Path) -> None:
    async def scenario():
        contracts = Contracts(CONTRACTS)
        trace = TraceWriter(tmp_path / "traces" / "trace.jsonl", contracts)
        async with Client(mock_evidence_server(tmp_path)) as client:
            gateway = ResilientGateway(EvidenceGateway(client.session, contracts))
            output = await solve_case(CASE, gateway, trace)
            # Obtain a real ref from MCP and deliberately leave it unlinked in this test fixture.
            response = await gateway.call(
                "get_order_items", case_id="CASE_DEMO", order_id="demo-order"
            )
            unlinked = response["evidence_ref"]
        output["evidence_refs"].append(unlinked)
        path = tmp_path / "outputs" / "CASE_DEMO.json"
        path.parent.mkdir()
        path.write_text(json.dumps(output), encoding="utf-8")

        async with Client(build_server(tmp_path)) as client:
            tools = {tool.name: tool for tool in (await client.list_tools()).tools}
            assert tools["review_case"].meta["ui"]["resourceUri"] == APP_URI
            assert tools["flag_case"].meta["ui"]["visibility"] == ["app"]
            assert {"list_flagged", "list_cases"} <= tools.keys()
            (resource,) = (await client.read_resource(APP_URI)).contents
            assert resource.mime_type == APP_MIME_TYPE
            assert "ui/initialize" in resource.text

            result = await client.call_tool("review_case", {"case_id": "CASE_DEMO"})
            data = result.structured_content
            assert result.content[0].text
            assert data["financial_resolution"]["recommended_refund_brl"] == 31.85
            assert any(link["agents"] == ["order-agent"] for link in data["evidence_refs"])
            assert {"evidence_ref": unlinked, "agents": [], "linked": False} in data[
                "evidence_refs"
            ]
            assert data["timeline"][-1]["event_type"] == "verification_completed"
            invalid = await client.call_tool("review_case", {"case_id": "../secrets"})
            assert invalid.is_error
            invalid = await client.call_tool(
                "flag_case", {"case_id": "CASE_DEMO", "reason_code": "?!?"}
            )
            assert invalid.is_error
            flag = {"case_id": "CASE_DEMO", "reason_code": "CHECK_REFUND_AMOUNT"}
            first = await client.call_tool("flag_case", flag)
            second = await client.call_tool("flag_case", flag)
            assert first.structured_content["created"]
            assert not second.structured_content["created"]
            flags = await client.call_tool("list_flagged")
            assert len(flags.structured_content["flags"]) == 1
            assert len((tmp_path / "review" / "flags.jsonl").read_text().splitlines()) == 1
            assert json.loads(path.read_text(encoding="utf-8")) == output

    asyncio.run(scenario())
