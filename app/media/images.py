"""图片校验、哈希和去定位预览。只用 CPU，不下载视觉权重。"""
import hashlib  # 精确重复
import io  # 内存字节
from datetime import datetime, timezone  # EXIF 时间

import imagehash  # 64 位感知哈希
from PIL import Image, ImageOps, UnidentifiedImageError  # 解码、旋正、多帧
from PIL.ExifTags import IFD  # GPS 信息所在 IFD
from PIL.TiffImagePlugin import IFDRational  # 测试写入定位时使用

from app.services.trips import TripError  # 类型和尺寸错误

ALLOWED = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp"}  # 以解码格式为准
MAX_BYTES = 10 * 1024 * 1024  # 单张 10 MiB
MAX_PIXELS = 32_000_000  # 解码像素上限
PREVIEW_EDGE = 1024  # 长边最多 1024
HAMMING_MAX = 6  # 小于等于 6 才建议折叠


def hamming(left: str, right: str) -> int:
    """作用：计算两个感知哈希的汉明距离。
    输入：left、right 为十六进制哈希。
    输出：整数距离。
    """
    return int(imagehash.hex_to_hash(left) - imagehash.hex_to_hash(right))  # ImageHash 减法即距离


def near_duplicate(distance: int) -> bool:
    """作用：判断是否落在折叠阈值内。
    输入：distance 为汉明距离。
    输出：距离不超过 6 为真。7 不折叠。
    """
    return distance <= HAMMING_MAX  # 覆盖 6 与 7 的边界


def inspect(data: bytes, declared_mime: str | None = None) -> dict:
    """作用：校验一张图片并计算哈希、定位和时间。
    输入：data 为原件字节；declared_mime 为客户端自称类型。
    输出：通过时的特征字典。伪造类型、超限、多帧时抛错。
    """
    if len(data) > MAX_BYTES:
        raise TripError(422, "FILE_TOO_LARGE")  # 先看字节，避免解码过大文件
    try:
        image = Image.open(io.BytesIO(data))  # 按文件头识别
        image.load()  # 真正解码像素
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise TripError(422, "INVALID_IMAGE") from exc
    fmt = image.format or ""  # JPEG、PNG、WEBP
    mime = ALLOWED.get(fmt)
    if mime is None:
        raise TripError(422, "INVALID_TYPE")  # 不支持的格式
    if declared_mime and declared_mime.split(";")[0].strip().lower() not in {mime, "application/octet-stream"}:
        if declared_mime.split(";")[0].strip().lower() in ALLOWED.values() and declared_mime.split(";")[0].strip().lower() != mime:
            raise TripError(422, "MIME_MISMATCH")  # 伪造 MIME
    frames = getattr(image, "n_frames", 1)  # 动画 WebP 或多帧 PNG
    if frames > 1:
        raise TripError(422, "MULTI_FRAME")  # 不支持的多帧
    width, height = image.size  # 解码后的尺寸
    if width * height > MAX_PIXELS:
        raise TripError(422, "TOO_MANY_PIXELS")  # 超像素
    gps = _read_gps(image)  # 原件定位，预览不得带上
    captured, tz_known = _read_time(image)  # 拍摄时间
    oriented = ImageOps.exif_transpose(image) or image  # 旋正后再算感知哈希
    rgb = oriented.convert("RGB")  # 感知哈希要 RGB
    digest = hashlib.sha256(data).hexdigest()  # 精确重复看原件字节
    phash = str(imagehash.phash(rgb))  # 64 位
    return {
        "sha256": digest,
        "phash": phash,
        "mime": mime,
        "byte_len": len(data),
        "width": width,
        "height": height,
        "captured_at": captured,
        "timezone_known": tz_known,
        "has_gps": gps is not None,
        "gps": gps,
        "image": rgb,  # 供预览缩放，调用方用完丢弃
    }


