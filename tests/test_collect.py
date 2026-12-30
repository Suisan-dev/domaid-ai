"""文書の収集（候補→サーバーの確かめ→人の了承）。偽のモデルと、取得の代わりの関数と、架空の文書だけを使う。"""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from domaid_ai import corpus as corpus_module
from domaid_ai.collect import (
    ApproveRequest,
    CollectError,
    ProposeRequest,
    approve,
    propose,
    title_found,
)
from domaid_ai.llm import FakeModel
from domaid_ai.server import create_app

TOKEN = "t" * 32
GOOD = "https://www.example.go.jp/docs/card.md"
DOC = "# 架空の決済セキュリティ手引き（試験用）\n\nカード番号は保存しない。\n\n決済の画面は TLS で送る。\n"


class Fetch:
    def __init__(self, pages=None):
        self.pages = pages or {GOOD: DOC.encode()}
        self.urls = []

    def __call__(self, url):
        self.urls.append(url)
        if url not in self.pages:
            raise OSError(f"{url} を取得できません（HTTP 404）")
        return self.pages[url]


def candidate(url=GOOD, title="架空の決済セキュリティ手引き", target="payment"):
    return {
        "target": target,
        "title": title,
        "publisher": "架空の省",
        "url": url,
        "page_url": "",
        "why": "決済",
    }


def test_the_model_searches_only_allowed_hosts_and_the_server_checks_each_candidate(allowed):
    model = FakeModel(
        {
            "candidates": [
                candidate(),
                candidate(url="https://evil.example.com/x.md"),
                candidate(url="https://www.example.go.jp/missing.md"),
                candidate(url="https://www.example.go.jp/docs/card.md?x", title="まったく別の題名です"),
                candidate(target="unknown-target"),
            ],
            "not_found": [],
        }
    )
    fetch = Fetch({GOOD: DOC.encode(), f"{GOOD}?x": DOC.encode()})
    result = propose(
        ProposeRequest(summary="架空の通販", traits=["payment"]),
        corpus_module.load_catalog(allowed),
        model,
        fetch,
    )
    assert model.calls[0]["web_search"].allowed_domains == ("card.example.org", "go.jp", "paid.example.org")
    [target] = model.calls[0]["payload"]["targets"]
    assert target["id"] == "payment" and {p["host"] for p in target["publishers"]} == {
        "go.jp",
        "card.example.org",
        "paid.example.org",
    }
    statuses = [(c["url"], c["check"]["status"]) for c in result["candidates"]]
    assert statuses == [
        (GOOD, "verified"),
        ("https://evil.example.com/x.md", "rejected"),
        ("https://www.example.go.jp/missing.md", "rejected"),
        (f"{GOOD}?x", "rejected"),
    ]
    # 許可の一覧にないホストは取得しない。
    assert "https://evil.example.com/x.md" not in fetch.urls
    assert result["candidates"][0]["check"]["sha256"]


def test_traits_that_already_have_documents_are_not_searched(allowed):
    model = FakeModel()
    result = propose(
        ProposeRequest(traits=["health_data"]), corpus_module.load_catalog(allowed), model, Fetch()
    )
    assert model.calls == [] and result["candidates"] == []
    assert result["skipped"][0]["reason"] == "already_covered"


def test_unknown_traits_and_empty_requests_are_refused(allowed):
    catalog = corpus_module.load_catalog(allowed)
    with pytest.raises(CollectError):
        propose(ProposeRequest(traits=["nope"]), catalog, FakeModel(), Fetch())
    with pytest.raises(CollectError):
        propose(ProposeRequest(), catalog, FakeModel(), Fetch())


