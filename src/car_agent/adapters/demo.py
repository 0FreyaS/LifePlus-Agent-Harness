"""Small simulated inputs for the same selection and verification path as live tools."""


def _venues() -> list[dict]:
    return [
        {"id": f"local-{index}", "name": f"演示商家 {index}", "address": f"示例路 {index} 号",
         "location": location, "distance_m": distance, "rating": rating, "cost": cost, "photos": []}
        for index, (location, distance, rating, cost) in enumerate((
            ("120.22,31.47", 350, 4.3, 48),
            ("120.21,31.47", 620, 4.9, 65),
            ("120.20,31.47", 890, 4.5, 32),
        ), 1)
    ]


class DemoServices:
    def query(self, tool_name: str, args: dict) -> dict:
        if tool_name == "maps_local_search":
            items = [v for v in _venues() if v["distance_m"] <= args.get("radius_m", 3000)
                     and v["rating"] >= (args.get("min_rating") or 0)
                     and v["cost"] <= (args.get("max_cost") or 10000)]
            if args.get("sort_by") == "rating":
                items.sort(key=lambda v: -v["rating"])
            return {"items": items[:args.get("limit", 6)], "center": "120.26,31.47", "category": args["category"],
                    "source": "固定演示数据", "simulated": True}
        if tool_name == "maps_place_detail":
            venue = next((v for v in _venues() if v["id"] == args["poi_id"]), None)
            if not venue:
                return {"error": "找不到该演示商家", "retryable": False, "simulated": True}
            return {"item": {**venue, "phone": None, "opening_hours": None}, "simulated": True}
        if tool_name == "maps_weather":
            city = args["city"]
            return {"city": city, "date": args["forecast_date"], "day_weather": "晴转多云",
                    "low": "16", "high": "24", "source": "固定演示数据", "simulated": True}
        if tool_name == "maps_search":
            keyword = args["keywords"]
            return {"items": [
                {"id": "poi-1", "name": f"{keyword}·湖滨店", "address": "湖滨路 88 号", "location": "120.16,30.25"},
                {"id": "poi-2", "name": f"{keyword}·市民中心店", "address": "解放东路 18 号", "location": "120.21,30.24"},
                {"id": "poi-3", "name": f"{keyword}·城西店", "address": "文二西路 66 号", "location": "120.10,30.28"},
            ], "source": "固定演示数据", "simulated": True}
        if tool_name == "search_music":
            keyword = args["keyword"]
            return {"items": [
                {"id": "song-1", "name": keyword, "singer": "演示歌手", "album": "示例专辑"},
                {"id": "song-2", "name": f"{keyword} (Live)", "singer": "演示歌手", "album": "现场版"},
                {"id": "song-3", "name": f"{keyword} (Remix)", "singer": "演示歌手", "album": "混音版"},
            ], "source": "固定演示数据", "simulated": True}
        if tool_name == "maps_route":
            return {"origin": args.get("origin", ""), "destination": args.get("destination", ""),
                    "travel_mode": args.get("travel_mode", "driving"), "distance_m": "8200",
                    "duration_s": "1500", "tolls": "0", "steps": ["沿主路向东行驶", "进入目的地道路"],
                    "source": "固定演示数据", "simulated": True}
        return {"error": f"演示服务没有实现工具：{tool_name}"}

