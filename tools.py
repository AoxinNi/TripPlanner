#!/usr/bin/env python3
"""External tool implementations for the 行程定制 Agent (API + MCP).

THE BRIDGE — how the agent gets from the ontology to a callable
---------------------------------------------------------------
Each Action node in ``data/operation_ontology.json`` carries a ``tools`` list,
e.g. the ``queryWeather`` action has::

    "tools": [{"type": "api", "name": "和风天气 API"}]

Every ``name`` in that list is registered in this module's ``TOOL_REGISTRY``
under the *exact same string*. So the agent's loop is:

    1. read the current Action node from the operation ontology
    2. for each entry in node["tools"], call ``call_tool(entry["name"], **params)``
       (or grab the function via ``get_tool(name)`` / ``tools_for_action(action_id)``)

``tools_for_action("queryWeather")`` returns the resolved callables directly,
so the agent never has to hard-code which function belongs to which step — the
ontology is the single source of truth for *what* to call, this file for *how*.

NOTE: these are realistic **stubs**. Each returns deterministic mock data in the
shape the real provider would return, and every docstring marks the real
endpoint/SDK to swap in. Replace the body, keep the signature, and the agent
wiring keeps working unchanged.
"""
from __future__ import annotations

import inspect
import json
import os
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import (Any, Callable, Dict, List, Optional, Union,
                    get_args, get_origin, get_type_hints)

ROOT = os.path.dirname(os.path.abspath(__file__))
OPERATION_ONTOLOGY = os.path.join(ROOT, "data", "operation_ontology.json")


# ════════════════════════════════════════════════════════════════════════════
# Registry
# ════════════════════════════════════════════════════════════════════════════
@dataclass
class ToolSpec:
    name: str                 # exact name as it appears in operation_ontology.json
    kind: str                 # "api" | "mcp"
    func: Callable[..., dict]
    description: str
    slug: str = ""            # ASCII id usable as an OpenAI function name
    parameters: dict = field(default_factory=dict)   # JSON-Schema of the params

    def __call__(self, **kwargs) -> dict:
        return self.func(**kwargs)


TOOL_REGISTRY: Dict[str, ToolSpec] = {}   # ontology name -> spec
_SLUG_INDEX: Dict[str, ToolSpec] = {}     # ASCII slug   -> spec


_PY_JSON = {str: "string", int: "integer", float: "number", bool: "boolean"}


def _json_type(ann) -> dict:
    """Map a Python annotation to a JSON-Schema fragment."""
    if ann is inspect._empty:
        return {"type": "string"}
    origin = get_origin(ann)
    if origin is Union:                                   # Optional[X] == Union[X, None]
        args = [a for a in get_args(ann) if a is not type(None)]
        return _json_type(args[0]) if args else {"type": "string"}
    if origin in (list, List):
        item = (get_args(ann) or (str,))[0]
        if item is dict or get_origin(item) is dict:
            return {"type": "array", "items": {"type": "object"}}
        return {"type": "array", "items": _json_type(item)}
    if ann is dict or origin is dict:
        return {"type": "object"}
    return {"type": _PY_JSON.get(ann, "string")}


def _build_schema(fn: Callable) -> dict:
    """Derive an OpenAI-compatible parameter schema from a function signature.

    Uses get_type_hints so it works under ``from __future__ import annotations``
    (where raw annotations are strings).
    """
    try:
        hints = get_type_hints(fn)
    except Exception:
        hints = {}
    props, required = {}, []
    for pname, p in inspect.signature(fn).parameters.items():
        if p.kind in (p.VAR_KEYWORD, p.VAR_POSITIONAL):
            continue
        props[pname] = _json_type(hints.get(pname, inspect._empty))
        if p.default is inspect._empty:
            required.append(pname)
    return {"type": "object", "properties": props,
            "required": required, "additionalProperties": False}


def tool(name: str, kind: str):
    """Register a function under the ontology tool ``name`` (api|mcp)."""
    def deco(fn: Callable[..., dict]) -> Callable[..., dict]:
        desc = (fn.__doc__ or "").strip().split("\n", 1)[0]
        spec = ToolSpec(name=name, kind=kind, func=fn, description=desc,
                        slug=fn.__name__, parameters=_build_schema(fn))
        TOOL_REGISTRY[name] = spec
        _SLUG_INDEX[fn.__name__] = spec
        return fn
    return deco


