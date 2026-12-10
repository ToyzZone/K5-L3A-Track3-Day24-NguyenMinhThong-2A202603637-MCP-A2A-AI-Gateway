"""Minimal self-written MCP Apps demo host (NOT ext-apps basic-host).

Serves host.html and two JSON endpoints backed by the case-review server, which runs
in-process through `mcp.Client`:

    GET  /api/ui                      -> resources/read of the ui:// resource
    POST /api/tools/call?caller=...   -> tools/call; caller is "model" (the host itself)
                                         or "app" (proxied from the iframe)

    python advanced/mcp_apps/demo_host/host.py --root . --port 8030
    open http://127.0.0.1:8030/?case=L3A_MOCK_022
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import uvicorn
from mcp import Client
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Route

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from case_review import UI_URI, create_server  # noqa: E402

HERE = Path(__file__).resolve().parent


def create_app(root: Path) -> Starlette:
    server = create_server(root)

    async def page(request: Request) -> FileResponse:
        return FileResponse(HERE / "host.html")

    async def ui(request: Request) -> JSONResponse:
        # ponytail: one in-process Client per HTTP request; cheap, and no shared session to manage.
        async with Client(server) as client:
            content = (await client.read_resource(UI_URI)).contents[0]
        return JSONResponse({"mimeType": content.mime_type, "html": content.text})

    async def call_tool(request: Request) -> JSONResponse:
        body = await request.json()
        caller = request.query_params.get("caller", "model")
        async with Client(server) as client:
            tools = {tool.name: tool for tool in (await client.list_tools()).tools}
            tool = tools.get(body.get("name"))
            ui_meta = (tool.meta or {}).get("ui", {}) if tool else {}
            # ext-apps: visibility defaults to ["model", "app"]; the host must enforce it.
            if tool is None or caller not in ui_meta.get("visibility", ["model", "app"]):
                return JSONResponse({"error": f"tool not callable by {caller}"}, status_code=403)
            result = await client.call_tool(tool.name, body.get("arguments") or {})
        return JSONResponse(result.model_dump(mode="json", by_alias=True, exclude_none=True))

    return Starlette(
        routes=[
            Route("/", page),
            Route("/api/ui", ui),
            Route("/api/tools/call", call_tool, methods=["POST"]),
        ]
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="case-review demo host")
    parser.add_argument("--root", default=str(HERE.parents[2]), help="repo root")
    parser.add_argument("--port", type=int, default=8030)
    args = parser.parse_args()
    uvicorn.run(create_app(Path(args.root)), host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
