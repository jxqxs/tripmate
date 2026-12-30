"""把清单与事实正文组合成 JSONL，供项目自己的管理员入库适配器读取。无网络请求。"""
import argparse
import os
import tempfile
import json
from pathlib import Path

from validate_pack import ROOT, validate, file_path, get_content


def prepare(output):
    """先校验整包，再生成独立中间文件。服务端维护身份、授权、版本与事务。"""
    records, info = validate()
    output = output.resolve()
    if output == ROOT or output.is_relative_to(ROOT/"knowledge"):
        raise ValueError("output overlaps knowledge directory")
    reserved = {p.resolve() for p in ROOT.rglob("*") if p.is_file()}
    if output in reserved and not output.is_relative_to(ROOT/"prepared"):
        raise ValueError("output overlaps a source file")
    output.parent.mkdir(parents=True,exist_ok=True)
    # 排除来源附录，防止模型将引用说明和操作边界混进事实向量。
    temporary = None
    try:
        with tempfile.NamedTemporaryFile("w",encoding="utf-8",dir=output.parent,
                                         delete=False) as stream:
            temporary = Path(stream.name)
            for d in records:
                _, content, _ = get_content(file_path(d["path"]))
                entry = dict(schema_version=1, source_key=d["source_key"],title=d["title"],
                    scope=d["scope"],source_uri=d["source_uri"],
                    content=content,metadata=d,
                    embedding_text=f'{d["province"]} {d["city"]} {d["title"]}\n{content}')
                stream.write(json.dumps(entry,ensure_ascii=False)+"\n")
        os.replace(temporary,output)
    except BaseException:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
        raise
    return len(records)


if __name__ == "__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output",type=Path,default=ROOT/"prepared"/"import_documents.jsonl")
    opts=p.parse_args()
    count=prepare(opts.output)
    print("PREPARED",count,"documents")
    print("Intermediate format only. No import API or embedding request was sent.")
