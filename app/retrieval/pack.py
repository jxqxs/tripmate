"""读取江浙沪资料包。只导入清单列出的事实正文，不导入导航和评测题。"""
import json  # 清单每行是一份资料元数据
from pathlib import Path  # 资料包路径由调用方传入

PACK = Path(__file__).resolve().parents[2] / "document" / "TripMate_M04_江浙沪资料包_20261218"  # 默认资料包位置
SOURCE_MARK = "\n## 资料来源\n"  # 来源附录从这里开始，不进入事实正文


def fact_body(path: Path) -> str:
    """作用：从景点卡片中取出事实正文。
    输入：path 为 Markdown 文件。
    输出：不含标题和来源附录的正文。
    """
    text = path.read_text(encoding="utf-8")  # 卡片是 UTF-8
    first, _footer = text.split(SOURCE_MARK, 1)  # 丢掉来源附录，避免把链接说明写进检索正文
    _title, _sep, body = first.partition("\n\n")  # 标题后的第一段空行之后才是正文
    return body.strip()  # 去掉首尾空白


def load_pack(root: Path | None = None) -> list[dict]:
    """作用：按清单读出可导入的公共资料。
    输入：root 为资料包目录，可空。
    输出：导入接口使用的资料列表。
    """
    base = root or PACK  # 不传路径时使用项目里的江浙沪资料包
    documents = []  # 按清单顺序收集
    for line in (base / "manifest.jsonl").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue  # 空行跳过
        item = json.loads(line)  # 一份资料的元数据
        if not item.get("indexable"):
            continue  # 清单标明不入库的条目不导入
        body = fact_body(base / item["path"])  # 只读 knowledge 下的对应文件
        documents.append(
            {
                "source_key": item["source_key"],  # 稳定资料键
                "title": item["title"],  # 展示标题
                "content": body,  # 事实正文
                "scope": "public_guide",  # 本包全部是公共攻略
                "source_uri": item["source_uri"],  # 上游出处
                "province": item["province"],  # 省份
                "city": item["city"],  # 城市名
                "city_key": item["city_key"],  # 内部城市键
                "aliases": item.get("aliases") or [],  # 别名
            }
        )
    return documents  # 调用方再交给导入服务
