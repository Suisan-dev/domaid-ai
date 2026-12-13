"""発行元の洗い出しの試験。偽のモデルと架空の団体・ページで、確かめと止める条件を固定して試す。

ホストはすべて架空（example の付くもの）で、ネットワークには出ない。
"""

from __future__ import annotations

import os

import pytest
from fastapi.testclient import TestClient

from domaid_ai import corpus as corpus_module
from domaid_ai.collect import ProposeRequest, propose
from domaid_ai.discover import (
    DiscoverError,
    DiscoverRequest,
    Page,
    PublisherApproveRequest,
    PublisherRejectRequest,
    approve_publisher,
    discover,
    host_problem,
    page_of,
    reject_publisher,
)
from domaid_ai.llm import FakeModel
from domaid_ai.server import create_app
from domaid_ai.store import FileStore

TOKEN = "t" * 32
HEADERS = {"X-Domaid-AI-Token": TOKEN}
TARGET = {"label": "架空の車載ソフトウェア"}


class TokenModel(FakeModel):
    def __init__(self, *responses, tokens=(1000, 200)):
        super().__init__(*responses, name="claude-opus-5-5")
        self.tokens = tokens

    def complete(self, **kwargs):
        data, meta = super().complete(**kwargs)
        return data, {**meta, "input_tokens": self.tokens[0], "output_tokens": self.tokens[1]}


def org(host, name, *, issues=("industry_standard",), evidence="", kind="industry", short=""):
    return {
        "name": name,
        "short_name": short,
        "kind": kind,
        "host": host,
        "issues": list(issues),
        "paid": False,
        "evidence_url": evidence,
        "evidence_quote": "",
    }


def answer(*orgs, none_found=(), unexplored=(), terms=()):
    return {
        "organizations": list(orgs),
        "documents": [
            {
                "title": "架空の車載セキュリティ指針",
                "publisher": "X協会",
                "url": "",
                "paid": False,
                "clauses": [],
            }
        ],
        "terms": [{"term": t, "url": ""} for t in terms],
        "unexplored": list(unexplored),
        "none_found": [{"issue": i, "why": "探したがなかった"} for i in none_found],
    }


X = org("x-kyokai.example.jp", "一般社団法人X協会", evidence="https://www.mlit.go.jp/x.html", short="X協会")
Y = org(
    "y-std.example.org",
    "Y Standards Body",
    issues=("international_standard",),
    kind="standards",
    evidence="https://y-std.example.org/pubs",
)
Z = org(
    "z-gakkai.example.jp",
    "Z学会",
    issues=("academic_practice",),
    kind="academic",
    evidence="https://a.example.com/review",
)
Z2 = {**Z, "evidence_url": "https://b.example.net/list"}
# 似た名前のホスト：最上位のページに団体名がない。
FAKE_X = org("x-kyokai-jp.example.com", "一般社団法人X協会", evidence="https://x-kyokai-jp.example.com/")
REPOST = org("docplayer.jp", "転載", evidence="https://docplayer.jp/1.html")
SUFFIX = org("co.jp", "区分", evidence="https://co.jp/")

PAGES = {
    "https://www.mlit.go.jp/x.html": Page(
        "https://www.mlit.go.jp/x.html", "関係団体：X協会（車載の指針）", ("https://x-kyokai.example.jp/",)
    ),
    "https://x-kyokai.example.jp/": Page("https://x-kyokai.example.jp/", "一般社団法人X協会へようこそ", ()),
    "https://y-std.example.org/pubs": Page(
        "https://y-std.example.org/pubs", "Y Standards Body publications", ()
    ),
    "https://y-std.example.org/": Page("https://y-std.example.org/", "Welcome to Y Standards Body", ()),
    "https://a.example.com/review": Page("https://a.example.com/review", "参考：Z学会の手引き", ()),
    "https://b.example.net/list": Page("https://b.example.net/list", "Z学会", ()),
    "https://z-gakkai.example.jp/": Page("https://z-gakkai.example.jp/", "Z学会 公式サイト", ()),
    "https://x-kyokai-jp.example.com/": Page("https://x-kyokai-jp.example.com/", "格安の部品販売", ()),
}


