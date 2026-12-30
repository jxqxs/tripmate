"""行程规划引擎：调用高德地图候选点、天气和步行路线，结合个人偏好与距离算法生成日程建议。

它只生成建议，不直接写正式计划；用户确认加入后仍走现有的提案/版本提交链路。
"""
from __future__ import annotations

import math
import re
import uuid
from datetime import datetime, timedelta
from itertools import permutations
from zoneinfo import ZoneInfo

SLOT_TIMES = {1: ["10:00"], 2: ["09:30", "13:30"], 3: ["09:30", "13:00", "16:00"]}
INDOOR_RE = re.compile(
    r"(博物馆|美术馆|纪念馆|展览馆|科技馆|图书馆|书店|剧院|影院|海洋馆|水族馆|室内|商场|购物中心|"
    r"体育馆|温泉|艺术馆|展馆|文化馆|非遗馆|故居|蜡像馆|体验馆|陈列馆|规划馆)"
)
OUTDOOR_RE = re.compile(
    r"(公园|广场|山|湖|街|古镇|村|岛|海滩|沙滩|植物园|动物园|乐园|风景区|景区|寺|庙|塔|桥|"
    r"湿地|峡谷|江|河|森林|草原|城墙|滩|溪|谷|园|恐龙城)"
)
BAD_WEATHER_RE = re.compile(r"(雨|雪|雷|冰雹|风暴|沙尘|霾|大雾|雾霾)")
RAIN_CN = {"小雨", "中雨", "大雨", "暴雨", "阵雨", "雷阵雨", "雨夹雪", "小雪", "中雪", "大雪", "暴雪"}


def _norm_name(value: str) -> str:
    return re.sub(r"[\s·\-—()（）]+", "", str(value or "")).lower()


def _clean_interest_keyword(raw: str, city: str = "") -> str:
    """把“喜欢历史建筑”之类压成地图搜索关键词。"""
    text = re.sub(r"[。！？!?，,；;、\s]+", "", str(raw or "")).strip()
    text = re.sub(
        r"^(?:我|也|比较|更|很|特别|非常|最)?(?:喜欢|偏好|想看|想逛|爱看|感兴趣|兴趣是|想去|想找)+",
        "",
        text,
    )
    text = re.sub(r"(?:的|之类的|什么的|这些|一类|风格|类型|类型的地方|地方|景点|去处|好玩的地方)+$", "", text)
    if not text or len(text) > 14:
        return ""
    if city and (text == city or city in text or (city.endswith("市") and text in city)):
        return ""
    if re.search(r"(去|到|玩|旅游|旅行|行程|安排|路线|规划|吃|住|酒店|火车|车票)", text):
        return ""
    return text[:14]


def match_suggestion(suggestions: list[dict] | None, name: str) -> dict | None:
    """用宽松名称匹配把用户说的“博物馆”对回建议里的“常州博物馆”。"""
    target = _norm_name(name)
    if not target:
        return None
    for item in suggestions or []:
        if not isinstance(item, dict):
            continue
        candidate = _norm_name(str(item.get("name") or ""))
        if not candidate:
            continue
        if target == candidate or (len(target) >= 2 and len(candidate) >= 2 and (target in candidate or candidate in target)):
            return item
    return None


def extract_interests(spoken: str, city: str = "") -> list[str]:
    """从这一句里识别用户明确说出的偏好，例如“我喜欢博物馆和公园”。"""
    text = (spoken or "").strip()
    if not text:
        return []
    patterns = (
        r"(?:偏好|喜欢|想看|想逛|爱看|感兴趣|兴趣是|想找|最想)[：:\s]*([^。！？!?，,；;\n]{2,30})",
        r"对([^。！？!?，,；;\n]{2,20})感兴趣",
    )
    out: list[str] = []
    for pattern in patterns:
        for match in re.finditer(pattern, text):
            raw = match.group(1)
            raw = re.split(r"(?:并且|而且|但是|不过|但是也|，然后)", raw)[0]
            for part in re.split(r"[、和及/]|还有|以及|加上", raw):
                cleaned = _clean_interest_keyword(part, city)
                if cleaned and cleaned not in out:
                    out.append(cleaned)
    return out[:3]


def _parse_location(value) -> tuple[float, float] | None:
    if not isinstance(value, str):
        return None
    parts = value.split(",")
    if len(parts) != 2:
        return None
    try:
        lng, lat = float(parts[0]), float(parts[1])
    except ValueError:
        return None
    if not (-180 <= lng <= 180 and -90 <= lat <= 90):
        return None
    return lng, lat


def _haversine_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    lng1, lat1 = math.radians(a[0]), math.radians(a[1])
    lng2, lat2 = math.radians(b[0]), math.radians(b[1])
    dlat, dlng = lat2 - lat1, lng2 - lng1
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlng / 2) ** 2
    return 2 * 6371.0 * math.asin(min(1.0, math.sqrt(h)))


def _lookup(runtime, owner_id, operation: str, params: dict, key: str) -> dict | None:
    """仅 live 模式访问高德；失败一律返回 None，由调用方降级。"""
    if getattr(runtime, "profile", "fixture") != "live":
        return None
    try:
        from app.tools.gateway import lookup

        return lookup(runtime, owner_id, {"operation": operation, "params": params}, f"{key}-{operation}-{uuid.uuid4().hex[:8]}")
    except Exception:
        return None


def _is_indoor(name: str, type_text: str = "", address: str = "", flag=None) -> bool:
    if flag is True:
        return True
    blob = f"{name} {type_text} {address}"
    if INDOOR_RE.search(blob):
        return True
    if re.search(r"(风景名胜|公园广场|自然地物|体育休闲服务;体育场馆)", type_text or ""):
        return False
    if re.search(r"(交通设施服务;|餐饮服务;|购物服务;)", type_text or "") and re.search(r"(商场|购物中心)", blob):
        return True
    return False


def _is_outdoor(name: str, type_text: str = "", indoor: bool = False) -> bool:
    if indoor:
        return False
    blob = f"{name} {type_text}"
    return bool(OUTDOOR_RE.search(blob))


def _weather_from_item(day: str, item: dict) -> dict:
    day_text = str(item.get("text") or item.get("dayweather") or "").strip()
    night_text = str(item.get("night_text") or item.get("nightweather") or "").strip()
    def _temp(value):
        match = re.search(r"-?\d+", str(value or ""))
        return int(match.group(0)) if match else None
    high = _temp(item.get("day_temp") or item.get("daytemp"))
    low = _temp(item.get("night_temp") or item.get("nighttemp"))
    blob = f"{day_text} {night_text}"
    rain = bool(BAD_WEATHER_RE.search(blob)) or day_text in RAIN_CN or night_text in RAIN_CN
    hot = high is not None and high >= 33
    cold = low is not None and low <= 0
    power = _temp(item.get("day_power") or item.get("daypower"))
    windy = power is not None and power >= 6
    temp_text = ""
    if high is not None and low is not None:
        temp_text = f"{low}~{high}℃"
    elif high is not None:
        temp_text = f"最高 {high}℃"
    return {
        "date": day,
        "text": day_text or "天气未知",
        "night_text": night_text,
        "temp": temp_text,
        "rain": rain,
        "hot": hot,
        "cold": cold,
        "windy": windy,
        "good": (not rain) and (not hot) and (not cold) and (not windy),
        "source_ref": str(item.get("source_ref") or ""),
    }


