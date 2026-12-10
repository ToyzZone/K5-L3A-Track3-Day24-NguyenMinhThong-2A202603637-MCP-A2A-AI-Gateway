"""L3A multi-agent workflow: coordinator -> specialist agents -> policy agent -> verifier.

Every fact comes from the MCP Evidence Gateway. The customer message is only used to decide
which specialist to ask (delivery vs payment) when the order itself is delivered; the
conclusion is always taken from evidence and from the business rules returned by
``get_policy``. Rules only, no LLM: the claims are short template sentences, so keyword
routing is deterministic and explainable.

Agents and the tools they may call:
    order-agent     get_order, get_order_items
    payment-agent   get_payments, get_order_items (price + freight to compare with captures)
    shipment-agent  get_shipment, get_order_items (shipping_limit_date of the items)
    refund-agent    get_refunds
    policy-agent    get_policy
    verifier        no tool: checks the draft output, downgrades it if an invariant breaks
Repeated get_order_items calls are answered by the ResilientGateway cache (idempotency).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from . import OUTPUT_SCHEMA_VERSION
from .resilience import ResilientGateway
from .trace import TraceWriter

COORDINATOR, VERIFIER = "coordinator", "verifier"
ORDER, PAYMENT, SHIPMENT, REFUND, POLICY = (
    "order-agent",
    "payment-agent",
    "shipment-agent",
    "refund-agent",
    "policy-agent",
)

# First matching pattern wins; order matters ("never received ... Refund me" is not a refund
# question, "canceled ... haven't received my refund" is not a delivery question).
CLAIM_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (name, re.compile(pattern, re.IGNORECASE))
    for name, pattern in (
        ("refund_status", r"where is the refund|haven't received my refund|refund .*pending"),
        ("canceled_charged", r"cancel"),
        ("unavailable_charged", r"unavailable|out of stock"),
        ("not_received", r"never received|did(?: not|n't) receive"),
        ("late_delivery", r"\blate\b|after the promised|delay"),
        ("double_charge", r"twice|double|more than one charge|several payments"),
        ("overcharge", r"charged more|more than the price|does not match"),
        ("payment_question", r"paid|payment|charge"),
    )
)
DELIVERY_CLAIMS = {"late_delivery", "not_received"}

# Two sources of the same fact: (output field name, order record key, shipment key).
CONFLICT_FIELDS = (
    ("delivery_date", "order_delivered_customer_date", "delivered_at"),
    ("handed_to_carrier_date", "order_delivered_carrier_date", "handed_to_carrier_at"),
    ("estimated_delivery_date", "order_estimated_delivery_date", "estimated_delivery_date"),
)

CONFIDENT, RESOLVED_CONFLICT, LOW = 0.95, 0.85, 0.3


def classify_claim(message: str) -> str:
    for name, pattern in CLAIM_PATTERNS:
        if pattern.search(message):
            return name
    return "unknown"


def cents(value: float) -> int:
    """Money is compared in integer cents: 0.1 + 0.2 must equal 0.3."""
    return round(value * 100)


def brl(value_cents: int) -> float:
    return round(value_cents / 100, 2)


def parse_time(value: str) -> datetime:
    """Gateway timestamps are '2018-07-15 10:45:15' or '2018-07-15T10:45:15Z' (UTC)."""
    return datetime.fromisoformat(value.replace("Z", "").replace("T", " "))


@dataclass
class Finding:
    """Draft conclusion built by the coordinator from the specialists' handoffs."""

    primary_issue: str
    case_status: str
    confidence: float
    causes: list[str]
    parties: list[tuple[str, str | None]] = field(default_factory=list)
    refund_lines: list[tuple[str, int, str | None]] = field(default_factory=list)  # cents
    actions: list[str] = field(default_factory=list)
    cite: list[str] = field(default_factory=list)  # tool names whose evidence is cited
    order_ids: list[str] = field(default_factory=list)
    item_ids: list[str] = field(default_factory=list)
    seller_ids: list[str] = field(default_factory=list)
    payment_refs: list[str] = field(default_factory=list)
    shipment_ids: list[str] = field(default_factory=list)
    conflicts: list[dict[str, Any]] = field(default_factory=list)


