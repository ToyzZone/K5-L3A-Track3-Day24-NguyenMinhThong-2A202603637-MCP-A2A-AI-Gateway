"""MCP server `case-review`: an MCP Apps UI for a human to review agent outputs.

Reads only `<root>/outputs/` and `<root>/traces/trace.jsonl`; the only write is
`<root>/review/flags.jsonl` (flag_case).

    python advanced/mcp_apps/case_review.py --root .          # stdio
    python advanced/mcp_apps/case_review.py --http 3001       # HTTP, cho ext-apps basic-host
    CASE_REVIEW_ROOT=/path/to/repo python advanced/mcp_apps/case_review.py
"""

from __future__ import annotations

import argparse
import json
import os
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mcp.server.apps import Apps
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import CallToolResult, TextContent, ToolAnnotations

from student_agent.cases import CASE_ID_PATTERN

UI_URI = "ui://case-review/review.html"
UI_HTML = Path(__file__).with_name("review.html")
REASON_CODE_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]{2,79}$")
TIMELINE_FIELDS = ("occurred_at", "actor", "event_type", "decision_code", "tool_name")


def _check_case_id(case_id: str) -> str:
    # Validate before building any path: blocks `../secrets` and friends.
    if not isinstance(case_id, str) or not CASE_ID_PATTERN.fullmatch(case_id):
        raise ToolError("invalid case_id")
    return case_id


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    with path.open(encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def build_review(root: Path, case_id: str) -> dict[str, Any]:
    """The structuredContent of review_case (plain function, easy to test)."""
    path = root / "outputs" / f"{_check_case_id(case_id)}.json"
    if not path.is_file():
        raise ToolError(f"no output for {case_id}")
    output = json.loads(path.read_text(encoding="utf-8"))
    # ponytail: rereads the whole trace per call; fine for ~1.5k lines, index it if traces grow.
    events = [
        e for e in _read_jsonl(root / "traces" / "trace.jsonl") if e.get("case_id") == case_id
    ]
    events.sort(key=lambda e: e.get("occurred_at", ""))

    consumed_by: dict[str, list[str]] = {}
    for event in events:
        if event.get("event_type") == "tool_result_consumed":
            for ref in event.get("evidence_refs") or []:
                agents = consumed_by.setdefault(ref, [])
                if event["actor"] not in agents:
                    agents.append(event["actor"])

    finance = output.get("financial_resolution", {})
    return {
        "case_id": case_id,
        "assessment": output.get("assessment", {}),
        "currency": finance.get("currency", "BRL"),
        "recommended_refund_brl": finance.get("recommended_refund_brl"),
        "refund_lines": finance.get("refund_lines", []),
        "responsible_parties": output.get("root_cause_analysis", {}).get("responsible_parties", []),
        "data_conflicts": output.get("data_conflicts", []),
        "resolution_actions": output.get("resolution_actions", []),
        # Only named fields: trace `attributes` never leave the server.
        "timeline": [{k: e.get(k) for k in TIMELINE_FIELDS} for e in events],
        "evidence_refs": [
            {"ref": ref, "consumed_by": consumed_by.get(ref, []), "linked": ref in consumed_by}
            for ref in output.get("evidence_refs", [])
        ],
    }


def summarize(review: dict[str, Any]) -> str:
    """Text fallback for hosts without MCP Apps."""
    a = review["assessment"]
    lines = [
        f"{review['case_id']}: {a.get('primary_issue')} / {a.get('case_status')}"
        f" (confidence {a.get('confidence')})",
        f"Refund: {review['recommended_refund_brl']} {review['currency']}"
        + "".join(f"\n  - {r['reason_code']}: {r['amount_brl']}" for r in review["refund_lines"]),
        f"Data conflicts: {len(review['data_conflicts'])}"
        + "".join(
            f"\n  - {c['field']}: chọn {c['selected_source']} ({c['resolution_code']})"
            for c in review["data_conflicts"]
        ),
        f"Trace events: {len(review['timeline'])}",
    ]
    unlinked = [r["ref"] for r in review["evidence_refs"] if not r["linked"]]
    lines.append(f"Evidence refs: {len(review['evidence_refs'])}, không liên kết: {len(unlinked)}")
    lines += [f"  - UNLINKED {ref}" for ref in unlinked]
    return "\n".join(lines)


def create_server(root: Path | str) -> MCPServer:
    root = Path(root).resolve()
    flags_path = root / "review" / "flags.jsonl"
    apps = Apps()

    @apps.tool(
        resource_uri=UI_URI,
        description="Mở màn hình duyệt case: assessment, refund, trace timeline, evidence refs.",
        annotations=ToolAnnotations(readOnlyHint=True),
    )
    def review_case(case_id: str) -> CallToolResult:
        review = build_review(root, case_id)
        return CallToolResult(
            content=[TextContent(type="text", text=summarize(review))], structured_content=review
        )

    @apps.tool(
        resource_uri=UI_URI,
        visibility=["app"],
        description="Đánh dấu case cần xem lại (chỉ UI gọi). Ghi vào review/flags.jsonl.",
        annotations=ToolAnnotations(idempotentHint=True, destructiveHint=False),
    )
    def flag_case(case_id: str, reason_code: str) -> dict[str, Any]:
        _check_case_id(case_id)
        if not isinstance(reason_code, str) or not REASON_CODE_PATTERN.fullmatch(reason_code):
            raise ToolError("invalid reason_code")
        if not (root / "outputs" / f"{case_id}.json").is_file():
            raise ToolError(f"no output for {case_id}")
        # ponytail: read-then-append is not safe for concurrent writers; add a lock if needed.
        for flag in _read_jsonl(flags_path):
            if (flag["case_id"], flag["reason_code"]) == (case_id, reason_code):
                return {"status": "already_flagged", **flag}
        flag = {
            "case_id": case_id,
            "reason_code": reason_code,
            "flagged_at": datetime.now(UTC).isoformat(timespec="seconds"),
        }
        flags_path.parent.mkdir(parents=True, exist_ok=True)
        with flags_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(flag) + "\n")
        return {"status": "flagged", **flag}

    apps.add_html_resource(
        UI_URI, UI_HTML.read_text(encoding="utf-8"), name="case-review", title="Case review"
    )
    server = MCPServer(
        "case-review",
        instructions="Duyệt output của agent trước khi nộp. Chỉ đọc outputs/ và traces/.",
        extensions=[apps],
    )

    @server.tool(
        description="Liệt kê các case có output.", annotations=ToolAnnotations(readOnlyHint=True)
    )
    def list_cases() -> dict[str, Any]:
        cases = []
        for path in sorted((root / "outputs").glob("*.json")):
            if not CASE_ID_PATTERN.fullmatch(path.stem):
                continue
            output = json.loads(path.read_text(encoding="utf-8"))
            assessment = output.get("assessment", {})
            cases.append(
                {
                    "case_id": path.stem,
                    "primary_issue": assessment.get("primary_issue"),
                    "case_status": assessment.get("case_status"),
                    "confidence": assessment.get("confidence"),
                    "recommended_refund_brl": output.get("financial_resolution", {}).get(
                        "recommended_refund_brl"
                    ),
                    "data_conflicts": len(output.get("data_conflicts", [])),
                }
            )
        return {"cases": cases}

    @server.tool(
        description="Liệt kê các case đã bị đánh dấu.",
        annotations=ToolAnnotations(readOnlyHint=True),
    )
    def list_flagged() -> dict[str, Any]:
        return {"flags": _read_jsonl(flags_path)}

    return server


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    default_root = os.environ.get("CASE_REVIEW_ROOT", Path(__file__).resolve().parents[2])
    parser.add_argument("--root", default=default_root, help="thư mục chứa outputs/ và traces/")
    parser.add_argument("--http", type=int, metavar="PORT", help="Streamable HTTP thay vì stdio")
    args = parser.parse_args()
    server = create_server(args.root)
    if args.http is None:
        server.run()  # stdio
        return

    # ext-apps basic-host gọi server thẳng từ trình duyệt (origin :8080) nên cần CORS.
    import uvicorn
    from starlette.middleware.cors import CORSMiddleware

    app = CORSMiddleware(
        server.streamable_http_app(),
        allow_origins=["http://localhost:8080", "http://127.0.0.1:8080"],
        allow_methods=["GET", "POST", "DELETE"],
        allow_headers=["*"],
        expose_headers=["mcp-session-id", "mcp-protocol-version"],
    )
    uvicorn.run(app, host="127.0.0.1", port=args.http)


if __name__ == "__main__":
    main()
