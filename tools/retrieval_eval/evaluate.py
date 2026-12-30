"""断片の選び方を、正解つきの事例で測る。

事例（cases.json）は、開発者の言葉で書いた症状の文と、それに当たる要求（文書IDと要求ID）の組である。
正解の断片は、その要求の文を含む断片とする（要求の文は、取り込んだ断片から一字も変えずに写してある）。
選び方ごとに、正解の断片が上位 k 件に入った事例の割合（recall@k）と、最初の正解の順位の逆数の平均（MRR）を出す。

使い方:
    uv run python tools/retrieval_eval/evaluate.py --corpus corpus
    uv run --with fastembed python tools/retrieval_eval/evaluate.py --corpus corpus --embedding <モデル名>

モデルは呼ばない。`--embedding` を付けたときだけ、公開の埋め込みモデルを手元に取得して動かす（APIキーは使わない）。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from domaid_ai import requirements
from domaid_ai.corpus import Chunk, load_chunks
from domaid_ai.retrieve import search

KS = (1, 5, 12, 30)
Ranker = Callable[[list[Chunk], str], list[str]]
_SPACE = re.compile(r"\s+")


def squash(text: str) -> str:
    return _SPACE.sub("", text)


def gold_chunks(chunks: Sequence[Chunk], corpus: Path, expect: Sequence[Sequence[str]]) -> set[str]:
    """要求の文を含む断片の ID。空白の違いは無視する。要求が一覧に無ければ ValueError。"""
    found: set[str] = set()
    for document_id, requirement_id in expect:
        listed = requirements.load(corpus, document_id)
        if listed is None:
            raise ValueError(f"要求の一覧がありません: {document_id}")
        texts = [r.text for r in listed.requirements if r.id == requirement_id]
        if not texts:
            raise ValueError(f"要求がありません: {document_id} {requirement_id}")
        needle = squash(texts[0])
        found.update(c.id for c in chunks if c.document_id == document_id and needle in squash(c.text))
    return found


def score(ranked: Sequence[str], gold: set[str]) -> dict[str, Any]:
    """1件の事例の結果。rank は最初の正解の順位（1始まり）。上位に無ければ None。"""
    rank = next((i + 1 for i, chunk_id in enumerate(ranked) if chunk_id in gold), None)
    return {"rank": rank, **{f"hit@{k}": rank is not None and rank <= k for k in KS}}


def summarize(results: Sequence[dict[str, Any]]) -> dict[str, Any]:
    total = len(results)
    if total == 0:
        return {"cases": 0}
    return {
        "cases": total,
        **{f"recall@{k}": round(sum(r[f"hit@{k}"] for r in results) / total, 3) for k in KS},
        "mrr": round(sum(1 / r["rank"] for r in results if r["rank"]) / total, 3),
    }


def lexical(chunks: list[Chunk], query: str) -> list[str]:
    """今の選び方（文字の2-gramと英数字の語の重なり）。"""
    return [c.id for c in search(chunks, query, max(KS))]


def embedding_ranker(model_name: str, chunks: list[Chunk]) -> Ranker:
    """公開の埋め込みモデルでの選び方。断片の埋め込みは最初に一度だけ計算する。"""
    import numpy as np  # noqa: PLC0415
    from fastembed import TextEmbedding  # noqa: PLC0415

    model = TextEmbedding(model_name)
    e5 = "e5" in model_name.lower()
    passages = [("passage: " if e5 else "") + c.text for c in chunks]
    matrix = np.array(list(model.embed(passages, batch_size=16)))
    matrix /= np.linalg.norm(matrix, axis=1, keepdims=True)
    ids = [c.id for c in chunks]

    def rank(_: list[Chunk], query: str) -> list[str]:
        vector = np.array(next(iter(model.embed([("query: " if e5 else "") + query]))))
        vector /= np.linalg.norm(vector)
        order = np.argsort(-(matrix @ vector), kind="stable")[: max(KS)]
        return [ids[i] for i in order]

    return rank


def fused(first: Ranker, second: Ranker) -> Ranker:
    """2つの選び方の順位を足し合わせる（Reciprocal Rank Fusion、k=60）。"""

    def rank(chunks: list[Chunk], query: str) -> list[str]:
        points: dict[str, float] = {}
        for ranked in (first(chunks, query), second(chunks, query)):
            for position, chunk_id in enumerate(ranked):
                points[chunk_id] = points.get(chunk_id, 0.0) + 1 / (60 + position + 1)
        return sorted(points, key=lambda chunk_id: (-points[chunk_id], chunk_id))[: max(KS)]

    return rank


def evaluate(
    chunks: list[Chunk], corpus: Path, cases: Sequence[dict[str, Any]], rankers: dict[str, Ranker]
) -> dict[str, Any]:
    golds = {case["id"]: gold_chunks(chunks, corpus, case["expect"]) for case in cases}
    missing = sorted(case_id for case_id, gold in golds.items() if not gold)
    if missing:
        raise ValueError(f"正解の断片が見つからない事例があります: {', '.join(missing)}")
    report: dict[str, Any] = {"chunks": len(chunks), "documents": len({c.document_id for c in chunks})}
    for name, ranker in rankers.items():
        per_case = {case["id"]: score(ranker(chunks, case["query"]), golds[case["id"]]) for case in cases}
        report[name] = {"summary": summarize(list(per_case.values())), "cases": per_case}
    return report


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--corpus", type=Path, required=True, help="取り込んだ文書と要求の一覧のあるディレクトリ"
    )
    parser.add_argument("--cases", type=Path, default=Path(__file__).with_name("cases.json"))
    parser.add_argument("--requirements", type=Path, help="要求の一覧を読むディレクトリ（省くと --corpus）")
    parser.add_argument(
        "--embedding", help="fastembed のモデル名。付けると埋め込みと、両方を足し合わせた選び方も測る"
    )
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    cases = json.loads(args.cases.read_text(encoding="utf-8"))["cases"]
    chunks = load_chunks(args.corpus)
    rankers: dict[str, Ranker] = {"lexical": lexical}
    if args.embedding:
        rankers["embedding"] = embedding_ranker(args.embedding, chunks)
        rankers["fused"] = fused(lexical, rankers["embedding"])
    report = evaluate(chunks, args.requirements or args.corpus, cases, rankers)
    if args.json:
        json.dump(report, sys.stdout, ensure_ascii=False, indent=2)
        print()
        return 0
    print(f"断片 {report['chunks']} 件（文書 {report['documents']} 本）、事例 {len(cases)} 件")
    for name in rankers:
        s = report[name]["summary"]
        print(
            f"{name:10s} "
            + " ".join(f"recall@{k}={s[f'recall@{k}']:.3f}" for k in KS)
            + f" mrr={s['mrr']:.3f}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