class CaseRun:
    """Per-case context: one gateway, one trace, the evidence received in this case only."""

    def __init__(self, case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter):
        self.case_id: str = case["case_id"]
        self.received_at: str | None = case.get("received_at")
        self.gateway = gateway
        self.trace = trace
        self.refs: dict[str, str] = {}  # "tool:args" -> evidence_ref received in this case
        self.consumed: set[str] = set()  # refs announced with tool_result_consumed

    def assign(self, agent: str, code: str) -> None:
        self.trace.emit(
            case_id=self.case_id,
            event_type="task_assigned",
            actor=COORDINATOR,
            target=agent,
            decision_code=code,
        )

    def handoff(self, agent: str, code: str) -> None:
        self.trace.emit(
            case_id=self.case_id,
            event_type="handoff",
            actor=agent,
            target=COORDINATOR,
            decision_code=code,
        )

    async def fetch(self, agent: str, tool: str, **args: str) -> dict[str, Any]:
        """One MCP call through the resilient gateway; GatewayError goes up to the CLI fallback."""
        evidence = await self.gateway.call(tool, case_id=self.case_id, **args)
        ref = evidence["evidence_ref"]
        self.refs[_key(tool, args)] = ref
        if ref not in self.consumed:
            self.consumed.add(ref)
            self.trace.emit(
                case_id=self.case_id,
                event_type="tool_result_consumed",
                actor=agent,
                tool_name=tool,
                evidence_refs=[ref],
                attributes={"found": evidence["data"].get("found", True)},
            )
        return evidence["data"]

    def ref(self, tool: str, **args: str) -> str:
        return self.refs[_key(tool, args)]


def _key(tool: str, args: dict[str, str]) -> str:
    return tool + ":" + ",".join(f"{k}={v}" for k, v in sorted(args.items()))


# --- coordinator -----------------------------------------------------------------------


async def solve_case(
    case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter
) -> dict[str, Any]:
    run = CaseRun(case, gateway, trace)
    claim = classify_claim(case.get("customer_message", ""))
    order_ids = case.get("referenced_order_ids") or []
    if not order_ids:
        finding = Finding(
            "insufficient_evidence",
            "needs_investigation",
            LOW,
            ["NO_ORDER_REFERENCED"],
            actions=["REQUEST_ORDER_ID_FROM_CUSTOMER", "ESCALATE_TO_MANUAL_REVIEW"],
        )
        return verify(run, finding, cited_refs=[])
    order_id = order_ids[0]

    run.assign(ORDER, "LOOKUP_ORDER")
    order = await run.fetch(ORDER, "get_order", order_id=order_id)
    if order.get("found") is False:
        run.handoff(ORDER, "ORDER_NOT_FOUND")
        finding = await order_not_found(run, order_id)
    else:
        items = (await run.fetch(ORDER, "get_order_items", order_id=order_id))["items"]
        run.handoff(ORDER, f"ORDER_FOUND_{order['order_status'].upper()}")
        status = order["order_status"]
        if status in ("canceled", "unavailable"):
            finding = await not_fulfilled(run, order, items)
        elif claim in DELIVERY_CLAIMS:
            finding = await delivery(run, order, claim)
        elif claim == "refund_status":
            finding = await not_fulfilled(run, order, items)
        else:
            finding = await payment(run, order)
    cited = [run.refs[key] for key in finding.cite if key in run.refs]
    return verify(run, finding, cited_refs=cited)


async def order_not_found(run: CaseRun, order_id: str) -> Finding:
    """Absence is evidence: cite the found=false results, conclude nothing else."""
    run.assign(PAYMENT, "CHECK_PAYMENTS")
    payments = await run.fetch(PAYMENT, "get_payments", order_id=order_id)
    run.handoff(PAYMENT, "PAYMENTS_FOUND" if payments.get("found") else "PAYMENTS_NOT_FOUND")
    return Finding(
        "insufficient_evidence",
        "needs_investigation",
        LOW,
        ["ORDER_NOT_FOUND"],
        actions=["REQUEST_ORDER_DETAILS_FROM_CUSTOMER", "ESCALATE_TO_MANUAL_REVIEW"],
        cite=[
            _key("get_order", {"order_id": order_id}),
            _key("get_payments", {"order_id": order_id}),
        ],
        order_ids=[order_id],
    )