def _envelope(tool_name: str, data: Any, **meta) -> dict:
    """Uniform response shape so the agent can treat every tool the same."""
    return {"ok": True, "tool": tool_name, "data": data, **meta}


# ════════════════════════════════════════════════════════════════════════════
# API tools — 高德地图 (Amap)
# ════════════════════════════════════════════════════════════════════════════
@tool("高德地图 地理编码", "api")
def amap_geocode(*, address: str, city: Optional[str] = None) -> dict:
    """高德地图 地理编码：把地名/地址解析为经纬度坐标 (GET /v3/geocode/geo).

    Used by: collectDestination, collectOrigin.
    """
    # REAL: GET https://restapi.amap.com/v3/geocode/geo?address=..&key=AMAP_KEY
    h = abs(hash((address, city))) % 1000 / 10000
    return _envelope("高德地图 地理编码", {
        "address": address,
        "city": city or address,
        "location": {"lng": round(116.40 + h, 6), "lat": round(39.90 + h, 6)},
        "level": "城市" if not city else "区县",
        "adcode": "%06d" % (abs(hash(address)) % 1000000),
    })


@tool("高德地图 路线规划", "api")
def amap_route(*, origin: str, destination: str, mode: str = "driving") -> dict:
    """高德地图 路线规划：两点间出行耗时/距离 (GET /v3/direction/{mode}).

    Used by: orderNodesByGeo, queryTransferTime, checkTimeWindowConflict.
    mode ∈ {driving, walking, transit, bicycling}.
    """
    # REAL: GET https://restapi.amap.com/v3/direction/driving?origin=..&destination=..
    dist_km = round(2 + abs(hash((origin, destination))) % 280 / 10, 1)
    speed = {"walking": 5, "bicycling": 14, "transit": 22, "driving": 35}.get(mode, 30)
    minutes = int(dist_km / speed * 60)
    return _envelope("高德地图 路线规划", {
        "origin": origin, "destination": destination, "mode": mode,
        "distance_km": dist_km, "duration_min": minutes,
        "toll_yuan": round(dist_km * 0.5, 1) if mode == "driving" else 0,
    })


@tool("高德地图 公交/驾车路线", "api")
def amap_transit_route(*, origin: str, destination: str, prefer: str = "transit") -> dict:
    """高德地图 公交/驾车路线：给出可落地的交通段方案 (公交 + 驾车对比).

    Used by: insertTransferSegment.
    """
    drive = amap_route(origin=origin, destination=destination, mode="driving")["data"]
    transit = amap_route(origin=origin, destination=destination, mode="transit")["data"]
    return _envelope("高德地图 公交/驾车路线", {
        "origin": origin, "destination": destination, "prefer": prefer,
        "options": [
            {"mode": "transit", "duration_min": transit["duration_min"],
             "detail": "地铁+步行", "cost_yuan": 4},
            {"mode": "driving", "duration_min": drive["duration_min"],
             "detail": "打车", "cost_yuan": round(drive["distance_km"] * 2.3 + 13, 1)},
        ],
        "recommended": prefer,
    })


@tool("高德地图 多点路线", "api")
def amap_multipoint_route(*, points: List[str], mode: str = "driving") -> dict:
    """高德地图 多点路线：多点最优访问顺序 (TSP) + 总耗时 (路径规划 2.0).

    Used by: calcOptimalRoute.  points = 有序或无序的地点名列表。
    """
    # REAL: 高德 路径规划 2.0 / 多目的地距离矩阵
    order = sorted(range(len(points)), key=lambda i: abs(hash(points[i])))
    legs, total = [], 0
    for a, b in zip(order, order[1:]):
        leg = amap_route(origin=points[a], destination=points[b], mode=mode)["data"]
        legs.append(leg)
        total += leg["duration_min"]
    return _envelope("高德地图 多点路线", {
        "visit_order": [points[i] for i in order],
        "legs": legs, "total_duration_min": total, "mode": mode,
    })