def _gather_weather(runtime, owner_id, city: str, dates: list[str], key: str) -> tuple[dict[str, dict], bool]:
    weather: dict[str, dict] = {}
    if getattr(runtime, "profile", "fixture") != "live" or not city or not dates:
        return weather, False
    variants = [city]
    if city.endswith("市") and len(city) > 2:
        variants.append(city[:-1])
    elif city:
        variants.append(city + "市")
    used = False
    for day in dates[:5]:
        result = None
        for variant in variants:
            result = _lookup(runtime, owner_id, "weather", {"city": variant, "date": day, "extensions": "all"}, key)
            if result and result.get("status") == "ok":
                break
            if result and result.get("status") == "empty":
                break
        if result and result.get("status") == "ok":
            items = [item for item in (result.get("items") or []) if isinstance(item, dict)]
            if items:
                parsed = _weather_from_item(day, items[0])
                parsed["source_ref"] = str(result.get("source_ref") or items[0].get("source_ref") or "")
                weather[day] = parsed
                used = True
    return weather, used


def _search_keywords(interests: list[str], city: str) -> list[str]:
    keywords: list[str] = []
    for raw in interests:
        cleaned = _clean_interest_keyword(raw, city)
        if cleaned and cleaned not in keywords:
            keywords.append(cleaned)
    defaults = ["景点", "博物馆", "公园"] if not keywords else ["博物馆", "公园"]
    if keywords:
        # 兴趣词优先；再补一个综合“景点”搜索，保证候选量
        if "景点" not in keywords:
            keywords = keywords + ["景点"]
    else:
        keywords = ["景点", "博物馆", "公园"]
    for item in defaults:
        if len(keywords) >= 3:
            break
        if item not in keywords:
            keywords.append(item)
    return keywords[:3]


def _poi_candidate(item, city: str, keyword: str, index: int, source_ref: str = "") -> dict | None:
    """把高德 POI/周边返回的一条记录整理成规划候选；名称不合法时返回 None。"""
    if not isinstance(item, dict):
        return None
    name = str(item.get("name") or "").strip()
    if len(name) < 2 or name.startswith(("查看", "详细")):
        return None
    name_key = _norm_name(name)
    if not name_key:
        return None
    type_text = str(item.get("type") or "")
    address = str(item.get("address") or "")
    indoor_flag = item.get("indoor") if isinstance(item.get("indoor"), bool) else None
    candidate = {
        "name": name,
        "place": name,
        "address": address,
        "location": str(item.get("location") or ""),
        "lnglat": _parse_location(item.get("location")),
        "city": str(item.get("city") or city),
        "type": type_text,
        "rating": item.get("rating") if isinstance(item.get("rating"), (int, float)) else None,
        "avg_cost": item.get("avg_cost") if isinstance(item.get("avg_cost"), (int, float)) else None,
        "open_hours": str(item.get("open_hours") or ""),
        "tags": str(item.get("tags") or ""),
        "indoor": _is_indoor(name, type_text, address, indoor_flag),
        "search_keywords": {keyword} if keyword else set(),
        "rank": index,
        "source": "amap",
        "source_ref": source_ref,
    }
    if isinstance(item.get("distance_m"), (int, float)):
        candidate["distance_m"] = int(item["distance_m"])
    if item.get("id"):
        candidate["poi_id"] = str(item.get("id"))
    return candidate


def _gather_candidates(runtime, owner_id, city: str, keywords: list[str], key: str) -> tuple[list[dict], bool]:
    rows: dict[str, dict] = {}
    map_used = False
    if getattr(runtime, "profile", "fixture") == "live" and city:
        for keyword in keywords:
            result = _lookup(runtime, owner_id, "poi", {"keywords": keyword, "region": city, "city_limit": True}, key)
            if not result or result.get("status") != "ok":
                continue
            map_used = True
            for index, item in enumerate(result.get("items") or []):
                candidate = _poi_candidate(item, city, keyword, index, str(result.get("source_ref") or ""))
                if candidate is None:
                    continue
                name_key = _norm_name(candidate["name"])
                existing = rows.get(name_key)
                if existing is None:
                    rows[name_key] = candidate
                else:
                    existing["search_keywords"].update(candidate["search_keywords"])
                    existing["rank"] = min(int(existing.get("rank", 99)), index)
                    if not existing.get("location") and candidate.get("location"):
                        existing["location"] = candidate["location"]
                        existing["lnglat"] = candidate["lnglat"]
                    if existing.get("rating") is None and candidate.get("rating") is not None:
                        existing["rating"] = candidate["rating"]
                    if not existing.get("open_hours") and candidate.get("open_hours"):
                        existing["open_hours"] = candidate["open_hours"]
    if rows:
        return list(rows.values()), map_used
    # 地图不可用/离线：用内置城市景点兜底，不编造坐标和步行时长
    try:
        from app.services.trip_chat import local_recommendations
    except Exception:
        local_recommendations = None
    names = local_recommendations(city, [], limit=8) if local_recommendations else []
    if not names:
        try:
            from app.services.trip_chat import LOCAL_SPOTS

            key_city = city.replace("市", "")
            spots = LOCAL_SPOTS.get(city) or LOCAL_SPOTS.get(key_city) or []
            names = [{"name": name, "place": name} for name in spots[:8]]
        except Exception:
            names = []
    candidates = []
    for index, item in enumerate(names):
        name = str(item.get("name") or item.get("place") or "").strip()
        if not name:
            continue
        candidates.append({
            "name": name,
            "place": str(item.get("place") or name),
            "address": "",
            "location": "",
            "lnglat": None,
            "city": city,
            "type": "",
            "rating": None,
            "avg_cost": None,
            "open_hours": "",
            "tags": "",
            "indoor": _is_indoor(name, "", ""),
            "search_keywords": set(),
            "rank": index,
            "source": "local",
            "source_ref": "",
        })
    return candidates, False


def _interest_match(candidate: dict, interests: list[str]) -> tuple[float, str]:
    blob = _norm_name(f"{candidate.get('name')} {candidate.get('type')} {candidate.get('address')} {candidate.get('tags')}")
    best_score, best_label = 0.0, ""
    for raw in interests:
        interest = _clean_interest_keyword(raw)
        if not interest:
            continue
        token = _norm_name(interest)
        score = 0.0
        if interest in candidate.get("search_keywords", set()):
            score += 1.5
        if token and token in blob:
            score += 2.5
            score = max(score, 3.5)
        else:
            grams = [token[i : i + 2] for i in range(max(0, len(token) - 1))] or [token]
            hit = sum(1 for gram in grams if gram and gram in blob)
            if hit and grams:
                ratio = hit / len(grams)
                if ratio >= 0.5:
                    score += 1.2
                    score = max(score, 2.2)
        if score > best_score:
            best_score, best_label = score, interest
    return best_score, best_label


def _score_candidates(candidates: list[dict], interests: list[str], weather: dict[str, dict]) -> list[dict]:
    coords = [item["lnglat"] for item in candidates if item.get("lnglat")]
    centroid = None
    if coords:
        centroid = (sum(p[0] for p in coords) / len(coords), sum(p[1] for p in coords) / len(coords))
    any_bad = any(item.get("rain") or item.get("hot") for item in weather.values())
    for item in candidates:
        score = 0.0
        hit_score, hit_label = _interest_match(item, interests)
        item["interest_score"] = hit_score
        item["interest_hit"] = hit_label
        score += hit_score
        if item.get("rating") is not None:
            try:
                score += max(0.0, min(5.0, float(item["rating"]))) * 0.6
            except (TypeError, ValueError):
                pass
        if centroid and item.get("lnglat"):
            distance = _haversine_km(item["lnglat"], centroid)
            item["center_km"] = round(distance, 2)
            score -= min(distance, 25.0) * 0.22
        if any_bad and item.get("indoor"):
            score += 1.6
        score -= int(item.get("rank") or 0) * 0.01
        item["score"] = round(score, 4)
    candidates.sort(key=lambda row: (-row["score"], int(row.get("rank") or 0), row["name"]))
    return candidates


