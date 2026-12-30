"""TripMate 江浙沪知识检索离线评测。Python 3.9+，不需要联网或第三方依赖。"""
import csv
import hashlib
import json
import math
import re
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DEPTH = 20
RRF_K = 60

def read_rows(name):
    with (ROOT / 'data' / name).open(encoding='utf-8-sig') as f:
        return [json.loads(x) for x in f if x.strip()]

def grams(text, n):
    # 切分连续文字，避免跨标点拼出虚假的词。
    runs = re.findall(r'[^\W_]+', unicodedata.normalize('NFKC', text).casefold())
    return [s[i:i+n] for s in runs for i in range(len(s)+1-n)]

def make_ranker(docs, n, k1=1.2, b=0.75):
    # 只读取地名、标题和事实正文。不会将问题与答案放入索引。
    items = {}
    for doc in docs:
        text = ' '.join(doc[k] for k in ['province','city','title','body'])
        items[doc['source_key']] = Counter(grams(text, n))
    size = len(items)
    avg_len = sum(sum(tf.values()) for tf in items.values()) / size
    df = Counter(t for tf in items.values() for t in tf)
    postings = defaultdict(list)
    for key, counts in items.items():
        length_norm = k1 * (1 - b + b * sum(counts.values()) / avg_len)
        for term, tf in counts.items():
            idf = math.log1p((size - df[term] + 0.5) / (df[term] + 0.5))
            postings[term].append((key, idf * (k1 + 1) * tf / (tf + length_norm)))

    def retrieve(query):
        scores = defaultdict(float)
        for term in sorted(set(grams(query, n))):
            for key, weight in postings.get(term, []):
                scores[key] += weight
        return sorted(scores, key=lambda key: (-scores[key], key))[:DEPTH]
    return retrieve

def fuse(*lists):
    # 只接收两路词面检索的名次。未接入语义向量。
    scores = defaultdict(float)
    for results in lists:
        for position, key in enumerate(results, 1):
            scores[key] += 1.0 / (RRF_K + position)
    return sorted(scores, key=lambda key: (-scores[key], key))[:DEPTH]

def run(test_file, label):
    docs, tests = read_rows('documents.jsonl'), read_rows(test_file)
    names = {d['source_key']: d['title'] for d in docs}
    assert len(names) == len(docs) and len({q['query'] for q in tests}) == len(tests)
    assert all(hashlib.sha256(d['body'].encode()).hexdigest() == d['body_sha256'] for d in docs)
    single, double = make_ranker(docs, 1), make_ranker(docs, 2)
    rows = []
    for t in tests:
        query = t['query']
        a, b = single(query), double(query)
        predictions = [('BM25-1', a), ('BM25-2', b), ('RRF', fuse(a,b))]
        # 在已产生排序后才读取标准答案。每题有且仅有 1 份目标文档。
        gold, = t['expected_source_keys']
        assert gold in names
        for method, order in predictions:
            rank = order.index(gold)+1 if gold in order else 0
            rows.append({'题组':label,'方法':method,'题号':t['id'],'问题':query,'标注景点':names[gold],
                         '来源标识':gold,'名次（前20以外留空）':rank or '',
                         'Hit@1':int(rank == 1),'Hit@5':int(1 <= rank <= 5),
                         'RR@5':1/rank if 1 <= rank <= 5 else 0,
                         '前5项':' / '.join(names[key] for key in order[:5])})
    return rows

def summarize(rows, label, doc_count):
    summaries = []
    for method in ['BM25-1','BM25-2','RRF']:
        subset = [row for row in rows if row['方法'] == method]
        total = len(subset)
        h1, h5 = (sum(row[m] for row in subset) for m in ['Hit@1', 'Hit@5'])
        mrr = sum(row['RR@5'] for row in subset) / total
        stats = {'题组':label,'方法':method,'文档数':doc_count,'问题数':total,'首位命中数':h1,'Hit@1':f'{h1/total:.2%}',
                 '前五命中数':h5,'Hit@5':f'{h5/total:.2%}','MRR@5':f'{mrr:.4f}'}
        summaries.append(stats)
        print(stats)
    return summaries

def main():
    summaries, rows = [], []
    count = len(read_rows("documents.jsonl"))
    for test_file, label in [('answerable.jsonl','原有问题'), ('clues.jsonl','线索问题')]:
        details = run(test_file, label)
        summaries += summarize(details, label, count)
        rows += details
    summaries += summarize(rows, '全部问题', count)
    for name, data in [('summary.csv',summaries), ('details.csv',rows)]:
        with (ROOT / name).open('w', encoding='utf-8-sig', newline='') as f:
            w = csv.DictWriter(f, fieldnames=list(data[0]))
            w.writeheader()
            w.writerows(data)

if __name__ == '__main__':
    main()
