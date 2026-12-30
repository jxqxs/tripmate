"""把图层数据画成 1080×1440 PNG。模型不接管中文排版。"""
import hashlib  # 同一张图的倾角要稳定，不能每次导出都变
import random  # 纸纹颗粒，固定种子
from io import BytesIO  # 内存编码
from pathlib import Path  # 查找本机可分发字体

from PIL import Image, ImageDraw, ImageFont  # 只在 CPU 上排版

from app.core.settings import ROOT  # 仓库内 fonts 目录，部署时可随项目带字体

WIDTH = 1080  # 导出画布宽
HEIGHT = 1440  # 导出画布高
MARGIN = 64  # 安全边距
GAP = 24  # 图与图、图与字的间隔
MAX_PHOTOS = 4  # 一页最多四张
MAX_TEXT_LINES = 18  # 超出则警告，正文仍保存在 JSON
PAPER = (255, 248, 238)  # 米白手写纸
POSTCARD = (243, 230, 212)  # 复古明信片底色
MASK = (255, 252, 244, 220)  # 题字卡片，不铺满整栏
PLACEHOLDER = (214, 208, 196)  # 缺图提示底
TEAL = (176, 214, 204)  # 夹具背景水纹
FRAME = (252, 248, 240)  # 拍立得边
FRAME_EDGE = (206, 190, 168)  # 相纸描边
TAPE = (232, 214, 170, 168)  # 胶带
HAND_MARKERS = ("mashan", "zheng", "xiaowei", "longcang", "liujian", "kaiti", "kai", "calligraphy", "zcool", "hand")
CJK_MARKERS = ("noto", "cjk", "wqy", "uming", "sourcehan", "droid") + HAND_MARKERS
FONTS = (  # 手写体优先，黑体只作缺字回退
    str(ROOT / "assets" / "fonts" / "MaShanZheng-Regular.ttf"),
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/arphic/uming.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
)


def canvas_size() -> tuple[int, int]:
    """作用：返回契约画布尺寸。
    输入：无。
    输出：宽和高。
    """
    return WIDTH, HEIGHT


def photo_slots(count: int, region_h: int | None = None) -> list[tuple[int, int, int, int]]:
    """作用：按张数给出错位槽位，给拍立得留倾角，不为齐网格。
    输入：count 为实际要画的张数；region_h 为照片区高度，空则用默认。
    输出：(x, y, w, h) 列表。
    """
    n = min(max(count, 0), MAX_PHOTOS)  # 超出四张由调用方先裁
    inner = WIDTH - 2 * MARGIN  # 左右安全区之内
    top = 64
    h = int(region_h or 980)
    if n == 0:
        return []
    if n == 1:
        return [(MARGIN + 20, top, inner - 40, h)]
    if n == 2:
        wide = (inner - 32) // 2
        return [
            (MARGIN - 4, top + 8, wide, h - 36),
            (MARGIN + wide + 28, top + 48, wide, h - 52),
        ]
    if n == 3:
        main = int(inner * 0.58)
        aux = inner - main - 20
        aux_h = (h - 40) // 2
        return [
            (MARGIN - 8, top, main, h - 8),
            (MARGIN + main + 16, top + 36, aux, aux_h),
            (MARGIN + main + 4, top + aux_h + 52, aux + 8, aux_h - 8),
        ]
    cell_w = (inner - 28) // 2
    cell_h = (h - 28) // 2
    return [
        (MARGIN - 6, top, cell_w, cell_h),
        (MARGIN + cell_w + 24, top + 28, cell_w, cell_h),
        (MARGIN + 18, top + cell_h + 24, cell_w, cell_h),
        (MARGIN + cell_w + 12, top + cell_h + 44, cell_w, cell_h),
    ]


def text_box(count: int, text_h: int | None = None) -> tuple[int, int, int, int]:
    """作用：题字区贴在照片下方，高度跟字走，不把剩下的纸铺成一块白板。
    输入：count 为照片张数；text_h 为实际题字高度，空则按短句估算。
    输出：文字框。
    """
    slots = photo_slots(count)
    inner = WIDTH - 2 * MARGIN
    height = max(int(text_h or 160), 96)
    if not slots:
        return (MARGIN, 140, inner, height)
    bottom = max(top + box_h for _x, top, _w, box_h in slots)
    top = bottom + 40  # 与图片分开，避免重叠
    max_h = HEIGHT - 48 - top
    return (MARGIN, top, inner, min(height, max(max_h, 96)))