def _weather_cost(candidate: dict, weather: dict | None) -> float:
    if not weather:
        return 0.0
    indoor = bool(candidate.get("indoor"))
    outdoor = _is_outdoor(candidate.get("name") or "", candidate.get("type") or "", indoor)
    cost = 0.0
    if weather.get("rain") and not indoor:
        cost += 8.0
    if weather.get("hot") and not indoor:
        cost += 2.0
    if weather.get("cold") and not indoor:
        cost += 0.8
    if weather.get("windy") and not indoor:
        cost += 0.8
    if weather.get("good") and indoor and re.search(r"(博物馆|美术馆|展馆|纪念馆|科技馆|图书馆)", str(candidate.get("name") or "")):
        cost += 0.3  # 天气好时稍微更偏好适合户外的地方
    return cost


def _balanced_cluster(selected: list[dict], caps: list[int]) -> list[list[dict]]:
    k = len(caps)
    n = len(selected)
    with_coords = [item for item in selected if item.get("lnglat")]
    if len(with_coords) != n or k <= 1 or n <= 1:
        buckets = [[] for _ in range(k)]
        index = 0
        for item in selected:
            placed = False
            for offset in range(k):
                day = (index + offset) % k
                if len(buckets[day]) < caps[day]:
                    buckets[day].append(item)
                    index = day + 1
                    placed = True
                    break
            if not placed:
                buckets[0].append(item)
        return buckets
    # 最远点初始化中心
    centers = [selected[0]["lnglat"]]
    while len(centers) < k:
        far = max(selected, key=lambda item: min(_haversine_km(item["lnglat"], center) for center in centers))
        centers.append(far["lnglat"])
    buckets = [[] for _ in range(k)]
    for _ in range(8):
        buckets = [[] for _ in range(k)]
        remaining_cap = list(caps)
        for item in selected:
            best_day = None
            best_cost = None
            for day in range(k):
                if remaining_cap[day] <= 0:
                    continue
                cost = _haversine_km(item["lnglat"], centers[day])
                # 已放入同天点则按到当天均值的距离微调，倾向成团
                if buckets[day]:
                    mean = (
                        sum(p["lnglat"][0] for p in buckets[day]) / len(buckets[day]),
                        sum(p["lnglat"][1] for p in buckets[day]) / len(buckets[day]),
                    )
                    cost = 0.5 * cost + 0.5 * _haversine_km(item["lnglat"], mean)
                if best_cost is None or cost < best_cost:
                    best_cost, best_day = cost, day
            buckets[best_day].append(item)
            remaining_cap[best_day] -= 1
        new_centers = []
        for day in range(k):
            if buckets[day]:
                new_centers.append((
                    sum(p["lnglat"][0] for p in buckets[day]) / len(buckets[day]),
                    sum(p["lnglat"][1] for p in buckets[day]) / len(buckets[day]),
                ))
            else:
                new_centers.append(centers[day])
        centers = new_centers
        if all(len(buckets[d]) == caps[d] for d in range(k)):
            break
    return buckets


def _assign_days(selected: list[dict], caps: list[int], dates: list[str], weather: dict[str, dict]) -> list[list[dict]]:
    buckets = _balanced_cluster(selected, caps)
    day_weather = [weather.get(dates[i]) if i < len(dates) else None for i in range(len(caps))]
    if not any(day_weather):
        return buckets
    # 局域搜索：同天容量不变，通过交换/移动同时优化天气适配和地理紧凑度。
    # 每轮只挑一个最优改动并立即落盘，避免边遍历边改列表导致元素重复或丢失。
    def grouping_cost(groups):
        cost = 0.0
        for day, group in enumerate(groups):
            for item in group:
                cost += _weather_cost(item, day_weather[day])
            if len(group) > 1 and all(item.get("lnglat") for item in group):
                for i in range(len(group)):
                    for j in range(i + 1, len(group)):
                        cost += 1.4 * _haversine_km(group[i]["lnglat"], group[j]["lnglat"])
        return cost

    best_cost = grouping_cost(buckets)
    for _ in range(40):
        best_move = None
        best_delta = -1e-9
        for i in range(len(buckets)):
            for j in range(len(buckets)):
                if i == j:
                    continue
                # 交换：容量不变
                if i < j:
                    for ai, a in enumerate(buckets[i]):
                        for bi, b in enumerate(buckets[j]):
                            buckets[i][ai], buckets[j][bi] = b, a
                            new_cost = grouping_cost(buckets)
                            buckets[i][ai], buckets[j][bi] = a, b
                            delta = new_cost - best_cost
                            if delta < best_delta:
                                best_delta, best_move = delta, ("swap", i, ai, j, bi, None)
                # 移动：目标没满且源天不会变空
                if len(buckets[j]) < caps[j] and len(buckets[i]) > 1:
                    for ai, a in enumerate(buckets[i]):
                        buckets[i].pop(ai)
                        buckets[j].append(a)
                        new_cost = grouping_cost(buckets)
                        buckets[j].pop()
                        buckets[i].insert(ai, a)
                        delta = new_cost - best_cost
                        if delta < best_delta:
                            best_delta, best_move = delta, ("move", i, ai, j, None, None)
        if best_move is None:
            break
        kind, i, ai, j, bi, _ = best_move
        if kind == "swap":
            buckets[i][ai], buckets[j][bi] = buckets[j][bi], buckets[i][ai]
        else:
            item = buckets[i].pop(ai)
            buckets[j].append(item)
        best_cost += best_delta
    return buckets


def _order_bucket(bucket: list[dict]) -> list[dict]:
    if len(bucket) <= 1:
        return list(bucket)
    if all(item.get("lnglat") for item in bucket) and len(bucket) <= 5:
        best = None
        best_cost = None
        for perm in permutations(bucket):
            cost = sum(_haversine_km(perm[i]["lnglat"], perm[i + 1]["lnglat"]) for i in range(len(perm) - 1))
            if best_cost is None or cost < best_cost:
                best_cost, best = cost, list(perm)
        return best or list(bucket)
    return list(bucket)


def _near_duplicate(a: dict, b: dict) -> bool:
    """同一地点或同一景区被地图返回成多个名字时去重。"""
    name_a = _norm_name(a.get("name") or "")
    name_b = _norm_name(b.get("name") or "")
    if min(len(name_a), len(name_b)) >= 3 and (name_a in name_b or name_b in name_a):
        return True
    coords_a, coords_b = a.get("lnglat"), b.get("lnglat")
    if coords_a and coords_b and _haversine_km(coords_a, coords_b) <= 0.12:
        type_a = str(a.get("type") or "").split(";")[0]
        type_b = str(b.get("type") or "").split(";")[0]
        if type_a and type_a == type_b:
            return True
    return False


def _dedupe_scored(items: list[dict]) -> list[dict]:
    kept: list[dict] = []
    for item in items:
        if any(_near_duplicate(item, existing) for existing in kept):
            continue
        kept.append(item)
    return kept


def _format_weather(weather: dict | None) -> str:
    if not weather:
        return ""
    text = str(weather.get("text") or "")
    temp = str(weather.get("temp") or "")
    if text and temp:
        return f"{text} {temp}"
    return text or temp


def _format_text(city: str, day_rows: list[dict], basis: dict) -> str:
    lines: list[str] = []
    if city:
        lines.append(f"按地图距离、天气和偏好，给你排了{city}的行程建议：")
    else:
        lines.append("按地图距离、天气和偏好，给你排了行程建议：")
    for row in day_rows:
        header = f"第{row['day']}天"
        if row.get("date"):
            header += f" {row['date']}"
        if row.get("weather_label"):
            header += f"（{row['weather_label']}）"
        lines.append(header + "：")
        for spot in row.get("spots") or []:
            reason = f" —— {spot['reason']}" if spot.get("reason") else ""
            lines.append(f"{spot.get('start') or '10:00'} {spot.get('name')}{reason}")
    notes: list[str] = []
    if basis.get("interest"):
        notes.append(f"偏好优先：{basis['interest']}")
    else:
        notes.append("没有设置明确兴趣偏好，按距离紧凑度和地点评分排序")
    if basis.get("weather_used"):
        notes.append("已结合高德天气调整室内外安排")
    else:
        notes.append("天气未查到，本次未做天气调整")
    if basis.get("map_used"):
        notes.append("地点和步行耗时来自高德地图")
    else:
        notes.append("地图未连接，使用本地景点兜底")
    lines.append("排序依据：" + "；".join(notes) + "。")
    lines.append("这些建议还没有写入正式行程，点“全部加入”或回复“确认”后才会生效。")
    return "\n".join(lines)