def test_approving_adds_a_collected_source_once_and_ingests_the_checked_text(allowed):
    request = ApproveRequest(
        url=GOOD,
        title="架空の決済セキュリティ手引き",
        publisher="架空の省",
        traits=["payment"],
        approved_by="試験者",
    )
    fetch = Fetch()
    added = approve(request, allowed, fetch)
    assert added["status"] == "added"
    catalog = corpus_module.load_catalog(allowed)
    source = next(s for s in catalog.sources if s.id == added["source_id"])
    assert source.origin == "collected" and source.applies_when == ["payment"]
    assert source.collected["approved_by"] == "試験者"
    assert catalog.domains["collected"] and any(g.id == "collected" for g in catalog.groups)
    assert added["document_id"] in corpus_module.records(allowed)
    again = approve(request, allowed, fetch)
    assert again["status"] == "already_listed" and again["source_id"] == added["source_id"]
    assert len(corpus_module.load_catalog(allowed).sources) == len(catalog.sources)


def test_approving_can_add_a_new_trait_for_a_feature_outside_the_catalog(allowed):
    request = ApproveRequest(
        url=GOOD,
        title="架空の決済セキュリティ手引き",
        publisher="架空の省",
        new_trait={"id": "minors", "label": "子どもの情報を扱う"},
        approved_by="試験者",
    )
    added = approve(request, allowed, Fetch())
    catalog = corpus_module.load_catalog(allowed)
    assert any(t.id == "minors" for t in catalog.traits)
    source = next(s for s in catalog.sources if s.id == added["source_id"])
    assert source.applies_when == ["minors"]


@pytest.mark.parametrize(
    ("url", "title"),
    [
        ("https://evil.example.com/card.md", "架空の決済セキュリティ手引き"),
        ("http://www.example.go.jp/docs/card.md", "架空の決済セキュリティ手引き"),
        (GOOD, "まったく別の題名です"),
    ],
)
def test_approving_rechecks_the_host_and_the_title(allowed, url, title):
    before = (allowed / "catalog.json").read_text(encoding="utf-8")
    request = ApproveRequest(url=url, title=title, publisher="p", traits=["payment"], approved_by="試験者")
    with pytest.raises(CollectError):
        approve(request, allowed, Fetch({url: DOC.encode()}))
    assert (allowed / "catalog.json").read_text(encoding="utf-8") == before


def test_title_matching_ignores_spacing_width_and_brackets():
    assert title_found(
        "ＥＣサイト構築・運用セキュリティガイドライン（第2版）",
        "EC サイト構築 運用セキュリティ\nガイドライン",
    )
    assert not title_found("別の文書", "EC サイト構築")


def test_http_routes(allowed):
    model = FakeModel({"candidates": [candidate()], "not_found": []})
    c = TestClient(create_app(token=TOKEN, corpus=allowed, model=model, fetch=Fetch()))
    h = {"X-Domaid-AI-Token": TOKEN}
    r = c.post("/v1/sources/propose", headers=h, json={"traits": ["payment"]})
    assert r.status_code == 200 and r.json()["candidates"][0]["check"]["status"] == "verified"
    assert c.post("/v1/sources/propose", headers=h, json={"traits": ["nope"]}).status_code == 422
    body = {
        "url": GOOD,
        "title": "架空の決済セキュリティ手引き",
        "publisher": "架空の省",
        "traits": ["payment"],
        "approved_by": "試験者",
    }
    r = c.post("/v1/sources/collected", headers=h, json=body)
    assert r.status_code == 200 and r.json()["status"] == "added"
    sources = c.get("/v1/sources", headers=h).json()["sources"]
    assert any(s["origin"] == "collected" for s in sources)
    no_model = TestClient(create_app(token=TOKEN, corpus=allowed, model=None, fetch=Fetch()))
    assert no_model.post("/v1/sources/propose", headers=h, json={"traits": ["payment"]}).status_code == 503


INDUSTRY = "https://www.card.example.org/guide.md"
PAID = "https://paid.example.org/standard"