class Fetch:
    def __init__(self, pages=PAGES):
        self.pages = pages
        self.urls = []

    def __call__(self, url):
        self.urls.append(url)
        if url not in self.pages:
            raise OSError("HTTP 404")
        return self.pages[url]


def run(allowed, model, request=None, rejections=(), fetch=None, **limits):
    request = request or DiscoverRequest(target=TARGET)
    catalog = corpus_module.load_catalog(allowed)
    return discover(request, catalog, model, fetch or Fetch(), list(rejections), **limits)


def by_host(result):
    return {o["host"]: o for o in result["map"]["organizations"]}


def test_round_zero_uses_two_methods_and_the_server_checks_each_organization(allowed):
    model = TokenModel(answer(X, Y, FAKE_X, REPOST, SUFFIX), answer(X, Z, Z2))
    result = run(allowed, model)
    assert [c["method"] for c in result["model_calls"]] == ["terms", "overview"]
    # 検索先は限らず、転載サイトだけを除く。収集の呼び出しとして記録する（上限の8割で止まる）。
    search = model.calls[0]["web_search"]
    assert search.allowed_domains == () and "docplayer.jp" in search.blocked_domains
    assert model.calls[0]["name"] == "publisher_discover"
    assert result["round"] == 0 and result["done"] is False, "0周目だけでは止めない"
    orgs = by_host(result)
    assert set(orgs) == {
        "x-kyokai.example.jp",
        "y-std.example.org",
        "z-gakkai.example.jp",
        "x-kyokai-jp.example.com",
    }
    # 官公庁のページが名前とリンクで参照 → 段階3。別のホストの2つの出典 → 段階2。自分のページだけ → 段階1。
    assert orgs["x-kyokai.example.jp"]["check"]["status"] == "verified"
    assert orgs["x-kyokai.example.jp"]["check"]["trust"] == 3
    assert orgs["z-gakkai.example.jp"]["check"]["trust"] == 2
    assert orgs["y-std.example.org"]["check"] == {
        **orgs["y-std.example.org"]["check"],
        "status": "verified",
        "trust": 1,
    }
    assert orgs["x-kyokai-jp.example.com"]["check"]["status"] == "rejected"
    assert {d["host"] for d in result["dropped"]} == {"docplayer.jp", "co.jp"}
    assert result["by_trust"]["level_3"] == ["x-kyokai.example.jp"]
    assert "x-kyokai-jp.example.com" not in sum(result["by_trust"].values(), [])
    assert result["estimate"] == {"method_a": 3, "method_b": 2, "both": 1, "estimated_total": 6}
    assert result["tokens_used"] == 2400
    assert result["issues"]["industry_standard"]["filled"] and not result["issues"]["regulator"]["filled"]


def next_request(result, **changes):
    return DiscoverRequest(target=TARGET, map=result["map"], **changes)


def test_the_map_is_sent_back_and_a_round_that_finds_nothing_new_stops_as_saturated(allowed):
    first = run(allowed, TokenModel(answer(X, Y), answer(X, Z, Z2)))
    fetch = Fetch()
    model = TokenModel(answer(X, Y), answer(Z))
    second = run(allowed, model, next_request(first), fetch=fetch)
    assert [c["method"] for c in second["model_calls"]] == ["references", "terms_again"]
    assert second["round"] == 1 and second["done"] and second["stop_reason"] == "saturated"
    assert second["saturation"] == {"named": 3, "known": 3, "ratio": 1.0, "threshold": 0.7}
    # 前の周に確かめた団体は、根拠が増えなければ取得し直さない。
    assert fetch.urls == []
    payload = model.calls[0]["payload"]
    assert {k["host"] for k in payload["known"]} == {
        "x-kyokai.example.jp",
        "y-std.example.org",
        "z-gakkai.example.jp",
    }
    assert any("Y Standards Body" in d for d in payload["directions"]), "片方だけが挙げた団体をたどる先にする"


