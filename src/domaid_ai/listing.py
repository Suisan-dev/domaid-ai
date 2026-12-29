"""了承済みの発行元の一覧ページから文書を拾う（Suisan-dev/domaid-ai#53 の段2「一覧から拾う」）。

モデルの検索とは別の経路で候補を出すため、人が指定した一覧ページ（法令・ガイドラインの一覧など）を取得し、
そこからリンクされている文書（PDF・Markdown・テキスト）を列挙する。モデルは呼ばない。

- 一覧ページのホストも、拾う文書のホストも、指定した特徴で許した発行元（一覧の publishers）に限る。
  自動で取得しない発行元（fetch: manual）のページは取得しない。
- 文書は取得しない（1ページに100本を超えるPDFが並ぶことがある）。候補は確かめていない状態（unchecked）で返し、
  人が選んだものだけを、これまでどおり `/v1/sources/collected` で取得し直して題名を確かめ、一覧に足す。
- 題名は、リンクの文字が「PDF版」のような一般的な言い方のときだけ、その前にある文字のまとまりから取る（推定）。
  どちらから取ったかを title_from に残す。
- 「新旧対照表」「追加・更新」へのリンクは、改正前後を並べた資料や更新の差分で、文書そのものではないので除く。

拾った文書は候補であり、その分野で従うべき文書か、最新の版かは言えない。人が了承するまで照合に使わない。
"""

from __future__ import annotations

import html
import json
import re
import unicodedata
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

from pydantic import BaseModel, ConfigDict, Field

from . import references as references_module
from .collect import CollectError, LoadReferences, _listed_urls, publisher_for
from .corpus import Catalog
from .references import Reference

MAX_LINKS = 300
MAX_PAGE_BYTES = 5 * 1024 * 1024
# 題名を探す、リンクの前の範囲（文字数。HTML のタグを含む）。
LOOKBACK = 2000
DOCUMENT_PATH = re.compile(r"\.(pdf|md|markdown|txt)$", re.I)
# リンクの文字の後ろに付く、形式と大きさの注記（「(PDF : 188KB)」など）。
_SIZE_NOTE = re.compile(
    r"[\[［(（]\s*(?:PDF|pdf|ＰＤＦ)[^)）\]］]{0,30}[)）\]］]"
    r"|[\[［(（]\s*[0-9.,]+\s*[KMG]i?B\s*[)）\]］]?",
    re.I,
)
# それだけでは題名にならないリンクの文字。
_GENERIC = re.compile(
    r"^(?:PDF|HTML|本文|全文|概要|別添|別紙|資料|ダウンロード|こちら|ここ|詳細|一括|分割)?\s*"
    r"(?:版|ファイル|形式|はこちら|をダウンロード|\(?[0-9]+\)?)?$",
    re.I,
)
_EXCLUDED = ("新旧対照表", "追加・更新")
_ANCHOR = re.compile(r"""(?is)<a\b[^>]*?href\s*=\s*["']([^"'#][^"']*)["'][^>]*>(.*?)</a>""")
_TAG = re.compile(r"(?s)<[^>]+>")
_DROP = re.compile(r"(?is)<!--.*?-->|<(script|style|noscript)\b.*?</\1>")
LIMITS = (
    "一覧ページにリンクされた文書の候補で、文書そのものは取得していない（unchecked）。題名はリンクの文字か、"
    "その前にある文字のまとまり（推定）から取った。人が選んだ文書を了承するとき、サーバーが取得し直して題名を確かめる。"
    "その分野で従うべき文書か、最新の版かは確かめていない。人が了承して取り込むまで照合に使わない。"
)

# 一覧ページを取得し、（リダイレクトのあとの URL、本文）を返す。2つめの引数は、取得してよい URL かを答える関数で、
# リダイレクトの移動先も、取得する前にこれで確かめる。
FetchListing = Callable[[str, Callable[[str], bool]], tuple[str, bytes]]
MAX_HOPS = 3