def test_industry_publishers_are_allowed_only_for_their_trait_and_manual_ones_are_not_fetched(allowed):
    blocked = "https://www.card.example.org/members.pdf"
    model = FakeModel(
        {
            "candidates": [
                candidate(url=INDUSTRY),
                candidate(url=PAID, title="架空の有償基準"),
                candidate(url=blocked, title="会員向け"),
            ],
            "not_found": [],
        }
    )

    def fetch(url):
        fetch.urls.append(url)
        if url == blocked:
            raise corpus_module.FetchError(f"{url} を取得できません（HTTP 403）", 403)
        return DOC.encode()

    fetch.urls = []
    result = propose(ProposeRequest(traits=["payment"]), corpus_module.load_catalog(allowed), model, fetch)
    checks = {c["url"]: c["check"] for c in result["candidates"]}
    assert (
        checks[INDUSTRY]["status"] == "verified" and checks[INDUSTRY]["publisher"] == "架空のカード業界団体"
    )
    assert checks[PAID]["status"] == "manual" and "会員向け" in checks[PAID]["reasons"][0]
    assert checks[blocked]["status"] == "manual"
    assert PAID not in fetch.urls

    # 一覧にない特徴（features）では、業界団体の発行元は許さない。
    model = FakeModel({"candidates": [candidate(url=INDUSTRY, target="feature:1")], "not_found": []})
    result = propose(
        ProposeRequest(features=[{"label": "子どもの情報"}]),
        corpus_module.load_catalog(allowed),
        model,
        fetch,
    )
    assert result["candidates"][0]["check"]["status"] == "rejected"


def test_a_manual_document_is_listed_without_fetching_and_ingested_from_the_operators_file(allowed, tmp_path):
    from domaid_ai.cli import main

    request = ApproveRequest(
        url=PAID, title="架空の有償基準", publisher="架空の団体", traits=["payment"], approved_by="試験者"
    )
    fetch = Fetch()
    result = approve(request, allowed, fetch)
    assert result["status"] == "awaiting_file" and fetch.urls == []
    assert result["ingest_command"].startswith(f"domaid-ai ingest {result['document_id']} --file")
    source = next(s for s in corpus_module.load_catalog(allowed).sources if s.id == result["source_id"])
    assert source.documents[0].url is None and source.collected["fetch"] == "manual"
    assert approve(request, allowed, fetch)["status"] == "awaiting_file"

    file = tmp_path / "standard.md"
    file.write_text("# 架空の有償基準\n\n決済の記録を残す。\n", encoding="utf-8")
    import os

    os.environ["DOMAID_AI_CORPUS"] = str(allowed)
    try:
        assert main(["ingest", result["document_id"], "--file", str(file)]) == 0
    finally:
        del os.environ["DOMAID_AI_CORPUS"]
    assert result["document_id"] in corpus_module.records(allowed)
    assert approve(request, allowed, fetch)["status"] == "already_listed"


def test_a_blocked_document_can_be_approved_as_manual(allowed):
    request = ApproveRequest(
        url=INDUSTRY,
        title="架空の決済セキュリティ手引き",
        publisher="架空の団体",
        traits=["payment"],
        approved_by="試験者",
        manual=True,
    )
    fetch = Fetch()
    assert approve(request, allowed, fetch)["status"] == "awaiting_file" and fetch.urls == []


def test_an_industry_host_is_refused_for_a_trait_that_does_not_allow_it(allowed):
    request = ApproveRequest(
        url=INDUSTRY,
        title="架空の決済セキュリティ手引き",
        publisher="p",
        traits=["health_data"],
        approved_by="x",
    )
    with pytest.raises(CollectError):
        approve(request, allowed, Fetch({INDUSTRY: DOC.encode()}))


def test_publishers_are_checked_against_traits_and_general_ones_apply_everywhere(corpus):
    # リポジトリの一覧に最初から置くのは分野を問わない発行元だけで、分野の業界団体は手で書かない。
    shipped = corpus_module.load_catalog(Path(__file__).resolve().parents[1] / "corpus")
    assert shipped.publishers and all(not p.applies_to for p in shipped.publishers)
    assert shipped.publishers_for("finance") == shipped.publishers_for(None)

    raw = json.loads((corpus / "catalog.json").read_text(encoding="utf-8"))

    bad = {**raw, "publishers": [{"host": "x.example.org", "name": "架空", "applies_to": ["no_such_trait"]}]}
    with pytest.raises(ValueError, match="applies_to"):
        corpus_module.Catalog.model_validate(bad)
    twice = {**raw, "publishers": [{"host": "go.jp", "name": "a"}, {"host": "go.jp", "name": "b"}]}
    with pytest.raises(ValueError, match="重複"):
        corpus_module.Catalog.model_validate(twice)
    for host in ("https://go.jp", "GO.JP", "localhost", "127.0.0.1", "xn--example.jp"):
        with pytest.raises(ValueError):
            corpus_module.Publisher(host=host, name="a")


