"""Runtime evidence checks, not a substitute for a user-goal evaluation oracle."""
from __future__ import annotations

from .freshness import stale_receipt
from .route_geometry import point, valid_route_metrics


def _route_mismatch(action: str, slots: dict, route: dict, selected: dict, live: bool) -> str | None:
    """Compare only host-established coordinates. Place names may need geocoding."""
    def matches(field: str, expected) -> bool:
        location = point(expected)
        return location is not None and point(route.get(field)) == location

    same_mode = route.get("travel_mode") == slots.get("travel_mode")
    if action == "navigation_route":
        if not same_mode or not all(matches(key, slots.get(key)) for key in ("origin", "destination")):
            return "replanned_route_mismatch"
    elif action == "navigation_followup":
        if not same_mode or not matches("destination", slots.get("destination")):
            return "conversation_route_mismatch"
    elif live:
        if (slots.get("travel_mode") and not same_mode
                or point(slots.get("origin")) and not matches("origin", slots["origin"])
                or point(selected.get("location")) and not matches("destination", selected["location"])):
            return "selected_route_mismatch"
    return None


def verify_execution(state: dict) -> dict:
    domain, action = state.get("domain"), state.get("action")
    result, operation = state.get("tool_result", {}), state.get("operation_result", {})
    slots = state.get("slots", {})
    live = state.get("mode") == "live"
    problems = []
    positive_result = True
    evidence = []
    if state.get("status") in {"failed", "cancelled", "waiting_user"}:
        return {"contract_valid": False, "positive_result": False, "enforce_failure": False,
                "scope": "tool_evidence", "problems": [state["status"]], "evidence": []}
    route = result.get("route_result")
    route = route if isinstance(route, dict) else {}
    receipts = (result, operation, route)
    if live and any(receipt.get("simulated") for receipt in receipts):
        problems.append("live_result_is_simulated")
    if stale_receipt(result) or stale_receipt(route):
        problems.append("stale_tool_receipt")
    if any(receipt.get("error") or receipt.get("ok") is False for receipt in receipts):
        problems.append("tool_reported_failure")
    if domain == "weather":
        if not all(result.get(key) for key in ("city", "date", "day_weather")):
            problems.append("weather_receipt_incomplete")
        else:
            evidence.append("weather_fields")
    elif domain in {"navigation", "local_life", "music"}:
        items = result.get("items") or ([result["item"]] if result.get("item") else [])
        if not isinstance(items, list):
            problems.append("invalid_candidate_list")
            items = []
        positive_result = bool(items)
        selected = {}
        if items:
            selection = slots.get("selection", 1)
            if (type(selection) is not int or not 1 <= selection <= len(items)
                    or not isinstance(items[selection - 1], dict)):
                problems.append("selected_candidate_missing")
            else:
                selected = items[selection - 1]
                evidence.append("selected_candidate")
                if domain == "music" and live and not selected.get("url"):
                    problems.append("song_link_missing")
                if domain == "local_life" and action == "local_detail" and selected.get("id") != slots.get("poi_id"):
                    problems.append("poi_id_mismatch")
        if slots.get("route_requested"):
            if not valid_route_metrics(route) or (live and not route.get("navigation_url")):
                problems.append("route_receipt_incomplete")
            else:
                evidence.append("route_receipt")
            if mismatch := _route_mismatch(action, slots, route, selected, live):
                problems.append(mismatch)
    elif domain == "planning" and action in {"save_itinerary", "create_reminder", "cancel_reminder"}:
        expected = {"save_itinerary": "saved", "create_reminder": "scheduled", "cancel_reminder": "cancelled"}[action]
        if operation.get("status") != expected:
            problems.append("write_receipt_incomplete")
        if live and action in {"save_itinerary", "create_reminder"}:
            if not operation.get("item_id" if action == "save_itinerary" else "reminder_id"):
                problems.append("write_resource_id_missing")
        if not problems:
            evidence.append("write_receipt")
    elif domain == "planning":
        if not isinstance(result.get("items"), list):
            problems.append("list_receipt_incomplete")
        else:
            evidence.append("list_receipt")
    else:
        return {"contract_valid": True, "positive_result": bool(result.get("text")), "enforce_failure": False,
                "scope": "text_delivery_only", "problems": [], "evidence": ["text"] if result.get("text") else []}
    return {"contract_valid": not problems, "positive_result": positive_result,
            "enforce_failure": bool(problems), "scope": "tool_evidence",
            "problems": problems, "evidence": evidence}