async def ask_policy(run: CaseRun, topic: str) -> dict[str, Any]:
    run.assign(POLICY, f"LOOKUP_POLICY_{topic.upper()}")
    policy = await run.fetch(POLICY, "get_policy", topic=topic)
    run.handoff(POLICY, f"POLICY_{topic.upper()}_RETURNED")
    return policy


def policy_decided(run: CaseRun, topic: str, code: str) -> None:
    run.trace.emit(
        case_id=run.case_id,
        event_type="policy_decided",
        actor=POLICY,
        decision_code=code,
        evidence_refs=[run.ref("get_policy", topic=topic)],
    )


# --- canceled / unavailable orders: refund agent first, then payment agent -------------------


async def not_fulfilled(run: CaseRun, order: dict[str, Any], items: list[dict]) -> Finding:
    order_id = order["order_id"]
    run.assign(REFUND, "CHECK_REFUNDS")
    refunds = (await run.fetch(REFUND, "get_refunds", order_id=order_id))["refunds"]
    if refunds:
        run.handoff(REFUND, f"REFUND_{refunds[-1]['status'].upper()}")
        return await refund_status(run, order, refunds[-1])
    run.handoff(REFUND, "NO_REFUND_ISSUED")

    run.assign(PAYMENT, "CHECK_PAYMENTS")
    payments = (await run.fetch(PAYMENT, "get_payments", order_id=order_id))["payments"]
    captured = [p for p in payments if p["status"] == "captured"]
    captured_cents = sum(cents(p["payment_value"]) for p in captured)
    run.handoff(PAYMENT, "CAPTURED_FUNDS" if captured_cents else "NOTHING_CAPTURED")
    pay_refs = [p["payment_reference"] for p in captured]
    base_cite = [
        _key(t, {"order_id": order_id}) for t in ("get_order", "get_payments", "get_refunds")
    ]
    if not captured_cents:  # nothing was charged: the "still charged" claim is contradicted
        return Finding(
            "unsupported_claim",
            "no_action",
            CONFIDENT,
            ["NO_CAPTURE_FOUND"],
            actions=["SHARE_PAYMENT_STATUS_WITH_CUSTOMER"],
            cite=base_cite,
            order_ids=[order_id],
        )

    policy = await ask_policy(run, "refund")
    unavailable = order["order_status"] == "unavailable"
    issue = "unavailable_order_paid" if unavailable else "canceled_order_paid"
    policy_decided(run, "refund", "REFUND_FULL_CAPTURED_AMOUNT")
    # Policy names the entity of the refund line (order_id).
    entity = order_id if policy.get("refund_line_entity", "order_id") == "order_id" else None
    cite = base_cite + [_key("get_policy", {"topic": "refund"})]
    if unavailable:
        cite.append(_key("get_order_items", {"order_id": order_id}))
    return Finding(
        issue,
        "action_required",
        CONFIDENT,
        ["ITEM_UNAVAILABLE_AFTER_PAYMENT" if unavailable else "ORDER_CANCELED_AFTER_PAYMENT"],
        parties=[("platform", None)],
        refund_lines=[("CANCELED_OR_UNAVAILABLE_AFTER_PAYMENT", captured_cents, entity)],
        actions=["REFUND_FULL_CAPTURED_AMOUNT", "NOTIFY_CUSTOMER"],
        cite=cite,
        order_ids=[order_id],
        item_ids=[i["item_id"] for i in items] if unavailable else [],
        payment_refs=pay_refs,
    )


