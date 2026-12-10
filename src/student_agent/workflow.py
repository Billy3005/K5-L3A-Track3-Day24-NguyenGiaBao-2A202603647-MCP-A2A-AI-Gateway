from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from . import OUTPUT_SCHEMA_VERSION
from .fallback import insufficient_evidence_output
from .resilience import GatewayError, ResilientGateway
from .trace import TraceWriter

Record = dict[str, Any]
TOOLS = {
    "get_order": ("order-agent", "LOOKUP_ORDER", "order"),
    "get_order_items": ("order-agent", "CHECK_ITEMS", "item"),
    "get_seller": ("order-agent", "CHECK_SELLER", "seller"),
    "get_payments": ("payment-agent", "CHECK_CAPTURES", "payment"),
    "get_shipment": ("shipment-agent", "CHECK_TRACKING", "shipment"),
    "get_refunds": ("refund-agent", "CHECK_REFUNDS", "refund"),
    "get_policy": ("policy-agent", "LOOKUP_POLICY", "policy"),
}
DELIVERY_DELAY_CLAIM = re.compile(r"\blate\b|promised date|\bdelay(?:ed)?\b")
NON_RECEIPT_CLAIM = re.compile(r"\bnever received\b|\bnot delivered\b|\bhaven.t arrived\b")
REFUND_CLAIM = re.compile(
    r"where is (?:my|the) refund|received my refund|refund.*(?:pending|failed)"
)
ORDER_CLAIM = re.compile(r"cancel[le]*d|unavailable|out of stock")
ENTITIES = ("order_ids", "item_ids", "seller_ids", "payment_references", "shipment_ids")


class IncompleteEvidence(ValueError):
    """The tools completed, but their records cannot support the proposed decision."""


@dataclass
class Investigation:
    case_id: str
    order_id: str
    gateway: ResilientGateway
    trace: TraceWriter
    refs: dict[tuple[str, str], str] = field(default_factory=dict)
    scoped_ids: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))

    def emit(self, event_type: str, actor: str, **fields: Any) -> None:
        self.trace.emit(case_id=self.case_id, event_type=event_type, actor=actor, **fields)

    async def ask(self, tool: str, **arguments: str) -> Record:
        actor, task, domain = TOOLS[tool]
        arguments = arguments or {"order_id": self.order_id}
        argument, requested = next(iter(arguments.items()))
        self.emit("task_assigned", "coordinator", target=actor, decision_code=task)
        try:
            evidence = await self.gateway.call(tool, case_id=self.case_id, **arguments)
        except GatewayError:
            self.emit("handoff", actor, target="coordinator", decision_code="TOOL_UNAVAILABLE")
            raise
        data = evidence["data"]
        if (
            evidence.get("domain") != domain
            or not isinstance(data, dict)
            or data.get(argument) != requested
        ):
            self.emit(
                "handoff", actor, target="coordinator", decision_code="INVALID_SPECIALIST_RESULT"
            )
            raise IncompleteEvidence("INVALID_SPECIALIST_RESULT")

        ref = evidence["evidence_ref"]
        self.refs[tool, requested] = ref
        self.emit("tool_result_consumed", actor, tool_name=tool, evidence_refs=[ref])
        found = data.get("found", True) is True
        if found:
            try:
                self.remember_ids(tool, data)
            except IncompleteEvidence:
                self.emit(
                    "handoff",
                    actor,
                    target="coordinator",
                    decision_code="INVALID_SPECIALIST_RESULT",
                    evidence_refs=[ref],
                )
                raise
        self.emit(
            "handoff",
            actor,
            target="coordinator",
            evidence_refs=[ref],
            decision_code="EVIDENCE_RETURNED" if found else "ENTITY_NOT_FOUND",
        )
        return data

    def remember_ids(self, tool: str, data: Record) -> None:
        if tool == "get_order":
            self.scoped_ids["order_ids"].add(data["order_id"])
        elif tool == "get_order_items":
            for item in rows(data, "items"):
                self.scoped_ids["item_ids"].add(identifier(item, "item_id"))
                self.scoped_ids["seller_ids"].add(identifier(item, "seller_id"))
        elif tool == "get_payments":
            for payment in rows(data, "payments"):
                self.scoped_ids["payment_references"].add(identifier(payment, "payment_reference"))
        elif tool == "get_shipment":
            self.scoped_ids["shipment_ids"].add(identifier(data, "shipment_id"))
        elif tool == "get_refunds":
            for refund in rows(data, "refunds"):
                self.scoped_ids["refund_ids"].add(identifier(refund, "refund_id"))
                self.scoped_ids["payment_references"].add(identifier(refund, "payment_reference"))

    async def policy(self, topic: str, *required: str) -> Record:
        data = await self.ask("get_policy", topic=topic)
        if not all(data.get(key) for key in required):
            raise IncompleteEvidence("MISSING_POLICY_RULE")
        return data

    def citations(self, tools: tuple[str, ...], *policy_topics: str) -> list[str]:
        wanted = set(tools)
        return [
            ref
            for (tool, key), ref in self.refs.items()
            if tool in wanted or (tool == "get_policy" and key in policy_topics)
        ]