def fetch_listing_page(url: str, allowed: Callable[[str], bool] = lambda _: True) -> tuple[str, bytes]:
    """一覧ページを取得する。リダイレクトは、同じホストか上位・下位のホストへの https の移動だけ、3回まで追う。

    省庁のページは、末尾の / の有無や www の有無で移動することが多い。ほかのホストへの移動は追わない。
    移動先は、取得する前に allowed で確かめる（許した発行元の上位のホストを経由させない）。
    通信の失敗は FetchError（OSError）にする。
    """
    import httpx

    from .corpus import FetchError
    from .discover import _same_site

    current = url
    with httpx.Client(timeout=60, follow_redirects=False, trust_env=True) as client:
        for _ in range(MAX_HOPS + 1):
            if not allowed(current):
                raise FetchError(f"{current} は許した発行元のホストではありません")
            try:
                response = client.get(current)
            except httpx.HTTPError as error:
                raise FetchError(f"{current} を取得できません（{type(error).__name__}）") from error
            if response.status_code in (301, 302, 303, 307, 308):
                nxt = urljoin(current, response.headers.get("location", ""))
                if not _same_site(current, nxt):
                    raise FetchError(f"{current} は別のホストへ移動します: {urlsplit(nxt).hostname}")
                current = nxt
                continue
            if response.status_code != 200:
                raise FetchError(
                    f"{current} を取得できません（HTTP {response.status_code}）", response.status_code
                )
            return current, response.content
    raise FetchError(f"{url} のリダイレクトが多すぎます")


class ListRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # 一覧ページの URL（https、許した発行元のホスト）。
    page_url: str = Field(min_length=1, max_length=2000)
    # 文書を照合に使う条件にする特徴（一覧の id）。発行元はこの特徴か、分野を問わないもので許したものに限る。
    traits: list[str] = Field(default_factory=list, max_length=10)


def _text(fragment: str) -> str:
    text = html.unescape(_TAG.sub(" ", fragment))
    return " ".join(unicodedata.normalize("NFKC", text).split())


def _clean(text: str) -> str:
    return " ".join(_SIZE_NOTE.sub(" ", text).split()).strip(" 「」『』[]［］|")


def _generic(text: str) -> bool:
    return not text or bool(_GENERIC.match(text)) or len(text) < 4


def _preceding_title(raw: str, start: int) -> str:
    """リンクの前にある文字のまとまりのうち、一般的な言い方でない最も近いもの。無ければ空。"""
    pieces = [_clean(_text(p)) for p in re.split(r"(?s)<[^>]+>", raw[max(0, start - LOOKBACK) : start])]
    for piece in reversed(pieces):
        if not _generic(piece) and not piece.endswith(_EXCLUDED):
            return piece[:300]
    return ""


def links_of(page_url: str, raw: str) -> list[dict[str, str]]:
    """一覧ページの HTML から、文書へのリンク（URL、題名、題名の出どころ）を出現順に取り出す。"""
    raw = _DROP.sub(" ", raw)
    out: list[dict[str, str]] = []
    for match in _ANCHOR.finditer(raw):
        try:
            url = urljoin(page_url, html.unescape(match.group(1).strip()))
            path = urlsplit(url).path
        except ValueError:
            # 壊れた URL（「https://[invalid/x.pdf」など）は、そのリンクだけ飛ばす。
            out.append(
                {"url": match.group(1)[:300], "title": "", "title_from": "", "excluded": "invalid_url"}
            )
            continue
        if not DOCUMENT_PATH.search(path):
            continue
        label = _clean(_text(match.group(2)))
        if any(word in label for word in _EXCLUDED):
            out.append({"url": url, "title": label, "title_from": "link_text", "excluded": "revision_notes"})
            continue
        if _generic(label):
            title, source = _preceding_title(raw, match.start()), "preceding_text"
        else:
            title, source = label, "link_text"
        out.append({"url": url, "title": title, "title_from": source, "link_text": label})
    return out


def _decode(data: bytes) -> str:
    head = data[:2048].decode("ascii", "replace")
    charset = re.search(r"""charset\s*=\s*["']?([A-Za-z0-9_-]+)""", head)
    for encoding in [charset.group(1) if charset else None, "utf-8", "cp932", "euc_jp"]:
        if not encoding:
            continue
        try:
            return data.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            continue
    return data.decode("utf-8", "replace")


