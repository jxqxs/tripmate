"""手账视觉设计：程序抽风格，第二次 LLM 写出绘图提示词。"""
from __future__ import annotations

import random
import re

VISUAL_FAMILIES = (
    "随心生成",
    "浮光拾影",
    "水彩漫游",
    "山水入笺",
    "花与远方",
    "旧日来信",
    "梦境碎片",
)

STYLES = (
    "日系透明水彩旅行手账",
    "欧洲复古旅行拼贴手账",
    "法式浪漫印象派插画",
    "中式淡彩水墨手账",
    "北欧极简自然手绘",
    "复古胶片摄影拼贴",
    "彩色铅笔旅行速写",
    "油画棒与蜡笔肌理插画",
    "植物标本与自然观察手账",
    "复古航海地图与探险手记",
    "梦幻朦胧水粉插画",
    "独立艺术杂志拼贴",
    "蓝晒植物印相艺术",
    "钢笔线描与局部水彩",
    "木刻版画与复古印刷",
    "撕纸拼贴与手工剪纸",
    "旧书页与复古明信片拼贴",
    "温暖的童话绘本插画",
    "敦煌矿物色与东方装饰艺术",
    "抽象色块与诗意极简插画",
)

FAMILY_STYLES = {
    "随心生成": STYLES,
    "浮光拾影": ("复古胶片摄影拼贴", "欧洲复古旅行拼贴手账", "独立艺术杂志拼贴", "旧书页与复古明信片拼贴"),
    "水彩漫游": ("日系透明水彩旅行手账", "彩色铅笔旅行速写", "钢笔线描与局部水彩", "梦幻朦胧水粉插画"),
    "山水入笺": ("中式淡彩水墨手账", "敦煌矿物色与东方装饰艺术", "抽象色块与诗意极简插画", "北欧极简自然手绘"),
    "花与远方": ("植物标本与自然观察手账", "蓝晒植物印相艺术", "北欧极简自然手绘", "撕纸拼贴与手工剪纸"),
    "旧日来信": ("复古航海地图与探险手记", "旧书页与复古明信片拼贴", "欧洲复古旅行拼贴手账", "木刻版画与复古印刷"),
    "梦境碎片": ("法式浪漫印象派插画", "油画棒与蜡笔肌理插画", "温暖的童话绘本插画", "抽象色块与诗意极简插画", "梦幻朦胧水粉插画"),
}

COMPOSITIONS = (
    "左下角主景与右上角呼应式构图",
    "右下角主景与左侧大面积留白",
    "上方横幅风景与下方书写空间",
    "下方延伸风景与上方天空式留白",
    "对角线散落式拼贴",
    "不规则照片叠放式构图",
    "沿纸张边缘生长的植物环绕构图",
    "单侧纵向旅行速写构图",
    "多个独立记忆片段的自由拼贴",
    "横跨页面的河流、道路或海岸线构图",
    "局部特写与远景相结合的构图",
    "大面积极简留白与单一视觉意象",
    "模糊远景与清晰前景的层次构图",
    "手绘地图与旅行路线串联构图",
    "非对称杂志式艺术排版",
)

PAPERS = (
    "带细微纤维的棉质水彩纸",
    "微微泛黄的旧纸",
    "牛皮纸",
    "月白宣纸",
    "粗纹水彩纸",
    "浅燕麦色模造纸",
    "半透明硫酸纸覆层的棉纸",
    "蓝晒感光纸",
    "羊皮纸色信笺",
    "冷白极简素描纸",
)

PALETTES = (
    "雾霾蓝、珍珠白、浅灰绿、淡杏色",
    "奶油黄、鼠尾草绿、燕麦色、浅棕色",
    "焦糖棕、砖红色、复古橄榄绿、羊皮纸色",
    "靛青色、月白色、烟灰色、淡墨色",
    "珊瑚粉、日落橙、浅紫色、暖金色",
    "深海蓝、松石绿、贝壳白、浅沙色",
    "苔藓绿、森林绿、泥土棕、自然米色",
    "樱花粉、浅薰衣草紫、奶白色",
    "克莱因蓝、象牙白、少量朱红色",
    "银灰色、冷杉绿、冰川蓝、雪白色",
    "普鲁士蓝与象牙白",
    "石绿、淡墨、朱砂与月白",
    "胶片褪色的青绿与漏光暖黄",
    "荷叶绿、暮青与碎金",
    "雾白、浅赭与冷灰",
)

