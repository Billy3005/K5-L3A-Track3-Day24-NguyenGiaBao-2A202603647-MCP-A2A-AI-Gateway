"""Local MCP Apps host for the demo. The iframe only gets the Apps messages it needs."""

from __future__ import annotations

from pathlib import Path

from mcp import Client
from mcp.client.extension import advertise
from mcp.server.apps import APP_MIME_TYPE, EXTENSION_ID
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse
from starlette.routing import Route

from .server import APP_URI, build_server

server = build_server()
extensions = [advertise(EXTENSION_ID, {"mimeTypes": [APP_MIME_TYPE]})]


async def homepage(_: Request) -> HTMLResponse:
    return HTMLResponse(Path(__file__).with_name("host.html").read_text(encoding="utf-8"))


async def initialize(_: Request) -> JSONResponse:
    async with Client(server, extensions=extensions) as client:
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}
        uri = tools["review_case"].meta["ui"]["resourceUri"]
        if uri != APP_URI or tools["flag_case"].meta["ui"]["visibility"] != ["app"]:
            raise RuntimeError("MCP Apps metadata mismatch")
        (resource,) = (await client.read_resource(uri)).contents
        cases = await client.call_tool("list_cases", {})
    return JSONResponse({"html": resource.text, "cases": cases.structured_content["case_ids"]})


async def tool_call(request: Request) -> JSONResponse:
    if request.headers.get("content-type", "").split(";")[0] != "application/json":
        return JSONResponse({"error": "Cần một yêu cầu JSON."}, status_code=415)
    try:
        payload = await request.json()
    except ValueError:
        return JSONResponse({"error": "JSON không hợp lệ."}, status_code=400)
    if not isinstance(payload, dict) or payload.get("name") not in ("review_case", "flag_case"):
        return JSONResponse({"error": "Tool không thuộc bản demo."}, status_code=400)
    arguments = payload.get("arguments")
    if not isinstance(arguments, dict):
        return JSONResponse({"error": "Cần arguments dạng object."}, status_code=400)
    async with Client(server, extensions=extensions) as client:
        result = await client.call_tool(payload["name"], arguments)
    return JSONResponse(result.model_dump(mode="json", by_alias=True, exclude_none=True))


app = Starlette(
    routes=[
        Route("/", homepage),
        Route("/initialize", initialize),
        Route("/tool", tool_call, methods=["POST"]),
    ]
)
