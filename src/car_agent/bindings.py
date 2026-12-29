"""Resolve dependency evidence identically during execution and offline verification."""
from __future__ import annotations

from .freshness import stale_receipt
from .intent_schema import SlotValues
from .route_geometry import point


def resolve_binding(state: dict, slot: str, path: str):
    receipt = state.get("tool_result", {})
    if not isinstance(receipt, dict):
        raise ValueError("前置工具回执格式不合法，未执行依赖任务")
    route = receipt.get("route_result", {})
    if route is None:
        route = {}
    if not isinstance(route, dict):
        raise ValueError("前置路线回执格式不合法，未执行依赖任务")
    if stale_receipt(receipt) or stale_receipt(route):
        raise ValueError("前置证据已过期，未执行依赖任务；请重新查询或规划后再确认。")
    if any(item.get("error") or item.get("ok") is False or (state.get("mode") == "live" and item.get("simulated"))
           for item in (receipt, route)):
        raise ValueError("前置工具未返回可信证据，未执行依赖任务")
    slots = state.get("slots", {})
    keys = path.split(".")[1:]
    if not keys or not isinstance(slots, dict):
        raise ValueError("绑定路径或前置槽位无效")
    selected = {}
    if keys[0] == "selected":
        items = receipt.get("items") or []
        # A list of alternatives is not an implicit choice. A single tool
        # result can still be consumed without an extra user interaction.
        if not isinstance(items, list):
            raise ValueError("前置候选列表无效")
        index = slots.get("selection", 1 if len(items) == 1 else None)
        if type(index) is not int or not 1 <= index <= len(items) or not isinstance(items[index - 1], dict):
            raise ValueError(f"前置任务未提供有效绑定证据：{path}")
        selected = items[index - 1]
    value = {"selected": selected, "route": route, "result": receipt, "slots": slots}
    for key in keys:
        if isinstance(value, list) and key.isdecimal() and len(key) <= 9 and int(key) < len(value):
            value = value[int(key)]
            continue
        if not isinstance(value, dict) or key not in value:
            raise ValueError(f"前置任务未提供绑定字段：{path}")
        value = value[key]
    if value is None or value == {} or (isinstance(value, str) and not value.strip()):
        raise ValueError(f"前置任务未提供有效绑定证据：{path}")
    if keys == ["selected", "location"] and point(value) is None:
        raise ValueError("选中地点没有有效坐标")
    try:
        return SlotValues.model_validate({slot: value}, strict=True).model_dump(exclude_none=True)[slot]
    except (ValueError, KeyError) as exc:
        raise ValueError(f"绑定接收字段{slot}与来源{path}的类型不兼容") from exc
