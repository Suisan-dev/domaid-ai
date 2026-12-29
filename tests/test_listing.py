"""了承済みの発行元の一覧ページから文書を拾う（listing.py）。一覧ページと文書は架空で、取得は関数で差し替える。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from domaid_ai import corpus as corpus_module
from domaid_ai import references
from domaid_ai.collect import ApproveRequest, CollectError, approve
from domaid_ai.listing import ListRequest, links_of, list_documents
from domaid_ai.server import create_app

TOKEN = "t" * 32
PAGE = "https://www.example.go.jp/guidelines/index.html"
PAGE_HTML = """<html><head><meta charset="utf-8"><title>架空の省 ガイドライン一覧</title>
<script>var x = "<a href='/hidden.pdf'>隠れた</a>";</script></head><body>
<h2>ガイドライン</h2>
<p>架空の記録保存手引き（第2版）</p>
<p>[<a href="/files/records.pdf">PDF版</a> (PDF : 512KB)]</p>
<p><a href="/files/records_shinkyu.pdf">令和9年1月1日 新旧対照表 (PDF : 80KB)</a></p>
<p><a href="/files/records_qa_update.pdf">Q&amp;Aの追加・更新（令和9年2月）</a></p>
<p><a href="https://www.example.go.jp/files/outside.md">架空保護に関する指針（外部提供編）[1.2MB]</a></p>
<p><a href="/files/records.pdf">架空の記録保存手引き（再掲）</a></p>
<p><a href="/about.html">この省について</a></p>
<p><a href="https://evil.example.com/fake.pdf">架空の偽ガイドライン</a></p>
<p><a href="https://www.card.example.org/card.pdf">架空のカード安全基準</a></p>
<p><a href="https://paid.example.org/standard.pdf">架空の有償基準書</a></p>
<p><a href="/docs/synthetic.pdf">合成の安全管理ガイド（試験用）</a></p>
</body></html>"""
CITING = """# 合成の安全管理ガイド（試験用）