def _build_reason(candidate: dict, weather: dict | None, prev: dict | None, walking: dict | None) -> str:
    pieces: list[str] = []
    if candidate.get("interest_hit"):
        pieces.append(f"符合你的偏好「{candidate['interest_hit']}」")
    if weather:
        text = str(weather.get("text") or "有变化")
        indoor = bool(candidate.get("indoor"))
        if weather.get("rain"):
            pieces.append(f"当天{text}，安排室内更稳" if indoor else f"当天{text}，记得带伞")
        elif weather.get("hot"):
            pieces.append(f"当天较热（{weather.get('temp') or text}），{'室内避暑' if indoor else '尽量避开午间暴晒'}")
        elif weather.get("cold"):
            pieces.append(f"当天较冷（{weather.get('temp') or text}），注意保暖")
        elif weather.get("windy"):
            pieces.append("当天风比较大，行程留些弹性")
        elif weather.get("good") and prev is None:
            pieces.append(f"当天{text}，适合{ '室内参观' if indoor else '户外走走' }")
    if prev is not None:
        if walking and walking.get("walking_min") is not None:
            minutes = int(walking["walking_min"])
            suffix = "，较远建议公交或打车" if minutes > 30 else ""
            pieces.append(f"距上一站步行约 {minutes} 分钟{suffix}")
        elif prev.get("lnglat") and candidate.get("lnglat"):
            km = _haversine_km(prev["lnglat"], candidate["lnglat"])
            pieces.append(f"距上一站直线约 {km:.1f} 公里")
    if not pieces:
        pieces.append("距离和评分综合靠前")
    return "；".join(pieces[:3])


def plan_itinerary(
    runtime,
    owner_id,
    *,
    city: str,
    dates: list[str] | None = None,
    days: int | None = None,
    existing_names: list[str] | None = None,
    interests: list[str] | None = None,
    key: str = "plan",
    trip_id=None,
) -> dict:
    """生成按天安排的行程建议，不修改正式计划。

    数据优先级：高德 POI/天气/步行 -> 离线本地景点兜底。
    排序目标：偏好匹配 + 评分/热度 + 地理紧凑度；随后按天气调整室内外，
    最后对每天内部做路径排序并查询相邻两站步行耗时。
    """
    from datetime import date as _date

    city = str(city or "").strip()
    clean_dates: list[str] = []
    for item in dates or []:
        try:
            clean_dates.append(_date.fromisoformat(str(item)[:10]).isoformat())
        except ValueError:
            continue
    day_count = len(clean_dates) or max(1, int(days or 1))
    try:
        day_count = max(1, min(day_count, 14))
    except (TypeError, ValueError):
        day_count = 1
    # 读取已保存的偏好
    saved_interest = ""
    walk_max_min = None
    try:
        if trip_id is not None:
            from app.memory.preferences import list_preferences

            bundle = list_preferences(runtime, owner_id, trip_id)
            for item in bundle.get("items") or []:
                if item.get("key") == "interest":
                    saved_interest = str(item.get("value") or "").strip()
                elif item.get("key") == "walk_max_min":
                    try:
                        walk_max_min = int(item.get("value"))
                    except (TypeError, ValueError):
                        pass
    except Exception:
        pass
    requested = [item for item in (interests or []) if str(item or "").strip()]
    if not requested and saved_interest:
        requested = [saved_interest]
    keywords = _search_keywords(requested, city)
    weather, weather_used = _gather_weather(runtime, owner_id, city, clean_dates, key)
    candidates, map_used = _gather_candidates(runtime, owner_id, city, keywords, key)
    # 去重过滤已有活动
    taken = {_norm_name(name) for name in (existing_names or []) if str(name or "").strip()}
    filtered: list[dict] = []
    seen: set[str] = set()
    for item in candidates:
        key_name = _norm_name(item.get("name") or "")
        if not key_name or key_name in taken or key_name in seen:
            continue
        seen.add(key_name)
        filtered.append(item)
    if not filtered:
        return {
            "status": "empty",
            "city": city,
            "suggestions": [],
            "days": [],
            "text": f"暂时找不到{city or '目的地'}可规划的地点。可以告诉我城市，或者换一个兴趣关键词再试试。",
            "basis": {"interest": "、".join(requested), "weather_used": False, "map_used": False},
        }
    # 排序、去重近似地点并选点
    filtered = _score_candidates(filtered, requested, weather)
    filtered = _dedupe_scored(filtered)
    target_total = min(len(filtered), max(day_count, min(8, day_count * 2)))
    # 每天容量
    base = target_total // day_count
    rem = target_total % day_count
    caps = [max(1, base + (1 if index < rem else 0)) for index in range(day_count)]
    selected = filtered[:target_total]
    # 雨天/高温日需要室内候选：若入选的室内点不够覆盖这些天的容量，用后面的室内候选替换最低分户外
    if weather_used and selected:
        bad_slots = 0
        for index in range(day_count):
            day_date = clean_dates[index] if index < len(clean_dates) else ""
            day_w = weather.get(day_date) if day_date else None
            if day_w and (day_w.get("rain") or day_w.get("hot")):
                bad_slots += caps[index]
        indoor_count = sum(1 for item in selected if item.get("indoor"))
        if indoor_count < bad_slots:
            selected_ids = {id(item) for item in selected}
            for candidate in filtered:
                if indoor_count >= bad_slots:
                    break
                if id(candidate) in selected_ids or not candidate.get("indoor"):
                    continue
                outdoors = [row for row in selected if not row.get("indoor")]
                if not outdoors:
                    break
                victim = min(outdoors, key=lambda row: (row.get("score") or 0))
                selected.remove(victim)
                selected_ids.discard(id(victim))
                selected.append(candidate)
                selected_ids.add(id(candidate))
                indoor_count += 1
    selected = sorted(selected, key=lambda row: (-row["score"], int(row.get("rank") or 0), row["name"]))
    if not selected:
        return {"status": "empty", "city": city, "suggestions": [], "days": [], "text": "暂时没有合适的推荐地点。", "basis": {}}
    # 按容量补齐（替换后数量不变，这里防御性保持 target 一致）
    target_total = min(len(selected), target_total)
    base = target_total // day_count
    rem = target_total % day_count
    caps = [max(1, base + (1 if index < rem else 0)) for index in range(day_count)]
    buckets = _assign_days(selected, caps, clean_dates, weather)
    # 如果雨天仍全户外，尝试把未入选的室内换进来
    day_rows: list[dict] = []
    suggestions: list[dict] = []
    all_used: set[str] = set()
    for day_index, bucket in enumerate(buckets):
        day_date = clean_dates[day_index] if day_index < len(clean_dates) else ""
        day_weather = weather.get(day_date) if day_date else None
        ordered = _order_bucket(bucket)
        slots = SLOT_TIMES.get(len(ordered), [f"{9 + i * 2}:00" for i in range(len(ordered))])
        previous = None
        spot_rows: list[dict] = []
        for spot_index, item in enumerate(ordered):
            start = slots[spot_index] if spot_index < len(slots) else "10:00"
            walking = None
            if previous is not None and previous.get("lnglat") and item.get("lnglat"):
                walk_key = f"{key}-walk"
                result = _lookup(
                    runtime,
                    owner_id,
                    "walking",
                    {"origin": previous.get("location"), "destination": item.get("location")},
                    walk_key,
                )
                if result and result.get("status") == "ok":
                    legs = [row for row in (result.get("items") or []) if isinstance(row, dict)]
                    if legs:
                        seconds = legs[0].get("duration_s")
                        distance = legs[0].get("distance_m")
                        walking = {
                            "walking_s": seconds,
                            "walking_min": max(1, int(math.ceil(int(seconds) / 60))) if isinstance(seconds, int) and seconds > 0 else None,
                            "walking_distance_m": distance if isinstance(distance, int) else None,
                        }
            else:
                walking = None
            if walking is None and previous is not None and previous.get("lnglat") and item.get("lnglat"):
                walking = {"walking_min": None, "walking_distance_m": None}
            reason = _build_reason(item, day_weather, previous, walking)
            suggestion = {
                "name": item["name"],
                "place": item.get("place") or item["name"],
                "day": day_index + 1,
                "start": start,
                "end": _suggestion_end(start),
                "reason": reason,
                "address": item.get("address") or "",
                "location": item.get("location") or "",
                "indoor": bool(item.get("indoor")),
                "rating": item.get("rating"),
                "open_hours": item.get("open_hours") or "",
                "source": item.get("source") or "",
            }
            if walking and walking.get("walking_min") is not None:
                suggestion["walking_min"] = walking["walking_min"]
            if walking and walking.get("walking_distance_m") is not None:
                suggestion["walking_distance_m"] = walking["walking_distance_m"]
            spot_rows.append(suggestion)
            suggestions.append(suggestion)
            all_used.add(_norm_name(item["name"]))
            previous = item
        day_rows.append({
            "day": day_index + 1,
            "date": day_date,
            "weather": day_weather or {},
            "weather_label": _format_weather(day_weather),
            "spots": spot_rows,
        })
    basis = {
        "interest": "、".join(requested),
        "saved_interest": saved_interest,
        "walk_max_min": walk_max_min,
        "weather_used": weather_used,
        "map_used": map_used,
        "weather": {day: weather[day] for day in weather},
    }
    text = _format_text(city, day_rows, basis)
    return {
        "status": "ok",
        "city": city,
        "suggestions": suggestions,
        "days": day_rows,
        "text": text,
        "basis": basis,
    }