NEW = [org(f"n{i}.example.jp", f"団体{i}") for i in range(4)]
PAGES_NEW = {
    **PAGES,
    **{f"https://n{i}.example.jp/": Page(f"https://n{i}.example.jp/", f"団体{i}", ()) for i in range(4)},
}


def test_a_round_stops_when_every_issue_has_an_organization_or_was_searched_without_result(allowed):
    first = run(allowed, TokenModel(answer(X), answer(Y)))
    filled = answer(*NEW, Z, Z2, none_found=("regulator", "security_baseline"))
    second = run(allowed, TokenModel(filled, answer()), next_request(first), fetch=Fetch(PAGES_NEW))
    assert second["saturation"]["ratio"] < 0.7
    assert second["stop_reason"] == "issues_filled"
    assert second["issues"]["regulator"]["none_found"] == "探したがなかった"


def test_rounds_and_tokens_are_capped(allowed):
    first = run(allowed, TokenModel(answer(X), answer(Y)))
    second = run(
        allowed, TokenModel(answer(*NEW), answer()), next_request(first, max_rounds=1), fetch=Fetch(PAGES_NEW)
    )
    assert second["stop_reason"] == "max_rounds"
    again = run(allowed, TokenModel(), next_request(second, max_rounds=1))
    assert again["done"] and again["model_calls"] == [], "上限を過ぎた地図ではモデルを呼ばない"
    # トークンの上限：1本目で上限に達したら、2本目を呼ばない。
    model = TokenModel(answer(X), answer(Y), tokens=(5000, 1000))
    capped = run(allowed, model, max_tokens=5000)
    assert len(model.calls) == 1 and capped["stop_reason"] == "token_budget"


def test_rejected_publishers_are_excluded_for_the_target_and_similar_names_everywhere(allowed):
    rejections = [
        {"host": "x-kyokai.example.jp", "target": "label:架空の車載ソフトウェア", "reason": "unrelated"},
        {"host": "z-gakkai.example.jp", "target": "payment", "reason": "unrelated"},
        {"host": "x-kyokai-jp.example.com", "target": "payment", "reason": "similar_name"},
    ]
    model = TokenModel(answer(X, Z, FAKE_X), answer())
    result = run(allowed, model, rejections=rejections)
    assert set(by_host(result)) == {"z-gakkai.example.jp"}
    assert {e["host"] for e in model.calls[0]["payload"]["exclude"]} == {
        "x-kyokai.example.jp",
        "x-kyokai-jp.example.com",
    }


def test_the_target_must_be_one_trait_or_one_label(allowed):
    for target in ({}, {"trait": "payment", "label": "x"}, {"trait": "unknown"}):
        with pytest.raises(DiscoverError):
            run(allowed, TokenModel(), DiscoverRequest(target=target))


def test_host_shapes_that_cannot_be_publishers():
    assert host_problem("x-kyokai.example.jp") is None
    for host in ("co.jp", "go.jp", "192.168.0.1", "xn--abc.jp", "localhost", "www.slideshare.net"):
        assert host_problem(host) is not None


def test_html_pages_are_read_with_their_declared_encoding_and_links():
    body = '<html><head><meta charset="shift_jis"><title>X協会</title><script>var a="Y";</script></head>'
    body += '<body><a href="/about">概要</a> <a href="https://other.example.org/p">他</a></body></html>'
    page = page_of("https://x.example.jp/", body.encode("cp932"))
    assert "X協会" in page.text and "var a" not in page.text
    assert page.links == ("https://x.example.jp/about", "https://other.example.org/p")