def _text_height(lines: list, body_font) -> int:
    """作用：按已排行计算题字区高度。
    输入：lines 为 (kind, text, font) 列表；body_font 为正文字体。
    输出：含边距的像素高度。
    """
    height = 32
    for _kind, _line, used in lines:
        height += 56 if used is body_font else 40
    return max(height, 108)


def boxes_overlap(left, right) -> bool:
    """作用：判断两个轴对齐矩形是否相交。
    输入：left、right 为 (x, y, w, h)。
    输出：相交为真。
    """
    ax, ay, aw, ah = left
    bx, by, bw, bh = right
    return ax < bx + bw and bx < ax + aw and ay < by + bh and by < ay + ah


def _is_hand(path: str) -> bool:
    """作用：判断文件名是不是手写体。
    输入：path。
    输出：是手写体为真。
    """
    name = Path(path).name.lower()
    return any(token in name for token in HAND_MARKERS)


def pick_font(runtime, size: int):
    """作用：优先加载手写中文字体。测试可注入缺失字体。
    输入：runtime 可带 font_path 或 font_missing；size 为字号。
    输出：(字体, 是否缺中文)。
    """
    if getattr(runtime, "font_missing", False):
        return ImageFont.load_default(), True  # B10 丢失字体
    override = getattr(runtime, "font_path", None)
    fonts_dir = ROOT / "assets" / "fonts"
    bundled = []
    if fonts_dir.is_dir():
        bundled = [
            str(path)
            for path in fonts_dir.iterdir()
            if path.suffix.lower() in {".ttf", ".otf", ".ttc"}
        ]
    ordered = []
    for path in [*bundled, *FONTS]:
        if path and path not in ordered:
            ordered.append(path)
    ordered.sort(key=lambda item: (0 if _is_hand(item) else 1, item))
    if override:
        ordered = [override, *[item for item in ordered if item != override]]
    for path in ordered:
        if not Path(path).is_file():
            continue
        font = ImageFont.truetype(path, size=size)
        name = Path(path).name.lower()
        missing = not any(token in name for token in CJK_MARKERS)
        return font, missing  # DejaVu 没有汉字
    return ImageFont.load_default(), True  # 系统没有 TrueType 时也警告


CLOSE_PUNCT = set("，。！？、；：」』”’）】》〉…")


def _line_width(draw: ImageDraw.ImageDraw, font, text: str) -> float:
    """作用：按实际字体测量一行宽度。缺字形时才退回估算。
    输入：draw、font、text。
    输出：像素宽。
    """
    try:
        measured = float(draw.textlength(text, font=font))
    except Exception:
        measured = 0.0
    if measured > 0:
        return measured
    cjk = sum(1 for char in text if "\u4e00" <= char <= "\u9fff")
    ascii_n = len(text) - cjk
    return cjk * 32 + ascii_n * 14


def _estimate_width(text: str) -> float:
    """作用：字体缺失时按中英文估算行宽，避免默认小字体把长文伪装成能放下。
    输入：text。
    输出：估算像素宽度。
    """
    cjk = sum(1 for char in text if "\u4e00" <= char <= "\u9fff")
    ascii_n = len(text) - cjk
    return cjk * 32 + ascii_n * 14


def wrap_text(draw: ImageDraw.ImageDraw, font, text: str, max_width: int, width_fn=None) -> list[str]:
    """作用：按实际字宽换行。中文标点跟前一字，超宽就整段落到下一行。
    输入：draw、font、text、max_width，可注入缺字时的保守宽度估算。
    输出：行列表。空串也保留一行。
    """
    measure = width_fn or (lambda trial: _line_width(draw, font, trial))
    lines = []
    for paragraph in (text or "").split("\n"):
        current = ""
        if not paragraph:
            lines.append("")
            continue
        for char in paragraph:
            trial = current + char
            width = measure(trial)
            if width <= max_width:
                current = trial
                continue
            if char in CLOSE_PUNCT and current:
                lines.append(current[:-1] if len(current) > 1 else current)
                current = (current[-1] + char) if len(current) > 1 else char
                if measure(current) > max_width:
                    lines.append(current)
                    current = ""
                continue
            if current:
                lines.append(current)
            current = char
        lines.append(current)
    return lines or [""]