# ---------------------------------------------------------------------------
# 当前位置出发的附近重规划
# 与 plan_itinerary（整趟城市多日规划）分开封装：
# - 整趟规划：城市级 POI 搜索 + 多日聚类 + 天气/偏好排序；
# - 附近重规划：先定位当前位置，用高德周边搜索（around）找周边候选，
#   再按到当前位置的步行耗时安排接下来的一天/一段路线。
# 大模型路由器根据用户是否给出“我当前所在的具体地点”在两者之间选择。
# ---------------------------------------------------------------------------

GENERIC_ORIGINS = {"这里", "这边", "当前位置", "现在的位置", "酒店", "宾馆", "家里", "家", "外面", "路上", "门口"}

_ORIGIN_PATTERNS = (
    r"(?:在|从)([^，。！？!?,;；\s]{2,24}?)(?:之后|后面|附近|周边)",
    r"(?:我现在|现在我|我目前|目前我|我人|我现在人|现在|目前|当前|我)(?:在|位于|到了|刚到|身处|站在)([^，。！？!?,;；\s]{2,24}?)(?=附近|门口|旁边|这边|这里|想|要|准备|打算|然后|接下来|帮我|换|去|玩|逛|重新|，|。|！|？|,|;|；|\s|$)",
    r"从([^，。！？!?,;；\s]{2,24}?)(?:出发|开始|走起)",
    r"以([^，。！？!?,;；\s]{2,24}?)为起点",
)
_DAY_CN = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def _cn_day_number(token: str) -> int | None:
    token = (token or "").strip()
    if not token:
        return None
    if token.isdigit():
        return int(token)
    if token in _DAY_CN:
        return _DAY_CN[token]
    if token.startswith("十") and len(token) == 2 and token[1] in _DAY_CN:
        return 10 + _DAY_CN[token[1]]
    if token.endswith("十") and len(token) == 2 and token[0] in _DAY_CN:
        return _DAY_CN[token[0]] * 10
    if "十" in token and len(token) == 3:
        left, right = token.split("十", 1)
        if left in _DAY_CN and right in _DAY_CN:
            return _DAY_CN[left] * 10 + _DAY_CN[right]
    return None


def extract_origin(text: str, city: str = "") -> str | None:
    """从用户原话里抽取“我当前所在的具体地点”。

    例如“我在常州博物馆，帮我换个路线” -> “常州博物馆”；
    “从红梅公园出发接下来去哪” -> “红梅公园”。
    如果只说了城市名或“这里/酒店”这类泛指，返回 None，交给整趟规划处理。
    """
    spoken = str(text or "").strip()
    if not spoken:
        return None
    city_key = str(city or "").strip()
    city_base = city_key.rstrip("市")
    for pattern in _ORIGIN_PATTERNS:
        for match in re.finditer(pattern, spoken):
            raw = str(match.group(1) or "").strip()
            raw = re.sub(r"^(?:那个|这个|一下)", "", raw).strip()
            raw = re.sub(r"(?:附近|门口|旁边|这边|这里)$", "", raw).strip(" 　，,。！？!?；;：:\"“”'‘’「」《》")
            if len(raw) < 2 or len(raw) > 20:
                continue
            if raw in GENERIC_ORIGINS:
                continue
            if city_key:
                if raw in {city_key, city_base, city_base + "市区", city_base + "市"}:
                    continue
                if raw.endswith(("市", "区", "县")) and (raw.rstrip("市区县") == city_base or raw.startswith(city_base)):
                    continue
            return raw
    return None


def extract_day_hint(text: str) -> int | str | None:
    """识别用户说的是哪一天：返回第 N 天(整数) / 'today' / 'tomorrow' / None。"""
    spoken = str(text or "")
    match = re.search(r"第\s*([一二两三四五六七八九十\d]{1,3})\s*天", spoken)
    if match:
        number = _cn_day_number(match.group(1))
        if number:
            return number
    if re.search(r"(明天|明日|明早|明晚)", spoken):
        return "tomorrow"
    if re.search(r"(后天)", spoken):
        return 2
    if re.search(r"(今天|今日|当天|现在|待会|一会儿|接下来|下午|上午|晚上)", spoken):
        return "today"
    return None


def extract_radius_m(text: str, default: int = 3000) -> int:
    """识别“3公里内/周边800米”这样的搜索半径，统一成米并限制在 300~50000。"""
    spoken = str(text or "")
    match = re.search(r"(\d+(?:\.\d+)?)\s*(公里|千米|km|KM|Km|米|m|M)", spoken)
    if not match:
        return default
    try:
        value = float(match.group(1))
    except ValueError:
        return default
    unit = match.group(2)
    meters = int(value * 1000) if unit in {"公里", "千米", "km", "KM", "Km"} else int(value)
    if meters <= 0:
        return default
    return max(300, min(50000, meters))


def _clock_now(runtime) -> datetime:
    clock = getattr(runtime, "clock", None)
    if clock is not None:
        try:
            return clock()
        except Exception:
            pass
    return datetime.now(ZoneInfo("Asia/Shanghai"))


