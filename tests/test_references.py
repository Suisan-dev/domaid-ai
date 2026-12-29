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
    standard = by_title["合成の運用基準(第 2 版)"]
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
    found = references.extract(
        [chunk("「民法」「医師法」「方法」「違法」「基準」「指針」「ガイドライン」「令和2年改正法」")]
    )
    assert sorted((r.title, r.kind) for r in found) == [
        ("医師法", "law_candidate"),
        ("民法", "law_candidate"),
    ]


def test_law_numbers_are_collected_without_brackets_in_the_form_the_law_api_uses():
    found = references.extract(
        [
            chunk(
                "架空情報の保護に関する法律（平成 15 年法律第 57 号）と、試験省令（令和元年試験省令第百二十二号）と、平成２８年試験委員会告示第６号。"
            )
        ]
    )
    assert sorted((r.title, r.kind) for r in found) == [
        ("令和元年試験省令第百二十二号", "law_number"),
        ("平成二十八年試験委員会告示第六号", "law_number"),
        ("平成十五年法律第五十七号", "law_number"),
    ]


def test_kanji_numerals_round_trip():
    for number in (1, 9, 10, 11, 20, 57, 100, 105, 122, 205, 1000, 1020, 2026):
        assert references._to_int(references._to_kanji(number)) == number
    assert (
        references._to_int("二〇") == 20 and references._to_int("元") == 1 and references._to_int("x") is None
    )


def test_an_alias_defined_in_a_document_is_folded_into_the_name_it_stands_for():
    found = references.extract(
        [
            chunk(
                "「合成の情報システムの運用に関するガイドライン」（試験省。以下「運用ガイドライン」という。）に従う。",
                "1",
            ),
            chunk("詳しくは「運用ガイドライン」を参照する。", "4"),
            # 別の文書では、同じ呼び方が別の文書を指しうる。定義の無い文書では寄せない。
            chunk("「運用ガイドライン」を参照する。", "2", document_id="synthetic-other"),
        ]
    )
    by_title = {r.title: r for r in found}
    full = by_title["合成の情報システムの運用に関するガイドライン"]
    assert full.aliases == ["運用ガイドライン"]
    assert [(c.document_id, c.page) for c in full.citations] == [
        ("synthetic-main", "1"),
        ("synthetic-main", "4"),
    ]
    assert [(c.document_id, c.page) for c in by_title["運用ガイドライン"].citations] == [
        ("synthetic-other", "2")
    ]


def test_an_alias_inside_an_unclosed_quote_and_an_alias_of_a_law_number_are_folded():
    found = references.extract(
        [
            chunk(
                "試験省の「合成の安全対策に関するガイドライン（以下「ガイドライン」という。）」を読む。「ガイドライン」に従う。"
            ),
            chunk(
                "架空情報の保護に関する法律（平成15年法律第57号。以下「架空情報保護法」という。）と「架空情報保護法」。",
                "2",
            ),
        ]
    )
    by_title = {r.title: r for r in found}
    assert by_title["合成の安全対策に関するガイドライン"].aliases == ["ガイドライン"]
    number = by_title["平成十五年法律第五十七号"]
    assert number.kind == "law_number" and number.aliases == ["架空情報保護法"]
    assert len(found) == 2


def test_law_numbers_are_looked_up_by_number_and_notices_are_not_sent():
    asked = []

    def fetch(url: str):
        from urllib.parse import parse_qs, urlsplit

        query = parse_qs(urlsplit(url).query)
        asked.append(query)
        if query.get("law_num") == ["平成十五年法律第五十七号"]:
            found_law = law("架空情報の保護に関する法律", "415AC0000000057", "架空情報保護法")
            found_law["law_info"]["law_num"] = "平成十五年法律第五十七号"
            return {"laws": [found_law]}
        if query.get("law_title") == ["架空情報保護法"]:
            found_law = law("架空情報の保護に関する法律", "415AC0000000057", "架空情報保護法")
            found_law["law_info"]["law_num"] = "平成十五年法律第五十七号"
            return {"laws": [found_law]}
        return {"laws": []}

    found = references.extract(
        [
            chunk(
                "架空情報の保護に関する法律（平成15年法律第57号）、平成28年試験委員会告示第6号、令和3年法律第37号。"
            ),
            chunk(
                "「架空情報保護法」と「架空情報の保護に関する法律」を参照する。",
                "2",
                document_id="synthetic-other",
            ),
        ]
    )
    references.resolve_laws(found, fetch)
    notes = {r.title: r.law_note for r in found}
    assert notes["平成二十八年試験委員会告示第六号"] == "not_in_law_api"
    assert notes["令和三年法律第三十七号"] == "not_found"
    assert not any("告示" in str(q) for q in asked)

    merged = references.merge_same_laws(found)
    same = [r for r in merged if r.law]
    # 法令番号・略称・鉤括弧の中の正式名は、同じ法令として1つにまとまる。
    assert len(same) == 1 and same[0].title == "架空情報の保護に関する法律"
    assert sorted(same[0].aliases) == ["平成十五年法律第五十七号", "架空情報保護法"]
    assert {(c.document_id, c.page) for c in same[0].citations} == {
        ("synthetic-main", "1"),
        ("synthetic-other", "2"),
    }
    assert len(merged) == 3