def fixture_background() -> Image.Image:
    """作用：夹具用的无字底纸。不含人物、文字和用户照片。
    输入：无。
    输出：RGB 图。
    """
    image = Image.new("RGB", (WIDTH, HEIGHT), PAPER)
    draw = ImageDraw.Draw(image)
    draw.ellipse((720, -90, 1240, 420), fill=TEAL)  # 右上小面积水纹
    draw.ellipse((-120, 1080, 460, 1580), fill=TEAL)  # 左下小面积水纹
    return image


def paper_background(template: str) -> Image.Image:
    """作用：内置纸张或明信片底。
    输入：template 为 paper 或 postcard。
    输出：RGB 图。
    """
    color = POSTCARD if template == "postcard" else PAPER
    image = Image.new("RGB", (WIDTH, HEIGHT), color)
    if template == "postcard":
        draw = ImageDraw.Draw(image)
        draw.rectangle((28, 28, WIDTH - 29, HEIGHT - 29), outline=(148, 112, 86), width=4)
    return image


def composite_wash(base: Image.Image) -> Image.Image:
    """作用：叠一层杏与青绿纸纹，与界面上「应用背景」同一套颜色。
    输入：base 为纸张或已有背景。
    输出：RGB 图。
    """
    overlay = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    draw.ellipse((-260, -320, 980, 760), fill=(233, 170, 120, 78))
    draw.ellipse((180, 180, 1480, 1180), fill=(107, 142, 121, 52))
    draw.ellipse((-160, 860, 760, 1680), fill=(255, 248, 238, 50))
    grain = overlay.load()
    rng = random.Random(21)
    for _ in range(2800):
        x = rng.randrange(WIDTH)
        y = rng.randrange(HEIGHT)
        grain[x, y] = (96, 74, 52, rng.randint(10, 28))
    return Image.alpha_composite(base.convert("RGBA"), overlay).convert("RGB")


def _art_background(runtime, name: str) -> Image.Image | None:
    """作用：读取已落盘的生图背景。只认文件名，不跟用户路径走。
    输入：runtime、name。
    输出：RGB 图或空。
    """
    if not name or name in {"paper-wash", "fixture-background"}:
        return None
    if "/" in name or "\\" in name or name.startswith("."):
        return None
    private = getattr(runtime, "private_dir", None)
    env = getattr(runtime, "environment", "")
    if private is None:
        return None
    path = Path(private) / str(env) / "art" / name
    if not path.is_file():
        return None
    return Image.open(path).convert("RGB").resize((WIDTH, HEIGHT), Image.Resampling.LANCZOS)


def page_background(runtime, payload: dict) -> Image.Image:
    """作用：按 payload 选纸、夹具背景、生图或浅色纸纹。
    输入：runtime、payload。
    输出：RGB 底图。
    """
    template = payload.get("template") or "paper"
    asset = payload.get("background_asset")
    level = payload.get("level") or "L3"
    if asset == "fixture-background" and level == "L1":
        canvas = fixture_background()
    else:
        loaded = _art_background(runtime, str(asset or ""))
        canvas = loaded if loaded is not None else paper_background(template)
    if payload.get("wash") or asset == "paper-wash":
        canvas = composite_wash(canvas)
    return canvas


def layout_page(count: int, text_h: int) -> tuple[list[tuple[int, int, int, int]], tuple[int, int, int, int]]:
    """作用：题字做成窄卡片贴底，照片吃掉上面剩下的高度。
    输入：count、text_h。
    输出：照片槽和题字框。
    """
    card_h = max(int(text_h), 96)
    card_w = 720 if count <= 1 else 760
    card_x = MARGIN + 28
    card_y = HEIGHT - 48 - card_h
    text_area = (card_x, card_y, card_w, card_h)
    if count <= 0:
        return [], (card_x, 160, card_w, card_h)
    region_h = max(card_y - 84, 520)
    return photo_slots(count, region_h), text_area