def _resolve_origin(runtime, owner_id, city: str, origin: str, origin_location: str | None, key: str) -> dict:
    """把当前位置（名称或坐标）解析成含经纬度的锚点。"""
    coords = _parse_location(origin_location or "")
    if coords:
        location = f"{coords[0]},{coords[1]}"
        return {"name": str(origin or "当前位置").strip() or "当前位置", "location": location, "lnglat": coords, "id": "", "resolved": True}
    name = str(origin or "").strip()
    if not name:
        return {"name": "", "location": "", "lnglat": None, "id": "", "resolved": False}
    if getattr(runtime, "profile", "fixture") == "live":
        result = _lookup(runtime, owner_id, "poi", {"keywords": name, "region": city, "city_limit": True}, key)
        if result and result.get("status") == "ok":
            picked = None
            target = _norm_name(name)
            for item in result.get("items") or []:
                if not isinstance(item, dict):
                    continue
                loc = _parse_location(item.get("location"))
                if not loc:
                    continue
                if picked is None:
                    picked = item
                item_name = _norm_name(item.get("name") or "")
                if target and item_name and (target in item_name or item_name in target):
                    picked = item
                    break
            if picked is not None:
                loc = _parse_location(picked.get("location"))
                location = str(picked.get("location") or "")
                return {
                    "name": str(picked.get("name") or name),
                    "location": location,
                    "lnglat": loc,
                    "id": str(picked.get("id") or ""),
                    "resolved": bool(loc),
                }
        return {"name": name, "location": "", "lnglat": None, "id": "", "resolved": False}
    # fixture / 离线：没有真实坐标，但仍保留名称用于本地兜底说明
    return {"name": name, "location": "", "lnglat": None, "id": "", "resolved": False}


def _gather_nearby_candidates(
    runtime,
    owner_id,
    city: str,
    origin: dict,
    keywords: list[str],
    radius_m: int,
    key: str,
) -> tuple[list[dict], bool]:
    """调用高德周边搜索（around），返回以当前位置为圆心的候选地点。"""
    if getattr(runtime, "profile", "fixture") != "live":
        return [], False
    if not origin.get("location") or not origin.get("lnglat"):
        return [], False
    rows: dict[str, dict] = {}
    map_used = False
    origin_name_key = _norm_name(origin.get("name") or "")
    for keyword in keywords:
        params = {
            "place_ref": str(origin.get("id") or origin.get("name") or origin.get("location") or ""),
            "location": str(origin["location"]),
            "radius": int(radius_m),
            "keywords": keyword,
        }
        result = _lookup(runtime, owner_id, "nearby", params, key)
        if not result or result.get("status") != "ok":
            continue
        map_used = True
        for index, item in enumerate(result.get("items") or []):
            candidate = _poi_candidate(item, city, keyword, index, str(result.get("source_ref") or ""))
            if candidate is None or not candidate.get("lnglat"):
                continue
            name_key = _norm_name(candidate["name"])
            if origin_name_key and (origin_name_key in name_key or (len(name_key) >= 3 and name_key in origin_name_key)):
                continue  # 当前位置本身及其园内子景点不再作为下一站推荐
            if _haversine_km(candidate["lnglat"], origin["lnglat"]) <= 0.12:
                continue  # 当前位置本身和同一建筑里的重复点不推荐
            existing = rows.get(name_key)
            if existing is None:
                rows[name_key] = candidate
            else:
                existing["search_keywords"].update(candidate["search_keywords"])
                existing["rank"] = min(int(existing.get("rank", 99)), index)
                if existing.get("rating") is None and candidate.get("rating") is not None:
                    existing["rating"] = candidate["rating"]
                if not existing.get("open_hours") and candidate.get("open_hours"):
                    existing["open_hours"] = candidate["open_hours"]
    return list(rows.values()), map_used


def _score_nearby_candidates(
    candidates: list[dict],
    interests: list[str],
    weather: dict | None,
    origin_lnglat: tuple[float, float] | None,
) -> list[dict]:
    """附近候选排序：偏好命中 + 到当前位置的距离 + 评分，天气差时提高室内权重。"""
    bad_weather = bool(weather and (weather.get("rain") or weather.get("hot")))
    distance_weight = 1.0 if interests else 1.5  # 没有偏好时更依赖距离和评分
    for item in candidates:
        score = 0.0
        hit_score, hit_label = _interest_match(item, interests)
        item["interest_score"] = hit_score
        item["interest_hit"] = hit_label
        score += hit_score
        if item.get("rating") is not None:
            try:
                score += max(0.0, min(5.0, float(item["rating"]))) * 0.5
            except (TypeError, ValueError):
                pass
        if origin_lnglat and item.get("lnglat"):
            km = _haversine_km(item["lnglat"], origin_lnglat)
            item["origin_km"] = round(km, 2)
            item["origin_distance_m"] = int(round(km * 1000))
            score -= min(km, 12.0) * distance_weight
        if bad_weather and item.get("indoor"):
            score += 1.6
        score -= int(item.get("rank") or 0) * 0.01
        item["score"] = round(score, 4)
    candidates.sort(key=lambda row: (-row["score"], int(row.get("rank") or 0), row["name"]))
    return candidates


def _order_from_origin(spots: list[dict], origin_lnglat: tuple[float, float] | None) -> list[dict]:
    """以当前位置为起点，对少量候选做最短路径排序。"""
    if len(spots) <= 1:
        return list(spots)
    if origin_lnglat and all(item.get("lnglat") for item in spots) and len(spots) <= 4:
        best = None
        best_cost = None
        for perm in permutations(spots):
            cost = _haversine_km(origin_lnglat, perm[0]["lnglat"])
            cost += sum(_haversine_km(perm[i]["lnglat"], perm[i + 1]["lnglat"]) for i in range(len(perm) - 1))
            if best_cost is None or cost < best_cost:
                best_cost, best = cost, list(perm)
        return best or list(spots)
    return list(spots)


def _choose_target_day(dates: list[str], hint, now: datetime) -> tuple[int, str, bool]:
    """确定从当前位置出发要规划哪一天，返回 (第几天, 日期, 是否当天规划)。"""
    today = now.date().isoformat()
    if isinstance(hint, int) and hint > 0:
        if dates and hint <= len(dates):
            return hint, dates[hint - 1], dates[hint - 1] == today
        return hint, "", False
    if hint == "tomorrow":
        tomorrow = (now.date() + timedelta(days=1)).isoformat()
        if dates and tomorrow in dates:
            index = dates.index(tomorrow)
            return index + 1, tomorrow, False
        if dates:
            for index, value in enumerate(dates):
                if value >= tomorrow:
                    return index + 1, value, False
        return 1, tomorrow, False
    if hint == "today":
        if dates and today in dates:
            return dates.index(today) + 1, today, True
        return 1, today, True
    if dates:
        if today in dates:
            index = dates.index(today)
            if now.hour < 18:
                return index + 1, today, True
            if index + 1 < len(dates):
                return index + 2, dates[index + 1], False
            return index + 1, today, False  # 当天太晚，按次日早间时段排
        for index, value in enumerate(dates):
            if value >= today:
                return index + 1, value, False
        return 1, dates[0], False
    if now.hour < 18:
        return 1, today, True
    return 1, (now.date() + timedelta(days=1)).isoformat(), False