# ---- 参照された文書（取り込んだ文書が名前を挙げている文書）を収集の候補にする ----

CITING = """# 合成の安全管理ガイド（試験用）

詳しくは「架空の記録保存手引き（第2版）」（以下「記録手引き」という。）と「架空保護に関する指針（外部提供編）」を参照する。

「架空情報の保護に関する法律」を守る。「合成の安全管理ガイド」の別紙も見る。記録手引きの第3章に従う。
"""
REF_URL = "https://www.example.go.jp/docs/records.md"
OTHER_URL = "https://www.example.go.jp/docs/other.md"
REF_DOC = "# 架空の記録保存手引き 第2版（試験用）\n\n記録は5年保存する。\n"
OTHER_DOC = "# 架空の別の手引き（試験用）\n\n記録は消さない。\n"
EDITION_URL = "https://www.example.go.jp/docs/outside.md"
GENERAL_URL = "https://www.example.go.jp/docs/general.md"


@pytest.fixture
def citing(allowed, tmp_path):
    source = tmp_path / "citing.md"
    source.write_text(CITING, encoding="utf-8")
    corpus_module.ingest(allowed, "synthetic-main", source)
    return allowed


def load_references(path):
    from domaid_ai import references

    catalog = corpus_module.load_catalog(path)
    return lambda: references.mark_listed(references.extract(corpus_module.load_chunks(path)), catalog)


def test_a_referenced_document_is_searched_by_name_and_checked_against_that_name(citing):
    model = FakeModel(
        {
            "candidates": [
                candidate(url=REF_URL, title="架空の記録保存手引き", target="reference:1"),
                # モデルが別の文書を、参照された名前で挙げても、本文の冒頭に参照された名前が無ければ通らない。
                candidate(url=OTHER_URL, title="架空の記録保存手引き", target="reference:1"),
                # 参照している文書の条件（health_data）で許していない発行元は取得しない。
                candidate(url=INDUSTRY, title="架空の記録保存手引き", target="reference:1"),
            ],
            "not_found": [],
        }
    )
    fetch = Fetch({REF_URL: REF_DOC.encode(), OTHER_URL: OTHER_DOC.encode()})
    result = propose(
        ProposeRequest(references=["記録手引き"]),
        corpus_module.load_catalog(citing),
        model,
        fetch,
        load_references(citing),
    )
    [target] = model.calls[0]["payload"]["targets"]
    assert target["id"] == "reference:1" and target["label"].startswith("架空の記録保存手引き")
    assert target["aliases"] == ["記録手引き"] and target["cited_by"] == ["synthetic-main"]
    assert target["traits"] == ["health_data"] and {p["host"] for p in target["publishers"]} == {"go.jp"}
    assert model.calls[0]["web_search"].allowed_domains == ("go.jp",)
    assert [c["check"]["status"] for c in result["candidates"]] == ["verified", "rejected", "rejected"]
    assert "題名の語" in result["candidates"][1]["check"]["reasons"][0]
    assert "許した発行元にない" in result["candidates"][2]["check"]["reasons"][0]
    first = result["candidates"][0]
    assert first["reference"]["cited_by"] == ["synthetic-main"] and first["suggested_traits"] == [
        "health_data"
    ]
    assert INDUSTRY not in fetch.urls
    # 挙がった文書は候補のまま。一覧には足していない。
    assert not any(s.origin == "collected" for s in corpus_module.load_catalog(citing).sources)