async def refund_status(run: CaseRun, order: dict[str, Any], refund: dict[str, Any]) -> Finding:
    order_id = order["order_id"]
    policy = await ask_policy(run, "refund_sla")
    cite = [
        _key("get_order", {"order_id": order_id}),
        _key("get_refunds", {"order_id": order_id}),
        _key("get_policy", {"topic": "refund_sla"}),
    ]
    pay_refs = [refund["payment_reference"]] if refund.get("payment_reference") else []
    common = {"cite": cite, "order_ids": [order_id], "payment_refs": pay_refs}

    if refund["status"] == "failed":
        policy_decided(run, "refund_sla", "FAILED_REFUND_REISSUE")
        reason = re.sub(
            r"[^A-Z0-9]+", "_", str(refund.get("failure_reason") or "UNKNOWN").upper()
        ).strip("_")
        return Finding(
            "refund_failed",
            "action_required",
            CONFIDENT,
            ["REFUND_FAILED_AT_PAYMENT_PROVIDER", f"FAILURE_{reason}"],
            parties=[("payment_provider", None)],
            refund_lines=[("FAILED_REFUND_REISSUE", cents(refund["amount"]), refund["refund_id"])],
            actions=["REISSUE_REFUND", "NOTIFY_CUSTOMER"],
            **common,
        )
    if refund["status"] == "pending":
        days = int(policy.get("processing_days", 15))
        deadline = (
            parse_time(refund["expected_by"])
            if refund.get("expected_by")
            else parse_time(refund["requested_at"]) + timedelta(days=days)
        )
        asked_at = parse_time(run.received_at or refund["requested_at"])
        within_sla = asked_at <= deadline
        policy_decided(
            run, "refund_sla", "PENDING_WITHIN_SLA" if within_sla else "PENDING_PAST_SLA"
        )
        if within_sla:
            return Finding(
                "refund_pending",
                "no_action",
                CONFIDENT,
                ["REFUND_WITHIN_SLA"],
                actions=["INFORM_CUSTOMER_EXPECTED_DATE"],
                **common,
            )
        return Finding(
            "refund_pending",
            "action_required",
            LOW + 0.3,
            ["REFUND_PAST_SLA"],
            parties=[("payment_provider", None)],
            actions=["ESCALATE_OVERDUE_REFUND"],
            **common,
        )
    # Refund already completed: the "where is my refund" claim is contradicted by evidence.
    return Finding(
        "unsupported_claim",
        "no_action",
        CONFIDENT,
        ["REFUND_ALREADY_COMPLETED"],
        actions=["SHARE_REFUND_STATUS_WITH_CUSTOMER"],
        **common,
    )


# --- delivered orders, delivery claims: shipment agent ---------------------------------------


