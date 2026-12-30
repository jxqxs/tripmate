"""从配置读取模型路由和额度。不读取密钥。"""
import configparser  # 读 ini。关闭插值，配置里的百分号不会被解释
from dataclasses import dataclass  # 读完就冻结，调用过程中不能改额度
from pathlib import Path  # 追踪文件可能是相对项目根的路径


@dataclass(frozen=True)
class Catalog:
    """一次进程里使用的模型和额度。字段都来自 config.ini。"""
    models: dict[str, str]  # short、plan、vision、embed、art 到模型名
    budgets: dict[str, tuple[int, int, int, int]]  # 每个任务的文本、工具、向量、生图上限
    daily_generation: int  # 每个用户每天的文本、看图、生图合计次数
    daily_embedding: int  # 每个用户每天的向量次数，单独计数
    retry_limit: int  # 未发送或 429 的额外尝试次数
    art_enabled: bool  # live 背景开关。关闭时不发图片请求
    price_set: bool  # 费率版本非空才算有价格。空则成本保持空值
    prompt_version: str  # 写进追踪，方便以后对照提示词
    provider: str  # live 追踪里的供应商名
    trace_path: Path  # 本地 JSONL 的绝对路径
    embed_batch: int  # 每批向量条数
    embed_dim: int  # 向量维数，必须是 1024
    retention_days: int  # 本地追踪保留天数


def load_catalog(config_path: Path, root: Path) -> Catalog:
    """作用：从配置读出模型名和额度，不读取密钥。
    输入：config_path 为 ini 路径；root 为项目根，用来解析相对追踪路径。
    输出：冻结的 Catalog。
    """
    ini = configparser.ConfigParser(interpolation=None, strict=True)  # 重复键和插值都不要
    ini.read(config_path, encoding="utf-8")  # 中文注释和例句需要 UTF-8
    models = {
        "short": ini["model.short"]["model"],  # 短对话
        "plan": ini["model.plan"]["model"],  # 较长的规划说明
        "vision": ini["model.vision"]["model"],  # 已授权的看图
        "embed": ini["model.embed"]["model"],  # 向量
        "art": ini["model.art"]["model"],  # 背景图。开关另外读取
    }
    budgets = {}  # 任务名到四元组
    for task in ("chat", "planning", "exploration", "journal", "mixed"):
        # 配置顺序是：文本及看图，工具，向量，生图
        budgets[task] = tuple(int(part) for part in ini["budgets"][task].split(","))
    trace = Path(ini["observability"]["trace_file"])  # 可能写成 ./var/v5/metrics/runs.jsonl
    if not trace.is_absolute():
        trace = root / trace  # 相对路径挂到项目根，避免从别的目录启动时写错地方
    return Catalog(
        models=models,  # 上面读到的五组模型
        budgets=budgets,  # 五个任务的额度
        daily_generation=ini.getint("gateway", "daily_generation_attempts_per_user"),  # 默认 60
        daily_embedding=ini.getint("gateway", "daily_embedding_attempts_per_user"),  # 默认 100
        retry_limit=ini.getint("gateway", "transient_retry_limit"),  # 默认 1
        art_enabled=ini.getboolean("model.art", "enable_in_live"),  # 默认 false
        price_set=bool(ini["gateway"]["price_card_version"].strip()),  # 空白版本表示还不能计价
        prompt_version=ini["app"]["prompt_version"],  # 例如 tm-5.0.0
        provider=ini["gateway"]["provider"],  # 千问兼容供应商名
        trace_path=trace,  # 已经解析成绝对路径
        embed_batch=ini.getint("model.embed", "batch_size"),  # 默认 8
        embed_dim=ini.getint("model.embed", "dimensions"),  # 默认 1024
        retention_days=ini.getint("observability", "retention_days"),  # 默认 14
    )