def _match_reference(title: str, found: list[Reference]) -> str | None:
    """題名が、取り込んだ文書の参照（一覧に無いもの）の題名か別の書き方と同じなら、その参照の題名。

    題名の一致を先に見る。別の書き方（通称）は文書ごとに定めるので、通称だけで2つ以上の参照に当たるときは添えない。
    """
    key = references_module.key_of(title)
    exact = next((r for r in found if r.key == key), None)
    if exact is not None:
        return None if exact.listed_source_id else exact.title
    by_alias = [r for r in found if key in {references_module.key_of(a) for a in r.aliases}]
    if len(by_alias) != 1 or by_alias[0].listed_source_id:
        return None
    return by_alias[0].title


def list_documents(
    request: ListRequest,
    catalog: Catalog,
    fetch: FetchListing,
    load_references: LoadReferences | None = None,
) -> dict[str, Any]:
    """一覧ページから文書の候補を拾う。文書は取得せず、一覧ページだけを取得する。"""
    traits = list(dict.fromkeys(request.traits))
    known = {t.id for t in catalog.traits}
    unknown = [t for t in traits if t not in known]
    if unknown:
        raise CollectError(f"一覧にない特徴です: {unknown}")
    allowed: list[str | None] = [None, *traits]
    publisher, problems = publisher_for(request.page_url, catalog, allowed)
    if publisher is None:
        raise CollectError("一覧ページ: " + "；".join(problems))
    if publisher.fetch == "manual":
        raise CollectError(f"{publisher.name}は自動で取得しない発行元です")

    def allowed_url(url: str) -> bool:
        owner, _ = publisher_for(url, catalog, allowed)
        return owner is not None and owner.fetch != "manual"

    page_url, data = fetch(request.page_url, allowed_url)
    if page_url != request.page_url:
        # リダイレクトの先も、同じ条件で許した発行元のホストに限る。
        moved, problems = publisher_for(page_url, catalog, allowed)
        if moved is None or moved.fetch == "manual":
            raise CollectError("一覧ページの移動先: " + "；".join(problems or ["自動で取得しない発行元"]))
    if len(data) > MAX_PAGE_BYTES:
        raise CollectError("一覧ページが大きすぎます")
    if data[:5] == b"%PDF-":
        raise CollectError("一覧ページが PDF です。文書そのものは /v1/sources/collected で了承してください")
    links = links_of(page_url, _decode(data))
    listed = _listed_urls(catalog)
    found = load_references() if load_references else []
    candidates: list[dict[str, Any]] = []
    excluded: dict[str, int] = {}
    seen: set[str] = set()
    for link in links:
        url = link["url"]
        if url in seen:
            continue
        seen.add(url)
        if link.get("excluded"):
            excluded[link["excluded"]] = excluded.get(link["excluded"], 0) + 1
            continue
        owner, _ = publisher_for(url, catalog, allowed)
        if owner is None:
            excluded["host_not_allowed"] = excluded.get("host_not_allowed", 0) + 1
            continue
        if not link["title"]:
            excluded["no_title"] = excluded.get("no_title", 0) + 1
            continue
        if len(candidates) >= MAX_LINKS:
            excluded["over_limit"] = excluded.get("over_limit", 0) + 1
            continue
        status = "already_listed" if url in listed else ("manual" if owner.fetch == "manual" else "unchecked")
        candidates.append(
            {
                "title": link["title"],
                "title_from": link["title_from"],
                "link_text": link["link_text"],
                "url": url,
                "page_url": page_url,
                "publisher": owner.name,
                "status": status,
                # 取り込んだ文書が名前を挙げている文書なら、その名前（参照と一覧の2つの経路で見つかった）。
                "referenced_as": _match_reference(link["title"], found),
            }
        )
    return {
        "status": "candidate",
        "limits": LIMITS,
        "page_url": page_url,
        "publisher": publisher.name,
        "traits": traits,
        "candidates": candidates,
        "excluded": excluded,
    }


# ---- 読む一覧ページの一覧（ストック）と、発行元ごとの照らし合わせ ----