def _tilt(media_id: str, index: int) -> float:
    """作用：按素材编号给出稳定倾角。
    输入：media_id、index。
    输出：度数。
    """
    digest = int(hashlib.sha1(f"{media_id}:{index}".encode()).hexdigest()[:8], 16)
    choices = (-3.4, -2.2, -1.3, 1.5, 2.3, 3.1)
    return choices[(digest + index) % len(choices)]


def _make_polaroid(photo: Image.Image, box: tuple[int, int, int, int], crop: list[float], angle: float) -> Image.Image:
    """作用：白边相纸加一点倾角，旋转后仍缩回槽内。
    输入：photo、box、crop、angle。
    输出：RGBA 相纸。
    """
    _x, _y, w, h = box
    frame = 16
    bottom = 34
    inner_w = max(int((w - 28) * 0.86), 48)
    inner_h = max(int((h - 28) * 0.82), 48)
    cut = crop_paste(photo, (0, 0, inner_w, inner_h), crop).convert("RGBA")
    card = Image.new("RGBA", (inner_w + frame * 2, inner_h + frame + bottom), (0, 0, 0, 0))
    draw = ImageDraw.Draw(card)
    draw.rounded_rectangle((0, 0, card.width - 1, card.height - 1), radius=10, fill=FRAME + (255,), outline=FRAME_EDGE + (255,))
    card.paste(cut, (frame, frame))
    rotated = card.rotate(angle, expand=True, resample=Image.Resampling.BICUBIC)
    scale = min((w - 8) / max(rotated.width, 1), (h - 8) / max(rotated.height, 1), 1.0)
    if scale < 0.999:
        rotated = rotated.resize((max(1, int(rotated.width * scale)), max(1, int(rotated.height * scale))), Image.Resampling.LANCZOS)
    return rotated


def _tape_piece(angle: float) -> Image.Image:
    """作用：一条半透明胶带。
    输入：angle。
    输出：RGBA。
    """
    tape = Image.new("RGBA", (96, 26), (0, 0, 0, 0))
    ImageDraw.Draw(tape).rectangle((0, 0, 95, 25), fill=TAPE)
    return tape.rotate(angle, expand=True, resample=Image.Resampling.BICUBIC)


def crop_paste(photo: Image.Image, box: tuple[int, int, int, int], crop: list[float]) -> Image.Image:
    """作用：按相对裁剪取出原片再缩放到槽位。
    输入：photo 为原图；box 为槽；crop 为 [l, t, r, b] 0–1。
    输出：RGB 块。
    """
    rgb = photo.convert("RGB")
    width, height = rgb.size
    left, top, right, bottom = crop if len(crop) == 4 else [0, 0, 1, 1]
    x0 = int(max(0.0, min(1.0, left)) * width)
    y0 = int(max(0.0, min(1.0, top)) * height)
    x1 = int(max(0.0, min(1.0, right)) * width)
    y1 = int(max(0.0, min(1.0, bottom)) * height)
    if x1 <= x0 or y1 <= y0:
        x0, y0, x1, y1 = 0, 0, width, height
    cut = rgb.crop((x0, y0, x1, y1))
    return cut.resize((box[2], box[3]), Image.Resampling.LANCZOS)