async def delivery(run: CaseRun, order: dict[str, Any], claim: str) -> Finding:
    order_id = order["order_id"]
    run.assign(SHIPMENT, "CHECK_SHIPMENT")
    shipment = await run.fetch(SHIPMENT, "get_shipment", order_id=order_id)
    items = (await run.fetch(SHIPMENT, "get_order_items", order_id=order_id))["items"]
    base_cite = [
        _key("get_order", {"order_id": order_id}),
        _key("get_shipment", {"order_id": order_id}),
    ]
    if shipment.get("found") is False or not shipment.get("delivered_at"):
        run.handoff(SHIPMENT, "NO_DELIVERY_RECORD")
        return Finding(
            "insufficient_evidence",
            "needs_investigation",
            LOW,
            ["NO_DELIVERY_RECORD"],
            actions=["OPEN_CARRIER_TRACE", "ESCALATE_TO_MANUAL_REVIEW"],
            cite=base_cite,
            order_ids=[order_id],
        )

    conflicts = [
        (name, order.get(order_key), shipment.get(ship_key))
        for name, order_key, ship_key in CONFLICT_FIELDS
        if order.get(order_key)
        and shipment.get(ship_key)
        and order[order_key] != shipment[ship_key]
    ]
    estimated = shipment.get("estimated_delivery_date") or order["order_estimated_delivery_date"]
    delivered = shipment["delivered_at"]
    data_conflicts: list[dict[str, Any]] = []
    confidence = CONFIDENT
    if conflicts:
        run.handoff(SHIPMENT, "SOURCE_CONFLICT_DETECTED")
        sources = await ask_policy(run, "data_sources")
        trust_shipment = "shipment" in str(sources.get("delivery_date", "")).lower()
        for name, order_value, _ship_value in conflicts:
            resolved = name == "delivery_date" and trust_shipment
            data_conflicts.append(
                {
                    "field": name,
                    "sources": ["order", "shipment"],
                    "selected_source": "shipment" if resolved else None,
                    "resolution_code": (
                        "POLICY_CARRIER_TRACKING_AUTHORITATIVE"
                        if resolved
                        else "UNRESOLVED_NO_POLICY"
                    ),
                }
            )
            if name == "delivery_date" and not trust_shipment:
                delivered = order_value  # policy says otherwise: keep the order record
        policy_decided(
            run,
            "data_sources",
            "SELECT_SHIPMENT_DELIVERY_DATE" if trust_shipment else "SELECT_ORDER_DELIVERY_DATE",
        )
        unresolved = any(c["selected_source"] is None for c in data_conflicts)
        confidence = LOW + 0.3 if unresolved else RESOLVED_CONFLICT
        base_cite.append(_key("get_policy", {"topic": "data_sources"}))

    # Late = calendar day of delivery after calendar day of the estimate (policy definition).
    late = parse_time(delivered).date() > parse_time(estimated).date()
    run.handoff(SHIPMENT, "DELIVERED_LATE" if late else "DELIVERED_ON_TIME")
    await ask_policy(run, "late_delivery")
    cite = base_cite + [_key("get_policy", {"topic": "late_delivery"})]
    shipment_ids = [shipment["shipment_id"]] if shipment.get("shipment_id") else []
    common = {"order_ids": [order_id], "shipment_ids": shipment_ids, "conflicts": data_conflicts}

    if claim == "not_received" or not late:
        policy_decided(
            run,
            "late_delivery",
            "CLAIM_CONTRADICTED_DELIVERY_CONFIRMED"
            if claim == "not_received"
            else "CLAIM_CONTRADICTED_DELIVERED_ON_TIME",
        )
        cause = "DELIVERY_CONFIRMED_BY_CARRIER" if claim == "not_received" else "DELIVERED_ON_TIME"
        return Finding(
            "unsupported_claim",
            "no_action",
            min(confidence, 0.9),
            [cause],
            actions=["SHARE_DELIVERY_EVIDENCE_WITH_CUSTOMER"],
            cite=cite,
            **common,
        )

    # Seller is responsible when the handover (date AND time) is after the latest item limit.
    handed = parse_time(shipment["handed_to_carrier_at"])
    latest_limit = max(parse_time(i["shipping_limit_date"]) for i in items)
    freight_cents = sum(cents(i["freight_value"]) for i in items)
    cite.append(_key("get_order_items", {"order_id": order_id}))
    refund = [("LATE_DELIVERY_FREIGHT", freight_cents, order_id)]
    item_ids = [i["item_id"] for i in items]
    if handed > latest_limit:
        sellers = list(
            dict.fromkeys(
                i["seller_id"] for i in items if handed > parse_time(i["shipping_limit_date"])
            )
        )
        policy_decided(run, "late_delivery", "SELLER_LATE_HANDOVER")
        return Finding(
            "late_delivery_seller",
            "action_required",
            confidence,
            ["SELLER_LATE_HANDOVER_TO_CARRIER"],
            parties=[("seller", s) for s in sellers],
            refund_lines=refund,
            actions=["REFUND_FREIGHT", "NOTIFY_SELLER", "NOTIFY_CUSTOMER"],
            cite=cite,
            item_ids=item_ids,
            seller_ids=sellers,
            **common,
        )
    policy_decided(run, "late_delivery", "LOGISTICS_DELAY")
    return Finding(
        "late_delivery_logistics",
        "action_required",
        confidence,
        ["CARRIER_TRANSIT_DELAY"],
        parties=[("logistics_provider", shipment.get("carrier_id"))],
        refund_lines=refund,
        actions=["REFUND_FREIGHT", "OPEN_CARRIER_CLAIM", "NOTIFY_CUSTOMER"],
        cite=cite,
        item_ids=item_ids,
        **common,
    )


# --- delivered orders, payment claims: payment agent ----------------------------------------


