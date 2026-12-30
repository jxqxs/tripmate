"""读取检索参数。数值来自配置，不在代码里另写一套上限。"""
import configparser  # 只读 rag 和向量模型两节
from dataclasses import dataclass  # 读完后冻结，检索过程中不能改门槛
from pathlib import Path  # 配置路径由启动摘要给出


@dataclass(frozen=True)
class RagSettings:
    """一次检索使用的切片、召回和融合参数。"""
    chunk_chars: int  # 单片最长字符数
    overlap_chars: int  # 相邻片重叠字符数
    vector_top_k: int  # 向量通道保留条数
    lexical_top_k: int  # 词面通道保留条数
    rrf_k: int  # RRF 分母里的常数
    context_top_k: int  # 最终交给回答的片段上限
    max_context_chars: int  # 最终证据的总字数上限
    min_cosine: float  # 向量相似度下限，只用于筛选
    min_trigram: float  # 词面相似度下限，只用于筛选
    embed_model: str  # 向量模型名，写入 embed_version
    embed_dim: int  # 向量维数
    embed_batch: int  # 每批条数


def load_rag(config_path: str) -> RagSettings:
    """作用：从配置读出检索参数。
    输入：config_path 为 ini 路径。
    输出：冻结的 RagSettings。
    """
    ini = configparser.ConfigParser(interpolation=None, strict=True)  # 关闭插值，避免百分号被改写
    ini.read(Path(config_path), encoding="utf-8")  # 配置文件是 UTF-8
    return RagSettings(
        chunk_chars=ini.getint("rag", "chunk_chars"),  # 默认 480
        overlap_chars=ini.getint("rag", "overlap_chars"),  # 默认 64
        vector_top_k=ini.getint("rag", "vector_top_k"),  # 默认 12
        lexical_top_k=ini.getint("rag", "lexical_top_k"),  # 默认 12
        rrf_k=ini.getint("rag", "rrf_k"),  # 默认 60
        context_top_k=ini.getint("rag", "context_top_k"),  # 默认 5
        max_context_chars=ini.getint("rag", "max_context_chars"),  # 默认 2400
        min_cosine=ini.getfloat("rag", "min_cosine"),  # 默认 0.45
        min_trigram=ini.getfloat("rag", "min_trigram"),  # 默认 0.25
        embed_model=ini["model.embed"]["model"],  # 文档和查询必须用同一个模型
        embed_dim=ini.getint("model.embed", "dimensions"),  # 必须是 1024
        embed_batch=ini.getint("model.embed", "batch_size"),  # 默认每批 8 段
    )


def embed_version(settings: RagSettings) -> str:
    """作用：生成当前向量空间的版本名。
    输入：settings 为检索参数。
    输出：模型、维数和规范化版本拼成的字符串。
    """
    return f"{settings.embed_model}:{settings.embed_dim}:nfkc1"  # 换模型即使维数相同也不能和旧向量混排