@tool("高德地图 周边搜索", "api")
def amap_nearby(*, location: str, keyword: str = "景点", radius_m: int = 3000,
                limit: int = 5) -> dict:
    """高德地图 周边搜索：在某地点周边按关键词找 POI (GET /v3/place/around).

    Used by: addNode, replaceNode.
    """
    base = abs(hash((location, keyword)))
    pois = [{
        "name": f"{keyword}·{location}周边 {i + 1}",
        "distance_m": (base >> i) % radius_m,
        "rating": round(3.8 + ((base >> i) % 12) / 10, 1),
        "type": keyword,
    } for i in range(limit)]
    pois.sort(key=lambda p: p["distance_m"])
    return _envelope("高德地图 周边搜索", pois, count=len(pois))


# ════════════════════════════════════════════════════════════════════════════
# API tools — 携程 (Ctrip) / 12306 / 酒店预订
# ════════════════════════════════════════════════════════════════════════════
@tool("携程酒店 API", "api")
def ctrip_hotels(*, city: str, checkin: Optional[str] = None,
                 checkout: Optional[str] = None, budget_per_night: Optional[int] = None,
                 limit: int = 5) -> dict:
    """携程酒店 API：按城市/日期/预算检索候选酒店.

    Used by: queryCandidateHotels, assignAccommodation.
    """
    base = abs(hash((city, checkin)))
    hotels = []
    for i in range(limit):
        price = 200 + (base >> i) % 800
        if budget_per_night and price > budget_per_night:
            price = budget_per_night - (base >> i) % 50
        hotels.append({
            "name": f"{city} 酒店 {i + 1}", "price_per_night": price,
            "star": 3 + (i % 3), "rating": round(4.0 + (i % 10) / 10, 1),
            "checkin": checkin, "checkout": checkout,
        })
    hotels.sort(key=lambda h: h["price_per_night"])
    return _envelope("携程酒店 API", hotels, count=len(hotels))


@tool("携程机票 API", "api")
def ctrip_flights(*, origin: str, destination: str, dep_date: Optional[str] = None,
                  limit: int = 4) -> dict:
    """携程机票 API：城际航班查询.

    Used by: queryIntercityTransport.
    """
    base = abs(hash((origin, destination, dep_date)))
    flights = [{
        "flight_no": f"MU{1000 + (base >> i) % 8000}",
        "dep": origin, "arr": destination,
        "dep_time": f"{6 + i * 3:02d}:{(base >> i) % 6 * 10:02d}",
        "duration_min": 90 + (base >> i) % 180,
        "price_yuan": 480 + (base >> i) % 1500,
    } for i in range(limit)]
    flights.sort(key=lambda f: f["price_yuan"])
    return _envelope("携程机票 API", flights, count=len(flights))


@tool("12306 API", "api")
def railway_12306(*, origin: str, destination: str, dep_date: Optional[str] = None,
                  limit: int = 4) -> dict:
    """12306 API：铁路车次/票价/余票查询 (也用于下单转预订).

    Used by: queryIntercityTransport, convertToBooking.
    """
    base = abs(hash((origin, destination, dep_date)))
    trains = [{
        "train_no": f"G{100 + (base >> i) % 800}",
        "from": origin, "to": destination,
        "dep_time": f"{7 + i * 2:02d}:{(base >> i) % 6 * 10:02d}",
        "duration_min": 120 + (base >> i) % 300,
        "seats": {"二等座": 553 - (base >> i) % 200, "一等座": 90 - (base >> i) % 60},
        "price_yuan": {"二等座": 250 + (base >> i) % 600, "一等座": 400 + (base >> i) % 900},
    } for i in range(limit)]
    return _envelope("12306 API", trains, count=len(trains))


@tool("酒店预订 API", "api")
def hotel_booking(*, hotel_name: str, checkin: str, checkout: str,
                  guests: int = 2) -> dict:
    """酒店预订 API：实际下单锁房 (区别于检索).

    Used by: convertToBooking.
    """
    return _envelope("酒店预订 API", {
        "booking_id": "HB" + datetime.now().strftime("%y%m%d") + "%04d" % (abs(hash(hotel_name)) % 10000),
        "hotel": hotel_name, "checkin": checkin, "checkout": checkout,
        "guests": guests, "status": "confirmed",
    })