async def payment(run: CaseRun, order: dict[str, Any]) -> Finding:
    order_id = order["order_id"]
    run.assign(PAYMENT, "CHECK_PAYMENTS")
    payments = await run.fetch(PAYMENT, "get_payments", order_id=order_id)
    items = (await run.fetch(PAYMENT, "get_order_items", order_id=order_id))["items"]
    captured = [p for p in payments.get("payments", []) if p["status"] == "captured"]
    order_cents = sum(cents(i["price"]) + cents(i["freight_value"]) for i in items)
    captured_cents = sum(cents(p["payment_value"]) for p in captured)
    pay_refs = [p["payment_reference"] for p in captured]
    o_key, p_key, i_key = (
        _key(t, {"order_id": order_id}) for t in ("get_order", "get_payments", "get_order_items")
    )
    if not captured or not items:
        run.handoff(PAYMENT, "PAYMENT_DATA_MISSING")
        return Finding(
            "insufficient_evidence",
            "needs_investigation",
            LOW,
            ["PAYMENT_DATA_MISSING"],
            actions=["ESCALATE_TO_MANUAL_REVIEW"],
            cite=[o_key, p_key, i_key],
            order_ids=[order_id],
        )

    # Duplicate: same authorization_id and same amount captured more than once.
    seen: dict[tuple[str, int], str] = {}
    duplicates: list[dict[str, Any]] = []
    for p in sorted(captured, key=lambda p: p.get("payment_sequential", 0)):
        key = (p.get("authorization_id") or "", cents(p["payment_value"]))
        if key[0] and key in seen:
            duplicates.append(p)
        else:
            seen[key] = p["payment_reference"]

    await ask_policy(run, "payments")
    pol_key = _key("get_policy", {"topic": "payments"})
    common = {"order_ids": [order_id], "payment_refs": pay_refs}
    if duplicates:
        run.handoff(PAYMENT, "DUPLICATE_CAPTURE_FOUND")
        policy_decided(run, "payments", "DUPLICATE_CAPTURE")
        return Finding(
            "duplicate_charge",
            "action_required",
            CONFIDENT,
            ["DUPLICATE_CAPTURE"],
            parties=[("payment_provider", None)],
            refund_lines=[
                ("DUPLICATE_CAPTURE", cents(p["payment_value"]), p["payment_reference"])
                for p in duplicates
            ],
            actions=["REFUND_DUPLICATE_CAPTURE", "NOTIFY_CUSTOMER"],
            cite=[o_key, p_key, pol_key],
            **common,
        )
    if captured_cents > order_cents:
        run.handoff(PAYMENT, "OVERCHARGE_FOUND")
        policy_decided(run, "payments", "OVERCHARGE")
        # The refund line points at the capture that exceeds the order total (the largest).
        target = max(captured, key=lambda p: p["payment_value"])["payment_reference"]
        return Finding(
            "payment_mismatch",
            "action_required",
            CONFIDENT,
            ["CAPTURED_ABOVE_ORDER_TOTAL"],
            parties=[("platform", None)],
            refund_lines=[("OVERCHARGE", captured_cents - order_cents, target)],
            actions=["REFUND_OVERCHARGE", "NOTIFY_CUSTOMER"],
            cite=[o_key, p_key, i_key, pol_key],
            item_ids=[i["item_id"] for i in items],
            **common,
        )
    if captured_cents == order_cents and len(captured) > 1:
        run.handoff(PAYMENT, "VALID_SPLIT_PAYMENT")
        policy_decided(run, "payments", "SPLIT_PAYMENT_VALID")
        return Finding(
            "valid_split_payment",
            "no_action",
            CONFIDENT,
            ["VALID_SPLIT_PAYMENT"],
            actions=["EXPLAIN_SPLIT_PAYMENT_TO_CUSTOMER"],
            cite=[o_key, p_key, i_key, pol_key],
            item_ids=[i["item_id"] for i in items],
            **common,
        )
    if captured_cents == order_cents:
        run.handoff(PAYMENT, "CHARGE_MATCHES_ORDER_TOTAL")
        policy_decided(run, "payments", "CLAIM_CONTRADICTED_SINGLE_CAPTURE")
        return Finding(
            "unsupported_claim",
            "no_action",
            0.9,
            ["CHARGE_MATCHES_ORDER_TOTAL"],
            actions=["SHARE_PAYMENT_EVIDENCE_WITH_CUSTOMER"],
            cite=[o_key, p_key, i_key, pol_key],
            **common,
        )
    run.handoff(PAYMENT, "UNDERPAYMENT_FOUND")  # captured less than the order: not a refund case
    return Finding(
        "insufficient_evidence",
        "needs_investigation",
        LOW,
        ["CAPTURED_BELOW_ORDER_TOTAL"],
        actions=["ESCALATE_TO_MANUAL_REVIEW"],
        cite=[o_key, p_key, i_key],
        **common,
    )