def _round_up_quarter(total_minutes: int) -> int:
    return ((total_minutes + 14) // 15) * 15


def _minutes_to_hhmm(total_minutes: int) -> str:
    total_minutes = max(0, min(23 * 60 + 59, total_minutes))
    return f"{total_minutes // 60:02d}:{total_minutes % 60:02d}"


def _suggestion_end(start: str, duration_min: int = 90) -> str:
    """推荐时段的默认结束时间：按每站约 1.5 小时参观时间推算。"""
    try:
        hour, minute = str(start or "").split(":", 1)
        start_min = int(hour) * 60 + int(minute)
    except (TypeError, ValueError):
        start_min = 10 * 60
    return _minutes_to_hhmm(start_min + duration_min)


def _nearby_day_text(day_index: int, date_value: str, weather: dict | None) -> str:
    header = f"第{day_index}天"
    if date_value:
        header += f" {date_value}"
    label = _format_weather(weather)
    if label:
        header += f"（{label}）"
    return header


def _build_nearby_reason(candidate: dict, weather: dict | None, origin_name: str, first: bool, walking: dict | None) -> str:
    pieces: list[str] = []
    if candidate.get("interest_hit"):
        pieces.append(f"符合你的偏好「{candidate['interest_hit']}」")
    if weather:
        text = str(weather.get("text") or "有变化")
        indoor = bool(candidate.get("indoor"))
        if weather.get("rain"):
            pieces.append(f"当天{text}，安排室内更稳" if indoor else f"当天{text}，记得带伞")
        elif weather.get("hot"):
            pieces.append(f"当天较热（{weather.get('temp') or text}），{'室内避暑' if indoor else '尽量避开午间暴晒'}")
        elif weather.get("cold"):
            pieces.append(f"当天较冷（{weather.get('temp') or text}），注意保暖")
        elif weather.get("windy"):
            pieces.append("当天风比较大，行程留些弹性")
        elif weather.get("good") and first:
            pieces.append(f"当天{text}，适合{'室内参观' if indoor else '户外走走'}")
    if first:
        if walking and walking.get("walking_min") is not None:
            minutes = int(walking["walking_min"])
            suffix = "，较远建议公交或打车" if minutes > 30 else ""
            pieces.append(f"从{origin_name}步行约 {minutes} 分钟{suffix}")
        elif candidate.get("origin_distance_m") is not None:
            pieces.append(f"距{origin_name}约 {int(candidate['origin_distance_m'])} 米")
        else:
            pieces.append(f"作为从{origin_name}出发的第一站")
    elif walking and walking.get("walking_min") is not None:
        minutes = int(walking["walking_min"])
        suffix = "，较远建议公交或打车" if minutes > 30 else ""
        pieces.append(f"距上一站步行约 {minutes} 分钟{suffix}")
    elif candidate.get("origin_distance_m") is not None:
        pieces.append(f"距{origin_name}约 {int(candidate['origin_distance_m'])} 米")
    if not pieces:
        pieces.append("位于当前位置周边，距离和评分靠前")
    return "；".join(pieces[:3])


def _format_nearby_text(
    city: str,
    origin_name: str,
    day_index: int,
    date_value: str,
    weather: dict | None,
    suggestions: list[dict],
    basis: dict,
) -> str:
    city_part = city or "目的地"
    lines = [f"以{origin_name}为起点，按附近距离、天气和偏好给你排了{city_part}的路线："]
    lines.append(_nearby_day_text(day_index, date_value, weather) + "：")
    for spot in suggestions:
        reason = f" —— {spot['reason']}" if spot.get("reason") else ""
        lines.append(f"{spot.get('start') or '09:30'} {spot.get('name')}{reason}")
    notes: list[str] = []
    if basis.get("fallback_city"):
        notes.append("当前位置附近候选不足，已扩大到全城候选")
    else:
        notes.append(f"优先选择当前位置约 {int(basis.get('radius_m') or 3000)} 米内的地点")
    if basis.get("interest"):
        notes.append(f"偏好优先：{basis['interest']}")
    else:
        notes.append("没有明确兴趣偏好，按到当前位置的距离和地点评分排序")
    if basis.get("weather_used"):
        notes.append("已结合高德天气调整室内外安排")
    else:
        notes.append("天气未查到，本次未做天气调整")
    if basis.get("map_used"):
        notes.append("地点和步行耗时来自高德地图")
    else:
        notes.append("地图未连接，使用本地景点兜底，未按真实距离排序")
    lines.append("排序依据：" + "；".join(notes) + "。")
    lines.append("这些建议还没有写入正式行程，点“全部加入”或回复“确认”后才会生效。")
    return "\n".join(lines)


def plan_itinerary_from_location(
    runtime,
    owner_id,
    *,
    city: str,
    origin: str,
    origin_location: str | None = None,
    dates: list[str] | None = None,
    days: int | None = None,
    day=None,
    existing_names: list[str] | None = None,
    interests: list[str] | None = None,
    radius_m: int = 3000,
    max_spots: int | None = None,
    key: str = "replan",
    trip_id=None,
    allow_city_fallback: bool = True,
) -> dict:
    """从用户当前位置出发，重新规划接下来的附近路线（与整趟规划 plan_itinerary 区分）。

    输入：
    - origin：当前所在的具体地点名（如“常州博物馆”）；origin_location 可传“lng,lat”坐标。
    - day：指定第几天（整数）或 'today'/'tomorrow'；不传则结合当前业务时间与行程日期自动判断。
    - radius_m：周边搜索半径（米），默认 3000，范围 300~50000。
    - interests：用户明确说出的偏好；未传时读取行程已保存的偏好。
    输出：与 plan_itinerary 相同结构的建议字典（status/suggestions/days/text/basis），
    不直接写正式计划；用户确认后仍走现有提案与版本提交链路。
    行为：
    1. 先用高德地点搜索把当前位置解析成坐标；
    2. 调用高德周边搜索（around）取附近候选并排除当前位置本身；
    3. 按偏好匹配、到当前位置距离、评分与当日天气排序；
    4. 从当前位置做最短路径排序，查询步行耗时并顺推各站开始时间；
    5. 若附近候选不足则扩大为全城候选，并在说明里标注。
    """
    city = str(city or "").strip()
    clean_dates: list[str] = []
    for item in dates or []:
        try:
            from datetime import date as _date

            clean_dates.append(_date.fromisoformat(str(item)[:10]).isoformat())
        except ValueError:
            continue
    try:
        day_limit = int(days or len(clean_dates) or 1)
    except (TypeError, ValueError):
        day_limit = 1
    day_limit = max(1, min(day_limit, 14))
    try:
        radius_m = max(300, min(50000, int(radius_m or 3000)))
    except (TypeError, ValueError):
        radius_m = 3000

    # 读取已保存的偏好
    saved_interest = ""
    try:
        if trip_id is not None:
            from app.memory.preferences import list_preferences

            bundle = list_preferences(runtime, owner_id, trip_id)
            for item in bundle.get("items") or []:
                if item.get("key") == "interest":
                    saved_interest = str(item.get("value") or "").strip()
    except Exception:
        pass
    requested = [item for item in (interests or []) if str(item or "").strip()]
    if not requested and saved_interest:
        requested = [saved_interest]

    now = _clock_now(runtime)
    origin_anchor = _resolve_origin(runtime, owner_id, city, origin, origin_location, f"{key}-origin")
    origin_name = str(origin_anchor.get("name") or origin or "当前位置").strip() or "当前位置"
    if getattr(runtime, "profile", "fixture") == "live" and not origin_anchor.get("resolved"):
        return {
            "status": "origin_not_found",
            "city": city,
            "origin": origin_name,
            "suggestions": [],
            "days": [],
            "text": f"没有定位到「{origin_name}」的坐标，暂时没法从当前位置规划附近路线。可以说得更具体一些，例如“我在{origin_name}景区门口”，或者直接告诉我所在的路名和城市。",
            "basis": {"origin": origin_name, "weather_used": False, "map_used": False},
        }

    day_index, date_value, same_day = _choose_target_day(clean_dates, day, now)
    if clean_dates:
        day_index = max(1, min(day_index, len(clean_dates)))
    else:
        day_index = max(1, min(day_index, day_limit, 14))
    weather_map: dict[str, dict] = {}
    weather_used = False
    if date_value:
        weather_map, weather_used = _gather_weather(runtime, owner_id, city, [date_value], key)
    day_weather = weather_map.get(date_value) if date_value else None

    keywords = _search_keywords(requested, city)
    candidates, map_used = _gather_nearby_candidates(
        runtime, owner_id, city, origin_anchor, keywords, radius_m, f"{key}-nearby"
    )
    fallback_city = False
    if not candidates:
        if getattr(runtime, "profile", "fixture") == "live" and origin_anchor.get("resolved") and allow_city_fallback:
            candidates, city_map_used = _gather_candidates(runtime, owner_id, city, keywords, key)
            map_used = map_used or city_map_used
            fallback_city = True
        elif getattr(runtime, "profile", "fixture") != "live":
            candidates, _ = _gather_candidates(runtime, owner_id, city, keywords, key)
    if not candidates:
        return {
            "status": "empty",
            "city": city,
            "origin": origin_name,
            "suggestions": [],
            "days": [],
            "text": f"在{origin_name}附近暂时找不到合适的可规划地点。可以扩大搜索半径，或者换个兴趣关键词再试试。",
            "basis": {"origin": origin_name, "radius_m": radius_m, "weather_used": weather_used, "map_used": map_used},
        }

    taken = {_norm_name(name) for name in (existing_names or []) if str(name or "").strip()}
    filtered: list[dict] = []
    seen: set[str] = set()
    for item in candidates:
        name_key = _norm_name(item.get("name") or "")
        if not name_key or name_key in taken or name_key in seen:
            continue
        seen.add(name_key)
        filtered.append(item)
    if not filtered:
        return {
            "status": "empty",
            "city": city,
            "origin": origin_name,
            "suggestions": [],
            "days": [],
            "text": f"以{origin_name}为起点的周边地点都已经在行程里了。可以扩大搜索半径，或者告诉我你想去的地方类型。",
            "basis": {"origin": origin_name, "radius_m": radius_m, "weather_used": weather_used, "map_used": map_used},
        }

    filtered = _score_nearby_candidates(filtered, requested, day_weather, origin_anchor.get("lnglat"))
    filtered = _dedupe_scored(filtered)
    if max_spots is None:
        base_minutes = (now.hour * 60 + now.minute) if same_day else 9 * 60
        max_spots = 3 if base_minutes < 13 * 60 else 2
    max_spots = max(1, min(4, int(max_spots)))
    selected = list(filtered[:max_spots])

    # 雨天/高温且户外点偏多时，用附近排名靠前的室内点替换最低分户外点
    if day_weather and (day_weather.get("rain") or day_weather.get("hot")):
        selected_ids = {id(item) for item in selected}
        for candidate in filtered:
            if all(item.get("indoor") for item in selected):
                break
            if id(candidate) in selected_ids or not candidate.get("indoor"):
                continue
            outdoors = [row for row in selected if not row.get("indoor")]
            if not outdoors:
                break
            victim = min(outdoors, key=lambda row: (row.get("score") or 0))
            selected.remove(victim)
            selected_ids.discard(id(victim))
            selected.append(candidate)
            selected_ids.add(id(candidate))

    ordered = _order_from_origin(selected, origin_anchor.get("lnglat"))

    if same_day:
        total = now.hour * 60 + now.minute + 20
        rounded = _round_up_quarter(total)
        if rounded >= 23 * 60:
            same_day = False
            ready_minutes = 9 * 60 + 30
            start_label = "09:30"
        else:
            ready_minutes = max(8 * 60, rounded)
            start_label = _minutes_to_hhmm(ready_minutes)
    else:
        ready_minutes = 9 * 60 + 30
        start_label = "09:30"

    suggestions: list[dict] = []
    previous_location = str(origin_anchor.get("location") or "")
    for index, item in enumerate(ordered):
        walking = None
        if previous_location and item.get("location") and getattr(runtime, "profile", "fixture") == "live":
            result = _lookup(
                runtime,
                owner_id,
                "walking",
                {"origin": previous_location, "destination": item.get("location")},
                f"{key}-walk",
            )
            if result and result.get("status") == "ok":
                legs = [row for row in (result.get("items") or []) if isinstance(row, dict)]
                if legs:
                    seconds = legs[0].get("duration_s")
                    distance = legs[0].get("distance_m")
                    walking = {
                        "walking_s": seconds,
                        "walking_min": max(1, int(math.ceil(int(seconds) / 60))) if isinstance(seconds, int) and seconds > 0 else None,
                        "walking_distance_m": distance if isinstance(distance, int) else None,
                    }
        travel_min = 0
        if walking and walking.get("walking_min") is not None:
            travel_min = int(walking["walking_min"])
        elif origin_anchor.get("resolved"):
            travel_min = 10  # 缺步行数据时留 10 分钟弹性，不写成真实时长
        arrive_minutes = _round_up_quarter(ready_minutes + travel_min)
        if arrive_minutes >= 23 * 60:
            break
        start_text = _minutes_to_hhmm(arrive_minutes)
        reason = _build_nearby_reason(item, day_weather, origin_name, index == 0, walking)
        suggestion = {
            "name": item["name"],
            "place": item.get("place") or item["name"],
            "day": day_index,
            "start": start_text,
            "end": _minutes_to_hhmm(arrive_minutes + 90),
            "reason": reason,
            "address": item.get("address") or "",
            "location": item.get("location") or "",
            "indoor": bool(item.get("indoor")),
            "rating": item.get("rating"),
            "open_hours": item.get("open_hours") or "",
            "source": item.get("source") or "",
            "from_origin": origin_name,
        }
        if walking and walking.get("walking_min") is not None:
            suggestion["walking_min"] = walking["walking_min"]
        if walking and walking.get("walking_distance_m") is not None:
            suggestion["walking_distance_m"] = walking["walking_distance_m"]
        if item.get("origin_distance_m") is not None:
            suggestion["origin_distance_m"] = item["origin_distance_m"]
        suggestions.append(suggestion)
        ready_minutes = arrive_minutes + 90  # 每站按约 1.5 小时参观时间递推
        previous_location = str(item.get("location") or "")

    if not suggestions:
        return {
            "status": "empty",
            "city": city,
            "origin": origin_name,
            "suggestions": [],
            "days": [],
            "text": f"从{origin_name}出发的时间已经比较晚，今天剩余时段排不下合适的地点。可以告诉我改到明天，或者扩大搜索范围。",
            "basis": {"origin": origin_name, "radius_m": radius_m, "weather_used": weather_used, "map_used": map_used},
        }

    day_rows = [{
        "day": day_index,
        "date": date_value,
        "weather": day_weather or {},
        "weather_label": _format_weather(day_weather),
        "spots": suggestions,
    }]
    basis = {
        "origin": origin_name,
        "radius_m": radius_m,
        "fallback_city": fallback_city,
        "interest": "、".join(requested),
        "saved_interest": saved_interest,
        "weather_used": weather_used,
        "map_used": map_used,
        "start_time": start_label if same_day else "09:30",
        "weather": {date_value: day_weather} if day_weather else {},
    }
    pool = list(suggestions)
    selected_names = {_norm_name(item.get("name") or "") for item in suggestions}
    for item in filtered:
        name_key = _norm_name(item.get("name") or "")
        if not name_key or name_key in selected_names:
            continue
        pool.append({
            "name": item.get("name") or "",
            "place": item.get("place") or item.get("name") or "",
            "address": item.get("address") or "",
            "location": item.get("location") or "",
            "indoor": bool(item.get("indoor")),
            "rating": item.get("rating"),
            "open_hours": item.get("open_hours") or "",
            "origin_distance_m": item.get("origin_distance_m"),
            "from_origin": origin_name,
            "day": day_index,
        })
    text = _format_nearby_text(city, origin_name, day_index, date_value, day_weather, suggestions, basis)
    return {
        "status": "ok",
        "city": city,
        "origin": origin_name,
        "suggestions": suggestions,
        "pool": pool,
        "days": day_rows,
        "text": text,
        "basis": basis,
    }