def test_approving_a_publisher_lets_collection_search_it_for_that_trait(allowed):
    store = FileStore(allowed)
    first = run(allowed, TokenModel(answer(X), answer()))
    with pytest.raises(DiscoverError, match="traits か new_trait"):
        approve_publisher(
            PublisherApproveRequest(host=X["host"], name=X["name"], approved_by="試験者"), store
        )
    with pytest.raises(DiscoverError, match="登録の区分"):
        approve_publisher(
            PublisherApproveRequest(host="co.jp", name="x", traits=["payment"], approved_by="試験者"), store
        )
    approved = approve_publisher(
        PublisherApproveRequest(
            host="https://www.x-kyokai.example.jp/",
            name=X["name"],
            kind="industry",
            new_trait={"id": "automotive", "label": "車載ソフトウェア"},
            approved_by="試験者",
            organization=first["map"]["organizations"][0],
        ),
        store,
    )
    assert approved["publisher"]["host"] == "x-kyokai.example.jp"
    assert approved["publisher"]["applies_to"] == ["automotive"]
    assert approved["publisher"]["approval"]["organization"]["check"]["trust"] == 3
    # 同じホストを別の特徴でも了承すると、対象の特徴を合わせる。
    approve_publisher(
        PublisherApproveRequest(host=X["host"], name=X["name"], traits=["payment"], approved_by="試験者"),
        store,
    )
    catalog = corpus_module.load_catalog(allowed)
    publisher = next(p for p in catalog.publishers if p.host == "x-kyokai.example.jp")
    assert publisher.applies_to == ["automotive", "payment"]
    assert "automotive" in {t.id for t in catalog.traits}
    # 収集は、了承した発行元をその特徴の検索先にする（ほかの特徴には広げない）。
    model = FakeModel({"candidates": [], "not_found": []})
    propose(ProposeRequest(traits=["automotive"]), catalog, model, lambda url: b"")
    assert "x-kyokai.example.jp" in model.calls[0]["web_search"].allowed_domains
    assert all(p.host != "x-kyokai.example.jp" for p in catalog.publishers_for("health_data"))
    # 官公庁でなくても、了承した発行元は信頼の鎖の起点になる。
    chained = Page(
        "https://x-kyokai.example.jp/members", "会員：Y Standards Body", ("https://y-std.example.org/",)
    )
    pages = {**PAGES, chained.url: chained}
    y = {**Y, "evidence_url": chained.url}
    result = discover(
        DiscoverRequest(target=TARGET), catalog, TokenModel(answer(y), answer()), Fetch(pages), []
    )
    assert by_host(result)["y-std.example.org"]["check"]["trust"] == 3


def test_rejections_are_recorded_with_the_reason(allowed):
    store = FileStore(allowed)
    r = reject_publisher(
        PublisherRejectRequest(
            host=FAKE_X["host"],
            name=FAKE_X["name"],
            target=TARGET,
            reason="similar_name",
            rejected_by="試験者",
        ),
        store,
    )
    assert r["record"]["target"] == "label:架空の車載ソフトウェア"
    assert store.publisher_rejections()[0]["reason"] == "similar_name"


def test_the_endpoints_check_the_token_and_the_model(allowed):
    def client(model):
        return TestClient(create_app(token=TOKEN, corpus=allowed, model=model, fetch_page=Fetch()))

    body = {"target": TARGET}
    assert client(None).post("/v1/publishers/discover", headers=HEADERS, json=body).status_code == 503
    assert client(None).post("/v1/publishers/discover", json=body).status_code == 403
    c = client(TokenModel(answer(X), answer(Y)))
    r = c.post("/v1/publishers/discover", headers=HEADERS, json=body)
    assert r.status_code == 200 and r.json()["round"] == 0
    assert c.post("/v1/publishers/discover", headers=HEADERS, json={"target": {}}).status_code == 422
    approve = {"host": X["host"], "name": X["name"], "traits": ["payment"], "approved_by": "試験者"}
    assert c.post("/v1/publishers/approve", headers=HEADERS, json=approve).json()["status"] == "approved"
    assert (
        c.post("/v1/publishers/approve", headers=HEADERS, json={**approve, "traits": []}).status_code == 422
    )
    reject = {"host": "a.example.jp", "target": TARGET, "reason": "unrelated", "rejected_by": "試験者"}
    assert c.post("/v1/publishers/reject", headers=HEADERS, json=reject).json()["status"] == "rejected"


