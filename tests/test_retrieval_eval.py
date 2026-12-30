"""断片の選び方を測る道具（tools/retrieval_eval）の試験。架空の断片と、リポジトリの事例の形を確かめる。"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from domaid_ai.corpus import Chunk, load_chunks

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools" / "retrieval_eval"
spec = importlib.util.spec_from_file_location("retrieval_eval", TOOL / "evaluate.py")
evaluate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(evaluate)


def chunk(n: int, text: str, document: str = "doc-a") -> Chunk:
    return Chunk(id=f"{document}:p1:{n}", source_id="s", document_id=document, page="1", text=text)


def test_rank_and_hits_are_taken_from_the_first_gold_chunk():
    result = evaluate.score(["x", "y", "gold", "z"], {"gold", "z"})
    assert result == {"rank": 3, "hit@1": False, "hit@5": True, "hit@12": True, "hit@30": True}
    assert evaluate.score(["x"], {"gold"})["rank"] is None


def test_summary_counts_cases_without_a_hit_as_zero():
    results = [evaluate.score(["g"], {"g"}), evaluate.score(["x", "g"], {"g"}), evaluate.score(["x"], {"g"})]
    summary = evaluate.summarize(results)
    assert summary["cases"] == 3
    assert summary["recall@1"] == round(1 / 3, 3)
    assert summary["recall@5"] == round(2 / 3, 3)
    assert summary["mrr"] == round((1 + 0.5 + 0) / 3, 3)
    assert evaluate.summarize([]) == {"cases": 0}


def test_fusion_prefers_chunks_ranked_by_both():
    first = lambda _c, _q: ["a", "b", "c"]  # noqa: E731
    second = lambda _c, _q: ["c", "a", "d"]  # noqa: E731
    assert evaluate.fused(first, second)([], "q")[:2] == ["a", "c"]


def write_list(corpus: Path, text: str) -> None:
    folder = corpus / "requirements"
    folder.mkdir(parents=True)
    data = {
        "schema_version": 1,
        "document_id": "doc-a",
        "sha256": "0" * 64,
        "requirements": [{"id": "r1", "text": text, "page": "1", "confirm_by": "code"}],
    }
    (folder / "doc-a.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def test_gold_is_the_chunk_containing_the_requirement_text_ignoring_whitespace(tmp_path):
    write_list(tmp_path, "架空の決まりを 守ること。")
    chunks = [
        chunk(1, "前置き。架空の決まりを\n守ること。後書き。"),
        chunk(2, "関係のない文。"),
        chunk(3, "架空の決まりを守ること。", document="doc-b"),
    ]
    assert evaluate.gold_chunks(chunks, tmp_path, [["doc-a", "r1"]]) == {"doc-a:p1:1"}
    with pytest.raises(ValueError, match="要求がありません"):
        evaluate.gold_chunks(chunks, tmp_path, [["doc-a", "r9"]])
    with pytest.raises(ValueError, match="要求の一覧がありません"):
        evaluate.gold_chunks(chunks, tmp_path, [["doc-z", "r1"]])


def test_a_case_without_any_gold_chunk_stops_the_evaluation(tmp_path):
    write_list(tmp_path, "どの断片にも無い文。")
    cases = [{"id": "c1", "query": "q", "expect": [["doc-a", "r1"]]}]
    with pytest.raises(ValueError, match="c1"):
        evaluate.evaluate([chunk(1, "別の文。")], tmp_path, cases, {"lexical": evaluate.lexical})


def test_every_case_in_the_repository_resolves_to_a_gold_chunk():
    cases = json.loads((TOOL / "cases.json").read_text(encoding="utf-8"))["cases"]
    assert len({case["id"] for case in cases}) == len(cases)
    chunks = load_chunks(ROOT / "corpus")
    report = evaluate.evaluate(chunks, ROOT / "corpus", cases, {"lexical": evaluate.lexical})
    summary = report["lexical"]["summary"]
    assert summary["cases"] == len(cases)
    # 2026-12-30 に測った値（docs/retrieval-eval-2026-12-30.md）。選び方か事例を変えたら、測り直して文書と一緒に直す。
    assert (summary["recall@5"], summary["recall@12"]) == (0.429, 0.679)