DECORATIONS = (
    "和纸胶带",
    "透明胶带",
    "布纹胶带",
    "自然撕裂的纸边",
    "半透明硫酸纸",
    "拍立得空框轮廓",
    "胶片底片边",
    "无文字圆形邮戳",
    "无文字印章轮廓",
    "车票剪影",
    "手绘虚线轨迹",
    "干花",
    "树叶标本",
    "羽毛",
    "贝壳",
    "铅笔草稿线",
    "钢笔线描",
    "颜料晕染边",
    "纸张褶皱",
    "叠层阴影",
    "手工缝线",
    "纸质空白标签",
    "装订孔痕迹",
    "旧地图碎片",
    "描图纸覆层",
    "漏光胶片边",
    "抽象朱砂印记",
    "棉线",
    "植物叶脉印",
    "未完成的铅笔轮廓",
    "水渍与折痕",
    "票根轮廓",
)

LIGHTING = (
    "暮色将至的低角度碎金光",
    "阴雨湿润的漫射光",
    "清晨薄雾柔光",
    "正午通透的纸面反光",
    "窗边侧光与淡阴影",
    "月光般的冷白反射",
    "灯火将亮的暖黄光斑",
    "阴天均匀的低对比光",
    "胶片漏光般的边缘晕光",
    "水墨洇开的湿润光感",
)

VIEWPOINTS = (
    "正面铺满画布的平面手账页",
    "微俯视的桌面手账页，仍接近正面",
    "局部特写与远景并置",
    "自下而上生长的边饰视角",
    "沿对角线扫过的散落视角",
    "远山淡、近物清的层次视角",
    "贴着纸边延伸出画的视角",
    "单侧纵向速写视角",
)

STYLE_PAPER = {
    "日系透明水彩旅行手账": "带细微纤维的棉质水彩纸",
    "欧洲复古旅行拼贴手账": "微微泛黄的旧纸",
    "法式浪漫印象派插画": "粗纹水彩纸",
    "中式淡彩水墨手账": "月白宣纸",
    "北欧极简自然手绘": "冷白极简素描纸",
    "复古胶片摄影拼贴": "浅燕麦色模造纸",
    "彩色铅笔旅行速写": "冷白极简素描纸",
    "油画棒与蜡笔肌理插画": "粗纹水彩纸",
    "植物标本与自然观察手账": "带细微纤维的棉质水彩纸",
    "复古航海地图与探险手记": "羊皮纸色信笺",
    "梦幻朦胧水粉插画": "粗纹水彩纸",
    "独立艺术杂志拼贴": "浅燕麦色模造纸",
    "蓝晒植物印相艺术": "蓝晒感光纸",
    "钢笔线描与局部水彩": "带细微纤维的棉质水彩纸",
    "木刻版画与复古印刷": "微微泛黄的旧纸",
    "撕纸拼贴与手工剪纸": "牛皮纸",
    "旧书页与复古明信片拼贴": "羊皮纸色信笺",
    "温暖的童话绘本插画": "带细微纤维的棉质水彩纸",
    "敦煌矿物色与东方装饰艺术": "月白宣纸",
    "抽象色块与诗意极简插画": "冷白极简素描纸",
}

STYLE_HINTS = {
    "日系透明水彩旅行手账": ("雨", "湖", "荷", "风", "轻", "窗"),
    "中式淡彩水墨手账": ("山", "墨", "荷", "寺", "雨", "宣"),
    "复古胶片摄影拼贴": ("傍晚", "夜", "旧", "胶片", "灯"),
    "植物标本与自然观察手账": ("叶", "花", "荷", "草", "标本"),
    "蓝晒植物印相艺术": ("叶", "光", "影", "蓝", "植物"),
    "复古航海地图与探险手记": ("海", "路", "地图", "车", "远"),
    "梦幻朦胧水粉插画": ("梦", "雾", "暮", "紫", "朦"),
    "钢笔线描与局部水彩": ("街", "窗", "速写", "巷"),
}

PALETTE_HINTS = {
    "荷叶绿、暮青与碎金": ("荷", "湖", "傍晚", "夕"),
    "普鲁士蓝与象牙白": ("雨", "夜", "蓝", "影"),
    "石绿、淡墨、朱砂与月白": ("山", "墨", "寺", "宣"),
    "胶片褪色的青绿与漏光暖黄": ("傍晚", "胶片", "旧", "灯"),
    "深海蓝、松石绿、贝壳白、浅沙色": ("海", "潮", "沙", "岛"),
    "苔藓绿、森林绿、泥土棕、自然米色": ("山", "林", "叶", "森"),
    "雾霾蓝、珍珠白、浅灰绿、淡杏色": ("雾", "雨", "晨", "静"),
}