@tool("携程价格 API", "api")
def ctrip_price(*, items: List[dict]) -> dict:
    """携程价格 API：对行程内的住宿/交通/门票项做实时报价合计.

    Used by: estimateTotalCost.  items = [{type, name, qty?}].
    """
    catalog = {"hotel": 520, "flight": 760, "train": 430, "ticket": 120, "transfer": 35}
    breakdown, total = [], 0
    for it in items:
        unit = catalog.get(it.get("type"), 100)
        qty = it.get("qty", 1)
        sub = unit * qty
        total += sub
        breakdown.append({**it, "unit_yuan": unit, "subtotal_yuan": sub})
    return _envelope("携程价格 API", {"breakdown": breakdown, "total_yuan": total})


@tool("携程下单 API", "api")
def ctrip_order(*, items: List[dict], contact: Optional[str] = None) -> dict:
    """携程下单 API：把行程内可预订项统一下单.

    Used by: convertToBooking.
    """
    return _envelope("携程下单 API", {
        "order_id": "CT" + datetime.now().strftime("%y%m%d%H%M"),
        "item_count": len(items), "status": "submitted", "contact": contact,
    })


# ════════════════════════════════════════════════════════════════════════════
# API tools — 演出 / 餐饮 / 天气 / 预约 / 分享
# ════════════════════════════════════════════════════════════════════════════
@tool("大麦网 API", "api")
def damai_performances(*, city: str, date_from: Optional[str] = None,
                       category: str = "演出", limit: int = 5) -> dict:
    """大麦网 API：演唱会/话剧/展览等演出票务检索.

    Used by: queryCandidatePerformances.
    """
    base = abs(hash((city, category)))
    shows = [{
        "title": f"{city}{category} {i + 1}", "venue": f"{city}大剧院",
        "date": date_from, "price_from": 180 + (base >> i) % 800,
        "remaining": (base >> i) % 200,
    } for i in range(limit)]
    return _envelope("大麦网 API", shows, count=len(shows))


@tool("猫眼演出 API", "api")
def maoyan_performances(*, city: str, date_from: Optional[str] = None,
                        limit: int = 5) -> dict:
    """猫眼演出 API：演出/电影场次与评分 (与大麦互补，去重后合并).

    Used by: queryCandidatePerformances.
    """
    base = abs(hash(("maoyan", city)))
    shows = [{
        "title": f"{city}热门演出 {i + 1}", "rating": round(8.0 + (i % 20) / 10, 1),
        "date": date_from, "price_from": 150 + (base >> i) % 700,
    } for i in range(limit)]
    return _envelope("猫眼演出 API", shows, count=len(shows))


@tool("大众点评 API", "api")
def dianping(*, location: str, keyword: str = "美食", limit: int = 5) -> dict:
    """大众点评 API：餐饮/POI 评分、人均、推荐菜.

    Used by: insertDiningNode, addNode, replaceNode.
    """
    base = abs(hash((location, keyword)))
    shops = [{
        "name": f"{location}{keyword}店 {i + 1}",
        "rating": round(4.0 + (i % 10) / 10, 1),
        "avg_price": 40 + (base >> i) % 200,
        "category": keyword,
    } for i in range(limit)]
    shops.sort(key=lambda s: -s["rating"])
    return _envelope("大众点评 API", shops, count=len(shops))


@tool("美团 API", "api")
def meituan(*, location: str, keyword: str = "餐饮", limit: int = 5) -> dict:
    """美团 API：到店餐饮团购/营业状态.

    Used by: insertDiningNode.
    """
    base = abs(hash(("meituan", location, keyword)))
    deals = [{
        "name": f"{location}{keyword} {i + 1}",
        "deal_price": 30 + (base >> i) % 150,
        "open_now": (base >> i) % 2 == 0,
    } for i in range(limit)]
    return _envelope("美团 API", deals, count=len(deals))