def test_a_different_edition_of_a_referenced_document_does_not_pass(citing):
    model = FakeModel(
        {
            "candidates": [
                candidate(url=GENERAL_URL, title="架空保護に関する指針（通則編）", target="reference:1"),
                candidate(url=EDITION_URL, title="架空保護に関する指針（外部提供編）", target="reference:1"),
            ],
            "not_found": [],
        }
    )
    fetch = Fetch(
        {
            GENERAL_URL: "# 架空保護に関する指針（通則編）\n\n本文。\n".encode(),
            EDITION_URL: "# 架空保護に関する指針（外部提供編）\n\n本文。\n".encode(),
        }
    )
    result = propose(
        ProposeRequest(references=["架空保護に関する指針(外部提供編)"]),
        corpus_module.load_catalog(citing),
        model,
        fetch,
        load_references(citing),
    )
    assert [(c["url"], c["check"]["status"]) for c in result["candidates"]] == [
        (GENERAL_URL, "rejected"),
        (EDITION_URL, "verified"),
    ]
    # 了承のときも、分冊の名前を確かめ直す。
    body = {
        "url": GENERAL_URL,
        "title": "架空保護に関する指針（外部提供編）",
        "publisher": "架空の省",
        "traits": ["health_data"],
        "approved_by": "試験者",
    }
    with pytest.raises(CollectError):
        approve(ApproveRequest(**body), citing, fetch)
    assert approve(ApproveRequest(**{**body, "url": EDITION_URL}), citing, fetch)["status"] == "added"


def test_names_not_referenced_listed_documents_and_laws_are_not_searched(citing):
    catalog = corpus_module.load_catalog(citing)
    with pytest.raises(CollectError):
        # 取り込んだ文書が挙げていない名前は、利用者が書いても探さない。
        propose(
            ProposeRequest(references=["実在しない架空の基準"]),
            catalog,
            FakeModel(),
            Fetch(),
            load_references(citing),
        )
    model = FakeModel()
    result = propose(
        ProposeRequest(references=["合成の安全管理ガイド", "架空情報の保護に関する法律"]),
        catalog,
        model,
        Fetch(),
        load_references(citing),
    )
    assert model.calls == [] and result["candidates"] == []
    assert [(s["reason"], s.get("source_ids")) for s in result["skipped"]] == [
        ("already_listed", ["synthetic"]),
        ("law", None),
    ]


def test_http_route_accepts_referenced_names(citing):
    model = FakeModel(
        {
            "candidates": [candidate(url=REF_URL, title="架空の記録保存手引き", target="reference:1")],
            "not_found": [],
        }
    )
    c = TestClient(
        create_app(token=TOKEN, corpus=citing, model=model, fetch=Fetch({REF_URL: REF_DOC.encode()}))
    )
    h = {"X-Domaid-AI-Token": TOKEN}
    r = c.post("/v1/sources/propose", headers=h, json={"references": ["架空の記録保存手引き"]})
    assert r.status_code == 200 and r.json()["candidates"][0]["check"]["status"] == "verified"
    assert (
        c.post("/v1/sources/propose", headers=h, json={"references": ["実在しない架空の基準"]}).status_code
        == 422
    )
    assert c.post("/v1/sources/propose", headers=h, json={"references": [""]}).status_code == 422