LIGHT_HINTS = {
    "暮色将至的低角度碎金光": ("傍晚", "暮", "夕", "黑"),
    "阴雨湿润的漫射光": ("雨", "湿", "潮"),
    "清晨薄雾柔光": ("晨", "早", "雾"),
    "灯火将亮的暖黄光斑": ("夜", "灯", "窗"),
    "水墨洇开的湿润光感": ("墨", "雨", "洇"),
}

ART_NEGATIVE = (
    "低质量，模糊，廉价素材感，过度锐化，过度饱和，"
    "商业海报，旅游宣传册，电商展示图，PPT模板，"
    "普通风景摄影，千篇一律的复古滤镜，"
    "机械对称，规则排列，固定边框，四角装饰模板，"
    "元素堆砌，画面拥挤，杂乱构图，装饰过度，"
    "过多贴纸，重复图案，重复物体，"
    "塑料质感，廉价3D渲染，生硬光影，"
    "大面积高对比纹理，主体占满整个画面，"
    "真实可读文字，乱码，伪文字，英文字母，数字，"
    "标题，日期，签名，水印，Logo，二维码，"
    "手机界面，网页界面，按钮，文本框，"
    "摊开的笔记本，桌面摆拍，手持书本，透视畸变，"
    "人物，人脸"
)

VISUAL_SYSTEM = """你是一位具有优秀审美能力的旅行手账艺术家、独立插画师和视觉设计师，擅长将旅行经历、个人记忆、自然风景与细腻情感转化为富有文学气息的手账艺术作品。

你的任务是根据用户提供的旅行手账正文，创作一段可直接用于图像生成模型的高质量绘图提示词，用于生成一张具有独特艺术风格、手工质感、旅行记忆与诗意氛围的手账背景。

生成的画面应当具有真实的个人创作痕迹，仿佛旅行者在结束一天的旅程后，将沿途收集的物件、随手画下的风景、零碎的记忆与当时的心情，慢慢整理在一页私人手账中。

每一张手账都应具有独立的视觉语言与情感表达，避免重复使用相同的艺术风格、构图结构、装饰元素和配色方案。

一、理解文字与提取意象

仔细阅读手账正文，在内部完成以下分析。

1. 提取旅行地点、自然环境、建筑特征、季节、天气、时间及具有代表性的事物。
2. 感受文字中的情绪，例如自由、宁静、浪漫、孤独、惊喜、怀念、遗憾、松弛、热烈或惆怅。
3. 寻找文字中最值得被记住的瞬间，选择1至2个核心视觉意象。
4. 提取2至4个能够体现旅行细节的辅助元素。
5. 将抽象情绪转化为具体的视觉表达，通过色彩、光影、材质、空间与物件传递情感。
6. 优先表现具有个人记忆的细节，允许使用具有象征意味的艺术表达。

二、艺术风格设计

根据旅行内容和本次指定的艺术风格进行创作，可搭配一种辅助技法。允许在指定风格内部微调，保持整体画面的艺术统一性。

三、手账质感与手工痕迹

画面需要体现真实的手账创作过程，具有自然、不规则、细腻的手工质感。每次只选择少量与主题相关的元素，避免把所有装饰堆叠在同一张画面中。不同材质之间应具有纸张厚度、边缘翘起、半透明覆盖、自然投影及颜料渗透等层次。

四、构图与版式设计

按照本次指定的构图方式组织画面。应有明确的视觉重心与自然的疏密变化，允许元素延伸至画面之外。避免四周装饰、中间留白的固定模板，避免机械对称、规则网格、过度居中及过于整齐的排列。

五、色彩与光影设计

按照本次指定的色彩倾向与光影氛围设计配色。重视呼应、明暗层次与冷暖关系。避免每张作品都使用米黄色纸张与暖棕色滤镜。

六、文学性与情绪表达

画面应具有诗意、故事性与适度的情感留白。根据文字内容选择意象，避免凭空创造改变原始旅行经历的具体事件。允许未完成的线条、自然消散的水彩边缘、若隐若现的景物与富有想象空间的空白。

七、背景适配要求

这是一张用于数字旅行手账的完整页面背景，后续将由程序叠加用户的真实文字和照片。

1. 采用完整铺满画布的平面艺术设计。
2. 正面视角，无明显透视畸变。
3. 保留约45%-60%的低视觉干扰区域，用于后续文字排版。
4. 留白区域可以具有微弱纸张纹理、浅色颜料与自然光影。
5. 保证书写区域的色彩与纹理足够柔和。
6. 主要视觉元素应避开指定的文字区域。
7. 不生成任何可读文字、中文、英文、数字、标题、日期或手写段落。
8. 不生成水印、品牌标志、二维码及界面控件。
9. 不出现桌面、摊开的整本笔记本、手持书本的人物及外部拍摄环境。
10. 避免生成商业旅游海报、普通风景摄影、模板化贺卡和电商展示图。

八、多样性要求

在符合手账正文与本次指定条件的前提下，主动拉开绘画媒介、纸张材质、主体、视角、构图、色彩、装饰、光影、留白与表现手法。如果提供了历史生成记录，应主动避开最近使用的风格与构图组合。

九、输出要求

仅输出一段可直接交给图像生成模型的中文绘图提示词。
提示词应包含明确的主体、场景、构图、艺术风格、纸张材质、手工细节、色彩、光影、情绪氛围及文字留白要求。
使用具体、直观、可被视觉呈现的描述。
避免大量堆叠“唯美、高级、精致、浪漫、治愈、电影感”等抽象形容词。
输出长度控制在250至450字。
不输出分析过程、设计理由、标题、编号或额外说明。
"""