@tool("美团价格 API", "api")
def meituan_price(*, items: List[dict]) -> dict:
    """美团价格 API：餐饮/休闲项实时团购价 (与携程价格合并估总).

    Used by: estimateTotalCost.
    """
    breakdown, total = [], 0
    for it in items:
        unit = it.get("avg_price", 60)
        sub = unit * it.get("qty", 1)
        total += sub
        breakdown.append({**it, "subtotal_yuan": sub})
    return _envelope("美团价格 API", {"breakdown": breakdown, "total_yuan": total})


@tool("和风天气 API", "api")
def qweather(*, city: str, start: Optional[str] = None, days: int = 3) -> dict:
    """和风天气 API：多日天气预报 (GET /v7/weather/{days}d).

    Used by: queryWeather.
    """
    # REAL: GET https://api.qweather.com/v7/weather/3d?location=..&key=QWEATHER_KEY
    try:
        d0 = datetime.strptime(start, "%Y-%m-%d").date() if start else date.today()
    except (ValueError, TypeError):
        d0 = date.today()
    conditions = ["晴", "多云", "小雨", "阴", "雷阵雨"]
    base = abs(hash(city))
    forecast = [{
        "date": (d0 + timedelta(days=i)).isoformat(),
        "condition": conditions[(base >> i) % len(conditions)],
        "temp_high": 18 + (base >> i) % 15, "temp_low": 8 + (base >> i) % 10,
        "rain": conditions[(base >> i) % len(conditions)] in ("小雨", "雷阵雨"),
    } for i in range(days)]
    return _envelope("和风天气 API", {"city": city, "forecast": forecast})


@tool("景区预约 API", "api")
def reservation_check(*, attraction: str, visit_date: str,
                      party_size: int = 1) -> dict:
    """景区预约 API：查限流/预约名额与提前预约要求.

    Used by: checkReservationFeasibility.
    """
    base = abs(hash((attraction, visit_date)))
    need = base % 3 != 0
    quota = base % 5000
    return _envelope("景区预约 API", {
        "attraction": attraction, "date": visit_date,
        "reservation_required": need,
        "advance_days": 1 + base % 7 if need else 0,
        "remaining_quota": quota,
        "feasible": (not need) or quota >= party_size,
    })


@tool("微信分享 API", "api")
def wechat_share(*, title: str, url: str, summary: str = "") -> dict:
    """微信分享 API：生成微信可分享的卡片/链接.

    Used by: shareItinerary.
    """
    return _envelope("微信分享 API", {
        "share_id": "WX" + "%08d" % (abs(hash(url)) % 10 ** 8),
        "title": title, "url": url, "summary": summary, "channel": "wechat",
    })


