"""现场奇遇规则目录。只读，不访问网络，不写行程。"""

# 街景五条互不相同，完成五条才解锁街角观察员。
STREET = (
    ("street_sign", "street_sign", "看一块路牌上最旧的那一个字。"),
    ("street_window", "street_window", "数一扇橱窗里最显眼的一种颜色。"),
    ("street_shadow", "street_shadow", "记下此刻地面影子指的方向。"),
    ("street_sound", "street_sound", "听一种不是说话的声音，停十秒。"),
    ("street_detail", "street_detail", "找一个能让你记住这条街的小细节。"),
)


def _base(**fields) -> dict:
    """作用：补齐规则默认字段。
    输入：fields 为覆盖项。
    输出：完整规则字典。
    """
    item = {
        "version": 1,  # 规则版本
        "poi_ids": [],  # 空表示不绑具体地点
        "requirements": [],  # 必须已具备的现场证据
        "exclusions": [],  # 用户禁忌
        "minutes": 10,  # 默认不超过 20
        "extra_cost_fen": 0,  # 现场免费
        "travel_min": 0,  # 只允许原地
        "output_type": "observation",  # 默认文字观察
        "alternative": "也可以只看一会儿，什么都不说。",  # 低负担替代
        "validity": "current_stay",  # 离开现场即过期
        "evidence_required": "self_confirm",  # 允许自行确认
        "allowed_actions": ["reply_only", "skip"],  # 不强制拍照
        "photo": None,  # 无构图
        "energy_cost": "low",  # 低强度
        "priority": 1,  # 同分时更具体的规则优先
    }
    item.update(fields)  # 覆盖
    return item  # 给评分使用


def load_catalog() -> list[dict]:
    """作用：返回全部内置规则。
    输入：无。
    输出：规则列表。
    """
    items = []  # 目录
    for template_id, theme, prompt in STREET:
        items.append(
            _base(
                template_id=template_id,
                theme=theme,
                scene="street",
                source_ids=[f"rule_{template_id}"],
                prompt=prompt,
                output_type="observation",
                allowed_actions=["reply_only", "skip", "complete"],
            )
        )  # 街景观察
    items.extend(
        [
            _base(
                template_id="west_lake_reflection",
                theme="composition",
                scene="lake",
                poi_ids=["west_lake"],
                source_ids=["rule_west_lake_1"],
                requirements=["place_confirmed", "reflection_visible", "photo_ok"],
                minutes=8,
                priority=2,
                output_type="photo",
                prompt="试试把树和倒影一起留在画面里？想拍的话，我帮你留个位置。",
                alternative="不想拍的话，说说眼前最明显的一种颜色。",
                allowed_actions=["reply_only", "save_material", "skip"],
                photo={
                    "subject": "树影和水面",
                    "composition": "把岸线放在画面中部，试拍一张上下对称的照片。",
                    "adjustment": "手机放低一点，让树影占上半。",
                    "permissions": "ask",
                    "text_alternative": "描述眼前一种颜色。",
                },
            ),
            _base(
                template_id="west_lake_color",
                theme="observation",
                scene="lake",
                poi_ids=["west_lake"],
                source_ids=["rule_west_lake_2"],
                requirements=["place_confirmed"],
                minutes=3,
                prompt="眼前最明显的是哪一种颜色？",
                allowed_actions=["reply_only", "skip"],
            ),
            _base(
                template_id="taishan_sunrise",
                theme="sunrise",
                scene="mountain",
                poi_ids=["taishan"],
                source_ids=["rule_taishan_1"],
                requirements=["place_confirmed", "sunrise_window"],
                minutes=5,
                priority=2,
                prompt="如果现在能看到天边变亮，可以记下第一抹颜色。",
                allowed_actions=["reply_only", "save_material", "skip"],
            ),
            _base(
                template_id="taishan_color",
                theme="observation",
                scene="mountain",
                poi_ids=["taishan"],
                source_ids=["rule_taishan_2"],
                requirements=["place_confirmed"],
                minutes=3,
                prompt="记下现在山色里最明显的一种颜色。",
                allowed_actions=["reply_only", "skip"],
            ),
            _base(
                template_id="cafe_taste",
                theme="taste",
                scene="cafe",
                source_ids=["rule_cafe_1"],
                requirements=["ordered_drink"],
                minutes=1,
                priority=2,
                output_type="note",
                prompt="这一杯最让你记住的是什么味道？",
                alternative="观察杯子颜色也可以。",
                allowed_actions=["reply_only", "save_material", "skip"],
                photo={
                    "subject": "杯口",
                    "composition": "俯拍杯口，或侧拍杯身与窗光。",
                    "adjustment": "不要假设机位和光线。",
                    "permissions": "ask",
                    "text_alternative": "只描述味道。",
                },
            ),
            _base(
                template_id="cafe_detail",
                theme="cafe_detail",
                scene="cafe",
                source_ids=["rule_cafe_2"],
                minutes=1,
                prompt="店里有没有一个细节，是你愿意多看一眼的？",
                allowed_actions=["reply_only", "skip"],
            ),
            _base(
                template_id="museum_pause",
                theme="museum",
                scene="museum",
                source_ids=["rule_museum_1"],
                minutes=3,
                prompt="哪件展品让你多停了一会儿？",
                allowed_actions=["reply_only", "skip"],
            ),
            _base(
                template_id="generic_observe",
                theme="generic",
                scene="generic",
                source_ids=["rule_generic_1"],
                minutes=1,
                prompt="眼前有没有一个细节，能让你记住这里？",
                allowed_actions=["reply_only", "skip"],
            ),
        ]
    )  # 地点和场景规则
    return items  # 评分只读这份目录


def by_id(template_id: str) -> dict | None:
    """作用：按编号取一条规则。
    输入：template_id 为规则编号。
    输出：规则字典，没有时为空。
    """
    for item in load_catalog():
        if item["template_id"] == template_id:
            return item  # 命中
    return None  # 未知规则