def make_preview(rgb: Image.Image) -> bytes:
    """作用：生成长边不超过 1024 且不含 EXIF 的 JPEG。
    输入：rgb 为已旋正的 RGB 图。
    输出：预览字节。
    """
    image = rgb.copy()  # 不改原图
    image.thumbnail((PREVIEW_EDGE, PREVIEW_EDGE))  # 等比缩到长边 1024
    buf = io.BytesIO()
    image.save(buf, format="JPEG", quality=85, optimize=True, exif=b"")  # 显式空 EXIF
    return buf.getvalue()  # 内存字节，不给可公开 URL


def preview_has_gps(data: bytes) -> bool:
    """作用：检查预览是否还带定位。
    输入：data 为预览字节。
    输出：带 GPS 为真。
    """
    try:
        image = Image.open(io.BytesIO(data))
    except (UnidentifiedImageError, OSError):
        return False
    return _read_gps(image) is not None


def jpeg_with_gps(rgb: Image.Image, lat: float = 31.23, lon: float = 121.47) -> bytes:
    """作用：给测试图写入 GPS EXIF。
    输入：rgb 为 RGB 图；lat、lon 为纬度经度。
    输出：带定位的 JPEG 字节。
    """
    exif = Image.Exif()  # Pillow 的 EXIF 容器
    south = lat < 0
    west = lon < 0
    exif[34853] = {
        1: "S" if south else "N",
        2: _dms(abs(lat)),
        3: "W" if west else "E",
        4: _dms(abs(lon)),
    }  # GPS IFD
    buf = io.BytesIO()
    rgb.convert("RGB").save(buf, format="JPEG", quality=95, exif=exif.tobytes())
    return buf.getvalue()


def _dms(value: float) -> tuple:
    """作用：把十进制度数收成度分秒有理数。
    输入：value 为绝对值度数。
    输出：三个 IFDRational。
    """
    deg = int(value)
    minutes_full = (value - deg) * 60
    minutes = int(minutes_full)
    seconds = (minutes_full - minutes) * 60
    return (IFDRational(deg, 1), IFDRational(minutes, 1), IFDRational(int(seconds * 1000), 1000))


def _read_gps(image: Image.Image) -> dict | None:
    """作用：从 EXIF 读取经纬度。
    输入：image 为已打开的图。
    输出：含 lat、lon 的字典，没有则为空。
    """
    try:
        exif = image.getexif()
        info = exif.get_ifd(IFD.GPSInfo) if exif else {}
    except Exception:
        return None
    if not info or 2 not in info or 4 not in info:
        return None
    lat = _from_dms(info.get(2), info.get(1) == "S")
    lon = _from_dms(info.get(4), info.get(3) == "W")
    if lat is None or lon is None:
        return None
    return {"lat": lat, "lon": lon}


def _from_dms(values, negative: bool) -> float | None:
    """作用：度分秒转十进制度。
    输入：values 为三个数；negative 为南纬或西经。
    输出：浮点度数。
    """
    if not values or len(values) < 3:
        return None
    deg, minutes, seconds = (float(values[0]), float(values[1]), float(values[2]))
    result = deg + minutes / 60 + seconds / 3600
    return -result if negative else result


def _read_time(image: Image.Image) -> tuple[datetime | None, bool]:
    """作用：读取拍摄时间。没有时区则标待核实。
    输入：image 为已打开的图。
    输出：时刻和是否已知时区。
    """
    try:
        exif = image.getexif()
        raw = exif.get(306) or (exif.get_ifd(IFD.Exif) or {}).get(36867) if exif else None  # DateTime 或 DateTimeOriginal
    except Exception:
        raw = None
    if not raw:
        return None, False
    try:
        moment = datetime.strptime(str(raw).strip(), "%Y:%m:%d %H:%M:%S").replace(tzinfo=timezone.utc)  # 缺时区先按 UTC 记下，并标未知
    except ValueError:
        return None, False
    return moment, False  # 缺时区标注待核实