# --- verifier ------------------------------------------------------------------------------


def verify(run: CaseRun, f: Finding, *, cited_refs: list[str]) -> dict[str, Any]:
    """Check invariants on the draft; any failure downgrades the case, it is never 'fixed up'."""
    refund_cents = sum(amount for _, amount, _ in f.refund_lines)
    problems = []
    if any(ref not in run.consumed for ref in cited_refs):
        problems.append("REF_NOT_CONSUMED_IN_CASE")
    if not cited_refs:
        problems.append("NO_EVIDENCE")
    if f.case_status == "no_action" and refund_cents:
        problems.append("REFUND_WITHOUT_ACTION")
    if f.case_status == "action_required" and not f.actions:
        problems.append("ACTION_REQUIRED_WITHOUT_ACTION")
    if f.primary_issue == "insufficient_evidence" and (refund_cents or f.confidence > 0.5):
        problems.append("INSUFFICIENT_EVIDENCE_TOO_CONFIDENT")
    if any(amount <= 0 for _, amount, _ in f.refund_lines):
        problems.append("NON_POSITIVE_REFUND_LINE")
    for party, party_id in f.parties:
        if party == "seller" and party_id not in f.seller_ids:
            problems.append("SELLER_NOT_IN_ENTITIES")
        if party == "logistics_provider" and not f.shipment_ids:
            problems.append("CARRIER_WITHOUT_SHIPMENT")
    if not 0 <= f.confidence <= 1:
        problems.append("CONFIDENCE_OUT_OF_RANGE")

    if problems and f.primary_issue != "insufficient_evidence":
        f = Finding(
            "insufficient_evidence",
            "needs_investigation",
            LOW,
            ["VERIFIER_" + problems[0]],
            actions=["ESCALATE_TO_MANUAL_REVIEW"],
            order_ids=f.order_ids,
        )
        refund_cents = 0
    if f.primary_issue == "insufficient_evidence" and not f.parties:
        f.parties = [("unknown", None)]  # nobody can be blamed without evidence (as fallback.py)
    decision = "PASS" if not problems else "DOWNGRADED_" + problems[0]
    run.trace.emit(
        case_id=run.case_id,
        event_type="verification_completed",
        actor=VERIFIER,
        decision_code=decision,
        evidence_refs=cited_refs[:20] or None,
        attributes={"primary_issue": f.primary_issue, "refund_brl": brl(refund_cents)},
    )
    return {
        "schema_version": OUTPUT_SCHEMA_VERSION,
        "case_id": run.case_id,
        "assessment": {
            "primary_issue": f.primary_issue,
            "case_status": f.case_status,
            "confidence": f.confidence,
        },
        "affected_entities": {
            "order_ids": f.order_ids,
            "item_ids": f.item_ids,
            "seller_ids": f.seller_ids,
            "payment_references": list(dict.fromkeys(f.payment_refs)),
            "shipment_ids": f.shipment_ids,
        },
        "root_cause_analysis": {
            "ranked_causes": [{"cause_code": c, "rank": n} for n, c in enumerate(f.causes, 1)],
            "responsible_parties": [{"party_type": t, "party_id": i} for t, i in f.parties],
        },
        "evidence_refs": list(dict.fromkeys(cited_refs)),
        "data_conflicts": f.conflicts,
        "financial_resolution": {
            "currency": "BRL",
            "recommended_refund_brl": brl(refund_cents),
            "refund_lines": [
                {"reason_code": r, "amount_brl": brl(a), "entity_id": e}
                for r, a, e in f.refund_lines
            ],
        },
        "resolution_actions": f.actions,
    }