def render_page(runtime, payload: dict, photos: dict[str, Image.Image | None]) -> dict:
    """作用：按图层从底到顶绘制一页，并报告警告与框是否重叠。
    输入：runtime；payload 为版本 JSON；photos 为 media_id 到图像或空。
    输出：含 png、layers、warnings、overflow 的字典。
    """
    items = list(payload.get("items") or [])[:MAX_PHOTOS]
    warnings = list(payload.get("warnings") or [])
    canvas = page_background(runtime, payload)
    overlay = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    layers = [{"name": "background", "box": [0, 0, WIDTH, HEIGHT]}]
    body = payload.get("body") or payload.get("original_note") or ""
    date_text = payload.get("date") or ""
    place = payload.get("place_text") or ""
    companion = payload.get("companion_note") or ""
    heading = "  ·  ".join(part for part in (date_text, place) if part)
    font, font_missing = pick_font(runtime, 48)
    small, _small_missing = pick_font(runtime, 32)
    font_missing = font_missing or _small_missing
    if font_missing and "FONT_MISSING" not in warnings:
        warnings.append("FONT_MISSING")
    count = len(items)
    card_w = 720 if count <= 1 else 760
    pad_x = 22
    pad_right = 22
    max_width = card_w - pad_x - pad_right
    scratch = ImageDraw.Draw(Image.new("RGB", (WIDTH, HEIGHT)))
    measure = _estimate_width if font_missing else None
    heading_lines = wrap_text(scratch, small, heading, max_width, measure) if heading else []
    body_lines = wrap_text(scratch, font, body, max_width, measure)
    companion_lines = wrap_text(scratch, small, companion, max_width, measure) if companion else []
    lines = [("date", line, small) for line in heading_lines] + [("body", line, font) for line in body_lines]
    lines += [("companion", line, small) for line in companion_lines]
    overflow = len(lines) > MAX_TEXT_LINES
    if overflow and "TEXT_OVERFLOW" not in warnings:
        warnings.append("TEXT_OVERFLOW")  # 原文仍在 payload，这里只提示容量
    shown = lines[:MAX_TEXT_LINES]
    text_h = _text_height(shown, font)
    slots, text_area = layout_page(count, text_h)
    page = canvas.convert("RGBA")
    for index, (item, box) in enumerate(zip(items, slots)):
        media_id = str(item.get("media_id") or "")
        photo = photos.get(media_id)
        if photo is None:
            photo = Image.new("RGB", (max(box[2] - 40, 32), max(box[3] - 40, 32)), PLACEHOLDER)
            if "MISSING_MEDIA" not in warnings:
                warnings.append("MISSING_MEDIA")
        angle = _tilt(media_id, index)
        polaroid = _make_polaroid(photo, box, item.get("crop") or [0, 0, 1, 1], angle)
        px = max(0, min(WIDTH - polaroid.width, box[0] + (box[2] - polaroid.width) // 2))
        py = max(0, min(HEIGHT - polaroid.height, box[1] + (box[3] - polaroid.height) // 2))
        page.alpha_composite(polaroid, (px, py))
        tape = _tape_piece(angle * 1.6 + 12)
        tx = max(0, min(WIDTH - tape.width, px + polaroid.width // 3))
        ty = max(0, min(HEIGHT - tape.height, py - 6))
        page.alpha_composite(tape, (tx, ty))
        layers.append({"name": f"photo-{index}", "box": list(box), "media_id": media_id})
    mask = Image.new("RGBA", (text_area[2], text_area[3]), (0, 0, 0, 0))
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, text_area[2] - 1, text_area[3] - 1), radius=18, fill=MASK)
    overlay.paste(mask, (text_area[0], text_area[1]))
    layers.append({"name": "text-mask", "box": list(text_area)})
    page = Image.alpha_composite(page, overlay)
    ink = ImageDraw.Draw(page)
    cursor = text_area[1] + 18
    text_right = text_area[0] + text_area[2] - pad_right
    text_bottom = text_area[1] + text_area[3] - 12
    for _kind, line, used in shown:
        origin = (text_area[0] + pad_x, cursor)
        ink.text(origin, line, font=used, fill=(52, 42, 34))
        box = ink.textbbox(origin, line, font=used)
        if box[2] > text_right or box[0] < text_area[0] + 8:
            if "TEXT_BOUNDS" not in warnings:
                warnings.append("TEXT_BOUNDS")
        cursor += 56 if used is font else 40
        if cursor > text_bottom and "TEXT_OVERFLOW" not in warnings:
            overflow = True
            warnings.append("TEXT_OVERFLOW")
    layers.append({"name": "text", "box": list(text_area)})
    overlap = False
    photo_layers = [layer for layer in layers if layer["name"].startswith("photo-")]
    for photo_layer in photo_layers:
        if boxes_overlap(tuple(photo_layer["box"]), text_area):
            overlap = True
    encoded = BytesIO()
    page.convert("RGB").save(encoded, format="PNG", optimize=True)  # 新像素，不附带原图 EXIF
    png = encoded.getvalue()
    return {
        "png": png,
        "layers": layers,
        "warnings": warnings,
        "overflow": overflow,
        "overlap": overlap,
        "width": WIDTH,
        "height": HEIGHT,
        "format": "png",
        "png_header": png[:8] == b"\x89PNG\r\n\x1a\n",
        "font_missing": font_missing,
    }