def identifier(row: Record, key: str) -> str:
    value = row.get(key)
    if not isinstance(value, str) or not 1 <= len(value) <= 128:
        raise IncompleteEvidence("MISSING_ENTITY_IDENTIFIER")
    return value


def rows(data: Record, key: str) -> list[Record]:
    value = data.get(key)
    if data.get("found", True) is not True:
        raise IncompleteEvidence("ENTITY_NOT_FOUND")
    if not isinstance(value, list) or not all(isinstance(row, dict) for row in value):
        raise IncompleteEvidence("INVALID_SPECIALIST_RESULT")
    return value


def cents(value: Any) -> int:
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or amount < 0:
            raise IncompleteEvidence("INVALID_MONETARY_AMOUNT")
        return int((amount * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    except InvalidOperation as exc:
        raise IncompleteEvidence("INVALID_MONETARY_AMOUNT") from exc


def timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed


@dataclass
class Decision:
    issue: str
    cause: str
    status: str
    action: str
    refs: list[str]
    confidence: float = 0.98
    parties: list[tuple[str, str | None]] = field(default_factory=list)
    items: list[Record] = field(default_factory=list)
    payment_refs: list[str] = field(default_factory=list)
    shipment_id: str | None = None
    refund_lines: list[tuple[str, int, str]] = field(default_factory=list)
    conflicts: list[Record] = field(default_factory=list)

    def output(self, inv: Investigation) -> Record:
        entities = {
            "order_ids": [inv.order_id],
            "item_ids": [item["item_id"] for item in self.items],
            "seller_ids": [item["seller_id"] for item in self.items],
            "payment_references": self.payment_refs,
            "shipment_ids": [self.shipment_id] if self.shipment_id else [],
        }
        return {
            "schema_version": OUTPUT_SCHEMA_VERSION,
            "case_id": inv.case_id,
            "assessment": {
                "primary_issue": self.issue,
                "case_status": self.status,
                "confidence": self.confidence,
            },
            "affected_entities": {key: list(dict.fromkeys(ids)) for key, ids in entities.items()},
            "root_cause_analysis": {
                "ranked_causes": [{"cause_code": self.cause, "rank": 1}],
                "responsible_parties": [
                    {"party_type": party, "party_id": identifier_}
                    for party, identifier_ in self.parties
                ],
            },
            "evidence_refs": self.refs,
            "data_conflicts": self.conflicts,
            "financial_resolution": {
                "currency": "BRL",
                "recommended_refund_brl": sum(amount for _, amount, _ in self.refund_lines) / 100,
                "refund_lines": [
                    {"reason_code": reason, "amount_brl": amount / 100, "entity_id": entity}
                    for reason, amount, entity in self.refund_lines
                ],
            },
            "resolution_actions": [self.action],
        }


async def captured_payments(inv: Investigation) -> list[Record]:
    payments = rows(await inv.ask("get_payments"), "payments")
    captures = [payment for payment in payments if payment.get("status") == "captured"]
    for payment in captures:
        cents(payment.get("payment_value"))
    return captures


async def payment_decision(inv: Investigation) -> Decision:
    captures = await captured_payments(inv)
    if not captures:
        raise IncompleteEvidence("NO_CAPTURE_RECORDS")

    await inv.policy("payments", "split_payment", "duplicate_capture", "overcharge")
    seen: set[tuple[str, int]] = set()
    duplicates = []
    captures.sort(key=lambda row: (row.get("payment_sequential") or 0, row["payment_reference"]))
    for payment in captures:
        authorization = payment.get("authorization_id")
        amount = cents(payment["payment_value"])
        if not isinstance(authorization, str) or not authorization or not amount:
            continue
        fingerprint = (authorization, amount)
        if fingerprint in seen:
            duplicates.append(("DUPLICATE_CAPTURE", amount, payment["payment_reference"]))
        seen.add(fingerprint)

    payment_refs = [payment["payment_reference"] for payment in captures]
    if duplicates:
        return Decision(
            "duplicate_charge",
            "DUPLICATE_CAPTURE",
            "action_required",
            "REFUND_DUPLICATE_CAPTURE",
            inv.citations(("get_payments",), "payments"),
            parties=[("payment_provider", None)],
            payment_refs=payment_refs,
            refund_lines=duplicates,
        )

    items = rows(await inv.ask("get_order_items"), "items")
    if not items:
        raise IncompleteEvidence("NO_ORDER_ITEMS")
    expected = sum(cents(item.get("price")) + cents(item.get("freight_value")) for item in items)
    difference = sum(cents(payment["payment_value"]) for payment in captures) - expected
    refs = inv.citations(("get_payments", "get_order_items"), "payments")
    if difference > 0:
        return Decision(
            "payment_mismatch",
            "OVERCHARGE",
            "action_required",
            "REFUND_OVERCHARGE",
            refs,
            parties=[("platform", None)],
            items=items,
            payment_refs=payment_refs,
            refund_lines=[("OVERCHARGE", difference, inv.order_id)],
        )
    if difference < 0:
        raise IncompleteEvidence("CAPTURE_TOTAL_BELOW_ORDER_TOTAL")
    if len(captures) > 1:
        return Decision(
            "valid_split_payment",
            "VALID_SPLIT_PAYMENT",
            "no_action",
            "EXPLAIN_SPLIT_PAYMENT",
            refs,
            items=items,
            payment_refs=payment_refs,
        )
    return Decision(
        "unsupported_claim",
        "PAYMENT_MATCHES_ORDER",
        "no_action",
        "EXPLAIN_PAYMENT_TOTAL",
        refs,
        items=items,
        payment_refs=payment_refs,
    )


async def refund_decision(
    inv: Investigation,
    refund: Record,
    received_at: Any,
) -> Decision:
    policy = await inv.policy(
        "refund_sla", "processing_days", "pending_within_sla", "failed_refund"
    )
    refs = inv.citations(("get_order", "get_refunds"), "refund_sla")
    payment_refs = [refund["payment_reference"]]
    status = refund.get("status")
    if status == "failed":
        amount = cents(refund.get("amount"))
        if not amount:
            raise IncompleteEvidence("NO_FAILED_REFUND_AMOUNT")
        return Decision(
            "refund_failed",
            "REFUND_PROCESSING_FAILED",
            "action_required",
            "REISSUE_REFUND",
            refs,
            parties=[("payment_provider", None)],
            payment_refs=payment_refs,
            refund_lines=[("FAILED_REFUND", amount, refund["refund_id"])],
        )
    if status == "pending":
        received = timestamp(received_at)
        deadline = timestamp(refund.get("expected_by"))
        requested = timestamp(refund.get("requested_at"))
        if deadline is None and requested is not None:
            days = policy["processing_days"]
            if type(days) is not int or not 1 <= days <= 365:
                raise IncompleteEvidence("INVALID_REFUND_SLA")
            deadline = requested + timedelta(days=days)
        if received is None or deadline is None:
            raise IncompleteEvidence("MISSING_REFUND_TIMESTAMPS")
        if received > deadline:
            return Decision(
                "refund_pending",
                "REFUND_SLA_EXCEEDED",
                "needs_investigation",
                "ESCALATE_REFUND_STATUS",
                refs,
                confidence=0.85,
                payment_refs=payment_refs,
            )
        return Decision(
            "refund_pending",
            "REFUND_WITHIN_SLA",
            "no_action",
            "INFORM_CUSTOMER_EXPECTED_DATE",
            refs,
            payment_refs=payment_refs,
        )
    if status in {"completed", "succeeded", "refunded"}:
        return Decision(
            "unsupported_claim",
            "REFUND_ALREADY_COMPLETED",
            "no_action",
            "EXPLAIN_REFUND_STATUS",
            refs,
            payment_refs=payment_refs,
        )
    raise IncompleteEvidence("UNRECOGNIZED_REFUND_STATUS")


async def closed_order_decision(inv: Investigation, status: str, received_at: Any) -> Decision:
    refunds = rows(await inv.ask("get_refunds"), "refunds")
    if refunds:
        if len(refunds) != 1:
            raise IncompleteEvidence("MULTIPLE_REFUND_RECORDS")
        return await refund_decision(inv, refunds[0], received_at)

    payments = await captured_payments(inv)
    total = sum(cents(payment["payment_value"]) for payment in payments)
    if not total:
        raise IncompleteEvidence("NO_CAPTURE_RECORDS")
    policy = await inv.policy(
        "refund", "canceled_or_unavailable_after_payment", "refund_line_entity"
    )
    if policy["refund_line_entity"] != "order_id":
        raise IncompleteEvidence("UNSUPPORTED_REFUND_ENTITY")

    items = []
    parties: list[tuple[str, str | None]] = [("platform", None)]
    tools = ("get_order", "get_payments")
    if status == "unavailable":
        items = rows(await inv.ask("get_order_items"), "items")
        sellers = list(dict.fromkeys(item["seller_id"] for item in items))
        for seller in sellers:
            profile = await inv.ask("get_seller", seller_id=seller)
            if profile.get("found", True) is not True:
                raise IncompleteEvidence("SELLER_NOT_FOUND")
        if sellers:
            parties = [("seller", seller) for seller in sellers]
        tools += ("get_order_items", "get_seller")

    reason = "ORDER_CANCELED" if status == "canceled" else "ITEM_UNAVAILABLE"
    return Decision(
        f"{status}_order_paid",
        reason,
        "action_required",
        "REFUND_FULL_AMOUNT",
        inv.citations(tools, "refund"),
        parties=parties,
        items=items,
        payment_refs=[payment["payment_reference"] for payment in payments],
        refund_lines=[(reason, total, inv.order_id)],
    )


async def shipment_decision(inv: Investigation, order: Record, message: str) -> Decision:
    shipment = await inv.ask("get_shipment")
    if shipment.get("found", True) is not True:
        raise IncompleteEvidence("SHIPMENT_NOT_FOUND")

    await inv.policy("late_delivery", "definition", "compensation", "responsibility")
    delivered = timestamp(shipment.get("delivered_at"))
    promised = timestamp(order.get("order_estimated_delivery_date"))
    order_delivered = timestamp(order.get("order_delivered_customer_date"))
    conflicts = []
    policy_topics = ["late_delivery"]
    if order_delivered != delivered:
        policy = await inv.policy("data_sources", "delivery_date")
        if "shipment" not in str(policy["delivery_date"]).lower():
            raise IncompleteEvidence("UNRESOLVED_DELIVERY_SOURCE")
        policy_topics.append("data_sources")
        conflicts.append(
            {
                "field": "delivered_at",
                "sources": ["order", "shipment"],
                "selected_source": "shipment",
                "resolution_code": "PREFER_CARRIER_TRACKING",
            }
        )

    shipment_id = shipment["shipment_id"]
    tools = ("get_order", "get_shipment")
    if delivered is None or promised is None:
        raise IncompleteEvidence("MISSING_DELIVERY_TIMESTAMPS")

    only_non_receipt = NON_RECEIPT_CLAIM.search(message) and not DELIVERY_DELAY_CLAIM.search(
        message
    )
    if delivered.date() <= promised.date() or only_non_receipt:
        reason = "CARRIER_DELIVERY_CONFIRMED" if only_non_receipt else "DELIVERED_ON_TIME"
        return Decision(
            "unsupported_claim",
            reason,
            "no_action",
            "EXPLAIN_CARRIER_TRACKING",
            inv.citations(tools, *policy_topics),
            confidence=0.95 if conflicts else 0.98,
            shipment_id=shipment_id,
            conflicts=conflicts,
        )

    items = rows(await inv.ask("get_order_items"), "items")
    limits = [timestamp(item.get("shipping_limit_date")) for item in items]
    handed_over = timestamp(shipment.get("handed_to_carrier_at"))
    if not items or handed_over is None or any(limit is None for limit in limits):
        raise IncompleteEvidence("MISSING_HANDOFF_TIMESTAMPS")
    latest_limit = max(limit for limit in limits if limit is not None)

    if handed_over > latest_limit:
        issue, cause = "late_delivery_seller", "LATE_SELLER_HANDOFF"
        sellers = list(dict.fromkeys(item["seller_id"] for item in items))
        parties = [("seller", seller) for seller in sellers]
    else:
        issue, cause = "late_delivery_logistics", "LATE_CARRIER_DELIVERY"
        parties = [("logistics_provider", identifier(shipment, "carrier_id"))]
    freight = sum(cents(item.get("freight_value")) for item in items)
    return Decision(
        issue,
        cause,
        "action_required",
        "REFUND_SHIPPING_FEE",
        inv.citations((*tools, "get_order_items"), *policy_topics),
        confidence=0.95 if conflicts else 0.98,
        parties=parties,
        items=items,
        shipment_id=shipment_id,
        conflicts=conflicts,
        refund_lines=[("LATE_DELIVERY_FREIGHT", freight, inv.order_id)] if freight else [],
    )


def verified(inv: Investigation, output: Record) -> bool:
    assessment, finance = output["assessment"], output["financial_resolution"]
    refs = output["evidence_refs"]
    entity_ids = output["affected_entities"]
    actions = output["resolution_actions"]
    lines = finance["refund_lines"]
    status = assessment["case_status"]
    amount = cents(finance["recommended_refund_brl"])
    scoped_line_ids = inv.scoped_ids["order_ids"] | inv.scoped_ids["payment_references"]
    scoped_line_ids |= inv.scoped_ids["refund_ids"]
    parties = output["root_cause_analysis"]["responsible_parties"]
    if not refs or len(refs) > 30 or not set(refs) <= set(inv.refs.values()):
        return False
    if any(
        len(entity_ids[key]) > 20 or set(entity_ids[key]) - inv.scoped_ids[key] for key in ENTITIES
    ):
        return False
    if len(lines) > 10 or any(line["entity_id"] not in scoped_line_ids for line in lines):
        return False
    if amount != sum(cents(line["amount_brl"]) for line in lines):
        return False
    if (status != "action_required" and amount != 0) or (
        status == "action_required" and not actions
    ):
        return False
    if len(parties) > 5 or any(
        party["party_type"] == "seller" and party["party_id"] not in entity_ids["seller_ids"]
        for party in parties
    ):
        return False
    confidence = assessment["confidence"]
    return 0 <= confidence <= 1 and (status != "needs_investigation" or confidence <= 0.85)


async def solve_case(case: Record, gateway: ResilientGateway, trace: TraceWriter) -> Record:
    """Route the report by topic, then resolve it from scoped MCP evidence and policy."""
    order_ids = list(dict.fromkeys(case.get("referenced_order_ids") or []))
    order_id = order_ids[0] if len(order_ids) == 1 and isinstance(order_ids[0], str) else ""
    inv = Investigation(case["case_id"], order_id, gateway, trace)
    try:
        if not order_id:
            raise IncompleteEvidence("ORDER_REFERENCE_REQUIRED")
        order = await inv.ask("get_order")
        if order.get("found", True) is not True:
            raise IncompleteEvidence("ORDER_NOT_FOUND")
        if case.get("customer_id") and order.get("customer_id") != case["customer_id"]:
            raise IncompleteEvidence("ORDER_CUSTOMER_MISMATCH")

        message = case.get("customer_message", "").casefold()
        status = order.get("order_status")
        if status in {"canceled", "unavailable"}:
            decision = await closed_order_decision(inv, status, case.get("received_at"))
        elif REFUND_CLAIM.search(message):
            refunds = rows(await inv.ask("get_refunds"), "refunds")
            if len(refunds) != 1:
                raise IncompleteEvidence("REFUND_RECORD_REQUIRED")
            decision = await refund_decision(inv, refunds[0], case.get("received_at"))
        elif DELIVERY_DELAY_CLAIM.search(message) or NON_RECEIPT_CLAIM.search(message):
            decision = await shipment_decision(inv, order, message)
        elif ORDER_CLAIM.search(message):
            raise IncompleteEvidence("ORDER_STATUS_DOES_NOT_MATCH_CLAIM")
        else:
            decision = await payment_decision(inv)

        output = decision.output(inv)
        policy_refs = [
            ref
            for (tool, _), ref in inv.refs.items()
            if tool == "get_policy" and ref in decision.refs
        ]
        inv.emit(
            "policy_decided",
            "policy-agent",
            decision_code=decision.action,
            evidence_refs=policy_refs,
        )
        inv.emit("task_assigned", "coordinator", target="verifier", decision_code="VERIFY_DECISION")
        if not verified(inv, output):
            raise IncompleteEvidence("VERIFICATION_REJECTED")
        result = "PASS"
    except IncompleteEvidence as exc:
        result = str(exc)
        output = insufficient_evidence_output(
            inv.case_id, reason=result, evidence_refs=inv.refs.values()
        )

    inv.emit(
        "verification_completed",
        "verifier",
        decision_code=result,
        evidence_refs=output["evidence_refs"],
    )
    return output
