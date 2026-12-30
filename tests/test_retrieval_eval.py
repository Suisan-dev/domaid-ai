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
    result = evaluate.score(["x", "y", "gold", "z"], {"gold", "z"}, sent=["x", "z"])
    assert result == {
        "rank": 3,
        "hit@1": False,
        "hit@5": True,
        "hit@12": True,
        "hit@30": True,
        "sent@12": True,
    }
    missed = evaluate.score(["x"], {"gold"}, sent=["x"])
    assert (missed["rank"], missed["sent@12"]) == (None, False)


def test_a_gold_chunk_ranked_below_thirty_still_counts_toward_mrr():
    ranked = [f"x{i}" for i in range(30)] + ["gold"]
    result = evaluate.score(ranked, {"gold"})
    assert (result["rank"], result["hit@30"]) == (31, False)
    assert evaluate.summarize([result])["mrr"] == round(1 / 31, 3)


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
    assert evaluate.fused(first, second)([], "q") == ["a", "c", "b", "d"]


def test_sent_follows_the_production_selection_across_sources(tmp_path):
    # 出典 s1 の断片が上位13件を占め、正解は13番目。出典 s2 の断片が14番目にある。
    # 製品の選び方は出典ごとの最上位を先に取るので、12件の枠から正解が外れる。
    write_list(tmp_path, "架空の決まり")
    many = [
        Chunk(id=f"doc-a:p1:{n}", source_id="s1", document_id="doc-a", page="1", text=f"別の文{n}")
        for n in range(11)
    ]
    gold = Chunk(id="doc-a:p1:gold", source_id="s1", document_id="doc-a", page="1", text="架空の決まり")
    other = Chunk(id="doc-b:p1:0", source_id="s2", document_id="doc-b", page="1", text="ほかの出典")
    chunks = [*many, gold, other]
    fixed = lambda cs, _q: [c.id for c in cs]  # noqa: E731
    cases = [{"id": "c1", "query": "q", "expect": [["doc-a", "r1"]]}]
    result = evaluate.evaluate(chunks, tmp_path, cases, {"fixed": fixed})["fixed"]["cases"]["c1"]
    assert (result["rank"], result["hit@12"], result["sent@12"]) == (12, True, False)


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


def test_every_case_names_a_requirement_in_the_repository():
    # 事例の形と、挙げた要求がコミット済みの一覧にあることを確かめる。取り込んだ文書は要らない。
    cases = json.loads((TOOL / "cases.json").read_text(encoding="utf-8"))["cases"]
    assert len({case["id"] for case in cases}) == len(cases)
    for case in cases:
        assert case["query"].strip() and case["expect"]
        for document_id, requirement_id in case["expect"]:
            listed = evaluate.requirements.load(ROOT / "corpus", document_id)
            assert listed is not None, document_id
            assert any(r.id == requirement_id for r in listed.requirements), (document_id, requirement_id)


def test_every_case_resolves_to_a_gold_chunk_when_the_documents_are_ingested():
    # 取り込んだ文書（corpus/data）はリポジトリに無い。手元で取り込んであるときだけ確かめる。
    chunks = load_chunks(ROOT / "corpus")
    if not chunks:
        pytest.skip("corpus/data に取り込んだ文書が無い")
    cases = json.loads((TOOL / "cases.json").read_text(encoding="utf-8"))["cases"]
    report = evaluate.evaluate(chunks, ROOT / "corpus", cases, {"lexical": evaluate.lexical})
    assert report["lexical"]["summary"]["cases"] == len(cases)
