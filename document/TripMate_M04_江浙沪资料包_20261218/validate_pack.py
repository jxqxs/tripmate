"""校验包内文件、哈希、来源和评测标注。只读，无网络、数据库或模型调用。"""
from pathlib import Path
from urllib.parse import urlsplit
import csv
import hashlib
import json
import sys

ROOT = Path(__file__).resolve().parent
SOURCE_MARK = "\n## 资料来源\n"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def load_jsonl(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8-sig").splitlines() if line.strip()]


def get_content(path):
    """移除文档标题与来源附录，只返回经整理的事实正文。"""
    text = path.read_text(encoding="utf-8")
    require(text.startswith("# ") and SOURCE_MARK in text, "markdown format")
    first, footer = text.split(SOURCE_MARK, 1)
    title, separator, body = first.partition("\n\n")
    require(separator and body.strip(), "empty body")
    return text, body.strip(), footer


def file_path(relative):
    path = (ROOT / relative).resolve()
    require(path.is_relative_to(ROOT / "knowledge") and path.suffix == ".md", "document path")
    return path


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def validate():
    records = load_jsonl(ROOT / "manifest.jsonl")
    info = json.loads((ROOT / "pack_info.json").read_text())
    sources = json.loads((ROOT / "sources.json").read_text())
    sources_by_id = {row["source_id"]: row for row in sources}
    require(len(sources_by_id) == len(sources), "duplicate source")
    require(len(records) == info["poi_documents"] == 45, "guide count")
    by_key = {d["source_key"]: d for d in records}
    require(len(by_key) == len(records), "duplicate document")
    require(len({d["path"] for d in records}) == len(records), "duplicate path")
    counts = {}
    all_bodies = {}
    for d in records:
        path = file_path(d["path"])
        text, body, footer = get_content(path)
        require(d["scope"] == "public_guide" and d["indexable"] is True, "scope")
        require(d["poi_id"] is None, "unverified POI ID")
        require(digest(body) == d["body_sha256"], d["source_key"] + " body")
        require(digest(text) == d["file_sha256"], d["source_key"] + " file")
        require(text.splitlines()[0] == f'# {d["title"]}（{d["province"]}·{d["city"]}）', "title")
        require(d["source_ids"] and d["source_uri"], "no evidence")
        for sid in d["source_ids"]:
            require(sid in sources_by_id, "missing source")
            uri = sources_by_id[sid]["source_uri"]
            u = urlsplit(uri)
            require(u.scheme == "https" and u.hostname and
                    (u.hostname.endswith(".mct.gov.cn") or u.hostname.endswith(".shanghai.gov.cn")),
                    "source domain")
            require(uri in footer, "source footer")
            require(d["source_key"] in sources_by_id[sid]["used_by"], "source backlink")
        require(d["source_uri"] == sources_by_id[d["source_ids"][0]]["source_uri"], "primary source")
        require(d["checked_on"] == info["checked_on"], "check date")
        require("青禾" not in body and "蓝窗" not in body, "fixture mixed into real guides")
        require(not any(k in body for k in ("元/人","票价","开放时间","营业时间","售罄")), "live facts")
        counts[d["city_key"]] = counts.get(d["city_key"],0) + 1
        all_bodies[d["source_key"]] = body
    require(len(counts) == info["cities"] == 25, "city count")
    with (ROOT / "coverage.csv").open(encoding="utf-8-sig", newline="") as f:
        coverage = list(csv.DictReader(f))
    require(len(coverage) == 25, "coverage")
    for city in coverage:
        require(counts.get(city["city_key"]) == int(city["documents"]), "city coverage count")
        index = (ROOT/city["index_path"]).read_text()
        for d in records:
            if d["city_key"] == city["city_key"]:
                require("../"+d["path"] in index, "city index")
    all_ids = set()
    for name,count in (("answerable",30),("unanswerable",10),("isolation",10)):
        cases = load_jsonl(ROOT/"evals"/(name+".jsonl"))
        require(len(cases)==count, name+" count")
        for item in cases:
            require(item["id"] not in all_ids, "case ID")
            all_ids.add(item["id"])
            for key in item.get("expected_source_keys",[]):
                require(key in by_key, "case source key")
                require(by_key[key]["city_key"]==item["city_key"], "case city")
                for term in item.get("expected_terms",[]):
                    require(term in all_bodies[key], "unsupported expected term "+term)
    return records, info


if __name__ == "__main__":
    try:
        records, info = validate()
        print("PACK_OK", len(records), "guides", info["cities"], "cities",
              info["source_pages"], "sources", "50 eval specifications")
        print("Checked file integrity and labels. Retrieval, embeddings and live status were not tested.")
    except (ValueError, KeyError, OSError, json.JSONDecodeError) as exc:
        sys.exit("PACK_FAIL "+str(exc))