def test_an_exact_title_wins_over_an_alias_and_an_ambiguous_alias_is_refused(citing):
    from domaid_ai import references
    from domaid_ai.corpus import Chunk

    def chunk(text, document_id):
        return Chunk(f"{document_id}:p1:0", "synthetic", document_id, "1", text)

    found = references.extract(
        [
            chunk(
                "「合成の情報システムの運用に関するガイドライン」（以下「運用ガイドライン」という。）に従う。",
                "synthetic-main",
            ),
            chunk("「合成の情報システムの運用に関するガイドライン」を参照する。", "synthetic-main"),
            # 別の文書では、同じ呼び方が別の文書を指す。
            chunk("「運用ガイドライン」を参照する。", "synthetic-other"),
            chunk("「合成の保守の運用に関する基準」（以下「保守基準」という。）に従う。", "synthetic-a"),
            chunk("「合成の点検の運用に関する基準」（以下「保守基準」という。）に従う。", "synthetic-b"),
        ]
    )
    catalog = corpus_module.load_catalog(citing)
    model = FakeModel({"candidates": [], "not_found": []})
    propose(ProposeRequest(references=["運用ガイドライン"]), catalog, model, Fetch(), lambda: found)
    [target] = model.calls[0]["payload"]["targets"]
    # 題名どおりの参照を選ぶ（通称として定めた長い題名の文書ではない）。
    assert target["label"] == "運用ガイドライン" and target["cited_by"] == ["synthetic-other"]
    with pytest.raises(CollectError, match="2つ以上"):
        propose(ProposeRequest(references=["保守基準"]), catalog, FakeModel(), Fetch(), lambda: found)


def test_a_covered_trait_gets_leads_from_references_and_list_pages_without_the_model(citing):
    model = FakeModel()
    pages = [
        {
            "url": "https://www.example.go.jp/list.html",
            "label": "架空の省 一覧",
            "issuer": "架空省",
            "traits": ["health_data"],
        },
        {
            "url": "https://www.example.go.jp/pay.html",
            "label": "架空の決済 一覧",
            "issuer": "架空省",
            "traits": ["payment"],
        },
    ]
    result = propose(
        ProposeRequest(traits=["health_data"]),
        corpus_module.load_catalog(citing),
        model,
        Fetch(),
        load_references(citing),
        pages,
    )
    assert model.calls == [] and result["candidates"] == []
    [skipped] = result["skipped"]
    assert skipped["reason"] == "already_covered"
    # 一覧にある「合成の安全管理ガイド」と法令は出さず、一覧に無い指針・基準などだけを、参照の多い順（同じなら題名順）に出す。
    assert [lead["title"] for lead in skipped["from_references"]] == [
        "架空の記録保存手引き(第2版)",
        "架空保護に関する指針(外部提供編)",
    ]
    assert skipped["from_references"][0]["citations"] == 1
    assert skipped["from_references"][0]["cited_by"] == ["synthetic-main"]
    assert skipped["from_references_total"] == 2
    assert [p["label"] for p in skipped["list_pages"]] == ["架空の省 一覧"]
    # 手がかりの名前は、そのまま references に渡して探させられる。
    model = FakeModel({"candidates": [], "not_found": []})
    propose(
        ProposeRequest(references=[skipped["from_references"][0]["title"]]),
        corpus_module.load_catalog(citing),
        model,
        Fetch(),
        load_references(citing),
    )
    assert model.calls[0]["payload"]["targets"][0]["id"] == "reference:1"


def test_leads_are_empty_without_references_or_pages(allowed):
    result = propose(
        ProposeRequest(traits=["health_data"]), corpus_module.load_catalog(allowed), FakeModel(), Fetch()
    )
    assert result["skipped"][0]["from_references"] == [] and result["skipped"][0]["list_pages"] == []


def test_http_route_adds_list_pages_from_the_stock_file(citing):
    import json as _json

    (citing / "list_pages.json").write_text(
        _json.dumps(
            {
                "schema_version": 1,
                "pages": [
                    {
                        "url": "https://www.example.go.jp/list.html",
                        "label": "架空の省 一覧",
                        "issuer": "架空省",
                        "traits": ["health_data"],
                        "checked_on": "2026-12-30",
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    c = TestClient(create_app(token=TOKEN, corpus=citing, model=FakeModel(), fetch=Fetch()))
    r = c.post("/v1/sources/propose", headers={"X-Domaid-AI-Token": TOKEN}, json={"traits": ["health_data"]})
    skipped = r.json()["skipped"][0]
    assert r.status_code == 200 and skipped["list_pages"][0]["url"] == "https://www.example.go.jp/list.html"
    assert skipped["from_references_total"] == 2
