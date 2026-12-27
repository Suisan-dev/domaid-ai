"""取り込んだ文書が参照している文書の名前を拾う（references.py）。文書と法令API の応答は架空。"""

from __future__ import annotations

import json
from pathlib import Path

from domaid_ai import corpus as corpus_module
from domaid_ai import references
from domaid_ai.cli import main
from domaid_ai.corpus import Chunk


def chunk(text: str, page: str = "1", document_id: str = "synthetic-main") -> Chunk:
    return Chunk(f"{document_id}:p{page}:0", "synthetic", document_id, page, text)


def law(title: str, law_id: str, abbrev: str | None = None) -> dict:
    return {
        "law_info": {"law_id": law_id, "law_num": "令和九年法律第一号"},
        "revision_info": {"law_title": title, "abbrev": abbrev, "category": "架空"},
    }


def test_quoted_names_ending_in_a_document_word_are_collected_with_where_they_appear():
    found = references.extract(
        [
            chunk("詳しくは「合成の運用 基準（第 2 版）」と「架空情報の保護に関する法律」を参照する。", "3"),
            chunk("「合成の運用基準」に従う。「保存の方法」と「本ガイドライン」は参照ではない。", "5"),
        ]
    )
    by_title = {r.title: r for r in found}
    # PDF の改行でできた和文の間の空白と、版の表記の違いは同じ名前にまとめる。
    standard = by_title["合成の運用基準（第 2 版）"]
    assert standard.kind == "guideline"
    assert [(c.document_id, c.page) for c in standard.citations] == [
        ("synthetic-main", "3"),
        ("synthetic-main", "5"),
    ]
    assert by_title["架空情報の保護に関する法律"].kind == "law_candidate"
    assert len(found) == 2


def test_names_without_brackets_are_not_collected():
    assert references.extract([chunk("合成の運用基準に従い、架空情報の保護に関する法律を守る。")]) == []


def test_a_reference_to_a_listed_document_is_marked_with_its_source(corpus: Path):
    catalog = corpus_module.load_catalog(corpus)
    found = references.mark_listed(
        references.extract(
            [chunk("「合成の安全管理ガイド 第3版」と「別の合成の点検チェックリスト」を参照する。")]
        ),
        catalog,
    )
    listed = {r.title: r.listed_source_id for r in found}
    assert listed == {"合成の安全管理ガイド第3版": "synthetic", "別の合成の点検チェックリスト": None}


def test_a_short_name_is_not_matched_to_a_longer_listed_title(corpus: Path):
    catalog = corpus_module.load_catalog(corpus)
    found = references.mark_listed(references.extract([chunk("「安全管理ガイド」を参照する。")]), catalog)
    assert [r.listed_source_id for r in found] == [None]


def test_a_law_is_linked_only_when_exactly_one_title_or_abbreviation_matches():
    answers = {
        "架空情報保護法": {
            "laws": [
                law("架空情報の保護に関する法律", "509AC0000000001", "架空情報保護法"),
                law("行政機関の架空情報の保護に関する法律", "509AC0000000002", "行政機関架空情報保護法"),
            ]
        },
        "二つある法": {"laws": [law("二つある法", "509AC0000000003"), law("二つある法", "509AC0000000004")]},
        "どこにもない法": {"laws": []},
    }
    asked = []

    def fetch(url: str):
        asked.append(url)
        assert url.startswith(references.LAW_API + "?")
        from urllib.parse import parse_qs, urlsplit

        return answers[parse_qs(urlsplit(url).query)["law_title"][0]]

    found = references.extract(
        [chunk("「架空情報保護法」「二つある法」「どこにもない法」「合成の運用基準」")]
    )
    assert references.resolve_laws(found, fetch) == 3
    by_title = {r.title: r for r in found}
    assert by_title["架空情報保護法"].law == {
        "law_id": "509AC0000000001",
        "law_num": "令和九年法律第一号",
        "law_title": "架空情報の保護に関する法律",
        "category": "架空",
    }
    assert (by_title["二つある法"].law, by_title["二つある法"].law_note) == (None, "ambiguous")
    assert (by_title["どこにもない法"].law, by_title["どこにもない法"].law_note) == (None, "not_found")
    # 指針・基準の名前は法令API へ送らない。
    assert len(asked) == 3 and by_title["合成の運用基準"].law_note is None


def test_a_failed_lookup_is_recorded_and_does_not_stop_the_rest():
    def fetch(url: str):
        raise OSError("接続できない")

    found = references.extract([chunk("「架空情報保護法」")])
    references.resolve_laws(found, fetch)
    assert found[0].law is None and found[0].law_note == "error: OSError"


def test_lookups_stop_at_the_limit():
    found = references.extract([chunk("「一番目の法」「二番目の法」")])
    assert references.resolve_laws(found, lambda url: {"laws": []}, limit=1) == 1
    assert sorted(r.law_note for r in found) == ["not_found", "not_looked_up"]


def test_the_law_api_fetch_refuses_other_destinations():
    import pytest

    with pytest.raises(ValueError):
        references.fetch_law_api("https://example.invalid/api/2/laws?law_title=x")


def test_the_command_lists_references_without_calling_the_network(corpus: Path, monkeypatch, capsys):
    extra = corpus / "synthetic.md"
    extra.write_text(
        "# 合成の安全管理ガイド\n\n「別の合成の点検チェックリスト」を参照する。\n", encoding="utf-8"
    )
    corpus_module.ingest(corpus, "synthetic-main", extra)
    monkeypatch.setenv("DOMAID_AI_CORPUS", str(corpus))
    monkeypatch.delenv("DOMAID_AI_DATABASE_URL", raising=False)
    monkeypatch.setattr(references, "fetch_law_api", lambda url: (_ for _ in ()).throw(AssertionError(url)))
    assert main(["references", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["counts"] == {"references": 1, "listed": 0, "unlisted": 1, "laws_resolved": 0}
    assert result["references"][0]["title"] == "別の合成の点検チェックリスト"
    assert result["references"][0]["citations"] == [{"document_id": "synthetic-main", "page": "1"}]
    assert "確かめていない" in result["limits"]


def test_a_law_is_not_matched_to_a_guideline_whose_title_contains_its_name(corpus: Path):
    data = json.loads((corpus / "catalog.json").read_text(encoding="utf-8"))
    data["sources"][0]["title"] = "架空情報の保護に関する法律についてのガイドライン（通則編）"
    (corpus / "catalog.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    catalog = corpus_module.load_catalog(corpus)
    found = references.mark_listed(
        references.extract(
            [
                chunk(
                    "「架空情報の保護に関する法律」と「架空情報の保護に関する法律についてのガイドライン」と「試験省 架空情報の保護に関する法律についてのガイドライン」"
                )
            ]
        ),
        catalog,
    )
    listed = {r.title: r.listed_source_id for r in found}
    assert listed == {
        "架空情報の保護に関する法律": None,
        "架空情報の保護に関する法律についてのガイドライン": "synthetic",
        "試験省架空情報の保護に関する法律についてのガイドライン": "synthetic",
    }
    # 一覧に無い法令として、法令API で引く対象に残る。
    assert references.resolve_laws(found, lambda url: {"laws": []}) == 1


def test_short_law_names_are_collected_but_short_ordinary_words_are_not():
    found = references.extract([chunk("「民法」「医師法」「方法」「違法」「基準」「指針」")])
    assert sorted((r.title, r.kind) for r in found) == [
        ("医師法", "law_candidate"),
        ("民法", "law_candidate"),
    ]