LIST_PAGES_FILE = "list_pages.json"
OVERLAP_LIMITS = (
    "発行元ごとに、参照の前後の文に書かれた発行元の名前（推定）と、その発行元の一覧ページに載った文書を照らし合わせた件数。"
    "参照の発行元は、組織を表す語で終わる語を拾っただけで、書かれていない参照・別の名前で書かれた参照は数えない。"
    "一覧ページは登録したページだけで、その発行元の文書のすべてではない。2つの集め方は互いに独立ではない"
    "（同じ発行元の文書どうしが参照し合う）ため、この件数から取りこぼしの数を見積もらない。"
)


class ListPage(BaseModel):
    """読む一覧ページ。人がレビューしてコミットする（corpus/list_pages.json）。"""

    model_config = ConfigDict(extra="forbid")

    url: str = Field(min_length=1, max_length=2000)
    label: str = Field(min_length=1, max_length=200)
    # 発行元の名前（参照の前後の文に書かれる書き方）。参照の発行元と照らし合わせる。
    issuer: str = Field(min_length=1, max_length=100)
    aliases: list[str] = Field(default_factory=list, max_length=10)
    traits: list[str] = Field(default_factory=list, max_length=10)
    checked_on: str = Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")

    @property
    def names(self) -> set[str]:
        return {self.issuer, *self.aliases}


class ListPages(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: int = 1
    note: str = ""
    pages: list[ListPage] = Field(default_factory=list)


def load_list_pages(corpus: Path, catalog: Catalog) -> list[ListPage]:
    """読む一覧ページを読み、URL が許した発行元のホストで、特徴が一覧にあることを確かめる。ファイルが無ければ空。"""
    path = corpus / LIST_PAGES_FILE
    if not path.exists():
        return []
    pages = ListPages.model_validate(json.loads(path.read_text(encoding="utf-8"))).pages
    known = {t.id for t in catalog.traits}
    seen: set[str] = set()
    for page in pages:
        if page.url in seen:
            raise ValueError(f"{LIST_PAGES_FILE}: 同じ URL が2回あります: {page.url}")
        seen.add(page.url)
        unknown = [t for t in page.traits if t not in known]
        if unknown:
            raise ValueError(f"{LIST_PAGES_FILE}: 一覧にない特徴です: {unknown}")
        publisher, problems = publisher_for(page.url, catalog, [None, *page.traits])
        if publisher is None or publisher.fetch == "manual":
            raise ValueError(
                f"{LIST_PAGES_FILE}: {page.url}: " + "；".join(problems or ["自動で取得しない発行元"])
            )
    return pages


def overlap_by_issuer(
    pages: list[ListPage], results: dict[str, dict[str, Any]], found: list[Reference]
) -> list[dict[str, Any]]:
    """発行元ごとに、参照（一覧に無い指針・基準など）と一覧ページの文書を照らし合わせる。数を見積もらない。

    - attributed：参照の前後の文に、その発行元の名前が書かれていた参照
    - on_pages：その発行元の一覧ページに、題名が同じ文書が載っていた参照
    - both：その両方
    """
    issuers: dict[str, list[ListPage]] = {}
    for page in pages:
        issuers.setdefault(page.issuer, []).append(page)
    unlisted = [r for r in found if r.kind == "guideline" and not r.listed_source_id]
    # 一覧ページの照らし合わせも、同じ参照（一覧に無い指針・基準など）に限る。法令の参照は数えない。
    population = {r.title for r in unlisted}
    out = []
    for issuer, own in issuers.items():
        names = set().union(*(p.names for p in own))
        attributed = {r.title for r in unlisted if names & set(r.issuers)}
        read = [results[p.url] for p in own if "candidates" in results.get(p.url, {})]
        on_pages = {
            c["referenced_as"]
            for result in read
            for c in result["candidates"]
            if c["referenced_as"] in population
        }
        documents = {
            c["url"] for result in read for c in result["candidates"] if c["status"] != "already_listed"
        }
        out.append(
            {
                "issuer": issuer,
                "pages": [p.url for p in own],
                "pages_read": len(read),
                "documents_on_pages": len(documents),
                "attributed": len(attributed),
                "on_pages": len(on_pages),
                "both": sorted(attributed & on_pages),
                "attributed_only": sorted(attributed - on_pages),
                "on_pages_only": sorted(on_pages - attributed),
            }
        )
    return out