def normalize_family(name: str | None) -> str:
    """作用：把前端传来的风格大类收成目录里的名字。
    输入：name。
    输出：合法大类名。
    """
    text = (name or "").strip() or "随心生成"
    return text if text in FAMILY_STYLES else "随心生成"


def pick_recipe(note: str, family: str | None, recent: list[dict] | None = None, rng: random.Random | None = None) -> dict:
    """作用：由程序抽风格、构图、纸张、配色、装饰、光影和种子，避开近期组合。
    输入：note、family、recent、rng。
    输出：本次视觉配方。
    """
    rng = rng or random.Random()
    blob = note or ""
    family_name = normalize_family(family)
    styles = list(FAMILY_STYLES[family_name])
    recent = [item for item in (recent or []) if isinstance(item, dict)]
    used_styles = {str(item.get("style") or "") for item in recent[:6]}
    used_comps = {str(item.get("composition") or "") for item in recent[:6]}
    used_pairs = {(str(item.get("style") or ""), str(item.get("composition") or "")) for item in recent[:8]}
    style = _pick(styles, blob, STYLE_HINTS, used_styles, rng)
    composition = _pick(list(COMPOSITIONS), blob, {}, used_comps, rng)
    if (style, composition) in used_pairs:
        alt = [item for item in COMPOSITIONS if item != composition]
        if alt:
            composition = rng.choice(alt)
    paper = STYLE_PAPER.get(style) or _pick(list(PAPERS), blob, {}, set(), rng)
    palette = _pick(list(PALETTES), blob, PALETTE_HINTS, {str(item.get("palette") or "") for item in recent[:4]}, rng)
    lighting = _pick(list(LIGHTING), blob, LIGHT_HINTS, {str(item.get("lighting") or "") for item in recent[:4]}, rng)
    viewpoint = rng.choice(VIEWPOINTS)
    used_deco = {token for item in recent[:4] for token in (item.get("decorations") or [])}
    deco_pool = [item for item in DECORATIONS if item not in used_deco] or list(DECORATIONS)
    rng.shuffle(deco_pool)
    decorations = deco_pool[: rng.randint(2, 4)]
    return {
        "family": family_name,
        "style": style,
        "composition": composition,
        "paper": paper,
        "palette": palette,
        "decorations": decorations,
        "lighting": lighting,
        "viewpoint": viewpoint,
        "seed": rng.randint(1, 2_147_483_647),
        "aspect": "3:4（1080x1440）",
        "text_safe_area": "保留约45%-60%低视觉干扰的书写区，避开主景，色彩柔和",
    }


def build_user_message(note: str, recipe: dict, recent: list[dict] | None = None) -> str:
    """作用：把正文和本次抽到的视觉参数拼成用户消息。
    输入：note、recipe、recent。
    输出：给视觉 LLM 的用户正文。
    """
    used = []
    for item in (recent or [])[:6]:
        if not isinstance(item, dict):
            continue
        used.append(f"{item.get('style') or ''} / {item.get('composition') or ''}")
    recent_text = "；".join(part for part in used if part.strip(" /")) or "无"
    copy = " ".join((note or "").split()) or "先把这一页轻轻记下。"
    return (
        f"【手账正文】\n{copy}\n\n"
        f"【本次艺术风格】\n{recipe['style']}\n\n"
        f"【本次构图方式】\n{recipe['composition']}\n\n"
        f"【本次纸张材质】\n{recipe['paper']}\n\n"
        f"【本次色彩倾向】\n{recipe['palette']}\n\n"
        f"【本次辅助装饰】\n{'、'.join(recipe['decorations'])}\n\n"
        f"【本次光影氛围】\n{recipe['lighting']}\n\n"
        f"【本次绘画视角】\n{recipe['viewpoint']}\n\n"
        f"【本次文字预留区域】\n{recipe['text_safe_area']}\n\n"
        f"【画面宽高比】\n{recipe['aspect']}\n\n"
        f"【近期使用过的视觉组合】\n{recent_text}\n\n"
        "请结合以上条件进行独立艺术创作。"
        "在保证视觉统一性的前提下自由发挥，充分体现旅行手账的私人记忆感、手工质感与文学意境。"
    )


