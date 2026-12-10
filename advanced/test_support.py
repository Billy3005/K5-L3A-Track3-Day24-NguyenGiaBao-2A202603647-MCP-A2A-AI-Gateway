"""Small isolated MCP world for the two bonus test suites."""

from pathlib import Path

from evidence_mock.olist_world import empty_world
from evidence_mock.server import EvidenceService, build_server
from evidence_mock.world import WORLD_VERSION, World

CASE = {
    "case_id": "CASE_DEMO",
    "referenced_order_ids": ["demo-order"],
    "customer_id": "demo-customer",
    "received_at": "2018-01-01T12:00:00Z",
    "customer_message": "The order was canceled, but I was charged.",
}
DELIVERY_CASE = {
    "case_id": "CASE_DELIVERY",
    "referenced_order_ids": ["demo-delivery-order"],
    "customer_id": "demo-customer",
    "received_at": "2018-01-06T12:00:00Z",
}
CONTRACTS = Path(__file__).resolve().parents[1] / "contracts" / "schemas"


def mock_evidence_server(root: Path, *, fault_rate: float = 0):
    data = empty_world()
    data.update(
        world_version=WORLD_VERSION,
        case_scopes={
            "CASE_DEMO": {"order_ids": ["demo-order"]},
            "CASE_DELIVERY": {"order_ids": ["demo-delivery-order"]},
        },
    )
    data["orders"]["demo-order"] = {
        "order_id": "demo-order",
        "customer_id": "demo-customer",
        "order_status": "canceled",
    }
    data["payments"]["demo-order"] = [
        {
            "payment_reference": "demo-payment",
            "authorization_id": "demo-auth",
            "payment_value": 31.85,
            "status": "captured",
        }
    ]
    data["orders"]["demo-delivery-order"] = {
        "order_id": "demo-delivery-order",
        "customer_id": "demo-customer",
        "order_status": "delivered",
        "order_estimated_delivery_date": "2018-01-03 00:00:00",
        "order_delivered_customer_date": "2018-01-05 11:00:00",
    }
    data["shipments"]["demo-delivery-order"] = {
        "order_id": "demo-delivery-order",
        "shipment_id": "demo-shipment",
        "carrier_id": "demo-carrier",
        "handed_to_carrier_at": "2018-01-02 09:00:00",
        "delivered_at": "2018-01-05 11:00:00",
    }
    data["items"]["demo-delivery-order"] = [
        {
            "item_id": "demo-item",
            "product_id": "demo-product",
            "seller_id": "demo-seller",
            "shipping_limit_date": "2018-01-02 18:00:00",
            "price": 20.0,
            "freight_value": 8.5,
        }
    ]
    data["policies"] = {
        "refund": {
            "canceled_or_unavailable_after_payment": "Refund the full captured amount.",
            "refund_line_entity": "order_id",
        },
        "late_delivery": {
            "definition": "Delivered after the estimated calendar date.",
            "compensation": "Refund the freight.",
            "responsibility": "Use the item deadline to identify seller or carrier.",
        },
    }
    service = EvidenceService(
        World(data), root / "test-audit.jsonl", fault_rate=fault_rate, seed=31
    )
    return build_server(service)