def test_a_volume_of_a_listed_guideline_is_listed_only_when_the_catalog_has_that_volume(corpus: Path):
    data = json.loads((corpus / "catalog.json").read_text(encoding="utf-8"))
    data["sources"][0]["title"] = "架空情報の保護に関する法律についてのガイドライン（通則編）"
    data["sources"][0]["documents"][0]["listed_title"] = "ガイドライン（通則編） PDF版（令和9年1月）"
    (corpus / "catalog.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    catalog = corpus_module.load_catalog(corpus)
    found = references.mark_listed(
        references.extract(
            [
                chunk(
                    "「架空情報の保護に関する法律についてのガイドライン（通則編）」"
                    "「架空情報の保護に関する法律についてのガイドライン（外国にある第三者への提供編）」"
                    "「架空情報の保護に関する法律についてのガイドライン」"
                )
            ]
        ),
        catalog,
    )
    listed = {r.title: r.listed_source_id for r in found}
    assert listed == {
        "架空情報の保護に関する法律についてのガイドライン(通則編)": "synthetic",
        "架空情報の保護に関する法律についてのガイドライン(外国にある第三者への提供編)": None,
        "架空情報の保護に関する法律についてのガイドライン": "synthetic",
    }


def test_an_alias_is_not_taken_from_the_definition_of_a_later_document():
    found = references.extract(
        [
            chunk(
                "「合成の運用基準」（第2版）と架空情報の保護に関する法律（平成15年法律第57号。以下「情報保護法」という。）を守る。"
                "「情報保護法」に従う。平成16年法律第1号）と別の法律（以下「別法」という。）と「別法」。"
            )
        ]
    )
    by_title = {r.title: r for r in found}
    assert by_title["合成の運用基準"].aliases == []
    assert by_title["平成十五年法律第五十七号"].aliases == ["情報保護法"]
    # 括弧をまたぐ定義は法令番号へ寄せない。
    assert by_title["平成十六年法律第一号"].aliases == [] and by_title["別法"].kind == "law_candidate"


def test_merging_by_official_title_keeps_aliases_and_the_catalog_match():
    number = references.Reference("平成十五年法律第五十七号", "law_number", [references.Citation("a", "1")])
    number.law = {
        "law_id": "415AC0000000057",
        "law_num": "平成十五年法律第五十七号",
        "law_title": "架空情報の保護に関する法律",
    }
    named = references.Reference(
        "架空情報の保護に関する法律",
        "law_candidate",
        [references.Citation("b", "2")],
        ["情報保護法"],
        "synthetic",
    )
    merged = references.merge_same_laws([number, named])
    assert len(merged) == 1
    assert merged[0].listed_source_id == "synthetic"
    assert sorted(merged[0].aliases) == ["平成十五年法律第五十七号", "情報保護法"]
    assert {(c.document_id, c.page) for c in merged[0].citations} == {("a", "1"), ("b", "2")}


def test_issuers_written_next_to_a_reference_are_recorded_as_estimates():
    found = references.extract(
        [
            chunk(
                "「架空の記録保存手引き」（架空総務省・架空経済産業省。以下「記録手引き」という。）を参照する。",
                "1",
            ),
            chunk(
                "架空機構及び架空情報処理推進機構において策定している「架空の記録保存手引き」に従う。", "2"
            ),
            chunk(
                "「架空の点検指針」（令和9年2月架空医学会）と「架空の暗号設定ガイドライン」(XYZ)を見る。", "3"
            ),
            chunk(
                "「架空の機器の基準」 （平成十七年架空労働省告示第一号）と「架空の器具の基準」(平成 17 年架空労働省)。",
                "7",
            ),
            chunk("委託先事業者が架空総務省の定める「架空の委託基準」による。", "4"),
            chunk("詳しくは「架空の何もない基準」を見る。", "5"),
        ]
    )
    by_title = {r.title: r for r in found}
    assert by_title["架空の記録保存手引き"].issuers == {
        "架空総務省": {"after": 1},
        "架空経済産業省": {"after": 1},
        "架空機構": {"before": 1},
        "架空情報処理推進機構": {"before": 1},
    }
    # 日付の後ろの名前、括弧の中の略称。
    assert by_title["架空の点検指針"].issuers == {"架空医学会": {"after": 1}}
    assert by_title["架空の暗号設定ガイドライン"].issuers == {"XYZ": {"after": 1}}
    # 漢数字の日付と、数字の後ろの空白。閉じた鉤括弧と括弧の間の空白。
    assert by_title["架空の機器の基準"].issuers == {"架空労働省": {"after": 1}}
    assert by_title["架空の器具の基準"].issuers == {"架空労働省": {"after": 1}}
    # 助詞で区切り、組織名だけを残す。
    assert by_title["架空の委託基準"].issuers == {"架空総務省": {"before": 1}}
    assert by_title["架空の何もない基準"].issuers == {}
    # 日付の後ろでない「日本」は残す。
    found = references.extract(
        [
            chunk(
                "「架空の検査指針」（日本架空医学会）と、日本架空病院協会が策定した「架空の運用基準」を見る。",
                "6",
            )
        ]
    )
    assert {r.title: list(r.issuers) for r in found} == {
        "架空の検査指針": ["日本架空医学会"],
        "架空の運用基準": ["日本架空病院協会"],
    }
    assert references.report(found)["references"][0]["issuers"][0]["name"]