def clean_visual_prompt(blob: str) -> str:
    """作用：只留一段 250 到 450 字的绘图提示，去掉说明和标题。
    输入：blob。
    输出：可交给生图模型的中文提示。
    """
    text = (blob or "").strip().strip("`")
    if text.startswith("```"):
        text = text.strip("`")
        text = text.split("\n", 1)[-1] if "\n" in text else text
    lines = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            continue
        if stripped in {"绘图提示词", "提示词", "输出"}:
            continue
        lines.append(line.rstrip())
    text = "\n".join(lines).strip()
    blocks = [item.strip() for item in re.split(r"\n\s*\n", text) if item.strip()]
    if blocks:
        text = max(blocks, key=len)
    text = " ".join(text.split())
    n = _chars(text)
    if n > 450:
        text = _take(text, 450)
        for sep in "。；！？":
            pos = text.rfind(sep)
            if pos >= 250:
                text = text[: pos + 1]
                break
    return text


def fallback_prompt(note: str, recipe: dict) -> str:
    """作用：视觉 LLM 不可用时，用配方拼一段仍有风格差异的提示词。
    输入：note、recipe。
    输出：绘图提示。
    """
    copy = " ".join((note or "").split())[:80] or "一段未说尽的旅行片刻"
    deco = "、".join(recipe.get("decorations") or ["和纸胶带", "自然撕裂的纸边"])
    text = (
        f"一页{recipe.get('style') or '旅行手账'}，{recipe.get('paper') or '棉质水彩纸'}铺满竖版画面。"
        f"{recipe.get('composition') or '右下角主景与左侧大面积留白'}。"
        f"从这段手账取意象：{copy}。"
        f"主色为{recipe.get('palette') or '雾霾蓝与淡杏色'}，光影是{recipe.get('lighting') or '暮色碎金光'}。"
        f"点缀少量{deco}，材质有真实纸边、半透明覆盖与自然投影。"
        f"{recipe.get('viewpoint') or '正面铺满画布的平面手账页'}。"
        "中央和一侧保留约一半柔和低干扰书写区，可叠真实照片与手写字。"
        "不要可读文字、数字、水印、人物人脸、桌面摆拍、商业海报或普通风景摄影。"
        "整体有私人记忆、手工痕迹与未完成的留白。"
    )
    cleaned = clean_visual_prompt(text)
    if _chars(cleaned) < 250:
        cleaned = clean_visual_prompt(cleaned + "水彩边缘自然消散，保留未完成的铅笔轮廓，纸面有细纤维与轻微褶皱。")
    return cleaned


def usable_visual_prompt(text: str) -> bool:
    """作用：判断模型输出能否当绘图提示。
    输入：text。
    输出：可用为真。
    """
    n = _chars(text)
    return 180 <= n <= 480 and "禁止输出" not in text


def _pick(items: list[str], blob: str, hints: dict, banned: set[str], rng: random.Random) -> str:
    """作用：按语义加权抽一项，尽量避开禁用集合。
    输入：items、blob、hints、banned、rng。
    输出：选中的名字。
    """
    weights = []
    for item in items:
        score = 1.0
        for token in hints.get(item) or ():
            if token and token in blob:
                score += 2.5
        if item in banned:
            score *= 0.08
        weights.append(score)
    total = sum(weights) or 1.0
    cursor = rng.random() * total
    acc = 0.0
    chosen = items[-1]
    for item, weight in zip(items, weights):
        acc += weight
        if cursor <= acc:
            chosen = item
            break
    return chosen


def _chars(text: str) -> int:
    return sum(1 for ch in text if not ch.isspace())


def _take(text: str, max_n: int) -> str:
    out: list[str] = []
    n = 0
    for ch in text:
        if ch.isspace():
            out.append(ch)
            continue
        if n >= max_n:
            break
        out.append(ch)
        n += 1
    return "".join(out).rstrip()
