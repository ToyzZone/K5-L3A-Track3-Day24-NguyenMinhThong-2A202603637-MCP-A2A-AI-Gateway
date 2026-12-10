import asyncio
import json
from pathlib import Path

from case_review import UI_URI, create_server
from mcp import Client

CASE = "L3A_TEST_001"
LINKED = "ev_TEST_linked_aaaaaaaaaaaaaaaaaaaa"
UNLINKED = "ev_TEST_unlinked_bbbbbbbbbbbbbbbbbb"


def make_root(tmp_path: Path) -> Path:
    (tmp_path / "outputs").mkdir()
    (tmp_path / "traces").mkdir()
    output = {
        "schema_version": "day24-l3a-output-v2",
        "case_id": CASE,
        "assessment": {
            "primary_issue": "late_delivery_seller",
            "case_status": "action_required",
            "confidence": 0.85,
        },
        "root_cause_analysis": {
            "responsible_parties": [{"party_type": "seller", "party_id": "s1"}]
        },
        "evidence_refs": [LINKED, UNLINKED],
        "data_conflicts": [
            {
                "field": "delivery_date",
                "sources": ["order", "shipment"],
                "selected_source": "shipment",
                "resolution_code": "POLICY_CARRIER_TRACKING_AUTHORITATIVE",
            }
        ],
        "financial_resolution": {
            "currency": "BRL",
            "recommended_refund_brl": 32.65,
            "refund_lines": [
                {"reason_code": "LATE_DELIVERY_FREIGHT", "amount_brl": 32.65, "entity_id": "o1"}
            ],
        },
        "resolution_actions": ["REFUND_FREIGHT"],
    }
    (tmp_path / "outputs" / f"{CASE}.json").write_text(json.dumps(output))
    events = [
        {
            "case_id": CASE,
            "event_type": "case_received",
            "occurred_at": "2026-12-10T00:00:00Z",
            "actor": "coordinator",
        },
        {
            "case_id": CASE,
            "event_type": "tool_result_consumed",
            "occurred_at": "2026-12-10T00:00:01Z",
            "actor": "order-agent",
            "tool_name": "get_order",
            "evidence_refs": [LINKED],
            "attributes": {"x": "secret"},
        },
        # Same ref cited by a policy decision: not a tool_result_consumed, so it must not link.
        {
            "case_id": CASE,
            "event_type": "policy_decided",
            "occurred_at": "2026-12-10T00:00:02Z",
            "actor": "policy-agent",
            "decision_code": "SELLER_LATE_HANDOVER",
            "evidence_refs": [UNLINKED],
        },
        {
            "case_id": "L3A_OTHER_002",
            "event_type": "tool_result_consumed",
            "occurred_at": "2026-12-10T00:00:03Z",
            "actor": "payment-agent",
            "tool_name": "get_payments",
            "evidence_refs": [UNLINKED],
        },
    ]
    (tmp_path / "traces" / "trace.jsonl").write_text(
        "\n".join(json.dumps(e) for e in events) + "\n"
    )
    return tmp_path


def run(root: Path, scenario):
    async def main():
        async with Client(create_server(root)) as client:
            return await scenario(client)

    return asyncio.run(main())


def test_list_tools_metadata(tmp_path):
    tools = run(make_root(tmp_path), lambda c: c.list_tools())
    by_name = {t.name: t for t in tools.tools}
    assert set(by_name) == {"review_case", "flag_case", "list_cases", "list_flagged"}
    assert by_name["review_case"].meta["ui"]["resourceUri"] == UI_URI
    assert by_name["flag_case"].meta["ui"]["visibility"] == ["app"]


def test_read_resource_is_mcp_app_html(tmp_path):
    result = run(make_root(tmp_path), lambda c: c.read_resource(UI_URI))
    content = result.contents[0]
    assert content.mime_type == "text/html;profile=mcp-app"
    html = content.text
    assert html.startswith("<!DOCTYPE html>")
    for needle in [
        "ui/initialize",
        "ui/notifications/initialized",
        "ui/notifications/tool-result",
        "tools/call",
        "ui/notifications/size-changed",
        "event.source !== window.parent",
    ]:
        assert needle in html
    assert "innerHTML =" not in html and "<script src" not in html


def test_review_case_flags_unlinked_ref(tmp_path):
    result = run(make_root(tmp_path), lambda c: c.call_tool("review_case", {"case_id": CASE}))
    assert not result.is_error
    data = result.structured_content
    assert data["evidence_refs"] == [
        {"ref": LINKED, "consumed_by": ["order-agent"], "linked": True},
        {"ref": UNLINKED, "consumed_by": [], "linked": False},
    ]
    assert data["recommended_refund_brl"] == 32.65
    assert data["refund_lines"][0]["reason_code"] == "LATE_DELIVERY_FREIGHT"
    assert data["data_conflicts"][0]["field"] == "delivery_date"
    assert [e["event_type"] for e in data["timeline"]] == [
        "case_received",
        "tool_result_consumed",
        "policy_decided",
    ]
    assert data["timeline"][1]["tool_name"] == "get_order"
    assert "secret" not in json.dumps(data)  # trace attributes are not exposed
    text = result.content[0].text
    assert CASE in text and f"UNLINKED {UNLINKED}" in text


def test_path_traversal_rejected(tmp_path):
    root = make_root(tmp_path)
    (root / "secrets.json").write_text("{}")  # what outputs/../secrets.json would hit

    async def scenario(c):
        return [
            await c.call_tool("review_case", {"case_id": "../secrets"}),
            await c.call_tool(
                "flag_case", {"case_id": "../secrets", "reason_code": "NEEDS_HUMAN_REVIEW"}
            ),
            await c.call_tool("flag_case", {"case_id": CASE, "reason_code": "bad"}),
            await c.call_tool("review_case", {"case_id": "L3A_MISSING_999"}),
        ]

    results = run(root, scenario)
    assert all(r.is_error for r in results)
    assert "invalid case_id" in results[0].content[0].text
    assert "invalid case_id" in results[1].content[0].text
    assert "invalid reason_code" in results[2].content[0].text
    assert not (root / "review").exists()


def test_flag_case_idempotent_and_listed(tmp_path):
    root = make_root(tmp_path)
    output_before = (root / "outputs" / f"{CASE}.json").read_bytes()

    async def scenario(c):
        args = {"case_id": CASE, "reason_code": "NEEDS_HUMAN_REVIEW"}
        return (
            await c.call_tool("flag_case", args),
            await c.call_tool("flag_case", args),
            await c.call_tool("list_flagged", {}),
            await c.call_tool("list_cases", {}),
        )

    first, second, flagged, cases = run(root, scenario)
    assert first.structured_content["status"] == "flagged"
    assert second.structured_content["status"] == "already_flagged"
    lines = (root / "review" / "flags.jsonl").read_text().splitlines()
    assert len(lines) == 1
    assert flagged.structured_content["flags"] == [json.loads(lines[0])]
    assert cases.structured_content["cases"][0]["case_id"] == CASE
    assert (root / "outputs" / f"{CASE}.json").read_bytes() == output_before
    assert sorted(p.name for p in (root / "outputs").iterdir()) == [f"{CASE}.json"]
