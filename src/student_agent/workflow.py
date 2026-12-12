from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any

from .fallback import insufficient_evidence_output
from .resilience import ResilientGateway
from .trace import TraceWriter


def money(value: Any) -> Decimal:
    """Keep financial arithmetic in cents, including sums of several captures."""
    amount = Decimal(str(value))
    if not amount.is_finite() or amount < 0:
        raise ValueError("Invalid monetary evidence")
    return amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def timestamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def ids(rows: list[dict[str, Any]], field: str) -> list[str]:
    return list(dict.fromkeys(row[field] for row in rows if row.get(field)))


class Investigation:
    """One case's coordinator, specialist handoffs and evidence ledger.

    Specialists own their tool calls. The coordinator selects work and combines
    findings; the verifier only inspects the resulting evidence and draft.
    """

    def __init__(self, case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter):
        self.case = case
        self.cid = case["case_id"]
        self.gateway = gateway
        self.trace = trace
        self.evidence: dict[str, dict[str, Any]] = {}
        self.entities: dict[str, list[str]] = {
            "order_ids": [], "item_ids": [], "seller_ids": [],
            "payment_references": [], "shipment_ids": [],
        }
        self.conflicts: list[dict[str, Any]] = []

    def emit(self, event: str, actor: str, **kwargs: Any) -> None:
        self.trace.emit(case_id=self.cid, event_type=event, actor=actor, **kwargs)

    def assign(self, agent: str, code: str) -> None:
        self.emit("task_assigned", "coordinator", target=agent, decision_code=code)

    def handoff(self, agent: str, code: str, refs: list[str]) -> None:
        self.emit("handoff", agent, target="coordinator", decision_code=code,
                  evidence_refs=refs)

    async def specialist(
        self, agent: str, code: str, calls: list[tuple[str, dict[str, str]]]
    ) -> list[dict[str, Any]]:
        self.assign(agent, code)
        results, refs = [], []
        available = await self.gateway.list_tools()
        for tool, arguments in calls:
            if tool not in available:
                raise ValueError(f"Required MCP tool is unavailable: {tool}")
            evidence = await self.gateway.call(tool, case_id=self.cid, **arguments)
            ref = evidence["evidence_ref"]
            self.evidence[ref] = evidence
            refs.append(ref)
            self.emit("tool_result_consumed", agent, tool_name=tool, evidence_refs=[ref])
            results.append(evidence["data"])
        self.handoff(agent, code + "_COMPLETED", refs)
        return results

    async def policy(self, topic: str) -> dict[str, Any]:
        result, = await self.specialist(
            "policy-agent", "CHECK_" + topic.upper(), [("get_policy", {"topic": topic})]
        )
        if result.get("topic") != topic or result.get("found") is False:
            raise ValueError("Missing policy evidence")
        self.emit("policy_decided", "policy-agent", decision_code="APPLY_" + topic.upper(),
                  evidence_refs=[next(reversed(self.evidence))])
        return result

    def draft(
        self, issue: str, status: str, party: str, actions: list[str],
        lines: list[dict[str, Any]] | None = None, party_id: str | None = None,
    ) -> dict[str, Any]:
        lines = lines or []
        total = sum((money(line["amount_brl"]) for line in lines), Decimal("0"))
        return {
            "schema_version": "day24-l3a-output-v2", "case_id": self.cid,
            "assessment": {"primary_issue": issue, "case_status": status, "confidence": 0.95},
            "affected_entities": self.entities,
            "root_cause_analysis": {
                "ranked_causes": [{"cause_code": issue.upper(), "rank": 1}],
                "responsible_parties": [{"party_type": party, "party_id": party_id}],
            },
            "evidence_refs": list(self.evidence), "data_conflicts": self.conflicts,
            "financial_resolution": {
                "currency": "BRL", "recommended_refund_brl": float(total), "refund_lines": lines,
            },
            "resolution_actions": actions,
        }

    def uncertain(self, reason: str) -> dict[str, Any]:
        output = insufficient_evidence_output(self.cid, reason=reason, evidence_refs=self.evidence)
        output["affected_entities"] = self.entities
        output["data_conflicts"] = self.conflicts
        return output

    @staticmethod
    def line(reason: str, amount: Decimal, entity: str) -> dict[str, Any]:
        return {"reason_code": reason, "amount_brl": float(amount), "entity_id": entity}

    async def investigate(self) -> dict[str, Any]:
        order_ids = self.case.get("referenced_order_ids", [])
        # A multi-order complaint needs separate allocation; never choose an arbitrary order.
        if len(order_ids) != 1:
            return self.uncertain("ORDER_SCOPE_UNRESOLVED")
        oid = order_ids[0]
        args = {"order_id": oid}
        order, = await self.specialist("order-agent", "LOOKUP_ORDER", [("get_order", args)])
        if order.get("found") is False:
            return self.uncertain("ORDER_NOT_FOUND")
        if order.get("order_id") != oid:
            return self.uncertain("ORDER_SCOPE_MISMATCH")
        self.entities["order_ids"] = [oid]
        item_data, = await self.specialist(
            "order-agent", "CHECK_ITEMS", [("get_order_items", args)]
        )
        if item_data.get("found") is False:
            return self.uncertain("ITEMS_NOT_FOUND")
        items = item_data["items"]
        self.entities["item_ids"] = ids(items, "item_id")
        self.entities["seller_ids"] = ids(items, "seller_id")
        if order.get("order_status") == "unavailable" and self.entities["seller_ids"]:
            await self.specialist("order-agent", "CHECK_SELLERS", [
                ("get_seller", {"seller_id": sid}) for sid in self.entities["seller_ids"]
            ])

        # Refund records take precedence over issuing another refund for a canceled order.
        message = self.case.get("customer_message", "").lower()
        refund_request = any(text in message for text in ("where is the refund", "received my refund"))
        if order.get("order_status") in {"canceled", "unavailable"} or refund_request:
            refund_data, = await self.specialist(
                "refund-agent", "CHECK_REFUNDS", [("get_refunds", args)]
            )
            if refund_data.get("found") is False:
                return self.uncertain("REFUNDS_NOT_FOUND")
            refunds = refund_data["refunds"]
            if refunds:
                return await self.resolve_refunds(refunds)

        delivery_request = any(text in message for text in (
            "late", "promised date", "never received", "package", "delivery",
        ))
        if delivery_request and order.get("order_status") not in {"canceled", "unavailable"}:
            return await self.resolve_delivery(oid, order, items)

        payment_data, = await self.specialist(
            "payment-agent", "CHECK_PAYMENTS", [("get_payments", args)]
        )
        if payment_data.get("found") is False:
            return self.uncertain("PAYMENTS_NOT_FOUND")
        payments = [p for p in payment_data["payments"] if p.get("status") == "captured"]
        self.entities["payment_references"] = ids(payments, "payment_reference")
        if not payments:
            return self.uncertain("NO_CAPTURE_EVIDENCE")
        captured = sum((money(p["payment_value"]) for p in payments), Decimal("0"))
        status = order.get("order_status")
        if status in {"canceled", "unavailable"}:
            policy = await self.policy("refund")
            if "full amount captured" not in policy.get("canceled_or_unavailable_after_payment", "").lower():
                return self.uncertain("UNSUPPORTED_REFUND_POLICY")
            issue = "canceled_order_paid" if status == "canceled" else "unavailable_order_paid"
            party = "platform" if status == "canceled" or not self.entities["seller_ids"] else "seller"
            return self.draft(issue, "action_required", party, ["REFUND_FULL_AMOUNT"],
                              [self.line("FULL_ORDER_REFUND", captured, oid)],
                              self.entities["seller_ids"][0] if party == "seller" else None)

        policy = await self.policy("payments")
        seen: set[tuple[str, Decimal]] = set()
        duplicates = []
        for payment in payments:
            auth = payment.get("authorization_id")
            key = (auth, money(payment["payment_value"]))
            if auth and key in seen:
                duplicates.append(payment)
            elif auth:
                seen.add(key)
        if duplicates:
            if "same authorization_id and amount" not in policy.get("duplicate_capture", ""):
                return self.uncertain("UNSUPPORTED_DUPLICATE_POLICY")
            lines = [self.line("DUPLICATE_CAPTURE", money(p["payment_value"]),
                               p["payment_reference"]) for p in duplicates]
            return self.draft("duplicate_charge", "action_required", "payment_provider",
                              ["REFUND_DUPLICATE_CAPTURE"], lines)
        if not items:
            return self.uncertain("NO_ITEM_TOTAL")
        expected = sum((money(i["price"]) + money(i["freight_value"]) for i in items), Decimal("0"))
        if captured > expected:
            if "refund the difference" not in policy.get("overcharge", "").lower():
                return self.uncertain("UNSUPPORTED_OVERCHARGE_POLICY")
            return self.draft("payment_mismatch", "action_required", "platform",
                              ["REFUND_OVERCHARGE"], [self.line("OVERCHARGE", captured - expected, oid)])
        if captured == expected and len(payments) > 1:
            if "sum equals items price plus freight" not in policy.get("split_payment", ""):
                return self.uncertain("UNSUPPORTED_SPLIT_POLICY")
            return self.draft("valid_split_payment", "no_action", "customer", ["EXPLAIN_SPLIT_PAYMENT"])
        if captured == expected:
            return self.draft("unsupported_claim", "no_action", "customer", ["EXPLAIN_PAYMENT_EVIDENCE"])
        return self.uncertain("CAPTURE_BELOW_ITEM_TOTAL")

    async def resolve_refunds(self, refunds: list[dict[str, Any]]) -> dict[str, Any]:
        self.entities["payment_references"] = ids(refunds, "payment_reference")
        policy = await self.policy("refund_sla")
        failed = [r for r in refunds if r.get("status") == "failed"]
        if failed:
            if "re-issue the full refund amount" not in policy.get("failed_refund", "").lower():
                return self.uncertain("UNSUPPORTED_REFUND_SLA")
            return self.draft("refund_failed", "action_required", "payment_provider",
                              ["REISSUE_REFUND"], [self.line("FAILED_REFUND_REISSUE", money(r["amount"]),
                                                            r["refund_id"]) for r in failed])
        if all(r.get("status") == "pending" for r in refunds):
            now = timestamp(self.case["received_at"])
            days = int(policy["processing_days"])
            for refund in refunds:
                start = timestamp(refund["requested_at"])
                deadline = timestamp(refund["expected_by"]) if refund.get("expected_by") else start + timedelta(days=days)
                if not start <= now <= deadline or deadline > start + timedelta(days=days):
                    return self.uncertain("REFUND_OUTSIDE_SLA")
            if "no new refund" not in policy.get("pending_within_sla", "").lower():
                return self.uncertain("UNSUPPORTED_PENDING_POLICY")
            return self.draft("refund_pending", "no_action", "platform", ["INFORM_REFUND_EXPECTED_DATE"])
        return self.uncertain("UNSUPPORTED_REFUND_STATE")

    async def resolve_delivery(
        self, oid: str, order: dict[str, Any], items: list[dict[str, Any]]
    ) -> dict[str, Any]:
        shipment, = await self.specialist(
            "shipment-agent", "CHECK_DELIVERY", [("get_shipment", {"order_id": oid})]
        )
        if shipment.get("found") is False or not shipment.get("delivered_at"):
            return self.uncertain("DELIVERY_NOT_PROVEN")
        self.entities["shipment_ids"] = [shipment["shipment_id"]]
        delivered = timestamp(shipment["delivered_at"])
        recorded = order.get("order_delivered_customer_date")
        if recorded and timestamp(recorded) != delivered:
            source_policy = await self.policy("data_sources")
            authoritative = "shipment" in source_policy.get("delivery_date", "").lower()
            self.conflicts.append({
                "field": "delivered_at", "sources": ["order", "shipment"],
                "selected_source": "shipment" if authoritative else None,
                "resolution_code": "PREFER_CARRIER_TRACKING" if authoritative else "UNRESOLVED_SOURCE_CONFLICT",
            })
            if not authoritative:
                return self.uncertain("SOURCE_CONFLICT_UNRESOLVED")
        policy = await self.policy("late_delivery")
        if "calendar day" not in policy.get("definition", ""):
            return self.uncertain("UNSUPPORTED_DELIVERY_POLICY")
        estimated = timestamp(order["order_estimated_delivery_date"])
        if delivered.date() <= estimated.date():
            return self.draft("unsupported_claim", "no_action", "customer", ["EXPLAIN_DELIVERY_EVIDENCE"])
        if not items or not shipment.get("handed_to_carrier_at"):
            return self.uncertain("NO_HANDOVER_EVIDENCE")
        if "total freight_value" not in policy.get("compensation", "") or "latest shipping_limit_date" not in policy.get("responsibility", ""):
            return self.uncertain("UNSUPPORTED_COMPENSATION_POLICY")
        limit = max(timestamp(item["shipping_limit_date"]) for item in items)
        seller_late = timestamp(shipment["handed_to_carrier_at"]) > limit
        freight = sum((money(item["freight_value"]) for item in items), Decimal("0"))
        if seller_late:
            party, party_id = "seller", next(iter(self.entities["seller_ids"]), None)
            issue = "late_delivery_seller"
        else:
            party, party_id = "logistics_provider", shipment.get("carrier_id")
            issue = "late_delivery_logistics"
        return self.draft(issue, "action_required", party, ["REFUND_FREIGHT"],
                          [self.line("LATE_DELIVERY_FREIGHT", freight, oid)], party_id)

    def verify(self, output: dict[str, Any]) -> dict[str, Any]:
        self.assign("verifier", "VERIFY_DRAFT")
        errors = []
        assessment = output["assessment"]
        financial = output["financial_resolution"]
        lines = financial["refund_lines"]
        total = money(financial["recommended_refund_brl"])
        if sum((money(line["amount_brl"]) for line in lines), Decimal("0")) != total:
            errors.append("REFUND_TOTAL_MISMATCH")
        if assessment["case_status"] == "no_action" and total:
            errors.append("NO_ACTION_WITH_REFUND")
        if assessment["case_status"] == "action_required" and not output["resolution_actions"]:
            errors.append("MISSING_ACTION")
        if output["case_id"] != self.cid or not set(output["evidence_refs"]) <= self.evidence.keys():
            errors.append("INVALID_EVIDENCE_OWNERSHIP")
        if assessment["primary_issue"] != "insufficient_evidence" and not output["evidence_refs"]:
            errors.append("NO_SUPPORTING_EVIDENCE")
        if not 0 <= assessment["confidence"] <= 1:
            errors.append("INVALID_CONFIDENCE")
        if assessment["primary_issue"] == "insufficient_evidence" and (
            assessment["confidence"] > 0.4 or total or assessment["case_status"] != "needs_investigation"
        ):
            errors.append("UNSAFE_INSUFFICIENT_EVIDENCE")
        supported: dict[str, set[str]] = {key: set() for key in self.entities}
        supported_lines: set[str] = set()
        for evidence in self.evidence.values():
            data = evidence["data"]
            if data.get("found") is False:
                continue
            for field, key in (("order_id", "order_ids"), ("shipment_id", "shipment_ids")):
                if data.get(field):
                    supported[key].add(data[field])
            for item in data.get("items", []):
                for field, key in (("item_id", "item_ids"), ("seller_id", "seller_ids")):
                    if item.get(field):
                        supported[key].add(item[field])
            supported["payment_references"].update(ids(data.get("payments", []), "payment_reference"))
            supported_lines.update(ids(data.get("refunds", []), "refund_id"))
        for key, values in output["affected_entities"].items():
            if not set(values) <= supported[key]:
                errors.append("UNSUPPORTED_ENTITY")
        supported_lines.update(supported["order_ids"] | supported["payment_references"])
        if any(line["entity_id"] not in supported_lines for line in lines):
            errors.append("UNSUPPORTED_REFUND_ENTITY")
        if any(conflict["selected_source"] is None for conflict in output["data_conflicts"]) and assessment["case_status"] != "needs_investigation":
            errors.append("UNRESOLVED_CONFLICT")
        if errors:
            output = self.uncertain(errors[0])
        self.emit("verification_completed", "verifier",
                  decision_code=errors[0] if errors else "PASS", evidence_refs=output["evidence_refs"],
                  attributes={"downgraded": bool(errors)})
        return output


async def solve_case(
    case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter
) -> dict[str, Any]:
    """Resolve a complaint using MCP evidence and bounded, rule-based handoffs.

    Missing business fields degrade safely. GatewayError is left to the CLI's
    existing retry/fallback reporting; this workflow never implements its own retries.
    """
    investigation = Investigation(case, gateway, trace)
    try:
        output = await investigation.investigate()
    except (KeyError, ValueError, TypeError, InvalidOperation):
        output = investigation.uncertain("INCOMPLETE_BUSINESS_EVIDENCE")
    return investigation.verify(output)