# ════════════════════════════════════════════════════════════════════════════
# MCP tools
# ════════════════════════════════════════════════════════════════════════════
@tool("PDF 生成 MCP", "mcp")
def mcp_pdf_generate(*, title: str, content: Any,
                     filename: Optional[str] = None) -> dict:
    """PDF 生成 MCP：把行程单渲染为 PDF 文件.

    Used by: generateItinerarySheet, exportItinerary.
    """
    fn = filename or (title.replace(" ", "_") + ".pdf")
    return _envelope("PDF 生成 MCP", {
        "filename": fn, "pages": max(1, len(json.dumps(content, ensure_ascii=False)) // 1800 + 1),
        "mime": "application/pdf", "uri": f"file:///tmp/{fn}",
    })


@tool("云存储 MCP (OSS)", "mcp")
def mcp_cloud_storage(*, key: str, payload: Any, bucket: str = "itineraries") -> dict:
    """云存储 MCP (OSS)：把行程/模板持久化到对象存储.

    Used by: saveItinerary, saveAsTemplate.
    """
    return _envelope("云存储 MCP (OSS)", {
        "bucket": bucket, "key": key,
        "uri": f"oss://{bucket}/{key}",
        "size_bytes": len(json.dumps(payload, ensure_ascii=False).encode("utf-8")),
        "version": datetime.now().strftime("%Y%m%d%H%M%S"),
    })


@tool("邮件 MCP", "mcp")
def mcp_email(*, to: str, subject: str, body: str,
              attachments: Optional[List[str]] = None) -> dict:
    """邮件 MCP：把行程单作为邮件发送给用户.

    Used by: shareItinerary.
    """
    return _envelope("邮件 MCP", {
        "to": to, "subject": subject,
        "attachments": attachments or [], "status": "queued",
        "message_id": "MAIL" + datetime.now().strftime("%y%m%d%H%M%S"),
    })


@tool("日历 MCP (iCal)", "mcp")
def mcp_calendar(*, events: List[dict], calendar_name: str = "我的行程") -> dict:
    """日历 MCP (iCal)：把行程片段导出为 .ics 日历事件.

    Used by: exportItinerary.  events = [{title, start, end, location?}].
    """
    return _envelope("日历 MCP (iCal)", {
        "calendar": calendar_name, "event_count": len(events),
        "filename": calendar_name + ".ics", "mime": "text/calendar",
    })


# ════════════════════════════════════════════════════════════════════════════
# Resolution helpers — the ontology → function bridge
# ════════════════════════════════════════════════════════════════════════════
def get_tool(name: str) -> ToolSpec:
    """Resolve a tool name (as written in the ontology) to its ToolSpec."""
    if name not in TOOL_REGISTRY:
        raise KeyError(f"未注册的工具: {name!r}（请在 tools.py 中实现并 @tool 注册）")
    return TOOL_REGISTRY[name]


def call_tool(name: str, **params) -> dict:
    """Invoke a registered tool by its ontology name. Returns its envelope."""
    return get_tool(name)(**params)


def _load_operation_nodes() -> Dict[str, dict]:
    with open(OPERATION_ONTOLOGY, encoding="utf-8") as fh:
        data = json.load(fh)
    return {n["id"]: n for n in data["nodes"]}


def tools_for_action(action_id: str) -> List[ToolSpec]:
    """Read the operation ontology and return the callables an Action declares.

    This is what lets the agent stay declarative: given the current step's id,
    it gets back ready-to-call ToolSpec objects without hard-coding any mapping.
    Unknown / unregistered tool names are skipped (with a stderr note).
    """
    node = _load_operation_nodes().get(action_id)
    if not node:
        raise KeyError(f"操作本体中无此动作: {action_id!r}")
    resolved: List[ToolSpec] = []
    for t in node.get("tools", []):
        spec = TOOL_REGISTRY.get(t["name"])
        if spec is None:
            import sys
            print(f"[tools] 警告: 动作 {action_id} 声明了未注册工具 {t['name']!r}", file=sys.stderr)
            continue
        resolved.append(spec)
    return resolved


def list_tools() -> List[dict]:
    """Catalog of every registered tool — handy for an agent's tool manifest."""
    return [{"name": s.name, "slug": s.slug, "kind": s.kind, "description": s.description}
            for s in TOOL_REGISTRY.values()]


def openai_tool_schemas() -> List[dict]:
    """All tools as OpenAI `tools=[...]` function definitions.

    Function `name` is the ASCII slug (Chinese tool names aren't valid OpenAI
    function names); `description` keeps the human/ontology name so the model
    can correlate it with what the operation ontology declares.
    """
    out = []
    for s in TOOL_REGISTRY.values():
        out.append({"type": "function", "function": {
            "name": s.slug,
            "description": f"[{s.name}] {s.description}",
            "parameters": s.parameters,
        }})
    return out


def call_by_slug(slug: str, arguments: Optional[dict] = None) -> dict:
    """Invoke a tool by its ASCII slug (what the LLM returns in tool_calls)."""
    spec = _SLUG_INDEX.get(slug)
    if spec is None:
        raise KeyError(f"未注册的工具 slug: {slug!r}")
    return spec(**(arguments or {}))


if __name__ == "__main__":
    print(f"已注册 {len(TOOL_REGISTRY)} 个外部工具:\n")
    for spec in list_tools():
        print(f"  [{spec['kind']}] {spec['name']:<18} — {spec['description']}")

    print("\n— 演示：按操作本体解析并调用 queryWeather 的工具 —")
    for spec in tools_for_action("queryWeather"):
        out = spec(city="成都", start="2026-06-01", days=3)
        print(f"  调用 {spec.name} →")
        print("   ", json.dumps(out["data"], ensure_ascii=False))

    print("\n— 演示：convertToBooking 声明了 3 个工具 —")
    for spec in tools_for_action("convertToBooking"):
        print(f"   {spec.kind}:{spec.name}")
