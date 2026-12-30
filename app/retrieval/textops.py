"""资料正文的规范化和切片。短资料保持原样，不补到长度上限。"""
import hashlib  # 标题和正文一起做哈希，标题变了也要重新入库
import re  # 按空白和段落切开
import unicodedata  # 入库前做 Unicode 规范化，避免同一句话两种写法


def normalize(text: str) -> str:
    """作用：把正文收成稳定的检索文本。
    输入：text 为原始字符串。
    输出：规范化后的文本。
    """
    folded = unicodedata.normalize("NFKC", text or "")  # 全角字母和兼容字符收成同一种写法
    folded = folded.replace("\r\n", "\n").replace("\r", "\n")  # 换行统一成 \n，切片位置才稳定
    return folded.strip()  # 去掉首尾空白，空资料由调用方拒绝


def checksum(title: str, body: str) -> str:
    """作用：计算一份资料的内容指纹。
    输入：title 为标题；body 为事实正文。
    输出：SHA-256 十六进制字符串。
    """
    raw = normalize(title) + "\n" + normalize(body)  # 标题参与指纹，只改正文哈希相同也不能跳过
    return hashlib.sha256(raw.encode()).hexdigest()  # 十六进制便于存进文本列


def split_chunks(body: str, limit: int, overlap: int) -> list[tuple[str, int, int]]:
    """作用：按段落切片。不超过上限的短资料只保留一片。
    输入：body 为事实正文；limit 为单片最长字符数；overlap 为相邻片重叠目标。
    输出：正文、起点、终点组成的列表。
    """
    text = normalize(body)  # 先规范化，后面的位置都按这份文本计算
    if not text:
        return []  # 空正文没有可引用的片段
    if len(text) <= limit:
        return [(text, 0, len(text))]  # 江浙沪卡片大多很短，整篇就是一片，不补字
    pieces: list[tuple[str, int, int]] = []  # 按出现顺序收集切片
    start = 0  # 当前片在正文中的起点
    while start < len(text):
        end = min(len(text), start + limit)  # 先按上限截一段
        if end < len(text):
            window = text[start:end]  # 在这一段里找更合适的断开位置
            cut = max(window.rfind("\n"), window.rfind("。"), window.rfind("！"), window.rfind("？"))  # 优先在段落或句末断开
            if cut >= limit // 3:
                end = start + cut + 1  # 断开位置太靠前就仍按上限切，避免碎片
        piece = text[start:end].strip()  # 去掉这一片两端的空白
        if piece:
            pieces.append((piece, start, end))  # 保留原文位置，引用时能指回段落
        if end >= len(text):
            break  # 已经覆盖到结尾
        start = max(end - overlap, start + 1)  # 下一片向前重叠，避免句子被切断后两边都找不到
    return pieces  # 调用方按这个顺序编号


def search_blob(title: str, aliases: list[str], province: str, city: str, body: str) -> str:
    """作用：拼出词面检索用的文本。
    输入：title、aliases、province、city 为名称信息；body 为事实正文。
    输出：一段可检索文本。
    """
    names = " ".join(item for item in [title, province, city, *aliases] if item)  # 名称放在前面，短问句也能命中
    return normalize(names + "\n" + body)  # 正文仍保留，问景物时不只靠标题


def bigrams(text: str) -> list[str]:
    """作用：取出查询里的相邻双字，供中文短词匹配。
    输入：text 为查询或资料文本。
    输出：去重后的双字列表。
    """
    chars = re.sub(r"\s+", "", normalize(text))  # 空白不参与双字，标点保留以免跨句拼接
    found: list[str] = []  # 保持首次出现的顺序
    seen: set[str] = set()  # 同一个双字只计一次
    for index in range(len(chars) - 1):
        gram = chars[index:index + 2]  # 相邻两个字符
        if gram not in seen and not re.fullmatch(r"\W+", gram):
            seen.add(gram)  # 记下已经收过的双字
            found.append(gram)  # 留给后面的包含匹配
    return found  # 查询太短时列表可能为空，调用方再退回整句


def escape_like(text: str) -> str:
    """作用：转义 LIKE 里的通配符，避免用户输入被当成模式。
    输入：text 为用户查询中的一段。
    输出：可放进 LIKE 的字面文本。
    """
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")  # 反斜杠先转，否则后面的转义会被吃掉