URL = os.environ.get("DOMAID_AI_TEST_DATABASE_URL")


@pytest.mark.skipif(not URL, reason="DOMAID_AI_TEST_DATABASE_URL が未設定")
def test_approvals_and_rejections_are_kept_in_postgres_without_changing_the_stock(allowed):
    import psycopg

    from domaid_ai.store import PostgresStore

    with psycopg.connect(URL, autocommit=True) as conn:
        conn.execute("DROP SCHEMA public CASCADE")
        conn.execute("CREATE SCHEMA public")
    before = (allowed / "catalog.json").read_text(encoding="utf-8")
    store = PostgresStore(URL, allowed)
    approve_publisher(
        PublisherApproveRequest(
            host=X["host"],
            name=X["name"],
            new_trait={"id": "automotive", "label": "車載"},
            approved_by="試験者",
        ),
        store,
    )
    approve_publisher(
        PublisherApproveRequest(host=X["host"], name=X["name"], traits=["payment"], approved_by="試験者"),
        store,
    )
    # 了承で足す特徴の id が既にあれば、一覧を変えずに断る。
    with pytest.raises(DiscoverError, match="既にあります"):
        approve_publisher(
            PublisherApproveRequest(
                host="n1.example.jp",
                name="n",
                new_trait={"id": "automotive", "label": "重複"},
                approved_by="試験者",
            ),
            PostgresStore(URL, allowed),
        )
    catalog = PostgresStore(URL, allowed).catalog()
    publisher = next(p for p in catalog.publishers if p.host == X["host"])
    assert publisher.applies_to == ["automotive", "payment"] and publisher.approval["approved_by"] == "試験者"
    assert [t.id for t in catalog.traits].count("automotive") == 1
    store.reject_publisher({"host": "a.example.jp", "target": "payment", "reason": "unrelated"})
    assert PostgresStore(URL, allowed).publisher_rejections()[0]["host"] == "a.example.jp"
    assert (allowed / "catalog.json").read_text(encoding="utf-8") == before


def test_the_top_page_may_be_served_only_on_www_and_names_may_carry_parentheses(allowed):
    from domaid_ai.discover import Organization, _Pages, verify

    pages = {
        "https://jama.example.jp/": Page("https://jama.example.jp/", "default", ()),
        "https://www.jama.example.jp/": Page(
            "https://www.jama.example.jp/", "JAMA - 一般社団法人架空自動車工業会", ()
        ),
        "https://www.mlit.go.jp/j.html": Page("https://www.mlit.go.jp/j.html", "架空自動車工業会の指針", ()),
        "https://sdv.example.org/": Page("https://sdv.example.org/", "Example Foundation | Open", ()),
        "https://sdv.example.org/p": Page("https://sdv.example.org/p", "Example SDV working group", ()),
    }
    catalog = corpus_module.load_catalog(allowed)
    jama = Organization(
        host="jama.example.jp",
        name="一般社団法人架空自動車工業会",
        evidence=[{"url": "https://www.mlit.go.jp/j.html"}],
    )
    sdv = Organization(
        host="sdv.example.org",
        name="Example Foundation（Example SDV）",
        evidence=[{"url": "https://sdv.example.org/p"}],
    )
    assert verify(jama, catalog, _Pages(Fetch(pages)))["status"] == "verified"
    assert verify(sdv, catalog, _Pages(Fetch(pages)))["status"] == "verified"