詳しくは「架空の記録保存手引き（第2版）」と「架空保護に関する指針（外部提供編）」を参照する。
"""
RECORDS = "https://www.example.go.jp/files/records.pdf"
OUTSIDE = "https://www.example.go.jp/files/outside.md"
LISTED = "https://www.example.go.jp/docs/synthetic.pdf"


class Fetch:
    def __init__(self, pages):
        self.pages = pages
        self.urls = []

    def __call__(self, url):
        self.urls.append(url)
        if url not in self.pages:
            raise OSError(f"{url} を取得できません（HTTP 404）")
        return self.pages[url]

    def listing(self, url, allowed):
        """一覧ページの取得（リダイレクトのあとの URL と本文）。"""
        assert allowed(url)
        return url, self(url)


@pytest.fixture
def listed(allowed):
    """一覧の合成の文書に取得先の URL を付け、参照している本文を取り込んだ状態。"""
    path = allowed / "catalog.json"
    path.write_text(
        path.read_text(encoding="utf-8").replace('"url": null', f'"url": "{LISTED}"', 1), encoding="utf-8"
    )
    source = allowed / "citing.md"
    source.write_text(CITING, encoding="utf-8")
    corpus_module.ingest(allowed, "synthetic-main", source)
    return allowed


def load_references(path):
    catalog = corpus_module.load_catalog(path)
    return lambda: references.mark_listed(references.extract(corpus_module.load_chunks(path)), catalog)


def test_document_links_are_listed_with_their_titles_without_fetching_the_documents(listed):
    fetch = Fetch({PAGE: PAGE_HTML.encode()})
    result = list_documents(
        ListRequest(page_url=PAGE), corpus_module.load_catalog(listed), fetch.listing, load_references(listed)
    )
    by_url = {c["url"]: c for c in result["candidates"]}
    # 「PDF版」のような言い方のリンクは、前にある文字のまとまりから題名を取り、そう記録する。
    assert by_url[RECORDS]["title"] == "架空の記録保存手引き(第2版)"
    assert by_url[RECORDS]["title_from"] == "preceding_text"
    assert by_url[RECORDS]["referenced_as"] == "架空の記録保存手引き(第2版)"
    # 大きさの注記は題名から除く。参照された名前と同じなら、その名前を添える。
    assert by_url[OUTSIDE]["title"] == "架空保護に関する指針(外部提供編)"
    assert by_url[OUTSIDE]["title_from"] == "link_text"
    assert by_url[OUTSIDE]["referenced_as"] == "架空保護に関する指針(外部提供編)"
    assert by_url[LISTED]["status"] == "already_listed" and by_url[LISTED]["referenced_as"] is None
    assert {c["status"] for c in result["candidates"] if c["url"] != LISTED} == {"unchecked"}
    # 文書のリンクでないもの、スクリプトの中のもの、同じ URL の2回目、許していないホストは出さない。
    assert list(by_url) == [RECORDS, OUTSIDE, LISTED]
    assert result["excluded"] == {"revision_notes": 2, "host_not_allowed": 3}
    # 取得したのは一覧ページだけ。
    assert fetch.urls == [PAGE]
    # 候補のまま。一覧には足していない。
    assert not any(s.origin == "collected" for s in corpus_module.load_catalog(listed).sources)


def test_publishers_of_the_trait_are_allowed_and_manual_ones_are_not_fetched(listed):
    result = list_documents(
        ListRequest(page_url=PAGE, traits=["payment"]),
        corpus_module.load_catalog(listed),
        Fetch({PAGE: PAGE_HTML.encode()}).listing,
    )
    statuses = {c["url"]: c["status"] for c in result["candidates"]}
    assert statuses["https://www.card.example.org/card.pdf"] == "unchecked"
    assert statuses["https://paid.example.org/standard.pdf"] == "manual"
    assert result["excluded"]["host_not_allowed"] == 1


def test_pages_outside_the_allowed_publishers_and_bad_requests_are_refused(listed):
    catalog = corpus_module.load_catalog(listed)
    fetch = Fetch({})
    for request in (
        ListRequest(page_url="https://evil.example.com/list.html"),
        ListRequest(page_url="http://www.example.go.jp/list.html"),
        ListRequest(page_url="https://www.card.example.org/list.html"),
        ListRequest(page_url="https://paid.example.org/list.html", traits=["payment"]),
        ListRequest(page_url=PAGE, traits=["nope"]),
    ):
        with pytest.raises(CollectError):
            list_documents(request, catalog, fetch.listing)
    # 断った一覧ページは取得しない。
    assert fetch.urls == []
    with pytest.raises(CollectError):
        list_documents(ListRequest(page_url=PAGE), catalog, Fetch({PAGE: b"%PDF-1.7 ..."}).listing)


def test_a_listed_candidate_is_added_only_after_a_person_approves_it(listed):
    candidate = list_documents(
        ListRequest(page_url=PAGE, traits=["health_data"]),
        corpus_module.load_catalog(listed),
        Fetch({PAGE: PAGE_HTML.encode()}).listing,
    )["candidates"][1]
    body = "# 架空保護に関する指針（外部提供編）\n\n外部へ提供するときは記録を残す。\n"
    result = approve(
        ApproveRequest(
            url=candidate["url"],
            title=candidate["title"],
            publisher=candidate["publisher"],
            page_url=candidate["page_url"],
            traits=["health_data"],
            approved_by="試験者",
        ),
        listed,
        Fetch({candidate["url"]: body.encode()}),
    )
    assert result["status"] == "added"


def test_links_are_read_from_pages_in_other_encodings():
    raw = '<p>架空の点検基準</p><a href="a.pdf">本文</a>'.encode("cp932").decode("cp932")
    assert links_of("https://www.example.go.jp/x/", raw) == [
        {
            "url": "https://www.example.go.jp/x/a.pdf",
            "title": "架空の点検基準",
            "title_from": "preceding_text",
            "link_text": "本文",
        }
    ]


def test_http_route(listed):
    c = TestClient(
        create_app(token=TOKEN, corpus=listed, model=None, fetch=Fetch({PAGE: PAGE_HTML.encode()}))
    )
    h = {"X-Domaid-AI-Token": TOKEN}
    r = c.post("/v1/sources/list", headers=h, json={"page_url": PAGE})
    # モデルが未設定でも動く（モデルを呼ばない）。
    assert r.status_code == 200 and len(r.json()["candidates"]) == 3
    assert (
        c.post("/v1/sources/list", headers=h, json={"page_url": "https://evil.example.com/"}).status_code
        == 422
    )
    missing = "https://www.example.go.jp/missing.html"
    assert c.post("/v1/sources/list", headers=h, json={"page_url": missing}).status_code == 502
    assert c.post("/v1/sources/list", json={"page_url": PAGE}).status_code in (401, 403)


def test_comments_and_malformed_links_are_skipped_without_stopping():
    raw = (
        '<!-- <a href="/withdrawn.pdf">廃止した架空の手引き</a> -->'
        '<a href="https://[invalid/x.pdf">壊れたリンクの文書</a>'
        '<a href="/current.pdf">架空の現行の手引き</a>'
    )
    links = links_of("https://www.example.go.jp/", raw)
    assert [link.get("excluded") for link in links] == ["invalid_url", None]
    assert links[1]["url"] == "https://www.example.go.jp/current.pdf"


def test_referenced_as_prefers_an_exact_title_and_skips_an_ambiguous_alias():
    from domaid_ai.listing import _match_reference
    from domaid_ai.references import Reference

    found = [
        Reference("合成の運用に関する長い名前のガイドライン", "guideline", aliases=["運用ガイドライン"]),
        Reference("運用ガイドライン", "guideline"),
        Reference("合成の保守の運用に関する基準", "guideline", aliases=["保守基準"]),
        Reference("合成の点検の運用に関する基準", "guideline", aliases=["保守基準"]),
    ]
    assert _match_reference("運用ガイドライン", found) == "運用ガイドライン"
    assert _match_reference("保守基準", found) is None


def test_a_redirect_is_followed_only_to_an_allowed_host(listed):
    catalog = corpus_module.load_catalog(listed)
    moved = "https://example.go.jp/guidelines/"
    result = list_documents(
        ListRequest(page_url=PAGE), catalog, lambda url, allowed: (moved, PAGE_HTML.encode())
    )
    # リンクは移動先の URL を基準に解決する。
    assert result["page_url"] == moved and result["candidates"][0]["page_url"] == moved
    with pytest.raises(CollectError):
        list_documents(
            ListRequest(page_url=PAGE),
            catalog,
            lambda url, allowed: ("https://www.card.example.org/", PAGE_HTML.encode()),
        )


def write_pages(path, pages):
    import json

    (path / "list_pages.json").write_text(
        json.dumps({"schema_version": 1, "pages": pages}, ensure_ascii=False), encoding="utf-8"
    )


def page(url=PAGE, **extra):
    return {"url": url, "label": "架空の省 一覧", "issuer": "架空省", "checked_on": "2026-12-29", **extra}


def test_list_pages_are_checked_against_publishers_and_traits(listed):
    from domaid_ai.listing import load_list_pages

    catalog = corpus_module.load_catalog(listed)
    assert load_list_pages(listed, catalog) == []
    write_pages(listed, [page(), page("https://www.card.example.org/list.html", traits=["payment"])])
    assert [p.issuer for p in load_list_pages(listed, catalog)] == ["架空省", "架空省"]
    for bad in (
        [page("https://evil.example.com/list.html")],
        [page("https://www.card.example.org/list.html")],
        [page("https://paid.example.org/list.html", traits=["payment"])],
        [page(traits=["nope"])],
        [page(), page()],
        [page(extra_key=1)],
    ):
        write_pages(listed, bad)
        with pytest.raises(ValueError):
            load_list_pages(listed, catalog)


def test_overlap_by_issuer_counts_each_reference_once_and_does_not_estimate():
    from domaid_ai.listing import ListPage, overlap_by_issuer
    from domaid_ai.references import Reference

    pages = [
        ListPage(**page(aliases=["架空の省"])),
        ListPage(**page("https://www.example.go.jp/other.html")),
    ]
    found = [
        Reference("架空の記録保存手引き", "guideline", issuers={"架空省": {"after": 1}}),
        Reference("架空の点検指針", "guideline", issuers={"架空の省": {"before": 2}}),
        Reference("架空の別の基準", "guideline"),
        Reference(
            "架空の一覧にある基準", "guideline", issuers={"架空省": {"after": 1}}, listed_source_id="x"
        ),
        Reference("架空情報の保護に関する法律", "law_candidate", issuers={"架空省": {"after": 1}}),
        Reference("架空の一覧にある手引き", "guideline", listed_source_id="y"),
    ]

    def result(*titles):
        return {
            "candidates": [
                {"url": f"u{i}", "status": "unchecked", "referenced_as": t} for i, t in enumerate(titles)
            ]
        }

    results = {
        # 法令と一覧にある文書は、ページに載っていても数えない。
        PAGE: result(
            "架空の記録保存手引き",
            "架空の記録保存手引き",
            None,
            "架空情報の保護に関する法律",
            "架空の一覧にある手引き",
        ),
        "https://www.example.go.jp/other.html": {"error": "HTTP 404"},
    }
    [row] = overlap_by_issuer(pages, results, found)
    assert row["pages_read"] == 1 and row["attributed"] == 2 and row["on_pages"] == 1
    assert row["both"] == ["架空の記録保存手引き"]
    assert row["attributed_only"] == ["架空の点検指針"] and row["on_pages_only"] == []
    assert "estimate" not in row


def test_each_redirect_target_is_checked_before_it_is_fetched(listed, monkeypatch):
    import httpx

    from domaid_ai import listing

    requested = []

    def handler(request):
        requested.append(str(request.url))
        if request.url.host == "www.example.go.jp":
            # 許した発行元の上位のホスト（go.jp の外の example.jp）を経由させる。
            return httpx.Response(302, headers={"location": "https://example.jp/x"})
        return httpx.Response(200, content=b"<html></html>")

    real = httpx.Client

    def client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", client)
    catalog = corpus_module.load_catalog(listed)
    with pytest.raises(OSError):
        # www.example.go.jp と example.jp は同じホストの上位・下位ではないので、移動の前に止まる。
        list_documents(ListRequest(page_url=PAGE), catalog, listing.fetch_listing_page)
    assert requested == [PAGE]

    def allowed(url):
        return "go.jp" in url

    def parent(request):
        requested.append(str(request.url))
        if request.url.host == "www.sub.example.go.jp":
            return httpx.Response(302, headers={"location": "https://example.go.jp/top"})
        return httpx.Response(200, content=b"ok")

    monkeypatch.setattr(
        httpx, "Client", lambda *a, **k: real(*a, **{**k, "transport": httpx.MockTransport(parent)})
    )
    requested.clear()
    with pytest.raises(OSError):
        listing.fetch_listing_page(
            "https://www.sub.example.go.jp/list", lambda url: "sub.example.go.jp" in url
        )
    # 上位のホストへの移動は、許した URL でなければ取得しない。
    assert requested == ["https://www.sub.example.go.jp/list"]
    assert (
        listing.fetch_listing_page("https://www.sub.example.go.jp/list", allowed)[0]
        == "https://example.go.jp/top"
    )


def test_a_transport_failure_becomes_an_os_error(monkeypatch):
    import httpx

    from domaid_ai import listing

    def handler(request):
        raise httpx.ConnectError("refused", request=request)

    real = httpx.Client
    monkeypatch.setattr(
        httpx, "Client", lambda *a, **k: real(*a, **{**k, "transport": httpx.MockTransport(handler)})
    )
    with pytest.raises(OSError):
        listing.fetch_listing_page(PAGE)
